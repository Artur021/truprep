"""Ориентация деталей и раскладка на платформе.

Правила сняты с настроек CAMbridge (CAMSetup.xml, профиль TRUMPF / Scheftner_CoCr)
и проверены по эталонным платформам:

  ориентация   TurnItem = upside-down: деталь переворачивается (z → −z),
               без наклона (Optimization3D = none);
               Rotation2D = MinSpace: поворот вокруг Z к наименьшему
               описанному прямоугольнику;
               MinVerticalPlacement = 8: низ детали на высоте 8 мм.
  платформа    круг 100 × 100 мм с полями 2 мм (RegionShape = ellipse,
               Margins 2), начало координат в центре.
  раскладка    от большей детали к меньшей (sortByAreaDesc), зазор
               между деталями 0,15 мм (Spacing), повороты шагом 15°
               (AngleStep), форма детали — её настоящий контур
               (algoArbitraryShape), а не прямоугольник; детали
               собираются к центру (Alignment = center).

Поддержки и рёбра не меняются при повороте вокруг Z и сдвиге в плане,
поэтому считаются один раз для ориентированной детали в её собственных
координатах, а при раскладке переносятся вместе с ней.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np
import trimesh
from scipy.signal import fftconvolve

from .supports_gen import GenSupport, Rib, SupportRecipe, _fill_triangles


@dataclass
class LayoutRecipe:
    lift: float = 8.0              # MinVerticalPlacement, мм
    plate_d: float = 100.0         # диаметр платформы, мм
    margin: float = 2.0            # поля от края, мм
    spacing: float = 0.15          # зазор между деталями, мм
    angle_step: float = 15.0       # шаг поворота при раскладке, °
    cell: float = 0.25             # шаг растра для раскладки, мм
    gravity_step: float = 30.0     # шаг направлений «тяжести», которые перебирает раскладка, °
    shift_dir_step: float = 30.0   # направления сдвига первой детали, °
    first_shifts: tuple = (3.0, 6.0, 9.0, 12.0, 15.0)   # на сколько сдвигать первую деталь, мм
    easy_fill: float = 0.8         # если «к центру» детали уложились в эту долю радиуса — не перебирать


# ---------------------------------------------------------------- ориентация

def _rz(a: float) -> np.ndarray:
    c, s = math.cos(a), math.sin(a)
    m = np.eye(4)
    m[:2, :2] = [[c, -s], [s, c]]
    return m


def orient(mesh: trimesh.Trimesh, r: LayoutRecipe = LayoutRecipe()) -> tuple[trimesh.Trimesh, np.ndarray]:
    """Перевернуть, повернуть к наименьшему прямоугольнику, поставить на 8 мм.

    Возвращает (ориентированная копия, матрица 4×4 из координат STL).
    Центр описанного прямоугольника — в начале координат.
    """
    flip = np.diag([1.0, -1.0, -1.0, 1.0])          # 180° вокруг X
    v = trimesh.transform_points(mesh.vertices, flip)
    hull = v[:, :2][_hull2(v[:, :2])]
    t2, ext = trimesh.bounds.oriented_bounds_2D(hull)
    a = math.atan2(t2[1, 0], t2[0, 0])
    # из двух равноценных положений берём то, где длинная сторона вдоль X
    if ext[1] > ext[0]:
        a += math.pi / 2
    m = _rz(a) @ flip
    v = trimesh.transform_points(mesh.vertices, m)
    lo, hi = v.min(0), v.max(0)
    sh = np.eye(4)
    sh[:3, 3] = [-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, r.lift - lo[2]]
    m = sh @ m
    out = mesh.copy()
    out.apply_transform(m)
    return out, m


def _hull2(p: np.ndarray) -> np.ndarray:
    from scipy.spatial import ConvexHull
    return ConvexHull(p).vertices


# ---------------------------------------------------------------- отпечаток

def footprint(mesh: trimesh.Trimesh, sups: list[GenSupport], ribs: list[Rib],
              cell: float, sr: SupportRecipe = SupportRecipe()):
    """Растр отпечатка детали с опорами в её координатах.

    Возвращает (маска uint8, x0, y0) — координаты левого нижнего пикселя.
    """
    pts = [mesh.vertices[:, :2]]
    if sups:
        pts.append(np.array([(s.x, s.y) for s in sups]))
    allp = np.vstack(pts)
    pad = 2 + sr.d_bottom
    x0, y0 = allp.min(0) - pad
    x1, y1 = allp.max(0) + pad
    w, h = int(math.ceil((x1 - x0) / cell)) + 1, int(math.ceil((y1 - y0) / cell)) + 1
    img = np.zeros((h, w), np.uint8)
    sh = 4                                          # дробные пиксели для cv2
    k = (1 << sh) / cell

    def px(xy):
        return np.round((np.asarray(xy) - [x0, y0]) * k).astype(np.int32)

    tri = px(mesh.triangles[:, :, :2].reshape(-1, 2)).reshape(-1, 3, 2)
    _fill_triangles(img, tri, 1, shift=sh)
    for s in sups:
        c = px((s.x, s.y))
        cv2.circle(img, tuple(int(v) for v in c), int(round(sr.d_bottom / 2 * k)), 1, -1, shift=sh)
    for rb in ribs:
        a, b = px((rb.x0, rb.y0)), px((rb.x1, rb.y1))
        cv2.line(img, tuple(int(v) for v in a), tuple(int(v) for v in b), 1,
                 max(1, int(round(sr.rib_size / cell))), shift=sh)
    return img, float(x0), float(y0)


# ---------------------------------------------------------------- раскладка

@dataclass
class Placed:
    index: int
    angle: float          # поворот вокруг Z, рад (поверх ориентации)
    dx: float
    dy: float

    def matrix(self) -> np.ndarray:
        m = _rz(self.angle)
        m[:2, 3] = [self.dx, self.dy]
        return m


@dataclass
class LayoutResult:
    placed: list[Placed] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)   # не поместились
    occupancy: np.ndarray | None = None
    origin: float = 0.0
    radius: float = 0.0          # до какого радиуса от центра платформы доходят детали, мм
    strategy: str = ""


def _rotate_mask(img: np.ndarray, x0: float, y0: float, ang: float, cell: float):
    """Повернуть растр отпечатка вокруг начала координат детали."""
    h, w = img.shape
    corners = np.array([[x0, y0], [x0 + w * cell, y0], [x0, y0 + h * cell], [x0 + w * cell, y0 + h * cell]])
    c, s = math.cos(ang), math.sin(ang)
    rc = corners @ np.array([[c, s], [-s, c]])
    nx0, ny0 = rc.min(0) - cell
    nx1, ny1 = rc.max(0) + cell
    nw, nh = int(math.ceil((nx1 - nx0) / cell)) + 1, int(math.ceil((ny1 - ny0) / cell)) + 1
    # пиксель нового растра → точка → обратный поворот → пиксель старого
    uu, vv = np.meshgrid(np.arange(nw), np.arange(nh))
    X = nx0 + uu * cell
    Y = ny0 + vv * cell
    sx = (X * c + Y * s - x0) / cell
    sy = (-X * s + Y * c - y0) / cell
    out = cv2.remap(img, sx.astype(np.float32), sy.astype(np.float32), cv2.INTER_NEAREST,
                    borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    return out, nx0, ny0


def layout(prints: list[tuple[np.ndarray, float, float]], r: LayoutRecipe = LayoutRecipe(),
           workers: int | None = None) -> LayoutResult:
    """Разложить отпечатки по платформе.

    prints — по детали (маска, x0, y0) в координатах ориентированной детали.
    Пробует несколько стратегий (к центру и «под тяжестью» к краю, направления
    через gravity_step) и берёт ту, где поместилось больше деталей, а при равенстве —
    где занятая область компактнее (меньше радиус от центра платформы).
    """
    best = None
    strategies = [("center", None)]
    strategies += [("gravity", (math.cos(t), math.sin(t))) for t in np.radians(np.arange(0, 360, r.gravity_step))]
    # первую (самую большую) деталь сдвигаем от центра, остальные — как можно ближе к центру
    for t in np.radians(np.arange(0, 360, r.shift_dir_step)):
        for d in r.first_shifts:
            strategies.append(("radius", (d * math.cos(t), d * math.sin(t))))
    # если «к центру» всё влезло с запасом — перебор не нужен
    first = _layout_one(prints, r, "center", None)
    first.strategy = "center"
    R = r.plate_d / 2 - r.margin
    if not first.failed and first.radius <= r.easy_fill * R:
        return first
    strategies = strategies[1:]
    if workers == 1:
        results = [_layout_one(prints, r, mo, ar) for mo, ar in strategies]
    else:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_layout_star, [(prints, r, mo, ar) for mo, ar in strategies]))
    best = ((len(first.failed), round(first.radius, 2)), first)
    for (mode, arg), res in zip(strategies, results):
        res.strategy = f"{mode} {np.round(arg, 1).tolist() if arg is not None else ''}".strip()
        score = (len(res.failed), round(res.radius, 2))
        if best is None or score < best[0]:
            best = (score, res)
    return best[1]


def _layout_star(a):
    res = _layout_one(*a)
    res.occupancy = None          # не гонять большой растр между процессами
    return res


def place_more(prints, fixed, r: LayoutRecipe = LayoutRecipe(), workers: int | None = None) -> LayoutResult:
    """Доложить новые детали в свободное место, не двигая тех, что уже лежат.

    prints — отпечатки новых деталей, fixed — [(отпечаток, Placed), …] уже лежащих.
    Индексы в ответе — по prints.
    """
    best = _layout_one(prints, r, "radius", None, fixed)
    best.strategy = "add radius"
    if best.failed:
        dirs = [(math.cos(t), math.sin(t)) for t in np.radians(np.arange(0, 360, r.gravity_step))]
        jobs = [(prints, r, "center", None, fixed)] + [(prints, r, "gravity", d, fixed) for d in dirs]
        if workers == 1:
            results = [_layout_star(j) for j in jobs]
        else:
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_layout_star, jobs))
        for j, res in zip(jobs, results):
            res.strategy = f"add {j[2]}"
            if (len(res.failed), res.radius) < (len(best.failed), best.radius):
                best = res
    return best


def _layout_one(prints, r: LayoutRecipe, mode: str, arg, fixed=()) -> LayoutResult:
    cell = r.cell
    R = r.plate_d / 2 - r.margin
    n = int(math.ceil(2 * R / cell)) + 3
    origin = -n * cell / 2                       # координата пикселя 0
    yy, xx = np.mgrid[0:n, 0:n]
    cx = origin + (xx + 0.5) * cell
    cy = origin + (yy + 0.5) * cell
    occ = (cx ** 2 + cy ** 2 > R ** 2).astype(np.float32)   # 1 = занято / за краем
    grow = max(1, int(math.ceil(r.spacing / cell)))
    kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1))

    order = sorted(range(len(prints)), key=lambda i: -int(prints[i][0].sum()))
    res = LayoutResult()
    for (img, x0, y0), pl in fixed:              # уже лежащие детали: занять их место (округление как в проверке)
        m, mx0, my0 = _rotate_mask(img, x0, y0, pl.angle, cell)
        vv, uu = np.nonzero(m)
        vv = vv + int(round((my0 + pl.dy - origin) / cell))
        uu = uu + int(round((mx0 + pl.dx - origin) / cell))
        ok = (vv >= 0) & (vv < n) & (uu >= 0) & (uu < n)
        occ[vv[ok], uu[ok]] = 1
    for rank, i in enumerate(order, start=1 if len(fixed) else 0):
        img, x0, y0 = prints[i]
        best = None
        for k in range(int(round(360 / r.angle_step))):
            ang = math.radians(k * r.angle_step)
            m, mx0, my0 = _rotate_mask(img, x0, y0, ang, cell)
            md = cv2.dilate(m, kern).astype(np.float32)   # деталь + зазор
            mh, mw = md.shape
            if mh >= n or mw >= n:
                continue
            # coll[v,u] > 0 — если левый нижний угол маски поставить в пиксель (u,v), будет пересечение
            coll = fftconvolve(occ, md[::-1, ::-1], mode="valid")
            free = coll < 0.5
            if not free.any():
                continue
            # где окажется начало координат детали для каждой позиции
            vs, us = np.nonzero(free)
            ox = origin + us * cell - mx0
            oy = origin + vs * cell - my0
            ccx = ox + mx0 + mw * cell / 2
            ccy = oy + my0 + mh * cell / 2
            if mode == "center":     # Alignment = center: центр отпечатка ближе к центру платформы
                d = np.hypot(ccx, ccy)
            elif mode == "gravity":  # «тяжесть»: как можно дальше к краю, вдоль края — к середине
                gx, gy = arg
                d = -(ccx * gx + ccy * gy) + 0.05 * np.abs(-ccx * gy + ccy * gx)
            elif rank == 0:          # radius, первая деталь: центр — ближе к заданной точке
                d = np.hypot(ccx - arg[0], ccy - arg[1])
            else:                    # radius: деталь как можно меньше выступает от центра
                pts = cv2.findNonZero(m)
                hull = cv2.convexHull(pts).reshape(-1, 2).astype(np.float64)
                hx = origin + (us[:, None] + hull[None, :, 0] + 0.5) * cell
                hy = origin + (vs[:, None] + hull[None, :, 1] + 0.5) * cell
                d = np.hypot(hx, hy).max(1) + 1e-3 * np.hypot(ccx, ccy)
            j = int(np.argmin(d))
            cand = (round(float(d[j]), 3), k, ang, float(ox[j]), float(oy[j]), int(us[j]), int(vs[j]), m)
            if best is None or cand[0] < best[0]:
                best = cand
        if best is None:
            res.failed.append(i)
            continue
        _, _, ang, ox, oy, u, v, m = best
        mh, mw = m.shape
        occ[v:v + mh, u:u + mw] = np.maximum(occ[v:v + mh, u:u + mw], m.astype(np.float32))
        res.placed.append(Placed(i, ang, ox, oy))
        vv, uu = np.nonzero(m)
        res.radius = max(res.radius, float(np.hypot(origin + (u + uu + 0.5) * cell,
                                                    origin + (v + vv + 0.5) * cell).max()))
    res.occupancy = occ
    res.origin = origin
    return res


# ---------------------------------------------------------------- перенос опор

def move_supports(sups: list[GenSupport], ribs: list[Rib], p: Placed, part: int):
    c, s = math.cos(p.angle), math.sin(p.angle)

    def tr(x, y):
        return c * x - s * y + p.dx, s * x + c * y + p.dy

    ns = [GenSupport(part, *tr(g.x, g.y), g.z_top, g.z_base) for g in sups]
    nr = []
    for rb in ribs:
        a, b = tr(rb.x0, rb.y0), tr(rb.x1, rb.y1)
        nr.append(Rib(part, a[0], a[1], rb.z0, b[0], b[1], rb.z1))
    return ns, nr
