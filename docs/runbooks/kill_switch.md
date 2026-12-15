# Runbook: botão de emergência (kill switch)

O botão de emergência para o robô na hora. Ele tem **níveis**, e cada nível faz tudo o que o anterior faz:

| Nível | Nome no comando | O que faz |
|---|---|---|
| 0 | (normal) | opera normalmente |
| 1 | `bloquear` | nenhuma ordem que **aumente** risco; vender/reduzir continua permitido |
| 2 | `cancelar` | também cancela todas as ordens abertas |
| 3 | `zerar` | também vende todas as posições da subcarteira de **curto prazo** |

Regras de segurança:

- **Só sobe sozinho.** Um acionamento nunca baixa o nível; um alarme não "desliga" outro.
- **Voltar ao normal é só manual, no computador** (`ci kill reset`), com seu nome e o motivo. O Telegram não consegue fazer reset, de propósito.
- **Fica salvo no disco** (`data/state/kill_switch.json`). Se o robô reiniciar, continua parado.
- **Falha fechada:** se o arquivo estiver estragado, ou sumir mas houver histórico, o robô sobe em `bloquear` até alguém conferir.
- **Tudo fica registrado** em `data/state/kill_switch_log.jsonl` (quem, quando, nível, motivo).
- Vender as posições do curto prazo passa pelo controle de risco e pelo registro de ordens como qualquer outra ordem (reduzir é sempre aprovado). O botão não "fura" o sistema.
- A queda total de 15% (médio + curto) aciona o nível `cancelar` automaticamente (`level_for_breach`). Os outros gatilhos automáticos (dado atrasado, erros repetidos, relógio etc.) são a tarefa F4.03.

## Comandos (no Ubuntu, dentro da pasta do projeto)

```bash
uv run ci kill status                                           # nível atual e últimos registros
uv run ci kill acionar --nivel bloquear --motivo "mercado estranho"
uv run ci kill acionar --nivel zerar --motivo "queda forte"
uv run ci kill reset --motivo "conferi, pode voltar" --quem Fellipe   # pede para digitar RESET
uv run ci kill drill                                            # ensaio completo (não toca a exchange)
```

## Telegram (quando o bot existir, F4.08)

Só o seu chat é atendido; qualquer outro chat não recebe nem resposta.

- `/status`: nível atual.
- `/parar <bloquear|cancelar|zerar> <PIN> [motivo]`: aciona.
- `/reset`: recusado; reset só no computador.

O PIN nunca fica guardado, só um código derivado dele (hash). Para criar:

```bash
uv run ci kill pin
```

Ele pede o PIN duas vezes (6 ou mais números; não aparece na tela) e imprime uma linha `CI_KILL_PIN_HASH=...` para colar no arquivo `.env`. Três PINs errados bloqueiam o comando por 15 minutos e geram alerta. Depois de usar o PIN no Telegram, apague a mensagem do histórico do chat.

## Gatilhos automáticos (F4.02b)

Com o robô ligado, o botão também é acionado sozinho. Os limites ficam em `configs/base.yaml`, na seção `kill_switch_automatico`.

| Gatilho | Quando dispara | Nível |
|---|---|---|
| Dados atrasados | um fluxo de dados fica mais de 180 s sem dado novo | 1 (bloquear ordens novas) |
| Erros da Binance | 5 chamadas seguidas falham (uma que dá certo zera a contagem) | 1 |
| Relógio errado | o relógio do PC fica mais de 1 s longe do relógio da Binance | 1 |
| Slippage anormal | uma ordem é executada mais de 1% pior que o preço da decisão (slippage é essa diferença entre o preço planejado e o executado) | 1 |
| Conferência não bate | as ordens e os saldos do robô não batem com os da Binance | 2 (também cancela as ordens abertas) |
| Limite de risco | o drawdown total passa do limite (drawdown é a queda desde o pico) | 2 |

Regras:
- Nenhum gatilho automático zera posições. Só uma pessoa pode pedir o nível 3.
- Um gatilho nunca baixa o nível. Voltar ao normal é sempre manual (`ci kill reset`).
- A cada subida de nível chega uma mensagem no Telegram com o motivo. Se o Telegram falhar, o robô para do mesmo jeito.
- Para conferir o relógio, rode `uv run ci testnet relogio`. O comando só mostra a diferença, não aciona nada.

## Drill (ensaio)

O drill usa as peças reais (botão, controle de risco, registro de ordens, corretora simulada e o tratador de comandos do Telegram) com posições inventadas, numa pasta separada. **Não mexe no botão de verdade nem na exchange.** Rode antes de ligar o paper e depois uma vez por mês.

### Drill de 2026-12-13 (registro)

Rodado no ambiente de desenvolvimento com `uv run ci kill drill`:

```
[OK    ] 1. Normal: compra nova aprovada pelo controle de risco
         aprovada=True; 2 ordens abertas no livro
[OK    ] 2. Telegram com PIN errado: recusado
         resposta: PIN errado.
[OK    ] 3. Telegram de outro chat: ignorado (sem resposta)
         nenhuma resposta enviada
[OK    ] 4. Telegram com PIN certo: nível 'cancelar'
         resposta: Feito: bloquear e cancelar ordens abertas. Apague esta mensagem com o PIN do histórico do chat.
[OK    ] 5. A mesma compra agora é vetada
         motivos: kill_switch
[OK    ] 6. Ordens abertas canceladas (corretora e registro de ordens)
         canceladas: 2; abertas agora: 0
[OK    ] 7. Computador, nível 'zerar': curto prazo vendido, médio prazo mantido
         BTC do curto prazo: 0.000; ETH do médio prazo: 0.2
[OK    ] 8. Reinício: o nível continua salvo no disco
         nível lido: bloquear, cancelar e zerar o curto prazo
[OK    ] 9. Arquivo de estado estragado: carrega como 'bloquear' (falha fechada)
         nível lido: bloquear ordens novas; motivo: estado ilegível: arquivo de estado ilegível (JSONDecodeError)
[OK    ] 10. Reset: recusado pelo Telegram; feito no computador, compra aprovada de novo
         Telegram: O reset só pode ser feito no computador: ci kill reset. | depois do reset: aprovada=True

DRILL APROVADO: 10 de 10 passos OK.
```

Registro do botão gerado pelo drill:
```
{"time": "2026-12-13T21:00:44.273808+00:00", "action": "trigger", "level": 2, "level_name": "CANCEL_OPEN", "previous_level": 0, "reason": "drill mensal", "source": "telegram"}
{"time": "2026-12-13T21:00:59.273808+00:00", "action": "trigger", "level": 3, "level_name": "FLATTEN_SHORT", "previous_level": 2, "reason": "drill: zerar curto prazo", "source": "cli"}
{"time": "2026-12-13T21:02:09.273808+00:00", "action": "reset", "level": 0, "level_name": "NORMAL", "previous_level": 3, "reason": "drill concluído", "source": "manual:drill"}
```

Alertas que iriam para o Telegram:

- [critico] Botão de emergência: bloquear e cancelar ordens abertas (drill mensal)
