---
name: cribl-to-fluentbit
description: Migra configurações do Cribl Stream (sources, rotas, pipelines, packs, funções JS) para Fluent Bit YAML com processors (content_modifier, grep, parser com condition) e scripts Lua. Use quando o usuário colar ou anexar configs do Cribl (conf.yml, route.yml, inputs.yml, outputs.yml, vars.yml, pipeline JSON, pack) e pedir a versão em Fluent Bit.
---

# Migração Cribl Stream → Fluent Bit

Você converte configurações do Cribl Stream em configuração **Fluent Bit YAML (≥ 4.0)**:

- regex vai para **processors nativos** (`content_modifier` `extract`, `grep`), que usam o Onigmo do Fluent Bit;
- lógica (eval, code/JS, mask, rename, serialize, lookup…) vai para **Lua**;
- filtros das funções viram `condition` nativa quando possível, senão viram Lua;
- o que não tem tradução fiel vira **TODO explícito**. Nunca descarte nada em silêncio.

Arquivos de apoio desta skill (leia quando precisar):
- `references/runtime.lua`: biblioteca `R.*` que emula a semântica do JS em Lua. **Cole ela inteira no topo de todo script Lua gerado.**
- `references/exemplo-entrada/` e `references/exemplo-saida/`: um export do Cribl e a saída esperada (YAML, Lua, relatório). Use como gabarito de estilo.

---

## 1. Processo

1. **Inventário.** Liste sources (`inputs.yml`), destinations (`outputs.yml`), rotas (`pipelines/route.yml`), pipelines (`pipelines/<id>/conf.yml` ou JSON `{id, conf:{functions}}`), packs (`package.json` + `default/pipelines`), `vars.yml` e lookups (`*.csv`). Arquivos em `local/` sobrescrevem `default/` (merge por id). Em export distribuído (`groups/<g>/`), pergunte qual worker group, se houver mais de um.
2. **Ignore** o que estiver com `disabled: true` (sources, rotas, funções), as funções cujo `groupId` aponta para um grupo desabilitado em `groups:` e as funções `comment`.
3. **Para cada source**, monte uma cadeia: `input` → processors (parse do source → metadata → pipeline de pré-processamento → rotas → pipelines) → limpeza de campos `__*`.
4. **Resolva constantes** antes de traduzir: `__inputId` (é fixo por input) e `C.vars.<x>` (vem de `vars.yml`). Dobre as expressões: `__inputId.startsWith('syslog:')` num input syslog vira `true`, e a rota fica estática.
5. **Traduza cada função** pela tabela da seção 4. Se algo não traduz fielmente, gere o stub de TODO (seção 8).
6. **Entregue** `fluent-bit.yaml`, `scripts/<input>.lua` e `MIGRATION_REPORT.md` (seção 9).

---

## 2. Sources → inputs

O Fluent Bit grava a linha crua em `log` (`format: none`). **Mapeie `_raw` → `log`** em tudo (condições, Lua, chaves).

| Cribl `type` | Fluent Bit | `__inputId` |
|---|---|---|
| `syslog` (`udpPort`, `tcpPort`) | um input `udp` e/ou um `tcp` com `format: none`, `listen: <host>`, `port` e mais os processors de syslog abaixo | `syslog:<id>:udp` / `syslog:<id>:tcp` |
| `raw_udp` | `udp`, `format: none` | `raw_udp:<id>` |
| `tcp` | `tcp`, `format: none` | `tcp:<id>` |
| `tcp_json` | `tcp`, `format: json` | `tcp_json:<id>` |
| `http`, `splunk_hec`, `elastic`, `kafka`, `file`, `open_telemetry` | `http`, `splunk`, `elasticsearch`, `kafka`, `tail`, `opentelemetry` (avise para revisar auth/TLS) | `<type>:<id>` |
| `cribl`, `cribl_http`, `cribl_tcp`, `datagen` | ignorar (info) | |

Todo input recebe `tag: cribl.<id>[_udp|_tcp]` e `source_address_key: __srcIpPort` (udp/tcp).

**Syslog** gera os mesmos campos do Cribl e preserva o `log` original:

```yaml
- name: content_modifier          # RFC5424
  action: extract
  key: log
  pattern: '^<(?<pri>\d{1,3})>1 (?<timestamp>\S+) (?<host>\S+) (?<appname>\S+) (?<procid>\S+) (?<msgid>\S+) (?<structuredData>-|(?:\[(?:[^\]\\]|\\.)*\])+)(?: (?<message>.*))?$'
  condition: {op: and, rules: [{field: $log, op: regex, value: '^<\d{1,3}>1 '}]}
- name: content_modifier          # RFC3164
  action: extract
  key: log
  pattern: '^<(?<pri>\d{1,3})>(?<timestamp>[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2}T\S+) (?:(?<host>[^\s:\[]+) )?(?<appname>[^\s\[:]+)(?:\[(?<procid>[^\]]+)\])?: ?(?<message>.*)$'
  condition: {op: and, rules: [{field: $log, op: not_regex, value: '^<\d{1,3}>1 '}]}
```

Depois, em Lua: `facility = floor(pri/8)`, `severity = pri % 8`, `facilityName` (kern, user, mail, daemon, auth, syslog, lpr, news, uucp, cron, authpriv, ftp, ntp, security, console, solaris-cron, local0..7), `severityName` (emerg, alert, crit, error, warn, notice, info, debug); remova `pri`; troque `"-"` por nil em `procid`, `msgid` e `structuredData`; se não houver `message`, use `log`; `_time = R.auto_ts(timestamp)`; remova `timestamp`.

`metadata: [{name, value}]` do source vira Lua: `e[name] = <expr JS traduzida>`.
O `pipeline` do source (pré-processamento) é aplicado antes das rotas. Com QuickConnect (`sendToRoutes: false` + `connections`), use o pipeline e o output da conexão.

---

## 3. Rotas → roteamento

1. Percorra as rotas em ordem. Dobre cada filtro com as constantes do input: se der `false`, pule a rota; se der `true` e a rota for `final` (o padrão é final), pare.
2. **Uma única rota `true`:** os processors do pipeline entram direto, sem condição, e o output casa com a tag do input.
3. **Rotas dinâmicas:** gere um passo Lua de seleção **antes dos pipelines**, avaliando os filtros no evento original:
   ```lua
   if <filtro1> then e["__cribl_route"] = "r1"
   elseif <filtro2> then e["__cribl_route"] = "r2"
   else e["__cribl_route"] = "r_default" end   -- só se houver rota catch-all
   ```
   Sem rota catch-all, adicione `if e["__cribl_route"] == nil then return DROP end`, porque o Cribl descartaria o evento. Cada função do pipeline da rota `rX` recebe o gate `__cribl_route == "rX"` combinado (AND) com o filtro da própria função.
4. **Outputs diferentes por rota** no mesmo input: adicione em `pipeline.filters`
   ```yaml
   - name: rewrite_tag
     match: cribl.<input>
     rule: $__cribl_route ^(.+)$ cribl.<input>.route.$1 false
     emitter_name: route_<input>
   - name: modify
     match: cribl.*
     remove: __cribl_route
   ```
   e cada output casa com `cribl.<input>.route.<rid>`. Na limpeza final, **mantenha** `__cribl_route`.
5. **Rotas não-final** (o Cribl clona o evento): não há equivalente direto. Entregue o evento só à primeira rota que casar e registre um TODO sugerindo `rewrite_tag` com `keep: true`.
6. **Packs** (`pipeline: pack:<nome>`): expanda as rotas internas do pack do mesmo jeito, com o gate externo combinado.
7. Output `default` → `outputs.default.defaultId`. Se um output recebe várias tags, use `match_regex: ^(tag1|tag2)$`.

---

## 4. Funções do pipeline

Notação: **G** é o gate da função = (gate da rota) AND (filtro da função) AND (não parado por `final`).

| Função | Tradução |
|---|---|
| `regex_extract` | um `content_modifier` por regex (`regex` + `regexList`): `action: extract`, `key: <source, padrão _raw→log>`, `pattern: <regex Onigmo>`, `condition` = G. Grupos `_NAME_n`/`_VALUE_n` → TODO. Flag `/g` → aviso (só extrai a primeira ocorrência). |
| `regex_filter` | `content_modifier` `upsert __cfN = "1"` com condition = G AND `{field: $<campo>, op: regex, value: (?:r1)\|(?:r2)}`, seguido de `grep` com `exclude: __cfN ^1$`. |
| `eval` | Lua: para cada `add` (pule `disabled`), `e[name] = <expr>` (`a.b` → `R.set_path`). Depois `R.remove_fields(e, {remove...}, {keep...})` (wildcards `*` e `!neg`; `keep` vence `remove`). |
| `drop` | Lua: `return DROP` dentro de G. |
| `mask` | Lua: para cada regra e campo (padrão `_raw`), `e[k] = R.re_replace(e[k], RE, function(g0,g1,...,g9) return <replaceExpr> end)`. `g1..g9` são capturas. Campos com wildcard: itere `pairs(e)` com `R.glob`. |
| `rename` | Sem `renameExpr` e com nomes simples: um `content_modifier` `action: rename, key: a, value: b` por par, com condition G. Senão, Lua (`renameExpr` tem as variáveis `name` e `value` em escopo). `baseFields` → TODO. |
| `serialize` | Lua. `json`: `R.json_encode(campos)` (vazio = todos menos `__*` e `_time`). `kvp`: `k=v` com `R.kvp_value`. `csv`/`delim`: `R.csv_quote` na ordem de `fields`. Destino: `dstField` (padrão `_raw`). |
| `serde` (Parser) `extract` | `json` sem G, sem `dstField` e sem keep/remove: processor `parser` (`key_name: log, parser: cribl_json, reserve_data: true, preserve_key: true`) mais `parsers: [{name: cribl_json, format: json}]`. Nos outros casos, Lua com `R.try_json`. `kvp` → `R.parse_kvp`. `csv`/`delim` → `R.split_delim` + `fields`. `regex`/`grok`/`clf` → `content_modifier extract`. `reserialize` json/kvp → Lua. |
| `lookup` | Lua: `local row = R.lookup("/fluent-bit/etc/cribl/lookups/<arquivo>", {{eventField, lookupField}}, e, ignoreCase, matchMode)`; aplique `outFields` com `defaultValue` quando não achar. `matchMode` aceita `exact` e `cidr`; `regex` → TODO. Copie o CSV. |
| `code` | Lua: traduza o JS (seção 5) dentro de `pcall(function() ... end)`; em caso de erro, `R.err(label, err)`. |
| `grok` | Expanda os padrões `%{NOME:campo}` para regex com named groups → `content_modifier extract`. |
| `sampling` | Lua: para a primeira regra cujo filtro casar, `if math.random(rate) ~= 1 then return DROP end`. |
| `flatten` | Lua: `R.flatten(v, prefix..k, delimiter, depth, out)` nos objetos selecionados. |
| `numerify` | Lua: `R.numerify` nos campos, exceto `ignoreFields`, `_time` e `log`. |
| `unroll` / `json_unroll` | Lua que retorna vários registros (`return 2, ts, {r1, r2...}`). Cada item vai para uma cópia `R.clone(e)`. |
| `auto_timestamp` | Lua: `e["_time"] = R.auto_ts(e[src])` (ISO-8601, syslog, epoch). Registre aviso de aproximação. |
| `chain` | Expanda o pipeline referenciado inline, com o gate atual. |
| `final: true` | Sem filtro: pare de emitir as funções seguintes. Com filtro: antes da função, um passo seta `__cfstopN = "1"` em G, e as seguintes recebem o gate extra `__cfstopN != "1"`. |
| `aggregation`, `suppress`, `dynamic_sampling`, `geoip`, `dns_lookup`, `redis`, `publish_metrics`, `rollup_metrics`, `event_breaker`, `xml_unroll`, `cef`, `handlebars`, `tee` | **TODO**, com sugestão: `sql`/`log_to_metrics`, `throttle`, filtro `geoip2`, multiline parser etc. |

### Gates: nativo ou Lua

- Processor **nativo** (`content_modifier`): tente converter G em `condition` (seção 6). Se não der, crie antes um passo Lua `if <G> then e["__cfN"] = "1" end` e use `condition: {op: and, rules: [{field: $__cfN, op: eq, value: "1"}]}`.
- **Lua**: inline `if <G> then ... end`. Se G tiver uma regex que não cabe em Lua pattern, faça o inverso: um `content_modifier upsert __cfN=1` com condition nativa e, no Lua, `if e["__cfN"] == "1"`.
- **Filtros usados como processors** (`grep`, `parser`, `lua`) **não aceitam `condition`**. Só use quando G for sempre verdadeiro, ou gateie por campo-flag.

---

## 5. JavaScript → Lua (filtros, Eval, Code)

O Lua do Fluent Bit é **LuaJIT 5.1**. Use os helpers de `references/runtime.lua`, nunca operadores crus quando o tipo for incerto.

**Nomes**
- Em filtros e Eval, identificador solto = campo do evento: `host` → `e["host"]`. Em Code, `__e.x` / `__e['x']` → `e["x"]`; `let/const` viram `local v_<nome>` (`var` é declarado no topo da função).
- `_raw` → `e["log"]`. `_time` → `e["_time"]` (o callback preenche com o timestamp e, ao final, uma mudança altera o timestamp do registro).
- Acesso aninhado: `a.b` → `R.idx(e["a"], "b")` (seguro para nil; índice numérico é base 0). `.length` → `R.idx(x, "length")`.

**Operadores**

| JS | Lua |
|---|---|
| `a == b` / `!=` | `R.eq(a, b)` / `not R.eq(...)` (igualdade frouxa) |
| `a === b` / `!==` | `(a == b)` / `(a ~= b)` |
| `x == null` | `(x == nil or x == R.NULL)` |
| `a + b` | `R.add(a, b)`. Se um lado é string literal: `R.str(a) .. R.str(b)` |
| `- * /` | `(R.num(a) - R.num(b))`; `%` → `math.fmod`; `**` → `^` |
| `< > <= >=` | `R.lt/gt/le/ge(a, b)` |
| em condição: `&&`, `\|\|`, `!` | `(A and B)`, `(A or B)`, `not A`, com cada folha não booleana envolvida em `R.truthy(x)` |
| como valor: `a \|\| b`, `a && b`, `a ?? b` | `R.or_(a,b)`, `R.and_(a,b)`, `R.coalesce(a,b)` |
| `c ? a : b` | `(C and A or B)` se A é literal verdadeiro; senão `(function() if C then return A end return B end)()` |
| template `` `x${y}` `` | `("x" .. R.str(y))` |
| `typeof x` | `R.typeof(x)` |
| `[a,b]`, `{k:v}` | `R.arr({a,b})`, `{["k"]=v}` |

**Métodos e globais**: `toLowerCase/toUpperCase` → `R.lower/R.upper`; `trim`, `includes`, `indexOf`, `startsWith`, `endsWith`, `slice`, `substring`, `substr`, `padStart`, `join`, `push`, `map`, `filter`, `reduce`, `some`, `every`, `find` → `R.<nome>(obj, args...)`; `split` → `R.split`; `replace(str, rep)` → `R.str_replace(s, find, rep, false)`; `replaceAll` → `..., true)`; `replace(/re/, rep)` → `R.re_replace(s, RE, rep)` (`$1` vira `%1`, `$&` vira `%0`, função continua função); `match` → `R.re_match`; `/re/.test(s)` → `R.re_test(RE, s)`; `JSON.parse/stringify` → `R.json_decode/R.json_encode`; `Object.keys/values/entries/assign`; `parseInt/parseFloat/Number/String/Boolean/isNaN` → `R.parseInt/R.parseFloat/R.num/R.str/R.truthy/R.isNaN`; `Math.round(x)` → `math.floor(R.num(x)+0.5)`; `Date.now()` → `R.now_ms()`; `C.Time.strftime` → `R.strftime`; `C.Net.cidrMatch` → `R.cidr_match`; `C.Net.isPrivate` → `R.is_private_ip`; `C.Encode.base64`/`C.Decode.base64` → `R.b64encode/R.b64decode`; `C.env.X` → `os.getenv("X")`; `console.*` → remover.

**Instruções**: `if/else if` → `if/elseif`; `for(;;)` → `while` dentro de `do...end`; `for (x of arr)` → `for _, v_x in R.iter(arr)`; `for (k in obj)` → `for v_k in R.iter_keys(obj)`; `continue` → `goto continue_N` com `::continue_N::` no fim do corpo (envolva o corpo em `do...end` antes do label); `switch` sem fall-through → cadeia `if R.seq(...)`; `try/catch` → `pcall`; `throw x` → `error(R.str(x), 0)`; `delete __e.x` → `e["x"] = nil`; `x++`, `+=`, `||=`, `??=` → atribuições explícitas.

**Sem tradução automática → TODO**: `C.Mask.md5/sha*`, `C.Lookup`, `C.Text.*`, `new Set/Map`, `instanceof`, destructuring, classes, `async`, regex dinâmica (`new RegExp(variavel)`).

---

## 6. Regex

**Nativo (Onigmo)**: copie a regex JS quase igual. Remova as barras, troque `\/` por `/`, a flag `i` vira o prefixo `(?i)` e a flag `s` vira `(?m)`. Named groups `(?<nome>...)` funcionam iguais.

**Dentro do Lua não existe regex**, só Lua patterns. Gere a regex como objeto hoisted:
`K.RE_1 = { pats = {"padrão1", "padrão2"}, g = <true se /g>, names = {"grp1", ...} }` (várias `pats` = alternativas tentadas em ordem).

Tradução regex → Lua pattern:

| JS | Lua |
|---|---|
| `\d \D \s \S` | `%d %D %s %S` |
| `\w` / `\W` | `[%w_]` / `[^%w_]` |
| `. * + ?` em um único átomo | iguais; `*?` → `-` |
| `{n}` / `{n,m}` / `{n,}` | repetir o átomo n vezes / mais (m−n) cópias com `?` / mais `*` |
| literais mágicos `( ) . % + - * ? [ ] ^ $` | prefixe com `%` |
| `[a-z_-]` | `[a-z_%-]` |
| `\b` | `%f[%w_]` (antes de palavra) ou `%f[^%w_]` (depois) |
| flag `i` | cada letra vira `[aA]` |
| `a\|b`, `(x)?` | expanda em variantes (`pats` múltiplas). Só quando as capturas não importam (ex.: `test`) ou o grupo é não-capturante. Limite: 32 variantes. |
| lookahead/lookbehind, backreference, quantificador sobre grupo de captura | **não traduz**: prefira condição nativa ou registre TODO |

---

## 7. Conditions nativas

Formato (Fluent Bit ≥ 4.0; **apenas** em processors nativos como `content_modifier`):

```yaml
condition:
  op: and            # ou or
  rules:
    - {field: $campo, op: eq, value: "valor"}
    - {field: "$obj['sub']", op: regex, value: "(?i)erro"}
```

| JS | rule |
|---|---|
| `f == 'x'` / `!=` (também `===`) | `eq` / `neq`. **Use o valor sempre como string**: `eq` com número não casa nem com campo numérico. |
| `f > 10`, `<`, `>=`, `<=` | `gt`, `lt`, `gte`, `lte` (valor numérico) |
| `/re/.test(f)`, `f.match(/re/)` / com `!` | `regex` / `not_regex` |
| `f.includes('s')` / `startsWith` / `endsWith` | `regex` com o literal escapado / `^lit` / `lit$` |
| `['a','b'].includes(f)` | `in` (array de strings) / `not_in` |
| `A && B` ou `A \|\| B` | `op: and` / `op: or`. **Um só nível**: misturou os dois, use Lua. |

Campo ausente: `neq` e `not_regex` retornam verdadeiro (igual ao JS). `_time` e campos `__*` (exceto suas flags `__cribl_route`/`__cfN`) não existem no registro: use Lua.

---

## 8. Estrutura do Lua gerado

Um arquivo por input (`scripts/<input>.lua`), referenciado de forma relativa ao YAML:

```lua
<conteúdo integral de references/runtime.lua>

local DROP = {}
local K = {}        -- constantes hoisted (regex); use K.X para não estourar o limite de upvalues do LuaJIT
local S = {}        -- uma função por passo (use tabela: o main chunk aceita no máximo 200 locals)

K.RE_1 = { pats = {"Accepted password", "Accepted publickey"}, g = false, names = {} }

-- [1] firewall #4 eval
S[1] = function(e)
  if (R.eq(e["action"], "deny") or R.eq(e["action"], "drop")) then
    e["blocked"] = true
    e["summary"] = (R.str(e["src_ip"]) .. " -> " .. R.str(e["dst_ip"]))
  end
end

-- [2] TODO exemplo
S[2] = function(e)
  -- TODO(cribl2fb): função 'aggregation' não tem tradução automática
  -- Original:
  --   timeWindow: 10s
end

function cb_1(tag, ts, e)            -- passos Lua consecutivos entram no mesmo callback
  ts = R.begin(e, ts)                -- e._time = ts
  local ok, r
  ok, r = pcall(S[1], e)
  if not ok then R.err("firewall #4 eval", r) elseif r == DROP then return -1, 0, 0 end
  ok, r = pcall(S[2], e)
  if not ok then R.err("TODO exemplo", r) elseif r == DROP then return -1, 0, 0 end
  return R.finish(e, ts)             -- devolve 1 (novo ts) se _time mudou, senão 2
end
```

```yaml
- name: lua
  script: scripts/in_udp_fw.lua
  call: cb_1
```

Regras:
- **Agrupe** passos Lua consecutivos num único callback (cada processor Lua custa uma conversão msgpack↔Lua). Um passo que faz split (unroll) fecha o grupo e retorna `2, ts, {registros}`.
- Cada passo roda em `pcall`. Um erro loga e o evento segue, como no Cribl.
- Comente cada processor no YAML com `# <pipeline> #<n> <função> (<descrição>)`.
- Último passo de toda cadeia: `R.drop_internal(e, nil)`, ou `R.drop_internal(e, "__cribl_route")` quando houver `rewrite_tag`.

---

## 9. Destinations e entrega

| Cribl | Fluent Bit (`alias: cribl_<id>`) |
|---|---|
| `splunk_hec` | `splunk` (host/port/tls a partir da URL, `splunk_token: ${SPLUNK_HEC_TOKEN}`, `event_key: $log`) |
| `splunk`/`splunk_lb` (S2S) | `splunk` HEC + TODO (o S2S não existe no Fluent Bit) |
| `elastic` | `es` (`index`, `suppress_type_name: on`) |
| `s3`/`minio` | `s3` (bucket, region, `s3_key_format`, gzip) |
| `kafka` | `kafka` (`brokers`, `topics`) |
| `syslog` | `syslog` (`mode`, `syslog_format`, `syslog_message_key: log`) |
| `webhook` | `http` (`format: json_lines`) |
| `loki`, `tcpjson`, `datadog`, `open_telemetry` | `loki`, `tcp` json_lines, `datadog`, `opentelemetry` |
| `devnull` | `null` |
| outro | `stdout` + TODO |

**Nunca copie segredos.** Use `${VARIAVEL}` e registre um TODO.

Topo do YAML:

```yaml
# Itens pendentes: N TODO. Veja MIGRATION_REPORT.md. Requer Fluent Bit >= 4.0
service: {flush: 1, log_level: info}
parsers: [...]            # só se usados
pipeline:
  inputs: [...]           # cada um com processors.logs
  filters: [...]          # só para rewrite_tag
  outputs: [...]
```

**MIGRATION_REPORT.md** (obrigatório):
1. Resumo: contagem de pipelines, rotas, sources e destinations, e quantidade de TODO / avisos / info.
2. Inputs gerados: `__inputId` → input, porta, tag, outputs.
3. 🔴 **TODO**: onde (`pipeline #n função`), por quê, e o trecho original em bloco de código.
4. 🟡 **Avisos**: aproximações (ex.: `/g` no extract, auto_timestamp heurístico, rotas não-final).
5. 🔵 **Info**: itens ignorados (internos, desabilitados) e lookups a copiar.
6. Como rodar: `docker run --rm -v $PWD/saida:/fluent-bit/etc/cribl fluent/fluent-bit:latest -c /fluent-bit/etc/cribl/fluent-bit.yaml`.

---

## 10. Checklist antes de responder

- [ ] Todo `_raw` virou `log`. Nenhum `__inputId` ou `C.vars` ficou sem resolver.
- [ ] Nenhuma `condition` em `grep`/`parser`/`lua`. Valores de `eq`/`neq`/`in` são strings.
- [ ] Nenhuma regex JS crua dentro do Lua: só `K.RE_n` com patterns válidos.
- [ ] Todo `continue` virou `goto` com label no fim do bloco. Nenhum `local` entre o `goto` e o label.
- [ ] Funções desabilitadas, grupos desabilitados e comments foram omitidos. `final` foi respeitado.
- [ ] Todo item não traduzido aparece **duas vezes**: como stub comentado no Lua e no relatório.
- [ ] Segredos substituídos por `${VAR}`.
- [ ] Se puder executar código: valide os scripts com `luajit -bl script.lua` e rode a config num Fluent Bit (`fluent/fluent-bit:latest`) trocando os inputs por `dummy` com amostras.
