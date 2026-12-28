# Fase 21 — Piso de disponibilidade (redes pequenas)

Código: `sharing/neighborindex.py` (`is_scarce`), `sharing/tempdb.py`, `ui/tempdb_dialog.py`.
Testes: `tests/test_phase20.py` (`AvailabilityFloorTests`).

## O problema

A regra da Fase 20 (cópias na vizinhança + rendezvous) evita que todo nó guarde a mesma cópia. Em uma rede pequena
(ex.: 16 nós) isso pode deixar o arquivo em UM só nó: se ele sai, o arquivo some.

## A regra nova

Antes de aplicar a regra da vizinhança, o banco temporário olha **quantos nós online servem o arquivo agora**
(`seeds` da busca na rede, já calculado e autenticado pelos respondentes):

| Nós online com o arquivo | O que acontece |
|---|---|
| **menos** que `min_online_copies` (padrão **5**) | **baixa** (a regra da vizinhança é ignorada) |
| **5 ou mais** | vale a regra da Fase 20 (pode dispensar o download) |

- Contagem desconhecida ou inválida = tratada como escassa (na dúvida, baixa).
- `min_online_copies = 0` desliga o piso (só a regra da vizinhança decide). Máximo 50.
- Se `neighbor_replicas = 0` (regra da vizinhança desligada) o piso não muda nada: já baixa tudo.
- O piso **não** ignora cota de disco, arquivos bloqueados nem limite de tamanho; só pula a consulta à vizinhança
  (e a prova de posse, que economiza tráfego).
- O relatório do ciclo ganhou `scarce` (baixados por pouca disponibilidade) e aparece em "Última atualização".
- Interface: *Banco temporário → Mín. de nós online com o arquivo*.

## Limitações conhecidas

- A contagem vem da busca (janela de poucos segundos): numa rede grande ela pode subestimar, o que só faz baixar
  uma cópia a mais (lado seguro).
- Vários nós podem ver "só 3 online" ao mesmo tempo e baixar juntos, passando um pouco de 5. Os ciclos rodam em
  horários diferentes, então o excesso tende a ser pequeno.
- `seeds` é alegação dos respondentes: um nó mentiroso pode inflar a contagem e impedir downloads de um arquivo.
  O download continua conferido por hash, então o dano é só de disponibilidade.
