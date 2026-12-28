"""
Fluxos de diálogo da rede P2P (consentimento, desativação, reativação).

Ficam num módulo só para que a tela de Configurações Globais e a aba Comunidade façam exatamente a mesma
coisa e com os mesmos textos:

- `enable_network`     primeira vez: pop-up de consentimento -> (administrador, uma única vez) -> liga.
                       Depois de já consentido, só liga (sem repetir o pop-up nem o administrador).
- `disable_network`    duas confirmações (qualidade da rede / apagar dados baixados) -> desativa. Dizer "não" em
                       qualquer uma cancela tudo e a rede continua ativa.
- `offer_on_community_open`  chamado ao abrir a aba Comunidade: sem consentimento, mostra o pop-up de novo;
                       desativada pelo usuário, pergunta se quer reativar. NUNCA religa sozinho.

Nada aqui liga a rede sem um clique do usuário.
"""

import sys

from PySide6.QtWidgets import QMessageBox

CONSENT_TITLE = "Ativar a rede da comunidade"

ADMIN_TITLE = "Pré-configuração da rede P2P (administrador)"

DISABLE_WARNING = (
    "Desativar sua contribuição reduz a qualidade da rede para todos os usuários. Deseja continuar?"
)
DISABLE_DATA_WARNING = (
    "Isso também excluirá os dados baixados pela rede deste dispositivo. Deseja continuar?"
)


def consent_text(needs_admin):
    lines = [
        "Para participar da comunidade, o programa precisa ativar um módulo de execução em segundo plano.",
        "",
        "• Esse módulo é necessário para a comunidade funcionar: é ele que encontra outros usuários, "
        "mostra o que você guarda e troca projetos com eles. Só DADOS são trocados; nenhum programa "
        "recebido é executado.",
    ]
    if needs_admin:
        lines.append(
            "• Será solicitada permissão de administrador, uma única vez, para configurar o firewall do "
            "Windows (criar a regra de rede do programa) e, se necessário, registrar a inicialização automática "
            "do módulo no Agendador de Tarefas do Windows (como o Chrome faz). Ele aparecerá no Gerenciador de "
            "Tarefas com o nome do programa."
        )
    elif sys.platform.startswith("linux"):
        lines.append(
            "• O módulo será iniciado junto com a sua sessão (arquivo em ~/.config/autostart), sem permissão de "
            "administrador. Se você usa firewall, libere a porta TCP do programa."
        )
    lines += [
        "",
        "O CAD continua funcionando sem rede. Você pode desativar quando quiser em Configurações Globais.",
        "",
        "Deseja ativar a rede agora?",
    ]
    return "\n".join(lines)


def ask_admin_preconfig(parent, text):
    """Caixa "Deseja permitir execução administrativa...?" (lista as alterações e o comando netsh)."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle(ADMIN_TITLE)
    box.setText(text.split("\n", 1)[0])
    box.setInformativeText(text.split("\n", 1)[1].strip() if "\n" in text else "")
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.No)
    return box.exec() == QMessageBox.Yes


def ask_consent(parent, needs_admin):
    answer = QMessageBox.question(
        parent, CONSENT_TITLE, consent_text(needs_admin),
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    )
    return answer == QMessageBox.Yes


def enable_network(parent, controller):
    """Retorna True se a ativação foi iniciada (o resultado chega pelos sinais do controlador)."""
    if not controller.available or controller.busy or controller.network_enabled:
        return False
    if controller.needs_consent and not ask_consent(parent, controller.needs_admin_setup):
        return False
    # Pré-configuração com administrador (firewall, privacidade IPv6, inicialização automática): pergunta ANTES do
    # UAC, mostrando as alterações e o comando. Já aceitou antes? Não pergunta de novo (o Windows ainda confirma).
    changes = controller.pending_changes()
    if changes and not controller.admin_preconfig_accepted:
        if ask_admin_preconfig(parent, controller.service.admin_preconfig_text(changes)):
            controller.service.set_admin_preconfig_answer(True)
        else:
            controller.service.set_admin_preconfig_answer(False)
            if controller.needs_admin_setup:        # primeira vez: sem o firewall a rede não funciona
                return False
    controller.activate()
    return True


def confirm_disable(parent):
    first = QMessageBox.question(
        parent, "Desativar a rede da comunidade", DISABLE_WARNING,
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    )
    if first != QMessageBox.Yes:
        return False
    second = QMessageBox.question(
        parent, "Desativar a rede da comunidade", DISABLE_DATA_WARNING,
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
    )
    return second == QMessageBox.Yes


def disable_network(parent, controller):
    """Retorna True se a desativação foi iniciada. Os projetos do CAD nunca são apagados."""
    if not controller.available or controller.busy:
        return False
    if not (controller.network_running or controller.network_enabled):
        return False
    if not confirm_disable(parent):
        return False
    controller.deactivate(purge_data=True)
    return True


def offer_on_community_open(parent, controller):
    """Ao abrir a aba Comunidade. Pergunta; nunca ativa sem o usuário aceitar."""
    if not controller.available or controller.busy or controller.network_enabled:
        return False
    if controller.needs_consent:
        return enable_network(parent, controller)
    if controller.was_deactivated:
        answer = QMessageBox.question(
            parent, "Rede da comunidade desativada",
            "Você desativou sua contribuição com a rede da comunidade.\n\nDeseja reativá-la agora?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            controller.activate()
            return True
    return False


__all__ = [
    "ask_admin_preconfig", "ask_consent", "confirm_disable", "consent_text", "disable_network",
    "enable_network", "offer_on_community_open",
]
