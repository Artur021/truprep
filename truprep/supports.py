"""Восстановление поддержек из готового WZA.

Каждая поддержка CAMbridge — полая трубка-конус: в слое два концентрических
контура (стенка), лазер идёт только по контурам. Между трубками — тонкие
наклонные рёбра жёсткости, в слое это квадратики ~0,15 мм.

В WZA от CAMbridge поддержки записаны как контуры с типом геометрии G=301
и параметрами лазера поддержек (1100 мм/с · 90 Вт). Каждая поддержка —
сплошной конус: в каждом слое один замкнутый контур. Склеивая контуры
соседних слоёв по близости центров, получаем отдельные поддержки:
где стоят, до какой высоты идут и где касаются детали.

Рёбра жёсткости CAMbridge приваривает к контурам поддержек, поэтому
в отдельных слоях контур вытянут и его центр немного смещается —
допуск сопоставления это учитывает.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .wza import WZA

SUPPORT_G = 301
SUPPORT_SPEED = 1100.0


@dataclass
class Support:
    part: int
    first_layer: int
    last_layer: int
    centers: list[tuple[float, float]] = field(default_factory=list)
    areas: list[float] = field(default_factory=list)

    def z_range(self, t: float) -> tuple[float, float]:
        return self.first_layer * t, (self.last_layer + 1) * t

    @property
    def base(self) -> tuple[float, float]:
        return self.centers[0]

    @property
    def tip(self) -> tuple[float, float]:
        return self.centers[-1]

    def diameter(self, which: int) -> float:
        return float(2 * np.sqrt(self.areas[which] / np.pi))


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0].astype(float), pts[:, 1].astype(float)
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)


def layer_support_contours(w: WZA, li: int) -> list[tuple[int, float, float, float]]:
    """(деталь, x, y, площадь) каждого контура поддержки в слое."""
    out = []
    g = s = None
    for part in w.layers[li].parts:
        for r in part.records:
            if r.tag == "G":
                g = r.value
            elif r.tag == "S":
                s = r.value
            elif r.tag == "M" and g == SUPPORT_G and s == SUPPORT_SPEED:
                c = r.points[:-1].astype(float).mean(axis=0)
                out.append((part.index, float(c[0]), float(c[1]), _area(r.points)))
    # У каждой поддержки в слое два концентрических контура (наружный и
    # внутренний, сдвинутый на компенсацию луча): склеиваем их в одну запись
    # с площадью наружного.
    merged: list[tuple[int, float, float, float]] = []
    for p, x, y, a in sorted(out, key=lambda o: -o[3]):
        if not any(q == p and (x - mx) ** 2 + (y - my) ** 2 < 0.2 ** 2 for q, mx, my, _ in merged):
            merged.append((p, x, y, a))
    return merged


RIB_MAX_AREA = 0.04   # мм²: рёбра жёсткости в сечении — квадратики ~0,15 мм


MIN_LAYERS = 10      # обрывки короче 0,2 мм в воздухе — остатки рёбер, не поддержки


def extract_supports(w: WZA, max_jump: float = 0.3) -> list[Support]:
    """Склеивает сечения трубок-поддержек по слоям в отдельные поддержки.

    Мелкие сечения (рёбра жёсткости между поддержками) пропускаются,
    их считает count_ribs().
    """
    from scipy.spatial import cKDTree

    done: list[Support] = []
    active: list[Support] = []
    for li in range(len(w.layers)):
        cur = [c for c in layer_support_contours(w, li) if c[3] > RIB_MAX_AREA]
        if not active:
            active = [Support(p, li, li, [(x, y)], [a]) for p, x, y, a in cur]
            continue
        prev = np.array([s.centers[-1] for s in active])
        taken = set()
        nxt: list[Support] = []
        if cur:
            tree = cKDTree(np.array([(x, y) for _, x, y, _ in cur]))
            # каждой активной поддержке — ближайший контур в новом слое
            d, j = tree.query(prev, distance_upper_bound=max_jump)
            order = np.argsort(d)
            for k in order:
                s = active[k]
                if np.isfinite(d[k]) and j[k] not in taken:
                    taken.add(int(j[k]))
                    p, x, y, a = cur[j[k]]
                    s.centers.append((x, y))
                    s.areas.append(a)
                    s.last_layer = li
                    nxt.append(s)
                else:
                    done.append(s)
        else:
            done.extend(active)
        for jj, (p, x, y, a) in enumerate(cur):
            if jj not in taken:
                nxt.append(Support(p, li, li, [(x, y)], [a]))
        active = nxt
    done.extend(active)
    sups = _stitch(sorted(done, key=lambda s: (s.part, s.first_layer, s.base)))
    return [s for s in sups if s.first_layer == 0 or s.last_layer - s.first_layer + 1 >= MIN_LAYERS]


def _stitch(sups: list[Support], gap: int = 2, dist: float = 0.15) -> list[Support]:
    """Склеивает обрывки одной трубки (обрыв там, где к ней приварено ребро)."""
    sups = sorted(sups, key=lambda s: s.first_layer)
    out: list[Support] = []
    for s in sups:
        best = None
        for o in out:
            if o.part == s.part and 0 <= s.first_layer - o.last_layer <= gap:
                d = float(np.hypot(*np.subtract(s.base, o.tip)))
                if d < dist and (best is None or d < best[0]):
                    best = (d, o)
        if best:
            o = best[1]
            o.centers += s.centers
            o.areas += s.areas
            o.last_layer = s.last_layer
        else:
            out.append(s)
    return sorted(out, key=lambda s: (s.part, s.first_layer, s.base))


def count_ribs(w: WZA) -> int:
    """Сколько сечений рёбер жёсткости во всех слоях (для сводки)."""
    return sum(1 for li in range(len(w.layers))
               for c in layer_support_contours(w, li) if c[3] <= RIB_MAX_AREA)
