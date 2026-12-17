# Relatório de migração Cribl → Fluent Bit

Origem: `distributed` · 1 pipelines · 2 rotas · 1 sources · 2 destinations · 1 packs

| Nível | Quantidade |
|---|---|
| 🔴 TODO (ação manual necessária) | 0 |
| 🟡 Avisos (aproximações) | 0 |
| 🔵 Informações | 1 |

## Inputs gerados

- **raw_udp:in_udp** → `udp` porta 9600, tag `cribl.in_udp`, 5 etapas, outputs: archive, errors (roteamento dinâmico via rewrite_tag)

## 🔵 Informações

- **pk_pipe #1 regex_extract**: Cribl 'overwrite: false' cria arrays quando o campo já existe; o Fluent Bit sobrescreve o valor

## Como rodar

```bash
docker run --rm -v $PWD/distributed_out:/fluent-bit/etc/cribl -p 514:514/udp fluent/fluent-bit:latest -c /fluent-bit/etc/cribl/fluent-bit.yaml
```

Os scripts Lua são referenciados de forma relativa ao diretório do `fluent-bit.yaml`.
