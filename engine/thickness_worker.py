"""
Processo auxiliar da análise de espessura (engine/thickness_analysis.py).

Roda como `python -m engine.thickness_worker` e conversa com o programa por stdin/stdout (mensagens com
tamanho + pickle). Cada tarefa é um lote de segmentos já preparado (pontos, normais e só os triângulos
candidatos); a resposta traz a espessura e o ponto oposto de cada ponto. Existe para o cálculo usar TODOS os
núcleos de verdade: threads do Python brigam pelo GIL nas muitas contas pequenas, processos não.

Não importa Qt nem nada do programa além do numpy e do próprio módulo de análise.
"""

import os
import pickle
import struct
import sys


def _read_exact(stream, size):
    chunks = []
    while size:
        chunk = stream.read(size)
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def main():
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr                    # nenhum print acidental pode sujar o protocolo
    from engine import resource_guard
    resource_guard.lower_process_priority()    # prioridade abaixo do normal (Windows: já na criação)
    from engine.thickness_analysis import measure_batch

    while True:
        header = _read_exact(stdin, 8)
        if header is None:
            return                              # o programa fechou o pipe: acabou
        payload = _read_exact(stdin, struct.unpack("<Q", header)[0])
        if payload is None:
            return
        task = pickle.loads(payload)
        if task is None:
            return
        try:
            reply = ("ok", measure_batch(*task))
        except BaseException as exc:  # noqa: BLE001 - quem chamou decide (volta para threads)
            reply = ("erro", "%s: %s" % (type(exc).__name__, exc))
        data = pickle.dumps(reply, protocol=pickle.HIGHEST_PROTOCOL)
        stdout.write(struct.pack("<Q", len(data)) + data)
        stdout.flush()


if __name__ == "__main__":
    main()
