"""«Внутренние» опоры: с поверхности детали туда, куда снизу с платформы не достать."""
import numpy as np
import trimesh

from truprep.supports_gen import GenSupport, SupportRecipe, _point_ok, generate_ribs, layer_rings, point_ok_3d


def _ring_and_lid():
    ring = trimesh.creation.annulus(r_min=3, r_max=6, height=2)
    ring.apply_translation((0, 0, 11))                 # кольцо 10–12
    lid = trimesh.creation.cylinder(radius=7, height=1)
    lid.apply_translation((0, 0, 14.5))                # крышка 14–15
    return trimesh.util.concatenate([ring, lid])


def test_inner_support():
    m, r = _ring_and_lid(), SupportRecipe()
    assert abs(_point_ok(m, 4.5, 0, r) - 10.0) < 1e-6          # снизу видно только кольцо
    assert point_ok_3d(m, 4.5, 0, 14.0, r) == (14.0, 12.0)     # низ крышки над кольцом — с кольца
    assert point_ok_3d(m, 1.0, 0, 14.0, r) == (14.0, 0.0)      # в дыре кольца — с платформы
    assert point_ok_3d(m, 6.0, 0, 11.0, r) is None             # боковая стенка — не нависание
    g = GenSupport(0, 4.5, 0, 14.0, 12.0)
    assert g.inner and abs(g.outer_d(12.0, r) - r.d_bottom) < 1e-9 and abs(g.outer_d(14.0, r) - r.d_top) < 1e-9
    layers = sorted(layer_rings([g], 800, 0.02, r))
    assert layers[0] == int((12.0 - r.inner_embed) / 0.02) and layers[-1] == 699
    # к рёбрам «внутренние» опоры не привязываются
    a, b = GenSupport(0, -6.5, 0, 14.0), GenSupport(0, -6.5, 1.2, 14.0)
    assert len(generate_ribs([a, b, g])) == len(generate_ribs([a, b]))
