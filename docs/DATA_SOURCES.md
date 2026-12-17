# DATA_SOURCES.md — v1 (2026-12-08)

Orçamento: **US$ 0/mês** (`dados.orcamento_mensal_apis_usd`). Só fontes gratuitas.
Legenda: ✔ verificado nesta data (link/observação) · ⚠ a verificar na documentação oficial antes de integrar (tarefa F0.20, concluída fonte a fonte antes da fase que a usa).

## 1. Conjunto inicial (Fases 1–2)

| Fonte | Dados | Histórico | Limites | Termos/custo | Status |
|---|---|---|---|---|---|
| data.binance.vision (spot) | klines, aggTrades, trades (mensal/diário) | desde a listagem | download S3 | gratuito | ✔ listagem do bucket: `data/spot/monthly/{aggTrades,klines,trades}` |
| data.binance.vision (USD-M) | klines, mark/index/premium klines, fundingRate (mensal), metrics (OI, long/short, taker ratio a cada 5 min), bookDepth, bookTicker, aggTrades, trades | fundingRate desde 2020-01; metrics desde 2020-09-01 | download S3 | gratuito | ✔ listagem + arquivos `BTCUSDT-metrics-2026-12-01/02` lidos: dia completo (288 linhas de 5 min), mas **linhas fora de ordem** dentro do arquivo (a v0 deste documento interpretou isso como lacuna, erradamente) |
| API REST/WS Binance spot | klines, ticker, depth, exchangeInfo, ordens | klines completos | limites por peso (headers) | gratuito | ⚠ limites de peso lidos em tempo real de `exchangeInfo.rateLimits` (F1.09); filtros por símbolo em F1.05 |
| Taxas spot Binance | maker/taker | — | — | — | ✔ Regular: 0,100%/0,100%; com BNB 0,075%/0,075% — <https://www.binance.com/en/fee/trading> → `configs/fees/binance.yaml` |
| API Binance USD-M (pública) | OI statistics, long/short, taker volume, basis | **só 30 dias** ✔ | weight 0 nesses endpoints ✔ | gratuito | ✔ <https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Open-Interest-Statistics> |
| CCXT | abstração REST/WS | — | — | MIT, gratuito | ✔ 4.5.96 (04/12/2026) |

### Qualidade observada (BTCUSDT, 2023-01 a 2026-12)
- `metrics` diário: linhas fora de ordem; 4 lacunas (maior em 2024-02-16, ~10h); registros com OI `0E-8` e razões vazias `""` (ex.: 2023-08-09 02:35) → normalizados como nulo.
- Interpretação das colunas de `metrics` (⚠ nossa leitura, alinhada aos endpoints de estatística de futuros): `count_toptrader_long_short_ratio` = razão de contas top traders; `sum_toptrader_long_short_ratio` = razão de posições top traders; `count_long_short_ratio` = razão global de contas; `sum_taker_long_short_vol_ratio` = razão de volume taker compra/venda.
- Arquivos mensais de klines podem demorar mais de uma semana para sair (2026-11 ainda ausente em 2026-12-08); os diários cobrem o intervalo.

### Universo (todos os pares spot USDT, 1d, 2022-06 a 2026-11)
- Listagem do bucket: 776 pares USDT já existiram; 673 candidatos têm candles diários desde 2022-06 (503 ainda negociados em 2026-10).
- `AXSUSDT-1d-2026-02.zip` repete uma linha idêntica (2026-02-10). Linhas idênticas são descartadas com aviso no log; linhas com o mesmo horário e valores diferentes continuam sendo erro.
- O listing S3 às vezes derruba a conexão (`Server disconnected`); o cliente agora repete com espera.
- Nomes de par com caracteres não latinos existem (ex.: `币安人生USDT`) e são tratados normalmente.

### API pública de mercado (data-api.binance.vision), lida no PC do Fellipe em 2026-12-08
- Endpoints só de mercado, sem chave: exchangeInfo (peso 20), depth (peso 5 até 100 níveis, 50 até 1000, 250 até 5000), bookTicker (peso 2). Limite: 6000 de peso por minuto. HTTP 429 = esperar (`Retry-After`); HTTP 418 = IP banido → o sistema para na hora. Fonte: <https://developers.binance.com/docs/binance-spot-api-docs/faqs/market_data_only> e <https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market>.
- exchangeInfo de pares TRADING: 1.387 símbolos, ~6 MB.
- `MARKET_LOT_SIZE` vem com `minQty`/`stepSize` = 0 (BTC e PEPE): significa "sem restrição extra", não é divisor.
- PEPEUSDT: o passo de preço (1e-8) num preço de ~3,6e-6 obriga um spread mínimo de ~28 bps (0,28%), mesmo com liquidez enorme. BTCUSDT: valor mínimo de ordem 5 USDT; PEPE: 1 USDT.
- Futuros USD-M em pacotes (lido em `/fapi/v1/exchangeInfo` em 2026-12-15, pelo PC do Fellipe, porque a API de futuros recusa a nuvem por região): o contrato de PEPE é `1000PEPEUSDT` (`baseAsset` `1000PEPE`, preço e quantidade por 1.000 PEPE); há o mesmo para SHIB, BONK, FLOKI, LUNC, XEC e outros, além de `1000000MOG`/`1000000BOB` e `1MBABYDOGE`. Nomes como `1INCH`, `0G` e `2Z` são moedas, não pacotes: o projeto tenta primeiro o nome igual ao do par à vista e só depois cada prefixo conhecido (`binance_futures.match_perpetuals`).
- Não há arquivo histórico grátis de livro de ofertas spot; spread/profundidade passam a ter histórico a partir das nossas próprias medições. Testei um estimador de spread a partir de candles diários (Abdi-Ranaldo): ruidoso demais (0 bps para BTC e PEPE), descartado.

### WebSocket público (wss://data-stream.binance.vision), documentação conferida em 2026-12-08
- Host só de dados de mercado; stream combinado `/stream?streams=btcusdt@kline_1h/...`, cada mensagem vem como `{"stream": ..., "data": ...}`. Fonte: <https://developers.binance.com/docs/binance-spot-api-docs/web-socket-streams>.
- O servidor manda ping a cada 20 s (a biblioteca responde sozinha) e derruba a conexão após 24 h. Limites: 1024 streams por conexão, 5 mensagens recebidas por segundo, 300 tentativas de conexão a cada 5 min por IP.
- Kline chega a cada ~2 s com o candle em andamento; `x = true` marca o candle fechado (só esse é guardado).
- REST `/api/v3/klines` (peso 2, até 1000 linhas) pode devolver o candle ainda aberto: o reparo descarta todo candle com `close_time` no futuro.
- Ainda não testado na rede do Fellipe (o ambiente de desenvolvimento não alcança a Binance).

## 2. Fase 5 (gratuitas)

| Fonte | Dados | Limites / termos | Status |
|---|---|---|---|
| DefiLlama | stablecoins, TVL, DEX volume, yields | Hosts gratuitos `api.llama.fi`, `stablecoins.llama.fi`, `coins.llama.fi`, `yields.llama.fi`, sem chave, com rate limit não publicado; `pro-api.llama.fi` é pago | ✔ <https://api-docs.defillama.com/> |
| Coin Metrics Community | métricas de rede e mercado (subconjunto), reference rates | `https://api.coinmetrics.io/v4`, sem chave, **10 req / 6 s por IP**; licença **CC BY-NC 4.0** (uso não comercial: OK para uso pessoal; reavaliar se virar serviço) | ✔ <https://docs.coinmetrics.io/packages/coin-metrics-community-data> (parte da documentação agora redireciona para login da Talos: monitorar) |
| CoinGecko | market cap, categorias, metadados | Sem chave: ~5 chamadas/min por IP (pool compartilhado); chave Demo gratuita com limite maior (número não publicado na página consultada); exige atribuição ao exibir dados | ✔ parcial <https://docs.coingecko.com/docs/keyless-public-api> |
| FRED / ALFRED | macro com vintages | Chave gratuita; 120 req/min por chave (fonte secundária) | ⚠ confirmar na documentação oficial do FRED |
| Alternative.me | Fear & Greed diário | `https://api.alternative.me/fng/?limit=0` devolve todo o histórico; uso comercial permitido com atribuição ao lado do dado | ✔ <https://alternative.me/crypto/fear-and-greed-index/> |
| Deribit (pública) | DVOL, IV, opções | Requisições públicas limitadas por IP; ticker/order book 1 req/s (burst 5); demais ~20 req/s (burst 100). Termos (PDF oficial, alteração de 29/01/2021): dados só para uso pessoal (4.6) e proibida coleta sistemática ou automática (11.1(h)) | ⏸ em espera até a Deribit confirmar por escrito; nada guardado <https://docs.deribit.com/articles/rate-limits> |
| Kraken (pública) | USDT/USD para o monitor do USDT | `https://api.kraken.com/0/public/Ticker?pair=USDTUSD`, sem chave; uma chamada por checagem, sem repetir. Os termos do Brasil (10/12/2026, cl. 9) restringem extração e automação, sem dizer se isso vale para poucas chamadas pessoais na API pública | ✔ em uso pessoal por decisão do Fellipe (16/12/2026, DECISIONS_LOG #20); reler os termos antes de automatizar ou de operar com dinheiro real |
| mempool.space | mempool, taxas, hash rate | — | ⚠ verificar antes da Fase 5 |
| Yahoo Finance / Stooq | índices, DXY, ouro | Yahoo não tem API oficial (termos restritivos) | ⚠ preferir FRED para DXY/juros; Stooq a verificar |

## 3. Fora do orçamento e impacto

| Fonte paga | O que perdemos | Impacto |
|---|---|---|
| Tardis.dev, Kaiko, CoinAPI | L2/tick histórico | Slippage calibrado só com snapshots próprios gravados a partir da Fase 1; curto prazo restrito a barras ≥ 1h |
| Glassnode, CryptoQuant (planos pagos) | fluxos de exchange, LTH/STH, SOPR detalhado | Dimensão on-chain mais pobre; L2/L3 usam métricas community |
| Coinglass, Laevitas, Velo | liquidações agregadas multi-exchange | Liquidações só da Binance (via stream público, gravação própria) |
| Santiment, LunarCrush | social | Sentimento limitado a Fear & Greed + regras sobre notícias |
| Token Terminal, Tokenomist | receita de protocolos, unlocks | L4 (seleção fundamentalista) fica fraco; prioridade baixa |

## 4. Estimativa de armazenamento
Previsão em ARCHITECTURE §6. Medição real (F1.14) feita no PC do Fellipe em 2026-12-09, com `du` e contagem de linhas dos Parquet.

### O que existe hoje (737 MB em `data/`)

| Dado | Arquivos | Linhas | Espaço | Bytes por linha |
|---|---|---|---|---|
| Velas 1d, 673 pares (2019 a 2026) | 20.680 | 621.677 | 173 MB | ≈ 278 (muitos arquivos pequenos) |
| Velas 1h, 69 pares (2022-06 a 2026-12) | 3.139 | 2.249.854 | 138 MB | ≈ 61 |
| Velas 4h, BTC e ETH (2022-12 a 2026-11) | 96 | 17.532 | 1,7 MB | ≈ 95 |
| Velas 1m, 13 pares (≈ 1 dia) | 13 | 18.759 | 0,9 MB | ≈ 46 |
| Métricas e funding de futuros, BTC (2020 a 2026) | 131 | 421.013 | 20 MB | ≈ 47 |
| Outros Parquet (regras, universo, qualidade, registro) | 11 | ≈ 9.000 | 0,2 MB | |
| **Total Parquet (normalizados)** | | **3,34 milhões** | **334 MB** | |
| Arquivos brutos (zips e JSON originais, guardados para auditoria) | | | 331 MB | |
| Retratos, relatórios, registro de pesquisa | | | ≈ 5 MB | |
| Postgres (`job_runs`) | | 1 | 7,7 MB (volume Docker de 48 MB) | |
| Gravação ao vivo (WebSocket, 3 min de teste) | 39 | | 0,2 MB | |

### Previsto x medido

| Item da previsão (15 ativos, 5 anos) | Previsto | Pela medição | Situação |
|---|---|---|---|
| Velas 1m spot (≈ 40 M linhas) | 1–2 GB | 40 M × 46 B ≈ **1,8 GB** normalizado, mais ≈ 1,8 GB de brutos ≈ **3,6 GB** | dentro da previsão para os Parquet; a previsão esqueceu os brutos, que **dobram** o espaço |
| Métricas 5m de futuros (≈ 8 M linhas) | < 0,5 GB | 8 M × 47 B ≈ 0,4 GB (+ brutos) | confere |
| Funding | < 10 MB | 0,4 MB para 1 ativo; ≈ 6 MB para 15 | confere |
| Livro de ofertas próprio (top 20, a cada 60 s) | 1–3 GB/ano | 72 h (13 moedas, com futuros): ≈ 1,1 GB de brutos JSON e ≈ 0,02 GB de Parquet; ≈ 0,2 GB de brutos de velas 1m pelo WebSocket. Total ≈ 1,3 GB a cada 3 dias, ≈ 13 GB/mês | os Parquet cabem na previsão; os **brutos JSON passam muito** (≈ 130 GB/ano). Antes de gravar sem parar: compactar os brutos (gzip) ou guardar só alguns dias |

Conclusões:
- Os bytes por linha batem com a previsão; o que pesa é guardar o bruto junto (regra de auditoria: o bruto é imutável). Regra prática: **espaço total ≈ 2 × Parquet**.
- Velas diárias de centenas de pares em arquivos mensais pequenos custam ~5× mais por linha. Irrelevante hoje (173 MB), mas juntar os meses em um arquivo por ano resolveria se crescer.
- O Postgres é desprezível (só registros de operação).
- **Limite real: o disco físico onde fica o disco virtual do WSL.** O WSL mostra 952 GB livres, mas esse tamanho é virtual. Na medição de 2026-12-09 parecia estar no C: (3,8 GB livres); em 2026-12-10 o Fellipe moveu o Ubuntu para o D:, conferido abaixo.

### Onde fica cada coisa (conferido no PC em 2026-12-10; atualizado em 2026-12-14)

| O quê | Onde | Tamanho | Espaço livre no disco |
|---|---|---|---|
| Ubuntu (código e `data/` do projeto) | `D:\WSL\Ubuntu\ext4.vhdx` | 5,5 GB em 10/12; cresceu ≈ 1,9 GB com as duas gravações | D: **20 GB livres** (94% usado, 14/12) |
| Docker Desktop (inclui o volume do Postgres) | `D:\DockerDesktopWSL` (movido pelo Fellipe em 10/12) | 2,6 GB | D: (mesmo disco acima); C: ficou com 8,9 GB livres (14/12) |

- Os dados de mercado e a gravação contínua ficam no D:. Os 26 GB livres cabem com folga a gravação de 72 h e as velas de 1m de 15 ativos por 5 anos (≈ 3,6 GB).
- O Postgres cresce pouco (só registros de operação). Desde 10/12 o Docker fica no D:, e o C: só guarda o Windows.
- Atenção ao D:: com 20 GB livres e ≈ 13 GB/mês de brutos numa gravação contínua, ele enche em cerca de 6 semanas. Resolver antes do paper 24 h (compactar ou descartar brutos antigos, ou VPS). Desde 2026-12-15 existe `ci live compact`: junta cada dia encerrado de `raw/binance_api/live` e `raw/binance_ws` num `.tar.gz`, confere byte a byte e só então apaga os arquivos soltos.

