# DATA_SOURCES.md — v0 (2026-12-08)

Orçamento: **US$ 0/mês** (`dados.orcamento_mensal_apis_usd`). Só fontes gratuitas.
Legenda: ✔ verificado nesta data (link/observação) · ⚠ a verificar na documentação oficial antes de integrar (tarefa F0.20, concluída fonte a fonte antes da fase que a usa).

## 1. Conjunto inicial (Fases 1–2)

| Fonte | Dados | Histórico | Limites | Termos/custo | Status |
|---|---|---|---|---|---|
| data.binance.vision (spot) | klines, aggTrades, trades (mensal/diário) | desde a listagem | download S3 | gratuito | ✔ listagem do bucket: `data/spot/monthly/{aggTrades,klines,trades}` |
| data.binance.vision (USD-M) | klines, mark/index/premium klines, fundingRate (mensal), metrics (OI, long/short, taker ratio a cada 5 min), bookDepth, bookTicker, aggTrades, trades | fundingRate desde 2020-01; metrics desde 2020-09-01 | download S3 | gratuito | ✔ listagem + arquivo `BTCUSDT-metrics-2026-12-01` lido; **tem lacunas** (00:00 → 00:45) |
| API REST/WS Binance spot | klines, ticker, depth, exchangeInfo, ordens | klines completos | limites por peso (headers) | gratuito | ⚠ confirmar limites de peso atuais |
| API Binance USD-M (pública) | OI statistics, long/short, taker volume, basis | **só 30 dias** ✔ | weight 0 nesses endpoints ✔ | gratuito | ✔ <https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Open-Interest-Statistics> |
| CCXT | abstração REST/WS | — | — | MIT, gratuito | ✔ 4.5.96 (04/12/2026) |

## 2. Fase 5 (a verificar antes de integrar)

| Fonte | Dados | Status |
|---|---|---|
| DefiLlama | stablecoins, TVL, DEX volume | ⚠ |
| Coin Metrics community | métricas on-chain básicas (MVRV, ativos) | ⚠ termos e cobertura da camada community |
| CoinGecko (Demo) | market cap, metadados, categorias | ⚠ limites do plano gratuito |
| FRED / ALFRED | macro com vintages | ⚠ chave gratuita, limites |
| Alternative.me | Fear & Greed | ⚠ |
| mempool.space | mempool, taxas, hash rate | ⚠ |
| Deribit (pública) | IV, DVOL, opções | ⚠ |
| Yahoo Finance / Stooq | índices, DXY, ouro | ⚠ termos de uso (Yahoo é não oficial) |

## 3. Fora do orçamento e impacto

| Fonte paga | O que perdemos | Impacto |
|---|---|---|
| Tardis.dev, Kaiko, CoinAPI | L2/tick histórico | Slippage calibrado só com snapshots próprios gravados a partir da Fase 1; curto prazo restrito a barras ≥ 1h |
| Glassnode, CryptoQuant (planos pagos) | fluxos de exchange, LTH/STH, SOPR detalhado | Dimensão on-chain mais pobre; L2/L3 usam métricas community |
| Coinglass, Laevitas, Velo | liquidações agregadas multi-exchange | Liquidações só da Binance (via stream público, gravação própria) |
| Santiment, LunarCrush | social | Sentimento limitado a Fear & Greed + regras sobre notícias |
| Token Terminal, Tokenomist | receita de protocolos, unlocks | L4 (seleção fundamentalista) fica fraco; prioridade baixa |

## 4. Estimativa de armazenamento
Ver ARCHITECTURE §6. Medição real na tarefa F1.14.
