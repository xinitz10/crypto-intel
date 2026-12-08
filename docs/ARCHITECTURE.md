# ARCHITECTURE.md — crypto-intel

> Status: **APROVADO** em 2026-12-08.
> Referência: `docs/SPEC.md`. Decisões estruturais estão nas ADRs em `docs/adr/`.
> Data: 2026-12-08. Fatos externos verificados nesta data estão marcados com ✔; os que ainda precisam de confirmação na documentação oficial estão marcados com ⚠.

---

## 1. Visão em uma página

```
                ┌──────────────────────── processo "ingest" (jobs agendados) ─────────────────────────┐
 Fontes ───────▶│ connectors → raw (Parquet imutável) → normalize → quality checks → normalized       │
 (Binance REST/ │                                                    └─▶ Postgres (estado, metadados)│
  WS, data.     └──────────────────────────────────────────────────────────────────────────────────────┘
  binance.vision,                                   │ (Parquet + DuckDB; leitura por available_time)
  DefiLlama, ...)                                    ▼
                ┌──────────────────────── processo "engine" (mesmo código em backtest/paper/live) ─────┐
                │  EventLoop(Clock)                                                                   │
                │   MarketDataSource ─▶ FeatureEngine ─▶ IntelligenceEngine ─▶ Strategies (por sleeve) │
                │                                         (MarketStateSnapshot)      │ Signal         │
                │                                                                    ▼                │
                │                     PortfolioConstructor ─▶ TargetPosition ─▶ RiskEngine (veto)      │
                │                                                                    │ OrderIntent    │
                │                                                                    ▼                │
                │                         ExecutionEngine (OMS) ─▶ Broker port ─▶ Sim | Paper | Binance │
                │                                  ▲  OrderUpdate/Fill ◀───────────────┘              │
                │                         Ledger (Decimal, por sleeve) ◀─ Fill                        │
                │   Transversal: AuditLog, Notifier, Metrics, Reconciler, KillSwitch                  │
                └──────────────────────────────────────────────────────────────────────────────────────┘
                                                     │
                              interfaces: CLI · Streamlit (MVP) · Telegram · FastAPI (depois)
```

**Escolha central (ADR-0002):** engine própria, orientada a eventos e enxuta, em Python, com ports & adapters. NautilusTrader fica como alternativa reavaliada no fim da Fase 2; Freqtrade é descartado como núcleo. O motivo, em uma frase: o diferencial deste projeto está em sleeves, point-in-time por `available_time`, veto de risco e explicabilidade, e essas partes precisariam ser escritas por nós em qualquer engine; o que a engine própria custa a mais (simulador de execução e OMS) é pequeno para barras de 5m a 1D, um único spot e 15 ativos.

---

## 2. Escopo e premissas que moldam a arquitetura

| Premissa (SPEC §0) | Consequência arquitetural |
|---|---|
| Capital até R$ 10 mil, 1 exchange (Binance), só spot, sem alavancagem | Sem margem, liquidação, funding pago ou ADL no caminho de execução. Esses modelos existem só no simulador de pesquisa (Fase 6, C3/M5). |
| Universo ≤ 15 ativos, barras 5m–1W | Volume de dados pequeno. Python puro + Polars é suficiente; não precisamos de engine em Rust/C++ por desempenho. |
| Orçamento zero para dados e IA | Só fontes gratuitas; camada LLM com interfaces e implementação determinística (`RuleBasedNewsClassifier`, `TemplateReportWriter`). |
| 1h/dia de acompanhamento | Operação por exceção: alertas acionáveis, relatório diário curto, tudo o mais automático e com falha fechada. |
| Iniciante em mercado e em programação | Documentação, relatórios e cada entrega explicam conceitos de mercado e de código; você verifica tudo por comandos prontos e relatórios, sem precisar ler o código. |
| Dev: Windows 11 + WSL2 + Docker; prod: VPS Linux | Tudo roda em Linux (WSL2) desde o primeiro dia; Docker Compose idêntico em dev e prod. |

### 2.1 A matemática de custos que restringe o curto prazo

Com os parâmetros atuais, o sleeve curto tem R$ 4.000. Risco por trade = 0,25% × 4.000 = **R$ 10**. O teto de custo é 20% do risco = **R$ 2 por trade (ida e volta)**.

- Taxa spot Binance (Regular User): 0,10% maker/taker, 0,075% pagando com BNB ✔ (página oficial, verificada em 2026-12-08).
- Ida e volta taker com BNB ≈ 0,15% + spread e slippage (≈ 0,02% em BTC/ETH, mais em altcoins) ⇒ ≈ **0,17% a 0,25% do notional**.
- Notional máximo para caber em R$ 2: ≈ R$ 2 / 0,0020 = **R$ 1.000 por posição**.
- Stop mínimo implícito: R$ 10 / R$ 1.000 = **≈ 1% de distância**.

Conclusão prática: estratégias em barras de 5m–15m com stops apertados quase sempre violam o teto de custo; o curto prazo deve viver em barras de 1h–4h com stops ≥ 1%, entradas maker quando possível e baixo giro. O `CostModel` e a checagem `cost_to_risk` são componentes de primeira classe por isso. O notional mínimo da Binance (tipicamente 5–10 USDT ⚠ por símbolo, via filtro `NOTIONAL`) não é restrição para nós.

### 2.2 Tensões nos parâmetros (decididas em `docs/DECISIONS_LOG.md`)

> Decisão de 2026-12-08: o DD total de 15% vale para médio + curto; o sleeve longo tem limite próprio. O teto de R$ 35 mil/mês só gera alertas. A conta Binance tem posições pessoais, então o capital alocado precisa ficar isolado (subconta recomendada).

1. **Drawdown total de 15% vs. sleeve longo em BTC/ETH.** BTC já caiu 75–80% de topo a fundo. Um sleeve longo de 20% sozinho levaria o total a −15% numa queda dessas e dispararia o kill switch global, travando inclusive o DCA de longo prazo, que é justamente quando ele deveria comprar.
2. **Isenção de R$ 35 mil/mês em vendas.** Segundo fontes secundárias ✔, a isenção mensal continua valendo para exchange nacional (a MP 1.303/2025 caducou); exchange estrangeira segue a Lei 14.754/2023 (15% anual, sem isenção). Um sleeve curto automático pode passar de R$ 35 mil em vendas num mês só pelo giro, tributando todos os ganhos do mês. Se e como a Binance se enquadra (nacional vs. estrangeira) precisa ser validado com contador e registrado em `docs/COMPLIANCE.md`.

---

## 3. Princípios aplicados ao código

| Princípio (SPEC §4) | Como a arquitetura garante |
|---|---|
| Mesmo código em backtest/paper/live | Só mudam três adapters: `Clock`, `MarketDataSource`, `Broker`. `EngineRunner` monta o grafo de componentes a partir de `RunMode`. Teste de arquitetura (import-linter) proíbe `strategies/`, `portfolio/`, `risk/` de importar `execution.adapters` ou `data.connectors`. |
| Point-in-time | Todo dado carrega `event_time`, `available_time`, `ingest_time`. O `MarketDataSource` de backtest só entrega um registro quando `clock.now() >= available_time`. Teste anti-vazamento obrigatório (§9). |
| Falhar fechado | Qualquer `DataStaleError`, divergência de reconciliação ou exceção não tratada no caminho de decisão → `KillSwitch.trip(level=BLOCK_NEW)`. Ordens novas nunca dependem de dado com idade acima do limite configurado. |
| Risco com veto | `RiskEngine` é o único produtor de `OrderIntent`. Nada chega ao `ExecutionEngine` sem `RiskDecision(approved=True)` vinculada. |
| Explicabilidade | Cada evento carrega `correlation_id` e `causation_id`; `AuditLog` append-only guarda a cadeia snapshot → signal → target → risk decision → order → fill, com `config_hash` e `git_commit`. |
| Determinismo | Backtest: relógio simulado, fila de eventos ordenada por `(available_time, priority, seq)`, seed único, nenhuma chamada a `datetime.now()` fora do `Clock` (regra de lint). |
| Dinheiro em Decimal | `core.money.Money` e quantidades em `Decimal` no ledger, ordens e risco; float só em features/pesquisa. Conversão explícita na fronteira (`to_decimal(price, tick_size)`). |

---

## 4. Componentes

### 4.1 `core/` — domínio puro (sem I/O)

- **Identificadores e tipos:** `InstrumentId` (`BINANCE:BTCUSDT`), `Asset`, `SleeveId` (`long|medium|short`), `StrategyId`, `ClientOrderId`.
- **Eventos (pydantic v2, imutáveis, `frozen=True`):** `MarketDataEvent` (`Bar`, `Trade`, `BookSnapshot`, `FundingRate`, `OpenInterest`...), `FeatureUpdate`, `MarketStateSnapshot`, `Signal`, `TargetPosition`, `RiskDecision`, `OrderIntent`, `OrderUpdate`, `Fill`, `RiskAlert`, `KillSwitchEvent`.
  Campos comuns: `event_id`, `event_time`, `available_time`, `correlation_id`, `causation_id`.
- **`Signal`:** `instrument`, `direction` (`LONG|FLAT` no spot), `strength ∈ [0,1]`, `confidence ∈ [0,1]`, `horizon`, `valid_until`, `invalidation_price`, `rationale: dict` (fatores e valores), `strategy_id`, `strategy_version`.
- **Ports (Protocols):** `Clock`, `MarketDataSource`, `ReferenceDataSource`, `Broker`, `Storage`, `Notifier`, `NewsClassifier`, `ReportWriter`.
- **Config:** modelos pydantic para `configs/*.yaml`; `config_hash` = SHA-256 do YAML canônico.
- **Ledger:** contabilidade de partidas dobradas por sleeve (caixa, posições, taxas, custo médio), em `Decimal`; base para P&L, TWR/XIRR e módulo fiscal.

### 4.2 `data/` — ingestão, qualidade, armazenamento, universo

- **Conectores:** `BinanceSpotConnector` e `BinanceUsdmPublicConnector` via CCXT ✔ (4.5.96, 04/12/2026, Python ≥ 3.10) para REST/WS; `BinanceVisionDownloader` para histórico em massa (klines spot e USD-M, `fundingRate` mensal, `metrics` diário com OI e long/short ratio a cada 5 min desde 2020-09 ✔, `aggTrades`, `bookDepth`, `bookTicker`).
  Observação verificada: os arquivos diários `metrics` vêm com as linhas fora de ordem cronológica; o normalizador ordena e a detecção de lacunas roda depois da ordenação.
- **Histórico curto na API:** OI statistics, long/short ratio, taker volume e basis da API USD-M guardam só 30 dias ✔. Como `data.binance.vision/metrics` cobre OI e long/short desde 2020, a gravação contínua própria complementa (basis, taker volume, latência real de disponibilidade) e não é a única fonte.
- **Camadas:** `raw/` (bytes como recebidos, imutável, particionado por `source/dataset/date`) → `normalized/` (schema tipado, UTC, `available_time`) → `features/`.
- **Regra de `available_time` por fonte (configurável):** barra de exchange = `close_time + ε` (ε padrão 2 s); arquivos diários de data.binance.vision = horário de publicação observado (não o fim do dia); métricas on-chain/macro = data de publicação, com vintages quando revisadas.
- **Qualidade (Pandera + checks próprios):** gaps, duplicatas, OHLC inconsistente, outliers por MAD, feed congelado, timestamps fora de ordem, divergência entre fontes. Saída: `QualityReport` por dataset/dia + alertas.
- **Universo point-in-time:** tabela `instrument_listing(instrument, listed_at, delisted_at, status_history)` a partir de `exchangeInfo` gravado diariamente + arquivos históricos; filtros (ADV mínimo, spread máximo, profundidade ±1%, idade mínima); exclusão de stablecoins, tokens alavancados e wrapped/LST como ativos próprios.

### 4.3 `features/` e `intelligence/`

- `FeatureEngine` incremental (mesma função em backtest e live): recebe eventos, mantém janelas, emite `FeatureUpdate`. Normalizações (z-score, percentil) só com janela passada.
- Implementação de pesquisa vetorizada (Polars) pode existir para velocidade, mas **precisa produzir os mesmos números** que a incremental: teste de paridade obrigatório.
- `IntelligenceEngine`: a cada fechamento de 1h/4h/1D, produz `MarketStateSnapshot` por ativo e agregado, com score −100..+100 por dimensão, confiança, top fatores e texto por template. Versionado (`intelligence_version`) e persistido; reconstruível para qualquer data.

### 4.4 `strategies/`

- Interface: `Strategy.generate_signals(snapshot: MarketStateSnapshot, ctx: StrategyContext) -> list[Signal]`.
  `StrategyContext` é somente leitura (features, posição atual do próprio sleeve, metadados); não expõe broker nem dimensionamento.
- Cada estratégia declara um `StrategySpec` (hipótese, horizonte, universo, dados, regimes permitidos, parâmetros com faixas, invalidação) que é validado contra o strategy card em `docs/strategy_cards/`.

### 4.5 `portfolio/`

- `PortfolioConstructor` por sleeve: sinais → `TargetPosition` (quantidade-alvo) via risco por trade (`risk_per_trade × sleeve_equity / stop_distance`), vol targeting e limites de alocação.
- `MetaAllocator` (Fase 6): orçamento de risco entre estratégias (HRP/risk budgeting) com ajuste lento.
- Regras entre horizontes: um sleeve nunca reduz a posição de outro; o netting acontece só na execução.

### 4.6 `risk/`

- `RiskEngine.evaluate(target, state) -> RiskDecision` com checagens em camadas: ordem (fat-finger, notional mínimo, status do símbolo, rate, duplicata), trade (custo/risco ≤ 0,20, invalidação obrigatória, stop de tempo), estratégia (DD, perdas consecutivas, monitor de desvio), portfólio (exposição por ativo/setor/cluster, perda diária, DD total), contraparte (teto na exchange, saúde, depeg).
- Cada checagem é uma função pura `Check(target, state) -> CheckResult`, testada com Hypothesis.
- `KillSwitch` com níveis `BLOCK_NEW → CANCEL_OPEN → FLATTEN_SHORT → HALT`; estado persistido; reset só manual (CLI com confirmação).

### 4.7 `execution/`

- `ExecutionEngine` (OMS): máquina de estados persistida (`NEW → SUBMITTED → ACCEPTED → PARTIALLY_FILLED → FILLED | CANCELED | REJECTED | EXPIRED`), `client_order_id` determinístico (`{sleeve}-{strategy}-{hash(intent)}`), retries idempotentes.
- Netting entre sleeves: ordens opostas no mesmo símbolo e mesmo ciclo são compensadas; os fills são alocados de volta a cada sleeve no ledger.
- Algoritmos v1: `MakerFirst(timeout, fallback=taker)` e `MarketWithProtection(max_slippage)`. Stops de proteção na exchange (ordem `STOP_LOSS_LIMIT` ou OCO ⚠ confirmar tipos suportados no spot atual).
- `Broker` adapters:
  - `SimBroker` (backtest): fill na próxima barra/evento após `available_time` da decisão (nunca na mesma barra), spread + slippage por tamanho/profundidade, fila conservadora para limit (só executa se o preço **atravessar** o limite em ≥ 1 tick), participação máxima no volume da barra, taxas por tier, filtros de tick/lot/notional.
  - `PaperBroker`: dados ao vivo, fills pelo mesmo modelo do `SimBroker` sobre o book ao vivo.
  - `BinanceBroker`: CCXT + WebSocket de user data; chaves só de leitura/trade.
- `Reconciler`: a cada N minutos e no boot compara saldos, ordens abertas e fills internos com a exchange; divergência ⇒ `RiskAlert` + `BLOCK_NEW`.

### 4.8 `backtest/`

- `EngineRunner(mode=BACKTEST)` usa os mesmos componentes com `SimulatedClock` e `HistoricalMarketDataSource`.
- `Screening` vetorizado (Polars) separado, para triagem rápida; **nunca** usado para aprovar estratégia.
- Validação: walk-forward, Purged K-Fold, CPCV, PBO (CSCV), Deflated Sharpe, Monte Carlo em blocos, sensibilidade de custos 1×/2×/3×. Registro de experimentos (`research/registry`, depois MLflow) com contagem de trials.
- Relatório HTML por experimento com `config_hash`, `data_snapshot_hash`, `git_commit`, `seed`.

### 4.9 `reporting/` e `interfaces/`

- Relatórios por template (Jinja2) em pt-BR, diário de trades, módulo fiscal (taxas e regras em `configs/tax/br.yaml`, nunca no código).
- CLI (`typer`): `ci data backfill`, `ci backtest run`, `ci paper start`, `ci kill --level`, `ci reconcile`.
- Streamlit (MVP), Telegram (só chat ID autorizado, PIN para comandos críticos), FastAPI quando houver necessidade de API.

---

## 5. Fluxo de uma decisão (exemplo: barra de 4h fecha)

1. `Bar(BTCUSDT, 4h)` com `available_time = close + 2s` entra na fila.
2. `FeatureEngine` atualiza ATR, momentum etc. → `FeatureUpdate`.
3. `IntelligenceEngine` gera `MarketStateSnapshot` (tendência +62, vol percentil 35, regime `bull_low_vol`).
4. `M1TrendFollowing.generate_signals` → `Signal(LONG, strength=0.7, invalidation=…, rationale={...})`.
5. `PortfolioConstructor(medium)` → `TargetPosition(qty=0.0123 BTC)`.
6. `RiskEngine` → `RiskDecision(approved, adjusted_qty=0.0110, checks=[...])` (reduzido pelo limite por ativo).
7. `ExecutionEngine` → `OrderIntent` → `MakerFirst` → `Broker.submit`.
8. `OrderUpdate`/`Fill` → `Ledger` → `AuditLog` → `Notifier` (Telegram).

Toda a cadeia compartilha um `correlation_id`; o diário de trades é montado a partir do `AuditLog`.

---

## 6. Armazenamento (ADR-0003)

| Uso | Tecnologia | Conteúdo |
|---|---|---|
| Pesquisa e histórico | Parquet particionado + DuckDB + Polars | raw, normalized, features, snapshots históricos, resultados de backtest |
| Operacional | PostgreSQL 16+ (sem TimescaleDB no início) | ordens, fills, ledger, posições, estado de estratégias, kill switch, audit log, universo, configs aplicadas |
| Cache/streams | nenhum no MVP | Redis só se houver mais de um processo consumidor em tempo real |

Estimativa de volume (15 ativos, 5 anos): OHLCV 1m spot ≈ 40 M linhas ≈ 1–2 GB em Parquet; `metrics` 5m USD-M ≈ 8 M linhas, < 0,5 GB; funding < 10 MB; snapshots de book próprios (top-20 níveis a cada 60 s, 15 ativos) ≈ 22 M linhas/ano ≈ 1–3 GB/ano. `aggTrades` históricos só por demanda (calibração de slippage), não em massa.

---

## 7. Processos e implantação (ADR-0004)

- **`ingest`**: APScheduler + asyncio. Backfill, incremental, WebSockets de dados de mercado, gravação contínua, relatório de qualidade.
- **`engine`**: um processo por modo (`paper` ou `live`), asyncio, lê dados novos via `MarketDataSource` (WS direto para baixa latência + Parquet/DB para histórico de aquecimento).
- **`ui`**: Streamlit, escuta em `127.0.0.1`, acesso remoto só por Tailscale/SSH.
- **`postgres`**.
- Tudo em Docker Compose; o mesmo `compose.yaml` em WSL2 e VPS, com `compose.override.yaml` por ambiente. Relógio: NTP/chrony no host; o engine mede o desvio contra `serverTime` da Binance e dispara `BLOCK_NEW` acima de 500 ms ⚠ (valor a calibrar).

---

## 8. Segurança (resumo; detalhes em `docs/SECURITY.md` na Fase 8)

- Chaves por ambiente (`paper`, `pilot`, `live`), sem saque, whitelist de IP; carregadas de variáveis de ambiente injetadas pelo gerenciador de segredos (dev: `.env` fora do git).
- `RunMode.LIVE` exige `CI_ALLOW_LIVE=1` + confirmação interativa + chave do conjunto `live`. Testes rodam com um `Broker` que lança exceção se receber URL de produção.
- Dependências fixadas em `uv.lock`, `pip-audit` e `gitleaks` no CI; nomes de pacotes conferidos.
- Modelo de ameaças inicial: chave vazada, VPS comprometida, pacote malicioso, exchange insolvente, prompt injection (quando houver LLM).

---

## 9. Qualidade e testes

- `ruff`, `pyright --strict` (ou mypy strict), `pytest`, `hypothesis`, `pre-commit`, `import-linter` (contratos de camada), GitHub Actions.
- **Teste anti-vazamento genérico:** para cada feature/estratégia, roda até `t`, depois embaralha/perturba todos os dados com `available_time > t` e confirma que as decisões até `t` são idênticas byte a byte.
- **Paridade backtest × paper:** o mesmo stream gravado de 1 dia passado pelo `SimBroker` e pelo `PaperBroker` em replay produz os mesmos sinais e targets.
- **Golden tests** de backtest (hash do relatório) e fixtures reais gravadas da Binance para os adapters.
- Cobertura ≥ 90% em `risk/`, `execution/`, `core/ledger`.

---

## 10. O que fica de fora por ora (e quando entra)

| Item | Entra quando |
|---|---|
| Redis, Timescale, ClickHouse | Quando uma métrica medida mostrar necessidade |
| Prefect/Dagster | Quando houver > ~15 jobs com dependências entre si |
| Grafana/Prometheus | Fase 8 |
| MLflow | Fase 7 (até lá, registro de experimentos em Parquet + JSON) |
| LLM | Só se `ia.habilitada: true` |
| Derivativos na execução | Só com aprovação explícita e revisão de compliance |

---

## 11. Fontes verificadas em 2026-12-08

- NautilusTrader: PyPI 1.231.0 (02/08/2026), LGPL-3.0, Python 3.12–3.14, "Beta" — <https://pypi.org/project/nautilus-trader>; 2.0.0rc10 em 30/11/2026, com mudanças incompatíveis a cada RC — <https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md>
- Freqtrade: release 2026.9 (29/09) — <https://github.com/freqtrade/freqtrade/releases>
- CCXT 4.5.96 (04/12/2026) — <https://pypi.org/project/ccxt/>
- Binance USD-M: OI statistics, long/short ratio e basis só 30 dias — <https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Open-Interest-Statistics>
- data.binance.vision: listagem S3 com `futures/um/daily/metrics` desde 2020-09-01 e `futures/um/monthly/fundingRate` desde 2020-01 (verificado por listagem do bucket).
- Tributação BR 2026 (fonte secundária) — <https://www.estrategiaconcursos.com.br/blog/tributacao-criptoativos-brasil-2026/amp/>
- Resoluções BCB 519/520/521, vigência 02/02/2026 — <https://agenciabrasil.ebc.com.br/economia/noticia/2025-11/banco-central-estabelece-regras-para-o-mercado-de-criptoativos>
- Taxas spot Binance ⚠ (fonte secundária, a confirmar na página oficial) — <https://www.binance.com/square/post/25992597333673>
