# DECISIONS_LOG.md — respostas às perguntas bloqueantes (Fase 0)

Registro das decisões do Fellipe. Data: 2026-12-08.

| # | Tema | Decisão | Consequência no projeto |
|---|---|---|---|
| 1 | Conta e moeda de caixa | Conta Binance verificada, **já com posições spot em diversos ativos**. Moeda de caixa/cotação: **USDT** (decidido em 2026-12-08). | O sistema precisa isolar o capital alocado das posições pessoais já existentes (subconta dedicada ou contabilidade por "capital alocado" com reconciliação que ignora saldos não alocados). Operar pares em USDT; caixa em USDT com monitor de depeg (Fase 5, F5.04) e alerta prioritário. Relatórios em BRL com conversão point-in-time. |
| 2 | Escopo do drawdown | **Aprovado:** os 15% de drawdown total valem para médio + curto; o sleeve longo tem limite próprio e não é zerado pelo kill switch global. | Atualizar `configs/risk.yaml` e o RiskEngine: `max_total_drawdown` com escopo `[medium, short]`; novo `long.max_drawdown_alert` (só alerta/pausa de novos aportes). |
| 3 | Isenção de R$ 35 mil/mês | **Não é limite operacional por ora.** O sistema deve **avisar** quando as vendas do mês se aproximarem do teto. | Monitor `monthly_sales_brl` com alertas (ex.: 70% e 90% de R$ 35 mil) no Telegram e no relatório diário. Sem bloqueio. |
| 4 | Onde fica o sleeve longo | **Na Binance.** | Risco de contraparte concentrado: limite por exchange, monitor de saúde da Binance com prioridade máxima e saque de lucros periódico continuam valendo. |
| 5 | Repositório | GitHub conectado; criação de repositório privado `crypto-intel` autorizada. | Criação na Fase 0b, após aprovação das ADRs e do ROADMAP. |
| 6 | Perfil de programação | **Iniciante** (era avançado). | Processo de trabalho muda: explicações de conceitos de código, "Como verificar" com comandos prontos em cada entrega, `docs/GUIA_INICIANTE.md`. ADR-0002 revisada e mantida. |
| 7 | Separar o dinheiro do robô (F0.23) | **Criar uma subconta Binance** (respondido no painel, 2026-12-08). | A subconta só é necessária na Fase 4 (paper com conta real) e na Fase 7 (live). Até lá nada muda. |
| 8 | Pasta antiga `raw/binance_vision/spot/klines` | **Manter por enquanto** (painel, 2026-12-08). | Nada é apagado. |
| 9 | Lista de ativos da entrega 3 | **Pode baixar direto**, sem revisão prévia (painel, 2026-12-08). | Universo construído e apresentado depois, com evidência. |
| 10 | Fechar a Fase 0 com pendências? | **Não.** A Fase 0 fica aberta até F0.21 (contador) e F0.23 (subconta) estarem concluídas (painel, 2026-12-08). Fechada em 2026-12-15 (#15 e #16). | A Fase 1 continua normalmente. |
| 11 | Limite de spread do universo | **Manter 10 bps** (cartão, 2026-12-08), mesmo tirando PEPE (~28 bps) e ENA (~11 bps). | `max_spread_bps: 10` em `configs/universe.yaml`; universo ao vivo de 2026-12 fica com 11 moedas. |
| 12 | Fechar a Fase 1 com 4 tarefas pendentes? | **Sim, fechar e seguir para a Fase 2** (cartão, 2026-12-08). | F1.12 (gravação 72 h), F1.13 (rotinas automáticas), F1.14 (disco real vs. previsto) e F1.09 (CCXT) ficam para antes do paper trading (Fase 4). |
| 13 | Máximo de uma subcarteira num único ativo | **20% em qualquer ativo** (cartão, 2026-12-08), inclusive BTC e ETH. | `maximo_por_ativo_na_subcarteira: 0.20` em `configs/base.yaml`; usado pelo dimensionamento e pelo controle de risco (que reduz a quantidade até o teto). `ci backtest size --max-asset` só simula outro valor. |
| 14 | Limites novos do motor de risco completo (F4.01) | **Aprovado como proposto** (cartão, 2026-12-14). Dedo gordo: ordem acima de 25% da subcarteira é recusada; preço a mais de 2% do meio do livro, recusado; no máximo 10 ordens por minuto; só o DCA (L2) pode comprar abaixo do preço médio; estratégia pode usar até 100% da subcarteira; estratégia que cair 10% desde o pico pausa até revisão; 5 perdas seguidas pausam 24 h; USDT fora de 1 dólar em mais de 2% bloqueia risco novo. | Seção `risco:` de `configs/base.yaml`, usada pelo motor de risco (F4.01). |
| 15 | Validação fiscal com contador (F0.21) | **Fechado** (painel, 2026-12-15). Binance Brasil no regime nacional desde 29/10/2026, isenção de R$ 35 mil/mês; o teto soma robô e pessoal; sem compensar prejuízo entre meses; DeCripto pela exchange; USDT e SPSAV pendente sem risco. **Contagem conservadora:** troca de cripto por USDT conta como venda, embora o contador diga que não (diverge da Cosit 214/2021). | `docs/COMPLIANCE.md` v1. O monitor de vendas do mês soma robô + pessoal e inclui trocas por USDT; continua só alerta. |
| 16 | Isolar o capital do robô (F0.23) | **Vai para o portão da Fase 8** (2026-12-15): a Binance Brasil não oferece subconta. Antes do dinheiro real: chave só para negociar, com saque desligado. | Não bloqueia testnet nem paper. A Fase 0 fecha. Substitui a #7. |

## Pendências abertas
- F0.23: no portão da Fase 8 (#16).
- F1.09, F1.12, F1.13, F1.14: antes do paper trading (Fase 4).
