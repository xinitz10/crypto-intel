# PROGRESS.md

## Fase 0 — Fundação

### 0a. Planejamento — concluída (2026-12-08)
- SPEC, ARCHITECTURE, ROADMAP, ADRs 0001–0006 aprovados pelo Fellipe.
- Perguntas bloqueantes respondidas (DECISIONS_LOG.md).

### 0b. Esqueleto — em andamento
| ID | Status | Evidência |
|---|---|---|
| F0.10 repositório + estrutura | ✅ | github.com/xinitz10/crypto-intel (privado) |
| F0.11 pyproject + uv.lock (Python 3.12) | ✅ | `uv sync --frozen` |
| F0.12 ruff, pyright strict, pytest, hypothesis, pre-commit | ✅ | `make check` verde |
| F0.13 contratos import-linter | ✅ | 3 contratos; teste prova que violação quebra o build |
| F0.14 CI GitHub Actions | ✅ (aguardando 1ª execução) | `.github/workflows/ci.yml` |
| F0.15 config pydantic + config_hash | ✅ | `uv run ci config check` |
| F0.16 Clock + proibição de `datetime.now()` | ✅ | teste de arquitetura TID251 |
| F0.17 logging JSON com correlation_id | ✅ | `tests/unit/test_logging.py` |
| F0.18 Docker Compose (Postgres) | ⚠ parcial | `docker compose config` válido; **subida não testada** (sem Docker no ambiente do agente). Testar no WSL2. |
| F0.19 CLAUDE.md + PROGRESS.md | ✅ | este arquivo |
| F0.20 DATA_SOURCES.md | ⚠ v0 | fontes Binance verificadas; demais marcadas "a verificar" |
| F0.21 COMPLIANCE.md | ⚠ v0 | pontos em aberto para validar com contador |
| F0.22 taxas e filtros oficiais Binance | ⏳ | depende de chamada a `exchangeInfo`/página oficial |
| F0.23 moeda de caixa + isolamento do capital | ⏳ | decisão do Fellipe |

## Próximos passos
1. Fellipe: seguir `docs/GUIA_INICIANTE.md` (instalar o ambiente, rodar `make check` e subir o Postgres).
2. Concluir F0.20–F0.23 e fechar a Fase 0 com aprovação.
