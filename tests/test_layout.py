"""Ориентация и раскладка: деталь перевёрнута и стоит на 8 мм, детали не пересекаются
и не выходят за рабочую зону платформы."""
import math

import numpy as np
import trimesh

from truprep.layout import LayoutRecipe, footprint, layout, orient
from truprep.supports_gen import _fill_triangles, generate, generate_ribs


def _part(seed):
    m = trimesh.creation.box((8 + seed, 5, 3))
    m.apply_translation((seed * 3.0, -seed, 20))
    return m


def test_orient_flip_and_lift():
    m = trimesh.creation.cone(2.0, 6.0)          # вершина конуса вверх
    om, M = orient(m)
    assert abs(om.bounds[0, 2] - 8.0) < 1e-6
    assert M[2, 2] < -0.999                     # z → −z, без наклона
    assert om.vertices[:, 2].argmax() in np.where(np.isclose(om.vertices[:, 2], om.bounds[1, 2]))[0]
    # после переворота широкое основание конуса наверху
    top = om.vertices[om.vertices[:, 2] > om.bounds[1, 2] - 0.01]
    assert np.ptp(top[:, 0]) > 3.0


def test_layout_no_overlap_inside_zone():
    r = LayoutRecipe()
    prints, oms = [], []
    for k in range(12):
        om, _ = orient(_part(k % 4))
        s = generate(om, k)
        prints.append(footprint(om, s, generate_ribs(s, om), r.cell))
        oms.append(om)
    res = layout(prints, r, workers=1)
    assert not res.failed and len(res.placed) == 12
    # растр всех деталей: ни одна клетка не занята дважды
    cell, n = 0.1, 1000
    acc = np.zeros((n, n), np.int32)
    R = r.plate_d / 2 - r.margin
    for p in res.placed:
        m = oms[p.index].copy()
        m.apply_transform(p.matrix())
        xy = m.vertices[:, :2]
        assert np.hypot(*xy.T).max() <= R + 0.3
        img = np.zeros((n, n), np.uint8)
        import cv2
        t = np.round((m.triangles[:, :, :2] + 50) / cell).astype(np.int32)
        _fill_triangles(img, t, 1)
        acc += img
    assert acc.max() == 1
