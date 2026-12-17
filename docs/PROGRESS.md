# PROGRESS.md

## Fase 0 — Fundação

### 0a. Planejamento — concluída (2026-12-08)
- SPEC, ARCHITECTURE, ROADMAP, ADRs 0001–0006 aprovados pelo Fellipe.
- Perguntas bloqueantes respondidas (DECISIONS_LOG.md).

### 0b. Esqueleto — concluída (aprovada em 2026-12-08)
| ID | Status | Evidência |
|---|---|---|
| F0.10 repositório + estrutura | ✅ | github.com/xinitz10/crypto-intel (privado) |
| F0.11 pyproject + uv.lock (Python 3.12) | ✅ | `uv sync --frozen` |
| F0.12 ruff, pyright strict, pytest, hypothesis, pre-commit | ✅ | `make check` verde |
| F0.13 contratos import-linter | ✅ | 3 contratos; teste prova que violação quebra o build |
| F0.14 CI GitHub Actions | ✅ | `.github/workflows/ci.yml`; verde desde 9f3b4a1 (dois pushes anteriores falharam no lint e foram corrigidos) |
| F0.15 config pydantic + config_hash | ✅ | `uv run ci config check` |
| F0.16 Clock + proibição de `datetime.now()` | ✅ | teste de arquitetura TID251 |
| F0.17 logging JSON com correlation_id | ✅ | `tests/unit/test_logging.py` |
| F0.18 Docker Compose (Postgres) | ✅ | Postgres `healthy` no WSL2 do Fellipe (2026-12-08); `make check` 19 passed no PC dele |
| F0.19 CLAUDE.md + PROGRESS.md | ✅ | este arquivo |
| F0.20 DATA_SOURCES.md | ✅ v1 | Binance, DefiLlama, Coin Metrics, CoinGecko, Alternative.me e Deribit verificados; FRED, mempool.space e Stooq a confirmar antes da Fase 5 |
| F0.21 COMPLIANCE.md | ✅ v1 (2026-12-15) | validado com contador (DECISIONS_LOG #15); contagem conservadora das trocas por USDT |
| F0.22 taxas e filtros oficiais Binance | ✅ | taxas da página oficial em `configs/fees/binance.yaml`; filtros por símbolo passam a ser lidos de `exchangeInfo` na F1.05 |
| F0.23 moeda de caixa + isolamento do capital | ⚠ parcial | caixa em USDT decidido. A Binance Brasil não oferece subconta; combinado com o Fellipe (2026-12-15) mover o isolamento para o portão da Fase 8: antes de dinheiro real, chave só para negociar, com saque desligado |

## Próximos passos
1. **Fase 0 fechada em 2026-12-15** (F0.21 validado com contador; F0.23 no portão da Fase 8). Histórico: a Fase 0 ficou aberta por decisão do Fellipe (painel, 2026-12-08): só fecha quando F0.21 (validar COMPLIANCE com contador) e F0.23 (criar a subconta) estiverem concluídas. Em 2026-12-15 o F0.23 foi para o portão da Fase 8 (a Binance Brasil não tem subconta), combinado com o Fellipe. A Fase 1 segue normalmente em paralelo.

## Fase 1 — Dados de mercado — concluída (2026-12-08)

### Entrega 1 — histórico de candles (2026-12-08)
| ID | Status | Evidência |
|---|---|---|
| F1.01 schema de barras com event_time / available_time / ingest_time | ✅ (barras) | `data/normalize/klines.py` (`BAR_SCHEMA`) |
| F1.02 Parquet com escrita atômica + manifesto SHA-256; raw imutável | ✅ | `data/storage.py`, testes de imutabilidade e falha no meio da escrita |
| F1.03 downloader data.binance.vision com `.CHECKSUM` | ✅ (klines mensais) | 46 meses reais de BTCUSDT 1h baixados e conferidos em 18 s |
| F1.04 normalização raw → normalized | ✅ (klines) | trata timestamps em ms (até 2024) e µs (desde 2025-01) |

Resultado real (BTCUSDT 1h, 2023-01 a 2026-10): 33.599 candles, 1 lacuna verdadeira (2023-03-24 13:00 UTC, parada da Binance spot), ~4 MB no total.
Observação: o arquivo mensal de 2026-11 ainda não estava publicado em 2026-12-08 → próxima entrega inclui arquivos diários.

Verificado no PC do Fellipe em 2026-12-08: mesmo resultado (33.599 candles, 1 lacuna).

### Entrega 2 — mês corrente, funding e open interest (2026-12-08)
| Item | Status | Evidência real |
|---|---|---|
| Candles do mês corrente via arquivos diários | ✅ | BTCUSDT 1h até 2026-12-07 23:00 (34.487 candles); 2026-11 e 2026-12 montados com diários |
| Funding USD-M (mensal) | ✅ | 7.578 registros, 2020-01 a 2026-11, 0 lacunas |
| Métricas USD-M 5 min (OI, long/short) | ✅ | 413.435 registros, 2023-01 a 2026-12-06, em 70 s |
| Problemas reais de qualidade encontrados | 📋 | 4 lacunas (maior: 2024-02-16 13:30 → 2024-02-17, 125 pontos); 354 registros de OI inválidos (0E-8) e campos vazios → gravados como nulo |

Mudança de layout do raw: agora `raw/binance_vision/<mercado>/<monthly|daily>/<dataset>/...`. A pasta antiga `raw/binance_vision/spot/klines` (entrega 1) ficou órfã e pode ser ignorada.

### Entrega 3 — universo point-in-time (2026-12-08)
| Item | Status | Evidência real |
|---|---|---|
| Catálogo de pares (inclui deslistados) | ✅ | listagem do bucket: 776 pares USDT |
| Regras de exclusão (`configs/universe.yaml`) | ✅ | 78 excluídos: 48 tokens alavancados, 21 stablecoins, 6 wrapped/tokenizados, 3 fiat (`ci universe show --exclusions`) |
| Candles diários dos candidatos | ✅ | 673 pares desde 2022-06; ~35 mil arquivos conferidos por checksum |
| Seleção mensal point-in-time | ✅ | 48 meses (2023-01 a 2026-12); 68 ativos diferentes passaram pelo universo; meses com menos de 15 quando poucos ativos passam de US$ 20 mi/dia |
| Testes | ✅ | 71 testes: futuro não vaza, JUP não é "alavancado", relistagem tipo LUNA zera a idade, deslistado sai, falha em um par impede salvar |

Universo de 2026-12: BTC, ETH, ZEC, SOL, XRP, NEAR, BNB, PEPE, UNI, DOGE, TRX, ENA, SUI (13 ativos com volume mediano ≥ US$ 20 mi/dia).
Verificado no PC do Fellipe em 2026-12-08: resultado idêntico (776 pares, 78 excluídos, 673 candidatos, 48 meses, mesma lista de 2026-12); 35.070 arquivos baixados do zero.
Limitação: como o download começa em 2022-06, "dias de histórico" fica limitado a esse início (214 dias em 2023-01). Não afeta a regra de 180 dias.
Filtros por símbolo (exchangeInfo: lote mínimo, passo de preço) ficam para a F1.05, que precisa rodar no PC do Fellipe.

Pendências do universo (auditoria de 2026-12-08, SPEC §6.2):
- ~~renomeações/migrações de token~~ ✅ 17 trocas configuradas e conferidas com os dados (`ci universe renames`); efeito real: S (ex-FTM) entra no universo de 2025-04 no lugar de AVAX. 6 suspeitas (ex.: GAL→G 1:60, OM→MANTRA 1:4) aguardam confirmação oficial;
- ~~filtros de spread e profundidade~~ ✅ `ci universe check` (ao vivo): spread máximo 10 bps e profundidade mínima de 50 mil USDT a ±1%, em cada lado. Não existe histórico grátis de livro de ofertas spot, então o filtro vale só daqui para frente; cada medição fica guardada com `available_time`. Sinais de manipulação ficam para o relatório de qualidade (entrega 4);
- ~~candles de 1h só para BTCUSDT~~ ✅ `ci universe bars --interval 1h`: 69 moedas (todas que já passaram pelo universo, mais nomes antigos como MATIC e FTM), 2.249.854 candles de 2022-06 a 2026-12-07, 5.274 arquivos, ~190 MB. Lacunas: só a parada geral da Binance em 2023-03-24 (1 hora) nas 49 moedas que já existiam na época.

### Entrega 4 — relatório de qualidade (2026-12-08)
`ci data quality --interval 1h` → `data/reports/quality/<data>_1h.md` (+ Parquet com cada achado).
Resultado real (69 moedas, 2.249.854 candles 1h):
- 1 parada geral da Binance (2023-03-24 13:00, 49 moedas); nenhuma lacuna isolada; nenhum feed congelado; nenhum volume alto com preço parado.
- 17 movimentos fortes do mercado inteiro (maior: 2025-10-10 21:00, 53 moedas), reais.
- 500 saltos extremos isolados (mais em DEXE, OM, PEOPLE) e 18 picos que voltam no candle seguinte (bad tick ou pump-and-dump; ex.: PEOPLE 2024-01-03 +37% e −51%).
- Funding BTC sem lacunas; open interest BTC com 4 lacunas e 354 valores inválidos (já conhecidos).
Ainda não coberto: divergência entre exchanges (só Binance por enquanto) e feed congelado em tempo real (entrega 5).

### Entrega 5 — preços ao vivo e reparo de buracos (2026-12-08)
`ci live record --interval 1h --minutes N` (0 = sem parar; Ctrl+C encerra), módulo `data/ingest/live.py`.
| Tarefa | Status | Evidência |
|---|---|---|
| F1.10 WebSocket de klines com reconexão | ✅ (klines) | stream combinado em `wss://data-stream.binance.vision`; guarda só candles fechados; reconecta com espera exponencial + aleatória (até 60 s). bookTicker e depth top-20 ficam para quando a estratégia precisar |
| F1.11 reparo de gaps via REST | ✅ | antes de cada conexão confere os últimos 3 dias e busca o que falta em `/api/v3/klines` (páginas de 1000, descarta o candle em andamento). Teste: gap de 1 dia (1.440 candles 1m) preenchido; candles reparados ficam marcados com `source = binance_api`, os ao vivo com `binance_ws` |
| Point-in-time | ✅ | `available_time` do candle ao vivo = o instante em que ele realmente chegou (nunca antes do fechamento + latência) |
| Não sobrescreve | ✅ | candle já guardado sempre vence (arquivos oficiais continuam sendo a fonte principal) |
| F1.12 gravação contínua 72 h | ✅ (2026-12-14) | ver detalhes em "Portão da Fase 4" |

### Fechamento da Fase 1 (decisão do Fellipe, cartão de 2026-12-08)
Critérios de aceite cumpridos: mais de 3 anos de candles diários e de 1h para todo o universo, relatório de qualidade sem falha crítica, reconexão e reparo de buracos testados (inclusive ao vivo no PC do Fellipe). **Adiadas para antes do paper trading (Fase 4):**
- F1.12 gravação contínua por 72 h;
- F1.13 rotinas automáticas (APScheduler + `job_runs` no Postgres);
- F1.14 espaço em disco real vs. previsto;
- F1.09 conector CCXT (hoje coberto pelo cliente próprio `BinanceMarketClient`, com 429/418 testados).

### Entregas da Fase 1
3b. ✅ Testado ao vivo no PC do Fellipe em 2026-12-08: 3.763 pares lidos; 11 de 13 aprovados (PEPE 27,7 bps e ENA 11,1 bps reprovados por spread, ambos limitados pelo tamanho do passo de preço). Depois do teste, o `check` passou a medir 3 vezes e usar a mediana. Regras por par via exchangeInfo (F1.05: passo de preço, lote, valor mínimo, em Decimal), spread/profundidade e renomeações de token.
3c. ✅ Candles de 1h para todos os ativos que já passaram pelo universo.
4. ✅ Relatório de qualidade.
5. ✅ WebSockets e reparo de gaps (gravação contínua de 72 h pendente).

## Fase 2 — Backtest e baselines — concluída (2026-12-09)

### Entrega 1 — base do simulador (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.01 contratos de domínio | ✅ | `core/events.py`: `Bar`, `Signal`, `TargetPosition`, `RiskDecision`, `OrderIntent`, `OrderUpdate`, `Fill`; imutáveis, UTC obrigatório, `available_time >= event_time`, Decimal em preço e quantidade, spot só LONG/FLAT, posição-alvo nunca negativa, veto de risco sempre com motivo, ordem sempre ligada a uma decisão de risco |
| F2.02 `EventLoop` determinístico | ✅ | `backtest/event_loop.py`: fila por `(available_time, prioridade, seq)`; `log_hash()` igual em rodadas iguais (teste) |
| F2.03 dados históricos point-in-time | ✅ | `data/sources.py` (`HistoricalBarSource`); teste de propriedade (Hypothesis): nenhum evento entregue antes do `available_time`; fonte fora de ordem ou evento no passado ⇒ erro (falha fechada) |
Demonstração: `ci backtest replay` reproduz os candles guardados duas vezes e compara as impressões digitais.

### Entrega 2 — contabilidade por sleeve (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.04 `Ledger` em Decimal por sleeve | ✅ | `core/ledger.py`: caixa, saldos, custo médio (taxa de compra entra no custo), resultado realizado, taxas em USDT, no próprio ativo ou em BNB; nada fica negativo (fill recusado não muda nada); diário de movimentos com `reconcile()`; trade repetido é ignorado. Cenários feitos à mão batem centavo a centavo; teste de propriedade (Hypothesis, 150 sequências aleatórias): `patrimônio - aportes = realizado + não realizado`, exato |
Demonstração: `ci backtest ledger-demo` (compra e venda de BTC com dados reais e taxa de 0,1%).

### Entrega 3 — modelo de custos (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.05 `CostModel` | ✅ (v1) | `core/costs.py`: taxa (lida de `configs/fees/binance.yaml`), meio spread e slippage pelo tamanho frente à profundidade ±1% (o maior entre a regra linear e a da raiz quadrada); ativo sem medição usa os limites do universo (10 bps, 50 mil USDT), de propósito pessimista; `cost_to_risk` para o limite de 0,20 da SPEC. Calibração: `data/cost_calibration.py` anda pelos livros de ofertas guardados e compara com o modelo (`ci backtest costs`, relatório em `data/reports/costs/`) |
Primeira calibração (13 livros reais no PC do Fellipe, 2026-12-08 12:47 UTC): só com a regra linear o modelo cobrou menos que a realidade em 16 de 65 casos (pior: ZEC, 5 mil USDT, 2,7×); os livros são mais finos perto do topo. Acrescentada a regra da raiz quadrada (coeficiente 0,2): nesses mesmos livros nenhum caso fica abaixo do real. O coeficiente saiu de uma única medição e precisa ser reconferido com mais livros. O `ledger-demo` passou a usar a mesma tabela de taxas (0,075% com BNB).
Limite conhecido: só há livros de ofertas a partir de 2026-12-08 (não existe histórico grátis); a calibração melhora conforme mais medições forem guardadas.

### Entrega 4 — executor simulado de ordens (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.06 `SimBroker` conservador | ✅ | `execution/adapters/sim_broker.py`: nunca executa no candle da decisão (só em candles que ainda estavam abertos quando a ordem foi conhecida); mercado = abertura piorada por meio spread + slippage do `CostModel`, arredondada contra nós no passo de preço; limitada só executa se o preço **atravessar** o limite em ≥ 1 tick (taxa maker); no máximo 10% do volume do candle por candle (execuções parciais); filtros reais da Binance (passo, lote, valor mínimo) no envio; par sem regras ou sem preço de referência ⇒ recusada |
| Porta `Broker` | ✅ | `core/ports.py`: `submit`, `cancel`, `on_bar` (mesma interface para paper e live na Fase 4) |
Demonstração: `ci backtest sim-demo` liga tudo (candles → relógio → ordem → SimBroker → contabilidade), duas vezes.

### Entrega 5 — controle de ordens e tamanho das posições (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.07 OMS v1 | ✅ | `execution/oms.py`: máquina de estados `NEW → SUBMITTED → ACCEPTED → PARTIALLY_FILLED → FILLED / CANCELED / REJECTED / EXPIRED`; transição impossível ⇒ erro (falha fechada); `client_order_id` determinístico (mesma decisão = mesmo id; só letras, números e `-`, até 32 caracteres; regra exata da Binance a confirmar no testnet); execução contada uma vez por trade; salva e recarrega em JSON (reinício não duplica ordem) |
| F2.08 dimensionamento v1 | ✅ | `portfolio/sizing.py`: menor entre risco por operação (`0,25% × capital da subcarteira ÷ distância até o stop`), teto por ativo e, opcional, alvo de volatilidade; arredondado para baixo no lote; LONG sem stop abaixo do preço ⇒ sem posição. Hypothesis (200 casos): perda no stop nunca passa de 0,25% e posição nunca passa do teto |
**Decidido (DECISIONS_LOG #13):** teto de 20% da subcarteira em qualquer ativo, em `configs/base.yaml`.

### Entrega 6 — controle de risco v1 (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.09 `RiskEngine` v1 | ✅ | `risk/engine.py`: reduzir posição é sempre aprovado (mesmo sem preço ou regras); aumentar passa por: par negociável e acima do mínimo, stop abaixo do preço, custo/risco ≤ 0,20, perda do dia < 1%, queda desde o pico < 15% (médio + curto; o longo tem limite próprio); o teto por ativo **reduz** a quantidade em vez de recusar. Limites lidos de `configs/base.yaml`. Hypothesis (300 casos): quando a exposição cresce, todos os limites valem e nunca se aprova mais do que o pedido |
`ci backtest size` agora mostra o veredito do controle de risco (código de saída 2 quando recusa). Teto por ativo: 20% (DECISIONS_LOG #13).

### Entrega 7 — métricas de desempenho (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.10 métricas | ✅ | `reporting/metrics.py`: TWR (aportes e saques não contam como retorno), CAGR, XIRR, volatilidade, Sharpe, Sortino, Calmar, queda máxima e maior tempo abaixo do pico, Ulcer Index, VaR/CVaR 95 e 99 (históricos), assimetria, curtose, tail ratio, exposição, retorno por mês, Sharpe rolante, beta e correlação; por trade: taxa de acerto, payoff, profit factor, expectativa em % e em R, tempo médio, concentração nos 5 maiores, taxas como % do resultado bruto, giro. Convenção: estatísticas de retorno em dias UTC, 365 dias por ano, taxa livre de risco zero; quedas usam todos os candles. 21 testes com valores calculados à mão + Hypothesis (TWR = variação do patrimônio sem aportes; queda entre 0 e 100%) |
Demonstração: `ci backtest metrics` (o simulador agora guarda a curva de patrimônio a cada candle) com conferência independente direto dos preços. Ainda faltam, para a entrega do relatório (F2.11): heatmap em gráfico e correlação entre estratégias (precisa de mais de uma estratégia).

### Entrega 8 — relatório HTML (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.11 relatório por execução | ✅ | `reporting/html_report.py`: um arquivo HTML que abre sem internet, com gráfico do patrimônio e das quedas (valores ao passar o mouse), mapa de retorno por mês, todas as métricas, conferência independente, parâmetros e a impressão digital da execução (hash da configuração, hash dos dados usados, commit do código, hash do registro de eventos). Junto vai um `.json` com os números. Mesmos dados, configuração, código e parâmetros ⇒ mesmo `run id` (teste) |
`ci backtest metrics` grava o relatório em `data/reports/backtests/<run id>.html` (rodar de novo a mesma coisa substitui o arquivo; `--no-report` para não gravar). Cada linha de métrica tem uma explicação ao passar o mouse.

### Entrega 9 — registro de experimentos (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.12 registro de experimentos | ✅ | `reporting/registry.py`: toda execução entra em `data/research/registry.jsonl` (inclusive as que falham), com parâmetros, impressão digital, métricas principais e caminho do relatório; cópia em Parquet para análise. O arquivo só cresce: cada linha guarda o hash da anterior, e um arquivo-âncora (`registry.head`) guarda quantas linhas existem e o hash da última; apagar (inclusive do fim), editar ou reordenar uma linha é detectado, e o sistema se recusa a gravar num registro adulterado. Protege contra acidentes, não contra quem reescreva todos os arquivos de propósito; a cópia fora do PC fica para os backups da Fase 3. Conta as tentativas distintas por estratégia (mesma estratégia + parâmetros + dados = mesma tentativa), número que o Deflated Sharpe vai usar |
`ci backtest metrics` registra cada execução; `ci research registry` lista e confere o registro.

### Entrega 10 — benchmarks (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.13 benchmarks | ✅ | `backtest/benchmarks.py`: comprar e segurar BTC, aportes mensais iguais em BTC (DCA) e 50/50 BTC/ETH rebalanceado todo mês, pelo mesmo simulador das estratégias (mesmas taxas, slippage e filtros da Binance). Decisão quando todos os candles do horário fecharam, execução na abertura seguinte; no rebalanceamento as compras só saem depois que as vendas foram contabilizadas. DCA mede TWR (sem efeito dos aportes) e XIRR (retorno do dinheiro). Cada benchmark gera relatório HTML e entra no registro de experimentos. Testes com preços sintéticos conferidos à mão |
Demonstração: `ci backtest benchmarks` mostra os três lado a lado.

### Entrega 11 — teste anti-vazamento (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.14 anti-vazamento | ✅ | `backtest/leakage.py`: roda o mesmo backtest duas vezes, uma com os preços reais e outra com os preços depois de um ponto de corte trocados por um caminho aleatório; toda ordem decidida, execução e ponto do patrimônio até o corte têm de ser idênticos, e o resultado depois do corte tem de mudar (senão o teste não prova nada). Olha só o que sai do backtest, então pega vazamento em qualquer parte (dados, estratégia, tamanho, risco, simulador). Testes: os três benchmarks passam em 4 cortes; uma estratégia "trapaceira" que olha o último preço do período é pega; uma execução que ignora os dados é marcada como teste inválido |
Demonstração: `ci backtest leakage` testa a demonstração e os três benchmarks com dados reais. Toda estratégia nova (M1, C1, L2) entra nesse teste.

### Entrega 12 — estratégia M1, seguir tendência (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.16 M1 | ✅ (rodada com dados reais no PC do Fellipe: 4.256,45 USDT no período, anti-vazamento OK; não passou na validação: Deflated Sharpe 92% e PBO 85%) | Ficha escrita antes de qualquer teste: `docs/strategy_cards/M1_trend.md` (regras, parâmetros fixos, critérios de abandono). `strategies/medium/m1_trend.py`: velas diárias de BTC e ETH; fica comprada quando a média dos sinais de tendência de 20, 60 e 120 dias é positiva; saída de proteção em fechamento − 3×ATR(20). `backtest/strategy_runner.py` liga a cadeia inteira: sinal → tamanho (vol alvo, faixa de 25%) → risco (veto) → ordem → simulador → razão contábil. Testes com preços sintéticos: compra na alta e zera na queda, todo trade respeita o risco por operação, passa no teste anti-vazamento |
Demonstração: `ci backtest strategy --strategy m1` (relatório HTML, registro de experimentos e comparação com os três benchmarks); `ci backtest leakage --cases m1`.

### Entrega 13 — triagem rápida (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.15 screening vetorizado | ✅ (dados reais: 3.022 sinais idênticos ao simulador) | `backtest/screening.py`: sinais da M1 calculados para o período inteiro com Polars, e um resultado aproximado (peso igual por par, custo fixo por troca). Teste de paridade: os sinais da triagem e os da estratégia do simulador são comparados um a um (direção, saída de proteção, horário); diferença = 0 em dados sintéticos de tendência e em 3 caminhos aleatórios, com dois conjuntos de parâmetros; um erro de uma vela na janela é pego |
Demonstração: `ci research screen` (confere a paridade com dados reais e compara variações de janelas; cada variação entra no registro de experimentos).

### Entrega 14 — ferramentas de validação (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.18 validação | ✅ (aplicada à M1 com dados reais; ver F2.16) | `backtest/validation.py`: walk-forward (rolante e ancorado), Purged K-Fold com embargo, CPCV (combinações e número de caminhos), PBO por CSCV, Deflated Sharpe (Bailey & López de Prado 2014), Monte Carlo em blocos. Testes com respostas conhecidas: ruído puro dá PBO ≈ 50%, uma variação com vantagem real dá PBO < 10%; o máximo esperado de 1.000 Sharpes nulos ≈ 3,26 (valor do artigo); a purga remove exatamente as amostras vizinhas ao teste |
Demonstração: `ci research validate` aplica as quatro medidas à M1 (as tentativas vêm do registro de experimentos).

### Entrega 15 — estratégia C1, rompimento de volatilidade (2026-12-08)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.17 C1 | ✅ (rodada com dados reais: 4.103,78 USDT, CAGR 0,7%, Sharpe 0,52, 19 trades, anti-vazamento OK; validação estatística ainda não rodada) | Ficha escrita antes de qualquer teste: `docs/strategy_cards/C1_breakout.md`. `strategies/short/c1_breakout.py`: velas de 4h; entra quando uma compressão (bandas de Bollinger estreitas) rompe para cima com volume ≥ 1,5× a média, compras a mercado > 55% e preço acima da média de 180 velas; saída móvel que só sobe e tempo máximo de 30 velas. O candle agora traz o volume comprado a mercado (`taker_buy_volume`). Testes com preços sintéticos: entra exatamente na vela do rompimento, não entra sem compradores nem sem compressão, a saída só sobe, passa na cadeia completa e no anti-vazamento |
Demonstração: `ci backtest strategy --strategy c1` e `ci backtest leakage --cases c1` (precisam das velas de 4h de BTC e ETH).

### Entrega 16 — estratégia L2, DCA inteligente (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.19 L2 | ✅ (rodada com dados reais: 1.162,27 vs. DCA 1.161,11 USDT; não passa no próprio critério; ideia v2 na ficha) | Ficha escrita antes de qualquer teste: `docs/strategy_cards/L2_smart_dca.md`. `backtest/l2_dca.py`: mesmos aportes mensais do DCA comum, mas compra 2× / 1,5× / 1× / 0,5× / nada conforme o Mayer Multiple (preço ÷ média de 200 dias) e vende 10% do BTC em euforia (≥ 2,4); o dinheiro não gasto espera na conta. Usa o mesmo simulador do benchmark (taxas, filtros, execução na abertura seguinte). Testes com preços sintéticos: compra 2× na queda, vende na euforia, mesmo total aportado que o DCA comum, custo médio menor, nunca gasta mais do que tem, passa no anti-vazamento. O relatório separa aporte de retorno (TWR e XIRR) |
Demonstração: `ci backtest l2` (tabela mês a mês e comparação com o DCA comum) e `ci backtest leakage --cases l2`. MVRV-Z, realized price e sentimento ficam para a versão 2, quando houver fonte gratuita.

### Entrega 17 — revisão da ADR-0002 (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F2.20 revisão da engine | ✅ aprovada por Fellipe em 2026-12-09 **[G]** | `docs/adr/0002-backtest-and-live-engine.md` §9: NautilusTrader 2.0 ainda em release candidate (rc10, 30/11/2026) com mudanças incompatíveis no adapter Binance a cada RC; núcleo da engine própria com ~750 linhas e 293 testes no projeto; 5 defeitos achados e corrigidos na Fase 2, todos na camada que seria nossa em qualquer opção. Proposta: manter a engine própria; reavaliar antes da Fase 4 |

## Fase 3 — Inteligência v1 — concluída (2026-12-09, ao juntar a entrega 7)

### Entrega 1 — motor de indicadores (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.01 FeatureEngine | ✅ (conferido com dados reais no PC do Fellipe) | `features/engine.py`: 16 indicadores por ativo calculados vela a vela (retornos de 1/7/30/90 dias, distância e inclinação das médias de 50 e 200, canal de Donchian, ADX, volatilidades close-to-close, Parkinson e Garman-Klass, ATR, largura das bandas de Bollinger e compressão, compras a mercado). `features_frame` calcula os mesmos números de forma vetorizada; teste de paridade com diferença zero em dados de tendência e caminho aleatório; teste anti-vazamento (calcular até um dia dá exatamente os mesmos números que calcular o histórico todo e cortar). Indicadores de derivativos (funding, OI) ficam para a próxima entrega, junto com os scores |
Demonstração: `ci research features --date 2026-11-30`.

### Entrega 2 — notas por dimensão (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.02 Scores por dimensão | ✅ parcial (só dados de spot) | `intelligence/scores.py`: cada indicador vira um percentil calculado só com os valores **anteriores** do mesmo ativo (janela rolante de 1.460 dias, mínimo de 365), na escala -100..+100. Três dimensões: tendência (7 indicadores), volatilidade (5) e pressão compradora (1). Cada nota traz os indicadores que mais pesaram e uma confiança heurística (cobertura × profundidade do histórico × concordância entre indicadores; com um indicador só, no máximo "média"), rotulada como regra prática. Ao lado de cada nota aparece o valor real do indicador. Testes: percentil igual ao cálculo por força bruta; mudar valores futuros não altera nenhuma nota passada; o valor do dia nunca entra na própria comparação; ativos normalizados separadamente; valores inválidos ignorados. Dimensão de alavancagem (funding, OI) fica para uma entrega própria, porque exige baixar dados de futuros |
Demonstração: `ci research scores --date 2026-11-30 --historico 5`.

### Entrega 3 — retrato do mercado por data (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.03 MarketStateSnapshot | ✅ parcial (velas diárias; 1h/4h depois) | `intelligence/snapshot.py`: retrato por ativo (indicadores, notas, confiança, principais fatores, ativo sem vela marcado como `stale`) e do mercado (média simples, rotulada como regra prática). Versionado: `schema_version`, `method_hash` (lista de indicadores, receita das dimensões e parâmetros) e `inputs_hash` (encadeamento de todas as linhas de indicadores usadas). Bytes canônicos (JSON ordenado, números arredondados a 8 casas; o campo `units` diz que retornos estão em log). Gravação única em `data/intelligence/snapshots/v4/1d/AAAA-MM-DD.json` (a pasta muda de versão quando o formato muda, para nunca misturar formatos): regravar só confirma bytes idênticos; diferente é recusado. Testes: reconstruir uma data passada com o histórico inteiro, com o histórico cortado na data e de novo dá **bytes idênticos** (critério da SPEC); mudar um candle futuro não muda nada; mudar um candle passado muda o `inputs_hash` |
Demonstração: `ci research snapshot --date 2026-11-30`.

### Entrega 4 — regimes de mercado (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.04 Regimes v1 | ✅ parcial (regras; comparação com HMM fica para pesquisa futura) | `intelligence/regimes.py`: seis regimes por regras sobre as notas (alta calma, alta agitada, lateral, baixa, capitulação, euforia), com limites heurísticos rotulados como tal. Um regime novo só é confirmado após 3 dias seguidos. Tabela de regimes por data (`--salvar` grava CSV), matriz de transição diária, duração média, transições entre períodos e variação média do preço nos 30 dias seguintes (descrição do passado, não previsão). Testes: cada regra, confirmação de 3 dias, ativos separados, histórico cortado = prefixo do histórico inteiro, matriz de transição |
Demonstração: `ci research regimes --salvar`.

### Entrega 5 — texto explicativo (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.05 Texto por template (pt-BR) | ✅ (3 exemplos aprovados pelo Fellipe em 2026-12-09) | `intelligence/narrative.py`: frases fixas preenchidas só com os números do retrato (sem LLM): regime e o que ele significa, cada dimensão em palavras (leve/forte/muito forte), os 2 indicadores que mais pesaram em linguagem simples (retornos mostrados como variação do preço), confiança e um resumo do mercado com aviso de que não é recomendação. O retrato passou para o formato v4 e agora inclui o regime e os textos (pasta `snapshots/v4/1d`), então o texto também é reconstruível byte a byte. Quando a confiança não é alta, o texto diz o motivo específico (histórico curto, indicador único, indicadores discordando), a partir das partes da confiança guardadas no retrato. Testes de cada frase e de determinismo |
Demonstração: `ci research snapshot --date 2026-11-30`.

### Entrega 6 — painel no navegador (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.06 Dashboard Streamlit v1 | ✅ | `interfaces/dashboard.py` + `dashboard_data.py`, aberto com `ci ui`: só em 127.0.0.1, com senha da variável `CI_UI_PASSWORD` (sem senha configurada, não abre: falha fechada; comparação em tempo constante). Só leitura. Mostra o retrato do mercado do dia escolhido (notas, confiança, textos; mesmo SHA-256 do `ci research snapshot`), preço em escala log com faixas coloridas por regime e os sinais de pesquisa da M1, as notas de tendência e volatilidade no tempo, e a saúde dos dados (última vela de cada ativo; atrasado após 48 h). Cores dos regimes conferidas para daltonismo. Testes: senha, dados do painel, página rodando sem navegador (AppTest) e o comando `ci ui` |
Demonstração: `ci ui`.

### Entrega 7 — relatório diário (2026-12-09)
| Tarefa | Status | Evidência |
|---|---|---|
| F3.07 Relatório diário por template | ✅ parcial (agendador roda enquanto o terminal estiver aberto; serviço fixo no Docker fica para a Fase 4) | `reporting/daily.py`: página Markdown por dia com resumo do mercado, tabela por ativo (regime, notas e confiança), textos aprovados, o que mudou desde o dia anterior (regime e notas que andaram 20 pontos ou mais), saúde dos dados e o SHA-256 do retrato. `interfaces/scheduler.py` (APScheduler, ADR-0004): às 08:00 America/Sao_Paulo baixa as velas diárias novas de BTC e ETH, salva o retrato do dia (gravação única) e o relatório em `data/reports/daily/AAAA-MM-DD.md`; se o download falhar, o relatório sai mesmo assim e avisa que os dados estão atrasados; se o PC estiver dormindo às 08:00, roda ao acordar (até 1 h depois). Comandos `ci report daily` (agora) e `ci scheduler` (deixar rodando). Testes: conteúdo, mudanças entre dias, gravação, falha de download, horário de Brasília e virada de ano |
Demonstração: `ci report daily`.


## Portão da Fase 4 (conferir antes de começar)

Itens adiados de fases anteriores; nenhum é exigido para pesquisar, mas todos antes de operar em paper 24/7:

| Item | Situação | O que falta |
|---|---|---|
| F0.21 COMPLIANCE validado com contador | ✅ (2026-12-15) | `docs/COMPLIANCE.md` v1, DECISIONS_LOG #15 |
| F0.23 subconta Binance para isolar o capital | ➡ Fase 8 | não bloqueia o paper/testnet; vai para o portão da Fase 8 (chave só para negociar, sem saque) |
| F1.09 conector CCXT | ✅ redefinido (2026-12-10) | dados de mercado ficam nos clientes próprios; CCXT entra na Fase 4 junto com o `Broker` da testnet (ADR-0005, revisão do portão) |
| F1.12 gravação contínua 72 h | ✅ (2026-12-14) | 2ª rodada no PC do Fellipe, de 11/12 21:17 a 14/12 21:16 UTC, sem reinício (Windows Update pausado). `ci live status --desde 2026-12-11T21:17`: livro de ofertas 56.043 de 56.147 (99,8%), preço de marcação 99,8%, contratos em aberto 10.344 de 10.368 (99,8%), compras x vendas e contas compradas x vendidas 100% (264 períodos completados por `ci live backfill`); **aprovado** (tolerância 1%). Velas de 1m: 56.147 de 56.147, nenhuma faltando, apesar de 28 quedas do WebSocket (reparo pela API). Faltaram 8 minutos de livro e de preço de marcação, porque ciclos passaram de 1 minuto; agora o resumo conta esses minutos pulados. 1ª rodada (10–11/12) parou em 33 h porque o Windows Update reiniciou o PC. PEPE sem futuro resolvido em 2026-12-15: o par à vista é ligado ao contrato pelo nome exato, com os prefixos de pacote vistos no exchangeInfo de futuros (`1000`, `1000000`, `1M`), então PEPEUSDT -> 1000PEPEUSDT (1 unidade = 1.000 PEPE); as linhas de futuros guardam o nome do contrato |
| F1.13 rotinas automáticas com `job_runs` no Postgres | ✅ (2026-12-09) | `data/job_runs.py`: cada execução do relatório (agendada ou manual) grava início, fim, ok/falhou e o motivo na tabela `job_runs`; falha vira log de erro (alerta; Telegram na Fase 4). Banco desligado não impede o relatório, só avisa. `ci jobs` lista as últimas. Testes com Postgres de verdade, também no CI do GitHub. Serviço fixo no Docker continua para a Fase 4 |
| F1.14 espaço em disco real vs. previsto | ✅ (2026-12-09) | tabela em `docs/DATA_SOURCES.md` §4: 737 MB hoje; bytes por linha batem com a previsão, mas os brutos dobram o total. Em 2026-12-10 o Ubuntu foi para o D: (26 GB livres): cabe a gravação de 72 h e o 1m em massa. O Docker (Postgres) continua no C:, com 3,2 GB livres; recomendado mover a imagem do Docker para o D: |
| F4.12 VPS para paper 24/7 **[$]** | ✅ decidido (2026-12-15) | DECISIONS_LOG #18: as 2 semanas de paper rodam no PC do Fellipe, sem custo; VPS só antes das 4 a 8 semanas pré-real, com nova aprovação de custo |
| F4.06 `BinanceBroker` na testnet spot | ✅ (2026-12-15) | `execution/adapters/binance_broker.py` + `ci testnet ordem-teste`. No PC do Fellipe: botão de emergência normal, risco (strict) aprovou compra de 0,00044 BTC (stop 3% abaixo) e a venda; as duas executadas inteiras na testnet e gravadas em `data/testnet/orders.json`. Preços da testnet não acompanham o mercado real |
| Compactar brutos da gravação | ✅ (2026-12-15) | `ci live compact` no PC: 31 pastas de dia, 98.094 arquivos; 1,8 GB -> 186 MB (≈ 87% menos), conferidos byte a byte |
| Alertas no Telegram (F4.08) | ✅ (2026-12-15) | `interfaces/telegram.py`: `ci telegram setup` acha o chat e acrescenta `TELEGRAM_CHAT_ID` ao `.env`; `ci telegram test` mandou a 1ª mensagem ao Fellipe no PC. Token só no `.env`, nunca em tela, log ou erro. `send_alert` fica pronto para o kill switch e o motor de risco |
| Chave da testnet spot (para F4.06) | ✅ (2026-12-14) | chave HMAC criada pelo Fellipe, no `.env` do PC (`BINANCE_TESTNET_API_KEY`/`_SECRET`). `ci testnet check` no PC: conexão ok, conta SPOT, pode negociar, 10.000 USDT de teste. O cliente só aceita `testnet.binance.vision`; nenhuma função de saque no projeto. O `BinanceBroker` (ordens na testnet) vem depois do kill switch |
| Validação estatística da C1 (e da L2 v2) | ✅ C1 / ⏳ L2 v2 | C1 rodada com dados reais (2026-12-09): Deflated Sharpe 34,5%, PBO 88%, **não passa** nos critérios de abandono; fica fora do paper na versão 1. L2 v2 ainda não existe |
| Reavaliar ADR-0002 (engine própria vs. NautilusTrader) | ✅ (2026-12-10) | mantida a engine própria; Nautilus 2.0 ainda em RC; próxima revisão após 4 semanas de paper, com o desvio entre execução simulada e paper (ADR-0002 §9.5) |

Situação em 2026-12-14: F1.12 concluído (gravação de 72 h aprovada) e chave da testnet funcionando. Os itens que faltam dependem do Fellipe: F0.21 (contador) e F4.12 (custo da VPS). F0.23 (isolar o capital) foi para o portão da Fase 8.



## Fase 4 — Risco, portfólio e paper (em andamento)

### Entrega 1 — motor de risco completo e botão de emergência (2026-12-13)
| ID | Status | Evidência |
|---|---|---|
| F4.01 Motor de risco completo | ✅ (limites novos aprovados em 2026-12-14, DECISIONS_LOG #14) | `risk/engine.py`: checagens por ordem (dedo gordo, preço longe do livro, saldo, ordens por minuto, ordem repetida, mínimo/máximo da exchange), por operação (stop, risco máximo por operação, custo/risco, preço médio contra a posição), por estratégia (pausa manual, queda máxima, perdas seguidas com pausa), por subcarteira/portfólio (teto por ativo, exposição total sem alavancagem, perda do dia, queda total) e contraparte (saúde da exchange, depeg do USDT). Modo `strict` para paper/live: dado de risco faltando = veto. Reduzir posição é sempre aprovado. Cobertura de `risk/`: 99–100%. Hypothesis: nenhum aumento aprovado quebra um limite; reduções sempre aprovadas; nível do botão = máximo desde o último reset |
| F4.02 Kill switch em níveis | ✅ (Telegram atrás de interface até F4.08) | `risk/kill_switch.py` (níveis bloquear/cancelar/zerar, salvo no disco, reset só manual, falha fechada), `execution/kill_executor.py` (cancela ordens e pede para zerar o curto prazo pelo caminho normal), `interfaces/telegram_commands.py` (comandos com PIN em hash scrypt, bloqueio após 3 erros), `ci kill status/acionar/reset/pin/drill`. **Drill** documentado com logs em `docs/runbooks/kill_switch.md`: 10 de 10 passos OK |
| F4.03 Gatilhos automáticos do kill switch | ✅ (2026-12-15) | `risk/auto_kill.py`: dados atrasados (>180 s), 5 erros seguidos da exchange, relógio >1 s da Binance e slippage >1% -> nível 1; conferência com a exchange divergente e drawdown total -> nível 2. Nunca zera nem baixa o nível; avisa no Telegram só quando sobe; falha do aviso não desfaz a parada. Limites em `kill_switch_automatico` (base.yaml). `ci testnet relogio` mostra a diferença do relógio (GET /api/v3/time). Ligar ao robô de treino: próximo passo |
| F4.04 OMS persistido no Postgres + recuperação | ✅ (2026-12-15) | `execution/order_journal.py`: tabelas `orders` (estado atual de cada ordem) e `order_events` (histórico só de inclusão), gravadas juntas numa transação. A ordem é gravada **antes** de sair; banco configurado e fora do ar -> nenhuma ordem sai. `execution/recovery.py`: ao religar, cada ordem aberta é conferida na corretora antes de qualquer ordem nova: atualiza o que mudou; a que nunca chegou fica REJECTED e não é reenviada; divergência -> botão de emergência nível 2. Teste do ROADMAP: o processo "morre" logo depois de enviar, reinicia só com o banco e não duplica (Postgres real). `ci testnet ordens` lista o histórico |
| F4.07 Conferência com a corretora (`Reconciler`) | ✅ base (2026-12-15) | `execution/reconciler.py`: compara ordens abertas (as do robô, pelo prefixo `l-`/`m-`/`s-` do id; as pessoais são ignoradas) e a quantidade executada; o saldo da corretora precisa cobrir o que o livro-caixa do robô diz ter (pode ter mais: dinheiro pessoal), com tolerância de poeira. Diferença -> gatilho de conferência (nível 2). Roda no início de cada execução da ordem de teste, depois da recuperação. `ci testnet conferir` só mostra. Rodar de tempos em tempos entra com o robô de treino (agendador) |
| F4.09b Monitor de vendas do mês em BRL | ✅ (2026-12-15) | `risk/monthly_sales.py` + `ci fiscal vendas/pessoal`: soma as vendas do mês no calendário de Brasília (robô em dinheiro real, convertido pela cotação USDT/BRL da hora, mais as vendas pessoais anotadas pelo Fellipe) e compara com o teto de R$ 35 mil; avisos em 70% e 90%, uma vez por mês cada (registro em `data/fiscal/sales_alerts.json`), com `--avisar` no Telegram; **nunca bloqueia** (DECISIONS_LOG #3/#15, contagem conservadora: troca por USDT conta como venda). Sem cotação, falha fechado (não chuta). O robô ainda não tem modo real, então conta R$ 0; `--treino` mostra as vendas do treino em reais, sem contar para o imposto |
| F4.05 + F4.11 Robô de treino (paper) | ✅ pronto para ligar (2026-12-15) | `interfaces/paper.py` + `ci paper iniciar/rodada/rodar/status`: a cada hora baixa as velas fechadas e **repete a sessão inteira** pela cadeia do backtest (`run_strategy` com `Replay`: antes do início só aquece a estratégia; o nível do botão de emergência em cada instante vem do log dele). Execução simulada pelo SimBroker com preços reais, porque a testnet não acompanha o mercado. Determinístico: religar = recalcular, sem estado perdido (decisão nº 17); ordens em `paper_orders`/`paper_order_events` e `data/paper/orders.json`; recálculo diferente do gravado = divergência (nível 2). Dados atrasados e erros de download alimentam os gatilhos automáticos. Serviço `paper` no Docker com `restart: unless-stopped` volta sozinho ao religar. Runbook: `docs/runbooks/paper.md`. Testes: retomada após "desligar", arquivo ou banco, divergência, botão de emergência no recálculo, dados atrasados. Ligado no PC do Fellipe em 2026-12-15 07:06 (Brasília), com autorização escrita dele: `ci paper iniciar` (início 07:00), primeiras rodadas ok, serviço `paper` no Docker (usuário 1000:1000) rodando. Dia 1 de 14. Resumo diário no Telegram (primeira rodada de cada dia UTC, 21h05 em Brasília; um por dia, mesmo com reinício) e `ci paper resumo [--enviar]`. Conferência a cada rodada (`check_fills`): execuções registradas por ordem (ids e quantidade) iguais às do recálculo e posição por moeda (compras − vendas − taxa na própria moeda) igual à do ledger; diferença = divergência (nível 2). Histórico por rodada em `data/paper/history.jsonl` e `ci paper relatorio [--salvar]` (`interfaces/paper_report.py`): dias contados, rodadas, falhas graves, problemas de dados, nível máximo do botão, períodos parados (>75 min sem rodada), resultado e maior queda por estratégia, veredito pelas decisões nº 17/18 (14 dias contados **e** 14 dias completos: 29/12 07:00). Religar testado de verdade em 15/12: o PC desligou sem aviso (Kernel-Power 41, provável queda de luz) entre 16:05 e 17:08; às 17:10 o robô voltou sozinho pelo Docker, recalculou e fez a rodada ok, sem divergência e com o botão no nível 0. Regras do treino escritas no runbook (premissas, o que é medido, critério); resumo diário com a linha do critério e contagem de falhas graves (`serious_failures`). T1 (exercitador, 1h, 2.000 USDT, só paper) entrou a pedido do Fellipe para o caminho das ordens ser testado com frequência; ordens separadas por estratégia (prefixo do código da ordem), não por sleeve |
| F4.10 Monitor de desvio | ✅ (2026-12-15) | `risk/drift.py` + robô de treino: faixas por estratégia tiradas do backtest do ano antes do início (`ci paper faixas`, grava `data/paper/bands.json`): queda máxima ×1,5, perdas seguidas ×1,5 (para cima), operações por dia acima de 3× o ritmo do backtest (mínimo 1/dia; julgado só depois de 2 dias). Menos de 5 operações ou menos de ~11 meses de velas: sem faixas, dito na tela. Fora das faixas -> a estratégia é pausada naquele instante (nível BLOCK_NEW só para ela: nada novo, saídas continuam), aviso no Telegram, linha no resumo e no status. Pausa guardada como intervalo em `data/paper/paused.json`, então o recálculo continua determinístico; volta só manual (`ci paper retomar`), e o monitor passa a medir a partir da volta. Não é falha grave. Teste do ROADMAP: desvio sintético (faixa de queda 0%) pausa M1, novas ordens depois da pausa só de venda, religar sem divergência |
| F4.09 Stress diário do portfólio | ✅ (2026-12-15) | `risk/stress.py` + robô de treino: a cada rodada, as três estratégias juntas (USDT + moedas do livro-caixa) com o último fechamento já encerrado de cada moeda (1h, 4h ou 1d, o mais novo; nunca vela do futuro). Cenários da SPEC §11: BTC −30% em 24h, altcoins −50% (o +50% só ajuda quem está comprado ou fora), tudo −30% (correlação 1), depeg de 10% do USDT (perde o caixa), corretora congelada (valor preso, à parte) e funding extremo (não se aplica: só spot). Perda e % em `status.json`, `ci paper status` e no resumo diário com o pior caso. Moeda sem preço = aviso, nunca chute |
| Roteiro da Fase 8 (sem gastar) | ✅ documento (2026-12-15) | `docs/CAMINHO_DINHEIRO_REAL.md`: portão paper → piloto da SPEC §13/§15 item a item com a situação atual (falta uma estratégia aprovada: M1, C1 e L2 reprovadas; T1 só exercita) e ordem sugerida. `docs/runbooks/servidor.md`: o que conferir antes de pagar a VPS (preço no dia, país aceito pela Binance, regras da conta) e montagem em 10 passos com verificação. Nada contratado; VPS e chave real pedem aprovação (#18) |

Limitações conhecidas: o bot de verdade do Telegram é a F4.08 (falta o token); o motor completo ainda não está ligado ao backtest com todos os dados (o backtest continua no modo simples, que pula as checagens sem dado); limite de capital por exchange e saque periódico de lucros ficam para o monitor de contraparte (F5.04).

Situação em 2026-12-15: Fase 0 fechada (contador ok; isolamento do capital no portão da Fase 8). O único item do portão da Fase 4 que depende do Fellipe é o F4.12 (custo da VPS).

Situação em 2026-12-15 (2): F4.12 decidido (paper no PC; VPS só antes do pré-real, perguntando de novo). Regra de desligamento do paper: DECISIONS_LOG #17. Nada depende do Fellipe agora.

## Fase 5 — Inteligência completa (começou em 2026-12-16, em paralelo ao treino da Fase 4)

Decisão de 16/12 (opção recomendada, autorização do Fellipe até as 22h): depois de 7 ideias reprovadas só com preço e funding, trazer dados novos antes de escrever novas fichas.

| Item | Status | Evidência |
|---|---|---|
| F5.01a Índice de Medo e Ganância (Alternative.me) | ✅ baixado e conferido no PC (2026-12-16: 3.237 dias desde 01/02/2018, 4 faltando na fonte; valor do dia igual ao site) | `data/connectors/alternative_me.py` (API verificada na página oficial em 16/12: `GET /fng/?limit=0`, sem chave; regra de uso: citar a fonte ao lado do dado). `ci data medo-ganancia` guarda a resposta original e a tabela `normalized/sentiment/fear_greed.parquet`. Cada valor só conta como conhecido no **fim** do seu dia UTC (a hora de publicação não é documentada; conservador). Resposta fora do formato ou com menos dias do que já estava guardado: nada é alterado |
| F5.01b Dinheiro em stablecoins (DefiLlama) | ✅ baixado e conferido no PC (2026-12-16: 3.304 dias, sem buracos; **usar só de maio de 2020 em diante**: antes disso a série tem trechos parados e saltos que parecem moedas entrando na conta, não dinheiro novo) | `data/connectors/defillama.py` (API gratuita verificada na documentação oficial em 16/12: `GET https://stablecoins.llama.fi/stablecoincharts/all`, sem chave; nunca usamos o plano pago `pro-api`, e um 402 é tratado como erro). `ci data stablecoins` guarda a resposta original e a tabela `normalized/liquidity/stablecoin_supply.parquet` (valor em dólar de todas as stablecoins de dólar). Só entram dias já encerrados; cada valor conta como conhecido no fim do seu dia UTC. A DefiLlama refaz o histórico quando inclui moedas novas, então o passado não é exatamente o que se sabia na época: o comando conta quantos dias antigos mudaram a cada download, e as respostas originais guardadas viram o registro real daqui para a frente. Resposta fora do formato ou com menos dias: nada é alterado |
| F5.01c Dados da blockchain do BTC e do ETH (Coin Metrics Community) | ✅ baixado e conferido no PC (2026-12-16: 112.615 valores, BTC desde 2009 e ETH desde 2015, sem dias faltando). **Para testes: MVRV, endereços, taxas e afins só de março de 2021 em diante** (as datas de publicação mais antigas são do começo de 2021, e o código respeita isso); **entradas, saídas e saldo nas corretoras ainda não servem para o passado** (a fonte republicou o histórico: publicação em dia só desde 04/2026 no BTC e 10/2026 no ETH). O preço embutido bate com a Binance (erro mediano 0,1%) | `data/connectors/coinmetrics.py` (API gratuita verificada no documento oficial `openapi.yaml` da Coin Metrics e na própria API em 16/12: `GET https://community-api.coinmetrics.io/v4/timeseries/asset-metrics`, sem chave, até 10 pedidos a cada 6 segundos). 11 medidas diárias: endereços ativos, transações, taxas, emissão, oferta, valor de mercado, MVRV, hash rate (só BTC) e entradas, saídas e saldo nas corretoras. `ci data blockchain` guarda cada página original e a tabela `normalized/onchain/asset_metrics_1d.parquet`. Cada valor conta como conhecido quando a Coin Metrics termina o dia (`AssetEODCompletionTime`, cerca de 3 a 4 horas depois da meia-noite UTC) ou quando sai a versão que recebemos (medidas revisáveis); sem esse horário, 2 dias depois. Medida fora do plano grátis ou resposta estranha: nada é alterado. **Licença CC BY-NC 4.0 (uso não comercial)**: serve para pesquisa; antes do dinheiro real, o Fellipe decide se pode usar para operar |
| F5.01d Volatilidade esperada das opções (DVOL da Deribit) | ⏸️ em espera (2026-12-16) | API pública conferida no PC (`GET https://www.deribit.com/api/v2/public/get_volatility_index_data`, sem chave, diário desde 24/03/2021, 1.000 linhas por chamada, paginação para trás por `continuation`, vela do dia incompleta). Os termos de uso (PDF oficial, última alteração 29/01/2021) permitem só uso pessoal (4.6), mas proíbem coleta sistemática ou automática (11.1(h)). Nada foi guardado. Só volta se a Deribit confirmar por escrito (info@deribit.com) que baixar uma vez por dia para pesquisa pessoal é permitido |
| F5.04a Monitor do USDT (quanto ele está longe de 1 dólar) | ✅ rodado no PC (2026-12-16 20:49: USDT US$ 0,9987 nas duas estimativas, 0,13% de 1 dólar; a Kraken, conferida à mão, deu o mesmo) | `risk/depeg.py` + `ci monitor usdt`: duas estimativas independentes do valor do USDT em dólar, o preço agregado da DefiLlama (`GET https://coins.llama.fi/prices/current/coingecko:tether,coingecko:usd-coin`, grátis e sem chave, conferido na documentação `llms-free.txt` e numa chamada real em 16/12) e o USDC da DefiLlama dividido pelo USDCUSDT da Binance (`/api/v3/ticker/bookTicker`, peso 2). Vale a pior estimativa com menos de 30 minutos. Limite da config (`risco.depeg_maximo_stablecoin`, 2%): metade do limite é "atenção"; acima do limite ou **sem nenhum dado** = não fazer compras novas (sai com código 2); só uma estimativa valendo = código 1 (resultado menos confiável). Cada checagem fica registrada em `data/monitor/usdt_peg.jsonl` (nosso próprio histórico). Limite conhecido: as duas estimativas usam a DefiLlama (uma terceira fonte, como a Kraken, só depois de ler os termos dela). Só leitura: o robô de treino não muda; ligar o monitor ao robô fica para depois de 29/12 |
| F5.04b Terceira fonte do USDT (Kraken, USDT/USD) | ✅ rodado no PC (2026-12-16 23:44: as três fontes deram US$ 0,9987) | Ligada por decisão do Fellipe (16/12 23:36, DECISIONS_LOG #20). `data/connectors/kraken.py` + `risk/depeg.py`: `GET https://api.kraken.com/0/public/Ticker?pair=USDTUSD`, sem chave e sem conta, **uma chamada por `ci monitor usdt`, sem repetir se falhar**, só para uso pessoal e não comercial. Preço = meio entre a melhor compra e a melhor venda. A resposta não traz horário, então vale a hora da consulta (um preço parado na Kraken não seria percebido como velho). Agora são três estimativas (DefiLlama, USDC÷Binance, Kraken); a pior com menos de 30 min decide; menos de duas valendo = código 1. Termos: a documentação da API pede autorização só para uso comercial; os termos para o Brasil (cl. 9) falam em automação sem autorização escrita, por isso o uso fica mínimo e pessoal, e a pergunta à Kraken (marketdata@kraken.com) continua recomendada |
| F5.04c Detector de dias anormais (preço, volume e par de stablecoins) | ✅ rodado no PC (2020-01 a 2026-11): BTC 7 de 7 crises, ETH 6 de 7 (faltou o USDC em 03/2023), USDCUSDT 5 de 6 (o carry trade de 08/2024 não tirou o USDC de 1). Começando em 2019, a COVID é o maior alerta do BTC (-16,8 desvios) | `intelligence/anomalies.py` + `ci monitor anomalias --symbol --start --end`: cada dia é comparado só com os 90 dias anteriores (o próprio dia fica de fora). Variação do dia (retorno em log) ou volume em dólar (em log, só volume **alto**) a 3 desvios-padrão ou mais = "atenção", a 4 ou mais = "alerta"; os primeiros 90 dias não são julgados. Para pares de duas stablecoins (USDCUSDT e parecidos), a regra é a mínima ou a máxima do dia a mais de 0,5% de 1 (atenção) ou 2% (alerta). Dias marcados com até 3 dias de distância viram um episódio. O comando confere se as crises conhecidas do período (COVID 12/03/2020, maio de 2021, LUNA 09/05/2022, FTX 08/11/2022, USDC 10/03/2023, carry trade do iene 05/08/2024, cascata de 10/10/2025) foram marcadas em até 3 dias. Só leitura, não conta como tentativa, não muda o robô de treino |
| F5.04d Relatório de anomalias mais honesto | ✅ código e testes | Pedido depois da rodada no PC: velas guardadas antes do início aquecem o detector (até 120 dias antes); "Primeiro dia julgado" aparece quando o aquecimento não cobre o início; crise antes desse dia ou com velas faltando nos 4 dias = "sem dados suficientes" (não "NÃO marcada"); aviso dos buracos nas velas (até 5 maiores; o USDCUSDT da Binance não tem 27/09/2022 a 10/03/2023); cada crise marcada mostra o dia, o tipo (alta, queda, volume) e o tamanho da marca mais forte; no par de stablecoins, dia que fechou a menos de 0,5% de 1 é "pico isolado" e fica no máximo em atenção (os picos de 0,20 em 04/12/2021 e 3,99 em 11/05/2022 foram negócios isolados; o dia fechou perto de 1) |
| F5.04e Nível do par de stablecoins pelo fechamento | ✅ rodado no PC: no USDCUSDT de 2020 a 2026 sobrou um único alerta, março de 2023 (fechou a 4,1% de 1); 59 picos isolados, o maior 04/12/2021; 11/05/2022 virou atenção | Rodada no PC depois da F5.04d: com velas de 2019 aquecendo, a COVID virou o maior alerta (BTC -16,8 desvios, ETH -12,9) e BTC ficou 7 de 7, ETH 6 de 7, USDCUSDT 5 de 6 com dados (FTX = sem dados). Mas 11/05/2022 (máxima 3,99, fechamento 1,006) ainda era alerta. Agora o nível vem da distância do **fechamento** até 1 (0,5% atenção, 2% alerta) e o valor mostrado é essa distância; o extremo do dia só vale para os picos isolados, que ganharam uma linha própria (quantos e os 5 maiores). Efeito conhecido: um dia que despenca e se recupera até o fechamento fica mais brando (continua em atenção). Depois: linha própria com os dias que fecharam longe de 1 (os 5 maiores), e na lista de crises o fechamento longe de 1 tem preferência sobre um pico isolado do mesmo nível |
| F5.05a Estudo de fatores (IC e quintis) | ✅ rodado no PC (2026-12-17) | `backtest/factors.py` + `backtest/factor_data.py` + `ci research fator --fator medo-ganancia|stablecoins-30d|mvrv --symbol BTCUSDT`: lê o fator só depois de publicado (valor com mais de 3 dias é ignorado), mede IC e IC de postos contra o retorno futuro de 1, 7 e 30 dias, o t só com dias sem sobreposição (para não exagerar a confiança), a média por quintil e o giro do fator. **Cada estudo entra no registro como tentativa** (`fator:<nome>`) e passa a contar no teste de sorte de toda estratégia nova |
| F5.05a Resultado: dados novos x retorno futuro | ℹ️ nenhum sinal (2026-12-17) | 6 estudos (Medo e Ganância, stablecoins em 30 dias e MVRV; BTC e ETH; 2021-03 a 2026-11; horizontes 1, 7 e 30 dias). Maior \|t\| em dias sem sobreposição: 0,96 (MVRV no BTC); todos abaixo de 2, e com 18 olhares o certo seria exigir cerca de 3. Recomendação: não criar estratégia baseada só em um desses dados. Limite: em 30 dias há só uns 70 períodos independentes, então um efeito pequeno pode existir e não aparecer |
| F5.05b Ajustes do estudo de fatores | ✅ (2026-12-17) | Cada horizonte olhado conta como uma tentativa no registro (antes, um estudo de 3 horizontes contava 1); o t mostra também a faixa conforme o dia em que a amostra começa; a idade máxima de 3 dias conta a partir do dia medido, não da publicação (antes entravam valores de MVRV com mais de 4 dias em algumas velas). Os 6 estudos gravados antes do ajuste (3 horizontes numa linha só) passam a contar 3 tentativas cada no teste de sorte, sem rodar de novo |
| F5.06 Relatório semanal | ✅ rodado no PC (2026-12-16 23:13) e ajustado para iniciante (2026-12-17) | `interfaces/weekly_report.py` + `ci report semanal`: os últimos 7 dias em português, só com arquivos guardados (nada é baixado): treino (resultado de cada estratégia na semana, operações, maior queda, rodadas com problema, botão de emergência), mercado (BTC e ETH na semana, Medo e Ganância, stablecoins, MVRV, só como descrição), monitor do USDT (conferências e maior distância de 1 dólar), pesquisa (tentativas novas no registro) e o que espera pelo Fellipe (`docs/STATUS.json`). Começa com um resumo de 2 linhas (está tudo bem? algo depende do Fellipe?), explica cada robô, o MVRV e a escala do Medo e Ganância, mostra o resultado na semana e desde o início, marca como VELHO um dado diário com mais de 3 dias e conta cada estudo de fator por horizonte. Arquivo em `data/reports/weekly/AAAA-MM-DD.md` (último dia coberto). **Ainda não sai sozinho**: o agendador (`ci scheduler`) tem o horário de segunda 08:15, mas não está ligado no PC (não há serviço dele no Docker); ligar fica para depois do treino de 29/12. Arquivo faltando vira "sem dado", nunca erro |

## Fase 6 — Biblioteca de estratégias (começou em 2026-12-16, em paralelo ao treino da Fase 4)

| Item | Situação | Notas |
|---|---|---|
| F6.M2.1 Strategy card da M2 (momentum cross-sectional) | ✅ aprovado pelo Fellipe (2026-12-16) | `docs/strategy_cards/M2_momentum.md`: compra as 3 moedas de maior retorno/volatilidade de 28 dias no universo point-in-time, troca semanal com tolerância até a 5ª, caixa com BTC abaixo da média de 100 dias, saída 3×ATR(20) móvel. Escolhida antes da C2 porque os dados já estão no PC (universo mensal + velas diárias desde 2022-06). Correção: o download de funding e open interest já existe (`ci data funding`/`ci data metrics`); falta só baixá-los para as moedas do universo |
| F6.M2.2 Código da M2 + validação | ✅ pronto, sem rodar com dados reais | `strategies/medium/m2_momentum.py` (decide quando o dia inteiro do universo chegou; se uma moeda falta, decide na primeira vela do dia seguinte, nunca antes; sinais só em entrada e saída, sem nova tentativa depois de um veto). `ci backtest strategy --strategy m2` usa o universo point-in-time do mês e mostra também a cesta igual do universo refeita todo mês (`backtest/universe_basket.py`, sem custos, a favor do benchmark). `ci research validate --strategy m2`: 27 variações (placar 14/28/56, 2/3/5 moedas, regime 50/100/200) no simulador completo, Deflated Sharpe, PBO, walk-forward e Monte Carlo. Testes com preços inventados |
| F6.M2.3 Teste da M2 com dados reais | ❌ reprovada (2026-12-16) | Sharpe 0,63 contra 0,93 do BTC; Deflated Sharpe 71%; PBO 59%; 122 operações; queda 3,8%. Detalhes no histórico da ficha. Abandonada na versão 1 |
| Simulador: sinal perdido com ordem em andamento | ✅ corrigido (2026-12-16) | `backtest/strategy_runner.py`: um sinal que chega enquanto a moeda tem ordem em andamento fica guardado e é julgado quando a ordem termina, datado desse momento (nunca no passado); se venceu nesse meio-tempo, é descartado. `core/symbol_rules.for_history`: no backtest, par deslistado hoje conta como negociável (status), mantendo os filtros de preço e quantidade. O robô de treino continua com o comportamento antigo (`PAPER_DEFER_PENDING = False`) até o fim do treino em 29/12, porque mudar o recálculo no meio criaria divergência com as ordens já gravadas; M1, C1 e T1 repetem o sinal a cada vela, então no treino a venda só atrasa uma vela |
| F6.C2.1 Strategy card da C2 (volta à média depois de limpeza de alavancagem) | ✅ aprovado pelo Fellipe (2026-12-16) | `docs/strategy_cards/C2_reversion.md`: velas de 4h; compra quando o preço está 2,5 desvios abaixo da média de 20, o open interest caiu 5% em 24 h, o funding é ≤ 0 e o candle fecha em alta; sai na média, na saída de proteção (mínima − 1 ATR) ou em 48 h. Universo point-in-time com perpétuo. Futuro só como informação |
| F6.C2.2 Código da C2 + dados do futuro | ✅ (2026-12-16; teste com dados reais pendente) | `strategies/short/c2_reversion.py` com as regras da ficha v1. `backtest/positioning.py`: lê o open interest (contratos) e o funding guardados pelo `available_time`, ou seja, só o que já tinha sido publicado no fechamento do candle; valor velho demais (open interest > 1 h, funding > 9 h) conta como ausente e a moeda fica sem sinal. Liga cada moeda ao perpétuo pelo nome exato ou pelo pacote (1000PEPE). `ci data posicionamento`: baixa funding e open interest só das moedas do universo que têm perpétuo, só nos meses em que estiveram no universo (mais o mês anterior). `ci backtest strategy --strategy c2` (com C1 e cesta do universo como comparação) e `ci research validate --strategy c2` (27 variações). Testes: regras uma a uma, leitura no tempo certo, futuro trocado não muda o passado, cadeia completa e CLI |
| F6.C2.3 Teste da C2 com dados reais | ❌ reprovada (2026-12-16) | Só 11 operações em quase 4 anos (a regra pede queda esticada e vela de alta ao mesmo tempo, combinação rara); −0,3% ao ano, Sharpe −0,61 contra 0,95 do melhor benchmark; Deflated Sharpe 0%; PBO 64%. Variações frouxas da grade (106 operações) também perdem. Detalhes no histórico da ficha. Abandonada na versão 1 |
| F6.M4.1 Strategy card da M4 (tendência de alta com funding negativo) | ✅ aprovado pelo Fellipe (2026-12-16) | `docs/strategy_cards/M4_squeeze.md`: velas diárias; compra moeda do universo acima da média de 50 dias (subindo), com BTC acima da média de 100 e média do funding de 3 dias negativa; sai na proteção móvel de 3 ATR, abaixo da média de 50, com funding acima de +0,03% ou ao sair do universo. Reaproveita o funding já baixado para a C2 |
| F6.M4.2 Código da M4 | ✅ (2026-12-16; teste com dados reais pendente) | `strategies/medium/m4_squeeze.py` com as regras da ficha v1; o funding vem de `backtest/positioning.py` (`funding_mean`: média do que já foi publicado na janela, nada velho demais). `ci backtest strategy --strategy m4` (compara com BTC, cesta do universo e M1) e `ci research validate --strategy m4` (27 variações). Testes: cada regra e cada saída, espera pelo BTC do dia, cadeia completa e CLI |
| F6.M4.3 Teste da M4 com dados reais | ⚠️ não aprovada, em observação (2026-12-16) | 2,9% ao ano, Sharpe 0,99 (BTC 0,93), queda 3,6%, 110 operações, custos 2,9%, PBO 16%: passa em 6 de 7 critérios, mas o Deflated Sharpe fica em 70% (precisa de 90%). Lucro concentrado (5 melhores > lucro total) e caindo ano a ano. Regra congelada; reteste só com preços novos. Detalhes no histórico da ficha |
| F6.M4.4 Prova fora da amostra da M4 (2020–2022) | ❌ reprovada (2026-12-16) | Regra congelada e critérios fixados antes: Sharpe 0,30 contra 1,38 da M1 no mesmo período; 2020–2026 juntos: Deflated Sharpe 76,6%, PBO 22%. Encerrada |
| F6.M3.1 Strategy card da M3 (moeda barata em relação ao BTC) | ✅ aprovado (2026-12-16, opção recomendada dentro da autorização do Fellipe até 22h) | `docs/strategy_cards/M3_relative.md`: velas diárias; compra moeda do universo quando a relação moeda/BTC está 2 desvios abaixo da média de 60 dias e o BTC está acima da média de 100; sai na média, na quebra (−4 desvios), na proteção fixa de 3 ATR, em 30 dias ou ao sair do universo. Só à vista, sem dados do futuro |
| F6.M3.2 Código da M3 | ✅ (2026-12-16; teste com dados reais pendente) | `strategies/medium/m3_relative.py` com as regras da ficha v1. `ci backtest strategy --strategy m3` (compara com BTC, cesta do universo e M4 no mesmo universo) e `ci research validate --strategy m3` (27 variações). Testes: cada regra e cada uma das cinco saídas, espera pelo BTC do dia, CLI |
| F6.M3.3 Teste da M3 com dados reais | ❌ reprovada (2026-12-16) | 1,7% ao ano, Sharpe 0,64 (BTC 0,93), Deflated Sharpe 54%, PBO 61%, 132 operações; ganhou em 2023–2024 e perdeu em 2025–2026. Detalhes no histórico da ficha |
| F6.M5.1 Strategy card da M5 (tendência com dinheiro entrando e sem euforia) | ✅ aprovado (2026-12-16, opção recomendada dentro da autorização do Fellipe até 22h) | `docs/strategy_cards/M5_liquidity.md`: velas diárias, só BTC e ETH, de 03/2021 a 11/2026; compra acima da média de 50 dias com stablecoins crescendo em 30 dias e MVRV abaixo do percentil 80 do último ano; sai na proteção móvel de 3 ATR, abaixo da média, com stablecoins caindo ou MVRV acima do percentil 95. Dado velho (mais de 3 dias): não entra. Só vale se for melhor que a M1 e passar no teste de sorte contando todas as ideias do projeto |
| F6.M5.2 Código da M5 | ✅ (2026-12-16; teste com dados reais pendente) | `strategies/medium/m5_liquidity.py` com as regras da ficha v1; stablecoins e MVRV vêm de `backtest/macro.py` (só o que já estava publicado no dia; nada velho demais). `ci backtest strategy --strategy m5` (compara com BTC, cesta e M1) e `ci research validate --strategy m5` (27 variações). Sem os dados novos baixados, o comando para com uma mensagem clara. Testes: cada regra e cada saída, dado velho, percentil, CLI |
| F6.M5.3 Teste da M5 com dados reais | ❌ reprovada e abandonada (2026-12-16) | 0,3% ao ano, Sharpe 0,30 contra 0,92 da M1 nas mesmas moedas, Deflated Sharpe 48%, PBO 77%, 97 operações; nenhuma das 27 variações chegou perto da M1 (melhor 0,47). Sem versão 2. Depois da rodada: trava de compras a partir de 2022-03 incluída (estava na ficha e faltava no código; com ela o resultado piora) e o teste de sorte passou a **somar** as tentativas de todas as ideias. Detalhes no histórico da ficha |
| Teste de sorte: tentativas de todo o projeto | ✅ (2026-12-16) | `ci research validate` agora soma as variações desta estratégia com as de **todas as outras ideias**: o maior entre o que o registro gravou e o tamanho da grade que a validação de cada uma rodou (M1 18; C1, M2, C2, M4, M3 e M5 27 cada). Antes, as variações das validações das outras ideias ficavam de fora e o teste era otimista |
| Prova limpa da M1 em outras moedas (2020–2026) | ❌ não passou (2026-12-16) | Regra v1 sem mudança, nas moedas do universo sem BTC e ETH, critérios fixados antes: Sharpe 0,48 contra 0,88 do melhor benchmark, média por operação −0,16%, queda 15,5%, Deflated Sharpe 59,7%, PBO 59% (2 de 7 critérios). O lucro veio quase todo de 2021. Conclusão: o bom resultado da M1 vale só para BTC e ETH e pode ser sorte; ela segue no treino como está, mas não há estratégia pronta para dinheiro real |
| Recomendação depois de 7 ideias (M1, C1, L2, M2, C2, M4, M3) | ℹ️ (2026-12-16) | Pausar regras novas feitas só com preço e funding nos mesmos preços (cada nova tentativa aumenta a chance de uma passar por sorte); deixar o treino terminar em 29/12; usar o tempo na Fase 5 (dados novos: blockchain, juros, sentimento); contar todas as tentativas juntas no teste de sorte daqui para a frente |
| Limitação do simulador: troca de nome de moeda | ✅ corrigida (2026-12-16) | Antes, quando uma moeda trocava de nome (ex.: TON → GRAM em 07/2026), uma posição aberta ficava presa no último preço do nome antigo. Agora o backtest carrega também a moeda nova (`backtest/migrations.py`, trocas de `configs/universe.yaml`) e, na primeira vela dela, liquida a posição antiga pelo valor da troca (preço novo × razão), com a taxa de uma venda a mercado (conservador). Sem velas da moeda nova no período, o comando avisa na tela. Vale para `ci backtest strategy` e `ci research validate`; o robô de treino não usa (só BTC e ETH, sem trocas) e não muda. Teste: `tests/integration/test_migration.py` |
| Aviso de velas faltando no backtest | ✅ (2026-12-16) | Na conferência dos dados da blockchain, apareceu um mês inteiro faltando nas velas diárias do ETH (05/2022). Agora `ci backtest strategy` e `ci research validate` avisam na tela, uma vez por moeda, quando há buracos nas velas do período e dizem o comando para completar (`ci data download`). O mês foi baixado no PC em 16/12 e o teste da M1 de 2020 a 2026 refeito: resultado idêntico (4.664,45; Sharpe 1,33; DSR 99,5%; PBO 80%; só o walk-forward com troca de variação foi de 0,90 para 0,88). BTC e ETH sem buracos em 1d e 4h; em 1h falta uma vela (24/03/2023 13:00, nas duas moedas, compatível com parada da própria Binance) |
| Teste de sorte conta todas as ideias juntas | ✅ (2026-12-16) | Regra escolhida pelo Fellipe em 16/12: o Deflated Sharpe de `ci research validate` agora considera o número de tentativas de **todo o projeto** (todas as ideias e variações já registradas), não só as da estratégia testada; a tela mostra os dois números. Fica mais difícil uma ideia passar por sorte depois de muitas tentativas |
| Nota: M1 em 2020–2026 (só observação) | ℹ️ (2026-12-16) | Na mesma conferência, a M1 v1 (BTC e ETH) foi rodada em 2020–2026: Sharpe 1,33 contra 0,89 do melhor benchmark, Deflated Sharpe 99,5%, mas PBO 80% (limite 25%), 2,25% ao ano e enfraquecendo (2025 +42, 2026 +21 USDT). Continua reprovada pela regra. Olhamos a M1 depois de ver 2020–2022, então isto não é prova limpa. Próxima prova limpa possível: a M1 congelada em outras moedas, com critérios fixados antes |
| Nota: muitas ideias nos mesmos preços | ℹ️ (2026-12-16) | O Deflated Sharpe conta só as tentativas de cada estratégia. M1, C1, L2, M2, C2 e M4 foram testadas nos mesmos preços, então a chance real de sorte é maior do que cada número mostra. Ao decidir promover uma estratégia, levar isso em conta |
