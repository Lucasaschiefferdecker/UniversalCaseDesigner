# Pré-configuração com administrador (rede P2P e servidor)

O programa só pede administrador (UAC do Windows) **depois** de perguntar:

> Deseja permitir execução administrativa para pré-configuração do servidor e rede P2P?
> As seguintes alterações serão efetuadas para que a rede possa funcionar em sua máquina: ...

## O que é alterado (tudo listado na própria caixa)
1. **Firewall**: regra de entrada "Universal Case Designer - Rede P2P" (perfis Privado e Domínio) — `netsh advfirewall firewall add rule ...`
2. **Privacidade IPv6**: `netsh interface ipv6 set privacy state=disabled` (desliga endereços IPv6 temporários para o endereço ficar estável).
3. **Inicialização automática**: tarefa no Agendador de Tarefas ao fazer logon, **sem** privilégio elevado.

## Quando
* **Primeira vez** que a rede é ativada: pergunta -> UAC único (firewall + IPv6 no mesmo pedido).
* **A cada abertura do programa / ao desligar e religar a rede**: o estado é conferido sem administrador
  (`netsh interface ipv6 show privacy`). Só se o Windows tiver religado os endereços temporários o comando é repetido
  (com UAC; sem nova pergunta se você já aceitou). Quem recusou não é incomodado a cada abertura.
* Recusar o UAC só do comando IPv6 **não** impede a rede de ligar (fica um aviso no log com o comando).

## Servidor (`main_terminal.py`, Windows)
Ao iniciar, confere o estado e, se preciso, roda o comando (direto se já é administrador, senão pede o UAC).
Desligue com `"network": {"ipv6_privacy_off": false}`. Em caso de falha, o log mostra o comando para rodar manualmente.
Linux/macOS: nada é feito.

Código: `sharing/winsetup.py` (`IPV6_PRIVACY_TEXT`, `preconfig_changes`, `admin_preconfig_text`), `sharing/service.py`
(`pending_system_changes`, `prepare_system_integration`), `ui/p2p_flows.py` (caixa), `sharing/headless.py`.
