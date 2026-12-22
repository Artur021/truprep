"""Генератор поддержек по рецепту CAMbridge (стиль Scheftner_CoCr).

Рецепт снят с настроек CAMbridge и проверен на восстановленных из WZA
поддержках платформы 15.12.2026:

  нависание      грань смотрит вниз круче 65° от вертикали (nz < −cos 65°)
  шаг опор       ~1,15 мм (CAMbridge: 1,1 между соседними, 1,2 между рядами)
  трубка         полый конус, наружный Ø 0,674 мм у платформы → 0,388 мм у детали
                 (0,8 и 0,45 мм × масштаб 0,85), стенка 0,06 мм
  зазор          трубка не подходит к чужой поверхности детали ближе 0,5 мм
  край           не ставить ближе 0,2 мм к острой кромке
  только с платформы (опоры на саму деталь запрещены)

Рёбра жёсткости между трубками и правки техника — следующий шаг.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union


@dataclass
class SupportRecipe:
    overhang_deg: float = 65.0
    spacing: float = 1.15          # для режима «сетка»
    along: float = 1.1             # шаг опор вдоль ряда (CAMbridge Distance2CurStrand)
    between: float = 1.2           # шаг между рядами (CAMbridge Distance2PreStrand)
    first_row: float = 0.3         # отступ первого ряда от края зоны нависания
    layout: str = "pack"           # "pack" — плотная укладка с шагом min_dist от края зоны внутрь;
                                   # "cover" — наименьший набор опор, покрывающий нависания;
                                   # "rows" — ряды вдоль формы; "grid" — шестиугольная сетка
    cover_radius: float = 1.0      # каждая точка нависания — не дальше этого от опоры, мм
    sample: float = 0.2            # шаг выборки точек нависания, мм
    pack_from: str = "center"       # "rim" — сначала ряд вдоль края, потом от середины к краю;
                                    # "center" — от середины к краю; "edge" — ряды от края внутрь
    rim_band: tuple = (0.12, 0.35)  # опора у края: центр в стольких мм от края нависания
    edge_fill: bool = True          # после укладки добрать опоры там, где край нависания далеко от опор
    edge_cover: float = 0.8         # край дальше этого от опоры — добрать, мм
    edge_min_dist: float = 1.0      # добранная опора не ближе этого к соседним, мм
    # отверстия (каналы под винт и т.п.): ровный венчик опор по краю, как ставит техник
    hole_min_d: float = 0.5        # отверстия меньше — не трогаем, мм
    hole_max_d: float = 4.0        # больше — это уже проём каркаса, обычная расстановка, мм
    hole_edge: float = 0.2         # центр опоры от края отверстия, мм (у техника 0,1–0,25)
    hole_step: float = 1.6         # шаг опор по венчику, мм; число опор = длина / шаг
    hole_n: tuple = (3, 5)         # не меньше и не больше опор на отверстие
    inner_embed: float = 0.1       # низ «внутренней» опоры врастает в деталь на столько, мм
    inner_max_tilt: float = 70.0   # круче такого дна опору не ставим, °
    inner_floor: float = 0.8       # какая доля основания опоры должна стоять на дне
    inner_min_h: float = 0.3       # «внутренняя» опора не короче, мм
    min_dist: float = 1.2          # опоры не ближе этого друг к другу, мм (CAMbridge Distance2PreStrand)
    # рёбра жёсткости (CAMbridge «Projections»): крест из двух наклонных стоек
    # между соседними трубками; размеры сняты с эталонных WZA
    rib_height: float = 3.2        # высота креста от центра до центра трубок, мм (по эталонам CAMbridge 3,1–3,3)
    rib_gap: float = 2.7           # промежуток между крестами, мм (шаг ярусов у CAMbridge ~5,9)
    rib_size: float = 0.15         # сечение стойки в слое, мм (Width)
    rib_hide: float = 0.09         # у стенки трубки стойку не рисуем: там и так металл (у CAMbridge видна с ~0,38 мм от центра)
    rib_max_len: float = 2.5       # не соединять трубки дальше этого, мм
    rib_center_shift: float = 0.15 # центр стопки крестов — на середине нижней трубки + сдвиг, мм
    rib_top_margin: float = 0.5    # стойка кончается ниже вершины трубки на столько, мм
    close: float = 0.3             # «склейка» соседних кусочков зоны нависания, мм
    min_island: float = 0.2        # островки зоны меньше этой площади, мм², не получают свой ряд
    d_bottom: float = 0.674
    d_top: float = 0.388
    wall: float = 0.06
    clearance: float = 0.5
    edge_margin: float = 0.2
    min_height: float = 0.5


@dataclass
class GenSupport:
    part: int
    x: float
    y: float
    z_top: float          # высота точки касания, мм
    z_base: float = 0.0   # откуда растёт: 0 — с платформы, иначе с поверхности детали («внутренняя» опора)
    # низ «внутренней» опоры срезан по форме дна: плоскость z = z_base − drop + gx·(x−x0) + gy·(y−y0)
    gx: float = 0.0
    gy: float = 0.0
    drop: float = 0.1     # на сколько плоскость среза ниже дна в центре (низ врастает в деталь), мм

    @property
    def inner(self) -> bool:
        return self.z_base > 1e-6

    def outer_d(self, z: float, r: SupportRecipe) -> float:
        h = self.z_top - self.z_base
        f = min(max((z - self.z_base) / h, 0.0), 1.0) if h > 0 else 1.0
        return r.d_bottom + (r.d_top - r.d_bottom) * f

    @property
    def grad(self) -> float:
        return math.hypot(self.gx, self.gy)

    def moved(self, part: int, x: float, y: float, angle: float = 0.0) -> "GenSupport":
        """Та же опора на другом месте; при повороте детали наклон среза поворачивается вместе с ней."""
        c, s = math.cos(angle), math.sin(angle)
        return replace(self, part=part, x=x, y=y, gx=c * self.gx - s * self.gy, gy=s * self.gx + c * self.gy)


def _overhang_region(mesh, r: SupportRecipe):
    """Проекция нависающих граней на платформу (shapely)."""
    nz = mesh.face_normals[:, 2]
    sel = np.where(nz < -math.cos(math.radians(r.overhang_deg)))[0]
    tris = mesh.vertices[mesh.faces[sel]][:, :, :2]
    polys = [Polygon(t) for t in tris if Polygon(t).area > 1e-9]
    return unary_union(polys) if polys else None, set(sel.tolist())


def _points_along(line, step: float) -> list:
    """Точки вдоль линии/кольца с шагом step, равномерно на всю длину."""
    L = line.length
    if L < 1e-6:
        return []
    n = max(1, int(round(L / step)))
    closed = line.is_ring if hasattr(line, "is_ring") else False
    ds = np.linspace(0, L, n, endpoint=not closed) if n > 1 else [L / 2]
    return [tuple(line.interpolate(d).coords[0]) for d in ds]


def _row_points(region, r: SupportRecipe) -> list:
    """Ряды опор вдоль формы зоны нависания, как у CAMbridge.

    Первый ряд идёт по контуру зоны с отступом first_row, следующие — внутрь
    через between; на каждом ряду опоры через along. Узкие места (дуги
    бюгеля), куда ряд не помещается, получают один ряд по середине.
    """
    pts: list = []
    for poly in getattr(region, "geoms", [region]):
        if poly.area < r.min_island:
            continue
        d = r.first_row
        placed = False
        while True:
            ring_geom = poly.buffer(-d, join_style=1)
            if ring_geom.is_empty:
                break
            for comp in getattr(ring_geom, "geoms", [ring_geom]):
                for ring in [comp.exterior, *comp.interiors]:
                    pts += _points_along(ring, r.along)
                    placed = True
            d += r.between
        if not placed:
            # узкая полоса: средняя линия ≈ контур, сжатый до половины ширины
            w = 2 * poly.area / max(poly.length, 1e-6)
            core = poly.buffer(-w * 0.45, join_style=1)
            src = core if not core.is_empty else poly
            for comp in getattr(src, "geoms", [src]):
                pts += _points_along(comp.exterior, r.along * 2)
    return pts


def _hex_points(region, step: float) -> np.ndarray:
    minx, miny, maxx, maxy = region.bounds
    pts = []
    dy = step * math.sqrt(3) / 2
    row = 0
    y = miny
    while y <= maxy:
        x = minx + (step / 2 if row % 2 else 0)
        while x <= maxx:
            pts.append((x, y))
            x += step
        y += dy
        row += 1
    return np.array(pts)


def generate(mesh, part: int, r: SupportRecipe = SupportRecipe()) -> list[GenSupport]:
    """Поддержки для одной поставленной детали (mesh в координатах платформы)."""
    if r.layout in ("cover", "pack"):
        return _generate_cover(mesh, part, r)
    region, overhang_faces = _overhang_region(mesh, r)
    if region is None or region.is_empty:
        return []
    # кандидаты — узлы шестиугольной сетки внутри зоны нависания (с небольшим
    # запасом, чтобы точка не попадала ровно на край зоны)
    if r.layout == "grid":
        zone = region.buffer(0.05)
        cand = [p for p in _hex_points(region, r.spacing) if zone.contains(Point(p))]
    else:
        merged = region.buffer(r.close, join_style=1).buffer(-r.close, join_style=1) if r.close else region
        cand = _row_points(merged, r)
    # самая низкая точка детали всегда получает опору
    low = mesh.vertices[np.argmin(mesh.vertices[:, 2])][:2]
    cand.append(low)
    cand = np.array(cand)

    origins = np.column_stack([cand, np.full(len(cand), -1.0)])
    dirs = np.tile([0.0, 0.0, 1.0], (len(cand), 1))
    locs, ray_idx, tri_idx = mesh.ray.intersects_location(origins, dirs, multiple_hits=False)

    out: list[GenSupport] = []
    hit = {int(i): (loc, int(f)) for loc, i, f in zip(locs, ray_idx, tri_idx)}
    for i, (x, y) in enumerate(cand):
        if i not in hit:
            continue
        loc, f = hit[i]
        if f not in overhang_faces or loc[2] < r.min_height:
            continue
        if not _clear(mesh, x, y, loc[2], mesh.face_normals[f][2], r):
            continue
        # не ставить вплотную к уже поставленной опоре
        if any((s.x - x) ** 2 + (s.y - y) ** 2 < (0.75 * r.along) ** 2 for s in out):
            continue
        out.append(GenSupport(part, float(x), float(y), float(loc[2])))
    return out


def _clear(mesh, x: float, y: float, z_top: float, nz: float, r: SupportRecipe, z_start: float = -1.0) -> bool:
    """Трубка не задевает деталь ниже точки касания.

    Лучи вверх по окружности вершины трубки должны упираться в деталь не ниже,
    чем позволяет наклон самой грани касания плюс зазор 0,5 мм. Иначе под
    точкой касания есть другой выступ детали, и трубка в него врежется.
    """
    n = 8
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    rad = r.d_top / 2 + 0.05
    slope_drop = rad * math.sqrt(max(0.0, 1 - nz * nz)) / max(abs(nz), 1e-3)
    o = np.column_stack([x + rad * np.cos(ang), y + rad * np.sin(ang), np.full(n, z_start)])
    d = np.tile([0.0, 0.0, 1.0], (n, 1))
    locs, idx, _ = mesh.ray.intersects_location(o, d, multiple_hits=False)
    return all(l[2] >= z_top - slope_drop - r.clearance for l in locs)


def ring(cx: float, cy: float, d: float, n: int = 20) -> np.ndarray:
    a = np.linspace(0, 2 * np.pi, n + 1)
    a[-1] = 0.0
    return np.column_stack([cx + d / 2 * np.cos(a), cy + d / 2 * np.sin(a)]).astype(np.float32)


@dataclass
class Rib:
    part: int
    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float


def generate_ribs(sups: list[GenSupport], mesh=None, r: SupportRecipe = SupportRecipe()) -> list[Rib]:
    """Наклонные рёбра между соседними трубками одной детали.

    Как у CAMbridge: трубки связаны деревом (минимальное остовное дерево по
    расстоянию в плане); на каждой связи — кресты высотой rib_height из двух
    стоек (снизу одной трубки к верху другой и наоборот), через rib_gap друг
    от друга, стопка крестов по центру высоты нижней трубки. Стойки не
    заходят выше вершины трубки и не задевают деталь.
    """
    from scipy.sparse.csgraph import minimum_spanning_tree
    from scipy.spatial import Delaunay

    out: list[Rib] = []
    parts = sorted({s.part for s in sups})
    for part in parts:
        S = [s for s in sups if s.part == part and not s.inner]
        if len(S) < 2:
            continue
        P = np.array([(s.x, s.y) for s in S])
        n = len(S)
        edges = set()
        if n >= 3:
            try:
                tri = Delaunay(P)
                for a, b, c in tri.simplices:
                    edges |= {tuple(sorted(e)) for e in ((a, b), (b, c), (a, c))}
            except Exception:
                edges = {(i, j) for i in range(n) for j in range(i + 1, n)}
        else:
            edges = {(0, 1)}
        from scipy.sparse import coo_matrix
        ii, jj, ww = [], [], []
        for a, b in edges:
            d = float(np.hypot(*(P[a] - P[b])))
            if d <= r.rib_max_len:
                ii.append(a); jj.append(b); ww.append(d)
        if not ii:
            continue
        T = minimum_spanning_tree(coo_matrix((ww, (ii, jj)), shape=(n, n))).tocoo()
        for a, b in zip(T.row, T.col):
            low = min(S[a].z_top, S[b].z_top)
            H, step = r.rib_height, r.rib_height + r.rib_gap
            n_t = int((low - r.rib_top_margin + r.rib_gap) // step)
            if n_t < 1:
                continue
            center = low / 2 + r.rib_center_shift
            z_first = center - (n_t * H + (n_t - 1) * r.rib_gap) / 2
            z_first = max(0.0, min(z_first, low - r.rib_top_margin - n_t * H - (n_t - 1) * r.rib_gap))
            for k in range(n_t):
                z0 = z_first + k * step
                for A, B in ((S[a], S[b]), (S[b], S[a])):
                    rib = Rib(part, A.x, A.y, z0, B.x, B.y, z0 + H)
                    if mesh is None or not _rib_hits(mesh, rib):
                        out.append(rib)
    return out


def _rib_hits(mesh, rib: Rib) -> bool:
    o = np.array([[rib.x0, rib.y0, rib.z0]])
    v = np.array([rib.x1 - rib.x0, rib.y1 - rib.y0, rib.z1 - rib.z0])
    L = float(np.linalg.norm(v))
    locs, _, _ = mesh.ray.intersects_location(o, (v / L)[None], multiple_hits=False)
    return len(locs) > 0 and np.linalg.norm(locs[0] - o[0]) < L + 0.2


def _rib_square(cx, cy, ux, uy, a):
    h = a / 2
    vx, vy = -uy, ux
    return np.array([[cx + h * (ux + vx), cy + h * (uy + vy)], [cx + h * (-ux + vx), cy + h * (-uy + vy)],
                     [cx + h * (-ux - vx), cy + h * (-uy - vy)], [cx + h * (ux - vx), cy + h * (uy - vy)],
                     [cx + h * (ux + vx), cy + h * (uy + vy)]], dtype=np.float32)


def _cut_base(q: np.ndarray, s: GenSupport, z: float, inset: float):
    """Часть контура трубки, которая на высоте z уже выше дна (отсечение прямой). None — ещё целиком в детали."""
    h = z - (s.z_base - s.drop + s.gx * (q[:, 0] - s.x) + s.gy * (q[:, 1] - s.y)) - inset * s.grad
    if h.min() >= 0:
        return q
    if h.max() <= 0:
        return None
    pts = []
    for k in range(len(q) - 1):
        a, b, ha, hb = q[k], q[k + 1], h[k], h[k + 1]
        if ha >= 0:
            pts.append(a)
        if (ha >= 0) != (hb >= 0):
            pts.append(a + (b - a) * (ha / (ha - hb)))
    if len(pts) < 3:
        return None
    pts = np.array(pts + pts[:1], dtype=np.float32)
    x, y = pts[:, 0] - s.x, pts[:, 1] - s.y
    area = 0.5 * abs(float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1])))
    return pts if area > 0.01 else None


def layer_rings(sups: list[GenSupport], n_layers: int, t: float, r: SupportRecipe = SupportRecipe(),
                ribs: list[Rib] | None = None):
    """Контуры трубок по слоям: {слой: {деталь: [кольца]}}, наружное и внутреннее,
    плюс сечения рёбер (квадратики) там, где ребро вне стенок трубок."""
    out: dict[int, dict[int, list]] = {}
    tube_r = {}
    for s in sups:
        tube_r[(s.part, round(s.x, 4), round(s.y, 4))] = s
    for rb in ribs or []:
        dx, dy = rb.x1 - rb.x0, rb.y1 - rb.y0
        L = math.hypot(dx, dy)
        ux, uy = dx / L, dy / L
        sa = tube_r.get((rb.part, round(rb.x0, 4), round(rb.y0, 4)))
        sb = tube_r.get((rb.part, round(rb.x1, 4), round(rb.y1, 4)))
        for li in range(int(rb.z0 / t), min(n_layers, int(rb.z1 / t) + 1)):
            z = (li + 0.5) * t
            f = (z - rb.z0) / (rb.z1 - rb.z0)
            if not 0 <= f <= 1:
                continue
            d_along = f * L
            ra = sa.outer_d(z, r) / 2 if sa else 0.2
            rb_ = sb.outer_d(z, r) / 2 if sb else 0.2
            h = r.rib_hide
            if d_along < ra + h or L - d_along < rb_ + h:
                continue  # квадратик заходит на стенку трубки — там и так металл (как у CAMbridge)
            cx, cy = rb.x0 + ux * d_along, rb.y0 + uy * d_along
            out.setdefault(li, {}).setdefault(rb.part, []).append(_rib_square(cx, cy, ux, uy, r.rib_size))
    for s in sups:
        last = min(n_layers - 1, int(s.z_top / t) - 1)
        low = s.z_base - s.drop - s.grad * r.d_bottom / 2
        first = max(0, int(low / t)) if s.inner else 0
        for li in range(first, last + 1):
            z = (li + 0.5) * t
            d = s.outer_d(z, r)
            shapes = [ring(s.x, s.y, d)]
            if d - 2 * r.wall > 0.05:
                shapes.append(ring(s.x, s.y, d - 2 * r.wall))
            if s.inner:
                shapes = [_cut_base(q, s, z, k * r.wall) for k, q in enumerate(shapes)]
            shapes = [q for q in shapes if q is not None]
            if shapes:
                out.setdefault(li, {}).setdefault(s.part, []).extend(shapes)
    return out


def _overhang_samples(mesh, r: SupportRecipe):
    """Точки нависающих граней (x, y, z, nz, грань), прореженные до шага sample."""
    nz = mesh.face_normals[:, 2]
    sel = np.where(nz < -math.cos(math.radians(r.overhang_deg)))[0]
    if len(sel) == 0:
        return np.zeros((0, 3)), sel
    # плотная выборка по площади, затем прореживание по сетке sample
    tri = mesh.triangles[sel]
    area = mesh.area_faces[sel]
    n_pts = np.maximum(1, np.ceil(area / (r.sample ** 2)).astype(int))
    idx = np.repeat(np.arange(len(sel)), n_pts)
    rng = np.random.default_rng(0)
    u, v = rng.random(len(idx)), rng.random(len(idx))
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    t = tri[idx]
    pts = t[:, 0] + u[:, None] * (t[:, 1] - t[:, 0]) + v[:, None] * (t[:, 2] - t[:, 0])
    key = np.floor(pts[:, :2] / r.sample).astype(np.int64)
    _, keep = np.unique(key[:, 0] * 1_000_003 + key[:, 1], return_index=True)
    return pts[keep], sel[idx[keep]]


def _generate_cover(mesh, part: int, r: SupportRecipe) -> list[GenSupport]:
    """Жадное покрытие: минимум опор так, чтобы каждая точка нависания была
    не дальше cover_radius от опоры. Кандидаты — сами точки нависания, которые
    видны снизу с платформы и не задевают деталь."""
    from scipy.spatial import cKDTree

    pts, faces = _overhang_samples(mesh, r)
    if len(pts) == 0:
        return []
    # кандидат годится, если луч снизу первым упирается именно в эту грань
    o = np.column_stack([pts[:, :2], np.full(len(pts), -1.0)])
    d = np.tile([0.0, 0.0, 1.0], (len(pts), 1))
    locs, ridx, tidx = mesh.ray.intersects_location(o, d, multiple_hits=False)
    first = np.full(len(pts), -1)
    zhit = np.zeros(len(pts))
    first[ridx] = tidx
    zhit[ridx] = locs[:, 2]
    nzs = mesh.face_normals[:, 2]
    ok = (first >= 0) & (np.abs(zhit - pts[:, 2]) < 0.05) & (zhit >= r.min_height)
    cand = np.where(ok)[0]
    cand = np.array([c for c in cand if _clear(mesh, pts[c, 0], pts[c, 1], zhit[c], nzs[first[c]], r)], dtype=int)
    if len(cand) == 0:
        return []
    if r.layout == "pack":
        return _pack(mesh, part, pts, zhit, cand, r)
    # спрос — все точки нависания, видимые снизу (остальные прикрыты самой деталью)
    demand = np.where(first >= 0)[0]
    tree = cKDTree(pts[demand, :2])
    covers = [set(tree.query_ball_point(pts[c, :2], r.cover_radius)) for c in cand]
    ctree = cKDTree(pts[cand, :2])
    blocked = np.zeros(len(cand), dtype=bool)

    def take(k):
        chosen.append(k)
        blocked[ctree.query_ball_point(pts[cand[k], :2], r.min_dist)] = True
    uncovered = set(range(len(demand)))
    chosen = []
    # самая низкая точка детали — обязательно
    low = cand[np.argmin(zhit[cand])]
    li = int(np.where(cand == low)[0][0])
    take(li)
    uncovered -= covers[li]
    gains = np.array([len(c) for c in covers], dtype=float)
    while uncovered:
        # ленивый пересчёт выгоды
        best, best_gain = -1, 0
        for k in np.argsort(-gains):
            if gains[k] <= best_gain:
                break
            if blocked[k]:
                gains[k] = 0
                continue
            g = len(covers[k] & uncovered)
            gains[k] = g
            if g > best_gain:
                best, best_gain = k, g
        if best < 0 or best_gain == 0:
            break
        take(best)
        uncovered -= covers[best]
    return [GenSupport(part, float(pts[cand[k], 0]), float(pts[cand[k], 1]), float(zhit[cand[k]])) for k in chosen]


def _pack(mesh, part, pts, zhit, cand, r: SupportRecipe) -> list[GenSupport]:
    """Плотная укладка: кандидаты по порядку от края зоны нависания внутрь,
    опора принимается, если до всех принятых не меньше min_dist. Так опоры
    ложатся рядами вдоль края, как у CAMbridge, и нигде не налезают друг на друга;
    любая годная точка нависания оказывается ближе min_dist к опоре."""
    from scipy.spatial import cKDTree
    from shapely import points as sh_points, distance as sh_distance

    region, _ = _overhang_region(mesh, r)
    P = pts[cand, :2]
    if region is None or region.is_empty:
        edge = np.zeros(len(cand))
    else:
        edge = sh_distance(region.boundary, sh_points(P))
    # самая низкая точка — первой, затем от края внутрь (шаг 0,2 мм), внутри ряда — по углу
    ang = np.arctan2(P[:, 1] - P[:, 1].mean(), P[:, 0] - P[:, 0].mean())
    key = np.floor(edge / 0.2) if r.pack_from == "edge" else -np.floor(edge / 0.2)
    order = np.lexsort((ang, key))
    if r.pack_from == "rim" and region is not None and not region.is_empty:
        # сначала ряд вдоль края нависания (как добавляет техник), по ходу края; потом остальное от середины
        from shapely import line_locate_point
        band = (edge >= r.rim_band[0]) & (edge <= r.rim_band[1])
        along = np.asarray(line_locate_point(region.boundary, sh_points(P)))
        rim = np.where(band)[0]
        rim = rim[np.lexsort((np.abs(edge[rim] - 0.25), along[rim]))]
        order = np.concatenate([rim, order[~band[order]]])
    low = int(np.argmin(zhit[cand]))
    order = np.concatenate([[low], order[order != low]])
    out: list[GenSupport] = hole_supports(mesh, part, r)
    grid: dict = {}
    md2 = r.min_dist ** 2

    def put(x, y):
        grid.setdefault((int(x // r.min_dist), int(y // r.min_dist)), []).append((x, y))

    for g in out:
        put(g.x, g.y)
    for k in order:
        x, y = P[k]
        gx, gy = int(x // r.min_dist), int(y // r.min_dist)
        ok = True
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for (qx, qy) in grid.get((gx + dx, gy + dy), ()):
                    if (qx - x) ** 2 + (qy - y) ** 2 < md2:
                        ok = False
                        break
                if not ok:
                    break
            if not ok:
                break
        if ok:
            out.append(GenSupport(part, float(x), float(y), float(zhit[cand[k]])))
            put(x, y)
    if r.edge_fill and region is not None and not region.is_empty and out:
        out = _edge_fill(out, part, region, P, zhit[cand], edge, r)
    return out


def _edge_fill(out, part, region, P, z, edge, r: SupportRecipe):
    """Добрать опоры у края нависания там, где после укладки край далеко от опор.

    Так делает техник: 7 из 9 опор, добавленных им 16.12, стоят в 0–0,3 мм от края.
    Край проходим точками через 0,2 мм; где ближайшая опора дальше edge_cover,
    ставим опору в полосе rim_band у края, если до соседей не меньше edge_min_dist."""
    from scipy.spatial import cKDTree
    pts = []
    for line in getattr(region.boundary, "geoms", [region.boundary]):
        n = max(2, int(line.length / 0.2))
        pts += [line.interpolate(i / n, normalized=True).coords[0] for i in range(n)]
    B = np.array(pts)
    band = np.where((edge >= r.rim_band[0]) & (edge <= r.rim_band[1]))[0]
    if not len(band) or not len(B):
        return out
    bt = cKDTree(P[band])
    S = np.array([(g.x, g.y) for g in out])
    for _ in range(3):                                   # пара проходов: новые опоры закрывают соседние участки
        d = cKDTree(S).query(B)[0]
        added = 0
        for bi in np.argsort(-d):
            if d[bi] <= r.edge_cover:
                break
            st = cKDTree(S)
            if st.query(B[bi])[0] <= r.edge_cover:
                continue
            for j in bt.query_ball_point(B[bi], 0.5):
                k = band[j]
                if st.query(P[k])[0] >= r.edge_min_dist:
                    out.append(GenSupport(part, float(P[k, 0]), float(P[k, 1]), float(z[k])))
                    S = np.vstack([S, P[k]])
                    added += 1
                    break
        if not added:
            break
    return out


def find_holes(mesh, r: SupportRecipe, cell: float = 0.05):
    """Сквозные отверстия в отпечатке детали (вид снизу) диаметром hole_min_d…hole_max_d.

    Возвращает список shapely Polygon — контуры отверстий.
    """
    import cv2
    from shapely.geometry import Polygon

    t = mesh.triangles[:, :, :2]
    lo = t.reshape(-1, 2).min(0) - 1
    hi = t.reshape(-1, 2).max(0) + 1
    w, h = (np.ceil((hi - lo) / cell).astype(int) + 1)
    img = np.zeros((h, w), np.uint8)
    pix = np.round((t - lo) / cell * 16).astype(np.int32)
    _fill_triangles(img, pix, 255, shift=4)
    cs, hier = cv2.findContours(img, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    out = []
    if hier is None:
        return out
    for c, hh in zip(cs, hier[0]):
        if hh[3] < 0 or len(c) < 8:
            continue
        d = 2 * math.sqrt(cv2.contourArea(c) * cell * cell / math.pi)
        if r.hole_min_d <= d <= r.hole_max_d:
            q = (c.reshape(-1, 2) + 0.5) * cell + lo
            poly = Polygon(q).buffer(0)
            if not poly.is_empty:
                out.append(poly)
    return out


def _point_ok(mesh, x: float, y: float, r: SupportRecipe):
    """Можно ли поставить опору в точку (x, y): возвращает высоту касания или None."""
    locs, _, tri = mesh.ray.intersects_location(np.array([[x, y, -1.0]]), np.array([[0.0, 0.0, 1.0]]),
                                                multiple_hits=False)
    if len(locs) == 0:
        return None
    nz = mesh.face_normals[tri[0], 2]
    z = float(locs[0, 2])
    if nz >= -math.cos(math.radians(r.overhang_deg)) or z < r.min_height:
        return None
    return z if _clear(mesh, x, y, z, nz, r) else None


def hole_supports(mesh, part: int, r: SupportRecipe) -> list[GenSupport]:
    """Венчик из 3–5 опор по краю каждого небольшого отверстия, чтобы оно
    напечаталось чётко. Опоры ровно по кругу; если точка не годится (над ней
    не нависание или трубка заденет деталь), она сдвигается от края до 0,3 мм."""
    out: list[GenSupport] = []
    for hole in find_holes(mesh, r):
        rim = hole.buffer(r.hole_edge, join_style=1).exterior
        n = int(min(max(round(rim.length / r.hole_step), r.hole_n[0]), r.hole_n[1]))
        c = np.array(hole.centroid.coords[0])
        best: list = []
        for phase in np.linspace(0, 1 / n, 4, endpoint=False):     # подобрать поворот венчика
            pts = []
            for k in range(n):
                px, py = rim.interpolate(((k / n + phase) % 1.0) * rim.length).coords[0]
                v = np.array([px, py]) - c
                v /= max(np.linalg.norm(v), 1e-9)
                for extra in (0.0, 0.1, 0.2, 0.3):
                    x, y = px + v[0] * extra, py + v[1] * extra
                    z = _point_ok(mesh, x, y, r)
                    if z is not None:
                        pts.append(GenSupport(part, float(x), float(y), z))
                        break
            if len(pts) > len(best):
                best = pts
            if len(best) == n:
                break
        # опоры одного венчика не должны слипаться основаниями
        keep: list[GenSupport] = []
        for g in best:
            if all(math.hypot(g.x - q.x, g.y - q.y) >= r.d_bottom + 0.1 for q in keep + out):
                keep.append(g)
        out += keep
    return out


def _fill_triangles(img, tri, value, shift: int = 0):
    """Закрасить треугольники по одному. cv2.fillPoly со списком многоугольников
    закрашивает по правилу «чёт-нечет», и там, где треугольники перекрываются
    (верх и низ детали в проекции), получались ложные дыры."""
    import cv2
    for t in tri:
        cv2.fillConvexPoly(img, t, value, lineType=cv2.LINE_8, shift=shift)


def fit_3d(mesh, x: float, y: float, z: float, r: SupportRecipe, part: int = 0) -> GenSupport | str:
    """Опора в точку (x, y) на поверхности детали на высоте ~z (щелчок техника в 3D).

    Возвращает опору или текст, почему нельзя. Если под точкой до платформы
    пусто — обычная опора; если внизу сама деталь — «внутренняя»: стоит на дне,
    низ срезан по его наклону и врастает в деталь.
    """
    up, down = np.array([[0.0, 0.0, 1.0]]), np.array([[0.0, 0.0, -1.0]])
    # 1) точка касания: луч вверх чуть снизу должен попасть в нависающую грань рядом с z
    none = "Здесь нет нависания: опора ставится под поверхность, которая смотрит вниз"
    locs, _, tri = mesh.ray.intersects_location(np.array([[x, y, z - 0.3]]), up, multiple_hits=True)
    facing = mesh.face_normals[tri, 2] < -math.cos(math.radians(r.overhang_deg)) if len(tri) else np.zeros(0, bool)
    near = np.where(facing & (np.abs(locs[:, 2] - z) <= 0.3))[0] if len(tri) else []
    if not len(near):
        return none
    k = near[np.argmin(np.abs(locs[near, 2] - z))]
    nz, z_top = mesh.face_normals[tri[k], 2], float(locs[k, 2])
    # 2) что под ней
    dn, _, dt = mesh.ray.intersects_location(np.array([[x, y, z_top - 0.02]]), down, multiple_hits=False)
    if not len(dn) or dn[0, 2] <= 0:
        if z_top < r.min_height:
            return "Слишком низко над платформой"
        return (GenSupport(part, x, y, z_top) if _clear(mesh, x, y, z_top, nz, r)
                else "Трубка заденет деталь ниже этого места")
    z_base = float(dn[0, 2])
    gap = z_top - z_base
    if gap < r.inner_min_h:
        return f"Слишком узко: просвет {gap:.2f} мм, нужно от {r.inner_min_h} мм"
    # 3) форма дна под трубкой: точки по её основанию, у каждой — высота дна и толщина стенки под ним
    rad = r.d_bottom / 2
    rr = np.repeat([rad * 0.5, rad], [6, 12])
    aa = np.concatenate([np.linspace(0, 2 * np.pi, 6, endpoint=False), np.linspace(0, 2 * np.pi, 12, endpoint=False)])
    dx, dy = np.append(rr * np.cos(aa), 0.0), np.append(rr * np.sin(aa), 0.0)
    o = np.column_stack([x + dx, y + dy, np.full(len(dx), z_top - 0.02)])
    hit, ri, ht = mesh.ray.intersects_location(o, np.repeat(down, len(o), 0), multiple_hits=True)
    hn = mesh.face_normals[ht, 2]
    A, F, thick = [], [], []
    for k in range(len(o)):
        m = ri == k
        zs, ns = hit[m, 2], hn[m]
        floor = zs[(ns > 0.1) & (np.abs(zs - z_base) < 1.2)]
        if not len(floor):
            continue
        f = floor[np.argmin(np.abs(floor - z_base))]
        under = zs[(ns < 0) & (zs < f)]
        A.append((dx[k], dy[k], 1.0)); F.append(f); thick.append(f - under.max() if len(under) else f)
    if len(F) < r.inner_floor * len(o):
        return "Опоре не на что встать: дно под ней слишком узкое"
    A, F, thick = np.array(A), np.array(F), np.array(thick)
    gx, gy, c = np.linalg.lstsq(A, F, rcond=None)[0]
    if math.degrees(math.atan(math.hypot(gx, gy))) > r.inner_max_tilt:
        return "Дно под опорой слишком крутое"
    # плоскость среза: под дном во всех точках, но не насквозь через тонкую стенку
    plane = A @ [gx, gy, 0.0] + z_base
    drop = r.inner_embed + max(0.0, float((plane - F).max()))
    drop = min(drop, float((plane - (F - thick)).min()) - 0.05)
    if drop < 0.02:
        return "Дно под опорой слишком тонкое или с уступом"
    # 4) боковые стенки: трубка не должна в них врезаться (пол и потолок не считаем)
    n = 12
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    side = np.column_stack([np.cos(ang), np.sin(ang), np.zeros(n)])
    hs = np.repeat(z_base + gap * np.array([0.3, 0.55, 0.8]), n)
    o = np.column_stack([np.full(len(hs), x), np.full(len(hs), y), hs])
    hit, ri, ht = mesh.ray.intersects_location(o, np.tile(side, (3, 1)), multiple_hits=False)
    if len(hit):
        dist = np.hypot(hit[:, 0] - x, hit[:, 1] - y)
        if np.any((dist < r.d_top / 2 + 0.05) & (np.abs(mesh.face_normals[ht, 2]) < 0.35)):
            return "Слишком близко к боковой стенке"
    return GenSupport(part, x, y, z_top, z_base, float(gx), float(gy), float(drop))
