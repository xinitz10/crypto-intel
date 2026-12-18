# Caminho até o dinheiro real (Fase 8): o que falta e em que ordem

Versão 2, 2026-12-18 (versão 1: 2026-12-15). Só um roteiro: **nada aqui gasta dinheiro nem liga operação real.** Cada passo com custo, chave de corretora ou dinheiro de verdade pede a sua aprovação antes, em cartão, e fica registrado em `docs/DECISIONS_LOG.md`.

## A resposta curta
O sistema está perto de estar pronto para operar. O que ainda falta é uma **estratégia aprovada**. Até 18/12, 9 ideias foram testadas com preços antigos (M1, C1, L2, M2, C2, M4, M3, M5 e L1) e nenhuma passou em todos os critérios; T1 só serve para exercitar o sistema. O registro de pesquisa soma 94 tentativas, e cada ideia nova fica mais difícil de passar no teste de sorte (de propósito). Pelas regras da SPEC (§13), nenhuma delas pode ir para dinheiro real. Então o caminho tem duas trilhas, que andam juntas:

1. **Trilha do sistema:** terminar o treino de 14 dias, e depois montar a segurança e o servidor.
2. **Trilha das estratégias (Fase 6):** testar estratégias novas até uma passar nos critérios. Só a que passar faz as 4 a 8 semanas de treino que vêm antes do piloto.

O piloto real só começa quando as duas trilhas chegam ao fim **e** você aprova.

## Esteira (SPEC §13)
`pesquisa` → `backtest` (simulação com preços antigos) → `paper` (dinheiro de mentira, preços reais) → `piloto` (dinheiro real, 5% a 10% do capital, tamanhos mínimos) → `real` (sobe aos poucos: 25%, 50%, 100% do alocado).

## Portão "paper → piloto": a lista
| # | Exigência (SPEC §13 e §15) | Situação em 15/12 | Depende de você? |
|---|---|---|---|
| 1 | Estratégia aprovada no protocolo da §10.2 (PBO < 0,25, Deflated Sharpe ≥ 0,90, custos, crises) | ❌ nenhuma: M1, C1, L2, M2, C2, M4, M3, M5 e L1 reprovadas; T1 não é estratégia. Para o sleeve longo (só alertas), o ajuste mensal dos mesmos pesos é a referência simples que a L1 não superou | Não (Fase 6); a decisão de promover, sim |
| 2 | 4 a 8 semanas de paper com **essa** estratégia (curto prazo) ou N sinais (médio e longo) | ❌ começa depois do item 1 | A VPS para isso tem custo: sim (#18) |
| 3 | Resultados dentro das faixas esperadas | ✅ ferramenta pronta: monitor de desvio (F4.10) | Não |
| 4 | Zero falhas críticas | 🟡 o treino atual mede isso (dia 4 de 14 em 18/12, 0 falhas; termina em 29/12). Duas paradas do PC (15/12, 1 h; 17/12, 11,9 h), ambas com volta certa | Não |
| 5 | Conferência com a corretora 100% | 🟡 a conferência de hora em hora do treino está pronta; a conferência com a Binance real usa o `Reconciler` (F4.07), testado só na testnet | Não |
| 6 | Treino do botão de emergência (drill) aprovado | ✅ 10 de 10 passos (F4.02); refazer no servidor | Não |
| 7 | `docs/COMPLIANCE.md` revisado | ✅ v1 com o contador (F0.21) | Rever antes do piloto: sim |
| 8 | Chave da Binance só para negociar, **sem saque**, com lista de IPs permitidos | ❌ hoje só há a chave da testnet | **Sim**: você cria a chave; eu nunca vejo o segredo |
| 9 | Isolamento do capital (a Binance Brasil não tem subconta) | ❌ decisão #16: chave sem saque e controle do capital alocado no livro-caixa do robô | Sim (quanto alocar) |
| 10 | Segurança do servidor (F8.01): segredos, firewall, acesso só por VPN, backups com restauração testada | ❌ roteiro em `docs/runbooks/servidor.md` | VPS: sim (custo) |
| 11 | Monitoramento e alertas de saúde (F8.02) | 🟡 Telegram e resumo diário prontos; painéis ainda não | Não |
| 12 | Modo do piloto | Proposta: **semi-automático** (o robô prepara a ordem e você aprova no Telegram; sem resposta, a ordem expira) | Sim |
| 13 | Sua aprovação final, registrada | ❌ | **Sim** |
| 14 | Robô ligado sem interrupção (energia e internet) e aviso quando ele para | ❌ em 3 dias, duas quedas de luz; o aviso só vem no resumo das 21h05 | Sim: nobreak (custo) e conta gratuita de aviso (Healthchecks.io), cada um com seu cartão |
| 15 | Chaves guardadas com segurança no PC | ❌ há um arquivo de texto com chaves na pasta do projeto no Windows | **Sim**: mover para um gerenciador de senhas e apagar o arquivo (só você faz; o robô nunca lê esse arquivo) |

Legenda: ✅ pronto; 🟡 parcial; ❌ falta.

## Ordem sugerida (sem gastar nada até o passo 4)
1. **29/12:** fim do treino de 14 dias e relatório (`ci paper relatorio`). Se aprovado, a Fase 4 fecha.
2. **Fase 6:** estratégias novas, uma por vez, cada uma com o seu cartão (strategy card) escrito antes do teste. Isso pode levar semanas e pode não achar nada que passe. Nesse caso, o certo é **não** ir para o real.
3. **Enquanto isso:** reforçar o que não custa nada (backups locais, auditoria, conferência com a corretora rodando de hora em hora no modo de teste, aviso de robô parado, energia do PC sem suspensão). Pesquisa: no máximo 1 ou 2 hipóteses por vez, com motivo econômico forte e de preferência com dados novos (juros e dólar do FRED), nunca mais variações de regras só com preço.
4. **Quando uma estratégia passar:** pergunto sobre a VPS (custo mensal; a sugestão da decisão #18 era Hetzner, cerca de € 6/mês, **preço a confirmar no dia**). Com o sim, monto o servidor pelo runbook e começo as 4 a 8 semanas de treino lá.
5. **No fim do treino no servidor:** você cria a chave real (só negociar, sem saque, só o IP do servidor), revisamos a COMPLIANCE e o valor do piloto (5% a 10% do capital do sleeve) e você aprova em cartão.
6. **Piloto (1 a 3 meses):** semi-automático, tamanhos mínimos, rebaixamento automático para paper se sair das faixas, violar limite ou errar seguidamente.

## O que nunca muda
- Nada roda com dinheiro real por padrão: é preciso uma opção explícita, uma confirmação e chaves separadas por ambiente.
- Nenhuma IA envia ordens. O risco tem veto. Na dúvida, o sistema para (falha fechada).
- O robô nunca tem permissão de saque e nunca guarda chaves de carteira.
