# cribl2fb: migrador Cribl Stream → Fluent Bit

Converte um export de configuração do **Cribl Stream** (sources, rotas, pipelines, packs, variáveis e
lookups) em uma configuração **Fluent Bit YAML** que usa *processors*:

- regex vira `content_modifier` (`extract`) ou `grep`, com o motor Onigmo do próprio Fluent Bit
  (named groups, `(?i)` etc.);
- lógica (eval, code/JS, mask, rename, serialize, lookup...) vira **scripts Lua** gerados;
- filtros das funções viram `condition` nativa do processor quando possível; quando não dá, viram Lua;
- o que não tem tradução automática vira um **stub comentado** no Lua mais um item no
  `MIGRATION_REPORT.md`. Nada some em silêncio.

Requer **Fluent Bit ≥ 4.0** (processors com `condition`). Validado no Fluent Bit 5.2.

## Instalação e uso

```bash
pip install -e .            # ou: python -m cribl2fb ...
cribl2fb /caminho/do/CRIBL_HOME -o saida/
cribl2fb export/ --group edge -o saida/          # export distribuído (worker group)
cribl2fb pipeline.json -o saida/                  # um pipeline exportado pela UI (JSON ou conf.yml)
cribl2fb meu_pack.crbl -o saida/                  # pack
```

Opções:

| Opção | Padrão | Para quê |
|---|---|---|
| `--raw-field` | `log` | campo do Fluent Bit que faz o papel de `_raw` (os inputs udp/tcp com `format: none` gravam em `log`) |
| `--lookup-dir` | `/fluent-bit/etc/cribl/lookups` | onde os CSVs de lookup estarão em runtime |
| `--group` | | worker group, em exports distribuídos |
| `--base-port` | `5140` | porta UDP inicial quando o export só tem pipelines (sem sources) |
| `--strict` | | sai com código 2 se houver TODO (útil em CI) |

Saída:

```
saida/
├── fluent-bit.yaml        # inputs + processors + filters + outputs
├── scripts/<input>.lua    # um script por input (runtime JS→Lua embutido)
├── lookups/*.csv          # CSVs de lookup encontrados no export
├── MIGRATION_REPORT.md    # TODOs, avisos e mapeamento input → outputs
└── report.json            # o mesmo relatório, para automação
```

Para rodar:

```bash
docker run --rm -v $PWD/saida:/fluent-bit/etc/cribl -p 9514:9514/udp \
  fluent/fluent-bit:latest -c /fluent-bit/etc/cribl/fluent-bit.yaml
```

Os caminhos `scripts/*.lua` são relativos ao diretório do `fluent-bit.yaml`.

Um exemplo completo de entrada e saída está em [`tests/fixtures/cribl_home`](tests/fixtures/cribl_home) e
[`examples/cribl_home_out`](examples/cribl_home_out).

## O que é traduzido

### Sources → inputs

| Cribl | Fluent Bit |
|---|---|
| `syslog` (udpPort/tcpPort) | `udp`/`tcp` com `format: none`, mais extração RFC5424/RFC3164 que gera os campos do Cribl (`host`, `appname`, `procid`, `msgid`, `message`, `facility`, `facilityName`, `severity`, `severityName`, `_time`). O `_raw` original é preservado. |
| `raw_udp`, `tcp` | `udp`/`tcp` com `format: none` |
| `tcp_json` | `tcp` com `format: json` |
| `http`, `splunk_hec`, `elastic`, `kafka`, `file`, `open_telemetry` | inputs equivalentes, com aviso para revisar autenticação |
| `metadata` do source | campos adicionados em Lua |
| pipeline de pré-processamento, QuickConnect | aplicados no início da cadeia |

O endereço de origem vai para `__srcIpPort` (`source_address_key`). Como no Cribl, campos `__*` são removidos
no final da cadeia.

### Rotas

- `__inputId` e `C.vars.*` (de `vars.yml`) são resolvidos na conversão. Uma rota como
  `__inputId.startsWith('syslog:')` some e o pipeline é ligado direto ao input certo.
- Quando sobram rotas dinâmicas (ex.: `appname == 'sshd'`), um processor escolhe a rota (primeira que casa,
  semântica `final`) e grava `__cribl_route`. As funções de cada pipeline ficam condicionadas a essa rota.
- Se rotas diferentes do mesmo input vão para outputs diferentes, é gerado um filtro `rewrite_tag`
  (`cribl.<input>.route.<id>`) e cada output casa a sua tag.
- Packs (`pack:<nome>`) são expandidos com as rotas internas do pack.

### Funções

| Função Cribl | Tradução |
|---|---|
| `regex_extract` | `content_modifier` `extract` (Onigmo) + `condition` |
| `regex_filter` | `content_modifier` (marca) + `grep exclude` |
| `eval` (add/remove/keep, wildcards, campos aninhados `a.b`) | Lua |
| `drop` | Lua (`return -1`) |
| `mask` (com `g1..g9` no replaceExpr) | Lua (regex → Lua pattern) |
| `rename` (incl. `renameExpr`) | `content_modifier rename` ou Lua |
| `serialize` json/kvp/csv/delim | Lua |
| `serde`/Parser extract json/kvp/csv/delim/regex/grok/clf; reserialize json/kvp | parser nativo, `content_modifier` ou Lua |
| `lookup` (exact/cidr, defaults) | Lua lendo o CSV em runtime |
| `code` (JavaScript) | **tradução JS → Lua** |
| `grok` | grok expandido para regex → `extract` |
| `sampling`, `flatten`, `numerify`, `unroll`/`json_unroll`, `auto_timestamp` | Lua |
| `chain` | pipeline encadeado é expandido |
| `comment`, funções/grupos desabilitados | ignorados |
| `final: true` | respeitado (as funções seguintes são puladas, com ou sem filtro) |
| `aggregation`, `suppress`, `geoip`, `dns_lookup`, `redis`, `publish_metrics`... | **TODO** com sugestão do equivalente no Fluent Bit |

### JavaScript → Lua

Filtros, expressões de Eval e funções Code passam por um parser de JS próprio e viram Lua que emula a
semântica do JS com um runtime embutido no script:

- igualdade frouxa (`==`), truthiness (`''`, `0`, `null`), `+` concatenando ou somando, `??`, `?.`, ternário;
- `includes`, `startsWith`, `split`, `replace`/`replaceAll` (com regex, `$1` ou função), `match`, `test`,
  `substring`, `slice`, `trim`, `padStart`, `toFixed`, `map`/`filter`/`reduce`/`join`, `JSON.parse`/`stringify`,
  `Object.keys`, `parseInt`, `Math.*`, template strings, arrays indexados a partir de 0, `.length`;
- `let`/`const`/`var`, `if`/`else`, `for`, `for...of`, `for...in`, `while`, `switch`, `try/catch`, funções e arrow
  functions, `delete`, `++`, `+=`, `||=`, `??=`;
- `C.Time.strftime`, `C.Net.cidrMatch`, `C.Net.isPrivate`, `C.Encode/Decode.base64`, `C.vars.*`, `C.env.*`;
- atribuir `_time` muda o timestamp do registro no Fluent Bit.

**Regex dentro do Lua:** o Lua do Fluent Bit não tem regex, só *patterns*. O conversor traduz o
subconjunto que cabe em patterns (classes, quantificadores, `{n,m}`, grupos de captura, `\b`, `/i`) e expande
alternâncias (`a|b`) e grupos opcionais em variantes. Quando a regex não cabe (lookahead, backreference,
quantificador sobre grupo de captura), a função vira TODO. Sempre que possível, a regex fica num processor
nativo (Onigmo), que não tem essa limitação.

Cada função roda em `pcall`: um erro de runtime loga `[cribl2fb] erro em '<pipeline #n função>'` (no
máximo 5 vezes por função) e o evento segue, como no Cribl.

## Limitações conhecidas

- Rotas **não-final** (Cribl clona o evento para várias rotas): só a primeira rota que casa recebe o
  evento. Vai como TODO, com a sugestão de usar `rewrite_tag` com `keep=true`.
- `regex_extract` com `/g` (várias ocorrências) e `_NAME_`/`_VALUE_` dinâmicos.
- Syslog TCP com octet-counting: o input `tcp` separa eventos por linha.
- Funções com estado (aggregation, suppress, dynamic_sampling).
- Hash (`C.Mask.md5/sha256`) e `C.Lookup` dentro de Code.
- Credenciais, TLS e autenticação dos destinations não são copiados. Os tokens viram `${VARIAVEL}`.

## Testes

```bash
pip install -e '.[test]'
pytest
```

- `test_luagen_diff.py`: **testes diferenciais**. A mesma expressão ou código JS roda no Node (referência) e,
  traduzida, no LuaJIT, e os resultados são comparados. Precisa de `node` e `luajit`.
- `test_functions.py`: cada função do Cribl convertida e executada em LuaJIT.
- `test_fixtures.py`: conversão dos exports de exemplo (single instance, distribuído com pack).
- `test_integration_fluentbit.py`: roda a configuração gerada num **Fluent Bit real** (Docker,
  `fluent/fluent-bit:latest`). Troca os inputs de rede por `dummy` com amostras e confere a saída de cada
  destination.

Os testes que dependem de `luajit`, `node` ou `docker` são pulados automaticamente quando a ferramenta não
está instalada.

## Skill de LLM

[`skill/cribl-to-fluentbit/SKILL.md`](skill/cribl-to-fluentbit/SKILL.md) descreve o mesmo processo de
migração como instruções para outra ferramenta de IA, com o runtime Lua e um exemplo de entrada e saída em
`references/`.
