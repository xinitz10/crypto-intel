# ADR-0002 — Engine de backtest e operação

- Status: **Aceita** (2026-12-08, aprovada por Fellipe)
- Data: 2026-12-08
- Recomendação: **Opção C — engine própria orientada a eventos**, com ponto de reavaliação do NautilusTrader no fim da Fase 2.

## 1. Contexto

A SPEC exige (§4, §5.2, §10.1):

1. Mesmo código de estratégia, portfólio e risco em backtest, paper e real.
2. Point-in-time por `available_time` (não só por timestamp do evento), com teste anti-vazamento.
3. Separação estrita: estratégia → sinal; portfólio → posição-alvo; risco → veto; execução → como negociar.
4. Sleeves por horizonte com capital, limites e P&L próprios, e netting só na execução.
5. Determinismo e reprodutibilidade (dados + config + commit + seed).
6. Custos realistas e simulação conservadora de execução.
7. Explicabilidade completa (cadeia sinal → ordem → fill).

Restrições do projeto: Binance spot, ≤ 15 ativos, barras de 5m a 1W, sem alavancagem, uma pessoa iniciante em programação e em mercado (perfil alterado em 2026-12-08), orçamento zero.

## 2. Opções

### A. NautilusTrader

Plataforma de trading com núcleo em Rust, API em Python, backtest e live com o mesmo código, adapter Binance (spot e futuros).

Fatos verificados em 2026-12-08:
- PyPI: 1.231.0 (02/08/2026), "4 - Beta", Python 3.12–3.14, LGPL-3.0, wheels Linux/macOS/Windows (Windows só com precisão padrão).
- Linha 2.0 em release candidate: rc8 (28/10), rc9 (10/11), rc10 (30/11/2026), cada uma com mudanças incompatíveis, inclusive na configuração do adapter Binance.
- A própria documentação diz que a API ainda pode quebrar entre versões e que o processo formal de depreciação só virá com a API estável v2.

| Prós | Contras |
|---|---|
| Paridade backtest/live real, já resolvida e testada por muitos usuários | Transição 1.x → 2.0 em curso: breaking changes a cada 2–3 semanas; adotar agora significa migrar logo depois |
| Simulação de execução madura (book L1/L2, latência, fills parciais) | O modelo de domínio é "estratégia envia ordens"; sinal → portfólio → risco → execução vira uma camada nossa por cima (Actors + Strategy executora) |
| Desempenho alto (irrelevante para 15 ativos em barras ≥ 5m) | Sleeves com contabilidade separada e netting não são nativos; seriam portfolios/contas virtuais nossos |
| Adapter Binance pronto, com reconciliação | `available_time` por registro (dados on-chain/macro com atraso de publicação, vintages) não é conceito nativo; teríamos de embutir nos timestamps |
| Comunidade ativa | Curva de aprendizado grande; depurar dentro de Rust/Cython é difícil; LGPL (aceitável para uso próprio) |

### B. Freqtrade

Bot de trading maduro, configurável, com backtest, dry-run, hyperopt e FreqAI. Última release vista: 2026.9 (29/09/2026). GPL-3.0.

| Prós | Contras |
|---|---|
| Muito maduro na Binance spot; dry-run e Telegram prontos | Um bot = uma estratégia = uma carteira; não modela três sleeves com risco e P&L separados nem meta-alocação |
| Começar a operar seria rápido | Backtest baseado em candles e vetorizado na geração de sinais; parte do realismo de execução e do point-in-time fica fora do nosso controle |
| Hyperopt e FreqAI integrados | Hyperopt incentiva exatamente o overfitting que a SPEC combate (sem contagem de trials, DSR, PBO, CPCV) |
| | Motor de risco limitado (protections, stoploss); veto central e kill switch em camadas exigiriam fork |
| | A estratégia dimensiona e decide entradas, o que viola a separação da SPEC |

### C. Engine própria orientada a eventos (recomendada)

Núcleo pequeno em Python: `EventLoop` com fila ordenada por `(available_time, priority, seq)`, ports & adapters (`Clock`, `MarketDataSource`, `Broker`), `SimBroker` conservador, OMS com máquina de estados persistida, adapter Binance via CCXT.

| Prós | Contras |
|---|---|
| Modela a SPEC diretamente: sinais, sleeves, ledger em Decimal, veto de risco, `available_time`, audit log | Temos de escrever e manter o simulador de execução e o OMS (risco de bugs sutis) |
| Código simples de ler e depurar; você domina tudo o que roda com dinheiro | Mais lento que Rust; irrelevante aqui (estimativa: 5 anos × 15 ativos × barras 1h ≈ 660 mil eventos/ano; segundos a minutos em Python) |
| Sem dependência de uma API em transição | Sem a "sabedoria acumulada" de casos de borda da exchange: precisamos de fixtures reais e testes de propriedade |
| Determinismo e anti-vazamento testáveis por construção | Esforço inicial maior na Fase 2 (estimativa: 2–3 semanas a mais que adotar Nautilus) |

## 3. Por que C

1. **O valor do projeto está nas partes que nenhuma engine pronta entrega:** sleeves, `available_time`, veto de risco em camadas, explicabilidade, validação estatística. Em A teríamos de escrevê-las de qualquer forma, por cima de uma API instável.
2. **O que A faz melhor (microestrutura, L2, latência) é o que menos importa aqui:** a SPEC exclui HFT; a matemática de custos (ARCHITECTURE §2.1) empurra o curto prazo para barras de 1h–4h, onde um simulador por barra com fila conservadora é suficiente.
3. **Risco de manutenção:** adotar Nautilus agora (2.0 em RC, quebras a cada RC) significa migrar no meio da Fase 2 ou ficar preso na 1.x.
4. **B não atende a arquitetura** (sleeves, separação, risco central) sem um fork extenso.

## 4. Como mitigamos os contras de C

- `SimBroker` **pessimista por padrão**: fill na barra seguinte à decisão, limit só se o preço atravessar ≥ 1 tick, participação máxima de X% do volume da barra, slippage por tamanho calibrado com snapshots de book gravados, taxas pelo tier real.
- Testes de propriedade (Hypothesis) para OMS e ledger: invariantes de saldo, quantidade nunca negativa no spot, soma dos fills = quantidade executada, idempotência de `client_order_id`.
- Fixtures reais da Binance (respostas e eventos WS gravados), incluindo rejeições e fills parciais.
- Paper trading longo (Fase 4) comparando fills simulados com o book real; o implementation shortfall realimenta o modelo de custos.
- Engine pequena, com escopo fechado: nada de L2 tick-a-tick na v1.

## 5. Ponto de reavaliação

No fim da Fase 2, revisar esta ADR com dados:
- Se a v2 do NautilusTrader estiver estável (release final + 2 meses sem breaking changes no adapter Binance) **e** o nosso `SimBroker` exigir trabalho desproporcional, avaliar trocar o `Broker`/execução por Nautilus mantendo nosso domínio (sinais, portfólio, risco). A arquitetura de ports & adapters mantém essa porta aberta.
- Freqtrade continua útil só como **referência de comparação** (rodar a mesma regra simples e comparar resultados como teste de sanidade), não como dependência.

## 6. Consequências

- Fase 2 inclui construir `EventLoop`, `SimBroker`, `OMS` básico, `Ledger` e `CostModel` (ver ROADMAP).
- Contrato estável `Strategy.generate_signals(snapshot, ctx) -> list[Signal]` desde a Fase 2.
- Teste de paridade backtest × replay de paper obrigatório antes da Fase 4.

## 7. Fontes

- <https://pypi.org/project/nautilus-trader>
- <https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md>
- <https://github.com/freqtrade/freqtrade/releases>

## 8. Revisão após mudança de perfil (2026-12-08)

O perfil passou de programação avançada para **iniciante**. Reavaliamos a escolha:

- **Continua C.** NautilusTrader é *mais* difícil para quem começa: API grande, em transição para a 2.0, erros que surgem de dentro de Rust. Freqtrade é mais amigável, mas não atende a arquitetura (sleeves, risco central).
- **Novo risco:** com engine própria, você depende do agente para manter o código que mexe com dinheiro. Mitigações adicionais:
  - código da engine pequeno e comentado em inglês, com explicação em pt-BR em `docs/` para cada componente;
  - toda entrega traz **comandos prontos e relatórios** para você verificar o comportamento sem ler código;
  - testes de propriedade e cenários conhecidos (ex.: "comprar 0,01 BTC a 100 mil com taxa 0,1% deixa o saldo em X") escritos em linguagem que você consegue conferir;
  - nenhuma ida para dinheiro real sem o checklist da seção 13 da SPEC, que você executa seguindo um runbook passo a passo.

## 9. Revisão do fim da Fase 2 (F2.20, 2026-12-09)

Ponto de reavaliação previsto na seção 5. Decisão: **manter a Opção C** (aprovada por Fellipe em 2026-12-09).

### 9.1 Situação do NautilusTrader (verificado em 2026-12-09)
- PyPI: versão estável mais recente ainda é a 1.231.0 (02/08/2026), classificada como "4 - Beta".
- A linha 2.0 continua em release candidate: rc8 (28/10), rc9 (10/11) e rc10 (30/11/2026). Não há 2.0 final.
- As três últimas RCs trazem mudanças incompatíveis **no adapter Binance**: na rc10 um parâmetro de configuração mudou de nome e de unidade (`instrument_refresh_interval_secs` → `update_instruments_interval_mins`), e novos campos obrigatórios foram acrescentados; na rc9, mudanças no cliente REST (novo erro de limite de taxa); na rc8, mudanças nas assinaturas de spot.
- A condição da seção 5 ("release final + 2 meses sem breaking changes no adapter Binance") **não foi atingida**.

### 9.2 Esforço e qualidade da engine própria (dados do repositório)
| Peça | Linhas de código (sem brancos e comentários) | Testes dedicados |
|---|---|---|
| EventLoop | 119 | 7 |
| SimBroker | 174 | 7 |
| Ledger | 196 | 9 |
| OMS | 160 | 7 |
| CostModel | 97 | sim (unidade + calibração) |
| Executor de estratégias | 312 | via testes de integração |
| Benchmarks | 285 | via testes de integração |

- O núcleo (loop, simulador, razão contábil, ordens, custos) tem cerca de 750 linhas. O projeto inteiro tem 293 testes e cobertura de 94%.
- Entregas da Fase 2: 16, todas verificadas com dados reais no PC do Fellipe antes de juntar.

### 9.3 Defeitos encontrados no simulador e no executor durante a Fase 2
Todos achados pelas rodadas com dados reais ou pelos testes, e corrigidos antes de juntar:
1. Rebalanceamento comprava antes de o dinheiro das vendas entrar (benchmarks): corrigido esperando o fim das vendas.
2. Rebalanceamento extra no fechamento de 00:00 do dia 1º: corrigido usando o mês de abertura da vela.
3. Execução com stop móvel reajustava a posição a cada vela (C1), gerando taxas de 83% do resultado: corrigido com "tamanho só na entrada".
4. Cálculo do resultado por operação em R usava o stop de um pedido posterior: corrigido guardando o stop de cada ordem.
5. Coluna de compras da L2 mostrava o pedido, não o executado: corrigido usando as execuções reais.

Nenhum desses defeitos seria evitado só por trocar de engine: os itens 1, 3, 4 e 5 estão na camada que seria nossa em qualquer opção (portfólio, executor, relatórios). O item 2 é de calendário, também nosso. O SimBroker em si (preço de execução, taxas, filtros da corretora, execução na vela seguinte) não teve defeito encontrado; o teste anti-vazamento passou em todos os casos (demo, 3 benchmarks, M1, C1, L2).

### 9.4 Decisão proposta
- **Manter C.** Os critérios para trocar não foram atingidos: a 2.0 do Nautilus não é final e o adapter Binance ainda muda a cada RC; o nosso simulador não exigiu trabalho desproporcional.
- **Próximo ponto de reavaliação:** antes da Fase 4 (paper contínuo), comparando as execuções simuladas com as do paper (implementation shortfall). Se o desvio for grande e não corrigível no CostModel, reavaliar trocar só a camada de execução.

### 9.5 Conferência do portão da Fase 4 (2026-12-10)
- PyPI conferido em 2026-12-10: a estável ainda é a 1.231.0; a última da linha 2.0 continua sendo a rc10 (30/11/2026). Nada mudou desde a seção 9.1.
- O critério que sobrou na seção 9.4 (desvio entre execução simulada e execução do paper) **só pode ser medido com o paper rodando**. Por isso, esta ADR não bloqueia o início da Fase 4: a próxima revisão acontece **depois de 4 semanas de paper contínuo**, com o implementation shortfall medido por ativo e por estratégia.
- Gatilho para reabrir antes disso: o `SimBroker` errar o preço de execução do paper em mais de 2× o custo estimado pelo `CostModel`, de forma sistemática, por 2 semanas.

