"""Câmera orbital (arrastar = girar, roda = zoom) em numpy puro, sem Qt."""

import math

import numpy as np


class OrbitCamera:
    MIN_PITCH = -89.0
    MAX_PITCH = 89.0

    def __init__(self, radius=1.0):
        self.yaw = 35.0       # graus, em torno do eixo Z (cima = +Z)
        self.pitch = 25.0
        self.fov = 40.0
        self.fit(radius)

    def fit(self, radius):
        """Enquadra uma esfera de `radius` na tela."""
        self.radius = max(float(radius), 1e-6)
        self.distance = self.radius / math.sin(math.radians(self.fov) / 2.0) * 1.05
        self.min_distance = self.radius * 0.3
        self.max_distance = self.distance * 8.0

    def refit_keep_view(self, radius):
        """
        Novo modelo (nova renderização) SEM resetar a câmera: mantém o ângulo (yaw/pitch) e o
        zoom proporcional ao tamanho do modelo. Se o modelo crescer/encolher um pouco, só os
        limites de zoom e os planos de corte acompanham.
        """
        old_fit = self.radius / math.sin(math.radians(self.fov) / 2.0) * 1.05
        ratio = self.distance / old_fit if old_fit > 0 else 1.0
        self.fit(radius)
        self.distance = max(self.min_distance, min(self.max_distance, self.distance * ratio))

    def rotate(self, dx_px, dy_px, sensitivity=0.4):
        self.yaw = (self.yaw - dx_px * sensitivity) % 360.0
        self.pitch = max(self.MIN_PITCH, min(self.MAX_PITCH, self.pitch + dy_px * sensitivity))

    def zoom(self, wheel_steps):
        """wheel_steps > 0 aproxima (rolar para frente)."""
        self.distance = max(
            self.min_distance,
            min(self.max_distance, self.distance * (0.9 ** wheel_steps)),
        )

    def eye(self):
        yaw, pitch = math.radians(self.yaw), math.radians(self.pitch)
        return np.array([
            self.distance * math.cos(pitch) * math.cos(yaw),
            self.distance * math.cos(pitch) * math.sin(yaw),
            self.distance * math.sin(pitch),
        ], dtype=np.float64)

    def view_matrix(self):
        eye = self.eye()
        f = -eye / np.linalg.norm(eye)
        up = np.array([0.0, 0.0, 1.0])
        s = np.cross(f, up)
        s /= np.linalg.norm(s)
        u = np.cross(s, f)
        m = np.identity(4)
        m[0, :3], m[1, :3], m[2, :3] = s, u, -f
        m[:3, 3] = -m[:3, :3] @ eye
        return m

    def projection_matrix(self, aspect):
        near = max(self.distance - self.radius * 1.5, self.radius * 0.02)
        far = self.distance + self.radius * 3.0
        t = 1.0 / math.tan(math.radians(self.fov) / 2.0)
        m = np.zeros((4, 4))
        m[0, 0] = t / max(aspect, 1e-6)
        m[1, 1] = t
        m[2, 2] = -(far + near) / (far - near)
        m[2, 3] = -2.0 * far * near / (far - near)
        m[3, 2] = -1.0
        return m

    def mvp(self, aspect):
        """Matriz modelo-vista-projeção (linha-maior; no GL use transposta)."""
        return self.projection_matrix(aspect) @ self.view_matrix()

    def light_direction(self):
        """Luz presa à câmera (vem de cima/esquerda do observador), no espaço do mundo."""
        v = self.view_matrix()[:3, :3]
        local = np.array([-0.4, 0.6, 0.7])
        local /= np.linalg.norm(local)
        return v.T @ local
