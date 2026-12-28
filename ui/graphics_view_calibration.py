"""
Mixin de calibração de escala do GraphicsView: fluxo de dois cliques
da ferramenta "Calibrar Escala" (marca dois pontos, pergunta a
medida real em mm e calcula px<->mm para a face atual).

Extraído de ui/graphics_view.py para reduzir o tamanho da classe
GraphicsView (God Object). Não é usado sozinho: é combinado com os
outros mixins na classe GraphicsView (ver ui/graphics_view.py).
"""

from PySide6.QtCore import Qt, QLineF

from PySide6.QtGui import QPen, QBrush, QColor

from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QMessageBox,
    QInputDialog
)


class CalibrationMixin:

    # ==================================================
    # CALIBRAÇÃO DE ESCALA (px -> mm), POR FACE
    # ==================================================
    # Fluxo: 1º clique marca o ponto A, 2º clique marca o ponto B
    # e dispara o diálogo pedindo a medida real (mm) entre eles.
    # A escala calculada é aplicada SOMENTE à face atualmente
    # aberta (cada face tem sua própria calibração) e NÃO passa
    # pelo Desfazer/Refazer: é uma configuração da face, não um
    # objeto da cena.

    def handle_calibration_click(self, pos):

        if self._calibration_point is None:

            # Primeiro clique: só marca o ponto e espera o segundo.
            self._calibration_point = pos

            self.add_calibration_marker(
                pos
            )

            return


        # Segundo clique: fecha o segmento e pede a medida real.

        point_a = self._calibration_point

        point_b = pos

        self.add_calibration_marker(
            point_b
        )

        self.add_calibration_line(
            point_a,
            point_b
        )

        pixel_distance = QLineF(
            point_a,
            point_b
        ).length()

        self.finish_calibration(
            pixel_distance
        )


    def add_calibration_marker(self, pos, size=8):

        marker = QGraphicsEllipseItem(
            -size / 2,
            -size / 2,
            size,
            size
        )

        marker.setPos(
            pos
        )

        marker.setBrush(
            QBrush(
                QColor(
                    255,
                    220,
                    0,
                    220
                )
            )
        )

        marker_pen = QPen(
            QColor(
                120,
                90,
                0
            ),
            1
        )

        # Cosmético: borda sempre com 1px na tela, independente
        # do zoom.
        marker_pen.setCosmetic(True)

        marker.setPen(
            marker_pen
        )

        marker.setZValue(
            200
        )

        # Tamanho fixo em pixels de tela, não importa o zoom da
        # view, para o marcador continuar visível e clicável em
        # qualquer nível de zoom.
        marker.setFlag(
            QGraphicsItem.ItemIgnoresTransformations
        )

        self.scene.addItem(
            marker
        )

        self._calibration_items.append(
            marker
        )


    def add_calibration_line(self, point_a, point_b):

        line = QGraphicsLineItem(
            QLineF(
                point_a,
                point_b
            )
        )

        line_pen = QPen(
            QColor(
                255,
                220,
                0,
                220
            ),
            2,
            Qt.DashLine
        )

        # Cosmético: espessura sempre igual na tela, independente
        # do zoom.
        line_pen.setCosmetic(True)

        line.setPen(
            line_pen
        )

        line.setZValue(
            199
        )

        self.scene.addItem(
            line
        )

        self._calibration_items.append(
            line
        )


    def finish_calibration(self, pixel_distance):

        if pixel_distance <= 0:

            QMessageBox.warning(
                self,
                "Calibração inválida",
                "Os dois pontos clicados são iguais.\nTente novamente."
            )

            self.clear_calibration_markers()

            return


        mm_real, ok = QInputDialog.getDouble(
            self,
            "Calibrar Escala",
            "Medida real entre os dois pontos clicados (mm):",
            0.0,
            0.0,
            100000.0,
            3
        )

        self.clear_calibration_markers()

        if not ok or mm_real <= 0:

            return


        scale = mm_real / pixel_distance

        face = self.project.get_current_face()

        # Aplicado diretamente ao projeto: config da face, não
        # passa pelo QUndoStack (undo_manager).
        self.project.set_scale(
            scale,
            face
        )

        self.scale_calibrated.emit(
            face,
            scale
        )

        # A guia do aparelho é desenhada em pixels a partir de mm
        # (mm_to_pixel), então precisa ser redesenhada sempre que
        # a escala px<->mm da face é recalibrada.
        self.update_device_guide()

        self.project_data_changed.emit()


    def clear_calibration_markers(self):

        for item in self._calibration_items:

            if item.scene() is not None:

                self.scene.removeItem(
                    item
                )

        self._calibration_items = []

        self._calibration_point = None
