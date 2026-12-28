"""Aceleração por GPU: tudo que dá para provar SEM placa de vídeo (o kernel OpenCL é compilado como C com o gcc)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from gpu_accel import compute, detect, render
from settings_manager import AppSettings
from texture_engine.envelope import closest_on_triangles

HAS_CC = shutil.which("gcc") is not None or shutil.which("cc") is not None


class _FakeReg:
    HKEY_CURRENT_USER = 1
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    def CreateKey(self, root, path):
        return "k"

    def SetValueEx(self, key, name, _r, _t, data):
        self.values[name] = data

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return (self.values[name], 1)

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]

    def CloseKey(self, key):
        pass


class SettingsTests(unittest.TestCase):
    def test_defaults_and_normalize(self):
        s = AppSettings()
        self.assertTrue(s.gpu_enabled)
        self.assertFalse(s.gpu_compute_enabled)
        s.gpu_msaa, s.gpu_backend, s.gpu_power, s.gpu_compute_device = 3, "x", "y", "z"
        s.gpu_compute_min_points = 1
        s.normalize()
        self.assertEqual((s.gpu_msaa, s.gpu_backend, s.gpu_power, s.gpu_compute_device), (4, "auto", "high", "auto"))
        self.assertEqual(s.gpu_compute_min_points, 1000)

    def test_roundtrip(self):
        s = AppSettings(gpu_msaa=8, gpu_vsync=False, gpu_compute_enabled=True, gpu_backend="opengl")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            s.save(path)
            t = AppSettings.load(path)
        self.assertEqual((t.gpu_msaa, t.gpu_vsync, t.gpu_compute_enabled, t.gpu_backend), (8, False, True, "opengl"))


class RenderTests(unittest.TestCase):
    def test_software_when_disabled(self):
        self.assertEqual(render.plan_environment(AppSettings(gpu_enabled=False), "win32", {}), {"QT_OPENGL": "software"})

    def test_opengl_backend_and_respects_user_env(self):
        s = AppSettings(gpu_backend="opengl")
        self.assertEqual(render.plan_environment(s, "win32", {}), {"QT_OPENGL": "desktop"})
        self.assertEqual(render.plan_environment(s, "win32", {"QT_OPENGL": "angle"}), {})

    def test_linux_dual_gpu_high_power(self):
        igpu_primary = [{"vendor": "intel", "primary": True}, {"vendor": "nvidia"}]
        env = render.plan_environment(AppSettings(), "linux", {}, igpu_primary)
        self.assertEqual(env["DRI_PRIME"], "1")
        self.assertEqual(env["__NV_PRIME_RENDER_OFFLOAD"], "1")
        amd = render.plan_environment(AppSettings(), "linux", {}, [{"vendor": "intel", "primary": True}, {"vendor": "amd"}])
        self.assertEqual(amd, {"DRI_PRIME": "1"})                    # sem NVIDIA: nada de variáveis NVIDIA
        self.assertEqual(render.plan_environment(AppSettings(), "linux", {}, [{"vendor": "amd", "primary": True}]), {})
        # dedicada já é a principal: NÃO usar DRI_PRIME (escolheria a integrada)
        self.assertEqual(render.plan_environment(AppSettings(), "linux", {}, [{"vendor": "nvidia", "primary": True}, {"vendor": "intel"}]), {})
        # sem saber qual é a principal: não mexe
        self.assertEqual(render.plan_environment(AppSettings(), "linux", {}, [{"vendor": "intel"}, {"vendor": "nvidia"}]), {})
        # integrada pedida com a dedicada como principal: a "outra" (DRI_PRIME=1) é a integrada
        self.assertEqual(render.plan_environment(AppSettings(gpu_power="low"), "linux", {},
                                                 [{"vendor": "amd", "primary": True}, {"vendor": "intel"}]), {"DRI_PRIME": "1"})
        self.assertEqual(render.plan_environment(AppSettings(gpu_power="low"), "linux", {}, igpu_primary), {})

    def test_windows_registry(self):
        reg = _FakeReg()
        exe = r"C:\Python\pythonw.exe"
        done = render.windows_gpu_preference(AppSettings(), [exe], reg)
        self.assertEqual(reg.values[exe], "GpuPreference=2;")
        self.assertTrue(done)
        render.windows_gpu_preference(AppSettings(gpu_power="low"), [exe], reg)
        self.assertEqual(reg.values[exe], "GpuPreference=1;")
        render.windows_gpu_preference(AppSettings(gpu_power="auto"), [exe], reg)
        self.assertNotIn(exe, reg.values)
        reg.values[exe] = "GpuPreference=0;"                         # escolha manual do usuário: não apagar
        render.windows_gpu_preference(AppSettings(gpu_power="auto"), [exe], reg)
        self.assertEqual(reg.values[exe], "GpuPreference=0;")

    def test_apply_startup_sets_env_and_config(self):
        env = {}
        render.apply_startup(AppSettings(gpu_enabled=False, gpu_msaa=8), platform="linux", environ=env, gpus=[])
        self.assertEqual(env["QT_OPENGL"], "software")
        self.assertEqual(render.surface_samples(), 0)            # GPU desligada: sem MSAA
        render.apply_startup(AppSettings(gpu_msaa=8, gpu_vsync=False), platform="linux", environ={}, gpus=[])
        self.assertEqual((render.surface_samples(), render.swap_interval()), (8, 0))
        render.apply_startup(AppSettings(), platform="linux", environ={}, gpus=[])

    def test_classify_renderer(self):
        self.assertTrue(render.classify_renderer("llvmpipe (LLVM 15.0.7, 256 bits)")["is_software"])
        self.assertTrue(render.classify_renderer("GDI Generic")["is_software"])
        self.assertEqual(render.classify_renderer("NVIDIA GeForce RTX 3060/PCIe/SSE2")["kind"], "nvidia")
        self.assertEqual(render.classify_renderer("AMD Radeon RX 6700 XT (radeonsi)")["kind"], "amd")
        self.assertEqual(render.classify_renderer("Mesa Intel(R) UHD Graphics 620")["kind"], "intel")
        render.record_renderer("AMD Radeon RX 580", "ATI Technologies Inc.")
        self.assertIn("AMD", render.describe_active())


class DetectTests(unittest.TestCase):
    def test_parsers(self):
        g = detect.parse_powershell_json('[{"Name":"NVIDIA GeForce GTX 1650","AdapterRAM":4293918720,"DriverVersion":"31.0"},'
                                         '{"Name":"AMD Radeon(TM) Graphics","AdapterRAM":null}]')
        self.assertEqual([x["vendor"] for x in g], ["nvidia", "amd"])
        self.assertEqual(g[0]["memory_mb"], 4095)
        self.assertEqual(detect.parse_powershell_json('{"Name":"Intel UHD"}')[0]["vendor"], "intel")
        self.assertEqual(detect.parse_powershell_json("lixo"), [])
        self.assertEqual(detect.parse_wmic_csv("Node,Name\nPC,AMD Radeon RX\n")[0]["vendor"], "amd")
        d = detect.parse_sys_drm([("card0", "0x8086\n"), ("card1", "0x10de\n")])
        self.assertEqual([x["vendor"] for x in d], ["intel", "nvidia"])
        d = detect.parse_sys_drm([("card0", "0x8086\n", "1\n"), ("card1", "0x10de\n", "0\n")])
        self.assertEqual([x["primary"] for x in d], [True, False])

    def test_list_gpus_never_raises(self):
        self.assertIsInstance(detect.list_gpus(timeout=1.0), list)


class ComputeTests(unittest.TestCase):
    def test_xp_version_equals_cpu_function(self):
        p, a, b, c = compute._selftest_data()
        q0, b0 = closest_on_triangles(p, a, b, c)
        q1, b1 = compute.closest_xp(np, p, a, b, c)
        self.assertEqual(float(np.abs(q0 - q1).max()), 0.0)
        self.assertEqual(float(np.abs(b0 - b1).max()), 0.0)

    @unittest.skipUnless(HAS_CC, "sem compilador C")
    def test_opencl_kernel_source_matches_cpu(self):
        """O MESMO texto do kernel OpenCL, compilado como C: valida a matemática do kernel sem GPU."""
        p, a, b, c = compute._selftest_data(n=3000, seed=3)
        n = len(p)
        src = ('#include <math.h>\n#include <stdio.h>\n#include <stdlib.h>\n#define __kernel\n#define __global\n'
               'static int GID; static int get_global_id(int d){return GID;}\n' + compute.OPENCL_KERNEL +
               '\nint main(){int n; if(fread(&n,4,1,stdin)!=1) return 1; size_t m=(size_t)n*3;'
               'double *P=malloc(m*8),*A=malloc(m*8),*B=malloc(m*8),*C=malloc(m*8),*Q=malloc(m*8),*Y=malloc(m*8);'
               'fread(P,8,m,stdin);fread(A,8,m,stdin);fread(B,8,m,stdin);fread(C,8,m,stdin);'
               'for(GID=0;GID<n;GID++) closest_tri(P,A,B,C,Q,Y,n);'
               'fwrite(Q,8,m,stdout);fwrite(Y,8,m,stdout);return 0;}\n')
        with tempfile.TemporaryDirectory() as d:
            cfile, exe = os.path.join(d, "k.c"), os.path.join(d, "k")
            with open(cfile, "w") as f:
                f.write(src)
            cc = shutil.which("gcc") or shutil.which("cc")
            r = subprocess.run([cc, "-O1", "-ffp-contract=off", "-Wno-unknown-pragmas", cfile, "-o", exe, "-lm"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            payload = np.int32(n).tobytes() + b"".join(np.ascontiguousarray(x).tobytes() for x in (p, a, b, c))
            out = subprocess.run([exe], input=payload, capture_output=True, check=True).stdout
        arr = np.frombuffer(out, dtype=np.float64)
        q, bary = arr[:n * 3].reshape(n, 3), arr[n * 3:].reshape(n, 3)
        q0, b0 = closest_on_triangles(p, a, b, c)
        self.assertLess(float(np.abs(q - q0).max()), compute.TOLERANCE)
        self.assertLess(float(np.abs(bary - b0).max()), compute.TOLERANCE)

    def test_disabled_by_default_and_falls_back(self):
        g = compute.GpuCompute()
        g.configure(False, publish=False)
        self.assertIsNone(g.closest(*[np.zeros((50000, 3))] * 4))
        self.assertEqual(g.status(), "Desligado.")

    def test_small_batches_stay_on_cpu(self):
        g = compute.GpuCompute()
        g.configure(True, "auto", 20000, publish=False)
        self.assertFalse(g.wants(100))

    def test_missing_backend_reports_and_never_raises(self):
        g = compute.GpuCompute()
        g.configure(True, "auto", 1000, publish=False)
        x = np.zeros((2000, 3))
        self.assertIsNone(g.closest(x, x, x, x))                    # sem pyopencl/cupy: CPU
        self.assertIn("Indisponível", g.status())

    def test_selftest_rejects_wrong_backend(self):
        class Bad:
            name, kind = "ruim", "opencl"

            def closest(self, p, a, b, c):
                q, bary = compute.closest_xp(np, p, a, b, c)
                return q + 1e-6, bary
        self.assertIn("difere", compute.GpuCompute.selftest(Bad()))

        class Good(Bad):
            def closest(self, p, a, b, c):
                return compute.closest_xp(np, p, a, b, c)
        self.assertIsNone(compute.GpuCompute.selftest(Good()))

    def test_runtime_error_disables_gpu_and_returns_none(self):
        class Boom:
            name, kind = "boom", "cuda"

            def closest(self, *a):
                raise RuntimeError("falha")
        g = compute.GpuCompute()
        g.configure(True, "auto", 1000, publish=False)
        g._backend, g._tried = Boom(), True
        x = np.zeros((2000, 3))
        self.assertIsNone(g.closest(x, x, x, x))
        self.assertFalse(g.enabled)

    def test_good_backend_used_for_big_batches_and_busy_falls_back(self):
        class Good:
            name, kind = "ok", "cuda"

            def closest(self, p, a, b, c):
                return compute.closest_xp(np, p, a, b, c)
        g = compute.GpuCompute()
        g.configure(True, "auto", 1000, publish=False)
        g._backend, g._tried = Good(), True
        p, a, b, c = compute._selftest_data(n=2000)
        out = g.closest(p, a, b, c)
        self.assertIsNotNone(out)
        g._busy.acquire()
        self.assertIsNone(g.closest(p, a, b, c))                    # GPU ocupada: CPU assume
        g._busy.release()

    def test_other_threads_use_cpu_while_gpu_initializes(self):
        g = compute.GpuCompute()
        g.configure(True, "auto", 1000, publish=False)
        g._init_lock.acquire()                                      # simula outra thread iniciando a GPU
        try:
            x = np.zeros((2000, 3))
            self.assertIsNone(g.closest(x, x, x, x))
            self.assertFalse(g._tried)
        finally:
            g._init_lock.release()

    def test_env_roundtrip(self):
        os.environ.pop(compute.ENV, None)
        g = compute.GpuCompute()
        g.configure(True, "opencl", 5000)
        try:
            h = compute.GpuCompute()
            self.assertEqual((h.enabled, h.device, h.min_points), (True, "opencl", 5000))
        finally:
            os.environ.pop(compute.ENV, None)


if __name__ == "__main__":
    unittest.main()


class EnvelopeHookTests(unittest.TestCase):
    """closest_on_triangles do motor usa a GPU só quando ligada e em lote grande; o resultado é igual ao da CPU."""

    def setUp(self):
        from texture_engine import envelope
        self.env = envelope
        self.g = compute.gpu
        self.saved = (self.g.enabled, self.g.device, self.g.min_points, self.g._backend, self.g._tried, self.g.calls)

    def tearDown(self):
        self.g.enabled, self.g.device, self.g.min_points, self.g._backend, self.g._tried, self.g.calls = self.saved

    def test_hook_uses_gpu_and_matches_cpu(self):
        class Fake:
            name, kind = "fake", "opencl"

            def closest(self, p, a, b, c):
                return compute.closest_xp(np, p, a, b, c)
        p, a, b, c = compute._selftest_data(n=3000)
        self.g.enabled, self.g._backend, self.g._tried, self.g.min_points, self.g.calls = False, None, False, 1000, 0
        cpu = self.env.closest_on_triangles(p, a, b, c)
        self.assertEqual(self.g.calls, 0)
        self.g.enabled, self.g._backend, self.g._tried = True, Fake(), True
        gpu = self.env.closest_on_triangles(p, a, b, c)
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(float(np.abs(gpu[0] - cpu[0]).max()), 0.0)
        small = self.env.closest_on_triangles(p[:10], a[:10], b[:10], c[:10])
        self.assertEqual(self.g.calls, 1)                           # lote pequeno ficou na CPU
        self.assertEqual(small[0].shape, (10, 3))
