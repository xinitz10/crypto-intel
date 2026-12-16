# Strategy card — C2: volta à média depois de uma limpeza de alavancagem

- **Sleeve:** curto prazo
- **Versão:** 1 (2026-12-16)
- **Situação:** **reprovada** na versão 1 (2026-12-16). Não vai para paper. Ficha aprovada pelo Fellipe antes do teste.
- **Escrito antes do primeiro teste** (SPEC §10.2 item 1). Qualquer mudança de regra ou parâmetro depois do teste vira versão 2 e conta como nova tentativa no registro de experimentos.

## Hipótese
Quedas rápidas que acontecem porque **apostas alavancadas foram liquidadas à força** (e não por uma notícia ruim de verdade) tendem a **devolver parte da queda** nos dias seguintes. Comprar depois que essa "limpeza" terminou, e sair quando o preço volta para a média recente, deve ganhar mais do que perde, depois dos custos.

## Racional econômico
- No mercado futuro, quem aposta com dinheiro emprestado é vendido à força quando o preço cai (liquidação). Essas vendas forçadas empurram o preço para baixo do que o mercado "acha justo".
- Dois sinais públicos mostram essa limpeza: o **open interest** (total de apostas abertas no futuro) cai rápido, e o **funding** (taxa que comprados e vendidos pagam um ao outro a cada 8 horas) fica negativo, ou seja, sobrou mais gente apostando na queda.
- Quando as vendas forçadas acabam, falta vendedor e o preço costuma voltar um pouco. É a C2 da SPEC §8: "reversão à média em extremos, condicionada ao posicionamento".

## Dados
- Candles de **4 horas** da Binance spot (`available_time` = fechamento + 2 s). 4 horas pelo mesmo motivo da C1: menos operações e custos menores.
- **Open interest** a cada 5 minutos e **funding** a cada 8 horas dos contratos perpétuos USD-M (data.binance.vision), cada valor só usado depois de publicado (`available_time`). Já são baixados por `ci data metrics` e `ci data funding`.
- O projeto só compra à vista (spot). O futuro entra só como **informação**, nunca como operação.
- Universo: as moedas do universo point-in-time do mês que têm contrato perpétuo (pelo nome exato ou pelo pacote de 1.000, como o 1000PEPE). Período: 2023-01 a 2026-11. Os primeiros 30 dias são só aquecimento.

## Regra (versão 1)
A cada fechamento de 4 horas, para cada moeda:
1. **Queda esticada:** o fechamento está **2,5 desvios-padrão** abaixo da média dos últimos 20 candles.
2. **Limpeza de alavancagem:** o open interest caiu **5% ou mais** nas últimas 24 horas.
3. **Funding:** o último funding publicado é **zero ou negativo**.
4. **A queda parou:** o candle fechou acima da abertura (o primeiro candle de alta).
5. Se 1 a 4 valem e não há posição: `LONG`, com saída de proteção = mínima do candle − **1 × ATR(14)**.
6. Sai (`FLAT`) no primeiro fechamento **acima da média de 20 candles** (voltou à média), ou abaixo da saída de proteção, ou depois de **12 candles** (48 horas), o que vier primeiro.
7. Tamanho pelo risco por operação (**0,25%** da subcarteira) até o teto de **20% por moeda**, depois do controle de risco. Nada disso muda limites de risco.

## Parâmetros e faixas para a análise de sensibilidade
| Parâmetro | Valor v1 | Faixa a testar depois |
|---|---|---|
| Quantos desvios abaixo da média | 2,5 | 2,0–3,0 |
| Queda do open interest em 24 h | 5% | 3–10% |
| Funding máximo | 0 | 0 a +0,01% |
| Saída de proteção | 1 × ATR | 0,5–2× |
| Tempo máximo | 12 candles | 6–24 |

## Comparações (benchmarks)
- Comprar e segurar BTC; cesta igual do universo; C1 no mesmo período.

## Comportamento esperado por regime
- **Alta com quedas bruscas de alavancagem** (correções rápidas no meio de 2024 e 2025): melhor cenário.
- **Queda longa e contínua:** sinais que falham (o preço continua caindo); a saída de proteção e o tempo máximo limitam o estrago.
- **Mercado calmo:** quase nenhum sinal.

## Modos de falha
- "Faca caindo": a limpeza continua depois do primeiro candle de alta.
- **Poucos sinais:** as quatro condições juntas são raras. Se houver menos de 100 operações no período, a amostra é pequena demais para concluir (critério do ROADMAP para o curto prazo).
- Dados do futuro com buracos: sem open interest ou funding publicado no momento, a moeda fica sem sinal (nunca chuta).
- Moedas pequenas têm spread maior; o custo pode comer o ganho de cada volta.

## Critérios de abandono (versão 1)
Abandonar ou reformular se, depois dos custos e fora da amostra:
- o resultado médio por operação for ≤ 0 ou o Sharpe não superar o do melhor benchmark;
- o custo passar de 30% do resultado antes dos custos;
- o PBO passar de 25% ou a probabilidade do Deflated Sharpe ficar abaixo de 90% (ROADMAP F6.x.2);
- houver menos de 100 operações no período;
- a maior queda passar de 15% (limite de médio + curto).

## Histórico
- 2026-12-16: versão 1 escrita, antes de qualquer teste.
- 2026-12-16: aprovada pelo Fellipe. Código escrito exatamente com as regras acima (nada mudou). Detalhes de implementação, decididos antes de qualquer teste com dados reais: o open interest usado é o número de contratos (não o valor em dólar, que cai junto com o preço e criaria quedas falsas); um valor de open interest com mais de 1 hora, ou um funding com mais de 9 horas, conta como ausente (sem sinal); a média e o desvio usam os 20 fechamentos incluindo o candle atual; o desvio é o amostral (divide por 19). Grade da validação (27 variações): 2,0/2,5/3,0 desvios × queda do open interest 3/5/10% × tempo máximo 6/12/24 candles.
- 2026-12-16: primeira rodada com dados reais, no PC do Fellipe (versão 1286cf9, 2023-01 a 2026-11, 69 moedas passaram pelo universo, todas com funding e open interest guardados; faltou dado do futuro em 0,1% das velas). 4.000 → 3.946,71 USDT (−0,3% ao ano), Sharpe −0,61, queda máxima 1,9%, **só 11 operações** (3 com ganho), resultado médio −0,10% por operação; deu prejuízo mesmo antes das taxas (4,60 USDT). Benchmarks: comprar e segurar BTC 38,2% ao ano, Sharpe 0,93; aportes mensais em BTC Sharpe 0,95; cesta igual do universo −8,8% ao ano; C1 0,6% ao ano. Validação (27 variações): Deflated Sharpe 0,0%, PBO 64%, walk-forward −0,17. **Pelos critérios de abandono, a versão 1 não passa** (resultado médio ≤ 0, Sharpe abaixo do melhor benchmark, Deflated Sharpe abaixo de 90%, PBO acima de 25%, menos de 100 operações).
- Por que tão poucas operações: das 2.317 velas com queda ≥ 2,5 desvios, só 56 fecharam em alta, e só 11 também tinham open interest −5% e funding ≤ 0. Mesmo as variações mais frouxas da grade (2,0 desvios, −3%) chegam a 106 operações e continuam perdendo (3.894 a 3.970 USDT). Não vale criar versão 2 só afrouxando os números.
