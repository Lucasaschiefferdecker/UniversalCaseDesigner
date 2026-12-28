import time
import logging

from PySide6.QtCore import QTimer, Qt

from PySide6.QtWidgets import (
    QApplication,
    QVBoxLayout,
    QWidget,
    QDialog,
    QMainWindow,
    QStackedWidget,
    QLabel,
    QMessageBox,
    QToolButton
)

from PySide6.QtGui import QAction, QActionGroup, QKeySequence

from engine import disk_guard
from geometry.preview_export import forget_cached_stl
from ui.home_page import HomePage
from ui.editor_page import EditorPage
from ui.new_project_dimensions_dialog import NewProjectDimensionsDialog
from ui.save_history_dialog import SaveHistoryDialog
from ui.share_controller import ShareController
from ui.community_dialog import CommunityDialog
from ui.global_settings_dialog import GlobalSettingsDialog
from settings_manager import default_path as app_settings_path, load_app_settings
from ui.publish_dialog import PublishDialog
from ui.update_banner import UpdateBanner
from ui.update_manager import UpdateManager
from sharing.errors import ShareError


logger = logging.getLogger("UniversalCaseDesigner")

APP_TITLE = "Universal Case Designer"


class MainWindow(QMainWindow):

    def __init__(self, startup_update=None):

        super().__init__()

        # Atualização (ui/update_manager.py): `_updating` libera o fechamento da janela
        # quando a atualização já foi instalada e o programa só precisa sair.
        self._updating = False

        self.setWindowTitle(
            APP_TITLE
        )

        self.resize(
            1400,
            900
        )

        # =====================================
        # Barra de status fixa (rodapé da janela)
        # =====================================
        # Uma única linha, discreta e sempre visível, correndo a
        # largura inteira da janela: nome do projeto atual,
        # tamanho (dimensões do aparelho) e face selecionada à
        # esquerda; status do Auto Save à direita, destacado em
        # vermelho enquanto salva ou se houver erro.

        status_bar = self.statusBar()

        status_bar.setStyleSheet("""
            QStatusBar {
                font-size:11px;
                border-top: 1px solid palette(mid);
            }
            QStatusBar::item {
                border: none;
            }
        """)

        status_bar.setSizeGripEnabled(False)

        self.status_project_label = QLabel("")
        self.status_device_label = QLabel("")
        self.status_face_label = QLabel("")

        status_labels = (
            self.status_project_label,
            self.status_device_label,
            self.status_face_label,
        )

        for index, label in enumerate(status_labels):

            label.setStyleSheet("color:gray;")

            if index > 0:

                separator = QLabel("|")

                separator.setStyleSheet("color:palette(mid);")

                status_bar.addWidget(
                    separator
                )

            status_bar.addWidget(
                label
            )

        # Estado da rede da comunidade (Fase 5), discreto, na ponta direita.

        self.network_label = QLabel("")

        self.network_label.setStyleSheet("""
            color:gray;
            padding-right:12px;
        """)

        status_bar.addPermanentWidget(
            self.network_label
        )

        # Indicador de Auto Save, fixo na ponta direita da barra.

        self.autosave_indicator = QLabel("")

        self.autosave_indicator.setStyleSheet("""
            color:gray;
            padding-right:8px;
        """)

        status_bar.addPermanentWidget(
            self.autosave_indicator
        )

        # =====================================
        # Páginas do aplicativo
        # =====================================

        self.stack = QStackedWidget()

        # Faixa de alerta de atualização pendente (escondida por padrão) acima das páginas.

        self.update_banner = UpdateBanner()

        central = QWidget()

        central_layout = QVBoxLayout(central)

        central_layout.setContentsMargins(0, 0, 0, 0)

        central_layout.setSpacing(0)

        central_layout.addWidget(self.update_banner)

        central_layout.addWidget(self.stack, 1)

        self.setCentralWidget(
            central
        )

        self.home_page = HomePage()

        self.editor_page = EditorPage()

        # Configurações globais (geral + CAD): carregadas do disco e
        # aplicadas ao editor. A rede P2P guarda as dela à parte.

        self.app_settings = load_app_settings()

        self.editor_page.apply_app_settings(
            self.app_settings
        )

        # Engrenagem do editor: canto superior esquerdo da barra de
        # menus (o mesmo lugar da engrenagem da tela inicial).

        self.settings_button = QToolButton()

        self.settings_button.setText("Configurações")

        self.settings_button.setToolTip("Configurações Globais")

        self.settings_button.setAutoRaise(True)

        self.settings_button.setStyleSheet("QToolButton { padding:0 8px; }")

        self.settings_button.clicked.connect(
            self.show_global_settings
        )

        self.menuBar().setCornerWidget(
            self.settings_button,
            Qt.TopLeftCorner
        )

        self.settings_button.hide()

        self.stack.addWidget(
            self.home_page
        )

        self.stack.addWidget(
            self.editor_page
        )

        # Página inicial

        self.show_home()


        # =====================================
        # Conexões
        # =====================================

        self.home_page.new_project_requested.connect(
            self.handle_new_project
        )

        self.home_page.open_project_requested.connect(
            self.handle_open_project
        )

        self.home_page.open_recent_requested.connect(
            self.handle_open_recent
        )

        self.home_page.history_requested.connect(
            self.show_save_history
        )

        self.home_page.community_requested.connect(
            self.show_community
        )

        self.home_page.settings_requested.connect(
            self.show_global_settings
        )

        self.editor_page.autosave_status_changed.connect(
            self.update_autosave_indicator
        )

        self.editor_page.canvas.project_data_changed.connect(self._refresh_title)
        self.editor_page.canvas.undo_manager.changed.connect(self._refresh_title)
        self.editor_page.status_changed.connect(self._sync_reference_image_actions)

        self.editor_page.status_changed.connect(
            self.refresh_status_bar
        )

        # =====================================
        # Comunidade / compartilhamento P2P (Fase 5)
        # =====================================
        # Falha de rede ou de identidade nunca impede o editor: o
        # controlador só desliga o compartilhamento e avisa.

        self.community_dialog = None

        self.share = ShareController(self)

        self.share.network_changed.connect(
            self._update_network_status
        )

        self.share.network_error.connect(
            self._on_share_network_error
        )

        self.share.notice.connect(
            self._on_share_notice
        )

        self.share.admin_preconfig_requested.connect(
            self._on_admin_preconfig_requested
        )

        application = QApplication.instance()

        if application is not None:

            application.aboutToQuit.connect(
                self.share.shutdown
            )

        self._update_network_status()

        # Só liga a rede se o usuário já a ligou antes (depois da janela
        # estar de pé, para não atrasar a abertura do aplicativo).

        QTimer.singleShot(
            0,
            self.share.start
        )

        # =====================================
        # Recuperação automática de projeto
        # =====================================
        # Verificada depois que a janela já está de pé, para que
        # o aviso apareça sobre a janela principal visível.

        QTimer.singleShot(
            0,
            self.check_recovery
        )

        # =====================================
        # Atualização automática (GitHub)
        # =====================================

        self.updates = UpdateManager(self, startup_update)

        QTimer.singleShot(
            0,
            self.updates.start
        )


    # ==================================================
    # Menu
    # ==================================================

    def create_editor_menu(self):

        self.menuBar().clear()

        menu = self.menuBar()

        # --------------------------------------
        # Arquivo
        # --------------------------------------

        arquivo = menu.addMenu("Arquivo")

        novo = QAction(
            "Novo Projeto",
            self
        )

        abrir = QAction(
            "Abrir Projeto...",
            self
        )

        salvar = QAction(
            "Salvar Projeto",
            self
        )

        salvar.setShortcut(
            QKeySequence.Save
        )

        salvar_como = QAction(
            "Salvar Como...",
            self
        )

        historico = QAction(
            "Histórico de Saves / Pasta padrão...",
            self
        )

        historico.triggered.connect(
            self.show_save_history
        )

        abrir_imagem = QAction(
            "Abrir Imagem...",
            self
        )

        sair = QAction(
            "Sair para o menu principal",
            self
        )

        novo.triggered.connect(
            self.handle_new_project
        )

        abrir.triggered.connect(
            self.handle_open_project
        )

        salvar.triggered.connect(
            self.save_project
        )

        salvar_como.triggered.connect(
            self.save_project_as
        )

        abrir_imagem.triggered.connect(
            self.open_image
        )

        sair.triggered.connect(
            self.return_to_home
        )

        arquivo.addAction(novo)

        arquivo.addAction(abrir)

        # Submenu preenchido na hora com os projetos recentes
        self.recent_menu = arquivo.addMenu("Abrir Recente")

        self.recent_menu.aboutToShow.connect(
            self._populate_recent_menu
        )

        arquivo.addAction(historico)

        arquivo.addAction(salvar)

        arquivo.addAction(salvar_como)

        arquivo.addSeparator()

        arquivo.addAction(abrir_imagem)

        arquivo.addSeparator()

        arquivo.addAction(sair)

        # --------------------------------------
        # Projeto
        # --------------------------------------

        projeto = menu.addMenu("Projeto")

        projeto.addAction("Criar Capa")

        projeto.addSeparator()

        dimensoes_aparelho = QAction(
            "Marca, Modelo e Dimensões do Aparelho...",
            self
        )

        dimensoes_aparelho.triggered.connect(
            self.editor_page.open_device_dimensions_dialog
        )

        projeto.addAction(dimensoes_aparelho)

        projeto.addSeparator()

        exportar_3d = QAction(
            "Exportar (STL, .json)...",
            self
        )

        exportar_3d.triggered.connect(
            self.export_to_3d
        )

        projeto.addAction(exportar_3d)

        # --------------------------------------
        # Comunidade (Fase 5)
        # --------------------------------------

        comunidade = menu.addMenu("Comunidade")

        explorar = QAction(
            "Explorar a comunidade...",
            self
        )

        explorar.triggered.connect(
            self.show_community
        )

        comunidade.addAction(explorar)

        publicar = QAction(
            "Publicar este projeto...",
            self
        )

        publicar.triggered.connect(
            self.publish_current_project
        )

        comunidade.addAction(publicar)

        # --------------------------------------
        # Imagem de referência
        # --------------------------------------
        imagem_menu = menu.addMenu("Imagem de referência")
        self.ref_image_visible_action = QAction("Visível", self, checkable=True)
        self.ref_image_visible_action.setChecked(True)
        self.ref_image_visible_action.toggled.connect(self.editor_page.canvas.set_reference_image_visible)
        self.ref_image_locked_action = QAction("Bloqueada", self, checkable=True)
        self.ref_image_locked_action.toggled.connect(self.editor_page.canvas.set_reference_image_locked)
        imagem_menu.addAction(self.ref_image_visible_action)
        imagem_menu.addAction(self.ref_image_locked_action)
        imagem_menu.addSeparator()
        remover_imagem = imagem_menu.addAction(
            "Remover imagem da face atual",
            self.editor_page.canvas.remove_reference_image
        )
        remover_imagem.setShortcut("Ctrl+Shift+Del")
        imagem_menu.addSeparator()
        imagem_menu.addAction("Centralizar imagem", self.editor_page.canvas.center_reference_image)
        imagem_menu.addAction("Resetar transformação", self.editor_page.canvas.reset_reference_image_transform)
        opacity_menu = imagem_menu.addMenu("Opacidade")
        for label, value in (("100%", 1.0), ("75%", 0.75), ("50%", 0.5), ("25%", 0.25)):
            action = QAction(label, self)
            action.triggered.connect(lambda checked=False, v=value: self.editor_page.canvas.set_reference_image_opacity(v))
            opacity_menu.addAction(action)

        # --------------------------------------
        # Editar
        # --------------------------------------

        editar = menu.addMenu("Editar")

        desfazer = QAction(
            "Desfazer",
            self
        )

        desfazer.setShortcut(
            QKeySequence.Undo
        )

        refazer = QAction(
            "Refazer",
            self
        )

        refazer.setShortcut(
            QKeySequence.Redo
        )

        excluir = QAction(
            "Excluir",
            self
        )

        excluir.setShortcut(
            QKeySequence.Delete
        )

        desfazer.triggered.connect(
            self.editor_page.undo
        )

        refazer.triggered.connect(
            self.editor_page.redo
        )

        excluir.triggered.connect(
            self.editor_page.delete_selected
        )

        # Habilita/desabilita conforme a pilha de Desfazer/Refazer
        # da face ATUALMENTE aberta (cada face tem a sua própria).

        undo_manager = self.editor_page.canvas.undo_manager

        undo_manager.can_undo_changed.connect(
            desfazer.setEnabled
        )

        undo_manager.can_redo_changed.connect(
            refazer.setEnabled
        )

        desfazer.setEnabled(
            undo_manager.can_undo()
        )

        refazer.setEnabled(
            undo_manager.can_redo()
        )

        editar.addAction(desfazer)

        editar.addAction(refazer)

        editar.addSeparator()

        editar.addAction(excluir)

        editar.addSeparator()

        # --------------------------------------
        # Alinhar / Distribuir (múltipla seleção)
        # --------------------------------------
        # Diferente do snap ao arrastar (que só encosta objetos
        # enquanto o mouse está pressionado): aqui o usuário já
        # selecionou vários itens soltos entre si (ex.: três botões
        # em alturas diferentes) e quer arrumá-los de uma vez.

        alinhar_menu = editar.addMenu("Alinhar")

        align_actions = (
            ("left", "Alinhar à esquerda"),
            ("h_center", "Centralizar horizontalmente"),
            ("right", "Alinhar à direita"),
            (None, None),  # separador
            ("top", "Alinhar ao topo"),
            ("v_center", "Centralizar verticalmente"),
            ("bottom", "Alinhar embaixo"),
        )

        for mode, label in align_actions:
            if mode is None:
                alinhar_menu.addSeparator()
                continue

            action = QAction(label, self)
            action.triggered.connect(
                lambda checked=False, m=mode: self._align_selected(m)
            )
            alinhar_menu.addAction(action)

        alinhar_menu.addSeparator()

        distribute_actions = (
            ("horizontal", "Distribuir horizontalmente"),
            ("vertical", "Distribuir verticalmente"),
        )

        for axis, label in distribute_actions:
            action = QAction(label, self)
            action.triggered.connect(
                lambda checked=False, a=axis: self._distribute_selected(a)
            )
            alinhar_menu.addAction(action)

        # --------------------------------------
        # Ferramentas
        # --------------------------------------
        # Ferramentas de interação com o canvas (não desenham
        # formas novas). Cada uma vira um QAction marcável, todas
        # no mesmo grupo exclusivo das formas do menu "Adicionar"
        # logo abaixo: só uma fica ativa por vez.

        ferramentas = menu.addMenu("Ferramentas")

        self.tool_group = QActionGroup(self)

        self.tool_group.setExclusive(True)

        self.tool_actions = {}

        ferramentas_tools = [
            ("Selecionar", "select"),
            ("Apagar", "apagar"),
        ]

        for nome, tool in ferramentas_tools:

            acao = QAction(nome, self)

            acao.setCheckable(True)

            acao.triggered.connect(
                lambda checked=False, t=tool:
                self.editor_page.canvas.set_tool(t)
            )

            self.tool_group.addAction(acao)

            ferramentas.addAction(acao)

            self.tool_actions[tool] = acao

        # --------------------------------------
        # Adicionar (formas geométricas)
        # --------------------------------------

        adicionar = menu.addMenu("Adicionar")

        adicionar_shapes = [
            ("Quadrado", "rectangle"),
            ("Círculo", "circle"),
        ]

        for nome, tool in adicionar_shapes:

            acao = QAction(nome, self)

            acao.setCheckable(True)

            acao.triggered.connect(
                lambda checked=False, t=tool:
                self.editor_page.canvas.set_tool(t)
            )

            self.tool_group.addAction(acao)

            adicionar.addAction(acao)

            self.tool_actions[tool] = acao

        # Marca no menu a ferramenta que já está ativa no canvas
        # (evita perder a seleção ao reabrir o editor ou trocar de
        # face).

        ferramenta_atual = self.editor_page.canvas.current_tool

        if ferramenta_atual in self.tool_actions:

            self.tool_actions[ferramenta_atual].setChecked(True)

        # --------------------------------------
        # Visualizar
        # --------------------------------------
        # Cada aba (Faces do aparelho, Objetos, Formas rápidas,
        # Conjuntos salvos, Propriedades, Pré-visualização 3D) pode ser movida, redimensionada, flutuada
        # ou fechada livremente pelo usuário (são QDockWidgets).
        # Este menu permite reabrir uma aba que foi fechada e
        # voltar ao arranjo original quando quiser.

        visualizar = menu.addMenu("Visualizar")

        abas = [
            self.editor_page.faces_dock,
            self.editor_page.objects_dock,
            self.editor_page.shapes_dock,
            self.editor_page.library_dock,
            self.editor_page.properties_dock,
            self.editor_page.preview3d_dock,
        ]

        for dock in abas:

            acao_toggle = dock.toggleViewAction()

            visualizar.addAction(acao_toggle)

        visualizar.addSeparator()

        linhas_medidas = QAction("Linhas de medidas", self)
        linhas_medidas.setCheckable(True)
        linhas_medidas.setChecked(bool(self.app_settings.show_measurements))
        linhas_medidas.setToolTip(
            "Mostra o espaço entre os objetos (duplo clique no valor para editar)."
        )
        linhas_medidas.toggled.connect(self._toggle_measurement_lines)
        visualizar.addAction(linhas_medidas)

        visualizar.addSeparator()

        salvar_interface = QAction(
            "Salvar Interface",
            self
        )

        salvar_interface.triggered.connect(
            self.editor_page.save_interface_layout
        )

        visualizar.addAction(salvar_interface)

        carregar_interface = QAction(
            "Carregar Interface",
            self
        )

        carregar_interface.triggered.connect(
            self.editor_page.load_interface_layout
        )

        visualizar.addAction(carregar_interface)

        visualizar.addSeparator()

        restaurar_layout = QAction(
            "Redefinir Interface",
            self
        )

        restaurar_layout.triggered.connect(
            self.editor_page.restore_default_layout
        )

        visualizar.addAction(restaurar_layout)

        # --------------------------------------
        # Texturizar: abre o painel diretamente, sem submenu.
        # --------------------------------------

        texturizar_action = QAction("Texturizar", self)
        texturizar_action.triggered.connect(
            self.editor_page.open_texture_window
        )
        menu.addAction(texturizar_action)

        # Legendas (tooltip + dica na barra de status) de todos os itens.
        self._apply_menu_tooltips(menu)

        # --------------------------------------
        # Ajuda
        # --------------------------------------

        #ajuda = menu.addMenu("Ajuda")

        #ajuda.addAction("Sobre")


    # ==================================================
    # Navegação
    # ==================================================

    def show_home(self):

        self.editor_page.close_texture_window()

        self.menuBar().clear()

        self.settings_button.hide()

        self.refresh_recent_projects()

        self.stack.setCurrentWidget(
            self.home_page
        )


    # Legendas dos itens de menu, por texto do item. Itens que já têm
    # legenda própria (ex.: "Linhas de medidas") não são alterados.
    MENU_TIPS = {
        "Novo Projeto": "Cria um projeto novo e vazio.",
        "Abrir Projeto...": "Abre um projeto salvo (.ucdproj).",
        "Abrir Recente": "Reabre um dos últimos projetos usados.",
        "Histórico de Saves / Pasta padrão...": (
            "Vê as versões salvas do projeto e escolhe a pasta padrão "
            "onde os projetos são gravados."
        ),
        "Salvar Projeto": "Salva o projeto atual (Ctrl+S).",
        "Salvar Como...": "Salva uma cópia do projeto com outro nome ou local.",
        "Abrir Imagem...": (
            "Carrega uma foto de referência na face atual "
            "(PNG, JPG, WEBP, AVIF, HEIC, TIFF...). Também dá para arrastar o arquivo "
            "(só troca a imagem da face atual, não cria novo projeto)."
        ),
        "Sair para o menu principal": (
            "Fecha o editor e volta à tela inicial."
        ),
        "Criar Capa": "Atalho para gerar a capinha a partir do projeto.",
        "Marca, Modelo e Dimensões do Aparelho...": (
            "Informa marca, modelo e as medidas reais do aparelho em mm "
            "(altura, largura, espessura, raios)."
        ),
        "Exportar (STL, .json)...": (
            "Gera os arquivos 3D da capinha: STL (motor Python) e JSON."
        ),
        "Texturizar": (
            "Abre diretamente o painel para escolher, importar, ajustar e aplicar texturas à capinha."
        ),
        "Explorar a comunidade...": (
            "Procura e baixa projetos compartilhados por outros usuários."
        ),
        "Publicar este projeto...": (
            "Compartilha este projeto com a comunidade."
        ),
        "Visível": "Mostra ou esconde a imagem de referência da face atual.",
        "Bloqueada": (
            "Impede mover ou escalar a imagem de referência sem querer."
        ),
        "Centralizar imagem": (
            "Move a imagem de referência para o centro da guia do aparelho."
        ),
        "Resetar transformação": (
            "Volta a imagem de referência à posição e escala originais."
        ),
        "Opacidade": "Transparência da imagem de referência.",
        "Desfazer": "Desfaz a última alteração desta face (Ctrl+Z).",
        "Refazer": "Refaz a alteração desfeita (Ctrl+Y).",
        "Excluir": "Remove os objetos selecionados (Delete).",
        "Alinhar": (
            "Alinha ou distribui os objetos selecionados. Com a base "
            "selecionada junto (Shift + clique), alinha em relação a ela."
        ),
        "Alinhar à esquerda": "Encosta os objetos na borda esquerda.",
        "Centralizar horizontalmente": "Centraliza os objetos no eixo horizontal.",
        "Alinhar à direita": "Encosta os objetos na borda direita.",
        "Alinhar ao topo": "Encosta os objetos na borda superior.",
        "Centralizar verticalmente": "Centraliza os objetos no eixo vertical.",
        "Alinhar embaixo": "Encosta os objetos na borda inferior.",
        "Distribuir horizontalmente": (
            "Espaça os objetos igualmente na horizontal (3 ou mais, ou "
            "com a base selecionada)."
        ),
        "Distribuir verticalmente": (
            "Espaça os objetos igualmente na vertical (3 ou mais, ou "
            "com a base selecionada)."
        ),
        "Selecionar": "Clique para selecionar e arraste para mover objetos.",
        "Apagar": "Clique em um objeto para removê-lo.",
        "Quadrado": "Clique e arraste no canvas para desenhar um retângulo.",
        "Círculo": "Clique e arraste no canvas para desenhar um círculo.",
        "Salvar Interface": "Guarda a disposição atual dos painéis.",
        "Carregar Interface": "Restaura uma disposição de painéis guardada.",
        "Redefinir Interface": "Volta os painéis à disposição original.",
    }

    def _apply_menu_tooltips(self, menu):
        """Aplica MENU_TIPS recursivamente e liga os tooltips dos menus."""

        # QMenu tem setToolTipsVisible; QMenuBar (o menu raiz) não tem.
        if hasattr(menu, "setToolTipsVisible"):
            menu.setToolTipsVisible(True)

        for action in menu.actions():

            submenu = action.menu()

            if submenu is not None:
                self._apply_menu_tooltips(submenu)

            text = action.text().replace("&", "")
            tip = self.MENU_TIPS.get(text)

            if tip is None:
                continue

            if not action.toolTip() or action.toolTip() == action.text():
                action.setToolTip(tip)

            if not action.statusTip():
                action.setStatusTip(tip)

    def _toggle_measurement_lines(self, checked):
        self.app_settings.show_measurements = bool(checked)
        self.editor_page.canvas.measurements.set_enabled(bool(checked))
        try:
            self.app_settings.save(app_settings_path())
        except OSError:
            pass

    def return_to_home(self):
        """
        Arquivo > Sair: volta ao MENU PRINCIPAL em vez de fechar o programa.
        Se houver alterações não salvas, pergunta antes (Salvar / Descartar /
        Cancelar). Fechar o programa continua sendo o X da janela.
        """

        if self._projeto_tem_trabalho_nao_salvo():

            box = QMessageBox(self)
            box.setWindowTitle("Alterações não salvas")
            box.setText("Este projeto possui alterações não salvas.")
            save_btn = box.addButton("Salvar", QMessageBox.AcceptRole)
            discard_btn = box.addButton("Descartar", QMessageBox.DestructiveRole)
            box.addButton("Cancelar", QMessageBox.RejectRole)
            box.exec()

            if box.clickedButton() == save_btn:

                if not self.editor_page.save_project():

                    return

            elif box.clickedButton() == discard_btn:

                # Descartado: marca como limpo para o X da janela não perguntar de novo.
                self.editor_page.project.mark_clean()

            else:

                return

        self._release_project_cache()
        self.show_home()

    def _release_project_cache(self):
        forget_cached_stl()
        disk_guard.release_project_cache()

    def show_editor(self):

        self.menuBar().clear()

        self.settings_button.show()

        self.stack.setCurrentWidget(
            self.editor_page
        )

        self.create_editor_menu()

        self.refresh_status_bar()


    # ==================================================
    # Abrir imagem
    # ==================================================

    def open_image(self):

        self.show_editor()

        self.editor_page.open_image()


    # ==================================================
    # Alinhar / Distribuir itens selecionados
    # ==================================================

    def _align_selected(self, mode):

        ok = self.editor_page.canvas.align_selected(mode)

        if not ok:
            self.statusBar().showMessage(
                "Selecione 2+ objetos para alinhar (ou 1 objeto + a base, com Shift + clique na base).", 3000
            )

    def _distribute_selected(self, axis):

        ok = self.editor_page.canvas.distribute_selected(axis)

        if not ok:
            self.statusBar().showMessage(
                "Selecione 3+ objetos para distribuir (ou 1+ objeto + a base, com Shift + clique na base).", 3000
            )


    # ==================================================
    # Exportar a capinha 3D completa
    # ==================================================

    def export_to_3d(self):

        self.editor_page.open_export_3d_dialog()


    # ==================================================
    # Novo projeto
    # ==================================================

    def handle_new_project(self):

        # Marca, modelo e medidas são OBRIGATÓRIOS e perguntados ANTES
        # de criar a capinha. Cancelar o diálogo não cria nada (o
        # projeto aberto continua como está).
        dialog = NewProjectDimensionsDialog(self)

        if dialog.exec() != QDialog.Accepted:

            return

        requirements = dialog.get_requirements()

        if requirements is None:

            return

        self.editor_page.new_project()

        self.editor_page.apply_new_project_requirements(
            requirements
        )

        self._refresh_title()

        self.show_editor()


    # ==================================================
    # Abrir projeto (arquivo .ucdproj)
    # ==================================================

    def handle_open_project(self):

        if self.editor_page.open_project():

            self._refresh_title()

            self.show_editor()


    def handle_open_recent(self, path):

        if self.editor_page.open_project(path):

            self._refresh_title()

            self.show_editor()

        self.refresh_recent_projects()

    def refresh_recent_projects(self):

        library = self.editor_page.save_library

        self.home_page.set_recent_projects(
            library.recent_projects(limit=30)
        )

    def _populate_recent_menu(self):

        self.recent_menu.clear()

        items = [
            i for i in
            self.editor_page.save_library.recent_projects(limit=10)
            if i["exists"]
        ]

        if not items:

            vazio = self.recent_menu.addAction("(nenhum)")

            vazio.setEnabled(False)

            return

        for info in items:

            action = self.recent_menu.addAction(info["name"])

            action.setToolTip(info["path"])

            action.triggered.connect(
                lambda _checked=False, p=info["path"]:
                    self.handle_open_recent(p)
            )

    def show_save_history(self):

        dialog = SaveHistoryDialog(
            self.editor_page.save_library,
            self
        )

        dialog.open_requested.connect(
            self.handle_open_recent
        )

        dialog.exec()

        self.refresh_recent_projects()

    # ==================================================
    # Comunidade (Fase 5)
    # ==================================================

    def _update_network_status(self):

        self.network_label.setText(
            self.share.status_text()
        )

    def _on_admin_preconfig_requested(self, text):
        """Abertura do programa com algo da pré-configuração pendente: pergunta antes do pedido de administrador."""

        from ui.p2p_flows import ask_admin_preconfig

        self.share.answer_admin_preconfig(
            ask_admin_preconfig(self, text)
        )

    def _on_share_network_error(self, message):

        self.statusBar().showMessage(
            f"Rede da comunidade desligada: {message}",
            10000
        )

        QMessageBox.warning(
            QApplication.activeWindow() or self,
            "Rede da comunidade",
            f"Não foi possível alterar a rede.\n\n{message}"
        )

    def _on_share_notice(self, message):

        QMessageBox.information(
            QApplication.activeWindow() or self,
            "Rede da comunidade",
            message
        )

    # ==================================================
    # Configurações Globais
    # ==================================================

    def show_global_settings(self):

        dialog = GlobalSettingsDialog(
            self.app_settings,
            app_settings_path(),
            self.share,
            self
        )

        dialog.app_settings_changed.connect(
            self.editor_page.apply_app_settings
        )

        dialog.exec()

    def show_community(self):

        if self.community_dialog is None:

            self.community_dialog = CommunityDialog(
                self.share,
                self
            )

            self.community_dialog.open_requested.connect(
                self.handle_open_shared
            )

        # Marca e modelo do projeto aberto viram os parâmetros da busca.
        project = self.editor_page.project

        self.community_dialog.set_search_defaults(
            project.brand,
            project.model
        )

        self.community_dialog.show()

        self.community_dialog.raise_()

        self.community_dialog.activateWindow()

    def publish_current_project(self):

        service = self.share.service

        if service is None:

            QMessageBox.warning(
                self,
                "Publicar",
                "O compartilhamento não está disponível neste computador.\n\n"
                + (self.share.init_error or "")
            )

            return

        project = self.editor_page.project

        if project.total_objects() == 0:

            QMessageBox.information(
                self,
                "Publicar",
                "Este projeto ainda não tem nenhum objeto. "
                "Adicione ao menos uma forma antes de publicar."
            )

            return

        if not project.brand.strip() or not project.model.strip():

            QMessageBox.information(
                self,
                "Publicar",
                "Informe a marca e o modelo do aparelho antes de publicar "
                "(menu Projeto > Marca, Modelo e Dimensões do Aparelho...). "
                "É por eles que outras pessoas encontram a capinha na Comunidade."
            )

            return

        link = project.get_share_link()

        dialog = PublishDialog(
            project,
            service.suggest_publish(link),
            self,
            network_running=service.network_running
        )

        if dialog.exec() != QDialog.Accepted:

            return

        try:

            result = service.publish(
                project.to_dict(),
                link=link,
                **dialog.values()
            )

        except ShareError as erro:

            logger.warning("Falha ao publicar: %s", erro)

            QMessageBox.warning(
                self,
                "Publicar",
                f"Não foi possível publicar:\n{erro}"
            )

            return

        # O projeto passa a apontar para a publicação recém-feita: a próxima
        # será, por padrão, uma nova versão dela.
        self.editor_page.set_share_link(
            result["link"]
        )

        self._refresh_title()

        if self.community_dialog is not None:

            self.community_dialog.refresh_local()

        if result["announced"]:

            onde = "Ela já pode ser baixada pelos usuários conectados."

        else:

            onde = (
                "A rede está desligada: ela ficou guardada neste computador e "
                "será compartilhada quando você ligar a rede."
            )

        QMessageBox.information(
            self,
            "Publicado",
            f"\"{result['package']['title']}\" foi publicada "
            f"(identificador {result['hash'][:12]}).\n\n{onde}\n\n"
            "Salve o projeto para manter o vínculo com esta publicação."
        )

    def _confirm_replace_project(self):
        """
        Antes de trocar o projeto do editor por um baixado: se houver
        alterações não salvas, pergunta. True = pode prosseguir.
        """

        if self.stack.currentWidget() is not self.editor_page:

            return True

        if not self._projeto_tem_trabalho_nao_salvo():

            return True

        box = QMessageBox(self)
        box.setWindowTitle("Alterações não salvas")
        box.setText("O projeto aberto tem alterações não salvas.")
        save_btn = box.addButton("Salvar", QMessageBox.AcceptRole)
        discard_btn = box.addButton("Descartar", QMessageBox.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()

        if box.clickedButton() == save_btn:

            return bool(self.editor_page.save_project())

        return box.clickedButton() == discard_btn

    def handle_open_shared(self, content_hash):
        """Abre no editor um projeto da comunidade já guardado neste computador."""

        service = self.share.service

        if service is None:

            return

        try:

            imported = service.import_package(content_hash)

        except ShareError as erro:

            QMessageBox.warning(
                self,
                "Abrir da comunidade",
                f"Não foi possível abrir este projeto:\n{erro}"
            )

            return

        if not self._confirm_replace_project():

            return

        if self.editor_page.open_shared_project(imported["project"]):

            self._refresh_title()

            self.show_editor()

            if self.community_dialog is not None:

                self.community_dialog.hide()

    def _sync_reference_image_actions(self):
        if not hasattr(self, "ref_image_visible_action"):
            return
        state = self.editor_page.project.get_image_transform()
        self.ref_image_visible_action.blockSignals(True)
        self.ref_image_locked_action.blockSignals(True)
        self.ref_image_visible_action.setChecked(bool(state.get("visible", True)))
        self.ref_image_locked_action.setChecked(bool(state.get("locked", False)))
        self.ref_image_visible_action.blockSignals(False)
        self.ref_image_locked_action.blockSignals(False)

    # ==================================================
    # Salvar projeto
    # ==================================================

    def save_project(self):

        self.editor_page.save_project()

        self._refresh_title()

        self.refresh_recent_projects()

    def save_project_as(self):

        self.editor_page.save_project_as()

        self._refresh_title()

        self.refresh_recent_projects()

    def _refresh_title(self, *args):

        if self.editor_page.project_recovered:

            self.setWindowTitle(
                f"{APP_TITLE} — Projeto recuperado"
            )

        else:
            suffix = " *" if self.editor_page.project.is_dirty else ""
            self.setWindowTitle(f"{APP_TITLE}{suffix}")


    # ==================================================
    # Barra de status (rodapé)
    # ==================================================

    def refresh_status_bar(self):
        """
        Relê as informações atuais do projeto aberto no editor
        (nome, tamanho e face) e atualiza a barra de status fixa
        no rodapé da janela.
        """

        nome, tamanho, face = self.editor_page.get_status_info()

        self.status_project_label.setText(nome)
        self.status_device_label.setText(tamanho)
        self.status_face_label.setText(face)

    # ==================================================
    # Indicador de Auto Save
    # ==================================================

    def update_autosave_indicator(self, text):

        self.autosave_indicator.setText(
            text
        )

        # Destaca em vermelho enquanto salva ou em caso de erro,
        # para chamar atenção; volta ao cinza discreto assim que
        # o Auto Save confirma sucesso.
        if text.startswith("Salvando") or text.startswith("⚠"):

            self.autosave_indicator.setStyleSheet("""
                color:#c0392b;
                font-weight:bold;
                padding-right:8px;
            """)

        else:

            self.autosave_indicator.setStyleSheet("""
                color:gray;
                padding-right:8px;
            """)


    # ==================================================
    # Recuperação automática de projeto
    # ==================================================

    def check_recovery(self):

        info = self.editor_page.save_manager.check_recovery()

        if info is None:
            if disk_guard.owner:                # nada a recuperar: sai a cache da sessão anterior
                disk_guard.release_project_cache()
            return

        has_cache = disk_guard.has_cache()

        project_name = info.get("project_name") or "Projeto"

        timestamp = info.get("timestamp")

        horario = (
            time.strftime(
                "%H:%M:%S",
                time.localtime(timestamp)
            )
            if timestamp else "desconhecido"
        )

        caixa = QMessageBox(self)

        caixa.setWindowTitle(
            "Projeto recuperado"
        )

        caixa.setText(
            "Encontramos uma versão recuperável do projeto que "
            "estava sendo editado.\n\n"
            f"Projeto: {project_name}\n"
            f"Último Auto Save: {horario}"
        )

        if has_cache:
            caixa.setInformativeText(
                "Os dados de cache deste projeto também serão recuperados.\n"
                "Se você ignorar ou descartar agora, os dados de cache serão perdidos."
            )

        botao_recuperar = caixa.addButton(
            "Recuperar projeto",
            QMessageBox.AcceptRole
        )

        caixa.addButton(
            "Descartar",
            QMessageBox.RejectRole
        )

        caixa.exec()

        if caixa.clickedButton() == botao_recuperar:

            self.recover_project(info)

        else:

            self.editor_page.save_manager.discard_autosave()
            disk_guard.release_project_cache()

    def recover_project(self, info):

        try:

            project = self.editor_page.save_manager.load_autosave()

        except (OSError, ValueError) as erro:

            QMessageBox.critical(

                self,

                "Erro ao recuperar",

                f"Não foi possível recuperar o projeto:\n{erro}"

            )

            return

        self.editor_page.load_recovered_project(
            project,
            info.get("main_filepath")
        )

        self.setWindowTitle(
            f"{APP_TITLE} — Projeto recuperado"
        )

        self.show_editor()


    def _projeto_tem_trabalho_nao_salvo(self):
        """
        True só se há algo realmente a perder: o projeto está marcado como
        alterado E não é um projeto vazio recém-criado (sem objetos, sem
        imagens e sem arquivo de salvamento). Um projeto novo nasce com
        is_dirty=True por causa do cache de serialização, então só a
        flag não basta para decidir se vale perguntar "Salvar?".
        """

        page = getattr(self, "editor_page", None)
        project = getattr(page, "project", None)

        if project is None or not getattr(project, "is_dirty", False):

            return False

        sem_objetos = project.total_objects() == 0

        sem_imagens = not any(
            imagem is not None
            for imagem in getattr(project, "images", {}).values()
        )

        sem_arquivo = not page.save_manager.has_main_file()

        return not (sem_objetos and sem_imagens and sem_arquivo)

    def close_for_update(self):
        """Atualização já instalada (e o projeto já salvo): fecha sem perguntar nada."""
        self._updating = True
        self.close()
        QApplication.quit()

    def closeEvent(self, event):
        if self._updating:
            event.accept()
            return
        if not self._projeto_tem_trabalho_nao_salvo():
            event.accept()
            return
        box = QMessageBox(self)
        box.setWindowTitle("Alterações não salvas")
        box.setText("Este projeto possui alterações não salvas.")
        save_btn = box.addButton("Salvar", QMessageBox.AcceptRole)
        discard_btn = box.addButton("Descartar", QMessageBox.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() == save_btn:
            if self.editor_page.save_project():
                event.accept()
            else:
                event.ignore()
        elif box.clickedButton() == discard_btn:
            event.accept()
        else:
            event.ignore()

