"""
GPU no CÁLCULO do texturizador: "ponto mais próximo em triângulos" (texture_engine/envelope.py), a consulta que sustenta a
remalhagem, a projeção dos pontos novos, as normais e o tamanho adaptativo (~20% do tempo de uma texturização).

Garantias de qualidade e de segurança:
  - PRECISÃO DUPLA (float64), igual à CPU. Placa sem fp64 não é usada.
  - AUTOTESTE: na primeira vez, o resultado da GPU é comparado com o da CPU num lote de teste (inclui triângulos
    degenerados e pontos sobre vértices). Se diferir mais que TOLERANCE, a GPU fica desligada e o motivo vai para o log.
  - Qualquer erro em tempo de execução desliga a GPU nesta sessão e o cálculo segue na CPU (sem perder o resultado).
  - Se a GPU está ocupada com outro bloco, a thread que chegou depois calcula na CPU (nada espera na fila).
  - Só lotes grandes (min_points) vão para a GPU: lote pequeno custa mais para transferir do que para calcular.

Backends: CuPy (NVIDIA/CUDA; mesmo código vetorizado da CPU) e PyOpenCL (AMD, NVIDIA e Intel). Ambos são OPCIONAIS
(instalar `pyopencl` ou `cupy-cuda12x` com pip); sem eles o programa funciona normalmente na CPU.
"""

import json
import logging
import os
import threading

import numpy as np

logger = logging.getLogger(__name__)

ENV = "UCD_GPU_COMPUTE"
TOLERANCE = 1e-9
CHUNK_PAIRS = 1_000_000          # pares ponto-triângulo por envio à GPU (~150 MB com precisão dupla)

OPENCL_KERNEL = r"""
#pragma OPENCL EXTENSION cl_khr_fp64 : enable
#pragma OPENCL FP_CONTRACT OFF
static double div0(double num, double den) { return (den == 0.0) ? 0.0 : num / den; }

__kernel void closest_tri(__global const double* P, __global const double* A, __global const double* B,
                          __global const double* C, __global double* Q, __global double* BARY, const int n)
{
    int i = (int)get_global_id(0);
    if (i >= n) return;
    int o = 3 * i;
    double p0 = P[o], p1 = P[o+1], p2 = P[o+2];
    double a0 = A[o], a1 = A[o+1], a2 = A[o+2];
    double b0 = B[o], b1 = B[o+1], b2 = B[o+2];
    double c0 = C[o], c1 = C[o+1], c2 = C[o+2];
    double ab0 = b0 - a0, ab1 = b1 - a1, ab2 = b2 - a2;
    double ac0 = c0 - a0, ac1 = c1 - a1, ac2 = c2 - a2;
    double ap0 = p0 - a0, ap1 = p1 - a1, ap2 = p2 - a2;
    double d1 = ab0*ap0 + ab1*ap1 + ab2*ap2;
    double d2 = ac0*ap0 + ac1*ap1 + ac2*ap2;
    double bp0 = p0 - b0, bp1 = p1 - b1, bp2 = p2 - b2;
    double d3 = ab0*bp0 + ab1*bp1 + ab2*bp2;
    double d4 = ac0*bp0 + ac1*bp1 + ac2*bp2;
    double cp0 = p0 - c0, cp1 = p1 - c1, cp2 = p2 - c2;
    double d5 = ab0*cp0 + ab1*cp1 + ab2*cp2;
    double d6 = ac0*cp0 + ac1*cp1 + ac2*cp2;
    double vc = d1*d4 - d3*d2, vb = d5*d2 - d1*d6, va = d3*d6 - d5*d4;
    double denom = va + vb + vc;
    double safe = (fabs(denom) < 1e-30) ? 1.0 : denom;
    double v, w;
    if (d1 <= 0.0 && d2 <= 0.0)                              { v = 0.0; w = 0.0; }
    else if (d3 >= 0.0 && d4 <= d3)                          { v = 1.0; w = 0.0; }
    else if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0)            { v = div0(d1, d1 - d3); w = 0.0; }
    else if (d6 >= 0.0 && d5 <= d6)                          { v = 0.0; w = 1.0; }
    else if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0)            { v = 0.0; w = div0(d2, d2 - d6); }
    else if (va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0) {
        double t = div0(d4 - d3, (d4 - d3) + (d5 - d6)); v = 1.0 - t; w = t; }
    else                                                     { v = vb / safe; w = vc / safe; }
    if (!isfinite(v)) v = 0.0;
    if (!isfinite(w)) w = 0.0;
    Q[o]   = a0 + ab0*v + ac0*w;
    Q[o+1] = a1 + ab1*v + ac1*w;
    Q[o+2] = a2 + ab2*v + ac2*w;
    BARY[o] = 1.0 - v - w; BARY[o+1] = v; BARY[o+2] = w;
}
"""


def closest_xp(xp, p, a, b, c):
    """Mesmo cálculo da CPU (envelope.closest_on_triangles), escrito para qualquer módulo tipo numpy (numpy/cupy)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(1), (ac * ap).sum(1)
    bp = p - b
    d3, d4 = (ab * bp).sum(1), (ac * bp).sum(1)
    cp = p - c
    d5, d6 = (ab * cp).sum(1), (ac * cp).sum(1)
    vc, vb, va = d1 * d4 - d3 * d2, d5 * d2 - d1 * d6, d3 * d6 - d5 * d4
    denom = va + vb + vc
    safe = xp.where(xp.abs(denom) < 1e-30, 1.0, denom)
    v_in, w_in = vb / safe, vc / safe
    with xp.errstate(divide="ignore", invalid="ignore"):
        t_ab = d1 / (d1 - d3)
        t_ac = d2 / (d2 - d6)
        t_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
    zero, one = xp.zeros_like(d1), xp.ones_like(d1)
    conds = [
        (d1 <= 0) & (d2 <= 0),
        (d3 >= 0) & (d4 <= d3),
        (vc <= 0) & (d1 >= 0) & (d3 <= 0),
        (d6 >= 0) & (d5 <= d6),
        (vb <= 0) & (d2 >= 0) & (d6 <= 0),
        (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0),
    ]
    vs = [zero, one, xp.nan_to_num(t_ab), zero, zero, 1.0 - xp.nan_to_num(t_bc)]
    ws = [zero, zero, zero, one, xp.nan_to_num(t_ac), xp.nan_to_num(t_bc)]
    v = xp.select(conds, vs, default=v_in)
    w = xp.select(conds, ws, default=w_in)
    v = xp.where(xp.isfinite(v), v, 0.0)
    w = xp.where(xp.isfinite(w), w, 0.0)
    q = a + ab * v[:, None] + ac * w[:, None]
    bary = xp.stack([1.0 - v - w, v, w], axis=1)
    return q, bary


def _selftest_data(n=4096, seed=7):
    rng = np.random.default_rng(seed)
    a = rng.normal(size=(n, 3)) * 10.0
    b = a + rng.normal(size=(n, 3)) * 3.0
    c = a + rng.normal(size=(n, 3)) * 3.0
    p = a + rng.normal(size=(n, 3)) * 4.0
    k = n // 16
    c[:k] = a[:k]                      # triângulos degenerados (aresta nula)
    b[k:2 * k] = a[k:2 * k]
    c[2 * k:3 * k] = b[2 * k:3 * k] + (b[2 * k:3 * k] - a[2 * k:3 * k])    # colineares
    p[3 * k:4 * k] = a[3 * k:4 * k]    # pontos sobre vértices
    p[4 * k:5 * k] = (a[4 * k:5 * k] + b[4 * k:5 * k] + c[4 * k:5 * k]) / 3.0   # pontos no centro (dentro)
    return p, a, b, c


# ---------------------------------------------------------------------------------------------------------- backends

class _CupyBackend:
    kind = "cuda"

    def __init__(self):
        import cupy as cp
        self.cp = cp
        if cp.cuda.runtime.getDeviceCount() < 1:
            raise RuntimeError("nenhuma GPU CUDA encontrada")
        props = cp.cuda.runtime.getDeviceProperties(0)
        name = props["name"]
        self.name = name.decode("utf-8", "replace") if isinstance(name, bytes) else str(name)

    def closest(self, p, a, b, c):
        cp = self.cp
        q, bary = closest_xp(cp, cp.asarray(p), cp.asarray(a), cp.asarray(b), cp.asarray(c))
        return cp.asnumpy(q), cp.asnumpy(bary)


class _OpenCLBackend:
    kind = "opencl"

    def __init__(self):
        import pyopencl as cl
        self.cl = cl
        best, best_score = None, -1.0
        for platform in cl.get_platforms():
            try:
                devices = platform.get_devices(device_type=cl.device_type.GPU)
            except Exception:  # noqa: BLE001
                continue
            for dev in devices:
                if "cl_khr_fp64" not in dev.extensions:
                    continue
                score = float(dev.max_compute_units) * float(max(dev.max_clock_frequency, 1))
                if score > best_score:
                    best, best_score = dev, score
        if best is None:
            raise RuntimeError("nenhuma GPU OpenCL com precisão dupla (fp64) encontrada")
        self.device = best
        self.name = best.name.strip()
        self.ctx = cl.Context([best])
        self.queue = cl.CommandQueue(self.ctx)
        self.program = cl.Program(self.ctx, OPENCL_KERNEL).build()
        self.kernel = self.program.closest_tri
        self.chunk = int(max(10_000, min(CHUNK_PAIRS, best.max_mem_alloc_size // 24 // 2)))

    def closest(self, p, a, b, c):
        cl = self.cl
        mf = cl.mem_flags
        n = len(p)
        q = np.empty((n, 3), dtype=np.float64)
        bary = np.empty((n, 3), dtype=np.float64)
        for lo in range(0, n, self.chunk):
            hi = min(n, lo + self.chunk)
            m = hi - lo
            host = [np.ascontiguousarray(x[lo:hi], dtype=np.float64) for x in (p, a, b, c)]
            bufs = [cl.Buffer(self.ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=h) for h in host]
            qo = np.empty((m, 3), dtype=np.float64)
            bo = np.empty((m, 3), dtype=np.float64)
            qb = cl.Buffer(self.ctx, mf.WRITE_ONLY, qo.nbytes)
            bb = cl.Buffer(self.ctx, mf.WRITE_ONLY, bo.nbytes)
            self.kernel(self.queue, (m,), None, *bufs, qb, bb, np.int32(m))
            cl.enqueue_copy(self.queue, qo, qb)
            cl.enqueue_copy(self.queue, bo, bb)
            self.queue.finish()
            q[lo:hi], bary[lo:hi] = qo, bo
        return q, bary


# ------------------------------------------------------------------------------------------------------- gerenciador

class GpuCompute:
    def __init__(self):
        self.enabled = False
        self.device = "auto"
        self.min_points = 20_000
        self._backend = None
        self._tried = False
        self.error = ""
        self._init_lock = threading.Lock()
        self._busy = threading.Lock()
        self.calls = 0
        self.pairs = 0
        self._from_env()

    # -- configuração (também vai para o ambiente: o subprocesso do 3D Viewer herda)
    def configure(self, enabled, device="auto", min_points=20_000, publish=True):
        changed = (bool(enabled), device, int(min_points)) != (self.enabled, self.device, self.min_points)
        self.enabled, self.device, self.min_points = bool(enabled), str(device), int(min_points)
        if publish:
            os.environ[ENV] = json.dumps({"enabled": self.enabled, "device": self.device, "min_points": self.min_points})
        if changed:
            self._backend, self._tried, self.error = None, False, ""

    def _from_env(self):
        raw = os.environ.get(ENV)
        if not raw:
            return
        try:
            d = json.loads(raw)
            self.enabled = bool(d.get("enabled", False))
            self.device = str(d.get("device", "auto"))
            self.min_points = int(d.get("min_points", 20_000))
        except (ValueError, TypeError):
            pass

    # -- inicialização preguiçosa + autoteste
    def _make_backend(self):
        order = {"cuda": ["cuda"], "opencl": ["opencl"]}.get(self.device, ["cuda", "opencl"])
        errors = []
        for kind in order:
            try:
                backend = _CupyBackend() if kind == "cuda" else _OpenCLBackend()
            except Exception as exc:  # noqa: BLE001 - módulo ausente, sem placa, sem fp64...
                errors.append("%s: %s" % (kind, exc))
                continue
            problem = self.selftest(backend)
            if problem:
                errors.append("%s (%s): %s" % (kind, backend.name, problem))
                continue
            logger.info("GPU (cálculo): %s via %s — autoteste OK", backend.name, kind)
            return backend
        self.error = "; ".join(errors) or "nenhum backend"
        logger.info("GPU (cálculo) indisponível: %s", self.error)
        return None

    @staticmethod
    def selftest(backend):
        """None se a GPU concorda com a CPU; senão, o motivo."""
        try:
            p, a, b, c = _selftest_data()
            q_ref, b_ref = closest_xp(np, p, a, b, c)
            q, bary = backend.closest(p, a, b, c)
            dq = float(np.max(np.abs(q - q_ref)))
            db = float(np.max(np.abs(bary - b_ref)))
            if not (dq <= TOLERANCE and db <= TOLERANCE):
                return "resultado difere da CPU (q %.3g, bary %.3g)" % (dq, db)
        except Exception as exc:  # noqa: BLE001
            return "falhou no autoteste: %s" % exc
        return None

    def backend(self):
        if not self.enabled:
            return None
        if not self._tried:
            if not self._init_lock.acquire(blocking=False):
                return None                       # outra thread está iniciando a GPU: esta usa a CPU, sem esperar
            try:
                if not self._tried:
                    self._backend = self._make_backend()
                    self._tried = True
            finally:
                self._init_lock.release()
        return self._backend

    # -- uso
    def wants(self, n):
        return self.enabled and n >= self.min_points and (self._backend is not None or not self._tried)

    def closest(self, p, a, b, c):
        """(q, bary) calculados na GPU, ou None (= usar a CPU)."""
        if not self.wants(len(p)):
            return None
        backend = self.backend()
        if backend is None:
            return None
        if not self._busy.acquire(blocking=False):
            return None                                   # GPU ocupada: a CPU faz este bloco
        try:
            out = backend.closest(p, a, b, c)
            self.calls += 1
            self.pairs += len(p)
            return out
        except Exception as exc:  # noqa: BLE001
            self.error = "erro em execução: %s" % exc
            logger.warning("GPU (cálculo) desligada nesta sessão: %s", exc)
            self._backend = None
            self.enabled = False
            return None
        finally:
            self._busy.release()

    def status(self):
        if not self.enabled:
            return "Desligado."
        if not self._tried:
            return "Ligado; a placa é verificada na primeira texturização."
        if self._backend is not None:
            return "Ativo: %s (%s). %d lote(s), %d pares na GPU." % (
                self._backend.name, self._backend.kind.upper(), self.calls, self.pairs)
        return "Indisponível (usando a CPU): %s" % (self.error or "motivo desconhecido")


gpu = GpuCompute()


def probe():
    """Para o botão "Testar GPU" das configurações: roda o autoteste agora. Devolve (ok, texto)."""
    was = gpu.enabled
    gpu.enabled = True
    gpu._tried, gpu._backend, gpu.error = False, None, ""
    try:
        backend = gpu.backend()
    finally:
        gpu.enabled = was
    if backend is None:
        return False, "Sem GPU utilizável para cálculo: %s\nInstale 'pyopencl' (AMD/NVIDIA/Intel) ou 'cupy' (NVIDIA)." % (
            gpu.error or "motivo desconhecido")
    return True, "GPU de cálculo OK: %s (%s). Resultado idêntico ao da CPU no autoteste." % (backend.name, backend.kind.upper())
