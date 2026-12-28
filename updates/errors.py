class UpdateError(Exception):
    """Falha técnica da atualização (download corrompido, assinatura inválida, disco...)."""


class OfflineError(UpdateError):
    """Sem internet / GitHub inacessível. Nesse caso o programa pode abrir (com alerta)."""


class PermissionRefused(UpdateError):
    """O usuário recusou a permissão de administrador. A atualização continua obrigatória."""
