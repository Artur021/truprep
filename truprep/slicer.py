"""Слайсер: поставленные на платформу детали → слои WZA.

Правила сняты с эталонного файла CAMbridge (15.12.2026) и с его настроек
(CAMSetup.xml, профиль TRUMPF):

  слой            0,02 мм, сечение по середине слоя
  контур G0       сечение детали как есть          700 мм/с · 80 Вт
  контур G2       внутрь на 0,06 мм                700 мм/с · 80 Вт
  контур G3       внутрь на 0,12 мм                700 мм/с · 80 Вт
  штриховка       область внутрь на 0,09 мм от G0, шаг 0,06 мм,
                  «шахматка» клетками 3 мм, угол 15° на чётных слоях
                  и 60° на нечётных, в соседних клетках — под 90°
                                                   800 мм/с · 80 Вт
  поддержки G301  контуры, 1100 мм/с · 90 Вт (пока берутся из эталона)

Порядок записи в слое, как у CAMbridge: по деталям; в детали — поддержки,
потом штриховка, потом контуры G3, G2, G0. Скорость и мощность пишутся
только при смене, фокус — один раз в начале слоя.

Положение клеток «шахматки» у CAMbridge от слоя к слою сдвигается по
правилу, которое мы пока не восстановили; здесь сетка сдвигается на
полклетки за слой. Шаг, углы, отступ от края и размер клетки — те же.
"""
from __future__ import annotations

import math
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.affinity import rotate
from shapely.geometry import LineString, MultiLineString, Polygon, box
from shapely.ops import unary_union

from .wza import WZA, Layer, PartLayer, Record


@dataclass
class Recipe:
    thickness: float = 0.02
    contour_offsets: tuple = ((3, 0.12), (2, 0.06), (0, 0.0))   # (G, отступ внутрь), в порядке записи
    contour_speed: float = 700.0
    contour_power: float = 80.0
    hatch_border: float = 0.09
    hatch_step: float = 0.06
    hatch_cell: float = 3.0
    hatch_angle0: float = 15.0
    hatch_angle_step: float = 45.0
    hatch_speed: float = 800.0
    hatch_power: float = 80.0
    support_speed: float = 1100.0
    support_power: float = 90.0
    focus: float = 0.0
    simplify: float = 0.001


@dataclass
class PartSlices:
    """Сечения одной детали: список слоёв, в каждом — shapely (Multi)Polygon или None."""
    index: int
    name: str
    sections: list = field(default_factory=list)


# ------------------------------------------------------------------ нарезка
def slice_mesh(mesh, n_layers: int, t: float) -> list:
    """Сечения сетки по серединам слоёв 0..n_layers-1."""
    heights = (np.arange(n_layers) + 0.5) * t
    paths = mesh.section_multiplane(plane_origin=[0, 0, 0], plane_normal=[0, 0, 1], heights=heights)
    out = []
    for p in paths:
        if p is None or len(p.entities) == 0:
            out.append(None)
            continue
        polys = [pl for pl in p.polygons_full if pl.area > 1e-6]
        out.append(unary_union(polys) if polys else None)
    return out


# ------------------------------------------------------------------ штриховка
def hatch_region(region, li: int, r: Recipe) -> np.ndarray:
    """Отрезки штриховки (k, 2, 2) для области в слое li."""
    if region is None or region.is_empty:
        return np.zeros((0, 2, 2))
    ang = (r.hatch_angle0 + r.hatch_angle_step * li) % 90.0
    # переводим область в систему сетки: ось u под углом ang
    reg = rotate(region, -ang, origin=(0, 0), use_radians=False)
    minx, miny, maxx, maxy = reg.bounds
    c = r.hatch_cell
    shift = (li % 2) * c / 2.0
    i0, i1 = math.floor((minx - shift) / c), math.ceil((maxx - shift) / c)
    j0, j1 = math.floor((miny - shift) / c), math.ceil((maxy - shift) / c)
    segs = []
    for i in range(i0, i1):
        for j in range(j0, j1):
            cx0, cy0 = shift + i * c, shift + j * c
            cell = reg.intersection(box(cx0, cy0, cx0 + c, cy0 + c))
            if cell.is_empty:
                continue
            horizontal = (i + j) % 2 == 0
            lines = []
            if horizontal:
                y = cy0 + r.hatch_step / 2
                while y < cy0 + c:
                    lines.append(((cx0 - 0.01, y), (cx0 + c + 0.01, y)))
                    y += r.hatch_step
            else:
                x = cx0 + r.hatch_step / 2
                while x < cx0 + c:
                    lines.append(((x, cy0 - 0.01), (x, cy0 + c + 0.01)))
                    x += r.hatch_step
            if not lines:
                continue
            cut = cell.intersection(MultiLineString(lines))
            for g in getattr(cut, "geoms", [cut]):
                if isinstance(g, LineString) and not g.is_empty and g.length > 1e-4:
                    cs = np.asarray(g.coords)
                    segs.append([cs[0], cs[-1]])
    if not segs:
        return np.zeros((0, 2, 2))
    s = np.asarray(segs)
    # обратно в систему платформы
    a = math.radians(ang)
    rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    return s @ rot.T


# ------------------------------------------------------------------ слой детали
def _rings(geom, simplify: float) -> list[np.ndarray]:
    """Все замкнутые контуры (наружные и отверстия) как массивы точек."""
    out = []
    if geom is None or geom.is_empty:
        return out
    geom = geom.simplify(simplify, preserve_topology=True) if simplify else geom
    for poly in getattr(geom, "geoms", [geom]):
        if poly.is_empty or not isinstance(poly, Polygon):
            continue
        for ring in [poly.exterior, *poly.interiors]:
            pts = np.asarray(ring.coords, dtype=np.float32)
            if len(pts) >= 4:
                out.append(pts)
    return out


def part_layer_paths(section, li: int, r: Recipe) -> dict:
    """Траектории детали в слое: {'hatch': (k,2,2), 'contours': [(G, [кольца])]}."""
    res = {"hatch": np.zeros((0, 2, 2)), "contours": []}
    if section is None or section.is_empty:
        return res
    res["hatch"] = hatch_region(section.buffer(-r.hatch_border, join_style=1), li, r)
    for g, off in r.contour_offsets:
        geom = section if off == 0 else section.buffer(-off, join_style=1)
        rings = _rings(geom, r.simplify)
        if rings:
            res["contours"].append((g, rings))
    return res


def _layer_job(args):
    li, sections, r = args
    return li, [part_layer_paths(s, li, r) for s in sections]


# ------------------------------------------------------------------ сборка WZA
def build_wza(parts: list[PartSlices], n_layers: int, r: Recipe,
              supports: list[dict] | None = None, workers: int | None = None,
              job_name: str = "Job name", comment: str = "truprep") -> WZA:
    """Собирает WZA. supports[li][part_index] = список контуров поддержек (n,2)."""
    jobs = [(li, [p.sections[li] for p in parts], r) for li in range(n_layers)]
    results: dict[int, list] = {}
    if workers == 1:
        for j in jobs:
            li, res = _layer_job(j)
            results[li] = res
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for li, res in ex.map(_layer_job, jobs, chunksize=16):
                results[li] = res

    w = WZA(job_name=job_name, layer_thickness=r.thickness,
            part_names=[(p.index, p.name) for p in parts], comment=comment)
    state = {"S": None, "P": None}
    for li in range(n_layers):
        layer = Layer()
        first = True
        for pi, part in enumerate(parts):
            recs: list[Record] = []

            def setp(speed, power):
                nonlocal first
                if first:
                    recs.extend([Record("S", speed), Record("P", power), Record("F", r.focus)])
                    state.update(S=speed, P=power)
                    first = False
                    return
                if state["S"] != speed:
                    recs.append(Record("S", speed))
                    state["S"] = speed
                if state["P"] != power:
                    recs.append(Record("P", power))
                    state["P"] = power

            sup = (supports or {}).get(li, {}).get(part.index, []) if supports else []
            if sup:
                setp(r.support_speed, r.support_power)
                for ring in sup:
                    recs += [Record("G", 301), Record("M", points=np.asarray(ring, dtype=np.float32))]
            paths = results[li][pi]
            if len(paths["hatch"]):
                setp(r.hatch_speed, r.hatch_power)
                recs += [Record("G", 301), Record("H", points=paths["hatch"].reshape(-1, 2).astype(np.float32))]
            if paths["contours"]:
                setp(r.contour_speed, r.contour_power)
                for g, rings in paths["contours"]:
                    for ring in rings:
                        recs += [Record("G", g), Record("M", points=ring)]
            if recs:
                layer.parts.append(PartLayer(part.index, recs))
        w.layers.append(layer)
    w.header_value = wza_timestamp()
    return w


def wza_timestamp(now=None) -> float:
    """Поле f64 заголовка WZA — дата и время расчёта: дни от 01.01.2000 (местное время).

    Проверено на двух эталонах: 9845,5102 = 15.12.2026 12:14, 9845,6828 = 15.12.2026 16:23 —
    ровно время записи файлов CAMbridge.
    """
    import datetime as dt
    now = now or dt.datetime.now()
    return (now - dt.datetime(2000, 1, 1)).total_seconds() / 86400.0
