"""«Внутренние» опоры: с поверхности детали туда, куда снизу с платформы не достать."""
import math

import numpy as np
import pytest
import trimesh

from truprep.supports_gen import GenSupport, SupportRecipe, _point_ok, fit_3d, generate_ribs, layer_rings


def _ring_and_lid():
    ring = trimesh.creation.annulus(r_min=3, r_max=6, height=2)
    ring.apply_translation((0, 0, 11))                 # кольцо 10–12
    lid = trimesh.creation.cylinder(radius=7, height=1)
    lid.apply_translation((0, 0, 14.5))                # крышка 14–15
    return trimesh.util.concatenate([ring, lid])


def test_inner_support():
    m, r = _ring_and_lid(), SupportRecipe()
    assert abs(_point_ok(m, 4.5, 0, r) - 10.0) < 1e-6          # снизу видно только кольцо
    g = fit_3d(m, 4.5, 0, 14.0, r)                             # низ крышки над кольцом — с кольца
    assert abs(g.z_top - 14) < 1e-6 and abs(g.z_base - 12) < 1e-6 and g.grad < 1e-6 and abs(g.drop - r.inner_embed) < 1e-6
    q = fit_3d(m, 1.0, 0, 14.0, r)                             # в дыре кольца — с платформы
    assert abs(q.z_top - 14) < 1e-6 and not q.inner
    assert isinstance(fit_3d(m, 6.0, 0, 11.0, r), str)         # боковая стенка — не нависание
    assert g.inner and abs(g.outer_d(12.0, r) - r.d_bottom) < 1e-9 and abs(g.outer_d(14.0, r) - r.d_top) < 1e-9
    layers = sorted(layer_rings([g], 800, 0.02, r))
    assert abs(layers[0] - (12.0 - r.inner_embed) / 0.02) <= 1 and layers[-1] == 699
    # к рёбрам «внутренние» опоры не привязываются
    a, b = GenSupport(0, -6.5, 0, 14.0), GenSupport(0, -6.5, 1.2, 14.0)
    assert len(generate_ribs([a, b, g])) == len(generate_ribs([a, b]))


def _channel(tilt, wall=1.0, gap=1.5):
    """Наклонное дно толщиной wall и потолок над ним, как паз внутри каркаса."""
    floor = trimesh.creation.box((12, 6, wall))
    floor.apply_transform(trimesh.transformations.rotation_matrix(math.radians(tilt), [0, 1, 0]))
    floor.apply_translation((0, 0, 20))
    top = 20 + wall / 2 / math.cos(math.radians(tilt))         # дно в центре
    lid = trimesh.creation.box((14, 8, 1))
    lid.apply_translation((0, 0, top + gap + 0.5))
    return trimesh.util.concatenate([floor, lid]), top, top + gap


@pytest.mark.parametrize("tilt", [0, 15, 30, 45, 60])
def test_tilted_floor(tilt):
    """Дно почти никогда не ровное: опора встаёт на наклонное и нигде не висит и не протыкает стенку."""
    r = SupportRecipe()
    m, top, ceil = _channel(tilt)
    g = fit_3d(m, 0.0, 0.0, ceil, r)
    assert not isinstance(g, str), g
    slope = -math.tan(math.radians(tilt))
    assert abs(g.gx - slope) < 0.02 and abs(g.gy) < 0.02 and abs(g.z_base - top) < 1e-3
    th = 1.0 / math.cos(math.radians(tilt))
    seen = np.zeros(4)
    for li, parts in layer_rings([g], 2000, 0.02, r).items():
        z = (li + 0.5) * 0.02
        for q in parts[0]:
            assert np.allclose(q[0], q[-1])                    # контур замкнут
            f = top + slope * q[:, 0]
            assert np.all(z >= f - 0.16) and np.all(z >= f - th + 0.03)
            seen += [q[:, 0].max() > .25, q[:, 0].min() < -.25, q[:, 1].max() > .25, q[:, 1].min() < -.25]
    assert np.all(seen > 0)
    # поворот детали на платформе поворачивает и срез
    h = g.moved(0, 5.0, 5.0, math.pi / 2)
    assert abs(h.gy - slope) < 0.02 and abs(h.gx) < 0.02


def test_reasons():
    r = SupportRecipe()
    m, _, ceil = _channel(0, gap=0.2)
    assert "просвет" in fit_3d(m, 0, 0, ceil, r)
    m, _, ceil = _channel(0)
    wall = trimesh.creation.box((1, 6, 1.4))                   # стенка в 0,15 мм от точки
    wall.apply_translation((0.65, 0, ceil - 0.75))
    m = trimesh.util.concatenate([m, wall])
    assert "стенке" in fit_3d(m, 0, 0, ceil, r)
    assert fit_3d(m, -0.3, 0, ceil, r).inner                   # чуть дальше — уже можно
