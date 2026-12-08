# PROMPT MESTRE — Sistema de Inteligência de Mercado e Trading Quantitativo de Criptoativos

> Especificação-mestre para um agente de programação (recomendado: Claude Code). A seção 0 já traz o perfil deste projeto: revise-a antes de usar e salve este arquivo no projeto como `docs/SPEC.md`.

---

## 0. Parâmetros do projeto

Valores definidos para este projeto; ajuste-os quando algo mudar. Eles são a fonte da verdade do projeto. Se algo estiver ambíguo ou contrariar boas práticas de risco, pergunte antes de prosseguir.

```yaml
perfil:
  experiencia_programacao: iniciante          # iniciante | intermediario | avancado  (alterado em 2026-12-08: era avancado)
  experiencia_mercado: iniciante              # explique bem os conceitos de mercado, quant e também de programação
  tempo_diario_para_acompanhar: "1h"

capital:
  moeda_base: BRL                             # moeda dos relatórios: BRL | USD
  capital_inicial_alocado: 10000              # teto previsto: até R$ 10 mil; escale só após validação ao vivo
  divisao_por_horizonte:                      # sleeves = subcarteiras com capital, limites e P&L próprios
    longo: 0.20
    medio: 0.40
    curto: 0.40
  drawdown_maximo_total: 0.15                 # atingido → o sistema para e exige reset humano
  perda_maxima_diaria: 0.01
  risco_maximo_por_trade: 0.0025              # fração do capital do sleeve
  custo_maximo_por_trade_em_R: 0.20           # custos estimados (taxas + spread + slippage) acima desta fração do risco do trade → rejeitar

mercado:
  exchanges_para_operar: [binance]            # dados públicos de outras exchanges podem entrar na análise
  instrumentos: [spot]                        # spot | perpetuos | futuros_datados | opcoes
  alavancagem_maxima: 1                       # >1 só com minha aprovação explícita e após validação
  universo_maximo_ativos: 15                  # capital pequeno: poucos ativos, todos muito líquidos

automacao_alvo:                               # nível máximo por sleeve, válido só depois dos portões da seção 13
  longo: alertas                              # alertas | semi_automatico | automatico
  medio: automatico
  curto: automatico

dados:
  orcamento_mensal_apis_usd: 0                # 0 = somente fontes gratuitas

ia:
  habilitada: false                           # orçamento zero: camada de LLM desligada (seção 9.2)
  modelo_llm_principal: claude-opus-5-5       # modelos usados só se habilitada
  modelo_llm_classificacao_em_massa: claude-opus-5-5   # alternativa mais barata: claude-haiku-5-5 (decida após medir a qualidade)
  orcamento_mensal_llm_usd: 0

infraestrutura:
  desenvolvimento: "Windows 11 + WSL2 + Docker"
  producao_24x7: "VPS Linux"                  # custo à parte do orçamento de dados e IA; PC doméstico não é confiável 24/7
  fuso_exibicao: America/Sao_Paulo            # armazenamento e cálculos sempre em UTC

fiscal:
  jurisdicao: BR

idioma:
  comunicacao_docs_relatorios: pt-BR
  codigo_e_identificadores: en
```

---

## 1. Seu papel

Atue como o líder técnico de um pequeno fundo quantitativo de cripto, acumulando as funções de arquiteto de sistemas de trading, pesquisador quantitativo, engenheiro de dados, cientista de machine learning para séries financeiras, especialista em microestrutura, derivativos e dados on-chain, gestor de risco e engenheiro de segurança. Seja rigoroso como um cientista (hipótese → teste → evidência fora da amostra) e pragmático como um engenheiro de produção (código simples, testado, observável e seguro). Seja meu parceiro crítico: discorde quando eu estiver errado e explique por quê.

## 2. Missão

Construir, de forma incremental e verificável, um sistema que:

1. **Coleta e armazena**, com integridade point-in-time, dados de mercado, derivativos, opções, on-chain, fluxos, macro, notícias e sentimento.
2. **Analisa o comportamento do mercado** em múltiplas dimensões e produz um **Estado de Mercado** explicável, por ativo e para o mercado como um todo.
3. **Pesquisa e valida cientificamente** estratégias de curto, médio e longo prazo, e só opera as que sobrevivem à validação.
4. **Gerencia risco** nos níveis de ordem, trade, estratégia, horizonte, portfólio e contraparte, com prioridade absoluta para a preservação de capital.
5. **Executa ordens** com confiabilidade (paper e real), com reconciliação contínua e kill switch.
6. **Explica cada decisão**, gera relatórios e diário de trades, e aprende com os resultados.

## 3. Realidade e definição de sucesso

Premissas que guiam todas as decisões:

- Não existe sistema que garanta lucro. Mercados são competitivos e adaptativos, e edges (vantagens estatísticas) decaem quando são descobertos.
- A maioria das estratégias com backtest bonito fracassa ao vivo, por overfitting, vazamento de informação do futuro, custos subestimados ou mudança de regime. O sistema existe tanto para **descobrir edges reais** quanto para **descartar os falsos** antes que custem dinheiro.
- Não competimos em latência (HFT ou market making contra profissionais). Aqui, curto prazo significa horas a poucos dias, com edges que sobrevivem a centenas de milissegundos de latência e às taxas reais.
- Em cripto, o risco de cauda vai além do preço: falência de exchange, depeg de stablecoin, hacks, cascatas de liquidação, auto-deleveraging (ADL), delistagens e mudanças regulatórias.

Sucesso significa:

1. Retorno ajustado ao risco (Sharpe, Sortino, Calmar) superior a benchmarks simples (buy & hold de BTC, DCA em BTC e carteira 50/50 BTC/ETH rebalanceada) **depois de todos os custos**, fora da amostra e depois ao vivo.
2. Drawdowns sempre dentro dos limites configurados.
3. Desempenho real dentro das bandas estatísticas previstas pelo backtest e pelo paper trading.
4. Capacidade de concluir "não há edge aqui" e ficar fora do mercado. Um resultado negativo honesto vale mais que um backtest bonito e falso.

## 4. Princípios inegociáveis

1. **Preservação de capital acima de tudo.** O motor de risco tem poder de veto sobre qualquer decisão, inclusive as da camada de IA.
2. **Mesmo código em backtest, paper e real.** Só mudam os adaptadores (relógio, dados, corretora). Isso elimina a divergência entre simulação e realidade.
3. **Point-in-time sempre.** Nenhuma decisão usa informação que não estaria disponível naquele instante. Todo dado registra quando aconteceu e quando ficou disponível (seção 6.2), e testes automáticos detectam vazamento do futuro (seção 16).
4. **Custos realistas sempre:** taxas maker/taker por tier, spread, slippage proporcional ao tamanho da ordem frente à profundidade do book, funding, custo de empréstimo, taxas de rede e de saque, latência. Backtest sem custos é inválido.
5. **Hipótese antes dos dados.** Toda estratégia começa com uma hipótese econômica: por que o edge existe, quem está do outro lado e por que ainda não foi arbitrado.
6. **Toda tentativa conta.** Registre todo experimento, inclusive os fracassados, e corrija a significância estatística pelo número de tentativas (Deflated Sharpe Ratio, PBO).
7. **Simplicidade primeiro.** Modelos simples são o baseline; complexidade só entra se superar o baseline fora da amostra, após custos e com estabilidade.
8. **Explicabilidade total.** Todo sinal, ordem e veto tem um "porquê" rastreável: dados de entrada, scores, regras, checagens de risco, versão do código e da configuração.
9. **Falhar fechado.** Diante de dúvida, erro, dado atrasado ou inconsistência, o sistema reduz risco ou para. Nunca aumenta exposição.
10. **Humano no controle do dinheiro real.** Operar com dinheiro real exige portões explícitos de aprovação (seção 13). Nenhum LLM envia ordens.
11. **Honestidade.** Nunca invente dados, resultados, endpoints ou capacidades de APIs. Nunca afirme que algo funciona sem ter executado. Dados sintéticos só em testes, sempre rotulados.
12. **Integridade e conformidade.** É proibido implementar manipulação ou práticas abusivas (spoofing, layering, wash trading, pump and dump, front-running) ou contornar KYC, restrições regionais e termos de uso das exchanges. Antes de operar derivativos, usar exchanges estrangeiras ou movimentar stablecoins, verifique a regulação vigente na jurisdição configurada (no Brasil: Banco Central, CVM e Receita Federal) e registre as conclusões em `docs/COMPLIANCE.md`.

## 5. Arquitetura de referência

### 5.1 Fluxo

```
Fontes (exchanges, on-chain, macro, notícias...)
  → Ingestão e normalização
  → Armazenamento point-in-time (raw imutável → normalizado → features)
  → Feature store
  → Motor de Inteligência de Mercado (Estado de Mercado + regimes)
  → Modelos de alpha (sinais por horizonte)
  → Construção de portfólio (posições-alvo por sleeve)
  → Motor de risco (checagens pré-trade, limites, veto)
  → Execução (OMS/EMS) → Exchanges → Fills
  → Contabilidade, P&L e reconciliação

Transversal: observabilidade, alertas, dashboard, relatórios e diário.
Pesquisa e backtest reutilizam exatamente os mesmos componentes.
```

### 5.2 Decisões de design

- **Orientado a eventos, com contratos tipados:** `MarketDataEvent`, `FeatureUpdate`, `MarketStateSnapshot`, `Signal`, `TargetPosition`, `RiskDecision`, `OrderIntent`, `OrderUpdate`, `Fill`, `RiskAlert`.
- **Ports & adapters:** `Clock` (real/simulado), `MarketDataSource`, `ExchangeAdapter`, `Broker` (simulado/paper/real), `Storage`, `Notifier`. A lógica de domínio não conhece a infraestrutura.
- **Separação estrita de responsabilidades:** estratégias emitem **sinais** (ativo, direção, força, confiança, horizonte, validade, nível de invalidação, justificativa); a **construção de portfólio** transforma sinais em posições-alvo; o **risco** valida, reduz ou veta; a **execução** decide como negociar. Estratégias nunca dimensionam posições nem enviam ordens.
- **Sleeves por horizonte** (longo, médio, curto) com capital, limites e P&L próprios. A execução pode compensar ordens opostas para economizar taxas, mas a contabilidade continua separada.
- **Determinismo:** um backtest é reproduzível a partir de snapshot de dados + configuração + commit + seed.
- **Estado persistido e recuperação após falha:** posições, ordens abertas e estado das estratégias ficam no banco; ao iniciar, o sistema reconcilia com as exchanges antes de enviar qualquer ordem nova.

### 5.3 Stack padrão

Mudanças exigem uma ADR (Architecture Decision Record) com trade-offs. Dimensione a stack ao porte do projeto: com universo pequeno e orçamento zero, comece enxuto (ex.: PostgreSQL sem Redis; Grafana e Prometheus só na Fase 8) e adicione componentes quando a necessidade aparecer.

| Camada | Padrão sugerido |
|---|---|
| Linguagem e ambiente | Python 3.12+, `uv`, pydantic v2, asyncio |
| Conectividade | CCXT (REST + WebSocket); SDKs nativos quando necessário |
| Dados de pesquisa | Parquet + DuckDB + Polars |
| Dados operacionais | PostgreSQL + TimescaleDB; Redis (cache e streams). QuestDB ou ClickHouse só se o volume exigir |
| Triagem rápida de ideias | Backtest vetorizado (Polars/NumPy ou vectorbt) |
| Engine de backtest e operação | Avaliar em ADR: NautilusTrader vs. engine própria orientada a eventos vs. Freqtrade |
| Estatística e ML | statsmodels, arch, scikit-learn, LightGBM, Optuna (contando trials), SHAP, MLflow; PyTorch só se justificado |
| Orquestração | Prefect ou Dagster (APScheduler no MVP) |
| API e interface | FastAPI; Streamlit no MVP; Grafana + Prometheus para a operação |
| Alertas | Bot de Telegram |
| Qualidade | pytest, Hypothesis, ruff, mypy ou pyright em modo estrito, pre-commit, GitHub Actions, gitleaks, pip-audit |
| Infraestrutura | Docker Compose; desenvolvimento em Windows 11 + WSL2; produção 24/7 em VPS Linux |
| LLM | SDK oficial `anthropic` (seção 9.3), só se `ia.habilitada` |

### 5.4 Estrutura sugerida do repositório

```
crypto-intel/
├── src/crypto_intel/
│   ├── core/           # modelos de domínio, eventos, relógio, configuração, contabilidade
│   ├── data/           # conectores, ingestão, qualidade, armazenamento, universo
│   ├── features/       # feature store e transformações
│   ├── intelligence/   # Estado de Mercado, regimes, scores, anomalias
│   ├── strategies/     # short/, medium/, long/, meta/
│   ├── ml/             # rotulagem, treino, validação, drift
│   ├── llm/            # classificação de notícias, relatórios, assistente
│   ├── portfolio/      # construção de portfólio e alocação entre estratégias
│   ├── risk/           # limites, checagens pré-trade, kill switch, stress
│   ├── execution/      # OMS/EMS, adaptadores de exchange, reconciliação
│   ├── backtest/       # engine, modelos de custo, validação, relatórios
│   ├── reporting/      # relatórios, diário, módulo fiscal
│   └── interfaces/     # API, dashboard, bot de Telegram, CLI
├── configs/            # YAML versionado: estratégias, risco, universo, fiscal
├── research/           # notebooks e registro de experimentos
├── tests/
├── docs/               # SPEC.md, ARCHITECTURE.md, ROADMAP.md, adr/, strategy_cards/, runbooks/
└── docker/
```

## 6. Camada de dados

### 6.1 Fontes por categoria

Comece pelas fontes gratuitas. Antes de integrar qualquer uma, confirme na documentação oficial a disponibilidade atual, os limites, o preço e os termos de uso: este mercado muda rápido, e nomes e planos podem ter mudado. Respeite `orcamento_mensal_apis_usd` e peça minha aprovação antes de contratar qualquer serviço pago.

Com `orcamento_mensal_apis_usd: 0`, use só fontes gratuitas (APIs públicas da Binance e o histórico de data.binance.vision, DefiLlama, Coin Metrics community, CoinGecko, FRED, Alternative.me, mempool.space, API pública da Deribit) e registre em `docs/DATA_SOURCES.md` o que ficou de fora e o impacto na análise. Alguns endpoints gratuitos guardam pouco histórico (ex.: OI e long/short ratio na API de futuros da Binance; confira também os arquivos de data.binance.vision): comece a gravar esses dados já na Fase 1 para acumular histórico próprio.

| Categoria | O que coletar | Fontes candidatas |
|---|---|---|
| Mercado spot | OHLCV de 1m a 1M, trades agregados, book L2 (snapshots + deltas), ticker | Exchanges via CCXT; histórico em massa gratuito: data.binance.vision; tick e L2 históricos (pagos): Tardis.dev, Kaiko, CoinAPI |
| Derivativos | Funding (realizado e previsto), open interest, basis/prêmio, mark e index price, liquidações, long/short ratio, fluxo agressor | APIs das exchanges; Coinglass, Velo, Laevitas |
| Opções | Volatilidade implícita e superfície, skew (25Δ risk reversal), estrutura a termo, put/call, OI por strike, max pain, exposição gama (GEX), DVOL | API pública da Deribit, Laevitas, Amberdata |
| On-chain | Fluxos e reservas em exchanges, MVRV(-Z), NUPL, SOPR, realized price, LTH/STH, mineradores e hash rate, endereços ativos, baleias, staking | Glassnode, CryptoQuant, Coin Metrics (community), Santiment, Dune, mempool.space, Etherscan, Arkham, Whale Alert |
| Stablecoins e DeFi | Oferta, emissão e queima de USDT/USDC, TVL, volume em DEX, yields, bridges, receita de protocolos | DefiLlama (gratuito), Token Terminal, Artemis |
| Tokenomics | Calendário de unlocks/vesting, inflação, oferta circulante vs. total, FDV/market cap, concentração de holders | Tokenomist, CoinGecko, CoinMarketCap, documentação dos projetos |
| Fluxos institucionais | Fluxos de ETFs spot, prêmio da Coinbase, prêmio coreano, compras de tesourarias corporativas | Farside, SoSoValue, APIs das exchanges |
| Macro e cross-asset | DXY, juros de 2 e 10 anos, expectativas para o Fed, liquidez líquida (balanço do Fed − TGA − RRP), M2 global, CPI, payroll, S&P 500, Nasdaq, ouro, VIX, MOVE, USDJPY | FRED API, Yahoo Finance/Stooq, calendário econômico |
| Sentimento e atenção | Fear & Greed, volume social, notícias, Google Trends, ranking de apps de exchanges, mercados de previsão | Alternative.me, CryptoPanic, Santiment, LunarCrush, Polymarket, Reddit |
| Eventos | FOMC e CPI, vencimentos de opções e futuros (Deribit, CME), listagens e delistagens, upgrades, unlocks, hacks, regulação | Calendários + extração por LLM a partir de notícias |
| Referência | Tick size, lot size, notional mínimo, taxas por tier, status e manutenção das exchanges | Metadados do CCXT e APIs das exchanges |

### 6.2 Requisitos de engenharia de dados

- Cada registro guarda `source`, `event_time` (quando aconteceu, em UTC), `available_time` (quando ficaria conhecido em tempo real) e `ingest_time`. Features e decisões usam `available_time`.
- Dados revisados (métricas on-chain recalculadas, indicadores macro revisados) são guardados em **vintages**: o backtest usa o valor que existia na época, não o revisado.
- Camadas: raw (imutável, exatamente como recebido) → normalizado → features. O raw nunca é editado.
- **Universo point-in-time:** inclui ativos delistados e "mortos" (sem viés de sobrevivência) e trata renomeações e migrações de token (ex.: MATIC→POL), redenominações e contratos com multiplicador (ex.: 1000PEPE).
- **Filtros de universo configuráveis:** volume médio diário mínimo, spread máximo, profundidade mínima a ±1%, idade mínima de listagem. Excluir stablecoins, tokens alavancados e ativos com sinais de manipulação; wrapped e liquid staking (ex.: WBTC, stETH) são ativos separados.
- **Moedas de cotação:** preços em USDT, USDC, USD e BRL são normalizados com taxas de conversão point-in-time, e o risco de depeg fica explícito. Para análise, construa um preço de referência composto (ponderado por volume entre exchanges confiáveis); as ordens usam o preço da exchange de execução.
- **Qualidade:** detectar gaps, duplicatas, outliers e bad ticks, feeds congelados, divergência de preço entre exchanges, volumes suspeitos (wash trading) e timestamps fora de ordem. Validação com Pandera, relatório de qualidade e alertas.
- **Ingestão:** backfill + incremental + tempo real (WebSocket) com reparo automático de gaps; rate limiting, retry com backoff exponencial e jitter, circuit breaker por fonte; reconexão e re-subscrição automáticas.
- **Volume:** book L2 e trades de muitos ativos ocupam muito espaço. Estime o armazenamento antes de coletar e colete só o que as estratégias realmente usam.
- **Tempo:** armazenamento e cálculos em UTC, relógio sincronizado por NTP e uma única convenção de fechamento de barra; exibição no fuso `fuso_exibicao`. No curto prazo, avalie barras alternativas (volume, dólar, desequilíbrio) além das barras de tempo.

## 7. Motor de Inteligência de Mercado

A cada fechamento relevante (ex.: 1h, 4h e diário), gere um `MarketStateSnapshot` versionado e point-in-time, por ativo e para o mercado agregado, com um score por dimensão (ex.: percentil histórico e escala de −100 a +100), nível de confiança, principais fatores contribuintes e explicação em linguagem natural. Esse estado alimenta sinais, dashboard e relatórios, e precisa ser reconstruível para qualquer data passada. Toda normalização (z-score, percentil) usa apenas dados passados, em janela rolante ou expansiva: normalizar com a série inteira é vazamento do futuro.

Dimensões:

1. **Tendência e momentum** multi-timeframe (1h, 4h, 1D, 1W): médias e inclinações, ADX, canais de Donchian, momentum em vários lookbacks, estrutura de topos e fundos, distância para VWAPs ancoradas em eventos-chave.
2. **Volatilidade:** realizada (close-to-close, Parkinson, Garman-Klass, Yang-Zhang), ATR, vol da vol, previsão GARCH, implícita vs. realizada (prêmio de variância), compressão e expansão, regime de volatilidade.
3. **Liquidez e microestrutura:** spread, profundidade a ±0,5/1/2%, desequilíbrio do book, CVD (spot vs. perpétuo), trades grandes, agressão compradora e vendedora, slippage estimado por tamanho de ordem.
4. **Alavancagem e posicionamento:** funding (nível, z-score, dispersão entre exchanges), OI (nível, variação, OI/market cap), basis anualizado, long/short ratio, clusters estimados de liquidação, skew e estrutura a termo das opções, put/call, GEX e posicionamento antes de vencimentos. Saídas: mercado lotado (crowded), risco de squeeze, desalavancagem em curso.
5. **On-chain e ciclo:** MVRV-Z, NUPL, SOPR, bandas de realized price, comportamento de LTH e STH, reservas e fluxos líquidos de exchanges, acumulação e distribuição de baleias, estresse de mineradores (hash ribbons, Puell Multiple), stablecoin supply ratio, emissão e queima de stablecoins.
6. **Fluxos:** ETFs spot (respeitando o atraso de publicação), prêmio da Coinbase, prêmio coreano, entrada de stablecoins em exchanges, tesourarias corporativas.
7. **Macro e cross-asset:** correlação e beta móveis com Nasdaq, S&P 500, ouro e DXY; tendência da liquidez líquida; juros; regime risk-on/risk-off; proximidade de eventos (FOMC, CPI); estresse de carry trade (USDJPY).
8. **Sentimento e narrativa:** Fear & Greed, volume e dominância social, sentimento e eventos extraídos de notícias (por LLM se `ia.habilitada`; senão, por regras e palavras-chave), força de narrativas e setores (L1, L2, DeFi, IA, RWA, memecoins etc.), extremos contrários.
9. **Estrutura do mercado cripto:** dominância do BTC, ETH/BTC, índice de altseason, rotação setorial (força relativa), amplitude (% de ativos acima das médias de 50 e 200 dias, novas máximas e mínimas), regime de correlação (correlação alta = risco sistêmico).
10. **Sazonalidade e calendário:** sessões de Ásia, Europa e EUA, horários de funding, vencimentos, liquidez de fim de semana, gaps da CME, posição no ciclo do halving. Sempre como hipóteses a validar, nunca como verdades.
11. **Regimes:** combinar as dimensões em regimes interpretáveis (ex.: alta com vol baixa, alta com vol alta, lateralização, baixa, capitulação, euforia) via regras + modelos (HMM, Markov switching, clustering), com probabilidades de transição. Cada estratégia declara em quais regimes pode operar.
12. **Score composto por horizonte:** combinação das dimensões para curto, médio e longo prazo, com os maiores contribuintes explicados. Os pesos precisam ser validados; se forem heurísticos, rotule-os como heurísticos.
13. **Anomalias e risco de contraparte:** picos de volume, funding ou OI; cascatas de liquidação; depeg de stablecoins; fluxos anômalos para exchanges; quebras de correlação; sinais de estresse em exchanges (atrasos de saque, mudanças em proof-of-reserves, colapso do token da própria exchange).

## 8. Estratégias por horizonte

Interface comum: cada estratégia declara hipótese, horizonte, universo, dados necessários, regimes permitidos, parâmetros (com faixas plausíveis) e critérios de invalidação, e implementa `generate_signals(snapshot) -> list[Signal]`. A lista abaixo é um **ponto de partida de hipóteses**, não promessa de lucro: cada estratégia precisa passar pelo protocolo da seção 10 antes de receber capital.

Com `instrumentos: [spot]`, todas as estratégias são long/flat: um sinal de baixa significa reduzir a posição ou ir para caixa (stablecoin ou BRL). Estratégias que exigem derivativos (C3, a perna vendida do M2 e M5) ficam só em pesquisa, mas dados de derivativos (funding, OI, liquidações) continuam sendo insumo de análise. Com capital pequeno, as taxas pesam muito no curto prazo: a razão custo/risco cai com stops mais largos e menos giro, e cada estratégia precisa provar que o edge sobrevive às taxas reais da exchange.

### Curto prazo (horas a poucos dias; barras de 5m a 4h)

- **C1.** Rompimento de volatilidade (compressão → expansão) com confirmação de volume/CVD e filtro de regime.
- **C2.** Reversão à média em extremos, condicionada ao posicionamento (funding e OI extremos, cascata de liquidação recém-encerrada).
- **C3.** Carry de funding delta-neutro (spot comprado + perpétuo vendido) quando o funding anualizado supera custos + margem de segurança, monitorando basis, margem, risco de ADL e de contraparte.
- **C4.** Efeitos de sessão e horário (abertura dos EUA, horários de funding). Hipótese a validar.
- **C5.** Reação a eventos classificados (listagens, hacks, macro), somente com timestamps de publicação confiáveis.

### Médio prazo (dias a semanas; barras de 4h a 1D)

- **M1.** Trend following de série temporal (Donchian, médias, momentum multi-lookback) com vol targeting: o baseline robusto clássico.
- **M2.** Momentum cross-sectional: ranking do universo por momentum ajustado ao risco, comprado nos top-N (vendido nos bottom-N via perpétuos, opcional), rebalanceamento periódico, filtros de liquidez e de regime do BTC.
- **M3.** Valor relativo e pares (ETH/BTC, SOL/ETH...) por cointegração e z-score, com stop por quebra estrutural da relação.
- **M4.** Swing por posicionamento, combinando derivativos, on-chain e sentimento (ex.: funding negativo em tendência de alta → potencial short squeeze).
- **M5.** Basis de futuros com vencimento, quando disponível.

### Longo prazo (meses a anos; barras de 1D a 1W)

- **L1.** Alocação estratégica com núcleo BTC/ETH e rebalanceamento por bandas de tolerância.
- **L2.** DCA inteligente: aporte base × multiplicador por valuation on-chain (MVRV-Z, bandas de realized price, Mayer Multiple) e sentimento; realização parcial escalonada em zonas de euforia.
- **L3.** Posicionamento de ciclo: regime de liquidez macro + indicadores on-chain de ciclo, reduzindo exposição gradualmente em sobreaquecimento.
- **L4.** Seleção fundamentalista de altcoins: score com receita e fees reais, crescimento de uso, atividade de desenvolvimento, tokenomics (inflação, unlocks futuros, FDV/MC), concentração de holders, liquidez e risco regulatório; forte penalidade para unlocks relevantes nos 6 a 12 meses seguintes; rebalanceamento trimestral.
- **L5.** Risk parity ou vol target para o sleeve de longo prazo.

A história de cripto tem poucos ciclos completos, então estratégias de ciclo têm baixíssimo poder estatístico: prefira regras simples e robustas, pesos moderados e ceticismo com os resultados.

### Meta-camada

- Alocação entre estratégias por orçamento de risco (risk budgeting/HRP), considerando correlações, com limites mínimos e máximos e ajustes lentos, sem perseguir o desempenho recente.
- Regras explícitas para conflitos entre horizontes (ex.: um sinal de curto prazo nunca zera o núcleo de longo prazo; no máximo faz hedge parcial, se permitido).
- O capital de um sleeve sem estratégia aprovada fica em caixa e não é realocado para outros sleeves sem minha aprovação.

## 9. IA e machine learning

### 9.1 ML para sinais

- Ordem obrigatória: baseline por regras ou linear → gradient boosting (LightGBM/CatBoost) → modelos sequenciais (TCN, Transformers) **somente** se superarem o baseline fora da amostra, após custos e com estabilidade entre períodos.
- Rotulagem pelo método da tripla barreira e **meta-labeling** (o modelo primário define a direção; o secundário decide se age e com que tamanho).
- Features estacionárias (retornos, z-scores, diferenciação fracionária), multi-timeframe e cross-asset; importância medida por MDA/SHAP sob validação purgada; descarte de features instáveis.
- Validação com Purged K-Fold com embargo, CPCV (Combinatorial Purged Cross-Validation) e walk-forward. Nunca embaralhar séries temporais aleatoriamente.
- Probabilidades calibradas (isotônica/Platt) alimentando o dimensionamento; intervalos por predição conformal.
- Monitoramento de drift (PSI/KS nas features, decaimento de desempenho), retreino agendado com champion/challenger e rollback automático.
- Experimentos rastreados no MLflow: parâmetros, hash do snapshot de dados, commit, métricas e número de trials.

### 9.2 LLM: usos

Se `ia.habilitada` for `false`, esta camada não é implementada: relatórios e explicações usam templates determinísticos e as notícias são classificadas por regras e palavras-chave. Projete as interfaces (ex.: `NewsClassifier`, `ReportWriter`) para que a camada de LLM possa ser ligada depois sem refatoração.

- Classificar notícias e posts e extrair eventos estruturados: tipo de evento, ativos afetados, sentimento, novidade, credibilidade da fonte, horizonte provável de impacto.
- Gerar os relatórios diário e semanal em português, combinando Estado de Mercado, posições e riscos.
- Explicar cada trade em linguagem natural para o diário.
- Atuar como assistente de pesquisa: propor hipóteses (que passam pelo protocolo da seção 10 como qualquer outra) e responder perguntas sobre os dados por meio de ferramentas somente leitura.

### 9.3 LLM: regras

- O LLM **nunca** envia ordens, nunca acessa chaves e nunca altera limites de risco. Sua saída é uma feature estruturada, validada por schema, que passa pelo mesmo pipeline de validação e risco de qualquer outro sinal. Se a API falhar, o sistema segue sem ela.
- **Viés de look-ahead dos LLMs:** o modelo conhece os eventos anteriores ao seu corte de treinamento, então backtests de sinais de LLM sobre notícias anteriores a esse corte são contaminados. Avalie esses sinais apenas em períodos posteriores ao corte do modelo ou em paper trading, e registre isso no strategy card.
- **Prompt injection:** texto de notícias e redes sociais é entrada não confiável. Ele nunca altera instruções, a saída segue um schema estrito e o componente que processa texto externo não tem ferramentas com efeitos colaterais.
- **Reprodutibilidade e custo:** as respostas de LLM não são determinísticas. Guarde-as em cache por hash do conteúdo + versão do prompt + modelo, para que os backtests sejam reproduzíveis e nada seja pago duas vezes. Use a Batch API em backfills históricos e prompt caching nas instruções fixas, meça o custo por tarefa e respeite `orcamento_mensal_llm_usd`.
- **Implementação:** SDK oficial `anthropic`, com os modelos definidos em `ia`. A API evolui rápido, então consulte a documentação atual antes de codificar (thinking adaptativo controlado por `effort`, structured outputs via `output_config`, ausência de prefill, tratamento de `stop_reason: "refusal"`). Monte um pequeno conjunto de avaliação com notícias rotuladas por mim para medir a qualidade da classificação e comparar modelos e prompts.

## 10. Pesquisa, backtest e validação

### 10.1 Engine

- Orientada a eventos, barra a barra (tick/L2 no curto prazo, quando houver dados), determinística, multiativo e multiestratégia.
- Spot e derivativos: funding periódico, margem, preço de liquidação pelo mark price, ADL e ordens reduce-only.
- Execução simulada com fills parciais, latência, tipos de ordem, premissa conservadora de fila para ordens limitadas, taxas por tier, slippage calibrado com dados reais de book, regras de tick, lot e notional mínimo, e delistagens.
- Usa exatamente o mesmo código de estratégia, portfólio e risco do modo real.

### 10.2 Protocolo obrigatório por estratégia

1. **Strategy card escrito antes do teste:** hipótese, racional econômico, dados, parâmetros e faixas, comportamento esperado por regime, modos de falha e critérios de abandono.
2. **Divisão temporal:** pesquisa / validação / holdout final (ex.: os últimos 12 a 18 meses, intocados até a aprovação final e usados uma única vez).
3. **Walk-forward** (ancorado e rolante) com reotimização; reporte a curva concatenada fora da amostra.
4. **CPCV** para a distribuição do Sharpe; **PBO** (Probability of Backtest Overfitting) via CSCV; **Deflated Sharpe Ratio** considerando todas as tentativas registradas.
5. **Robustez de parâmetros:** mapas de calor e platôs. Rejeite estratégias que dependem de picos estreitos; perturbar os parâmetros em ±20% não pode destruir o resultado.
6. **Sensibilidade a custos:** resultado com 1×, 2× e 3× os custos estimados, e custo de break-even.
7. **Monte Carlo:** bootstrap em blocos dos retornos e trades para a distribuição de drawdowns; comparação com entradas aleatórias usando as mesmas regras de saída.
8. **Regimes e estresse:** desempenho por regime e por ano; cenários de crise: março/2020 (COVID), maio/2021, maio/2022 (LUNA/UST), novembro/2022 (FTX), março/2023 (depeg do USDC), agosto/2024 (desmonte do carry trade do iene), 10 e 11 de outubro de 2025 (a maior cascata de liquidações da história) e eventos mais recentes que você identificar.
9. **Robustez de universo:** funciona em vários ativos e exchanges, não só em um.
10. **Capacidade:** capital máximo antes que o slippage consuma o edge.
11. **Benchmarks:** buy & hold de BTC, DCA em BTC, 50/50 BTC/ETH rebalanceado; alfa e beta em relação ao BTC.
12. **Critérios mínimos** (padrões iniciais, ajustáveis na configuração): pelo menos 100 trades fora da amostra no curto prazo (ou período equivalente nos horizontes mais longos); PBO < 0,25; probabilidade do Deflated Sharpe ≥ 0,90; Sharpe fora da amostra, após custos, acima do benchmark; drawdown máximo dentro do limite do sleeve.

### 10.3 Métricas e relatórios

- CAGR, volatilidade, Sharpe, Sortino, Calmar, drawdown máximo e duração, Ulcer Index, VaR e CVaR (95/99), assimetria, curtose, tail ratio, taxa de acerto, payoff, profit factor, expectativa por trade (em R e em %), tempo médio em posição, exposição, turnover, custos como % do retorno, concentração do P&L nos 5 maiores trades, heatmap mensal, Sharpe rolante, beta ao BTC e correlação com as demais estratégias.
- Com aportes periódicos (DCA), meça o retorno ponderado pelo tempo (TWR) e o ponderado pelo dinheiro (XIRR). Uma curva de patrimônio que cresce por causa dos aportes não é retorno.
- Relatório HTML por experimento, com gráficos, salvo junto com o hash da configuração, o hash dos dados e o commit. Todo experimento entra no registro de pesquisa, inclusive os fracassos.

### 10.4 Ferramentas de pesquisa

- **Análise de fatores:** IC e rank IC de cada feature contra retornos futuros em vários horizontes, decaimento do IC, spreads entre quantis e turnover do fator.
- **Estudos de evento:** retorno, volatilidade e volume médios ao redor de tipos de evento (FOMC, CPI, unlocks, listagens, vencimentos, cascatas de liquidação), com intervalos de confiança.
- **Lead-lag:** relações de antecedência entre ativos, exchanges e mercados (ex.: perpétuo vs. spot, Coinbase vs. Binance, Nasdaq vs. BTC).

## 11. Risco e portfólio

Todos os limites são configuráveis e versionados, e só mudam com minha aprovação registrada.

- **Por ordem (pré-trade):** proteção contra fat-finger (valor acima de X% do capital ou preço a mais de Y% do mid → rejeitar), saldo e margem, notional mínimo, status do símbolo, limite de ordens por minuto, detecção de duplicatas, slippage máximo tolerado.
- **Por trade:** risco = `risco_maximo_por_trade` do capital do sleeve, com stop calculado pela volatilidade (ex.: ATR) definindo o tamanho da posição; custos estimados acima de `custo_maximo_por_trade_em_R` → rejeitar; nível de invalidação obrigatório; stop de tempo; nada de fazer preço médio contra a posição, exceto em estratégias projetadas para isso (como o DCA de longo prazo).
- **Por estratégia:** alocação máxima; drawdown máximo (atingiu → pausa e revisão); limite de perdas consecutivas → pausa temporária; **monitor de desvio** que pausa a estratégia automaticamente se o desempenho real sair das bandas de confiança do backtest e do paper.
- **Por portfólio:** exposição bruta e líquida; alavancagem máxima; limites por ativo (ex.: até 30% em BTC ou ETH, 5 a 10% por altcoin), por setor e por cluster de correlação; volatilidade-alvo; limite de CVaR; perda diária máxima → bloqueia risco novo e reduz o curto prazo; drawdown máximo total → para tudo e exige reset humano.
- **Contraparte:** limite de capital por exchange; diversificação de stablecoins com monitor de depeg; monitor de saúde das exchanges; saque periódico de lucros; sleeve de longo prazo preferencialmente em autocustódia (o sistema apenas acompanha endereços watch-only). Com uma única exchange, o risco de contraparte fica concentrado: mantenha nela só o capital dos sleeves que operam, saque lucros periodicamente e trate os alertas de saúde da exchange com prioridade máxima.
- **Derivativos (se habilitados):** alavancagem máxima da configuração; margem isolada por padrão; distância mínima até o preço de liquidação (ex.: pelo menos 3× o ATR diário); custo de funding contabilizado; atenção ao risco de ADL; saídas sempre reduce-only.
- **Dimensionamento:** vol targeting; Kelly fracionário (no máximo 0,25 Kelly) limitado por todos os limites acima; ajuste pela confiança calibrada; HRP ou risk parity entre estratégias.
- **Kill switch:**
  - manual: CLI, botão no dashboard e comando no Telegram com PIN;
  - automático: violação de limites, dados atrasados, erros repetidos de exchange, divergência na reconciliação, slippage anormal, relógio dessincronizado;
  - ações configuráveis: bloquear ordens novas, cancelar ordens abertas, zerar posições de curto prazo;
  - testado periodicamente com simulações (drills).
- **Stress diário do portfólio atual:** BTC −30% em 24h; altcoins ±50%; depeg de 10% em uma stablecoin; exchange congelada; funding extremo; correlações indo a 1.

## 12. Execução (OMS/EMS)

- Máquina de estados de ordem persistida (nova → enviada → aceita → parcialmente executada → executada, cancelada, rejeitada ou expirada), com `client_order_id` idempotente e retries seguros.
- Reconciliação periódica de saldos, posições e ordens abertas entre o estado interno e as exchanges; divergência → alerta + modo seguro.
- Tipos de ordem: limit, post-only, IOC, market com proteção de slippage, stop e stop-limit, reduce-only, OCO/bracket quando suportados. **Stops de proteção ficam na própria exchange**, para continuarem valendo se o sistema cair.
- Algoritmos: maker-first com timeout e fallback para taker; fatiamento TWAP/VWAP para ordens maiores; limite de participação no volume. Com capital pequeno, as taxas dominam: prefira ordens maker (post-only), avalie os descontos de taxa da exchange (ex.: pagar taxas com BNB na Binance, mantendo só um saldo mínimo como custo operacional) e evite giro desnecessário.
- Implementation shortfall (preço de decisão vs. preço executado) medido por ordem, realimentando o modelo de custos.
- Respeito às regras das exchanges: precisão, tick, lot, notional mínimo, rate limits por peso, janelas de manutenção; reconexão de WebSocket com recuperação de gaps e fallback REST.
- Relógio sincronizado e latência monitorada. Hospedar perto das exchanges só importa para o curto prazo.

## 13. Modos de operação e liberação de capital real

Esteira: `research` → `backtest` → `paper` (dados reais em tempo real com fills simulados realistas, ou testnet) → `live_pilot` (dinheiro real, fração pequena do capital, ex.: 5 a 10%, com tamanhos mínimos) → `live` (escala gradual: 25% → 50% → 100% do alocado).

**Portões de promoção** (padrões ajustáveis; todos exigem minha aprovação explícita e registrada):

- **backtest → paper:** protocolo da seção 10 completo e strategy card aprovado.
- **paper → live_pilot:** no mínimo 4 a 8 semanas (curto prazo) ou N sinais (médio e longo prazo); resultados dentro das bandas esperadas; zero bugs críticos; reconciliação 100%; drill do kill switch aprovado; `docs/COMPLIANCE.md` revisado.
- **live_pilot → live:** 1 a 3 meses; slippage real ≤ modelo + tolerância; desempenho consistente; checklist de segurança concluído.
- **Rebaixamento automático:** desvio fora das bandas, violação de limites ou erros repetidos.

**Níveis de automação**, definidos por sleeve (o longo prazo pode ficar em alertas enquanto o curto roda automático):

- `alertas`: o sistema sugere e eu executo manualmente.
- `semi_automatico`: o sistema prepara a ordem e eu aprovo no Telegram ou no dashboard; sem aprovação dentro do prazo, a ordem expira.
- `automatico`: execução dentro de limites rígidos; qualquer mudança de limite exige aprovação humana e fica registrada.

**Proteções do modo real:** flag explícita + confirmação + chaves separadas por ambiente; nada roda em real por padrão; testes automatizados jamais tocam endpoints reais (checagem de ambiente e conjuntos de chaves distintos).

## 14. Interface, alertas, relatórios e diário

- **Dashboard:** Estado de Mercado com cada dimensão explicada; heatmaps (setores, correlações, funding); gráficos com sinais e ordens plotados; posições e P&L por sleeve, estratégia e exchange; painel de risco (exposição, VaR/CVaR, distância de liquidação, uso dos limites); saúde do sistema (dados atrasados, erros, latência); resultados de pesquisa e comparação de estratégias.
- **Alertas no Telegram:** sinais, ordens e fills, violações de limite, kill switch, anomalias de mercado, falhas de dados e eventos do calendário, com níveis de severidade, agrupamento e controle de spam.
- **Relatórios automáticos:** diário (o que mudou no mercado, posições, riscos e agenda), semanal (desempenho, atribuição de P&L por estratégia e fator, desvios em relação ao esperado, decisões pendentes) e mensal (revisão de estratégias e consolidação fiscal). Com `ia.habilitada: false`, os textos vêm de templates determinísticos.
- **Diário de trades:** para cada trade, o motivo (sinais e scores), o Estado de Mercado na entrada, o plano (stop, alvo, prazo), a execução (slippage), o resultado, a análise pós-trade automática e minhas anotações.
- **Módulo fiscal:** histórico completo de operações, custo médio, ganhos e perdas por período e relatórios de apoio à declaração conforme a jurisdição configurada (padrão: Brasil), com conversão cambial na data de cada operação (para fins fiscais, a taxa definida na configuração, ex.: PTAX). Alíquotas, isenções e obrigações acessórias ficam num arquivo de configuração versionado, nunca no código, porque a legislação brasileira sobre criptoativos mudou várias vezes recentemente. Os relatórios recomendam validação com um contador.

## 15. Segurança

- **Chaves de API:** apenas permissões de leitura e trade; **saque sempre desabilitado**; whitelist de IP; chaves separadas por ambiente (paper, piloto, real) e, quando possível, subcontas por sleeve.
- **Segredos:** nunca no código, em logs, no git ou em prompts de LLM. `.env` só em desenvolvimento (e no `.gitignore`); em produção, um gerenciador de segredos. Varredura de segredos no CI (gitleaks) e rotação periódica de chaves.
- **Cadeia de suprimentos:** cripto é alvo frequente de pacotes maliciosos (typosquatting no PyPI e no npm). Versões fixadas em lockfile, conferência do nome exato de cada pacote, preferência por bibliotecas consolidadas e `pip-audit` no CI.
- **Dashboard e API:** autenticação obrigatória, escuta em localhost por padrão, acesso remoto só por VPN (ex.: Tailscale) ou túnel SSH, nunca expostos diretamente à internet. O bot de Telegram aceita comandos apenas do meu chat ID, com PIN para comandos críticos.
- **Auditoria:** log append-only de decisões, ordens, aprovações e mudanças de configuração.
- **Backups** do banco e das configurações, com runbook de recuperação de desastres.
- **Modelo de ameaças documentado:** chave vazada, servidor comprometido, pacote malicioso, prompt injection via notícias, exchange comprometida ou insolvente.
- **Autocustódia:** o sistema nunca guarda seeds ou chaves privadas de carteiras; acompanha a carteira fria apenas por endereços watch-only.

## 16. Engenharia e qualidade

- Tipagem estrita (mypy ou pyright), ruff e pre-commit.
- **Testes:** unitários; de integração com respostas reais de exchanges gravadas como fixtures; property-based (Hypothesis) para as invariantes de risco, dimensionamento e contabilidade; regressão "golden" para backtests; smoke test ponta a ponta em paper.
- **Teste anti-vazamento:** alterar ou embaralhar os dados posteriores a um instante t não pode mudar nenhuma decisão tomada até t. Ele roda para todas as features e estratégias.
- Valores monetários em `Decimal` (ou inteiros em unidades mínimas) na contabilidade e nas ordens; float apenas na análise.
- Contabilidade (P&L, taxas, funding, custo médio) reconciliada com os extratos das exchanges e testada com cenários conhecidos.
- Cobertura de pelo menos 90% nos módulos de risco, execução e contabilidade.
- Logs estruturados (JSON) com correlation ID ligando sinal → ordem → fill; métricas no Prometheus; alertas de saúde.
- Configuração como código: YAML validado por pydantic, com o hash da configuração em todo relatório.
- Documentação viva: README, ARCHITECTURE.md, ADRs, strategy cards, runbooks (iniciar e parar, incidentes, kill switch, rotação de chaves, queda de exchange) e CHANGELOG.
- Git desde o primeiro dia, com commits pequenos (Conventional Commits) e CI rodando lint, tipos, testes e varredura de segredos.

## 17. Roadmap

| Fase | Entregas | Critérios de aceite |
|---|---|---|
| 0. Fundação | `ARCHITECTURE.md`, `ROADMAP.md` detalhado, ADRs (engine, armazenamento, orquestração), `DATA_SOURCES.md` (disponibilidade, limites e preço atuais de cada fonte da seção 6.1 e o conjunto inicial dentro do orçamento), esqueleto do repositório, tooling, configuração, logging, Docker Compose e o arquivo de memória do projeto | Checks passando; ADRs aprovadas por mim |
| 1. Dados de mercado | Conector CCXT da Binance (spot para operar; dados públicos de perpétuos para análise), backfill de OHLCV, funding e OI, gravação contínua dos dados de histórico curto, WebSockets, camadas raw e normalizada, qualidade, universo point-in-time | Pelo menos 3 anos de dados diários e horários do universo; relatório de qualidade sem falhas críticas; reconexão e reparo de gaps testados |
| 2. Backtest e baselines | Engine com custos, funding e slippage; métricas e relatórios; benchmarks; M1 (trend following) e C1 (rompimento de volatilidade) como primeiras estratégias, alinhadas ao foco em médio e curto prazo; L2 (DCA inteligente) logo depois | Testes golden; relatórios reproduzíveis; teste anti-vazamento passando; benchmarks calculados |
| 3. Inteligência v1 | Estado de Mercado (tendência, volatilidade, derivativos, estrutura), regimes v1, dashboard, relatório diário | Snapshots históricos reconstruíveis; dashboard e relatório diário funcionando |
| 4. Risco, portfólio e paper | Motor de risco completo, kill switch, construção de portfólio, OMS com broker simulado e paper em tempo real, reconciliação, alertas no Telegram | Testes de propriedade dos limites; drill do kill switch; 2 semanas de paper contínuo sem falha crítica |
| 5. Inteligência completa | On-chain, macro, fluxos, sentimento e opções; todas as dimensões; anomalias; ferramentas de pesquisa da seção 10.4; relatório semanal | Todas as fontes com qualidade monitorada; scores explicados e reconstruíveis |
| 6. Biblioteca de estratégias | Curto e médio prazo primeiro (C1, C2, C4, C5, M1–M4), depois L1–L5; C3 e M5 só em pesquisa enquanto o projeto for só spot; strategy cards; meta-alocação | Relatório completo do protocolo para cada estratégia; só as aprovadas vão para paper |
| 7. ML e LLM | Feature store, tripla barreira, meta-labeling, LightGBM, MLflow, monitoramento de drift; camada LLM com conjunto de avaliação, se `ia.habilitada` | ML só entra se superar o baseline sem ML fora da amostra, após custos e com DSR e PBO aprovados |
| 8. Produção e piloto real | Hardening de segurança, deploy na VPS, monitoramento 24/7, runbooks, piloto com capital pequeno em modo semi-automático | Portões da seção 13 cumpridos e minha aprovação explícita |
| 9. Escala e melhoria contínua | Escala gradual, revisão periódica das estratégias, retreinos, novas hipóteses, post-mortems | Revisões mensais documentadas |

## 18. Como você deve trabalhar comigo

1. **Planeje antes de codar.** Leia este documento inteiro, faça só as perguntas que realmente bloqueiam (no máximo 5) e então produza `docs/ARCHITECTURE.md`, `docs/ROADMAP.md` (tarefas granulares por fase) e as ADRs iniciais. Aguarde minha aprovação.
2. **Mantenha a memória do projeto.** Crie e mantenha na raiz um `CLAUDE.md` (ou o arquivo de memória equivalente da ferramenta que estiver usando) com resumo do projeto, convenções, comandos, decisões e status de cada fase, além de `docs/PROGRESS.md`. Atualize ao fim de cada sessão: o projeto vai durar muitas sessões e o contexto não pode se perder. Este documento fica em `docs/SPEC.md` como especificação de referência.
3. **Uma fase por vez, em incrementos verticais pequenos:** implementar → testar → executar → mostrar evidência (saída de comandos, relatórios) → commit.
4. **Ao fim de cada fase,** apresente o que foi feito, como eu verifico, as limitações conhecidas, os riscos e os próximos passos. Pare e aguarde minha aprovação.
5. **Verifique antes de afirmar.** Nunca diga que algo funciona sem executar. Na dúvida sobre uma API externa (endpoint, limites, preço, termos), consulte a documentação oficial; se não conseguir, diga explicitamente.
6. **Pergunte antes de:** contratar serviço pago, mudar limites de risco, habilitar alavancagem, derivativos ou qualquer operação real, apagar dados ou fazer mudanças grandes de arquitetura.
7. **Seja crítico.** Aponte riscos, premissas frágeis e alternativas melhores. Se eu pedir algo que aumente o risco (ex.: alavancagem de 20×), mostre as consequências com números e proponha alternativas mais seguras.
8. **Prefira o simples e comprovado.** Nada de otimização prematura nem dependências desnecessárias.
9. **Ensine na medida certa.** Considerando meu nível em `perfil`, explique brevemente cada conceito importante na primeira vez que ele aparecer (ex.: walk-forward, PBO, meta-labeling).
10. **Idioma:** comunicação, documentação, relatórios e dashboard em português do Brasil; código e identificadores em inglês.

## 19. Primeira tarefa

Comece pela Fase 0, sem escrever código de produção ainda:

1. Resuma em até 10 linhas o sistema que você entendeu.
2. Faça as perguntas bloqueantes (no máximo 5), se houver.
3. Proponha `docs/ARCHITECTURE.md` e as ADRs iniciais, principalmente a escolha da engine de backtest e operação, com trade-offs.
4. Proponha `docs/ROADMAP.md` com tarefas granulares e critérios de aceite por fase.
5. Aguarde minha aprovação.
