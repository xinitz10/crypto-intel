# Strategy card — M4: tendência de alta com a multidão apostando na queda

- **Sleeve:** médio prazo
- **Versão:** 1 (2026-12-16)
- **Situação:** **reprovada** (2026-12-16): não passou na prova fora da amostra em 2020–2022 (regra congelada, critérios fixados antes). Encerrada; não vai para paper nem para dinheiro real.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1). Qualquer mudança de regra ou parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.
- **O que já sabemos antes do teste (para não esconder nada):** na conferência da C2 vimos uma contagem geral de quantas velas de 4 horas tinham funding ≤ 0. Nenhum resultado de compra e venda com esta regra foi calculado.

## Hipótese
Quando uma moeda está **em tendência de alta** e, mesmo assim, **a maioria das apostas alavancadas no mercado futuro é na queda** (funding negativo), a alta tende a continuar e até acelerar: quem apostou na queda perde dinheiro e é forçado a recomprar (o "short squeeze"). Comprar à vista nessa situação e sair quando a tendência quebra, ou quando a multidão vira otimista demais, deve ganhar mais por unidade de risco que segurar BTC.

É a M4 da SPEC §8: "swing por posicionamento (ex.: funding negativo em tendência de alta → potencial short squeeze)".

## Racional econômico
- **Funding** é a taxa que, a cada 8 horas, os apostadores do mercado futuro pagam uns aos outros. Funding negativo quer dizer que há mais gente apostando na queda do que na alta (quem aposta na queda paga).
- Em tendência de alta, apostar na queda custa caro: cada subida força parte desses apostadores a fechar a posição comprando, o que empurra o preço mais para cima.
- O funding é público e já está baixado para todas as 69 moedas do universo (feito para a C2), sempre usado só depois de publicado.
- Diferença para a C2: a C2 comprava **quedas** (contra a tendência) e quase nunca tinha sinal. A M4 compra **a favor da tendência**, numa situação mais comum.

## Dados
- Candles **diários** (1d) da Binance spot, `available_time` = fechamento + 2 s.
- **Funding** dos perpétuos USD-M (já guardado), cada valor usado só depois de publicado (`available_time`). O futuro entra só como **informação**; o projeto só compra à vista.
- Universo point-in-time mensal (as mesmas até 15 moedas por mês usadas na M2), só moedas com contrato perpétuo (hoje: todas as 69). Período: 2023-01 a 2026-11; os primeiros 100 dias são só aquecimento.
- Sem funding publicado nas últimas 9 horas: a moeda fica sem sinal de entrada (nunca chuta).

## Regra (versão 1)
A cada fechamento diário (00:00 UTC), para cada moeda do universo do mês:
1. **Regime do mercado:** o BTC fecha acima da sua média de **100 dias** (como na M2). Abaixo disso, nenhuma compra nova.
2. **Tendência da moeda:** o fechamento está acima da média de **50 dias**, e essa média está mais alta que há 10 dias.
3. **Multidão na queda:** a média dos fundings publicados nos últimos **3 dias** é **negativa**.
4. Se 1 a 3 valem e não há posição: `LONG`, com saída de proteção = fechamento − **3 × ATR(14)**, que sobe junto com o preço (nunca desce).
5. **Saída** (`FLAT`), o que vier primeiro:
   - fechamento abaixo da saída de proteção;
   - fechamento abaixo da média de 50 dias (tendência quebrou);
   - **multidão virou otimista demais:** média dos fundings dos últimos 3 dias acima de **+0,03% por 8 horas** (cerca de 3 vezes o normal);
   - moeda saiu do universo (vende no 1º fechamento do mês novo).
6. O regime do BTC só bloqueia compras novas; quem já está comprado sai pelas regras do item 5.
7. Tamanho pelo risco por operação (**0,25%** da subcarteira, usando a saída de proteção) até o teto de **20% por moeda** (DECISIONS_LOG #13), depois do controle de risco. Nada disso muda limites de risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Média da tendência | 50 dias | 30–100 |
| Janela do funding | 3 dias | 1–7 |
| Saída de proteção | 3 × ATR | 2–4× |
| Funding de saída (otimismo) | +0,03% | +0,02 a +0,05% |
| Média do regime (BTC) | 100 dias | 50–200 |

A validação vai usar 27 variações: média 30/50/100 dias × janela do funding 1/3/7 dias × proteção 2/3/4 ATR.

## Comparações (benchmarks)
- Comprar e segurar BTC; aportes mensais em BTC; cesta igual do universo; M1 no mesmo período.

## Comportamento esperado por regime
- **Alta com desconfiança** (2023, começo de 2024, recuperações depois de quedas fortes): melhor cenário.
- **Euforia** (funding muito positivo em quase tudo): quase nenhuma compra nova; as posições saem pelo funding alto.
- **Queda longa:** o filtro do BTC e a média de 50 dias deixam em caixa.

## Modos de falha
- Funding negativo pode ser **sinal certo** de quem sabe algo ruim (desbloqueio de tokens, notícia): a moeda cai e a saída de proteção leva a perda.
- **Poucos sinais:** se houver menos de 30 operações no período, a amostra é pequena demais para concluir.
- Mercado lateral: a tendência quebra e volta várias vezes; as taxas comem o ganho.
- Período curto (2023–2026), sem um mercado de queda longo completo.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o resultado médio por operação for ≤ 0 ou o Sharpe não superar o do melhor benchmark;
- o custo passar de 30% do resultado antes dos custos;
- o PBO passar de 25% ou a probabilidade do Deflated Sharpe ficar abaixo de 90% (ROADMAP F6.x.2);
- houver menos de 30 operações no período;
- a maior queda passar de 15% (limite de médio + curto).

## Histórico
- 2026-12-16: versão 1 escrita, antes de qualquer teste.
- 2026-12-16: aprovada pelo Fellipe. Código escrito com as regras acima (nada mudou). Detalhes de implementação, decididos antes de qualquer teste com dados reais: "média dos fundings dos últimos 3 dias" = média simples dos valores publicados nas 72 horas antes do fechamento; se o mais novo tiver mais de 9 horas, conta como ausente (sem compra; sem saída por otimismo, as outras saídas continuam valendo). A saída de proteção compara o fechamento com a proteção do dia anterior e só depois sobe. As compras de um dia esperam o fechamento do BTC daquele dia (o filtro de regime precisa dele); se o BTC não tiver vela naquele dia, ninguém compra nesse dia. O "ATR(14)" é a média simples das 14 últimas amplitudes verdadeiras (como na C1 e na C2). Depois de uma saída, a moeda pode ser comprada de novo a partir do fechamento seguinte, se as condições valerem. Uma moeda comprada que sai do universo é vendida no primeiro fechamento do mês novo.
- 2026-12-16: primeira rodada com dados reais, no PC do Fellipe (versão bef0872, 2023-01 a 2026-11, 69 moedas, todas com funding). 4.000 → 4.472,72 USDT (2,9% ao ano), Sharpe 0,99, queda máxima 3,6%, 110 operações (as mesmas 110 entradas de uma contagem independente feita antes de rodar), acerto 34,5%, resultado médio +5,18% por operação, custos 2,9% do resultado. Benchmarks: comprar e segurar BTC 38,1% ao ano, Sharpe 0,93, queda 52,8%; aportes mensais em BTC Sharpe 0,93; M1 Sharpe 0,95. Validação (27 variações): Deflated Sharpe 70,1% (precisa de 90% pela ficha; o comando usa 95%), PBO 16%, walk-forward 0,62 contra 0,57 da versão configurada; 25 das 27 variações terminaram com lucro.
- **Pelos critérios de abandono, a versão 1 não passa** (Deflated Sharpe abaixo de 90%). Os outros seis critérios passam, o Sharpe por pouco (0,99 contra 0,95). Pontos de atenção: as 5 melhores operações (SOL no fim de 2023 deu 233 USDT, metade do lucro) somam mais que todo o lucro; o lucro por ano de compra caiu (+327 em 2023, +120 em 2024, +44 em 2025, −18 em 2026).
- Decisão (opção recomendada, dentro da autorização do Fellipe de 16/12 00:37): **não aprovada, em observação**. Nada de versão 2 ajustando números depois de ver o resultado. A prova honesta é rodar a mesma regra, congelada, em preços que ainda não existiam no teste.
- 2026-12-16 (09:30 BRT): prova fora da amostra, com critérios registrados **antes** de ver o resultado: a mesma regra v1, congelada, em 2020-01 a 2022-12 (anos que nenhum teste da M4 tinha usado). Dados numa pasta à parte no PC do Fellipe; universo point-in-time refeito com a mesma configuração (só começando em 2019-07): 53 moedas, 49 com contrato perpétuo. O contrato foi achado pela pasta de funding, porque o open interest não cobre esse período. Conferência do método: o mesmo script repetiu exatamente o resultado de 2023–2026.
- Resultado 2020–2022: 4.000 → 4.037,38 USDT (+0,31% ao ano), Sharpe 0,30 contra 1,38 da M1 e 0,75 do BTC, 55 operações, média +0,52% por operação, custos 9%, queda 3,1%. Por ano de compra: 2020 +94, 2021 +45, 2022 −102. 2020–2026 juntos (27 variações): Deflated Sharpe 76,6% (precisa de 90%), PBO 22%. **Reprovada** (Sharpe abaixo do melhor benchmark em 2020–2022 e Deflated Sharpe abaixo de 90%). Uma rodada só, sem ajustes.
