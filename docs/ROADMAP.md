# ROADMAP.md — crypto-intel

> Status: **APROVADO** em 2026-12-08.
> Cada fase termina com: demonstração (saída de comandos, relatórios), limitações conhecidas, riscos, próximos passos e **sua aprovação** antes da fase seguinte.
> IDs de tarefa (`F1.03`) são usados em commits, PRs e `docs/PROGRESS.md`.
> Estimativas em dias de trabalho focado do agente + revisão sua; são ordens de grandeza, não promessas.

Legenda: **[G]** = portão que exige sua aprovação explícita · **[$]** = envolve custo e exige aprovação prévia.

---

## Fase 0 — Fundação (≈ 4–6 dias)

### 0a. Planejamento (este entregável)
| ID | Tarefa | Critério de aceite |
|---|---|---|
| F0.01 | `docs/SPEC.md` salvo verbatim | Arquivo idêntico ao enviado (só quebra de linha normalizada) |
| F0.02 | `docs/ARCHITECTURE.md` | Aprovado por você |
| F0.03 | ADRs 0001–0006 | Cada ADR com status Aceita ou Rejeitada por você **[G]** |
| F0.04 | `docs/ROADMAP.md` | Aprovado por você **[G]** |
| F0.05 | Respostas às perguntas bloqueantes registradas em `docs/DECISIONS_LOG.md` | Todas respondidas ou explicitamente adiadas |

### 0b. Esqueleto (só depois do portão 0a)
| ID | Tarefa | Critério de aceite |
|---|---|---|
| F0.10 | Criar repositório git privado e estrutura da SPEC §5.4 | `git log` com commit inicial; árvore igual à §5.4 |
| F0.11 | `pyproject.toml` + `uv.lock` (Python 3.12), dependências mínimas fixadas | `uv sync --frozen` funciona do zero em WSL2 |
| F0.12 | ruff, pyright strict, pytest, hypothesis, import-linter, pre-commit | `pre-commit run --all-files` passa |
| F0.13 | Contratos do import-linter (domínio não importa adapters) | Teste falha se `strategies` importar `execution.adapters` (verificado com um import proposital) |
| F0.14 | CI GitHub Actions: lint, tipos, testes, `pip-audit`, `gitleaks` | Pipeline verde no primeiro PR |
| F0.15 | `core.config`: modelos pydantic para os parâmetros da SPEC §0 + `configs/base.yaml` + `config_hash` | Config inválida falha com mensagem clara; hash estável entre execuções |
| F0.16 | `core.clock`: `Clock` port, `SystemClock`, `SimulatedClock`; regra ruff que proíbe `datetime.now()` fora dele | Teste de lint quebra ao introduzir `datetime.now()` em outro módulo |
| F0.17 | Logging estruturado JSON (`structlog`) com `correlation_id` | Log de exemplo em JSON com os campos obrigatórios |
| F0.18 | Docker Compose: `postgres` + serviço `app` (placeholder) + `compose.override.yaml` de dev | `docker compose up` sobe e o healthcheck passa |
| F0.19 | `CLAUDE.md` (memória do projeto) e `docs/PROGRESS.md` | Contém resumo, convenções, comandos, ADRs aceitas, status das fases |
| F0.20 | `docs/DATA_SOURCES.md`: cada fonte da SPEC §6.1 com disponibilidade, limites, preço e termos atuais + conjunto inicial gratuito + o que ficou de fora e o impacto | Cada linha com link oficial e data de verificação; nenhum dado inventado |
| F0.21 | `docs/COMPLIANCE.md` v0: enquadramento da Binance no Brasil, Res. BCB 519/520/521, Receita (IN 1.888, Lei 14.754, isenção mensal), stablecoins | Pontos em aberto marcados para validar com contador |
| F0.23 | Definir moeda de caixa e separação do capital alocado das posições pessoais existentes (subconta Binance recomendada) | Decisão registrada em `DECISIONS_LOG.md` |
| F0.22 | Confirmar taxas spot atuais (VIP 0, desconto BNB) e filtros (`NOTIONAL`, `LOT_SIZE`, `PRICE_FILTER`) via `exchangeInfo` e página oficial | `configs/fees/binance.yaml` com fonte e data |

**Aceite da fase:** checks passando no CI; ADRs aprovadas **[G]**.

---

## Fase 1 — Dados de mercado (≈ 8–12 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F1.01 | Schemas de eventos de mercado (`Bar`, `FundingRate`, `OpenInterestStat`, `LongShortRatio`, `BookSnapshot`, `InstrumentInfo`) com `event_time`, `available_time`, `ingest_time`, `source` | Testes de schema; serialização Parquet ida e volta sem perda |
| F1.02 | `Storage` Parquet: layout de partições, escrita atômica, manifesto com SHA-256 | Arquivo parcial nunca fica visível; manifesto reproduz o hash |
| F1.03 | `BinanceVisionDownloader`: klines spot e USD-M, fundingRate, metrics; verificação de `.CHECKSUM` | Baixa 1 mês de BTCUSDT; checksum confere; reexecução é idempotente |
| F1.04 | Normalizadores raw → normalized com regra de `available_time` por dataset | Testes com arquivos reais pequenos como fixtures |
| F1.05 | `ReferenceData`: `exchangeInfo` diário gravado (filtros, status), universo point-in-time com listagem/delistagem | Consulta "universo em 2023-06-01" retorna incluindo ativos depois delistados |
| F1.06 | Filtros de universo configuráveis (ADV, spread, idade, exclusões) | Universo ≤ 15 ativos gerado e explicado em relatório |
| F1.07 | Backfill: OHLCV 1m (derivando 5m–1W com convenção única de fechamento), funding, metrics, ≥ 3 anos | Pelo menos 3 anos diários e horários para todo o universo **(critério da SPEC)** |
| F1.08 | `QualityChecker` (Pandera + checks próprios): gaps, duplicatas, OHLC inválido, outliers, feed congelado, ordem de timestamps, divergência entre fontes | `QualityReport` HTML/JSON sem falhas críticas **(critério da SPEC)**; lacunas de `metrics` documentadas |
| F1.09 | Conector CCXT async (REST) com rate limit por peso, backoff com jitter, circuit breaker | Testes com fixtures gravadas, incluindo 429 e 418 simulados |
| F1.10 | WebSockets: klines, bookTicker, depth top-20; reconexão e re-subscrição automáticas | Teste derrubando a conexão: reconecta e reporta o gap |
| F1.11 | Reparo de gaps: detecção + refill via REST | Teste: gap artificial de 30 min é preenchido e marcado **(critério da SPEC)** |
| F1.12 | Gravação contínua de dados de histórico curto (basis, taker volume, OI/LS ao vivo, snapshots de book a cada 60 s) | Roda 72 h sem intervenção no ambiente escolhido; contagem de linhas esperada ± 1% |
| F1.13 | Jobs APScheduler (backfill diário, incremental, qualidade) com `job_runs` no Postgres | Falha de job gera alerta (log por ora; Telegram na Fase 4) |
| F1.14 | Estimativa de armazenamento real vs. prevista | Tabela em `docs/DATA_SOURCES.md` |

**Aceite da fase:** critérios da SPEC (3 anos, qualidade, reconexão e reparo testados) + demonstração com comandos.

---

## Fase 2 — Backtest e baselines (≈ 12–18 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F2.01 | Contratos de domínio: `Signal`, `TargetPosition`, `RiskDecision`, `OrderIntent`, `OrderUpdate`, `Fill` | Tipos estritos; pyright strict limpo |
| F2.02 | `EventLoop` determinístico (fila por `available_time, priority, seq`) | Mesma entrada + seed ⇒ mesmo log de eventos (hash) |
| F2.03 | `HistoricalMarketDataSource` que respeita `available_time` | Teste: evento nunca é entregue antes do seu `available_time` |
| F2.04 | `Ledger` em Decimal por sleeve (caixa, posições, custo médio, taxas) | Propriedades Hypothesis: conservação de valor; cenários conhecidos batem centavo a centavo |
| F2.05 | `CostModel`: taxas por tier, spread, slippage por tamanho (calibrado com snapshots de book) | Relatório de calibração; checagem `cost_to_risk` |
| F2.06 | `SimBroker` conservador (fill na próxima barra, fila pessimista, participação máxima, filtros de tick/lot/notional) | Testes por tipo de ordem; nenhuma execução na barra da decisão |
| F2.07 | OMS v1 (estado persistido em memória/SQLite no backtest; mesma máquina de estados do live) | Testes de transição de estado e idempotência |
| F2.08 | `PortfolioConstructor` v1 (risco por trade, stop por ATR, vol target simples) | Teste: tamanho calculado = fórmula documentada |
| F2.09 | `RiskEngine` v1 (checagens pré-trade essenciais, custo/risco, limites por ativo, perda diária) | Testes de propriedade: risco nunca aumenta exposição acima dos limites |
| F2.10 | Métricas (§10.3): CAGR, Sharpe, Sortino, Calmar, DD, VaR/CVaR, turnover, custos %, TWR/XIRR | Testes contra valores calculados à mão |
| F2.11 | Relatório HTML por experimento com hashes (config, dados, commit, seed) | Rodar duas vezes ⇒ mesmo hash de relatório (**golden**) |
| F2.12 | Registro de experimentos (Parquet + JSON) com contagem de trials | Todo `backtest run` registrado, inclusive falhos |
| F2.13 | Benchmarks: buy & hold BTC, DCA BTC, 50/50 BTC/ETH rebalanceado | Curvas e métricas no relatório **(critério da SPEC)** |
| F2.14 | **Teste anti-vazamento genérico** (perturba dados após t) | Passa para todas as features e estratégias existentes **(critério da SPEC)** |
| F2.15 | Screening vetorizado (Polars) + teste de paridade com a engine | Diferença de sinais = 0 nos casos de teste |
| F2.16 | Strategy card + implementação **M1** (trend following com vol targeting) | Card escrito antes do teste; relatório completo |
| F2.17 | Strategy card + implementação **C1** (rompimento de volatilidade, barras 1h–4h) | Idem; checagem de custo/risco incluída |
| F2.18 | Ferramentas de validação: walk-forward, Purged K-Fold, CPCV, PBO, Deflated Sharpe, Monte Carlo em blocos | Testes com dados sintéticos rotulados de resultado conhecido |
| F2.19 | Strategy card + **L2** (DCA inteligente), com TWR e XIRR | Relatório distingue aporte de retorno |
| F2.20 | Revisão da ADR-0002 (ponto de reavaliação Nautilus) | Nota com dados de esforço e qualidade do SimBroker **[G]** |

**Aceite da fase:** golden tests, relatórios reproduzíveis, anti-vazamento passando, benchmarks calculados. **Nenhuma estratégia aprovada para paper nesta fase** sem o protocolo completo da §10.2.

---

## Fase 3 — Inteligência v1 (≈ 8–10 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F3.01 | `FeatureEngine` incremental (tendência, volatilidade, derivativos, estrutura) | Paridade com versão vetorizada; anti-vazamento passa |
| F3.02 | Scores por dimensão (percentil expansivo/rolante → −100..+100) com confiança | Testes de normalização só com passado |
| F3.03 | `MarketStateSnapshot` por ativo e agregado, versionado, persistido | Reconstruir snapshot de uma data passada produz bytes idênticos **(critério da SPEC)** |
| F3.04 | Regimes v1 por regras interpretáveis (+ HMM como comparação de pesquisa) | Tabela de regimes por data; matriz de transição |
| F3.05 | Texto explicativo por template (pt-BR) | Revisado por você em 3 exemplos |
| F3.06 | Dashboard Streamlit v1 (estado de mercado, gráficos com sinais, dados atrasados) | Sobe local em 127.0.0.1 com autenticação simples |
| F3.07 | Relatório diário por template | Gerado automaticamente às 08:00 America/Sao_Paulo |

---

## Fase 4 — Risco, portfólio e paper (≈ 12–16 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F4.01 | Motor de risco completo (ordem, trade, estratégia, portfólio, contraparte) | Cobertura ≥ 90%; Hypothesis nas invariantes **(critério da SPEC)** |
| F4.02 | Kill switch em níveis, persistido, reset manual; acionamento por CLI e Telegram (PIN) | **Drill** documentado com logs **(critério da SPEC)** |
| F4.03 | Gatilhos automáticos: dado atrasado, erros repetidos, divergência, slippage anormal, relógio | Teste para cada gatilho |
| F4.04 | OMS persistido em Postgres + recuperação após falha (reconcilia antes de ordens novas) | Teste: matar o processo no meio de uma ordem e reiniciar sem duplicar |
| F4.05 | `PaperBroker` com dados ao vivo e o modelo do SimBroker | Teste de paridade com replay |
| F4.06 | `BinanceBroker` contra **testnet spot** (sem dinheiro real) | Fixtures gravadas; testes nunca tocam produção (guarda de URL) |
| F4.07 | `Reconciler` periódico e no boot | Divergência injetada ⇒ alerta + `BLOCK_NEW` |
| F4.08 | Bot de Telegram (só seu chat ID; severidade; agrupamento anti-spam) | Alertas reais recebidos em teste |
| F4.09b | Monitor de vendas mensais em BRL com alertas a 70% e 90% de R$ 35 mil (sem bloqueio) | Alerta disparado em teste |
| F4.09 | Stress diário do portfólio (cenários §11) | Relatório diário inclui stress |
| F4.10 | Monitor de desvio (bandas do backtest) | Desvio sintético pausa a estratégia |
| F4.11 | Paper contínuo de 2 semanas com M1/C1 (mesmo sem aprovação para real) | 14 dias sem falha crítica **(critério da SPEC)**; relatório de implementation shortfall |
| F4.12 | VPS para paper 24/7 **[$]** | Só com sua aprovação de custo |

---

## Fase 5 — Inteligência completa (≈ 12–18 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F5.01 | Conectores gratuitos: DefiLlama, Coin Metrics community, CoinGecko, FRED (com vintages/ALFRED), Alternative.me, mempool.space, Deribit pública | Cada fonte com `available_time`, qualidade monitorada e termos verificados |
| F5.02 | Dimensões restantes (on-chain, fluxos, macro, sentimento, opções, sazonalidade) | Scores explicados e reconstruíveis **(critério da SPEC)** |
| F5.03 | Classificador de notícias por regras/palavras-chave (`NewsClassifier`) | Conjunto rotulado por você, precisão medida |
| F5.04 | Detector de anomalias e risco de contraparte (depeg, saúde da exchange) | Alertas testados com eventos históricos |
| F5.05 | Ferramentas de pesquisa §10.4 (IC/rank IC, estudos de evento, lead-lag) | Relatórios reprodutíveis |
| F5.06 | Relatório semanal | Gerado automaticamente |

---

## Fase 6 — Biblioteca de estratégias (contínua; ≈ 3–5 dias por estratégia)

Ordem: C1, M1 (já iniciadas) → C2, C4, M2, M3, M4, C5 → L1–L5. C3 e M5 só em pesquisa.

| ID | Tarefa (por estratégia) | Critério de aceite |
|---|---|---|
| F6.x.1 | Strategy card antes do teste | Aprovado por você |
| F6.x.2 | Protocolo §10.2 completo (WF, CPCV, PBO, DSR, robustez ±20%, custos 1×/2×/3×, Monte Carlo, regimes e crises, universo, capacidade, benchmarks) | PBO < 0,25; P(DSR) ≥ 0,90; ≥ 100 trades OOS (curto); Sharpe OOS pós-custos > benchmark; DD dentro do sleeve |
| F6.x.3 | Decisão: abandonar ou promover para paper **[G]** | Registrada no card |
| F6.M | Meta-alocação (risk budgeting/HRP) entre aprovadas | Ajuste lento testado; sleeve sem estratégia fica em caixa |

---

## Fase 7 — ML e LLM (≈ 15–20 dias)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F7.01 | Feature store consolidada, rotulagem por tripla barreira, meta-labeling | Testes anti-vazamento nos rótulos (purge/embargo) |
| F7.02 | LightGBM com Purged K-Fold/CPCV, calibração, SHAP | ML entra só se superar baseline sem ML OOS, pós-custos, com DSR e PBO aprovados **(critério da SPEC)** |
| F7.03 | MLflow local + monitoramento de drift (PSI/KS), champion/challenger | Rollback automático testado |
| F7.04 | Camada LLM **só se `ia.habilitada`** **[$]** | Conjunto de avaliação, cache por hash, orçamento respeitado |

---

## Fase 8 — Produção e piloto real (≈ 10–15 dias + 1–3 meses de piloto)

| ID | Tarefa | Critério de aceite |
|---|---|---|
| F8.01 | Hardening: segredos, Tailscale, firewall, usuários, backups (pg_dump + restic), runbooks | Checklist de segurança concluído; restauração testada |
| F8.02 | Prometheus + Grafana + alertas de saúde | Painéis e alertas funcionando |
| F8.03 | `docs/COMPLIANCE.md` revisado (com contador, idealmente) | Revisado por você **[G]** |
| F8.04 | Chaves `pilot` (sem saque, IP whitelist) | Verificação manual das permissões |
| F8.05 | Piloto com 5–10% do capital, modo semi-automático | Portões §13 cumpridos + sua aprovação **[G]** |

## Fase 9 — Escala e melhoria contínua

Escala 25% → 50% → 100% por portão **[G]**; revisões mensais documentadas; post-mortems; retreinos.

---

## Caminho crítico e marcos

```
F0 ──▶ F1 ──▶ F2 ──▶ F3 ──▶ F4 (paper 2 semanas) ──▶ F6 (protocolo) ──▶ F8 (piloto)
                       └──▶ F5 (em paralelo a F4/F6, se houver fôlego)
```

Marco realista para o primeiro real **mínimo** (piloto): depois de F4 + pelo menos uma estratégia aprovada no protocolo + 4–8 semanas de paper. É bem provável que a primeira bateria de estratégias não passe nos critérios; isso é o sistema funcionando, não falhando.
