"""
Quando reconstruir a pré-visualização 3D (lógica pura, relógio injetável).

Regras:
  - só roda se a janelinha está VISÍVEL (oculta = nada é calculado);
  - só roda depois de `idle_s` SEM mudança no modelo (padrão 5 s; configurável em
    Configurações Globais > Geral > Pré-visualização 3D, via set_idle());
  - só roda se o modelo realmente mudou desde a última malha construída;
  - nunca dois ao mesmo tempo.
"""

import time

IDLE_SECONDS = 5.0


class PreviewScheduler:
    def __init__(self, idle_s=IDLE_SECONDS, clock=time.monotonic):
        self.idle_s = float(idle_s)
        self._clock = clock
        self.visible = False
        self.busy = False
        self.dirty = True            # ainda não há malha
        self.last_change = clock()
        self.built_signature = None
        self.force = False

    def set_idle(self, idle_s):
        """
        Muda a espera (s) sem mudança antes de renderizar. Vale na hora, também
        para uma espera já em andamento (a contagem continua de onde estava).
        Valor inválido (não numérico, NaN, negativo) é ignorado.
        """
        try:
            value = float(idle_s)
        except (TypeError, ValueError):
            return
        if value != value or value < 0.0 or value == float("inf"):
            return
        self.idle_s = value

    def touch(self):
        """O modelo (ou os parâmetros da capinha) pode ter mudado."""
        self.dirty = True
        self.last_change = self._clock()

    def request_now(self):
        """Botão "Atualizar": ignora a espera configurada (padrão 5 s)."""
        self.dirty = True
        self.force = True

    def set_visible(self, visible):
        self.visible = bool(visible)
        if self.visible:
            # Reaparecendo: confere se mudou enquanto estava oculto.
            self.dirty = True

    def seconds_left(self):
        if not self.dirty:
            return 0.0
        return max(0.0, self.idle_s - (self._clock() - self.last_change))

    def should_check(self):
        """Barato: decide se vale calcular a assinatura do modelo agora."""
        if not self.visible or self.busy or not self.dirty:
            return False
        return self.force or self.seconds_left() <= 0.0

    def decide(self, signature):
        """
        Chamado quando should_check() é True, com a assinatura atual.
        Devolve True se um build deve começar (e marca busy).
        """
        self.force = False
        if signature is None:
            self.dirty = False       # projeto incompleto: espera a próxima mudança
            return False
        if signature == self.built_signature:
            self.dirty = False
            return False
        self.busy = True
        self.dirty = False           # mudanças durante o build marcam dirty de novo
        return True

    def finished(self, signature, ok):
        self.busy = False
        if ok:
            self.built_signature = signature
        # Falha: não repete em loop; a próxima mudança (touch) tenta de novo.
