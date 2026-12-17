# Strategy card — L1: carteira núcleo BTC/ETH com bandas

- **Sleeve:** longo prazo (20% do capital; automação: **só alertas**, `automacao_alvo.longo`)
- **Versão:** 1 (2026-12-17)
- **Situação:** em pesquisa (backtest). Não aprovada para paper.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1).

## Hipótese
A subcarteira de longo prazo não precisa adivinhar o mercado: basta manter uma fatia fixa em BTC e ETH e **voltar à fatia só quando ela sair de uma faixa** (bandas de tolerância), em vez de mexer todo mês. Isso deve dar praticamente o mesmo risco e retorno do rebalanceamento mensal com os mesmos pesos, com **menos operações** (menos custo e menos vendas no mês, o que ajuda no teto de isenção de R$ 35 mil).

Não é uma estratégia para ganhar do mercado. É a regra de como guardar a parte de longo prazo.

## Racional econômico
- Rebalancear é vender o que subiu e comprar o que caiu, o que mantém o risco constante.
- Rebalancear por calendário opera mesmo quando os pesos quase não mudaram; por bandas, só quando o desvio é grande.

## Limites que a regra respeita (sem mudar nenhum)
- **Máximo de 20% da subcarteira em qualquer ativo** (DECISIONS_LOG #13), inclusive BTC e ETH. Por isso o alvo é **17,5% em BTC e 17,5% em ETH** (65% em USDT) e o teto da banda é exatamente 20%.
- Só spot, sem alavancagem; caixa em USDT.
- Sleeve longo: só alertas. O teste simula o que aconteceria se os alertas fossem seguidos.

## Dados
- Velas diárias de BTCUSDT e ETHUSDT (Binance spot), 2020-01 a 2026-11.

## Regra (versão 1)
No fechamento de cada dia, com os preços desse fechamento:
1. Peso de cada moeda = valor dela ÷ patrimônio da subcarteira.
2. Se o peso de **qualquer** moeda passar de **20%** ou cair abaixo de **15%**, rebalancear **as duas** para **17,5%** (vende primeiro o que passou, depois compra o que falta).
3. Ordens a mercado na abertura do dia seguinte, com as mesmas taxas, spread, escorregão e filtros da corretora simulada.
4. Primeiro dia: compra os dois alvos.

## Como comparar
- **Principal:** os mesmos pesos (17,5% / 17,5%) rebalanceados **todo mês** (calendário). É a comparação justa: mesma exposição, só muda o gatilho.
- **Referências da SPEC:** comprar e segurar BTC e 50/50 BTC/ETH mensal (100% investido). Servem para mostrar quanto retorno e quanta queda a regra de 20% por moeda troca.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa |
|---|---|---|
| Alvo por moeda | 17,5% | 15%–20% (teto fixo) |
| Banda inferior | 15% | 12,5%–16,5% |
| Banda superior | 20% | fixa (limite #13) |

## Modos de falha
- Bandas largas demais: o peso fica longe do alvo por muito tempo.
- Em quedas longas, a regra compra seguidamente (é o desenho; o risco é da exposição escolhida).
- 65% em USDT: depende do USDT (monitor de depeg F5.04).

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos, no período inteiro e também na metade final (2023-07 a 2026-11):
- o Sharpe ficar mais de **0,10** abaixo do rebalanceamento mensal com os mesmos pesos; **ou**
- não operar menos vezes que o rebalanceamento mensal.

Informação para o Fellipe, não critério de abandono: a maior queda da subcarteira e quanto ela fica atrás do 50/50 em alta forte.

## Como rodar
`uv run ci backtest l1` (padrão: 2020-01 a 2026-11, metade final a partir de 2023-07, 400 USDT). A sensibilidade usa alvos 16%, 17,5% e 19% e bandas inferiores 12,5%, 14% e 15%; as 9 combinações contam como tentativas no registro (`l1-core`).

## Histórico
- 2026-12-17: ficha v1 e código (`backtest/l1_core.py`).
- 2026-12-17: **reprovada** com dados reais (2020-01 a 2026-11). Sharpe 0,88 contra 0,90 do mensal (dentro da margem), mas 177 ordens contra 149: no período inteiro opera mais, não menos. Na metade final operou menos (42 contra 50). Peso máximo visto: 22,3%. Abandonada na versão 1. Uma v2 (por exemplo, banda inferior mais larga) só com ficha nova escrita antes do teste e contando como novas tentativas; a sensibilidade desta rodada já foi vista, então qualquer v2 parte com essa desvantagem.
