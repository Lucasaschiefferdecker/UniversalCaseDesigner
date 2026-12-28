"""
Visualizador 3D ISOLADO do teste de textura (janela Texturizar > aba Teste).

Usa o mesmo motor de desenho do 3D Viewer (GLMeshView: luz, sombra, girar com o mouse, zoom com a roda,
duplo clique reenquadra), mas é independente dele: tem a própria câmera, a própria malha e não mexe no projeto.
Botões: reenquadrar e tela cheia (Esc sai).
"""

import logging

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QStackedLayout, QToolButton, QVBoxLayout, QWidget

from engine import isolated
from ui.preview_3d import GLMeshView

logger = logging.getLogger("UniversalCaseDesigner")

PLACEHOLDER = "Clique em \"Renderizar teste\" (ou \"Prévia textura\") para ver o modelo aqui."
CREASE_DEG = 30.0         # suaviza a sombra dentro deste ângulo: o relevo parece relevo e não degraus de triângulos


class TestRenderWorker(QThread):
    """Gera o modelo de teste texturizado e a malha de visualização, fora da thread da interface."""

    progress = Signal(int, str)
    done = Signal(object, object)       # resultado (dict de render_test_model), PreviewMesh
    failed = Signal(str)

    def __init__(self, kind, gray, settings, path=None):
        super().__init__()
        self._kind = kind
        self._gray = gray
        self._settings = dict(settings)
        self._path = path
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            result = isolated.run_isolated(
                "test_render", (self._kind, self._gray, self._settings, self._path),
                progress=lambda percent, text: self.progress.emit(int(percent), str(text)),
                cancel_check=lambda: self._cancel)
            self.progress.emit(94, "Montando a visualização 3D")
            mesh = mesh_from_arrays(result["verts"], result["tris"])
            if self._cancel:
                self.failed.emit("cancelado")
                return
            self.done.emit(result, mesh)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(_failure_text(exc))


class TestPreviewWorker(QThread):
    """"Prévia textura": modelo de teste liso + imagem colada (sem calcular relevo), fora da thread da interface."""

    done = Signal(object, object)       # resultado (dict de preview_test_model), PreviewMesh
    failed = Signal(str)

    def __init__(self, kind, gray, settings, path=None):
        super().__init__()
        self._kind = kind
        self._gray = gray
        self._settings = dict(settings)
        self._path = path
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            result = isolated.run_isolated("test_preview", (self._kind, self._gray, self._settings, self._path),
                                           cancel_check=lambda: self._cancel)
            mesh = mesh_from_arrays(result["verts"], result["tris"])
            if self._cancel:
                self.failed.emit("cancelado")
                return
            self.done.emit(result, mesh)
        except Exception as exc:  # noqa: BLE001 - a thread nunca morre calada
            self.failed.emit(_failure_text(exc))


def _failure_text(exc):
    """Mensagem para a janela a partir de uma falha da tarefa isolada."""
    if isinstance(exc, isolated.WorkerCancelled) or getattr(exc, "kind", "") == "Cancelled":
        return "cancelado"
    if isinstance(exc, isolated.WorkerCrashed):
        return str(exc)
    if getattr(exc, "kind", "") == "TestModelError":
        return exc.message.split(": ", 1)[-1]
    if getattr(exc, "kind", "") == "MemoryError":
        return "Memória insuficiente: use uma qualidade menor ou um modelo mais simples.\n" + exc.message
    logger.error("Falha no teste de textura: %s", exc, exc_info=True)
    return "%s" % exc


def mesh_from_arrays(verts, tris):
    """PreviewMesh (geometry/preview_mesh.py) a partir de (verts, tris)."""
    import numpy as np
    from geometry.preview_mesh import build_preview_mesh
    verts = np.asarray(verts, dtype=np.float32)
    tris = np.asarray(tris, dtype=np.int64)
    # 0_29_5: vértice NaN/inf (ou índice fora da faixa) deixa o enquadramento da câmera inválido e o modelo some sem erro
    ok_v = np.isfinite(verts).all(axis=1)
    if not ok_v.all() or (len(tris) and int(tris.max()) >= len(verts)):
        keep = ok_v[np.clip(tris, 0, len(verts) - 1)].all(axis=1) & (tris < len(verts)).all(axis=1)
        tris = tris[keep]
        logger.warning("Teste de textura: %d triângulos inválidos descartados da visualização", int((~keep).sum()))
    if len(tris) == 0:
        raise ValueError("o modelo calculado não tem triângulos válidos para desenhar")
    soup = verts[tris]
    return build_preview_mesh(soup, crease_deg=CREASE_DEG)


class _FullscreenTestView(QDialog):
    """Tela cheia do teste: uma segunda vista da MESMA malha, com câmera própria."""

    def __init__(self, mesh, parent=None, preview=None):
        super().__init__(parent, Qt.Window)
        self.setWindowTitle("Teste de textura - tela cheia")
        self.setStyleSheet("QDialog { background:#1b1d23; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.view = GLMeshView(self)
        layout.addWidget(self.view, 1)
        hint = QLabel("Arraste para girar · roda do mouse = zoom · duplo clique = reenquadrar · Esc = sair", self)
        hint.setStyleSheet("color:#cfd3dc; background:#14161b; padding:3px 8px; font-size:10px;")
        layout.addWidget(hint)
        self.view.set_mesh(mesh)
        if preview is not None:
            self.view.set_texture_preview(*preview)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event):
        self.view.release_gpu()
        super().closeEvent(event)


class TextureTestViewer(QWidget):
    """Vista 3D do modelo de teste, com reenquadrar e tela cheia."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mesh = None
        self._preview = None          # (uv, imagem) da prévia da textura; None = malha mostrada sem imagem
        self._fullscreen = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self.status = QLabel("")
        self.status.setStyleSheet("font-size:11px;")
        self.status.setWordWrap(True)
        bar.addWidget(self.status, 1)
        self.fit_button = self._tool("⟲", "Reenquadrar o modelo (duplo clique no desenho também).", self.reset_view)
        self.full_button = self._tool("⛶", "Tela cheia (Esc sai). Dentro dela também dá para girar e dar zoom.",
                                      self.open_fullscreen)
        bar.addWidget(self.fit_button)
        bar.addWidget(self.full_button)
        layout.addLayout(bar)

        holder = QWidget(self)
        stack = QStackedLayout(holder)
        stack.setStackingMode(QStackedLayout.StackAll)
        stack.setContentsMargins(0, 0, 0, 0)
        self.view = GLMeshView(self)
        self.view.setMinimumHeight(260)
        self.view.gl_failed.connect(self._on_gl_failed)
        stack.addWidget(self.view)
        self.overlay = QLabel(PLACEHOLDER, holder)
        self.overlay.setWordWrap(True)
        self.overlay.setAlignment(Qt.AlignCenter)
        self.overlay.setStyleSheet("background:rgba(27,29,35,235); color:#cfd3dc; padding:12px; font-size:11px;")
        stack.addWidget(self.overlay)
        layout.addWidget(holder, 1)
        self.clear()

    @staticmethod
    def _tool(text, tip, slot):
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button.clicked.connect(lambda _checked=False: slot())
        return button

    # ---------------- API ----------------
    def set_preview(self, mesh, uv, image, seam=None):
        """Mostra o modelo LISO com a imagem da textura colada (a malha não tem relevo)."""
        self.set_mesh(mesh)
        if self.view.set_texture_preview(uv, image, seam):
            self._preview = (uv, image, seam)

    def set_mesh(self, mesh):
        self._mesh = mesh
        self._preview = None
        self.view.forget_camera()
        self.view.set_mesh(mesh)
        self.overlay.setStyleSheet("background:rgba(27,29,35,235); color:#cfd3dc; padding:12px; font-size:11px;")
        self.overlay.hide()
        self._update_buttons()

    def show_message(self, text):
        """Mensagem por cima do desenho (progresso, erro). O modelo anterior continua por baixo."""
        self.overlay.setText(text)
        self.overlay.show()

    def hide_message(self):
        if self._mesh is not None:
            self.overlay.hide()
        else:
            self.overlay.setText(PLACEHOLDER)

    def clear(self):
        """Volta ao estado vazio (outro projeto): esconde o modelo anterior."""
        self._mesh = None
        self._preview = None
        self.overlay.setText(PLACEHOLDER)
        self.overlay.setStyleSheet("background:#1b1d23; color:#cfd3dc; padding:12px; font-size:11px;")
        self.overlay.show()
        self._update_buttons()

    def has_mesh(self):
        return self._mesh is not None

    def reset_view(self):
        if self._mesh is None:
            return
        self.view.forget_camera()
        self.view.set_mesh(self._mesh)
        if self._preview is not None:
            self.view.set_texture_preview(*self._preview)

    def open_fullscreen(self):
        if self._mesh is None:
            return
        if self._fullscreen is not None:
            self._fullscreen.close()
            return
        dialog = _FullscreenTestView(self._mesh, self.window(), self._preview)
        dialog.setAttribute(Qt.WA_DeleteOnClose, True)
        dialog.destroyed.connect(self._fullscreen_closed)
        self._fullscreen = dialog
        dialog.showFullScreen()

    def _fullscreen_closed(self, *_args):
        self._fullscreen = None

    def release(self):
        """Fecha a tela cheia e libera a GPU (ao fechar a janela Texturizar)."""
        if self._fullscreen is not None:
            self._fullscreen.close()
        self.view.release_gpu()

    # ---------------- interno ----------------
    def _update_buttons(self):
        has = self._mesh is not None
        self.fit_button.setEnabled(has)
        self.full_button.setEnabled(has)

    def _on_gl_failed(self, message):
        self.show_message("Não foi possível desenhar o modelo em 3D neste computador.\n%s\n"
                          "O STL de teste ainda pode ser salvo." % message)
