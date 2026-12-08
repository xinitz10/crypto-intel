# crypto-intel

Sistema de inteligência de mercado e trading quantitativo de criptoativos (Binance spot, BRL).

> **Aviso:** nenhum sistema garante lucro. Nada roda com dinheiro real por padrão.

- Especificação: [`docs/SPEC.md`](docs/SPEC.md)
- Arquitetura: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · ADRs: [`docs/adr/`](docs/adr/)
- Roadmap: [`docs/ROADMAP.md`](docs/ROADMAP.md) · Progresso: [`docs/PROGRESS.md`](docs/PROGRESS.md)
- **Primeira vez? Comece por [`docs/GUIA_INICIANTE.md`](docs/GUIA_INICIANTE.md).**

## Começando (WSL2 / Linux)

1. Instale o `uv` (https://docs.astral.sh/uv/getting-started/installation/).
2. Rode:

```bash
uv sync --frozen                 # cria .venv com versões fixadas
uv run pre-commit install
cp .env.example .env             # edite a senha do Postgres
uv run ci config check           # valida configs/base.yaml
make check                       # lint + tipos + contratos + testes
docker compose up -d postgres    # banco operacional
```

## Comandos

| Comando | O que faz |
|---|---|
| `make check` | ruff, ruff format, pyright strict, import-linter, pytest |
| `make test` | só testes, com cobertura |
| `make audit` | pip-audit nas dependências fixadas |
| `uv run ci --help` | CLI do projeto |
