"""
Configurações Globais: o único lugar de ajustes do programa.

Abas:
- Geral     idioma, paralelismo do motor 3D, salvamento automático e espera da pré-visualização 3D (renderização da capinha).
- CAD       comportamento do editor (ímã/snap).
- Rede P2P  ativar/desativar a contribuição com a rede, privacidade, limites de envio/download simultâneos
            (padrão 10 e 10), limite de velocidade (padrão infinito), espaço em disco, moderação.

A aba Comunidade (ui/community_dialog.py) não tem NENHUMA opção: só status e informações. Tudo o que é
configuração mora aqui; desativar a contribuição com a rede também só existe aqui.

As configurações gerais e do CAD valem na hora e são gravadas em `data/app_settings.json`
(settings_manager.py). As da rede valem na hora e são gravadas pelo `ShareService`.
"""

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QApplication,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from settings_manager import (
    DEFAULT_GPU_COMPUTE_MIN_POINTS,
    GPU_COMPUTE_MIN_POINTS_RANGE,
    DEFAULT_SHADOW_SIZE,
    SHADOW_SIZES,
    AVAILABLE_LANGUAGES,
    DEFAULT_FIX_PREPARE_COOLDOWN_S,
    DEFAULT_PREVIEW_DELAY_S,
    ENGINE_THREADS_RANGE,
    FIX_PREPARE_COOLDOWN_RANGE,
    LANGUAGES,
    PREVIEW_DELAY_RANGE,
    TRANSLUCENCY_RANGE,
    SALIENCE_FEATURE_RANGE,
    SALIENCE_ANGLE_RANGE,
    SALIENCE_RADIUS_RANGE,
    PRECISE_SPACING_RANGE,
    THICKNESS_INTERVAL_RANGE,
    THICKNESS_MIN_RANGE,
)
from sharing.errors import ShareError
from ui import p2p_flows
from ui.network_status import NetworkStatusWidget
from ui.resources_dialog import ResourcesDialog
from ui.tempdb_dialog import TempDbDialog

log = logging.getLogger("ucd.ui.global_settings")


_CAD_AUTOMATION_OPTIONS = (
    ("cad_auto_center_connector",
     "Conector USB-C/V8 na parte inferior: posicionar automaticamente no meio exato (se ainda não houver conector)"),
    ("cad_start_with_camera", "Iniciar projeto novo sempre com uma câmera na tampa"),
    ("cad_auto_speaker", "Após colocar um conector, colocar automaticamente um alto-falante ao lado"),
    ("cad_auto_microphone", "Após colocar um conector, colocar automaticamente um microfone ao lado"),
    ("cad_mic_default_size", "Iniciar microfone com o tamanho padrão do medidas_padrao.json"),
    ("cad_start_power_button", "Iniciar lateral direita com botão power"),
    ("cad_start_volume_buttons", "Iniciar lateral direita com dois botões de volume, abaixo do power"),
)

_CAD_CONNECTOR_SIZE_FIELDS = (
    ("usb_c_width_mm", "USB-C - largura:"),
    ("usb_c_height_mm", "USB-C - altura:"),
    ("v8_width_mm", "V8 - largura:"),
    ("v8_height_mm", "V8 - altura:"),
)


class GlobalSettingsDialog(QDialog):

    # AppSettings já alterado e salvo (a janela principal aplica no editor).
    app_settings_changed = Signal(object)

    def __init__(self, app_settings, settings_path, controller, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Configurações Globais")
        self.setMinimumWidth(560)
        self._app = app_settings
        self._path = settings_path
        self._controller = controller
        self._service = controller.service
        self._loading = False

        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        general_tab = self._build_general_tab()
        viewer_tab = self._build_viewer_tab()
        cad_tab = self._build_cad_tab()
        network_tab = self._build_network_tab()
        # Cada aba rola sozinha (nada fica escondido em telas baixas) e o botão "Restaurar padrões" fica
        # fixo no rodapé da aba, fora da rolagem.
        self.tabs.addTab(self._wrap_tab(general_tab, "Geral", self._reset_general), "Geral")
        self.tabs.addTab(self._wrap_tab(viewer_tab, "Visualizador 3D", self._reset_viewer), "Visualizador 3D")
        self.tabs.addTab(self._wrap_tab(cad_tab, "CAD", self._reset_cad), "CAD")
        self.tabs.addTab(
            self._wrap_tab(network_tab, "Rede P2P", self._reset_network if self._service is not None else None),
            "Rede P2P")
        self._fit_to_screen()

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton("Fechar")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        root.addLayout(buttons)

        self._load_app_settings()
        if self._service is not None:
            self._load_network_settings()
            controller.network_changed.connect(self._update_network_widgets)
            self._update_network_widgets()

    # ======================================================== Restaurar padrões

    def _wrap_tab(self, tab, name, handler):
        """Aba com rolagem vertical + botão de restaurar padrões fixo no rodapé (só se houver handler)."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setWidget(tab)
        container = QWidget()
        box = QVBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        box.addWidget(scroll, 1)
        if handler is not None:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 6, 2)
            row.addStretch(1)
            button = QPushButton("Restaurar padrões desta aba")
            button.setToolTip("Volta as configurações da aba %s aos valores de fábrica." % name)
            button.clicked.connect(lambda _checked=False: self._confirm_reset(name, handler))
            row.addWidget(button)
            box.addLayout(row)
        return container

    def _fit_to_screen(self):
        """Abre com no máximo ~85% da área útil da tela (o resto rola) e sem passar do tamanho dela."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            self.resize(760, 600)
            return
        area = screen.availableGeometry()
        max_h = int(area.height() * 0.85)
        max_w = int(area.width() * 0.9)
        self.setMaximumSize(area.width(), area.height())
        self.resize(min(max(self.sizeHint().width(), 760), max_w), min(max(self.sizeHint().height(), 480), max_h))

    def _confirm_reset(self, name, handler):
        extra = ("\n\nLigar ou desligar a rede NÃO é alterado." if name == "Rede P2P" else "")
        answer = QMessageBox.question(
            self, "Restaurar padrões",
            "Restaurar as configurações da aba %s para os valores padrão?%s" % (name, extra),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            handler()

    def _set_system_combo(self, system):
        """Seleciona o sistema na caixa SEM disparar o aviso (é só carregar o valor salvo)."""
        index = max(0, self.thickness_system.findData(system))
        self.thickness_system.blockSignals(True)
        self.thickness_system.setCurrentIndex(index)
        self.thickness_system.blockSignals(False)

    def _on_thickness_system_changed(self, _index):
        """Escolher o sistema PRECISO pede confirmação: ele pode demorar muito e travar computadores fracos."""
        if self.thickness_system.currentData() == "precise":
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Warning)
            box.setWindowTitle("Sistema de verificação preciso")
            box.setText("O sistema PRECISO pode travar o programa ou deixá-lo lento.")
            box.setInformativeText(
                "Ele mede uma nuvem de pontos em TODA a superfície da capa, na malha real, a cada verificação. "
                "Em computadores fracos isso pode demorar bastante, usar muita memória (RAM) e deixar a "
                "interface sem resposta enquanto calcula.\n\n"
                "Recomendado só para computadores fortes ou se você aceita esperar. Dá para voltar ao sistema "
                "nativo a qualquer momento.\n\nUsar o sistema preciso?")
            yes = box.addButton("Usar o preciso", QMessageBox.AcceptRole)
            no = box.addButton("Manter o nativo", QMessageBox.RejectRole)
            box.setDefaultButton(no)
            box.exec()
            if box.clickedButton() is not yes:
                self._set_system_combo("native")        # recusou: volta ao nativo sem avisar de novo
        self.precise_spacing.setEnabled(self.thickness_system.currentData() == "precise")
        self._on_app_changed()

    @staticmethod
    def _field_tab(name):
        """Em que aba cada campo do AppSettings aparece: "cad", "viewer" (Visualizador 3D) ou "general"."""
        if name in ("snap_enabled", "snap_threshold_px") or name.startswith(("cad_", "usb_c_", "v8_")):
            return "cad"
        if name.startswith(("preview_", "thickness_", "salience_", "viewer_", "gpu_")):
            return "viewer"
        return "general"

    def _reset_app_fields(self, tab_name):
        """Devolve ao padrão os campos do AppSettings de uma aba ("general", "viewer" ou "cad")."""
        from dataclasses import fields
        defaults = type(self._app)()
        for f in fields(self._app):
            if self._field_tab(f.name) == tab_name:
                setattr(self._app, f.name, getattr(defaults, f.name))
        self._app.normalize()
        try:
            self._app.save(self._path)
        except OSError as exc:
            QMessageBox.warning(self, "Configurações", f"Não foi possível salvar as configurações.\n\n{exc}")
        self._load_app_settings()
        self.app_settings_changed.emit(self._app)

    def _reset_general(self):
        was_auto = self._app.auto_update_enabled
        self._reset_app_fields("general")
        if was_auto:
            self._apply_auto_update_schedule()

    def _reset_viewer(self):
        self._reset_app_fields("viewer")

    def _reset_cad(self):
        self._reset_app_fields("cad")

    def _reset_network(self):
        """Padrões da rede P2P. NÃO liga nem desliga a rede, e não apaga listas (moderadores, autores bloqueados)."""
        from sharing.moderation import ModerationConfig
        from sharing.service import ShareSettings
        from sharing.tempdb import TempDbSettings
        from dataclasses import asdict
        service = self._service
        try:
            service.reset_resources()                       # envios, downloads, sementes, velocidade, espaço em disco
            ds = ShareSettings()
            service.update_sharing_policy(
                share_catalog=ds.share_catalog, serve_enabled=ds.serve_enabled,
                auto_port_mapping=ds.auto_port_mapping, auto_hole_punch=ds.auto_hole_punch,
                use_relay=ds.use_relay, offer_relay=ds.offer_relay)
            dm = ModerationConfig()
            service.update_moderation_policy(
                auto_hide_threshold=dm.auto_hide_threshold, accept_reports=dm.accept_reports,
                share_reports=dm.share_reports)
            try:
                td = asdict(TempDbSettings())
                service.update_tempdb(**td)
            except Exception:  # noqa: BLE001 - o banco temporário não impede o resto
                pass
        except (ShareError, ValueError) as exc:
            QMessageBox.warning(self, "Restaurar padrões", str(exc))
        self._load_network_settings()
        self._controller.catalog_changed.emit()

    # ================================================================ Geral

    def _build_general_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        form = QFormLayout()
        self.language_combo = QComboBox()
        for code, name in LANGUAGES.items():
            self.language_combo.addItem(name, code)
            if code not in AVAILABLE_LANGUAGES:
                index = self.language_combo.count() - 1
                self.language_combo.model().item(index).setEnabled(False)
        self.language_combo.setToolTip(
            "Por enquanto só o Português (Brasil) está disponível; a escolha já fica salva para os próximos idiomas."
        )
        form.addRow("Idioma:", self.language_combo)

        try:
            from engine import is_available as _python_engine_available
            engine_ok = bool(_python_engine_available())
        except Exception:  # noqa: BLE001 - qualquer falha de import = indisponível
            engine_ok = False
        if not engine_ok:
            engine_warn = QLabel(
                "O pacote manifold3d (motor 3D em Python) não está instalado neste computador: "
                "a pré-visualização e a exportação em STL só funcionam depois de instalá-lo "
                "(pip install manifold3d)."
            )
            engine_warn.setWordWrap(True)
            engine_warn.setStyleSheet("color:#c0392b;")
            form.addRow("Motor 3D:", engine_warn)

        self.engine_threads = QSpinBox()
        self.engine_threads.setRange(*ENGINE_THREADS_RANGE)
        self.engine_threads.setSpecialValueText("Automático")
        self.engine_threads.setSuffix(" threads")
        self.engine_threads.setToolTip(
            "Quantas threads o motor Python usa ao mesmo tempo (casco, cortes e envelope são gerados em "
            "paralelo). Automático = uma por núcleo do processador (todos). Para deixar núcleos livres ao computador, informe um número menor. 1 = sem paralelismo. "
            "O ganho depende do computador; para medir no seu projeto: python tools/bench_engine.py."
        )
        form.addRow("Paralelismo do motor Python:", self.engine_threads)
        layout.addLayout(form)

        memory_box = QGroupBox("Memória da texturização")
        memory_form = QFormLayout(memory_box)
        self.texture_use_disk = QCheckBox("Usar o disco como memória secundária quando a RAM não bastar")
        self.texture_use_disk.setToolTip(
            "Se a malha texturizada não couber na RAM, os blocos grandes passam para arquivos temporários no "
            "disco (mais lento, mas evita o travamento por falta de memória). Os arquivos são apagados sozinhos.")
        self.texture_ram_percent = QSpinBox()
        self.texture_ram_percent.setRange(20, 90)
        self.texture_ram_percent.setSuffix(" %")
        self.texture_ram_percent.setToolTip(
            "Quanto da RAM livre (descontada uma reserva para o sistema) a texturização pode ocupar. "
            "Menos = mais seguro, porém mais uso do disco.")
        memory_form.addRow(self.texture_use_disk)
        memory_form.addRow("Parcela da RAM livre:", self.texture_ram_percent)
        layout.addWidget(memory_box)

        mesh_box = QGroupBox("Malha da texturização (opções técnicas)")
        mesh_layout = QVBoxLayout(mesh_box)
        mesh_hint = QLabel(
            "Valem para todos os projetos. Os padrões (tudo ligado, exceto a correção de normais e a prévia automática) são os recomendados; mexa só para comparar "
            "resultados ou se algum caso der problema. Profundidade, tamanho, suavização e bordas continuam na janela Texturizar.")
        mesh_hint.setWordWrap(True)
        mesh_hint.setStyleSheet("color:#6b7280;")
        mesh_layout.addWidget(mesh_hint)
        self._texture_mesh_checks = {}
        mesh_grid = QGridLayout()
        mesh_grid.setHorizontalSpacing(18)
        mesh_grid.setVerticalSpacing(4)
        mesh_layout.addLayout(mesh_grid)
        for field, text, tip in (
            ("texture_fix_normals_always", "Ativar sempre correções de normais",
             "Antes e depois do relevo, confere e corrige a ORIENTAÇÃO das normais da malha (inverte triângulos que "
             "ficaram virados ao contrário). Padrão DESLIGADO: a malha que sai do Boolean já vem coerente, então a "
             "etapa quase nunca muda nada e só gasta tempo. Ligue se aparecer relevo para dentro, faces pretas ou "
             "buracos depois de texturizar. Vale para a capinha, o 3D Viewer e os modelos de teste, e substitui a "
             "antiga caixa \"Recalcular normais\" da janela Exportar."),
            ("texture_geodesic", "Deslocamento geodésico (a textura segue a superfície)",
             "A posição da textura é medida pelo comprimento de arco SOBRE a superfície: o arredondamento do fundo é "
             "desenrolado em vez de projetado num plano (que esticava a textura até 2x) e o relevo some perto dos "
             "furos e do lábio pela distância sobre a superfície. Desligado: projeção plana (antigo)."),
            ("texture_surface_mapping", "Mapeamento que acompanha a superfície (sem esticar)",
             "Paredes e lábio são \"desenrolados\" como uma fita contínua: a textura passa pelas quinas, pelo "
             "arredondamento e pelo topo do lábio sem emenda e sem esticar. Desligado: projeção por eixo dominante (antiga)."),
            ("texture_seam_blend", "Emendar regiões vizinhas (tampa e parede sem salto)",
             "Na fronteira entre a tampa e a parede o relevo das duas é misturado numa faixa curta, sem degrau na "
             "textura. Só atua quando as duas regiões estão marcadas."),
            ("texture_isolate_areas", "Processar só as áreas texturizadas",
             "A correção de malha roda só nas regiões que recebem textura e no anel em volta; o resto "
             "da capinha não é mexido, o que reduz o processamento. Desligado: corrige a malha inteira."),
            ("texture_calc_eta", "Calcular tempo para finalizar texturização 3D",
             "DESLIGADO (padrão): nenhum cálculo de tempo é feito e nenhuma estimativa de tempo aparece (barras com % e \"faltam\", "
             "hora de término, estimativa de segundos na janela Texturizar, histórico de tempos); no lugar fica só um contador da "
             "etapa atual, como \"4/50 - Gerando o relevo...\", na texturização 3D, na exportação e no teste. LIGADO: volta ao "
             "cálculo e à exibição do tempo restante."),
            ("texture_preview_auto", "Mostrar sozinho a prévia da textura no 3D Viewer",
             "Quando o projeto já tem a texturização 3D configurada (ativada, com regiões escolhidas), o 3D Viewer cola "
             "sozinho a imagem da textura no modelo liso assim que ele fica pronto, sem mexer na malha e sem esperar o "
             "cálculo do relevo. A imagem usa o mesmo mapeamento do cálculo final (mesma posição e tamanho). "
             "Desligado: só pelo botão \"Prévia da textura\"."),
        ):
            check = QCheckBox(text)
            check.setToolTip(tip)
            index = len(self._texture_mesh_checks)
            self._texture_mesh_checks[field] = check
            mesh_grid.addWidget(check, index // 2, index % 2)
        layout.addWidget(mesh_box)

        updates_box = QGroupBox("Atualizações")
        updates_form = QFormLayout(updates_box)
        self.auto_update_check = QCheckBox("Atualizar automaticamente (sem perguntar)")
        self.auto_update_check.setToolTip(
            "Instala as versões novas sozinho e cria uma tarefa no sistema (Agendador de Tarefas no Windows; "
            "systemd ou crontab no Linux) que verifica periodicamente, mesmo com o programa fechado.")
        self.auto_update_hours = QSpinBox()
        self.auto_update_hours.setRange(1, 24)
        self.auto_update_hours.setSuffix(" h")
        updates_form.addRow(self.auto_update_check)
        updates_form.addRow("Verificar a cada:", self.auto_update_hours)
        self.auto_update_check.toggled.connect(self._on_auto_update_changed)
        self.auto_update_hours.valueChanged.connect(self._on_auto_update_changed)
        layout.addWidget(updates_box)

        autosave = QGroupBox("Salvamento automático")
        autosave_form = QFormLayout(autosave)
        self.autosave_check = QCheckBox("Salvar automaticamente enquanto eu trabalho")
        self.autosave_delay = QDoubleSpinBox()
        self.autosave_delay.setRange(0.2, 60.0)
        self.autosave_delay.setSingleStep(0.2)
        self.autosave_delay.setDecimals(1)
        self.autosave_delay.setSuffix(" s")
        self.autosave_delay.setToolTip("Quanto tempo esperar, sem novas alterações, antes de gravar o Auto Save.")
        autosave_form.addRow(self.autosave_check)
        autosave_form.addRow("Esperar sem alterações:", self.autosave_delay)
        layout.addWidget(autosave)

        # ---- pré-visualização 3D: quanto esperar até renderizar a capinha
        preview = QGroupBox("Pré-visualização 3D")
        preview_form = QFormLayout(preview)
        self.preview_delay = QDoubleSpinBox()
        self.preview_delay.setRange(*PREVIEW_DELAY_RANGE)
        self.preview_delay.setSingleStep(0.5)
        self.preview_delay.setDecimals(1)
        self.preview_delay.setSuffix(" s")
        self.preview_delay.setToolTip(
            "Tempo de espera, sem nenhuma alteração no modelo, antes de renderizar a capinha na "
            "pré-visualização 3D (padrão: %s s). Menor = atualiza mais rápido, mas gera o modelo "
            "mais vezes enquanto você mexe; maior = poupa o computador. O botão de atualizar da "
            "janelinha ignora essa espera." % ("%g" % DEFAULT_PREVIEW_DELAY_S)
        )
        preview_form.addRow("Esperar para renderizar a capinha:", self.preview_delay)
        self.translucent_check = QCheckBox("Modo translúcido (enxergar através da capinha)")
        self.translucent_check.setToolTip(
            "Desenha a capinha semitransparente no visualizador 3D, para ver o bolso, o lábio e a parte de "
            "dentro dos furos. Também dá para alternar pelo botão ◐ da janelinha de pré-visualização "
            "(só naquela sessão).")
        self.translucency = QSpinBox()
        self.translucency.setRange(int(round(TRANSLUCENCY_RANGE[0] * 100)), int(round(TRANSLUCENCY_RANGE[1] * 100)))
        self.translucency.setSingleStep(5)
        self.translucency.setSuffix(" %")
        self.translucency.setToolTip(
            "Opacidade de UMA parede no modo translúcido: menor = mais transparente, maior = mais sólido. Todas as "
            "paredes da capinha são desenhadas (lábio, bolso e bordas internas dos furos); onde há paredes empilhadas "
            "fica mais opaco. Vale só para a base da capa (depois da sombra): a pintura de destaque nunca é afetada. "
            "Padrão: 50 %.")
        self.translucent_default_check = QCheckBox("Começar com o modo translúcido LIGADO")
        self.translucent_default_check.setToolTip(
            "Estado inicial do botão ◐ do visualizador 3D (padrão: desligado). Ligado, o botão fica azul. "
            "Depois você alterna pelo botão, só naquela sessão.")
        self.marks_default_check = QCheckBox("Começar com os destaques LIGADOS (pontos finos e saliências)")
        self.marks_default_check.setToolTip(
            "Estado inicial da chave \"Destaques\" do visualizador 3D (padrão: desligada; ligada, o botão fica azul). "
            "Desligada, o visualizador mostra só a capa e NÃO analisa nem pinta nada (poupa processamento) até você "
            "ligar a chave. Se a pintura já foi calculada, alternar só troca entre as duas telas, sem recalcular.")
        preview_form.addRow(self.translucent_check)
        preview_form.addRow("Opacidade no modo translúcido:", self.translucency)
        preview_form.addRow(self.translucent_default_check)
        preview_form.addRow(self.marks_default_check)
        self._viewer_groups = [preview]

        # ---- verificação da espessura mínima da capa (o valor mínimo é do projeto, na base do aparelho)
        thickness = QGroupBox("Pontos finos: verificação (espessura mínima da capa)")
        thickness_form = QFormLayout(thickness)
        self.thickness_check = QCheckBox("Analisar pontos finos (espessura mínima) na pré-visualização 3D")
        self.thickness_check.setToolTip(
            "Varre a malha FINAL procurando pontos mais finos que a espessura mínima do projeto (campo na "
            "base do aparelho). Só olha de perto onde pode haver parede fina (cantos, suavizações e furos); "
            "os planos grandes, como a tampa, são conferidos uma vez só. Usa todos os núcleos e guarda "
            "resultados na RAM. Só lê o modelo: nunca altera o projeto. Só roda na pré-visualização 3D "
            "(a exportação nunca verifica a espessura)."
        )
        self.thickness_interval = QDoubleSpinBox()
        self.thickness_interval.setRange(*THICKNESS_INTERVAL_RANGE)
        self.thickness_interval.setSingleStep(5.0)
        self.thickness_interval.setDecimals(0)
        self.thickness_interval.setSuffix(" s")
        self.thickness_interval.setToolTip(
            "Tempo mínimo entre uma verificação e a próxima. Cada verificação leva alguns segundos "
            "e usa pouca CPU; só acontece se o modelo mudou desde a anterior. O botão "
            "\"Espessura\" da pré-visualização verifica na hora."
        )
        thickness_form.addRow(self.thickness_check)
        thickness_form.addRow("Intervalo entre verificações:", self.thickness_interval)

        self.highlight_check = QCheckBox("Pintar a superfície da capa no visualizador 3D")
        self.highlight_check.setToolTip(
            "Aplica as cores diretamente à superfície renderizada da capa: vermelho para espessura "
            "abaixo do mínimo, amarelo para regiões próximas do limite e cinza para regiões dentro "
            "do padrão. Não cria pontos, discos ou geometria adicional.")
        self.thickness_min = QDoubleSpinBox()
        self.thickness_min.setRange(*THICKNESS_MIN_RANGE)
        self.thickness_min.setDecimals(2)
        self.thickness_min.setSingleStep(0.1)
        self.thickness_min.setSuffix(" mm")
        self.thickness_min.setSpecialValueText("do projeto")
        self.thickness_min.setToolTip(
            "Espessura mínima usada na verificação e no destaque da pré-visualização. \"do projeto\" (0) usa o "
            "valor da base do aparelho; qualquer outro valor vale no lugar dele (só na pré-visualização).")
        self.thickness_processes = QCheckBox("Dividir a análise entre todos os núcleos (processos)")
        self.thickness_processes.setToolTip(
            "Divide o modelo em partes e mede cada parte num processo separado, um por núcleo do computador "
            "(todos os núcleos; se você definiu um número em \"Paralelismo do motor Python\", usa esse). Threads comuns não aproveitam todos os núcleos; "
            "processos sim. Se algo falhar, a análise volta sozinha para threads. Só ajuda em modelos com muitos "
            "pontos; modelos pequenos são medidos direto.")
        # Sistema de verificação: nativo (guiado pela estrutura da malha) ou preciso (nuvem uniforme de pontos).
        self.thickness_system = QComboBox()
        self.thickness_system.addItem("Nativo — guiado pelas feições da malha (rápido)", "native")
        self.thickness_system.addItem("Preciso — nuvem de pontos (lento, exige computador forte)", "precise")
        self.thickness_system.setToolTip(
            "NATIVO: mede mais perto de cantos, suavizações e furos e pouco nos planos. Rápido, mas a qualidade depende "
            "de como a malha 3D foi montada (pontos com muitas faces x poucas faces).\n"
            "PRECISO: espalha uma nuvem de pontos de densidade fixa por TODA a superfície, na malha real (não no modelo "
            "oculto de 6 segmentos), e mede cada ponto. Não depende de quantas faces o modelo tem. Demora mais, usa mais "
            "memória e pode travar a interface em computadores fracos. Libera o botão \"Pontos precisos\" no visualizador 3D.")
        self.precise_spacing = QDoubleSpinBox()
        self.precise_spacing.setRange(*PRECISE_SPACING_RANGE)
        self.precise_spacing.setDecimals(2)
        self.precise_spacing.setSingleStep(0.1)
        self.precise_spacing.setSuffix(" mm")
        self.precise_spacing.setToolTip(
            "Distância entre os pontos da nuvem no sistema preciso. Menor = mais fiel, porém muito mais lento "
            "(metade da distância = quatro vezes mais pontos). Padrão 0,50 mm.")
        # Grupo próprio: como a verificação mede (nativo x preciso) e quantos núcleos usa.
        system_group = QGroupBox("Pontos finos: sistema de verificação")
        system_form = QFormLayout(system_group)
        system_form.addRow("Sistema de verificação:", self.thickness_system)
        system_form.addRow("Distância entre pontos (preciso):", self.precise_spacing)
        system_note = QLabel(
            "No visualizador 3D, o botão \"Pontos precisos\" calcula UMA vez com o sistema preciso (a pintura volta ao "
            "sistema escolhido aqui quando algo mudar). Escolhendo \"Preciso\" aqui, toda verificação já é precisa.")
        system_note.setWordWrap(True)
        system_note.setStyleSheet("color:#8f96a8; font-size:11px;")
        system_form.addRow(system_note)
        system_form.addRow(self.thickness_processes)
        thickness_form.addRow(self.highlight_check)
        thickness_form.addRow("Espessura mínima:", self.thickness_min)

        self.fix_prepare_check = QCheckBox("Pré-analisar os pontos vermelhos antes de clicar em \"Corrigir\"")
        self.fix_prepare_check.setToolTip(
            "O botão \"Corrigir\" (pré-visualização 3D) engrossa os pontos vermelhos da malha mostrada. O mapeamento "
            "da espessura é feito no modelo oculto, que não é igual à malha mostrada; por isso, antes de corrigir, "
            "só os pontos marcados são reanalisados na malha atual (gerando um mapa interno). Ligado (padrão), essa "
            "reanálise roda sozinha, em segundo plano, logo depois do mapeamento (após a espera abaixo), e o clique "
            "em \"Corrigir\" é mais rápido. Desligado, tudo roda só quando você clica.")
        self.fix_prepare_cooldown = QDoubleSpinBox()
        self.fix_prepare_cooldown.setRange(*FIX_PREPARE_COOLDOWN_RANGE)
        self.fix_prepare_cooldown.setDecimals(0)
        self.fix_prepare_cooldown.setSingleStep(1.0)
        self.fix_prepare_cooldown.setSuffix(" s")
        self.fix_prepare_cooldown.setToolTip(
            "Espera entre o fim do mapeamento da espessura e o início da pré-análise (padrão: %g s). "
            "Evita gastar processamento enquanto você ainda está mexendo no modelo; se a malha mudar nesse tempo, "
            "a espera recomeça." % DEFAULT_FIX_PREPARE_COOLDOWN_S)
        fix_group = QGroupBox("Pontos finos: botão \"Corrigir\"")
        fix_form = QFormLayout(fix_group)
        fix_form.addRow(self.fix_prepare_check)
        fix_form.addRow("Espera antes da pré-análise:", self.fix_prepare_cooldown)
        self._viewer_groups.extend([thickness, system_group, fix_group])

        # ---- detector de saliências para TPU (pontas e quinas agudas, em azul)
        salience = QGroupBox("Overhang: áreas sem suporte de impressão (azul)")
        salience_form = QFormLayout(salience)
        self.salience_check = QCheckBox("Analisar overhang na pré-visualização 3D")
        self.salience_check.setToolTip(
            "Pinta de AZUL as faces voltadas para baixo além do ângulo limite (sem suporte de impressão), com as "
            "costas da capa na mesa. Só lê a malha; não altera o projeto.")
        self.salience_holes = QCheckBox("Ignorar as áreas de furo (laterais, tampa e tela)")
        self.salience_holes.setToolTip(
            "Ligado (padrão): as quinas da boca dos furos passantes (botões, conectores, câmera...) não são marcadas. "
            "O furo é feito por um corte conhecido do projeto, então essas quinas são esperadas.")
        self.salience_edges = QCheckBox("Marcar também arestas vivas compridas (não só pontas)")
        self.salience_edges.setToolTip(
            "Ligado (padrão): além das pontas e cantos, as cristas agudas ficam azuis ao longo de toda a aresta. "
            "Desligado: só pontas e cantos agudos.")
        self.salience_radius = QDoubleSpinBox()
        self.salience_radius.setRange(*SALIENCE_RADIUS_RANGE)
        self.salience_radius.setDecimals(2)
        self.salience_radius.setSingleStep(0.05)
        self.salience_radius.setSuffix(" mm")
        self.salience_radius.setToolTip(
            "Raio de arredondamento mínimo aceito (padrão 0,40 mm, o diâmetro típico do bico). Uma quina convexa com "
            "raio menor que isto é saliência; arredondamentos (bevel) com raio igual ou maior não são.")
        self.salience_angle = QDoubleSpinBox()
        self.salience_angle.setRange(*SALIENCE_ANGLE_RANGE)
        self.salience_angle.setDecimals(0)
        self.salience_angle.setSingleStep(5.0)
        self.salience_angle.setSuffix(" °")
        self.salience_angle.setToolTip(
            "Ângulo limite de overhang, medido a partir da vertical (padrão 70°). 0° = parede em pé, 90° = teto "
            "plano. Só o que passa do limite fica azul.")
        self.salience_feature = QDoubleSpinBox()
        self.salience_feature.setRange(*SALIENCE_FEATURE_RANGE)
        self.salience_feature.setDecimals(2)
        self.salience_feature.setSingleStep(0.1)
        self.salience_feature.setSuffix(" mm")
        self.salience_feature.setToolTip(
            "Saliências menores que isto são finas demais ou de resolução baixa demais para a impressão 3D e são "
            "ignoradas (padrão 0,60 mm).")
        salience_form.addRow(self.salience_check)
        salience_form.addRow(self.salience_holes)
        salience_form.addRow("Ângulo limite de overhang:", self.salience_angle)
        self.salience_edges.hide()                 # opções das quinas agudas: não se aplicam a overhang
        self.salience_radius.hide()
        salience_form.addRow("Tamanho mínimo ignorado:", self.salience_feature)
        self._viewer_groups.append(salience)
        layout.addStretch(1)

        self.language_combo.currentIndexChanged.connect(self._on_app_changed)
        self.autosave_check.toggled.connect(self._on_app_changed)
        self.autosave_delay.valueChanged.connect(self._on_app_changed)
        self.preview_delay.valueChanged.connect(self._on_app_changed)
        self.translucent_check.toggled.connect(self._on_app_changed)
        self.translucency.valueChanged.connect(self._on_app_changed)
        self.translucent_default_check.toggled.connect(self._on_app_changed)
        self.marks_default_check.toggled.connect(self._on_app_changed)
        self.engine_threads.valueChanged.connect(self._on_app_changed)
        self.texture_use_disk.toggled.connect(self._on_app_changed)
        self.texture_ram_percent.valueChanged.connect(self._on_app_changed)
        for _check in self._texture_mesh_checks.values():
            _check.toggled.connect(self._on_app_changed)
        self.thickness_check.toggled.connect(self._on_app_changed)
        self.thickness_interval.valueChanged.connect(self._on_app_changed)
        self.thickness_processes.toggled.connect(self._on_app_changed)
        self.thickness_system.currentIndexChanged.connect(self._on_thickness_system_changed)
        self.precise_spacing.valueChanged.connect(self._on_app_changed)
        self.highlight_check.toggled.connect(self._on_app_changed)
        self.thickness_min.valueChanged.connect(self._on_app_changed)
        self.fix_prepare_check.toggled.connect(self._on_app_changed)
        self.fix_prepare_cooldown.valueChanged.connect(self._on_app_changed)
        self.salience_check.toggled.connect(self._on_app_changed)
        self.salience_holes.toggled.connect(self._on_app_changed)
        self.salience_edges.toggled.connect(self._on_app_changed)
        self.salience_angle.valueChanged.connect(self._on_app_changed)
        self.salience_radius.valueChanged.connect(self._on_app_changed)
        self.salience_feature.valueChanged.connect(self._on_app_changed)
        return tab

    # ======================================================== Visualizador 3D

    def _build_viewer_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        light = QGroupBox("Iluminação e sombras")
        light_form = QFormLayout(light)
        self.shadows_check = QCheckBox("Iluminação com sombras (modo novo)")
        self.shadows_check.setToolTip(
            "Ligado: luz FIXA no modelo, com sombras projetadas e brilho, para ver melhor os detalhes. "
            "A sombra é calculada UMA vez por modelo (e de novo só quando o modelo muda): girar a câmera não "
            "recalcula nada. Desligado: iluminação simples, com a luz presa à câmera, sem sombras nem brilho "
            "(aspecto fosco e uniforme; mais leve). A pintura de destaque (vermelho, amarelo e azul) nunca recebe "
            "sombra nem translucidez. Este é o ÚNICO lugar que alterna o modo (o visualizador não tem botão para "
            "isso); a mudança vale na hora. Padrão: ligado.")
        self.shadow_size_combo = QComboBox()
        for size in SHADOW_SIZES:
            label = {1024: "Rápida (1024)", 2048: "Equilibrada (2048)", 4096: "Detalhada (4096)"}.get(size, str(size))
            self.shadow_size_combo.addItem(label, size)
        self.shadow_size_combo.setToolTip(
            "Resolução do mapa de sombra. Maior = bordas de sombra mais nítidas; usa mais memória de vídeo e "
            "demora um pouco mais para calcular (só uma vez por modelo). Padrão: Equilibrada (%d)."
            % DEFAULT_SHADOW_SIZE)
        light_form.addRow(self.shadows_check)
        light_form.addRow("Qualidade da sombra:", self.shadow_size_combo)
        layout.addWidget(light)
        layout.addWidget(self._build_gpu_group())
        for group in self._viewer_groups:
            layout.addWidget(group)
        layout.addStretch(1)
        self.shadows_check.toggled.connect(self._on_app_changed)
        self.shadow_size_combo.currentIndexChanged.connect(self._on_app_changed)
        return tab

    # ================================================================== GPU

    def _build_gpu_group(self):
        """Aceleração por GPU (placas AMD e NVIDIA): desenho do 3D (3D Viewer e teste de textura) e cálculo do texturizador."""
        box = QGroupBox("GPU (placa de vídeo AMD / NVIDIA)")
        form = QFormLayout(box)
        self.gpu_enabled_check = QCheckBox("Usar a GPU para desenhar o 3D (3D Viewer e teste de textura)")
        self.gpu_enabled_check.setToolTip(
            "Ligado: o OpenGL usa a placa de vídeo. Desligado: o 3D é desenhado pela CPU (renderização por software), "
            "bem mais lento; serve só para computadores com driver de vídeo problemático. Vale na próxima abertura "
            "do programa. Padrão: ligado.")
        self.gpu_power_combo = QComboBox()
        self.gpu_power_combo.addItem("Placa dedicada (NVIDIA/AMD)", "high")
        self.gpu_power_combo.addItem("Automático (o sistema decide)", "auto")
        self.gpu_power_combo.addItem("Placa integrada (economiza bateria)", "low")
        self.gpu_power_combo.setToolTip(
            "Notebooks e PCs com duas placas (integrada + dedicada): qual delas desenha o 3D. No Windows grava a "
            "preferência de GPU do aplicativo (a mesma de Configurações > Sistema > Vídeo > Gráficos); no Linux usa "
            "PRIME/Optimus. Vale na próxima abertura do programa. Padrão: placa dedicada.")
        self.gpu_backend_combo = QComboBox()
        self.gpu_backend_combo.addItem("Automático (recomendado)", "auto")
        self.gpu_backend_combo.addItem("OpenGL do driver (desktop)", "opengl")
        self.gpu_backend_combo.addItem("Software (CPU, sem GPU)", "software")
        self.gpu_backend_combo.setToolTip(
            "Como o programa fala com a placa. Automático deixa o Qt escolher. Se o 3D não abre ou fica preto, "
            "tente 'OpenGL do driver' (e atualize o driver de vídeo); 'Software' funciona em qualquer máquina, mas "
            "sem GPU. Vale na próxima abertura do programa.")
        self.gpu_msaa_combo = QComboBox()
        for value in (0, 2, 4, 8):
            self.gpu_msaa_combo.addItem("Desligado" if value == 0 else "%dx" % value, value)
        self.gpu_msaa_combo.setToolTip(
            "Suavização de serrilhado (MSAA) nas bordas do modelo. Mais amostras = bordas mais lisas e mais "
            "trabalho para a GPU. Vale no próximo 3D Viewer aberto. Padrão: 4x.")
        self.gpu_vsync_check = QCheckBox("Sincronizar com o monitor (vsync)")
        self.gpu_vsync_check.setToolTip(
            "Ligado: no máximo a taxa do monitor, sem rasgos e com menos consumo. Desligado: a GPU desenha o mais "
            "rápido que puder (útil para medir desempenho). Padrão: ligado.")
        self.gpu_info_label = QLabel("")
        self.gpu_info_label.setWordWrap(True)
        self.gpu_info_label.setStyleSheet("font-size:11px;")
        self.gpu_detect_button = QPushButton("Detectar placas de vídeo")
        self.gpu_detect_button.clicked.connect(self._detect_gpus)
        form.addRow(self.gpu_enabled_check)
        form.addRow("Placa de vídeo:", self.gpu_power_combo)
        form.addRow("Caminho do OpenGL:", self.gpu_backend_combo)
        form.addRow("Suavização de bordas:", self.gpu_msaa_combo)
        form.addRow(self.gpu_vsync_check)
        form.addRow(self.gpu_info_label)
        form.addRow(self.gpu_detect_button)

        self.gpu_compute_check = QCheckBox("Texturizador na GPU (experimental): consulta de pontos mais próximos")
        self.gpu_compute_check.setToolTip(
            "Leva para a placa de vídeo (AMD, NVIDIA ou Intel) o cálculo 'ponto mais próximo em triângulos', que usa "
            "~20% do tempo da texturização. Precisão dupla (igual à CPU) e AUTOTESTE: se a placa não concordar com a "
            "CPU, ou der qualquer erro, o cálculo continua na CPU sozinho. Exige instalar 'pyopencl' (AMD/NVIDIA/"
            "Intel) ou 'cupy' (NVIDIA) no Python do programa. Ganho esperado: modesto (no máximo ~15-20% do tempo "
            "total). Padrão: desligado.")
        self.gpu_compute_device = QComboBox()
        self.gpu_compute_device.addItem("Automático (CUDA, depois OpenCL)", "auto")
        self.gpu_compute_device.addItem("CUDA (NVIDIA, via CuPy)", "cuda")
        self.gpu_compute_device.addItem("OpenCL (AMD / NVIDIA / Intel, via PyOpenCL)", "opencl")
        self.gpu_compute_min = QSpinBox()
        self.gpu_compute_min.setRange(*GPU_COMPUTE_MIN_POINTS_RANGE)
        self.gpu_compute_min.setSingleStep(5000)
        self.gpu_compute_min.setToolTip(
            "Só lotes com pelo menos este número de pares ponto-triângulo vão para a GPU; lotes menores são mais "
            "rápidos na CPU (enviar e receber da placa também custa). Padrão: %d." % DEFAULT_GPU_COMPUTE_MIN_POINTS)
        self.gpu_compute_status = QLabel("")
        self.gpu_compute_status.setWordWrap(True)
        self.gpu_compute_status.setStyleSheet("font-size:11px;")
        self.gpu_compute_test = QPushButton("Testar GPU de cálculo")
        self.gpu_compute_test.clicked.connect(self._test_gpu_compute)
        form.addRow(self.gpu_compute_check)
        form.addRow("Dispositivo:", self.gpu_compute_device)
        form.addRow("Lote mínimo (pares):", self.gpu_compute_min)
        form.addRow(self.gpu_compute_status)
        form.addRow(self.gpu_compute_test)

        for w in (self.gpu_enabled_check, self.gpu_vsync_check, self.gpu_compute_check):
            w.toggled.connect(self._on_app_changed)
        for w in (self.gpu_power_combo, self.gpu_backend_combo, self.gpu_msaa_combo, self.gpu_compute_device):
            w.currentIndexChanged.connect(self._on_app_changed)
        self.gpu_compute_min.valueChanged.connect(self._on_app_changed)
        return box

    def _update_gpu_enabled(self):
        for w in (self.gpu_power_combo, self.gpu_backend_combo, self.gpu_msaa_combo, self.gpu_vsync_check):
            w.setEnabled(self.gpu_enabled_check.isChecked())
        for w in (self.gpu_compute_device, self.gpu_compute_min):
            w.setEnabled(self.gpu_compute_check.isChecked())

    def _refresh_gpu_labels(self):
        from gpu_accel import render as gpu_render
        from gpu_accel.compute import gpu as gpu_compute
        self.gpu_info_label.setText(gpu_render.describe_active())
        self.gpu_compute_status.setText(gpu_compute.status())

    def _detect_gpus(self):
        from gpu_accel import detect
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            gpus = detect.list_gpus()
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, "Placas de vídeo", detect.summarize(gpus))

    def _test_gpu_compute(self):
        from gpu_accel import compute
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ok, text = compute.probe()
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_gpu_labels()
        (QMessageBox.information if ok else QMessageBox.warning)(self, "GPU de cálculo", text)

    # ================================================================== CAD

    def _build_cad_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        snap = QGroupBox("Ímã (snap)")
        form = QFormLayout(snap)
        self.snap_check = QCheckBox("Alinhar objetos automaticamente ao mover")
        self.snap_threshold = QDoubleSpinBox()
        self.snap_threshold.setRange(1.0, 40.0)
        self.snap_threshold.setSingleStep(1.0)
        self.snap_threshold.setDecimals(0)
        self.snap_threshold.setSuffix(" px")
        self.snap_threshold.setToolTip("Distância na tela em que o ímã puxa o objeto.")
        form.addRow(self.snap_check)
        form.addRow("Distância do ímã:", self.snap_threshold)
        layout.addWidget(snap)

        # ---- automações que agilizam o desenho (todas ligadas por padrão)
        auto = QGroupBox("Agilizar o desenho")
        auto_layout = QVBoxLayout(auto)
        self._auto_checks = {}
        for field, text in _CAD_AUTOMATION_OPTIONS:
            check = QCheckBox(text)
            auto_layout.addWidget(check)
            check.toggled.connect(self._on_app_changed)
            self._auto_checks[field] = check
        layout.addWidget(auto)

        # ---- tamanho REAL dos conectores (usado pelo retângulo automático)
        sizes = QGroupBox("Tamanho real dos conectores (retângulo automático)")
        sizes_form = QFormLayout(sizes)
        sizes.setToolTip(
            "Tamanho real do conector do aparelho. NÃO é o furo da capinha: o furo "
            "(com folga para o cabo) fica no medidas_padrao.json."
        )
        self._connector_spins = {}
        for field, text in _CAD_CONNECTOR_SIZE_FIELDS:
            spin = QDoubleSpinBox()
            spin.setRange(0.5, 40.0)
            spin.setDecimals(2)
            spin.setSingleStep(0.1)
            spin.setSuffix(" mm")
            spin.valueChanged.connect(self._on_app_changed)
            sizes_form.addRow(text, spin)
            self._connector_spins[field] = spin
        layout.addWidget(sizes)

        layout.addStretch(1)
        self.snap_check.toggled.connect(self._on_app_changed)
        self.snap_threshold.valueChanged.connect(self._on_app_changed)
        return tab

    def _load_app_settings(self):
        self._loading = True
        try:
            index = self.language_combo.findData(self._app.language)
            self.language_combo.setCurrentIndex(max(index, 0))
            self.auto_update_check.setChecked(self._app.auto_update_enabled)
            self.auto_update_hours.setValue(self._app.auto_update_interval_hours)
            self.auto_update_hours.setEnabled(self._app.auto_update_enabled)
            self.autosave_check.setChecked(self._app.autosave_enabled)
            self.autosave_delay.setValue(self._app.autosave_delay_ms / 1000.0)
            self.autosave_delay.setEnabled(self._app.autosave_enabled)
            self.preview_delay.setValue(self._app.preview_delay_s)
            self.shadows_check.setChecked(self._app.viewer_shadows_enabled)
            self.shadow_size_combo.setCurrentIndex(max(self.shadow_size_combo.findData(self._app.viewer_shadow_size), 0))
            self.shadow_size_combo.setEnabled(self._app.viewer_shadows_enabled)
            self.gpu_enabled_check.setChecked(self._app.gpu_enabled)
            self.gpu_power_combo.setCurrentIndex(max(self.gpu_power_combo.findData(self._app.gpu_power), 0))
            self.gpu_backend_combo.setCurrentIndex(max(self.gpu_backend_combo.findData(self._app.gpu_backend), 0))
            self.gpu_msaa_combo.setCurrentIndex(max(self.gpu_msaa_combo.findData(self._app.gpu_msaa), 0))
            self.gpu_vsync_check.setChecked(self._app.gpu_vsync)
            self.gpu_compute_check.setChecked(self._app.gpu_compute_enabled)
            self.gpu_compute_device.setCurrentIndex(max(self.gpu_compute_device.findData(self._app.gpu_compute_device), 0))
            self.gpu_compute_min.setValue(self._app.gpu_compute_min_points)
            self._update_gpu_enabled()
            self._refresh_gpu_labels()
            self.translucent_check.setChecked(self._app.preview_translucent)
            self.translucency.setValue(int(round(self._app.preview_translucency * 100)))
            self.translucency.setEnabled(self._app.preview_translucent)
            self.translucent_default_check.setChecked(self._app.preview_translucent_default_on)
            self.translucent_default_check.setEnabled(self._app.preview_translucent)
            self.marks_default_check.setChecked(self._app.preview_marks_default_on)
            self.engine_threads.setValue(self._app.engine_threads)
            self.texture_use_disk.setChecked(self._app.texture_use_disk)
            self.texture_ram_percent.setValue(self._app.texture_ram_percent)
            for _field, _check in self._texture_mesh_checks.items():
                _check.setChecked(bool(getattr(self._app, _field)))
            self.thickness_check.setChecked(self._app.thickness_check_enabled)
            self.thickness_interval.setValue(self._app.thickness_check_interval_s)
            self.thickness_interval.setEnabled(self._app.thickness_check_enabled)
            self.thickness_processes.setChecked(self._app.thickness_processes)
            self._set_system_combo(self._app.thickness_system)
            self.precise_spacing.setValue(self._app.thickness_precise_spacing_mm)
            self.precise_spacing.setEnabled(self._app.thickness_system == "precise")
            self.highlight_check.setChecked(self._app.thickness_highlight_enabled)
            self.thickness_min.setValue(self._app.thickness_min_mm)
            self.fix_prepare_check.setChecked(self._app.thickness_fix_prepare_enabled)
            self.fix_prepare_cooldown.setValue(self._app.thickness_fix_prepare_cooldown_s)
            self.fix_prepare_cooldown.setEnabled(self._app.thickness_fix_prepare_enabled
                                                 and self._app.thickness_check_enabled)
            self.fix_prepare_check.setEnabled(self._app.thickness_check_enabled)
            self.salience_check.setChecked(self._app.salience_check_enabled)
            self.salience_holes.setChecked(self._app.salience_ignore_holes)
            self.salience_edges.setChecked(self._app.salience_include_edges)
            self.salience_angle.setValue(self._app.salience_min_angle_deg)
            self.salience_radius.setValue(self._app.salience_min_radius_mm)
            self.salience_feature.setValue(self._app.salience_min_feature_mm)
            for w in (self.salience_holes, self.salience_edges, self.salience_angle, self.salience_radius, self.salience_feature):
                w.setEnabled(self._app.salience_check_enabled)
            self.snap_check.setChecked(self._app.snap_enabled)
            self.snap_threshold.setValue(self._app.snap_threshold_px)
            self.snap_threshold.setEnabled(self._app.snap_enabled)
            for field, check in self._auto_checks.items():
                check.setChecked(bool(getattr(self._app, field)))
            for field, spin in self._connector_spins.items():
                spin.setValue(float(getattr(self._app, field)))
        finally:
            self._loading = False

    def _on_auto_update_changed(self, *_args):
        if self._loading:
            return
        self._app.auto_update_enabled = self.auto_update_check.isChecked()
        self._app.auto_update_interval_hours = self.auto_update_hours.value()
        self.auto_update_hours.setEnabled(self._app.auto_update_enabled)
        self._on_app_changed()
        self._apply_auto_update_schedule()

    def _apply_auto_update_schedule(self):
        from updates import scheduler
        ok, message = scheduler.set_auto_update(self._app.auto_update_enabled, self._app.auto_update_interval_hours)
        if not ok:
            QMessageBox.warning(self, "Atualizações",
                                "Não foi possível ajustar a tarefa agendada. A atualização automática continua "
                                f"valendo ao abrir o programa.\n\n{message}")

    def _on_app_changed(self, *_args):
        if self._loading:
            return
        self._app.language = self.language_combo.currentData() or "pt-BR"
        self._app.autosave_enabled = self.autosave_check.isChecked()
        self._app.autosave_delay_ms = int(round(self.autosave_delay.value() * 1000))
        self._app.preview_delay_s = self.preview_delay.value()
        self._app.viewer_shadows_enabled = self.shadows_check.isChecked()
        self._app.viewer_shadow_size = int(self.shadow_size_combo.currentData() or DEFAULT_SHADOW_SIZE)
        self.shadow_size_combo.setEnabled(self.shadows_check.isChecked())
        self._app.gpu_enabled = self.gpu_enabled_check.isChecked()
        self._app.gpu_power = self.gpu_power_combo.currentData() or "high"
        self._app.gpu_backend = self.gpu_backend_combo.currentData() or "auto"
        self._app.gpu_msaa = int(self.gpu_msaa_combo.currentData() or 0)
        self._app.gpu_vsync = self.gpu_vsync_check.isChecked()
        self._app.gpu_compute_enabled = self.gpu_compute_check.isChecked()
        self._app.gpu_compute_device = self.gpu_compute_device.currentData() or "auto"
        self._app.gpu_compute_min_points = self.gpu_compute_min.value()
        self._update_gpu_enabled()
        self._app.preview_translucent = self.translucent_check.isChecked()
        self._app.preview_translucency = self.translucency.value() / 100.0
        self.translucency.setEnabled(self.translucent_check.isChecked())
        self._app.preview_translucent_default_on = self.translucent_default_check.isChecked()
        self.translucent_default_check.setEnabled(self.translucent_check.isChecked())
        self._app.preview_marks_default_on = self.marks_default_check.isChecked()
        self._app.engine_threads = self.engine_threads.value()
        self._app.texture_use_disk = self.texture_use_disk.isChecked()
        self._app.texture_ram_percent = self.texture_ram_percent.value()
        for _field, _check in self._texture_mesh_checks.items():
            setattr(self._app, _field, _check.isChecked())
        self._app.thickness_check_enabled = self.thickness_check.isChecked()
        self._app.thickness_check_interval_s = self.thickness_interval.value()
        self._app.thickness_processes = self.thickness_processes.isChecked()
        self._app.thickness_system = self.thickness_system.currentData() or "native"
        self._app.thickness_precise_spacing_mm = self.precise_spacing.value()
        self._app.thickness_highlight_enabled = self.highlight_check.isChecked()
        self._app.thickness_min_mm = self.thickness_min.value()
        self._app.thickness_fix_prepare_enabled = self.fix_prepare_check.isChecked()
        self._app.thickness_fix_prepare_cooldown_s = self.fix_prepare_cooldown.value()
        self._app.salience_check_enabled = self.salience_check.isChecked()
        self._app.salience_ignore_holes = self.salience_holes.isChecked()
        self._app.salience_include_edges = self.salience_edges.isChecked()
        self._app.salience_min_angle_deg = self.salience_angle.value()
        self._app.salience_min_radius_mm = self.salience_radius.value()
        self._app.salience_min_feature_mm = self.salience_feature.value()
        self._app.snap_enabled = self.snap_check.isChecked()
        self._app.snap_threshold_px = self.snap_threshold.value()
        for field, check in self._auto_checks.items():
            setattr(self._app, field, check.isChecked())
        for field, spin in self._connector_spins.items():
            setattr(self._app, field, spin.value())
        self._app.normalize()
        self.autosave_delay.setEnabled(self._app.autosave_enabled)
        self.thickness_interval.setEnabled(self._app.thickness_check_enabled)
        self.highlight_check.setEnabled(self._app.thickness_check_enabled)
        self.fix_prepare_check.setEnabled(self._app.thickness_check_enabled)
        self.fix_prepare_cooldown.setEnabled(self._app.thickness_fix_prepare_enabled
                                             and self._app.thickness_check_enabled)
        for w in (self.salience_holes, self.salience_edges, self.salience_angle, self.salience_radius, self.salience_feature):
            w.setEnabled(self._app.salience_check_enabled)
        self.snap_threshold.setEnabled(self._app.snap_enabled)
        try:
            self._app.save(self._path)
        except OSError as exc:
            QMessageBox.warning(self, "Configurações", f"Não foi possível salvar as configurações.\n\n{exc}")
        self.app_settings_changed.emit(self._app)

    # =============================================================== Rede P2P

    def _build_network_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        if self._service is None:
            msg = QLabel(
                "O compartilhamento não pôde ser iniciado neste computador.\n"
                + (self._controller.init_error or "")
                + "\n\nO editor continua funcionando normalmente."
            )
            msg.setTextFormat(Qt.PlainText)
            msg.setWordWrap(True)
            layout.addWidget(msg)
            layout.addStretch(1)
            return tab

        # ---- ativar / desativar
        net = QGroupBox("Contribuição com a rede")
        net_layout = QVBoxLayout(net)
        self.status_widget = NetworkStatusWidget(self._controller)
        net_layout.addWidget(self.status_widget)
        self.network_hint = QLabel("")
        self.network_hint.setWordWrap(True)
        self.network_hint.setTextFormat(Qt.PlainText)
        self.network_hint.setStyleSheet("color:gray;")
        net_layout.addWidget(self.network_hint)
        row = QHBoxLayout()
        self.network_button = QPushButton("")
        self.network_button.clicked.connect(self._toggle_network)
        row.addWidget(self.network_button)
        row.addStretch(1)
        net_layout.addLayout(row)
        layout.addWidget(net)

        # ---- limites simultâneos
        limits = QGroupBox("Transferências simultâneas")
        limits_form = QFormLayout(limits)
        self.upload_spin = QSpinBox()
        self.upload_spin.setRange(1, 32)
        self.upload_spin.setToolTip("Quantos envios para outros usuários ao mesmo tempo (padrão: 10).")
        self.download_spin = QSpinBox()
        self.download_spin.setRange(1, 10)
        self.download_spin.setToolTip("Quantos downloads ao mesmo tempo (padrão: 10).")
        self.sources_spin = QSpinBox()
        self.sources_spin.setRange(1, 16)
        self.sources_spin.setToolTip(
            "Máximo de sementes para baixar um arquivo (padrão: 15). O download começa com UMA semente (a que "
            "respondeu primeiro); se em 10 s não terminou, entra mais uma, e assim por diante até este máximo. "
            "Havendo mais sementes, só as de maior velocidade são mantidas.")
        limits_form.addRow("Upload (envios):", self.upload_spin)
        limits_form.addRow("Download (recebimentos):", self.download_spin)
        limits_form.addRow("Sementes por arquivo:", self.sources_spin)
        resources_row = QHBoxLayout()
        resources_row.addStretch(1)
        self.resources_button = QPushButton("Espaço em disco...")
        self.resources_button.clicked.connect(self._open_resources)
        resources_row.addWidget(self.resources_button)
        self.tempdb_button = QPushButton("Banco temporário...")
        self.tempdb_button.setToolTip("Quanto do disco a rede pode usar para deixar baixado, de antemão, o que "
                                      "mais se procura (mínimo 5%).")
        self.tempdb_button.clicked.connect(self._open_tempdb)
        resources_row.addWidget(self.tempdb_button)
        limits_form.addRow(resources_row)
        layout.addWidget(limits)

        # ---- limite de velocidade (padrão: infinito)
        speed = QGroupBox("Limite de velocidade")
        speed_form = QFormLayout(speed)
        self.upload_rate_spin = self._rate_spin("Velocidade média máxima de envio.")
        self.download_rate_spin = self._rate_spin("Velocidade média máxima de recebimento.")
        speed_form.addRow("Upload (envio):", self.upload_rate_spin)
        speed_form.addRow("Download (recebimento):", self.download_rate_spin)
        layout.addWidget(speed)

        # ---- privacidade
        privacy = QGroupBox("Privacidade")
        privacy_layout = QVBoxLayout(privacy)
        self.catalog_check = QCheckBox("Mostrar aos outros usuários a lista do que eu guardo")
        self.serve_check = QCheckBox("Permitir que outros usuários baixem o que eu guardo")
        self.portmap_check = QCheckBox(
            "Abrir uma porta no meu roteador automaticamente (UPnP/NAT-PMP; vale ao ligar a rede)")
        self.punch_check = QCheckBox(
            "Tentar conexão direta mesmo sem porta aberta (furo de NAT; vale ao ligar a rede)")
        for check in (self.catalog_check, self.serve_check, self.portmap_check, self.punch_check):
            privacy_layout.addWidget(check)
        layout.addWidget(privacy)

        # ---- moderação
        moderation = QGroupBox("Moderação")
        moderation_layout = QHBoxLayout(moderation)
        moderation_layout.addWidget(QLabel("Ocultar sozinho com"))
        self.threshold_spin = QSpinBox()
        self.threshold_spin.setRange(0, 50)
        self.threshold_spin.setSpecialValueText("nunca")
        self.threshold_spin.setSuffix(" denúncias")
        self.threshold_spin.setToolTip(
            "Quantos usuários DIFERENTES precisam denunciar para o projeto sumir deste computador. "
            "0 = nunca. Você sempre pode mostrar de novo."
        )
        moderation_layout.addWidget(self.threshold_spin)
        self.accept_reports_check = QCheckBox("Receber denúncias")
        self.share_reports_check = QCheckBox("Repassar denúncias")
        moderation_layout.addWidget(self.accept_reports_check)
        moderation_layout.addWidget(self.share_reports_check)
        moderation_layout.addStretch(1)
        trusted = QPushButton("Moderadores de confiança...")
        trusted.clicked.connect(self._manage_moderators)
        blocked = QPushButton("Autores bloqueados...")
        blocked.clicked.connect(self._manage_blocked_authors)
        moderation_layout.addWidget(trusted)
        moderation_layout.addWidget(blocked)
        layout.addWidget(moderation)
        layout.addStretch(1)

        self.upload_spin.valueChanged.connect(self._on_limits_changed)
        self.download_spin.valueChanged.connect(self._on_limits_changed)
        self.sources_spin.valueChanged.connect(self._on_limits_changed)
        self.upload_rate_spin.valueChanged.connect(self._on_limits_changed)
        self.download_rate_spin.valueChanged.connect(self._on_limits_changed)
        for check in (self.catalog_check, self.serve_check, self.portmap_check, self.punch_check):
            check.toggled.connect(self._on_policy_changed)
        self.threshold_spin.editingFinished.connect(self._on_moderation_policy_changed)
        self.accept_reports_check.toggled.connect(self._on_moderation_policy_changed)
        self.share_reports_check.toggled.connect(self._on_moderation_policy_changed)
        return tab

    @staticmethod
    def _rate_spin(tip):
        """Caixa de velocidade em KB/s; 0 = \"infinito\" (padrão, sem limite)."""
        spin = QSpinBox()
        spin.setRange(0, 1_000_000)
        spin.setSingleStep(100)
        spin.setSuffix(" KB/s")
        spin.setSpecialValueText("infinito")
        spin.setToolTip(f"{tip} Padrão: infinito (sem limite). Com limite, o mínimo é 1 KB/s.")
        return spin

    def _load_network_settings(self):
        service = self._service
        self._loading = True
        try:
            limits = service.resource_limits()
            self.upload_spin.setValue(int(limits["max_uploads"]))
            self.download_spin.setValue(int(limits["max_downloads"]))
            self.sources_spin.setValue(int(limits["max_sources"]))
            self.upload_rate_spin.setValue(int(limits["upload_rate_bps"]) // 1024)
            self.download_rate_spin.setValue(int(limits["download_rate_bps"]) // 1024)
            self.catalog_check.setChecked(service.settings.share_catalog)
            self.serve_check.setChecked(service.settings.serve_enabled)
            self.portmap_check.setChecked(service.settings.auto_port_mapping)
            self.punch_check.setChecked(service.settings.auto_hole_punch)
            self.threshold_spin.setValue(service.moderation.cfg.auto_hide_threshold)
            self.accept_reports_check.setChecked(service.moderation.cfg.accept_reports)
            self.share_reports_check.setChecked(service.moderation.cfg.share_reports)
        finally:
            self._loading = False

    # ---- ativar / desativar

    def _update_network_widgets(self):
        controller = self._controller
        self.status_widget.refresh()
        active = controller.network_running or controller.network_enabled
        self.network_button.setEnabled(not controller.busy)
        self.network_button.setText(
            "Desativar minha contribuição com a rede" if active else "Ativar a rede da comunidade"
        )
        if controller.busy:
            self.network_hint.setText("Aguarde...")
        elif active:
            self.network_hint.setText(
                "A rede está ativa. O módulo em segundo plano inicia com o Windows (pelo Agendador de Tarefas) "
                "para a comunidade continuar funcionando; ele aparece no Gerenciador de Tarefas com o nome do programa."
            )
        else:
            self.network_hint.setText(
                "A rede está desativada. Você ainda pode usar o CAD e o que já baixou."
            )

    def _toggle_network(self):
        controller = self._controller
        if controller.network_running or controller.network_enabled:
            p2p_flows.disable_network(self, controller)
        else:
            p2p_flows.enable_network(self, controller)

    # ---- limites e privacidade

    def _on_limits_changed(self, *_args):
        if self._loading:
            return
        try:
            self._service.update_resources(
                max_uploads=self.upload_spin.value(), max_downloads=self.download_spin.value(),
                max_sources=self.sources_spin.value(),
                upload_rate_bps=self.upload_rate_spin.value() * 1024,
                download_rate_bps=self.download_rate_spin.value() * 1024,
            )
        except ShareError as exc:
            QMessageBox.warning(self, "Limites", str(exc))
        self._load_network_settings()

    def _open_tempdb(self):
        TempDbDialog(self._service, self).exec()

    def _open_resources(self):
        ResourcesDialog(self._service, self, show_concurrency=False, show_speed=False).exec()
        self._load_network_settings()

    def _on_policy_changed(self, _checked=False):
        if self._loading:
            return
        self._service.update_sharing_policy(
            share_catalog=self.catalog_check.isChecked(),
            serve_enabled=self.serve_check.isChecked(),
            auto_port_mapping=self.portmap_check.isChecked(),
            auto_hole_punch=self.punch_check.isChecked(),
        )

    # ---- moderação

    def _on_moderation_policy_changed(self, _checked=False):
        if self._loading:
            return
        try:
            self._service.update_moderation_policy(
                auto_hide_threshold=self.threshold_spin.value(),
                accept_reports=self.accept_reports_check.isChecked(),
                share_reports=self.share_reports_check.isChecked(),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Moderação", str(exc))
        self._controller.catalog_changed.emit()

    def _manage_blocked_authors(self):
        rows = self._service.moderation.blocked_authors()
        if not rows:
            QMessageBox.information(self, "Autores bloqueados", "Você não bloqueou nenhum autor.")
            return
        lines = "\n".join(f"• {row['author_id']}" for row in rows)
        answer = QMessageBox.question(
            self, "Autores bloqueados",
            f"Autores bloqueados:\n\n{lines}\n\nDesbloquear TODOS?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            for row in rows:
                self._service.unblock_author(row["author_id"])
            self._controller.catalog_changed.emit()

    def _manage_moderators(self):
        from PySide6.QtWidgets import QInputDialog
        rows = self._service.moderation.trusted_moderators()
        current = "\n".join(f"• {r['label'] or '(sem nome)'}  {r['node_id'][:16]}…" for r in rows) or "(nenhum)"
        text, ok = QInputDialog.getText(
            self, "Moderadores de confiança",
            "As denúncias de um moderador de confiança bastam para ocultar um projeto aqui.\n"
            f"Seu identificador (para os outros confiarem em você):\n{self._service.node_id}\n\n"
            f"Atuais:\n{current}\n\n"
            "Para ADICIONAR, cole o identificador (64 caracteres). Para REMOVER, digite "
            "\"remover\" seguido do identificador.",
        )
        text = (text or "").strip()
        if not ok or not text:
            return
        try:
            if text.lower().startswith("remover"):
                target = text[7:].strip().lower()
                matches = [r["node_id"] for r in rows if r["node_id"].startswith(target)] if target else []
                if len(matches) != 1:
                    raise ShareError("Informe o identificador (ou o começo dele) de um moderador da lista.")
                self._service.untrust_moderator(matches[0])
            else:
                self._service.trust_moderator(text.lower())
        except ShareError as exc:
            QMessageBox.warning(self, "Moderadores de confiança", str(exc))
            return
        self._controller.catalog_changed.emit()

    # ------------------------------------------------------------- abrir

    def show_network_tab(self):
        self.tabs.setCurrentIndex(3)
