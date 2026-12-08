# ADR-0006 — Ferramentas e convenções de código

- Status: Aceita (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08

## Decisão
- Python 3.12 (compatível com 3.13), gerenciado por `uv` com `uv.lock` versionado.
- pydantic v2 para eventos e config; `Decimal` para dinheiro e quantidades em ledger, risco e ordens; float só em features e pesquisa.
- Polars para transformações; NumPy/SciPy/statsmodels para estatística.
- `ruff` (lint + format), `pyright` em modo strict nos pacotes `core`, `risk`, `execution`, `portfolio`, e basic em `research/`.
- `pytest`, `hypothesis`, `pytest-cov` (≥ 90% em risk/execution/ledger), `import-linter`.
- `pre-commit` com ruff, pyright, gitleaks; CI no GitHub Actions com lint, tipos, testes, `pip-audit`, `gitleaks`.
- Logs estruturados JSON com `structlog`, sempre com `correlation_id`.
- Conventional Commits; branch `main` protegida; PRs pequenos.
- Proibido `datetime.now()`/`time.time()` fora de `core.clock` (regra ruff banned-api).
- Identificadores e código em inglês; docs, relatórios e UI em pt-BR.

## Consequências
- Ambiente reprodutível em WSL2 e VPS a partir de `uv sync --frozen`.
- Strict typing custa mais no início, mas é o que torna confiáveis risco, execução e contabilidade.
