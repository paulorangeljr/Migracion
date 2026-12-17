# Relatório de migração Cribl → Fluent Bit

Origem: `cribl_home` · 4 pipelines · 6 rotas · 5 sources · 4 destinations · 0 packs

| Nível | Quantidade |
|---|---|
| 🔴 TODO (ação manual necessária) | 3 |
| 🟡 Avisos (aproximações) | 0 |
| 🔵 Informações | 5 |

## Inputs gerados

- **syslog:in_syslog:udp** → `udp` porta 9514, tag `cribl.in_syslog_udp`, 13 etapas, outputs: splunk
- **syslog:in_syslog:tcp** → `tcp` porta 9514, tag `cribl.in_syslog_tcp`, 13 etapas, outputs: splunk
- **raw_udp:in_udp_fw** → `udp` porta 9520, tag `cribl.in_udp_fw`, 13 etapas, outputs: es
- **tcp:in_tcp_app** → `tcp` porta 9530, tag `cribl.in_tcp_app`, 9 etapas, outputs: es

## 🔴 TODO (ação manual necessária)

- **app_json #4 code**: função 'C.Mask.md5' não tem equivalente automático

  ```
  __e.user_hash = C.Mask.md5(__e.user);
  ```
- **app_json #5 aggregation**: função 'aggregation' não tem tradução automática: agregações (use o processor 'sql' ou log_to_metrics do Fluent Bit)

  ```
  timeWindow: 10s
  aggregations:
  - count()
  ```
- **output splunk**: defina o token HEC (splunk_token) — use variável de ambiente ${SPLUNK_HEC_TOKEN}

## 🔵 Informações

- **syslog_auth #1 regex_extract**: Cribl 'overwrite: false' cria arrays quando o campo já existe; o Fluent Bit sobrescreve o valor
- **syslog_auth #2 code**: Código JS traduzido para Lua automaticamente: revise o resultado
- **firewall #3 regex_extract**: Cribl 'overwrite: false' cria arrays quando o campo já existe; o Fluent Bit sobrescreve o valor
- **firewall #6 lookup**: lookup 'ports.csv' é lido em runtime de /fluent-bit/etc/cribl/lookups/ports.csv; copie o CSV para lá
- **input cribl_internal**: source interno do Cribl 'cribl' ignorado

## Como rodar

```bash
docker run --rm -v $PWD/cribl_home_out:/fluent-bit/etc/cribl -p 514:514/udp fluent/fluent-bit:latest -c /fluent-bit/etc/cribl/fluent-bit.yaml
```

Os scripts Lua são referenciados de forma relativa ao diretório do `fluent-bit.yaml`.
