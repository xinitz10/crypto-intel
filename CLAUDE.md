# CLAUDE.md — memória do projeto crypto-intel

Leia isto no início de cada sessão. Atualize ao fim de cada sessão (status, decisões, próximos passos).

## O projeto
Sistema de inteligência de mercado e trading quantitativo de cripto. Binance **spot**, long/flat, sem alavancagem, até R$ 10 mil em três sleeves (longo 20%, médio 40%, curto 40%). Orçamento zero para dados e IA (camada LLM desligada). Especificação completa: `docs/SPEC.md` (fonte da verdade, junto com `configs/base.yaml` e `docs/DECISIONS_LOG.md`).

## Regras que nunca mudam
- Risco tem veto. Falhar fechado. Nada roda em real por padrão. Nenhum LLM envia ordens.
- Mesmo código em backtest, paper e live: só mudam `Clock`, `MarketDataSource`, `Broker`.
- Point-in-time: decisões usam `available_time`. Proibido `datetime.now()` fora de `core/clock.py` (ruff TID251).
- Dinheiro e quantidades em `Decimal` (ledger, risco, ordens); float só em features/pesquisa.
- Estratégias emitem `Signal`; não importam `execution` nem `portfolio` (import-linter).
- Nunca inventar dados, endpoints ou resultados. Verificar APIs na documentação oficial.
- Perguntar antes de: serviço pago, mudar limites de risco, alavancagem/derivativos/operação real, apagar dados, mudança grande de arquitetura.

## Idioma
Docs, relatórios, UI e conversa em pt-BR. Código e identificadores em inglês.

## Comandos
```bash
uv sync --frozen            # ambiente
make check                  # ruff + format + pyright strict + import-linter + pytest
make audit                  # pip-audit
uv run ci config check      # valida configs/base.yaml e imprime config_hash
docker compose up -d postgres
```

## ADRs aceitas (2026-12-08)
- 0001 Registrar decisões em ADRs
- 0002 Engine própria orientada a eventos (reavaliar NautilusTrader no fim da Fase 2)
- 0003 Parquet + DuckDB (pesquisa) e PostgreSQL (operação); sem Redis/Timescale no MVP
- 0004 Monólito modular + APScheduler; processos ingest/engine/ui/postgres no Compose
- 0005 CCXT para operação; downloader próprio para data.binance.vision
- 0006 Python 3.12, uv, pydantic v2, ruff, pyright strict, pytest, hypothesis, import-linter

## Decisões do Fellipe (ver docs/DECISIONS_LOG.md)
- DD total de 15% vale para médio + curto; sleeve longo tem limite próprio.
- Teto de R$ 35 mil/mês em vendas: só alertas (70% e 90%), sem bloqueio.
- Sleeve longo fica na Binance. A conta tem posições pessoais: isolar o capital alocado (subconta recomendada).
- Moeda de caixa: a definir (F0.23).

## Status
Ver `docs/PROGRESS.md`.
