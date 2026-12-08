# ADR-0004 — Modelo de processos e orquestração: monólito modular + APScheduler

- Status: Aceita (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08

## Contexto
Uma pessoa, 1h por dia, VPS pequena. Precisamos de jobs agendados (backfill, incremental, relatórios, reconciliação) e de um processo de trading contínuo. Prefect e Dagster trazem UI e linhagem, mas também servidor, banco e operação extra.

## Decisão
- Código num único pacote Python (`crypto_intel`), **monólito modular** com fronteiras impostas por `import-linter`.
- Processos em Docker Compose: `ingest` (APScheduler + asyncio), `engine` (asyncio; um por modo), `ui` (Streamlit), `postgres`.
- Comunicação entre `ingest` e `engine` por armazenamento (Parquet/Postgres) e, para tempo real, o `engine` assina seus próprios WebSockets de mercado (sem barramento externo).
- Cada job é idempotente, registra execução em `job_runs` e alerta em falha.

## Alternativas
| Opção | Prós | Contras |
|---|---|---|
| Prefect 3 / Dagster | UI, retries, linhagem | Mais serviços e memória; curva de aprendizado; excesso para ~10 jobs |
| cron + scripts | Mínimo | Sem estado, sem retries, observabilidade ruim |
| Microsserviços + Redis Streams | Escala | Complexidade sem necessidade |

## Consequências
- Gatilho para migrar para Prefect/Dagster: mais de ~15 jobs com dependências, ou necessidade de backfills parametrizados frequentes com UI.
- Um processo `engine` por modo evita que paper e live compartilhem estado.
