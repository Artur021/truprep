"""Отверстие получает ровный венчик опор по краю."""
import math

import numpy as np
import trimesh

from truprep.supports_gen import SupportRecipe, find_holes, generate


def test_hole_rim():
    m = trimesh.creation.annulus(r_min=1.05, r_max=5.0, height=2.0, sections=96)
    m.apply_translation((0, 0, 10))
    r = SupportRecipe()
    holes = find_holes(m, r)
    assert len(holes) == 1
    assert abs(2 * math.sqrt(holes[0].area / math.pi) - 2.1) < 0.1
    sups = generate(m, 0, r)
    d = np.array([math.hypot(s.x, s.y) for s in sups])
    rim = np.sort(np.degrees([math.atan2(s.y, s.x) for s, dd in zip(sups, d) if dd < 1.05 + 0.45]))
    assert len(rim) == 5
    steps = np.diff(np.r_[rim, rim[0] + 360])
    assert np.all(np.abs(steps - 72) < 8)
    # и остальные опоры не налезают
    xy = np.array([(s.x, s.y) for s in sups])
    dist = np.hypot(*(xy[:, None] - xy[None]).transpose(2, 0, 1)) + np.eye(len(xy)) * 9
    assert dist.min() >= 0.77
