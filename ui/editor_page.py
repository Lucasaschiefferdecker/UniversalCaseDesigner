import os
import time
import json
import logging

from engine import disk_guard
from geometry.preview_export import forget_cached_stl
from PySide6.QtCore import QTimer, Signal, Qt

from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QFileDialog,
    QMessageBox,
    QMainWindow,
    QDockWidget
)

from project.project import Project
from project.save_manager import SaveManager
from project.save_library import SaveLibrary, SAVE_MODE_DEFAULT, project_file_name, unique_project_path
from app_paths import data_dir
from geometry.cad_export import build_cad_export

from ui.graphics_view import GraphicsView
from ui.property_panel import PropertyPanel
from ui.faces_panel import FacesPanel, FACE_LABELS
from ui.objects_panel import ObjectsPanel
from ui.shapes_panel import ShapesPanel
from ui.library_panel import LibraryPanel
from ui.device_dimensions_dialog import DeviceDimensionsDialog
from ui.export_3d_dialog import Export3DDialog
from ui.texture_window import TextureWindow
from ui.preview_3d import Preview3DOverlay
from ui import layout_manager


# Tempo (ms) que o Auto Save espera, sem novas alterações, antes
# de efetivamente gravar em disco. Evita gravações repetidas em
# excesso durante uma sequência rápida de alterações (ex.: arrastar
# um objeto ou um campo numérico), sem deixar de salvar logo depois
# que o usuário para de mexer.
logger = logging.getLogger("UniversalCaseDesigner")

AUTOSAVE_DEBOUNCE_MS = 800

# Versão do "esquema" de docks (quantos são, quais objectNames
# têm). QMainWindow.saveState()/restoreState() aceitam um número
# de versão: se o arquivo salvo tiver uma versão diferente da
# atual, o Qt recusa a restauração (retorna False) em vez de tentar
# aplicar um estado que não bate mais com os docks existentes.
# Sempre que um dock for adicionado/removido/renomeado, incrementar
# este número para invalidar layouts salvos por versões antigas do
# programa.
# v2: novo dock independente "Pré-visualização 3D" (dock_preview3d); layouts
# salvos na v1 não têm esse dock e são descartados (volta ao arranjo padrão).
DOCK_LAYOUT_VERSION = 2

from project.image_formats import dialog_filter as image_dialog_filter

class EditorPage(QWidget):

    # Emitido a cada mudança de status do Auto Save, para que a
    # janela principal possa mostrar um indicador discreto
    # ("Salvando automaticamente...", "✓ Auto Save: HH:MM:SS",
    # "⚠ Erro no salvamento automático").
    autosave_status_changed = Signal(str)

    # Emitido sempre que alguma informação exibida na barra de
    # status fixa do rodapé da janela pode ter mudado: projeto
    # carregado/trocado, face atual ou dimensões do aparelho. A
    # MainWindow escuta este sinal e relê os dados direto de
    # self.project para redesenhar a barra.
    status_changed = Signal()

    def __init__(self):

        super().__init__()

        # ==================================================
        # Projeto atual
        # ==================================================

        self.project = Project()

        # Janela "Texturizar" (criada na primeira abertura; ver open_texture_window).
        self.texture_window = None

        # ==================================================
        # Salvamento (arquivo principal / backup único / Auto Save)
        # ==================================================

        self.save_manager = SaveManager()

        # Pasta padrão de saves, projetos recentes e histórico
        # (project/save_library.py). Guardado em data/saves.
        self.save_library = SaveLibrary(data_dir("saves"))

        # True quando o projeto atualmente aberto veio de uma
        # recuperação de Auto Save (ainda não confirmada com um
        # "Salvar" manual).
        self.project_recovered = False

        # Configurações Globais (aplicadas por apply_app_settings).
        self.autosave_enabled = True

        self._autosave_timer = QTimer(self)

        self._autosave_timer.setSingleShot(True)

        self._autosave_timer.setInterval(
            AUTOSAVE_DEBOUNCE_MS
        )

        self._autosave_timer.timeout.connect(
            self._perform_autosave
        )

        # ==================================================
        # Layout principal
        # ==================================================
        # As abas (Projeto, Formas rápidas, Conjuntos salvos,
        # Propriedades) vivem dentro
        # de um QMainWindow "embutido" (self.dock_area), o que dá
        # acesso ao sistema de encaixe (dock) do Qt: o usuário pode
        # arrastar cada aba para redimensioná-la, movê-la para
        # outra borda da tela, empilhá-la em abas com outra, soltá-
        # la como janela flutuante, ou fechá-la (minimizar) e
        # reabri-la depois pelo menu "Visualizar".

        main_layout = QVBoxLayout(self)

        main_layout.setContentsMargins(
            5,
            5,
            5,
            5
        )

        self.dock_area = QMainWindow()

        # QMainWindow.saveState()/restoreState() também usa o
        # objectName da própria janela como parte da chave de
        # identificação do estado salvo.
        self.dock_area.setObjectName(
            "editor_dock_area"
        )

        # Sem essa flag o Qt trata o QMainWindow embutido como uma
        # janela de verdade (com moldura própria) só porque ele não
        # tem pai no momento da criação.
        self.dock_area.setWindowFlags(
            Qt.Widget
        )

        # Permite arrastar uma aba para dentro/perto de outra e
        # formar layouts aninhados (não só uma faixa por borda).
        self.dock_area.setDockNestingEnabled(True)

        main_layout.addWidget(
            self.dock_area
        )

        # ==================================================
        # Canvas (widget central, sempre visível)
        # ==================================================

        self.canvas = GraphicsView(self.project)

        self.dock_area.setCentralWidget(
            self.canvas
        )

        # ----------------------------------------------
        # Faces do aparelho / Objetos
        # ----------------------------------------------

        # O antigo painel "Projeto" foi dividido em dois painéis
        # independentes. Assim as faces e os objetos podem ser
        # movidos, redimensionados, fechados ou flutuados
        # separadamente.

        self.faces_panel = FacesPanel()

        self.faces_dock = self._create_dock(
            "Faces do aparelho",
            self.faces_panel,
            "dock_faces"
        )

        self.dock_area.addDockWidget(
            Qt.LeftDockWidgetArea,
            self.faces_dock
        )

        self.objects_panel = ObjectsPanel()

        self.objects_dock = self._create_dock(
            "Objetos",
            self.objects_panel,
            "dock_objects"
        )

        self.dock_area.splitDockWidget(
            self.faces_dock,
            self.objects_dock,
            Qt.Vertical
        )

        # ----------------------------------------------
        # Formas rápidas / Conjuntos salvos
        # ----------------------------------------------
        # Os dois painéis ficam visíveis simultaneamente no layout
        # padrão. Isso facilita o fluxo de trabalho: as formas
        # rápidas e os conjuntos salvos podem ser acessados sem
        # precisar alternar entre abas.

        self.shapes_panel = ShapesPanel()

        self.shapes_dock = self._create_dock(
            "Formas rápidas",
            self.shapes_panel,
            "dock_shapes"
        )

        # Mantém "Formas rápidas" abaixo dos painéis de Faces e
        # Objetos na coluna esquerda.
        self.dock_area.splitDockWidget(
            self.objects_dock,
            self.shapes_dock,
            Qt.Vertical
        )

        self.library_panel = LibraryPanel()

        self.library_dock = self._create_dock(
            "Conjuntos salvos",
            self.library_panel,
            "dock_library"
        )

        # Coloca "Conjuntos salvos" ao lado de "Formas rápidas",
        # horizontalmente. Assim ambos ficam visíveis ao mesmo
        # tempo no layout inicial.
        self.dock_area.splitDockWidget(
            self.shapes_dock,
            self.library_dock,
            Qt.Horizontal
        )

        # ----------------------------------------------
        # Propriedades
        # ----------------------------------------------

        self.properties = PropertyPanel()

        self.properties_dock = self._create_dock(
            "Propriedades",
            self.properties,
            "dock_properties"
        )

        self.dock_area.addDockWidget(
            Qt.RightDockWidgetArea,
            self.properties_dock
        )

        # ----------------------------------------------
        # Pré-visualização 3D (caixa móvel independente)
        # ----------------------------------------------
        # Dock próprio, igual às outras caixas (Faces, Objetos, Formas
        # rápidas, Conjuntos salvos, Propriedades): pode ser movido,
        # redimensionado, flutuado, empilhado ou fechado. Atualiza após a
        # espera configurada (padrão 5 s) sem mudanças; fechado/oculto não
        # consome processamento (ver Preview3DOverlay.attach_dock).

        self.preview3d = Preview3DOverlay(self.project)
        QApplication.instance().aboutToQuit.connect(self.preview3d.shutdown)

        self.preview3d_dock = self._create_dock(
            "Pré-visualização 3D",
            self.preview3d,
            "dock_preview3d"
        )

        # Layout padrão: logo abaixo de "Propriedades", na coluna da direita.
        self.dock_area.splitDockWidget(
            self.properties_dock,
            self.preview3d_dock,
            Qt.Vertical
        )

        self.preview3d.attach_dock(self.preview3d_dock)

        # Guarda o arranjo inicial das abas para permitir que o
        # usuário volte a ele depois de reorganizar tudo (menu
        # "Visualizar" > "Restaurar Layout Padrão").
        self._default_dock_state = self.dock_area.saveState(
            DOCK_LAYOUT_VERSION
        )

        # Se o usuário já salvou uma disposição de abas antes
        # (menu "Visualizar" > "Salvar Interface"), ela é aplicada
        # automaticamente aqui, substituindo o arranjo padrão
        # montado acima. Se nunca houve nada salvo (ou o arquivo
        # estiver corrompido), o arranjo padrão é mantido, sem
        # nenhum aviso ao usuário.
        self._auto_load_saved_layout()

        # ==================================================
        # Eventos Canvas
        # ==================================================

        self.canvas.object_selected.connect(
            self.properties.set_object
        )

        # Espelha a seleção do canvas na lista "Objetos" (destaca a
        # linha correspondente), complementando a direção oposta já
        # feita acima (clicar na lista seleciona no canvas — ver
        # objects_panel.object_selection_requested).
        self.canvas.object_selected.connect(
            self.objects_panel.highlight_objects
        )

        self.canvas.object_moved.connect(
            lambda obj:
            self.properties.refresh()
        )

        # Painel de propriedades precisa do canvas para empilhar
        # comandos de Desfazer/Refazer quando os campos são editados.
        self.properties.set_view(
            self.canvas
        )

        # ==================================================
        # Eventos Formas rápidas / Conjuntos salvos
        # ==================================================

        self.library_panel.library_set_requested.connect(
            self.canvas.insert_library_set
        )

        self.shapes_panel.basic_shape_requested.connect(
            self.canvas.insert_basic_shape
        )

        self.canvas.objects_changed.connect(
            self.refresh_objects_panel
        )

        self.canvas.library_changed.connect(
            self.library_panel.refresh_library
        )

        self.canvas.shapes_changed.connect(
            self.shapes_panel.refresh_shapes
        )

        # ==================================================
        # Eventos Projeto
        # ==================================================

        self.faces_panel.face_changed.connect(
            self.change_face
        )

        self.objects_panel.object_rename_requested.connect(
            self.canvas.rename_object
        )

        # Clicar num item da lista "Objetos" seleciona o mesmo
        # objeto no canvas (e, por consequência, no painel de
        # propriedades — GraphicsView.select_object() já dispara
        # object_selected, que alimenta self.properties.set_object).
        self.objects_panel.object_selection_requested.connect(
            self.canvas.select_object
        )

        # ==================================================
        # Eventos de Auto Save
        # ==================================================
        # Qualquer alteração real do projeto (criar/mover/redimen-
        # sionar/excluir objeto, editar propriedades, desfazer/
        # refazer, carregar imagem, alterar dimensões do aparelho)
        # deve disparar o Auto Save.

        self.canvas.undo_manager.changed.connect(
            self.mark_dirty
        )

        self.canvas.project_data_changed.connect(
            self.mark_dirty
        )

        # Dimensões do aparelho e outras edições de dados do
        # projeto também podem afetar o que a barra de status
        # mostra (ex.: "Tamanho").
        self.canvas.project_data_changed.connect(
            self.status_changed
        )

    # ==================================================
    # Abas (Docks) — criação e utilidades
    # ==================================================

    def _create_dock(self, titulo, widget, object_name):
        """
        Envolve `widget` em um QDockWidget configurado para poder
        ser movido, redimensionado, flutuado (arrastado para fora
        da janela) e fechado/reaberto pelo usuário.

        `object_name` é obrigatório e precisa ser único entre os
        docks: o QMainWindow.saveState()/restoreState() do Qt
        identifica cada aba pelo seu objectName(), não pelo título
        visível. Sem um nome de objeto único e estável, o Qt não
        consegue mapear com segurança o estado salvo de volta para
        o dock correto ao restaurar — o sintoma mais comum disso é
        justamente perder arranjos lado a lado (splits) ou abas
        empilhadas depois de salvar/reabrir a interface.
        """

        dock = QDockWidget(titulo, self)

        dock.setObjectName(
            object_name
        )

        # Título da caixa em NEGRITO na própria barra do dock (é o único lugar
        # onde o nome aparece: as abas não repetem o nome dentro do conteúdo).
        # A fonte em negrito é só do dock; o conteúdo mantém a fonte normal.
        title_font = dock.font()
        title_font.setBold(True)
        dock.setFont(title_font)

        widget.setFont(QApplication.font())

        dock.setWidget(widget)

        dock.setAllowedAreas(
            Qt.AllDockWidgetAreas
        )

        dock.setFeatures(
            QDockWidget.DockWidgetMovable
            | QDockWidget.DockWidgetFloatable
            | QDockWidget.DockWidgetClosable
        )

        return dock

    def restore_default_layout(self):
        """
        Restaura a posição, o tamanho e a visibilidade originais
        das abas (Projeto, Formas rápidas, Conjuntos salvos,
        Propriedades).
        """

        for dock in (
            self.faces_dock,
            self.objects_dock,
            self.shapes_dock,
            self.library_dock,
            self.properties_dock,
            self.preview3d_dock
        ):
            dock.setVisible(True)

        self.dock_area.restoreState(
            self._default_dock_state,
            DOCK_LAYOUT_VERSION
        )

    def _auto_load_saved_layout(self):
        """
        Chamado uma única vez, na criação do editor: aplica a
        disposição de abas salva em disco (pasta "data", ao lado
        do programa), se houver alguma. Não faz nada (e não avisa
        o usuário) quando não existe nenhum layout salvo ainda.

        Se o arquivo salvo não puder ser aplicado (versão diferente
        do esquema atual de docks, ou arquivo corrompido),
        restoreState() retorna False e não altera nada: o arranjo
        padrão montado logo acima continua valendo, sem incomodar o
        usuário com um aviso.
        """

        estado_salvo = layout_manager.load_interface_layout()

        if estado_salvo is None:
            return

        self.dock_area.restoreState(
            estado_salvo,
            DOCK_LAYOUT_VERSION
        )

    def save_interface_layout(self):
        """
        Salva em disco (pasta "data", ao lado do programa) a
        posição, o tamanho e a visibilidade atuais das abas, para
        que sejam usados automaticamente da próxima vez que o
        programa for aberto (e para poderem ser recarregados a
        qualquer momento pelo menu "Visualizar" > "Carregar
        Interface").
        """

        try:

            layout_manager.save_interface_layout(
                self.dock_area.saveState(
                    DOCK_LAYOUT_VERSION
                )
            )

        except OSError as erro:

            QMessageBox.warning(
                self,
                "Salvar Interface",
                "Não foi possível salvar a interface:\n"
                f"{erro}"
            )

            return

        QMessageBox.information(
            self,
            "Salvar Interface",
            "Interface salva. Ela será usada automaticamente na "
            "próxima vez que o programa for aberto."
        )

    def load_interface_layout(self):
        """
        Recarrega a última disposição de abas salva pelo usuário
        (menu "Visualizar" > "Salvar Interface"), descartando
        qualquer arranjo feito na sessão atual.
        """

        estado_salvo = layout_manager.load_interface_layout()

        if estado_salvo is None:

            QMessageBox.information(
                self,
                "Carregar Interface",
                "Ainda não há nenhuma interface salva."
            )

            return

        for dock in (
            self.faces_dock,
            self.objects_dock,
            self.shapes_dock,
            self.library_dock,
            self.properties_dock,
            self.preview3d_dock
        ):
            dock.setVisible(True)

        sucesso = self.dock_area.restoreState(
            estado_salvo,
            DOCK_LAYOUT_VERSION
        )

        if not sucesso:

            QMessageBox.warning(
                self,
                "Carregar Interface",
                "A interface salva não pôde ser aplicada (arquivo "
                "de versão incompatível ou corrompido). O layout "
                "atual foi mantido."
            )

    # ==================================================
    # Projeto
    # ==================================================

    def new_project(self):

        self.project = Project()
        logger.info("Projeto criado")

        self.project_recovered = False

        self.save_manager.start_new_project()
        forget_cached_stl()
        disk_guard.release_project_cache()      # o projeto anterior foi fechado

        self.faces_panel.set_project(
            self.project
        )

        self.objects_panel.update_objects(
            self.project.get_objects(
                self.project.get_current_face()
            )
        )

        self.canvas.set_project(
            self.project
        )

        self.canvas.load_face(
            self.project.get_current_face()
        )

        self.properties.set_object(
            None
        )

        self.preview3d.set_project(self.project)

        self._sync_texture_window()

        self.status_changed.emit()

    # ==================================================
    # Informações para a barra de status (rodapé da janela)
    # ==================================================

    def get_status_info(self):
        """
        Monta os textos exibidos na barra de status fixa da
        MainWindow: nome do projeto, tamanho (dimensões do
        aparelho) e face atual.
        """

        project = self.project

        nome = f"Projeto: {project.get_name()}"

        dims = project.get_device_dimensions()

        if any(dims.values()):

            tamanho = (
                "Tamanho: "
                f"{dims['largura_mm']:.1f} × "
                f"{dims['altura_mm']:.1f} × "
                f"{dims['espessura_mm']:.1f} mm"
            )

        else:

            tamanho = "Tamanho: não definido"

        face = project.get_current_face()

        face_label = f"Face: {FACE_LABELS.get(face, face)}"

        return nome, tamanho, face_label

    # ==================================================
    # Salvar projeto em disco
    # ==================================================

    def save_project(self):
        """
        Salva o projeto atual.

        Se o projeto já tem um arquivo principal (foi salvo antes,
        ou foi aberto de um arquivo existente), grava direto nele,
        SEM abrir o diálogo "Salvar como" novamente. Caso
        contrário, pede o nome/local do arquivo (equivalente a
        save_project_as()).

        Retorna True se o projeto foi salvo, False se o usuário
        cancelou ou se ocorreu um erro (nesse caso, um QMessageBox
        de erro é exibido).
        """

        if self.save_manager.has_main_file():

            return self._save_to_path(
                self.save_manager.get_main_file()
            )

        # Primeiro save: no modo "pasta padrão" grava direto lá,
        # sem abrir o diálogo; senão pergunta o local.
        if self.save_library.save_mode() == SAVE_MODE_DEFAULT:

            return self._save_to_path(
                self.save_library.unique_path_in_default_dir(
                    self.project.get_name(),
                    self.project.brand,
                    self.project.model
                )
            )

        return self.save_project_as()

    def project_file_name(self):
        """Nome do arquivo do projeto: "<projeto> - <marca> <modelo>.ucdproj" (não é editável na interface)."""

        return project_file_name(
            self.project.get_name(),
            self.project.brand,
            self.project.model
        )

    def _save_target_in_directory(self, directory):
        """
        Caminho final do arquivo dentro da pasta escolhida. O nome é sempre o do projeto. Se já existe um arquivo
        com esse nome que é o arquivo principal deste mesmo projeto, ele é regravado; qualquer outro arquivo
        existente é preservado (o novo ganha " (2)", " (3)"...).
        """

        candidate = os.path.join(
            directory,
            self.project_file_name()
        )

        current = self.save_manager.get_main_file()

        if current and os.path.normcase(os.path.abspath(current)) == os.path.normcase(os.path.abspath(candidate)):

            return candidate

        return unique_project_path(
            directory,
            self.project.get_name(),
            self.project.brand,
            self.project.model
        )

    def save_project_as(self):
        """
        "Salvar como": o usuário escolhe só a PASTA; o nome do arquivo é definido pelo programa
        ("projeto - marca modelo") e não pode ser editado aqui. Grava o projeto atual no arquivo e passa a
        memorizá-lo como o arquivo principal (próximos "Salvar" gravam direto nele).
        """

        current = self.save_manager.get_main_file()

        start_dir = (
            os.path.dirname(os.path.abspath(current))
            if current else self.save_library.default_save_dir()
        )

        directory = QFileDialog.getExistingDirectory(

            self,

            f"Escolha a pasta do projeto (arquivo: {self.project_file_name()})",

            start_dir

        )

        if not directory:

            return False

        return self._save_to_path(
            self._save_target_in_directory(directory)
        )

    def _save_to_path(self, filepath):
        """
        Executa o salvamento seguro (backup único + gravação
        atômica do arquivo principal + limpeza do Auto Save)
        através do SaveManager.
        """

        try:

            self.save_manager.save(
                self.project,
                filepath
            )

        except (OSError, ValueError) as erro:

            logger.exception("Falha ao salvar projeto em %s", filepath)
            QMessageBox.critical(
                self, "Erro ao salvar",
                "Não foi possível salvar o projeto. Verifique o local ou consulte o log."
            )

            self.autosave_status_changed.emit(
                "⚠ Erro ao salvar"
            )

            return False

        # Um salvamento manual bem-sucedido já grava tudo com
        # segurança no arquivo principal: cancela qualquer Auto
        # Save pendente (senão ele dispararia logo em seguida só
        # para regravar o mesmo conteúdo) e avisa na barra de
        # status que o salvamento foi manual, não automático.
        self._autosave_timer.stop()

        # Registra no histórico (lista de recentes na tela inicial).
        self.save_library.register_save(
            filepath,
            self.project.get_name(),
            self.project.brand,
            self.project.model
        )

        horario = time.strftime("%H:%M:%S")

        self.autosave_status_changed.emit(
            f"✓ Salvo: {horario}"
        )

        # O projeto foi salvo manualmente: não está mais em estado
        # "recuperado" (as alterações já estão seguras no arquivo
        # principal).
        self.project_recovered = False

        return True

    # ==================================================
    # Exportar a capinha 3D completa
    # ==================================================

    def open_export_3d_dialog(self):
        """
        Abre o diálogo "Exportar" (ui/export_3d_dialog.py): parâmetros
        da capinha (parede, folga, lábio, bevel...), validação do
        projeto e exportação em STL ou .json na pasta
        escolhida pelo usuário.
        """

        dialog = Export3DDialog(
            self.project, self,
            model_provider=self._provide_model_for_export,
            on_parameters_changed=self.preview3d.touch,
        )
        dialog.exec()

    def _provide_model_for_export(self, on_ready, on_failed, on_progress):
        """
        A exportação não cria a capinha 3D: ela pega o modelo pronto no 3D Viewer. Se ainda falta calcular a
        textura (ou o modelo), o viewer faz isso agora, mostrando o resultado nele mesmo.
        """

        if not self.preview3d_dock.isVisible():
            self.preview3d_dock.show()
        self.preview3d_dock.raise_()
        self.preview3d.ensure_model_for_export(on_ready, on_failed, on_progress)

    # ==================================================
    # Texturizar (TextureEngine)
    # ==================================================

    def open_texture_window(self):
        """
        Abre a janela "Texturizar": secundária, compacta e independente (não bloqueia o editor).
        Só existe uma; se já estiver aberta, apenas vem para a frente.
        """

        if self.texture_window is None:
            self.texture_window = TextureWindow(self.project, self.window())
            self.texture_window.texture_changed.connect(self._on_texture_changed)
            self.texture_window.apply_requested.connect(self.apply_texture_in_viewer)
        else:
            self.texture_window.set_project(self.project)

        self.texture_window.show()
        self.texture_window.raise_()
        self.texture_window.activateWindow()

    def close_texture_window(self):
        """Fecha a janela Texturizar (ex.: ao sair do editor para o menu principal)."""

        if self.texture_window is not None:
            self.texture_window.close()

    def _sync_texture_window(self):
        """Projeto trocado (novo, aberto, recuperado): a janela Texturizar passa a mostrar o novo."""

        if self.texture_window is not None:
            self.texture_window.set_project(self.project)

    # ==================================================
    # Abrir projeto do disco
    # ==================================================

    def open_project(self, filename=None):
        """
        Abre um diálogo de seleção de arquivo, carrega o projeto
        escolhido e atualiza todos os painéis do editor.

        Se 'filename' for informado (ex.: clique na lista de
        recentes), abre direto esse arquivo, sem diálogo.

        Retorna True se um projeto foi carregado com sucesso.
        """

        if not filename:

            filename, _ = QFileDialog.getOpenFileName(

                self,

                "Abrir Projeto",

                self.save_library.default_save_dir(),

                "Projeto Universal Case Designer (*.ucdproj);;Todos os arquivos (*)"

            )

        if not filename:

            return False

        try:

            project = Project.load_from_file(filename)

        except (OSError, ValueError) as erro:

            logger.exception("Falha ao carregar projeto: %s", filename)
            QMessageBox.critical(
                self, "Erro ao abrir projeto",
                "Não foi possível carregar o projeto. Verifique o arquivo ou consulte o log."
            )

            return False

        # Abrir outro projeto descarta qualquer Auto Save
        # pendente do projeto anterior: ele não corresponde mais
        # ao que está sendo editado agora.
        self.save_manager.start_new_project()
        forget_cached_stl()
        disk_guard.release_project_cache()      # o projeto anterior foi fechado

        self.save_manager.set_main_file(filename)

        self.project_recovered = False

        self._load_project(project)
        self.save_library.register_open(
            filename,
            project.get_name(),
            project.brand,
            project.model
        )
        logger.info("Projeto carregado: %s", filename)

        return True

    # ==================================================
    # Compartilhamento (Fase 5)
    # ==================================================

    def open_shared_project(self, project_data):
        """
        Abre no editor um projeto baixado da comunidade ('project_data' é o
        dict de ShareService.import_package()["project"], que já traz o
        vínculo "share" com a publicação de origem).

        O projeto não tem arquivo: entra como "não salvo" e o usuário escolhe
        onde guardá-lo no primeiro Salvar. Os dados vieram da rede, então
        qualquer falha ao reconstruí-los é tratada como arquivo inválido, sem
        derrubar o editor. Retorna True se abriu.
        """

        try:

            project = Project()

            project.load_from_dict(project_data)

        except (OSError, ValueError, KeyError, TypeError):

            logger.exception("Falha ao abrir projeto compartilhado")
            QMessageBox.critical(
                self, "Erro ao abrir projeto",
                "Não foi possível abrir este projeto da comunidade. "
                "Os dados estão inválidos ou são de uma versão incompatível."
            )

            return False

        self.save_manager.start_new_project()
        forget_cached_stl()
        disk_guard.release_project_cache()      # o projeto anterior foi fechado

        self.project_recovered = False

        project.mark_dirty()

        self._load_project(project)

        logger.info("Projeto compartilhado aberto: %s", project.get_name())

        return True

    def set_share_link(self, link):
        """
        Grava no projeto aberto o vínculo com a publicação feita agora e o
        marca como alterado (Auto Save e aviso de "não salvo" passam a valer).
        """

        self.project.set_share_link(link)

        self.mark_dirty()

    # ==================================================
    # Recuperação de Auto Save
    # ==================================================

    def load_recovered_project(self, project, main_filepath):
        """
        Carrega no editor um projeto recuperado do Auto Save.

        O projeto continua editável normalmente; ao clicar em
        "Salvar", o backup é criado e o arquivo principal (o mesmo
        de antes da falha, se já existia) é atualizado.
        """

        self.save_manager.set_main_file(main_filepath)

        self.project_recovered = True
        project.mark_dirty()

        self._load_project(project)

    def _load_project(self, project):
        """
        Troca o projeto atualmente aberto no editor (usado tanto
        por abrir um projeto do disco quanto por recuperar um
        Auto Save) e atualiza todos os painéis.
        """

        self.project = project

        self.faces_panel.set_project(
            self.project
        )

        self.objects_panel.update_objects(
            self.project.get_objects(
                self.project.get_current_face()
            )
        )

        self.canvas.set_project(
            self.project
        )

        self.canvas.load_face(
            self.project.get_current_face()
        )

        self.properties.set_object(
            None
        )

        self.preview3d.set_project(self.project)

        self._sync_texture_window()

        self.status_changed.emit()

    # ==================================================
    # Auto Save
    # ==================================================

    def mark_dirty(self, face=None):
        """
        Chamado sempre que uma alteração REAL acontece no projeto.

        'face' vem do sinal UndoManager.changed(face): como cada
        face tem sua própria pilha de Desfazer/Refazer, saber qual
        pilha disparou o sinal já diz exatamente qual face foi
        alterada (mover, redimensionar, renomear, adicionar/
        remover objeto, transformar imagem...). Repassamos isso
        para Project.mark_face_dirty(), que é o que permite ao
        SaveManager não precisar reprocessar as faces que não
        mudaram a cada Salvar/Auto Save (ver to_dict() em
        project/project.py).

        Quando não vem nenhuma face (sinais que não sabem/precisam
        informar, como carregar imagem), usamos a face atualmente
        aberta, que é sempre a única afetada nesses casos.

        Não salva imediatamente: reinicia um pequeno temporizador,
        para agrupar várias alterações rápidas (ex.: arrastar um
        objeto) em uma única gravação em disco.
        """

        if face is None:
            face = self.project.get_current_face()

        self.project.mark_face_dirty(face)
        self.project.mark_dirty()

        # Reinicia a espera da pré-visualização 3D.
        self.preview3d.touch()

        self._schedule_autosave()

    def _on_texture_changed(self):
        """
        A textura do projeto mudou (janela Texturizar). Marca o projeto como alterado e agenda o Auto Save.
        Não mexe nas imagens/objetos das faces nem reinicia a pré-visualização 3D: a textura só passa a
        valer na geometria nas próximas etapas.
        """

        self.project.mark_dirty()
        self._schedule_autosave()
        self.preview3d.notify_texture_changed()      # atualiza o botão "Calcular textura" e cancela cálculo obsoleto

    def apply_texture_in_viewer(self):
        """"Aplicar textura" (janela Texturizar): mostra o 3D Viewer e manda calcular o relevo lá."""

        if not self.preview3d_dock.isVisible():
            self.preview3d_dock.show()
        self.preview3d_dock.raise_()
        self.preview3d.apply_texture()

    def _schedule_autosave(self):
        """Parte final de mark_dirty(): respeita o Auto Save ligado/desligado e reinicia o temporizador."""

        if not self.autosave_enabled:

            # Salvamento automático desligado em Configurações
            # Globais: o projeto fica marcado como alterado e só o
            # "Salvar" manual grava.

            self.autosave_status_changed.emit(
                "Auto Save desligado"
            )

            return

        self.autosave_status_changed.emit(
            "Salvando automaticamente..."
        )

        self._autosave_timer.start()

    def apply_app_settings(self, settings):
        """
        Aplica as Configurações Globais (settings_manager.AppSettings) ao
        editor: Auto Save (ligado e espera), ímã (snap) do CAD e espera da
        pré-visualização 3D (renderização da capinha). Vale na
        hora, sem reabrir o projeto.
        """

        self.autosave_enabled = bool(settings.autosave_enabled)

        self._autosave_timer.setInterval(
            int(settings.autosave_delay_ms)
        )

        if not self.autosave_enabled:
            self._autosave_timer.stop()

        self.canvas.automation.settings = settings

        self.canvas.measurements.set_enabled(bool(settings.show_measurements))

        self.canvas._snap_enabled = bool(settings.snap_enabled)

        self.canvas._snap_threshold_px = float(settings.snap_threshold_px)

        # Espera da pré-visualização 3D antes de renderizar a capinha.
        self.preview3d.set_idle_seconds(settings.preview_delay_s)

        # Modo translúcido do visualizador 3D (fator = opacidade).
        self.preview3d.set_translucency(settings.preview_translucent, settings.preview_translucency,
                                        getattr(settings, "preview_keep_marks", True))
        # Estado inicial dos botões do visualizador (azul = ligado): translúcido e destaques (os dois começam desligados por padrão).
        self.preview3d.set_translucent_default(settings.preview_translucent_default_on)
        self.preview3d.set_marks_default(settings.preview_marks_default_on)

        # Iluminação do visualizador 3D: com sombras (padrão) ou simples; resolução do mapa de sombra.
        self.preview3d.set_render_settings(settings.viewer_shadows_enabled, settings.viewer_shadow_size)
        self.preview3d.set_texture_preview_auto(settings.texture_preview_auto)

        # Verificação periódica da espessura mínima da capa (só lê a malha final).
        self.preview3d.set_thickness_settings(
            settings.thickness_check_enabled, settings.thickness_check_interval_s,
            highlight_enabled=settings.thickness_highlight_enabled,
            min_override_mm=settings.thickness_min_mm,
            processes=settings.thickness_processes,
            fix_prepare=settings.thickness_fix_prepare_enabled,
            fix_cooldown_s=settings.thickness_fix_prepare_cooldown_s,
            system=settings.thickness_system,
            precise_spacing_mm=settings.thickness_precise_spacing_mm)

        # Detector de saliências para TPU (pontas e quinas agudas, em azul; só lê a malha final).
        self.preview3d.set_salience_settings(
            settings.salience_check_enabled, settings.thickness_check_interval_s,
            min_radius_mm=settings.salience_min_radius_mm,
            min_feature_mm=settings.salience_min_feature_mm,
            min_angle_deg=settings.salience_min_angle_deg,
            ignore_holes=settings.salience_ignore_holes,
            include_edges=settings.salience_include_edges)

        # Threads do motor Python 3D (pré-visualização e exportação STL).
        from engine.parallel import set_default_workers
        set_default_workers(settings.engine_threads)

        # GPU (0_28_36): cálculo do texturizador (vale na hora; o processo auxiliar herda pelo ambiente) e MSAA/vsync
        # do 3D (valem na próxima vez que um visualizador 3D for criado).
        from gpu_accel import render as gpu_render
        from gpu_accel.compute import gpu as gpu_compute
        gpu_render.configure(settings)
        gpu_compute.configure(settings.gpu_compute_enabled, settings.gpu_compute_device, settings.gpu_compute_min_points)

        # Memória da texturização (RAM x disco); o processo auxiliar herda pelo ambiente.
        from texture_engine import memory as texture_memory
        texture_memory.configure(use_disk=settings.texture_use_disk, ram_percent=settings.texture_ram_percent)

        # Opções técnicas da malha da texturização (globais; o subprocesso herda pelo ambiente).
        from texture_engine import engine_options as texture_engine_options
        texture_engine_options.configure(settings)

        # 0_29_10: "Calcular tempo para finalizar texturização 3D" (padrão DESLIGADO): sem ele, nenhuma estimativa de tempo.
        from ui import task_progress
        task_progress.configure(getattr(settings, "texture_calc_eta", False))

    def _perform_autosave(self):

        if not self.project.is_dirty:
            return

        try:
            timestamp = self.save_manager.autosave(self.project)
        except OSError:

            logger.exception("Falha no Auto Save")
            self.autosave_status_changed.emit(
                "⚠ Erro no salvamento automático"
            )

            return

        if timestamp is None:        # nada foi gravado (ex.: pausado por disco cheio)
            return

        horario = time.strftime("%H:%M:%S")

        self.autosave_status_changed.emit(
            f"✓ Auto Save: {horario}"
        )

    # ==================================================
    # Troca de face
    # ==================================================

    def change_face(
        self,
        face
    ):

        self.project.set_current_face(face)
        logger.info("Face alterada: %s", face)

        self.canvas.load_face(
            face
        )

        self.objects_panel.update_objects(
            self.project.get_objects(face)
        )

        self.properties.set_object(
            None
        )

        self.status_changed.emit()

    # ==================================================
    # Atualiza lista de objetos do painel de projeto
    # ==================================================

    def refresh_objects_panel(self):

        self.objects_panel.update_objects(
            self.project.get_objects(
                self.project.get_current_face()
            )
        )

    # ==================================================
    # Abrir imagem
    # ==================================================

    def open_image(self):

        filename, _ = QFileDialog.getOpenFileName(

            self,

            "Abrir imagem",

            "",

            image_dialog_filter()

        )

        if filename:

            self.canvas.load_image(
                filename
            )

    # ==================================================
    # Desfazer / Refazer
    # ==================================================
    # Delegam ao UndoManager do canvas, que mantém uma pilha de
    # Desfazer/Refazer ISOLADA para cada face (página da capinha):
    # desfazer/refazer atua sempre sobre o histórico da face
    # atualmente aberta.

    def undo(self):

        self.canvas.undo_manager.undo()

        # Atualiza o painel de propriedades com os valores desfeitos.
        self.canvas.sync_selection_after_history()

    def redo(self):

        self.canvas.undo_manager.redo()

        self.canvas.sync_selection_after_history()

    def can_undo(self):

        return self.canvas.undo_manager.can_undo()

    def can_redo(self):

        return self.canvas.undo_manager.can_redo()

    # ==================================================
    # Excluir objeto selecionado
    # ==================================================

    def delete_selected(self):

        self.canvas.delete_selected()

    # ==================================================
    # Dimensões do aparelho (casco)
    # ==================================================

    def open_device_dimensions_dialog(self):

        dialog = DeviceDimensionsDialog(
            self.project,
            self
        )

        dialog.dimensions_changed.connect(
            self.mark_dirty
        )

        # As dimensões podem ter mudado a guia visual da face
        # atual e o texto "Tamanho" da barra de status.
        dialog.dimensions_changed.connect(
            self.canvas.update_device_guide
        )

        dialog.dimensions_changed.connect(
            self.status_changed
        )

        dialog.exec()

    def apply_new_project_requirements(self, requirements):
        """
        Aplica os requisitos obrigatórios do novo projeto (marca, modelo e
        medidas; ver ui.new_project_dimensions_dialog) ao projeto recém-criado.
        """

        if requirements.get("project_name"):
            self.project.set_name(
                requirements["project_name"]
            )

        self.project.set_device_identity(
            requirements["brand"],
            requirements["model"]
        )

        self.apply_initial_device_dimensions(
            requirements["height_mm"],
            requirements["width_mm"],
            requirements["thickness_mm"],
            requirements["corner_radius_mm"]
        )

        # Objetos iniciais (câmera na tampa, botões da lateral direita).
        self.canvas.automation.populate_new_project()

        self.mark_dirty()

        self.status_changed.emit()

    def apply_initial_device_dimensions(
        self,
        height_mm,
        width_mm,
        thickness_mm,
        corner_radius_mm=0.0
    ):
        """
        Aplica as dimensões escolhidas no diálogo exibido
        automaticamente ao criar um novo projeto (ver
        ui.new_project_dimensions_dialog.NewProjectDimensionsDialog)
        e atualiza a guia visual do aparelho na face atual.
        """

        self.project.set_device_dimensions(
            height_mm,
            width_mm,
            thickness_mm,
            corner_radius_mm
        )

        self.canvas.update_device_guide()

        # A base/guide criada neste fluxo ainda não possui uma
        # imagem de referência para disparar o enquadramento que
        # normalmente ocorre em display_image_data(). Use o mesmo
        # mecanismo de enquadramento do GraphicsView (fitInView),
        # agora sobre a própria guia, para que o primeiro estado
        # visual seja centralizado e determinístico.
        if (
            self.canvas.image_item is None
            and self.canvas.device_guide_item is not None
        ):
            self.canvas.scene.setSceneRect(
                self.canvas.device_guide_item.sceneBoundingRect()
            )

            self.canvas.fitInView(
                self.canvas.device_guide_item,
                Qt.KeepAspectRatio
            )

        self.mark_dirty()

        self.status_changed.emit()