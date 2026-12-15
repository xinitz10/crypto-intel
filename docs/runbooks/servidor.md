# Runbook: servidor alugado (VPS) para o treino longo e o piloto (F8.01)

Versão 1, 2026-12-15. **Ainda não executado.** O servidor custa dinheiro todo mês. Só é contratado depois que uma estratégia passar na validação e você aprovar o custo em cartão (decisão #18). Este documento existe para que, nesse dia, tudo seja feito em uma tarde, sem improviso.

Uma VPS (servidor virtual privado) é um computador alugado num data center, ligado 24 horas, com internet e energia estáveis. Ela substitui o seu PC nas 4 a 8 semanas de treino antes do real e no piloto.

## Antes de pagar: o que conferir
1. **Preço e plano**: a sugestão da decisão #18 é Hetzner, cerca de € 6/mês, **a confirmar no site no dia**. Como base, 2 vCPU, 4 GB de memória e 40 GB de disco (o treino usa pouco; o histórico de velas cresce devagar).
2. **A Binance aceita o país do servidor.** Alguns países são bloqueados pela Binance (este ambiente de nuvem, por exemplo, recebe "restricted location" no mercado futuro). Antes de usar o servidor para valer, rodar uma leitura pública e `ci testnet check`. Se der bloqueio, cancelar no primeiro mês.
3. **Regras da sua conta Binance Brasil** para chave de API usada de um IP fora do Brasil: conferir na documentação e nos termos oficiais. Se não for permitido, escolher um servidor no Brasil.
4. Tudo isso volta para você como uma pergunta única, com o custo mensal e a recomendação.

## Montagem (quando aprovado)
| Passo | O que é feito | Como verificar |
|---|---|---|
| 1 | Ubuntu LTS; usuário sem poderes de administrador para o robô; entrar só com chave SSH (senha desligada) | `ssh` com senha é recusado |
| 2 | Firewall (ufw): tudo fechado na entrada; o SSH só pela VPN | varredura de portas de fora não acha nada aberto |
| 3 | Tailscale (VPN privada e gratuita para uso pessoal; conferir o plano no dia): painel e SSH só por ela, nunca abertos na internet (SPEC §15) | painel abre pelo Tailscale e não abre pelo IP público |
| 4 | Docker + `git clone` + `uv sync --frozen` + `make check` | 100% dos testes passando no servidor |
| 5 | `.env` criado por você no servidor (Telegram, chaves), com permissão só do usuário do robô. Nunca passa pelo chat nem pelo git | `ci telegram test` chega no seu Telegram |
| 6 | Postgres com senha só no `.env`; robô com `restart: unless-stopped` | reiniciar o servidor e ver o robô voltar sozinho |
| 7 | Backups: `pg_dump` diário + configs + `data/paper`, criptografados com restic para um destino fora do servidor | **restauração testada** num diretório vazio, com a contagem e as ordens iguais |
| 8 | Drill do botão de emergência no servidor (`docs/runbooks/kill_switch.md`) | 10 de 10 passos OK |
| 9 | Atualizações de segurança automáticas do Ubuntu; atualização do robô só com sua aprovação (como hoje) | `unattended-upgrades` ativo |
| 10 | Relógio sincronizado (NTP); o gatilho de relógio do botão de emergência já vigia a diferença para a Binance | `ci testnet relogio` abaixo de 1 segundo |

## Chave real da Binance (só no fim do treino no servidor)
- Criada **por você** no site da Binance: permissão só de leitura e negociação spot, **saque desligado**, lista de IPs com **só o IP do servidor**.
- O segredo vai direto para o `.env` do servidor. Eu nunca vejo, peço ou imprimo o segredo.
- Conferência manual das permissões, com prints seus, antes de qualquer ordem (F8.04).
- Chaves separadas por ambiente: testnet, piloto e real nunca se misturam (o cliente da testnet já recusa qualquer endereço que não seja o da testnet).

## Se o servidor for comprometido
1. Acione o botão de emergência (`/parar zerar <PIN>` no Telegram ou `ci kill acionar` no servidor) ou apague a chave no site da Binance. Sem permissão de saque, o pior caso fica limitado a ordens ruins, não a roubo direto.
2. Desligue o servidor no painel do provedor.
3. Crie uma chave nova só depois de remontar o servidor do zero pelo passo a passo acima.
