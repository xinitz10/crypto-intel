# Strategy card — M3: moeda barata em relação ao BTC (valor relativo)

- **Sleeve:** médio prazo
- **Versão:** 1 (2026-12-16)
- **Situação:** **reprovada** na versão 1 (2026-12-16). Não vai para paper. Ficha aprovada antes do teste.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1). Qualquer mudança de regra ou parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.
- **O que já sabemos antes do teste:** nenhuma conta com esta regra foi feita. Sabemos, pelos testes anteriores, que de 2023 a 2026 a maioria das moedas do universo perdeu para o BTC (a cesta igual do universo deu −8,8% ao ano).

## Hipótese
O preço de uma moeda grande **medido em BTC** (por exemplo, quantos BTC vale 1 ETH) oscila em volta de uma média. Quando ele cai muito abaixo da média recente, sem que o mercado inteiro esteja em queda, tende a voltar parte do caminho. Comprar a moeda nessa hora e sair quando a relação volta para a média deve ganhar mais por unidade de risco que segurar BTC.

É a M3 da SPEC §8 ("valor relativo e pares, ETH/BTC, SOL/ETH..."), na versão possível só à vista: o projeto não pode vender a descoberto, então compra só o lado barato e fica em caixa no resto do tempo.

## Racional econômico
- Muitos fundos e pessoas trocam entre BTC e as moedas grandes; exageros de curto prazo nessa troca costumam ser corrigidos.
- Diferença para a C2: a C2 olhava o preço em dólar e precisava de uma limpeza de alavancagem no mesmo candle (raro). A M3 olha o preço **em BTC**, em velas diárias, sem depender do mercado futuro.
- Risco conhecido: uma moeda pode estar barata porque está perdendo relevância de verdade (queda estrutural). A regra tem saída para isso.

## Dados
- Candles **diários** (1d) da Binance spot (já guardados), `available_time` = fechamento + 2 s.
- Relação de cada moeda com o BTC = fechamento da moeda ÷ fechamento do BTC no mesmo dia.
- Universo point-in-time mensal (as mesmas até 15 moedas por mês da M2 e da M4), sem o próprio BTC. Período: 2023-01 a 2026-11; os primeiros 100 dias são só aquecimento.

## Regra (versão 1)
A cada fechamento diário (00:00 UTC), para cada moeda do universo do mês, com a relação r = moeda ÷ BTC:
1. **Afastamento:** z = (ln r de hoje − média de ln r em **60 dias**) ÷ desvio-padrão de ln r em 60 dias.
2. **Regime:** o BTC fecha acima da sua média de **100 dias** (sem compra nova em mercado de queda).
3. **Compra:** z ≤ **−2,0** e não há posição: `LONG` na moeda, com saída de proteção = fechamento − **3 × ATR(14)** (preço em dólar).
4. **Saída** (`FLAT`), o que vier primeiro:
   - **voltou à média:** z ≥ **0**;
   - **quebra da relação:** z ≤ **−4,0** (a moeda continuou desabando contra o BTC);
   - fechamento abaixo da saída de proteção (fixa, não se move);
   - **tempo máximo de 30 dias**;
   - moeda saiu do universo (vende no 1º fechamento do mês novo).
5. As compras de um dia esperam o fechamento do BTC daquele dia (como na M4); sem vela do BTC naquele dia, ninguém compra nesse dia.
6. Tamanho pelo risco por operação (**0,25%** da subcarteira, usando a saída de proteção) até o teto de **20% por moeda** (DECISIONS_LOG #13), depois do controle de risco. Nada disso muda limites de risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Janela da média | 60 dias | 30–120 |
| Afastamento para comprar | −2,0 | −1,5 a −2,5 |
| Quebra da relação | −4,0 | −3,5 a −5 |
| Saída de proteção | 3 × ATR | 2–4× |
| Tempo máximo | 30 dias | 15–60 |

A validação vai usar 27 variações: janela 30/60/120 dias × afastamento −1,5/−2,0/−2,5 × tempo máximo 15/30/60 dias.

## Comparações (benchmarks)
- Comprar e segurar BTC; aportes mensais em BTC; cesta igual do universo; M4 no mesmo período (a melhor até agora, em observação).

## Comportamento esperado por regime
- **Alta com rodízio entre moedas:** melhor cenário.
- **"Temporada do BTC"** (as outras moedas perdendo para o BTC mês após mês, como boa parte de 2023–2026): risco principal; a saída por quebra da relação e o tempo máximo limitam a perda.
- **Queda geral:** o filtro do BTC impede compras novas.

## Modos de falha
- Queda estrutural contra o BTC (moeda perdendo relevância): z continua caindo; sai pela quebra ou pela proteção.
- **Poucos sinais:** se houver menos de 30 operações no período, a amostra é pequena demais para concluir.
- Período em que quase todas as moedas perderam para o BTC: a hipótese pode simplesmente não valer nesse período.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o resultado médio por operação for ≤ 0 ou o Sharpe não superar o do melhor benchmark;
- o custo passar de 30% do resultado antes dos custos;
- o PBO passar de 25% ou a probabilidade do Deflated Sharpe ficar abaixo de 90% (ROADMAP F6.x.2);
- houver menos de 30 operações no período;
- a maior queda passar de 15% (limite de médio + curto).

## Histórico
- 2026-12-16: versão 1 escrita, antes de qualquer teste.
- 2026-12-16: aprovada (autorização do Fellipe às 09:52 para seguir com o recomendado até as 22h).
- 2026-12-16: código escrito com as regras acima (nada mudou). Detalhes de implementação, decididos antes de qualquer teste com dados reais: a média e o desvio de ln r usam os 60 dias incluindo hoje, desvio amostral; a saída de proteção, o tempo máximo e a saída do universo são conferidos no fechamento da moeda, sem esperar o BTC; tudo o que usa a relação com o BTC (z, compra, saída na média e na quebra) espera o fechamento do BTC do mesmo dia; se o BTC não tiver vela num dia, esse dia não entra na média da relação. Não compra se z já estiver em −4 ou abaixo (seria saída por quebra no dia seguinte). Depois de uma saída, a moeda só pode ser comprada de novo a partir do fechamento seguinte. O "ATR(14)" é a média simples das 14 últimas amplitudes verdadeiras.
- 2026-12-16: primeira rodada com dados reais, no PC do Fellipe (versão 61e579d, 2023-01 a 2026-11). 4.000 → 4.274,85 USDT (1,7% ao ano), Sharpe 0,64, queda máxima 3,4%, 132 operações, acerto 49%, média +2,13% por operação, custos 4,9%. Benchmarks: comprar e segurar BTC Sharpe 0,93; M4 no mesmo universo 0,99. Validação (27 variações): Deflated Sharpe 54,1%, PBO 61%, walk-forward 0,68 contra 0,45 da versão configurada. **Pelos critérios de abandono, a versão 1 não passa** (Sharpe abaixo do melhor benchmark, Deflated Sharpe abaixo de 90%, PBO acima de 25%).
- Lucro por ano de compra: 2023 +175, 2024 +216, 2025 −68, 2026 −49. Por motivo de saída: voltou à média +598; proteção −366. As variações com −2,5 desvios foram melhores, mas com PBO de 61% trocar para elas seria escolher pela sorte: não haverá versão 2 ajustando números.
