# ADR-0003 — Armazenamento: Parquet + DuckDB para pesquisa, PostgreSQL para operação

- Status: Aceita (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08

## Contexto
Dois padrões de acesso bem diferentes:
1. **Pesquisa/backtest:** varreduras colunares grandes, somente leitura, reprodutíveis por snapshot.
2. **Operação:** poucas linhas, transacional, consistência forte (ordens, fills, ledger, kill switch, audit log).

Volume estimado (ARCHITECTURE §6): poucos GB em 5 anos para 15 ativos. Não há volume que justifique banco de séries temporais dedicado.

## Decisão
- **Dados de mercado e features:** Parquet particionado (`dataset/source/symbol/year/month`), lido com DuckDB e Polars. Camada `raw/` é imutável (escrita única, checksum SHA-256 por arquivo). `data_snapshot_hash` = hash do manifesto de arquivos usados num experimento.
- **Estado operacional:** PostgreSQL 16+ sem extensões no início; migrações com Alembic; ledger e ordens em `NUMERIC`.
- **Audit log:** tabela append-only (sem UPDATE/DELETE por permissão de role) + exportação diária em JSONL.
- **Sem Redis e sem TimescaleDB** no MVP.

## Alternativas
| Opção | Prós | Contras |
|---|---|---|
| Tudo em Postgres + Timescale | Um só sistema | Pesquisa colunar pior; snapshots reprodutíveis mais difíceis; mais operação |
| QuestDB/ClickHouse | Muito rápidos para ticks | Desproporcional ao volume; mais um serviço |
| Só Parquet (sem Postgres) | Simples | Sem transações para OMS/ledger; recuperação após falha frágil |

## Consequências
- Dois mecanismos de persistência, com fronteira clara: o engine lê histórico do Parquet e escreve estado no Postgres.
- Reavaliar Timescale se o engine precisar consultar séries recentes no Postgres com frequência (gatilho: consulta > 200 ms p95 ou > 50 GB).
- Backups: `pg_dump` diário + cópia do diretório Parquet (rsync/restic) para storage externo na Fase 8.
