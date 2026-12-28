"""
Sistema de salvamento seguro do projeto.

Este módulo concentra toda a lógica de:

- Salvar (mantendo sempre o mesmo arquivo principal depois do
  primeiro "Salvar como...", sem repetir o diálogo nos cliques
  seguintes);
- Backup único (sempre a versão anterior do arquivo principal,
  nunca uma lista crescente de backups);
- Auto Save (um único arquivo, continuamente atualizado);
- Recuperação automática de projeto após um fechamento
  inesperado (travamento, queda de energia, encerramento pelo
  Gerenciador de Tarefas, etc.).

O SaveManager NÃO conhece a interface gráfica: recebe um objeto
Project (que sabe se transformar em/vir de um dict, via
to_dict()/load_from_dict()) e caminhos de arquivo, e devolve
resultados simples (bool / dict) ou levanta OSError. A camada de
UI (EditorPage/MainWindow) decide o que mostrar ao usuário.
"""

import json
import logging
import shutil
import os
import tempfile
import time

from PySide6.QtCore import QStandardPaths

from project.project import Project


# Nome único do arquivo de Auto Save (nunca é criado mais de um).
logger = logging.getLogger("UniversalCaseDesigner")

AUTOSAVE_FILENAME = "autosave.ucdproj"

# Metadados do Auto Save: a que projeto ele pertence e quando foi
# gravado pela última vez. Necessário para decidir, na próxima
# abertura do programa, se vale a pena oferecer recuperação.
AUTOSAVE_META_FILENAME = "autosave.meta.json"

# Sufixo do único arquivo de backup, sempre substituído pela
# versão anterior do arquivo principal.
BACKUP_SUFFIX = ".backup"
BACKUP_HISTORY_LIMIT = 20


class SaveManager:
    """
    Controla o arquivo principal do projeto, o backup único e o
    Auto Save de UM projeto por vez (o editor só mantém um
    projeto aberto de cada vez).
    """

    # ==================================================
    # Inicialização
    # ==================================================

    def __init__(self, app_data_dir=None):

        # Arquivo principal do projeto: None até o usuário salvar
        # pela primeira vez (ou abrir um projeto existente do
        # disco). A partir daí, "Salvar" grava direto nele, sem
        # abrir novamente o diálogo "Salvar como".
        self.main_filepath = None

        # Pasta usada para o Auto Save. É sempre a mesma,
        # independente de qual projeto está aberto no momento,
        # então o Auto Save é sempre um único arquivo.
        self.app_data_dir = app_data_dir or self._default_app_data_dir()

        os.makedirs(
            self.app_data_dir,
            exist_ok=True
        )

        self.autosave_path = os.path.join(
            self.app_data_dir,
            AUTOSAVE_FILENAME
        )

        self.autosave_meta_path = os.path.join(
            self.app_data_dir,
            AUTOSAVE_META_FILENAME
        )

    @staticmethod
    def _default_app_data_dir():
        """
        Auto Save em data/autosave (ao lado do programa). Apagar a pasta "data" zera o programa de fábrica.
        O Auto Save que versões anteriores deixaram na pasta de dados do usuário/SO é MOVIDO para cá uma vez.
        """

        from app_paths import data_dir, migrate_legacy_dir

        new_dir = data_dir("autosave")

        old_base = QStandardPaths.writableLocation(
            QStandardPaths.AppDataLocation
        )

        if old_base and os.path.isdir(old_base):

            for name in (AUTOSAVE_FILENAME, AUTOSAVE_META_FILENAME):

                old_file = os.path.join(old_base, name)

                target = os.path.join(new_dir, name)

                if os.path.isfile(old_file) and not os.path.exists(target):

                    try:
                        shutil.move(old_file, target)
                    except OSError:
                        pass

        return new_dir

    # ==================================================
    # Arquivo principal
    # ==================================================

    def has_main_file(self):

        return self.main_filepath is not None

    def get_main_file(self):

        return self.main_filepath

    def set_main_file(self, filepath):

        self.main_filepath = filepath

    def get_backup_path(self, filepath=None):

        filepath = filepath or self.main_filepath

        if filepath is None:
            return None

        return filepath + BACKUP_SUFFIX

    # ==================================================
    # Escrita segura em disco
    # ==================================================
    # Nunca escreve diretamente sobre o arquivo final: grava tudo
    # em um arquivo temporário na mesma pasta e só troca o arquivo
    # final por ele depois que a gravação for concluída com
    # sucesso (substituição atômica). Assim, uma falha no meio da
    # gravação não corrompe a versão anterior.

    def _atomic_write(self, data, filepath):

        directory = os.path.dirname(
            os.path.abspath(filepath)
        ) or "."

        os.makedirs(
            directory,
            exist_ok=True
        )

        fd, temp_path = tempfile.mkstemp(
            dir=directory,
            prefix=".tmp_save_",
            suffix=".part"
        )

        try:

            with os.fdopen(fd, "w", encoding="utf-8") as f:

                json.dump(
                    data,
                    f,
                    ensure_ascii=False,
                    indent=2
                )

                f.flush()

                os.fsync(
                    f.fileno()
                )

            # Só substitui o arquivo final depois que a nova
            # versão já está inteira e segura no disco.
            os.replace(
                temp_path,
                filepath
            )

        except Exception:

            if os.path.exists(temp_path):

                try:
                    os.remove(temp_path)
                except OSError as exc:
                    logger.debug("Não foi possível remover arquivo temporário: %s", exc)

            raise


    def _create_history_backup(self, target):
        """Mantém um histórico limitado das versões anteriores."""
        if not os.path.exists(target):
            return None
        directory = os.path.join(os.path.dirname(os.path.abspath(target)), "backup")
        os.makedirs(directory, exist_ok=True)
        base = os.path.splitext(os.path.basename(target))[0]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        history_path = os.path.join(directory, f"{base}_{stamp}.ucdproj")
        counter = 2
        while os.path.exists(history_path):
            history_path = os.path.join(directory, f"{base}_{stamp}_{counter}.ucdproj")
            counter += 1
        shutil.copy2(target, history_path)
        entries = sorted(
            (os.path.join(directory, name) for name in os.listdir(directory)
             if name.startswith(base + "_") and name.lower().endswith(".ucdproj")),
            key=os.path.getmtime, reverse=True
        )
        for old_path in entries[BACKUP_HISTORY_LIMIT:]:
            try:
                os.remove(old_path)
            except OSError as exc:
                logger.warning("Falha ao remover backup histórico antigo %s: %s", old_path, exc)
        return history_path

    # ==================================================
    # Salvar (Salvar / Salvar como)
    # ==================================================

    def save(self, project, filepath=None):
        """
        Salva o projeto de forma segura:

        1. Se já existe um arquivo no caminho de destino, cria (ou
           substitui) o ÚNICO backup com essa versão anterior,
           antes de sobrescrevê-la.
        2. Grava a nova versão no arquivo principal, de forma
           atômica.
        3. Memoriza esse arquivo como o arquivo principal do
           projeto (próximos "Salvar" não pedem mais o local).
        4. Limpa o Auto Save: o arquivo principal já contém a
           versão mais recente, então o Auto Save antigo fica
           obsoleto e não deve mais ser oferecido para recuperação.

        Levanta OSError/ValueError em caso de falha; a camada de
        UI decide como avisar o usuário.
        """

        target = filepath or self.main_filepath

        if not target:

            raise ValueError(
                "Nenhum arquivo informado para salvar o projeto."
            )

        data = project.to_dict()

        # ------------------------------------------
        # Backup único da versão anterior
        # ------------------------------------------

        if os.path.exists(target):

            backup_path = self.get_backup_path(target)

            with open(target, "r", encoding="utf-8") as f_src:

                previous_data = f_src.read()

            self._atomic_write_text(
                previous_data,
                backup_path
            )
            self._create_history_backup(target)

        # ------------------------------------------
        # Grava o arquivo principal (atômico)
        # ------------------------------------------

        self._atomic_write(
            data,
            target
        )

        self.main_filepath = target

        # A versão mais recente já está a salvo no arquivo
        # principal: o Auto Save anterior não é mais necessário.
        self.clear_autosave()
        if hasattr(project, "mark_clean"):
            project.mark_clean()
        logger.info("Projeto salvo: %s", target)

        return True

    def _atomic_write_text(self, text, filepath):

        directory = os.path.dirname(
            os.path.abspath(filepath)
        ) or "."

        os.makedirs(
            directory,
            exist_ok=True
        )

        fd, temp_path = tempfile.mkstemp(
            dir=directory,
            prefix=".tmp_bak_",
            suffix=".part"
        )

        try:

            with os.fdopen(fd, "w", encoding="utf-8") as f:

                f.write(text)

                f.flush()

                os.fsync(
                    f.fileno()
                )

            os.replace(
                temp_path,
                filepath
            )

        except Exception:

            if os.path.exists(temp_path):

                try:
                    os.remove(temp_path)
                except OSError as exc:
                    logger.debug("Não foi possível remover arquivo temporário: %s", exc)

            raise

    # ==================================================
    # Auto Save
    # ==================================================

    def autosave(self, project):
        """
        Grava o estado atual do projeto em um único arquivo de
        Auto Save (sempre o mesmo caminho, nunca cria arquivos
        novos), junto com um pequeno arquivo de metadados usado
        depois para decidir se vale oferecer recuperação.

        Levanta OSError em caso de falha (a UI decide como
        sinalizar isso no indicador visual).
        """

        from engine import disk_guard
        if disk_guard.paused():          # disco cheio: não grava nada
            return None

        if hasattr(project, "is_dirty") and not project.is_dirty:
            return None

        data = project.to_dict()

        self._atomic_write(
            data,
            self.autosave_path
        )

        meta = {

            "project_name": project.get_name(),

            "main_filepath": self.main_filepath,

            "timestamp": time.time()

        }

        self._atomic_write(
            meta,
            self.autosave_meta_path
        )
        if hasattr(project, "mark_clean"):
            project.mark_clean()
        logger.info("Auto Save executado: %s", self.autosave_path)

        return meta["timestamp"]

    def clear_autosave(self):
        """
        Remove o Auto Save atual (arquivo de dados + metadados).
        Usado depois de um salvamento manual bem-sucedido, ou ao
        começar/abrir outro projeto, para não oferecer recuperação
        de dados que já não correspondem ao projeto em edição.
        """

        for path in (self.autosave_path, self.autosave_meta_path):

            if os.path.exists(path):

                try:
                    os.remove(path)
                except OSError as exc:
                    logger.debug("Não foi possível remover arquivo temporário: %s", exc)

    # ==================================================
    # Recuperação
    # ==================================================

    def check_recovery(self):
        """
        Verifica se existe um Auto Save utilizável para
        recuperação.

        Retorna um dict (project_name, main_filepath, timestamp)
        se houver uma versão recuperável mais recente que o
        arquivo principal conhecido, ou None caso contrário (não
        incomoda o usuário à toa).
        """

        if not os.path.exists(self.autosave_path):
            return None

        if not os.path.exists(self.autosave_meta_path):
            return None

        try:

            with open(self.autosave_meta_path, "r", encoding="utf-8") as f:

                meta = json.load(f)

        except (OSError, ValueError):

            return None

        autosave_time = meta.get("timestamp")

        if autosave_time is None:
            return None

        main_filepath = meta.get("main_filepath")

        if main_filepath and os.path.exists(main_filepath):

            main_mtime = os.path.getmtime(main_filepath)

            if autosave_time <= main_mtime:

                # O arquivo principal já é igual ou mais recente
                # que o Auto Save: não há nada a recuperar.
                return None

        return meta

    def load_autosave(self):
        """
        Carrega e retorna o Project salvo no Auto Save.
        """

        return Project.load_from_file(
            self.autosave_path
        )

    def discard_autosave(self):

        self.clear_autosave()

    # ==================================================
    # Início de um novo projeto / abertura de outro projeto
    # ==================================================

    def start_new_project(self):
        """
        Esquece o arquivo principal atual e descarta o Auto Save
        anterior: usado ao criar um projeto novo ou abrir outro
        projeto do disco, para que o Auto Save nunca fique
        associado a dados que não são mais os do projeto aberto.
        """

        self.main_filepath = None

        self.clear_autosave()
