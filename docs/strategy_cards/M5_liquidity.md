# Strategy card — M5: tendência com dinheiro novo entrando e sem euforia

- **Sleeve:** médio prazo
- **Versão:** 1 (2026-12-16)
- **Situação:** ficha escrita, **antes de qualquer teste** (SPEC §10.2 item 1). Qualquer mudança de regra ou parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.
- **O que já sabemos antes do teste (para não esconder nada):** na conferência dos dados no PC vimos alguns valores soltos: o MVRV do BTC em 1º de janeiro de cada ano (2018 a 2026), o MVRV e os endereços de 15/12/2026, o total de stablecoins em 1º de janeiro de cada ano e a variação de 30 dias mais recente. Nenhum resultado de compra e venda com estes dados foi calculado. A M1 (tendência pura em BTC e ETH) já foi testada muitas vezes: Sharpe 1,33 em 2020–2026, mas PBO 80%.

## Hipótese
A tendência de alta do BTC e do ETH dura mais e falha menos quando **dinheiro novo está entrando** no mercado cripto (o total de stablecoins, o "dólar digital", está crescendo) e quando **os donos ainda não estão com lucro exagerado** (o MVRV não está no alto da sua faixa do último ano). Comprar só nessas condições e sair quando uma delas some deve ganhar mais por unidade de risco que a M1, que olha só o preço.

É uma M da SPEC §8 que usa as fontes novas da Fase 5 (F5.01b e F5.01c), pela regra do Fellipe de 16/12: ideia nova só com dado novo.

## Racional econômico
- **Stablecoins:** para comprar cripto, quase todo mundo passa por USDT ou USDC. Quando o total de stablecoins cresce, há mais dinheiro pronto para comprar; quando encolhe, dinheiro está saindo do mercado.
- **MVRV** = valor de mercado dividido pelo "valor realizado" (o preço médio que os donos atuais pagaram). Alto: muita gente com lucro grande, tentada a vender (euforia). Baixo: pouca pressão de venda.
- A tendência (preço acima da média) continua sendo o gatilho, como na M1; os dois dados novos só filtram.

## Dados
- Candles **diários** (1d) da Binance spot de BTC e ETH, `available_time` = fechamento + 2 s.
- **Stablecoins:** total em dólar das stablecoins de dólar (DefiLlama, `ci data stablecoins`), cada dia usado só **depois que terminou**. A fonte refaz o histórico às vezes; por isso o teste passado pode sair um pouco melhor que a vida real (registrado como risco).
- **MVRV** (`CapMVRVCur`, Coin Metrics, `ci data blockchain`) da própria moeda, usado só depois da hora em que a Coin Metrics terminou aquele dia (`available_time`). Licença CC BY-NC 4.0 (pesquisa; uso com dinheiro real depende de decisão do Fellipe).
- Valor velho demais (stablecoins com mais de 3 dias, MVRV com mais de 3 dias): conta como ausente, e não há compra nova (nunca chuta).
- **Período:** 2021-03 a 2026-11 (o MVRV só tem data de publicação confiável a partir de 03/2021). Os primeiros 365 dias de MVRV e 100 dias de preço servem só para aquecer; compras a partir de 2022-03.

## Regra (versão 1)
A cada fechamento diário (00:00 UTC), para BTC e para ETH, separadamente:
1. **Tendência:** o fechamento está acima da média de **50 dias**.
2. **Dinheiro entrando:** o total de stablecoins do último dia disponível é maior que o de **30 dias** antes.
3. **Sem euforia:** o MVRV mais recente da moeda está **abaixo do percentil 80** dos MVRV dos últimos 365 dias disponíveis.
4. Se 1 a 3 valem e não há posição: `LONG`, com saída de proteção = fechamento − **3 × ATR(14)**, que sobe junto com o preço (nunca desce).
5. **Saída** (`FLAT`), o que vier primeiro:
   - fechamento abaixo da saída de proteção;
   - fechamento abaixo da média de 50 dias;
   - dinheiro saindo: total de stablecoins menor que o de 30 dias antes;
   - euforia: MVRV acima do percentil **95** dos últimos 365 dias.
6. Dado ausente (item "Dados") só impede compras novas; quem está comprado sai pelas regras de preço do item 5.
7. Tamanho pelo risco por operação (**0,25%** da subcarteira, usando a saída de proteção) até o teto de **20% por moeda** (DECISIONS_LOG #13), depois do controle de risco. Nada disso muda limites de risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Média da tendência | 50 dias | 30–100 |
| Janela das stablecoins | 30 dias | 14–60 |
| Teto do MVRV para comprar | percentil 80 | 70–90 |
| Percentil de saída por euforia | 95 | 90–97 |
| Saída de proteção | 3 × ATR | 2–4× |

A validação vai usar 27 variações: média 30/50/100 dias × janela das stablecoins 14/30/60 dias × teto do MVRV percentil 70/80/90.

## Comparações (benchmarks)
- Comprar e segurar BTC; aportes mensais em BTC; **M1 no mesmo período e nas mesmas moedas** (a M5 só vale se melhorar a M1).

## Comportamento esperado por regime
- **Alta com dinheiro novo** (2023–2024): parecida com a M1, com menos saídas falsas.
- **Euforia** (fim de 2021, começo de 2024, fim de 2024): sai antes da M1 ou nem compra.
- **Queda longa** (2022): quase sempre em caixa (preço abaixo da média e stablecoins encolhendo).

## Modos de falha
- O filtro de stablecoins atrasa a entrada no começo de uma alta e corta parte do ganho.
- Euforia que continua: sair pelo MVRV alto perde o final de uma alta forte.
- **Poucos sinais:** só 2 moedas em ~4,7 anos de compras; se houver menos de 30 operações, a amostra é pequena demais para concluir.
- Histórico das stablecoins refeito pela fonte (ver "Dados"): o passado pode parecer melhor.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o resultado médio por operação for ≤ 0, ou o Sharpe não superar o da **M1** no mesmo período e moedas;
- o custo passar de 30% do resultado antes dos custos;
- o PBO passar de 25%, ou a probabilidade do Deflated Sharpe ficar abaixo de 90%, **contando as tentativas de todo o projeto** (regra de 16/12);
- houver menos de 30 operações no período;
- a maior queda passar de 15% (limite de médio + curto).

## Histórico
- 2026-12-16: versão 1 escrita, antes de qualquer teste.
- 2026-12-16: aprovada (autorização do Fellipe às 09:52 para seguir com o recomendado até as 22h) e código escrito com as regras acima (PR 88).
- 2026-12-16: primeira rodada com dados reais, no PC do Fellipe (versão 762cdf2, 2021-03 a 2026-11, sem buracos nos dados). 4.000 → 4.071,61 USDT (0,3% ao ano), Sharpe 0,30, queda máxima 2,1%, 97 operações, acerto 36%, média +1,03% por operação, custos 14,4%. Benchmarks: comprar e segurar BTC Sharpe 0,33; 50/50 BTC/ETH 0,38; **M1 nas mesmas moedas e período 0,92**. Validação (27 variações): Deflated Sharpe 47,9%, PBO 77%, walk-forward 0,11 contra 0,22 da versão configurada; a melhor das 27 variações teve Sharpe 0,47. Sem as 5 melhores operações, o resultado seria negativo (−51,87 USDT). **Pelos critérios de abandono, a versão 1 não passa** (Sharpe muito abaixo da M1, Deflated Sharpe abaixo de 90%, PBO acima de 25%). **Abandonada, sem versão 2**: nenhuma variação chegou perto da M1. Isso não prova que stablecoins e MVRV são inúteis, só que esta forma de usá-los não funcionou.
- Por motivo de saída: euforia (MVRV alto) 8 operações, todas com ganho, +98,96; proteção +90,89; dinheiro saindo +15,10; preço abaixo da média −133,35 (51 operações). As 8 saídas por euforia foram vistas depois do teste: curiosidade, não prova.
- Correção depois da rodada: o código não tinha a trava "compras a partir de 2022-03" da ficha e fez 17 compras antes disso (a fonte publicou o histórico antigo do MVRV de uma vez no começo de 2021, o que completou os 365 dias de aquecimento cedo). A trava foi incluída (PR 89). Com a data da ficha o resultado é ainda pior: 4.043,05 USDT, Sharpe 0,21, 80 operações; de 03/2022 em diante, Sharpe 0,23 da M5 contra 0,98 da M1. A reprovação não muda.
- Correção no teste de sorte (PR 89): as tentativas agora são **somadas** (as outras ideias do registro mais as 27 variações desta), em vez de usar o maior dos dois números. Com a soma, o Deflated Sharpe da M5 fica ainda mais baixo.
