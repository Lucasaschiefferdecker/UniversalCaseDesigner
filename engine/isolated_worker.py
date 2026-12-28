"""
Processo isolado da texturização/geração 3D. Recebe (tarefa, argumentos) em pickle pela entrada padrão e
devolve ("progresso", %, texto)... seguido de ("ok", resultado) ou ("erro", classe, mensagem, traceback).
"""

import faulthandler
import os
import pickle
import sys
import traceback


def _case_stl(args, progress):
    from engine import generate_case_stl
    return generate_case_stl(args[0], progress=progress)


def _test_render(args, progress):
    from texture_engine import test_model as tm
    kind, gray, settings, path = args
    return _plain(tm.render_test_model(kind, gray, settings, path, progress=progress))


def _test_preview(args, progress):
    from texture_engine import test_model as tm
    return _plain(tm.preview_test_model(*args))


def _image_preview(args, progress):
    import numpy as np
    from engine.case_builder import texture_geometry
    from texture_engine import engine_options
    from texture_engine import image_preview as ip
    positions, center, data, texture = args
    settings = engine_options.overlay(texture.settings)
    image = texture.final_image()
    outer, inner, lip = texture_geometry(data["case_parameters"], data["device"])
    corners = np.asarray(positions, dtype=np.float64) + np.asarray(center, dtype=np.float64)
    uv, info = ip.preview_uv(corners, outer, inner, lip, settings, (image.size[1], image.size[0]))
    gray = ip.preview_image(image, bool(settings.get("invert_relief", False)))
    return np.asarray(uv), np.asarray(gray), info


TASKS = {"case_stl": _case_stl, "test_render": _test_render, "test_preview": _test_preview,
         "image_preview": _image_preview}


def _plain(result):
    """Arrays mapeados em disco (memmap) viram arrays comuns antes de voltar ao programa."""
    import numpy as np
    return {k: np.asarray(v) if isinstance(v, np.memmap) else v for k, v in result.items()}


def main():
    stdin = sys.stdin.buffer
    # O canal da resposta é uma cópia do stdout; o stdout original passa a ir para o stderr, para que nenhum
    # print (nem de biblioteca nativa) suje o protocolo.
    channel = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    faulthandler.enable(file=sys.stderr, all_threads=True)

    def send(message):
        pickle.dump(message, channel, protocol=pickle.HIGHEST_PROTOCOL)
        channel.flush()

    mark = [None]

    def arm_stack_dump(text):
        """Pouco antes de o programa principal desistir, grava a pilha (funciona mesmo com o GIL preso)."""
        try:
            from engine.isolated import stall_limit
            faulthandler.dump_traceback_later(stall_limit(text) * 0.9, file=sys.stderr)
        except Exception:  # noqa: BLE001 - diagnóstico é um extra
            pass

    def progress(percent, text):
        if (int(percent), str(text)) != mark[0]:
            mark[0] = (int(percent), str(text))
            arm_stack_dump(str(text))
        try:
            send(("progresso", int(percent), str(text)))
        except Exception:  # noqa: BLE001 - progresso nunca derruba o cálculo
            pass

    def memory_low(_message):
        try:
            from texture_engine import memory as texture_memory
            texture_memory.set_force_disk(True)
        except Exception:  # noqa: BLE001
            pass

    try:
        from engine import resource_guard
        resource_guard.lower_process_priority()
        task, args = pickle.load(stdin)
        # 0_29_30: bibliotecas nativas carregadas já, na thread principal e antes de criar outras threads. Antes o
        # primeiro `from scipy import ndimage` acontecia no meio de "Estimando o tamanho da malha".
        progress(0, "Carregando bibliotecas")
        import numpy  # noqa: F401
        import scipy.ndimage  # noqa: F401
        import scipy.sparse.csgraph  # noqa: F401
        resource_guard.start_memory_watchdog(memory_low)
        send(("ok", TASKS[task](args, progress)))
    except BaseException as exc:  # noqa: BLE001 - o programa principal decide o que fazer
        faulthandler.cancel_dump_traceback_later()
        send(("erro", type(exc).__name__, "%s: %s" % (type(exc).__name__, exc), traceback.format_exc()))


if __name__ == "__main__":
    main()
