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

## Como trabalhar com o Fellipe (perfil: iniciante em programação E em mercado)
- Explique cada conceito novo de programação e de mercado na primeira vez que aparecer, em 2 a 4 frases simples (ex.: o que é um commit, um teste, o CI, um drawdown).
- Toda entrega termina com **"Como verificar"**: comandos prontos para copiar e colar, o que deve aparecer na tela e o que fazer se algo der errado.
- Não peça para ele ler ou revisar código. Mostre evidência: saída de comandos, relatórios, gráficos.
- Decisões técnicas: recomende uma opção e explique a consequência prática, sem jargão. Pergunte só o que depende dele (dinheiro, risco, custo).
- Mudanças pequenas e frequentes; uma coisa por vez.
- Guia de ambiente e glossário: `docs/GUIA_INICIANTE.md` (mantenha atualizado).

## Idioma
Docs, relatórios, UI e conversa em pt-BR. Código e identificadores em inglês.

## Comandos
```bash
uv sync --frozen            # ambiente
make check                  # ruff + format + pyright strict + import-linter + pytest
make audit                  # pip-audit
uv run ci config check      # valida configs/base.yaml e imprime config_hash
uv run ci kill status       # botão de emergência (acionar / reset / drill: docs/runbooks/kill_switch.md)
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
- Caixa e pares em USDT, com monitor de depeg (2026-12-08).
- Perfil de programação alterado para iniciante (2026-12-08).
- Máximo de 20% de uma subcarteira em qualquer ativo (2026-12-08, DECISIONS_LOG #13).
- Limites novos do motor de risco (seção `risco:` do base.yaml): aprovados em 2026-12-14 (DECISIONS_LOG #14).
- F0.21 fechado com o contador (2026-12-15, DECISIONS_LOG #15): Binance Brasil no regime nacional (isenção R$ 35 mil/mês); o teto soma robô + pessoal; trocas por USDT contam como venda (conservador).
- Isolar o capital (F0.23) vai para o portão da Fase 8: Binance Brasil não tem subconta; antes do real, chave só para negociar e sem saque (DECISIONS_LOG #16). Fase 0 fechada.
- F4.12 decidido (2026-12-15, DECISIONS_LOG #18): 2 semanas de paper no PC do Fellipe; VPS só antes do pré-real, com nova aprovação de custo. Desligar o PC: volta certo segue a contagem, volta errado reinicia no dia 1 (#17).
- Fellipe autorizou construir sem pedir permissão a cada passo (2026-12-13); continuam valendo as perguntas obrigatórias acima (dinheiro, limites de risco, real).
- Autorização permanente (2026-12-16, DECISIONS_LOG #19): seguir sempre com o recomendado, inclusive juntar PRs e aprovar fichas; perguntar só o imprescindível (dinheiro, risco, real, apagar dados, arquitetura grande, contas/chaves/termos).
- Trabalho contínuo (2026-12-17, DECISIONS_LOG #21): emendar um passo no outro sem esperar "avance"; escolher sozinho o próximo passo recomendado, aprofundando com qualidade. As perguntas obrigatórias da #19 continuam.

## Status
Ver `docs/PROGRESS.md`.

## Quadro do robô (Habblaud)
O Fellipe acompanha o projeto pelo painel "Quadro do robô" do Habblaud, que lê `docs/STATUS.json` no GitHub (branch `main`). Em todo PR que muda o andamento (entrega concluída, fase nova, pendência dele criada ou resolvida), atualize também `docs/STATUS.json`: `updated`, `headline` (uma frase simples), o `state` das fases, `waiting` (o que depende dele, em palavras simples), `next` (3 a 5 próximos passos) e `recent` (as 5 últimas entregas, a mais nova primeiro). Sem jargão: explique siglas no próprio texto.
