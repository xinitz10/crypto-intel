# ADR-0005 — Conectividade: CCXT para operação, downloader próprio para histórico Binance

- Status: Aceita (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08

## Contexto
Operamos só Binance spot; analisamos dados públicos de USD-M. Histórico em massa gratuito está em data.binance.vision (klines, aggTrades, trades, fundingRate, metrics com OI e long/short a cada 5 min desde 2020-09, bookDepth, bookTicker). A API USD-M guarda só 30 dias de OI statistics, long/short e basis.

## Decisão
- **CCXT** (async, versão fixada no lock; 4.5.96 em 04/12/2026) para REST e WebSocket de mercado e para ordens/saldos/ordens abertas. Chamadas específicas da Binance sem cobertura unificada usam os métodos implícitos do CCXT (`publicGet...`), encapsulados no adapter.
- **`BinanceVisionDownloader` próprio:** baixa ZIPs + `.CHECKSUM`, valida SHA-256, grava em `raw/` sem alterar.
- **Gravação contínua própria** (Fase 1) para: basis, taker buy/sell, snapshots de book top-20 a cada 60 s, `exchangeInfo` diário (universo point-in-time e filtros), e latência real de disponibilidade dos dados.
- Rate limiting pelo peso informado nos headers da Binance, backoff exponencial com jitter, circuit breaker por endpoint.

## Alternativas
- **SDK oficial `binance-connector`:** cobertura completa da Binance, mas amarra o domínio a uma exchange; reavaliar se o CCXT falhar em algum endpoint crítico (ex.: user data stream).
- **Adapter Binance do NautilusTrader:** só faz sentido se a ADR-0002 escolher Nautilus.

## Consequências
- Fixtures reais (respostas gravadas) em `tests/fixtures/binance/` para testes de integração sem rede.
- Atualizar CCXT só com PR dedicado e testes de adapter passando (versões saem quase diariamente).

## Revisão do portão da Fase 4 (F1.09, 2026-12-10)
- **Dados de mercado:** os clientes próprios (`BinanceVisionClient`, `BinanceMarketClient`, WebSocket) já cobrem tudo que as Fases 1–3 usam, com limites de taxa (429/418) testados. Trocar por CCXT agora seria retrabalho sem ganho; ficam como estão.
- **Ordens e saldos:** continua valendo a decisão de usar CCXT. Ele entra na Fase 4 junto com o `Broker` da testnet (spot testnet da Binance), e não antes, porque só lá existe ordem para enviar. Versão fixada no lock no PR dedicado (última vista: 4.5.97, 09/12/2026).
- Com isso, F1.09 deixa de ser pendência separada do portão e passa a fazer parte da tarefa do `Broker` de testnet na Fase 4.

