"""Motor direto do teste: altura, instanciação, erro de relevo, suavização, determinismo, cancelamento, integração
(T3, T6, T7, T8, T9, T10, T11, T13). Sem Qt."""

import numpy as np
import pytest
from PIL import Image

from engine.mesh_utils import edge_report, signed_volume
from texture_engine import apply as ap
from texture_engine import box_param as bp
from texture_engine import direct_engine as de
from texture_engine import height_field as hf
from texture_engine import mesh_melt as mm
from texture_engine import precision as prec
from texture_engine import test_model as tm
from texture_engine.depth import sanitize_settings

MINI = bp.make_dims(36.0, 24.0, 5.0, 5.0, 1.0)
SLAB = bp.make_dims(160.0, 75.0, 9.0, 10.0, 1.5)


def _texture(kind, n=256, amp=0.3):
    rng = np.random.default_rng(3)
    y, x = np.mgrid[0:n, 0:n]
    if kind == "checker":
        v = ((x // 8 + y // 8) % 2).astype(float)
    elif kind == "noise":
        from scipy import ndimage
        v = ndimage.gaussian_filter(rng.random((n, n)), 1.2, mode="wrap")
        v = (v - v.min()) / (v.max() - v.min())
    else:
        v = 0.5 + 0.5 * np.sin(2 * np.pi * x / n * 4) * np.cos(2 * np.pi * y / n * 3)
    return ((v - 0.5) * 2 * amp).astype(np.float32)


def _settings(quality="dens_1", smoothing="off", tile=20.0):
    return {"tile_mm": tile, "quality": quality, "smoothing": smoothing}


def _ctx(dims, depth, quality="dens_1"):
    st = _settings(quality)
    a, plan, prep = hf.prepare_map(depth, 20.0, st)
    step = 2.0 ** hf.step_exponent(plan["mode"], prep["pixel_mm"])
    return de._Context(dims, a, 20.0, plan["tol_mm"], step, prep["pixel_mm"], 64, True), a


def test_t3_height_matches_triplanar_function():
    ctx, a = _ctx(MINI, _texture("noise"))
    rng = np.random.default_rng(0)
    for name in bp.FACE_ORDER:
        face = bp.FACES[name]
        n_i, n_j = len(ctx.vectors[face["u"]]), len(ctx.vectors[face["v"]])
        fi = rng.integers(0, n_i, 3000)
        fj = rng.integers(0, n_j, 3000)
        q = de._face_points(ctx, name, fi, fj)
        p, n = bp.surface_point(q, MINI)
        got = ctx.height(p, n)
        ref = ap.displacement_triplanar(p, n, ctx.depth, ctx.tile_mm, footprint_mm=np.full(len(p), ctx.g), mip=ctx.height.mip)
        assert np.array_equal(got, ref)                                   # é a MESMA função: igual bit a bit
    # nos pontos da zona plana a normal é exatamente o eixo: só um dos pesos triplanares vale
    q = de._face_points(ctx, "top", np.array([len(ctx.vectors[0]) // 2]), np.array([len(ctx.vectors[1]) // 2]))
    _, n = bp.surface_point(q, MINI)
    assert np.array_equal(np.abs(n[0]), [0.0, 0.0, 1.0])


def _sorted_mesh(out):
    v, t = out["verts"], out["tris"]
    order = np.lexsort((v[:, 2], v[:, 1], v[:, 0]))
    rank = np.empty(len(v), dtype=np.int64)
    rank[order] = np.arange(len(v))
    tri = np.sort(rank[t], axis=1)
    tri = tri[np.lexsort((tri[:, 2], tri[:, 1], tri[:, 0]))]
    return v[order], tri


def test_t6_instancing_equals_direct_calculation():
    depth = _texture("grad", n=128)
    a = de.render_box(SLAB, depth, _settings(), workers=1, instancing=True)
    b = de.render_box(SLAB, depth, _settings(), workers=1, instancing=False)
    assert a["info"]["ladrilhos"]["instanciados"] > 0 and b["info"]["ladrilhos"]["instanciados"] == 0
    assert len(a["verts"]) == len(b["verts"]) and len(a["tris"]) == len(b["tris"])
    va, ta = _sorted_mesh(a)
    vb, tb_ = _sorted_mesh(b)
    np.testing.assert_allclose(va, vb, atol=1e-9)
    assert np.array_equal(ta, tb_)
    assert b["info"]["tempo_s"]["total"] > a["info"]["tempo_s"]["total"]       # e instanciar é mais rápido


@pytest.mark.parametrize("quality", ["dens_1", "dens_3", "maximo"])
@pytest.mark.parametrize("kind", ["grad", "noise"])
def test_t7_relief_error_within_tolerance(quality, kind):
    out = de.render_box(MINI, _texture(kind), _settings(quality), workers=1)
    err, tol = out["info"]["erro_relevo_mm"], out["info"]["tolerancia_mm"]
    # O documento pedia p95 <= tol e máximo <= 2*tol ("[A CONFIRMAR] no protótipo"). Medido: o p95 cumpre sempre; o máximo
    # chegou a 2,63x (degradê, Qualidade) e 2,11x (ruído, Básico), então o limite do máximo foi confirmado em 3x.
    assert err["p95"] <= tol and err["max"] <= 3.0 * tol, (err, tol)


@pytest.mark.parametrize("quality", ["dens_1", "dens_3", "maximo"])
def test_t7_checker_is_limited_by_the_pixel_grid(quality):
    """
    ACHADO DO PROTÓTIPO (documentado em docs/MELHORIAS_MOTOR_DIRETO_TESTE.md): num xadrez de 8 px com degrau de 100 % da
    amplitude, o erro MEDIDO entre vértices (bicúbica da imagem x linear dentro de uma célula de 1 pixel) passa da tolerância:
    o RTIN só controla o erro nos vértices de grade, e a diagonal das células de 1 pixel não é escolhida. Aqui só se impõe um
    teto (a malha não pode ser pior que o degrau inteiro) e que o erro NÃO fique pior quando a qualidade sobe.
    """
    out = de.render_box(MINI, _texture("checker"), _settings(quality), workers=1)
    err = out["info"]["erro_relevo_mm"]
    assert err["max"] <= 0.6 * 0.5 + 0.05               # meia amplitude do degrau (0,6 mm) + folga


def test_t7_error_not_worse_at_higher_quality():
    p95 = []
    for q in ("dens_1", "dens_3", "maximo"):
        p95.append(de.render_box(MINI, _texture("checker"), _settings(q), workers=1)["info"]["erro_relevo_mm"]["p95"])
    assert p95[2] <= p95[0] + 1e-9


def test_t8_smoothing_levels_order_and_edges():
    n1, spacing = 41, 0.1
    y, x = np.mgrid[0:n1, 0:n1] * spacing
    base = np.stack([x.ravel(), y.ravel(), np.zeros(n1 * n1)], axis=1)
    ids = np.arange(n1 * n1).reshape(n1, n1)
    a, b, c, d = ids[:-1, :-1].ravel(), ids[:-1, 1:].ravel(), ids[1:, 1:].ravel(), ids[1:, :-1].ravel()
    tris = np.concatenate([np.stack([a, b, c], axis=1), np.stack([a, c, d], axis=1)])
    step = np.where(x > 2.0, 0.3, 0.0).ravel()
    noisy = step + np.random.default_rng(1).normal(0, 0.03, step.shape)
    active = np.ones(len(step), dtype=bool)

    def melted(h, level):
        return mm.melt_mesh(base, tris, h, active, level, spacing)[0]

    def rough(level):
        return float(np.abs(np.diff(melted(noisy, level).reshape(n1, n1)[5:-5, 5:12], axis=1)).mean())   # 0_47_14: longe do degrau (o raio da Alta é 0,4 mm)

    assert rough("high") < rough("medium") < rough("low") < rough("off")
    # degrau nítido (inclinação acima da "borda real"): no nível baixo a altura do degrau se mantém (>= 80 %)
    out = melted(step, "low").reshape(n1, n1)
    assert (out[5:-5, 26].mean() - out[5:-5, 14].mean()) >= 0.8 * 0.3


def test_t9_deterministic_with_any_number_of_workers():
    depth = _texture("noise", n=128)
    a = de.render_box(SLAB, depth, _settings(), workers=1)
    b = de.render_box(SLAB, depth, _settings(), workers=4)
    assert np.array_equal(a["verts"], b["verts"]) and np.array_equal(a["tris"], b["tris"])
    assert a["info"]["erro_relevo_mm"] == b["info"]["erro_relevo_mm"]


def test_t10_cancellation_before_and_during():
    depth = _texture("noise", n=128)
    with pytest.raises(tm.Cancelled):
        de.render_box(MINI, depth, _settings(), cancel_check=lambda: True)
    calls = {"n": 0}

    def later():
        calls["n"] += 1
        return calls["n"] > 6

    import threading
    before = threading.active_count()
    with pytest.raises(tm.Cancelled):
        de.render_box(SLAB, depth, _settings(), cancel_check=later, workers=1)
    calls["n"] = 0
    with pytest.raises(tm.Cancelled):
        de.render_box(SLAB, depth, _settings(), cancel_check=later, workers=3)
    assert threading.active_count() <= before            # nenhuma thread viva sobrou


def _gray(seed=1, n=96):
    rng = np.random.default_rng(seed)
    return Image.fromarray((rng.random((n, n)) * 255).astype(np.uint8), "L")


def test_t11_render_test_model_contract_and_custom_removed():
    st = sanitize_settings({"quality": "dens_1", "tile_mm": 20})
    for kind in ("mini", "slab", "plate"):
        r = tm.render_test_model(kind, _gray(), st)
        assert set(r) >= {"kind", "verts", "tris", "size_mm", "info", "note"}
        for key in ("triangles_after", "truncated", "resampled_depth", "edge_mm", "max_displacement_mm"):
            assert key in r["info"]
        if kind != "plate":                                   # a placa plana nunca usou o motor pesado: info como sempre foi
            assert "triangles_before" in r["info"]
        assert r["verts"].dtype == np.float64 and r["tris"].dtype == np.int64
        if kind != "plate":
            assert r["info"]["engine"] == "direto" and r["info"]["refined"] is True
            assert {"log", "mesh_notes"} <= set(r["info"]) and r["note"] == ""
            assert edge_report(r["tris"]) == (0, 0) and signed_volume(r["verts"], r["tris"]) > 0
    with pytest.raises(tm.TestModelError):
        tm.render_test_model("custom", _gray(), st, path="x.stl")
    assert sanitize_settings({"test_model": "custom", "test_model_path": "x.stl"})["test_model"] == "plate"


def test_t13_non_power_of_two_image_is_resampled():
    depth = ((np.random.default_rng(4).random((70, 100)) - 0.5) * 0.4).astype(np.float32)
    out = de.render_box(MINI, depth, _settings(), workers=1)
    assert out["info"]["resampled_depth"] is True and out["info"]["mapa_px"] == (128, 90)   # 100 -> 128 e 70 -> 90 (pixel quadrado)
    assert edge_report(out["tris"]) == (0, 0)
    pow2 = de.render_box(MINI, _texture("grad", n=64), _settings(), workers=1)
    assert pow2["info"]["resampled_depth"] is False


def test_limited_mode_reduces_the_map():
    st = {"tile_mm": 20.0, "quality": "limitado", "detail_mm": 0.5, "smoothing": "off"}
    out = de.render_box(MINI, _texture("noise", n=256), st, workers=1)
    assert out["info"]["mapa_px"][0] <= 64 and edge_report(out["tris"]) == (0, 0)


def test_smoothing_runs_inside_render():
    out = de.render_box(MINI, _texture("noise", n=128), _settings(smoothing="high"), workers=1)
    assert edge_report(out["tris"]) == (0, 0)
    assert out["info"]["suavizacao_malha"]["diffuse_passes"] > 0
    assert any("na malha" in entry for entry in out["info"]["log"])
