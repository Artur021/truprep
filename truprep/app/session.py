"""Состояние открытой платформы в окне программы и правки техника.

Каждая деталь хранится в своих координатах (после ориентации, низ на 8 мм,
центр описанного прямоугольника в начале координат) вместе с опорами и рёбрами.
На платформе её положение — поворот вокруг Z и сдвиг (Placed). Так правки
опор и перестановка детали не мешают друг другу.

Все правки пишутся в журнал (edits.json рядом с WZA): что поставила
автоматика и что изменил техник. По журналу потом подстраиваются правила.
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import trimesh

from ..layout import LayoutRecipe, Placed, footprint, layout, orient, place_more
from ..pipeline import _slice_chunk
from ..slicer import PartSlices, Recipe, build_wza
from ..supports_gen import (GenSupport, Rib, SupportRecipe, _point_ok, generate, generate_ribs,
                            layer_rings, fit_3d)
from .. import __version__ as VERSION

FLAT_DEG = 15.0          # «плоские» места: грань смотрит вниз почти горизонтально
GAP_MM = 1.4             # «пробел»: нависание дальше этого от ближайшей опоры (у CAMbridge максимум ~1,36)


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 слой, 2 слоя, 5 слоёв."""
    a, b = n % 10, n % 100
    word = one if a == 1 and b != 11 else few if 2 <= a <= 4 and not 12 <= b <= 14 else many
    return f"{n} {word}"


@dataclass
class Part:
    id: int
    name: str
    source: str
    stl: trimesh.Trimesh                  # как в файле
    base: np.ndarray                      # STL → свои координаты (ориентация + наклон)
    mesh: trimesh.Trimesh                 # в своих координатах
    supports: list = field(default_factory=list)
    ribs: list = field(default_factory=list)
    fp: tuple | None = None
    place: Placed | None = None
    tilt: list = field(default_factory=lambda: [0.0, 0.0])   # поворот техником вокруг X, Y от авто-ориентации, °
    auto_supports: list = field(default_factory=list)       # что поставила автоматика
    auto_base: np.ndarray | None = None                     # авто-ориентация, для «Как было»
    ribs_dirty: bool = False                                 # рёбра пересчитать (после правки опор)
    demand: np.ndarray | None = None                         # точки нависания, видимые снизу (кэш)

    def to_platform(self, x, y):
        c, s = math.cos(self.place.angle), math.sin(self.place.angle)
        return c * x - s * y + self.place.dx, s * x + c * y + self.place.dy

    def to_local(self, X, Y):
        c, s = math.cos(self.place.angle), math.sin(self.place.angle)
        x, y = X - self.place.dx, Y - self.place.dy
        return c * x + s * y, -s * x + c * y


class BadFile(ValueError):
    """Файл не прочитался как STL: повреждён, пустой или ещё дописывается."""


def _load_stl(path):
    try:
        m = trimesh.load(str(path), force="mesh", file_type="stl")
    except Exception as ex:
        raise BadFile(type(ex).__name__) from None
    if not len(getattr(m, "faces", ())) or not np.isfinite(m.bounds).all():
        raise BadFile("пустая сетка")
    return m


def _prep(args):
    """В отдельном процессе: ориентация, поддержки, рёбра, отпечаток."""
    i, path, sup, lay = args
    stl = _load_stl(path)
    om, m = orient(stl, lay)
    s = generate(om, i, sup)
    rb = generate_ribs(s, om, sup)
    fp = footprint(om, s, rb, lay.cell, sup)
    return i, stl, om, m, s, rb, fp


class Session:
    def __init__(self, workers: int | None = None):
        self.lock = threading.RLock()
        self.recipe = Recipe()
        self.sup = SupportRecipe()
        self.lay = LayoutRecipe()
        self.workers = workers or os.cpu_count() or 1
        self.parts: list[Part] = []
        self.failed: list[str] = []
        self.log: list[dict] = []
        # rev растёт, когда фоновая работа изменила платформу: окно видит это и обновляет сцену
        self.status = {"busy": False, "adding": False, "rev": 0,
                       "stage": "", "progress": 0.0, "message": "", "error": ""}
        self.queue: list[list[Path]] = []      # что ещё добавить на платформу («В работу»)
        self.manual = False                    # техник двигал детали: сами их не перекладываем
        self.saved = False                     # после сохранения ничего не меняли
        self.last_output: str = ""
        self.undo_stack: list = []
        self.redo_stack: list = []

    # ------------------------------------------------------------ служебное
    def _set(self, **kw):
        self.status.update(kw)

    def _edit(self, action: str, part: Part | None = None, **data):
        e = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action}
        if part is not None:
            e["part"] = part.name
        e.update(data)
        self.log.append(e)
        self.saved = False

    def _run_bg(self, fn, *a):
        if self.status["busy"]:
            raise RuntimeError("Программа ещё считает предыдущее задание")
        self._set(busy=True, error="", progress=0.0)

        def run():
            try:
                fn(*a)
            except Exception as ex:          # показать в окне, а не упасть молча
                # наши собственные отказы — уже готовая фраза; у остальных полезно видеть и вид ошибки
                own = type(ex) in (ValueError, RuntimeError)
                self._set(error=str(ex) if own else f"{type(ex).__name__}: {ex}", message="Ошибка")
                traceback.print_exc()
            finally:
                self._set(busy=False, adding=False)
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------ загрузка
    def clear(self) -> dict:
        """Новая платформа: убрать все детали, правки и журнал."""
        with self.lock:
            if self.status["busy"]:
                return {"ok": False, "message": "Программа ещё считает — подождите"}
            self._reset()
            self._set(stage="", progress=0.0, message="", error="")
            return {"ok": True}

    def _reset(self):
        self.parts, self.failed, self.log = [], [], []
        self.undo_stack, self.redo_stack = [], []
        self.manual, self.saved, self.last_output = False, False, ""

    def load(self, files: list[str]):
        """Новая платформа из этих файлов."""
        self._run_bg(self._load, [Path(f) for f in files])

    def _load(self, files: list[Path]):
        with self.lock:
            self._reset()
        self._add(files)

    def add(self, files: list[str]):
        """«В работу»: добавить детали к тем, что уже на платформе. Пока одни считаются,
        можно добавлять следующие (из другой папки) — они встанут в очередь."""
        with self.lock:
            self.queue.append([Path(f) for f in files])
            if self.status["adding"]:
                return
            try:
                self._run_bg(self._add_queue)
            except RuntimeError:
                self.queue.clear()
                raise
            self._set(adding=True)

    def _add_queue(self):
        bad: list[str] = []
        while True:
            with self.lock:
                if not self.queue:
                    self._set(adding=False, error="; ".join(bad))
                    return
                files = self.queue.pop(0)
            try:
                self._add(files)
            except ValueError as ex:
                bad.append(str(ex))

    def _unique(self, stem: str) -> str:
        """Имя детали на платформе. В папках разных дней лежат файлы с одинаковыми именами."""
        names = {p.name for p in self.parts}
        name, k = stem, 2
        while name in names:
            name, k = f"{stem} ({k})", k + 1
        return name

    @staticmethod
    def _number(p: Part, k: int):
        p.id = k
        p.supports = [g.moved(k, g.x, g.y) for g in p.supports]
        p.ribs = [Rib(k, r.x0, r.y0, r.z0, r.x1, r.y1, r.z1) for r in p.ribs]
        if p.place:
            p.place = Placed(k, p.place.angle, p.place.dx, p.place.dy)

    def _add(self, files: list[Path]):
        t0 = time.time()
        self._set(stage="Ориентация и поддержки", message=f"деталей: {len(files)}", progress=0.05)
        parts, bad = [], []
        with ProcessPoolExecutor(max_workers=min(self.workers, max(1, len(files)))) as ex:
            jobs = [ex.submit(_prep, (0, f, self.sup, self.lay)) for f in files]
            for k, (f, job) in enumerate(zip(files, jobs)):
                try:
                    _, stl, om, m, s, rb, fp = job.result()
                except Exception as err:         # один битый файл не должен мешать остальным
                    traceback.print_exc()
                    bad.append(f"{f.name} не читается как STL: файл повреждён или ещё не дописан. Выгрузите его заново"
                               if isinstance(err, BadFile) else f"{f.name}: не удалось рассчитать ({type(err).__name__})")
                    continue
                # сетка, прошедшая через другой процесс, тянет за собой кэш поиска лучей,
                # который после распаковки отвечает неверно (опоры «не ставятся»); пересобираем
                om = trimesh.Trimesh(vertices=np.array(om.vertices), faces=np.array(om.faces), process=False)
                stl = trimesh.Trimesh(vertices=np.array(stl.vertices), faces=np.array(stl.faces), process=False)
                p = Part(0, f.stem, str(f), stl, m, om, s, rb, fp)
                p.auto_supports = [(g.x, g.y) for g in s]
                p.auto_base = m.copy()
                parts.append(p)
                self._set(progress=0.05 + 0.7 * (k + 1) / len(files), message=f"{k + 1} из {len(files)}")
        if parts:
            self._set(stage="Раскладка", progress=0.8, message="")
            with self.lock:
                first = len(self.parts)
                for p in parts:
                    p.name = self._unique(p.name)
                    self._number(p, len(self.parts))
                    self.parts.append(p)
                self._edit("add_files", files=[p.source for p in parts])
                if first:
                    self._layout_new(first)
                else:
                    self._layout()
                self.status["rev"] += 1
        out = [p.name for p in parts if p.name in self.failed]
        self._set(stage="Готово", progress=1.0,
                  message=f"На платформу: {plural(len(parts), 'деталь', 'детали', 'деталей')}, "
                          f"{plural(sum(len(p.supports) for p in parts), 'опора', 'опоры', 'опор')}, "
                          f"{time.time() - t0:.0f} с" + (f". Не поместились: {', '.join(out)}" if out else ""))
        if bad:
            raise ValueError("; ".join(bad))

    def _layout_new(self, first: int):
        """Место для деталей с номера first: сначала в свободное место, не трогая остальных.
        Если не влезли, а техник сам ничего не двигал, — переложить всю платформу."""
        new = self.parts[first:]
        lr = place_more([p.fp for p in new], [(p.fp, p.place) for p in self.parts[:first] if p.place],
                        self.lay, workers=self.workers)
        if lr.failed and not self.manual:
            full = layout([p.fp for p in self.parts], self.lay, workers=self.workers)
            if len(full.failed) < len(self.failed) + len(lr.failed):
                self._apply_layout(full)
                return
        for pl in lr.placed:
            new[pl.index].place = Placed(new[pl.index].id, pl.angle, pl.dx, pl.dy)
        self._park([new[i] for i in lr.failed])
        self._edit("auto_layout", strategy=lr.strategy, failed=self.failed)

    def _park(self, parts: list[Part]):
        """Не поместившиеся — рядом с платформой, целиком за краем, чтобы техник видел и решал."""
        x = self.lay.plate_d / 2 + 5
        for q in self.parts:                     # правее тех, что уже стоят за краем
            if q.place and q.name in self.failed:
                x = max(x, q.place.dx + (q.mesh.bounds[1, 0] - q.mesh.bounds[0, 0]) / 2 + 5)
        for p in parts:
            w = p.mesh.bounds[1, 0] - p.mesh.bounds[0, 0]
            p.place = Placed(p.id, 0.0, x + w / 2, 0.0)
            x += w + 5
            self.failed.append(p.name)

    def _layout(self):
        with self.lock:
            self._apply_layout(layout([p.fp for p in self.parts], self.lay, workers=self.workers))

    def _apply_layout(self, lr):
        for p in self.parts:
            p.place = None
        for pl in lr.placed:
            self.parts[pl.index].place = pl
        self.failed = []
        self._park([self.parts[i] for i in lr.failed])
        self.manual = False
        # отмена старой правки опор не должна возвращать деталь на прежнее место
        for snap in self.undo_stack + self.redo_stack:
            snap["state"]["place"] = self.parts[snap["pid"]].place
        self._edit("auto_layout", strategy=lr.strategy, failed=self.failed)

    def auto_layout(self):
        self._run_bg(self._auto_layout_bg)

    def _auto_layout_bg(self):
        self._set(stage="Раскладка", progress=0.3, message="")
        self._layout()
        self.status["rev"] += 1
        self._set(stage="Готово", progress=1.0, message="Детали разложены заново")

    # ------------------------------------------------------------ сцена
    def scene(self) -> dict:
        with self.lock:
            return {
                "version": VERSION,
                "plate": {"d": self.lay.plate_d, "margin": self.lay.margin, "lift": self.lay.lift},
                "tube": {"d_bottom": self.sup.d_bottom, "d_top": self.sup.d_top},
                "parts": [self._part_json(p) for p in self.parts],
                "failed": self.failed,
                "edits": len([e for e in self.log if e["action"] not in ("add_files", "auto_layout")]),
                "saved": self.saved,
                "can_undo": bool(self.undo_stack), "can_redo": bool(self.redo_stack),
                "problems": self.check(),
                "output": self.last_output,
            }

    def _part_json(self, p: Part) -> dict:
        b = p.mesh.bounds
        return {
            "id": p.id, "name": p.name, "source": p.source, "folder": Path(p.source).parent.name, "faces": int(len(p.mesh.faces)),
            "angle": math.degrees(p.place.angle) if p.place else 0.0,
            "dx": p.place.dx if p.place else 0.0, "dy": p.place.dy if p.place else 0.0,
            "tilt": p.tilt, "bounds": b.round(3).tolist(),
            "edited": sorted(map(tuple, np.round(p.auto_supports, 4).tolist())) !=
                      sorted((round(g.x, 4), round(g.y, 4)) for g in p.supports),
            "supports": [[round(g.x, 4), round(g.y, 4), round(g.z_top, 4), round(g.z_base, 4),
                          # до какой высоты рисовать трубку: у «внутренней» низ уходит в наклонное дно
                          round(g.z_base - min(0.6, g.grad * self.sup.d_bottom / 2), 4) if g.inner else 0] for g in p.supports],
            "ribs": [[round(v, 4) for v in (r.x0, r.y0, r.z0, r.x1, r.y1, r.z1)] for r in p.ribs],
        }

    def mesh_bytes(self, pid: int) -> bytes:
        """Сетка детали для окна: uint32 число граней, float32 n×9 координат, uint8 n класс грани
        (0 — обычная, 1 — нужна опора, 2 — плоское место снизу)."""
        with self.lock:
            p = self.parts[pid]
            tri = p.mesh.triangles.astype(np.float32).reshape(-1)
            nz = p.mesh.face_normals[:, 2]
            cls = np.zeros(len(nz), np.uint8)
            cls[nz < -math.cos(math.radians(self.sup.overhang_deg))] = 1
            cls[nz < -math.cos(math.radians(FLAT_DEG))] = 2
            n = np.array([len(nz)], np.uint32)
            pad = (-(4 + tri.nbytes + cls.nbytes)) % 4
            return n.tobytes() + tri.tobytes() + cls.tobytes() + b"\0" * pad

    # ------------------------------------------------------------ правки
    def _part(self, pid) -> Part:
        return self.parts[int(pid)]

    def _refresh_fp(self, p: Part):
        p.fp = footprint(p.mesh, p.supports, p.ribs, self.lay.cell, self.sup)

    def _rebuild_ribs(self, p: Part):
        ss = [g.moved(p.id, g.x, g.y) for g in p.supports]
        p.supports = ss
        p.ribs = generate_ribs(ss, p.mesh, self.sup)
        p.ribs_dirty = False

    def _supports_changed(self, p: Part, ribs_now: bool):
        if ribs_now:
            self._rebuild_ribs(p)
        else:
            p.ribs_dirty = True          # рёбра — при выходе из режима опор
        self._refresh_fp(p)

    def finish_supports(self, pid=None) -> dict:
        """Пересчитать рёбра у деталей, где правили опоры."""
        with self.lock:
            for p in self.parts:
                if p.ribs_dirty and (pid is None or p.id == int(pid)):
                    self._rebuild_ribs(p)
                    self._refresh_fp(p)
            return {"ok": True}

    # --- отмена
    _STATE = ("base", "mesh", "supports", "ribs", "fp", "place", "tilt", "auto_supports", "ribs_dirty", "demand")

    def _snap(self, p: Part) -> dict:
        d = {k: getattr(p, k) for k in self._STATE}
        d["supports"], d["ribs"], d["tilt"] = list(p.supports), list(p.ribs), list(p.tilt)
        return {"pid": p.id, "state": d, "log": len(self.log)}

    def _push_undo(self, p: Part):
        self.undo_stack.append(self._snap(p))
        del self.undo_stack[:-200]
        self.redo_stack.clear()

    def _restore(self, src: list, dst: list, label: str) -> dict:
        with self.lock:
            if not src:
                return {"ok": False, "message": "Нечего " + ("отменять" if label == "undo" else "повторять")}
            snap = src.pop()
            p = self._part(snap["pid"])
            dst.append(self._snap(p))
            mesh_changed = p.mesh is not snap["state"]["mesh"]
            for k, v in snap["state"].items():
                setattr(p, k, v)
            self._edit(label, p)
            return {"ok": True, "part": self._part_json(p), "mesh_changed": [p.id] if mesh_changed else []}

    def undo(self) -> dict:
        return self._restore(self.undo_stack, self.redo_stack, "undo")

    def redo(self) -> dict:
        return self._restore(self.redo_stack, self.undo_stack, "redo")

    # --- опоры
    def _spot(self, p: Part, x: float, y: float, ignore: int | None = None, search: float = 0.3, z=None):
        """Годная опора рядом с (x, y) в координатах детали (GenSupport) или текст причины, почему нельзя.

        z — высота точки, куда щёлкнул техник (в 3D-виде). Без z опора ищется снизу, как у автоматики;
        с z можно поставить опору и туда, где снизу её закрывает сама деталь («внутренняя» опора)."""
        cands = [(x, y)]
        for rr in (0.1, 0.2, 0.3):
            if rr > search + 1e-9:
                break
            cands += [(x + rr * math.cos(a), y + rr * math.sin(a)) for a in np.linspace(0, 2 * math.pi, 12, endpoint=False)]
        reason = None                                  # причина для самой точки щелчка, а не для соседних
        for cx, cy in cands:
            if z is None:
                zt = _point_ok(p.mesh, cx, cy, self.sup)
                g = (GenSupport(p.id, cx, cy, zt) if zt is not None
                     else "Сюда опору поставить нельзя: здесь нет нависания или трубка заденет деталь")
            else:
                g = fit_3d(p.mesh, cx, cy, float(z), self.sup, p.id)
            if not isinstance(g, str):
                near = min((math.hypot(q.x - cx, q.y - cy) for k, q in enumerate(p.supports)
                            if k != ignore and abs(q.z_top - g.z_top) < 1.0), default=9)
                if near >= self.sup.d_bottom + 0.05:
                    return g
                g = f"Слишком близко к соседней опоре ({near:.2f} мм)"
            reason = reason or g
        return reason

    def probe(self, pid, X, Y, ignore=None, z=None) -> dict:
        """Можно ли поставить опору (для зелёного/красного под курсором). Точку не ищет рядом."""
        with self.lock:
            p = self._part(pid)
            x, y = p.to_local(float(X), float(Y))
            r = self._spot(p, x, y, None if ignore is None else int(ignore), search=0.0, z=z)
            if isinstance(r, str):
                return {"ok": False, "message": r}
            return {"ok": True, "z": r.z_top, "z_base": r.z_base}

    def add_support(self, pid, X, Y, ribs_now: bool = True, z=None) -> dict:
        with self.lock:
            p = self._part(pid)
            r = self._spot(p, *p.to_local(float(X), float(Y)), z=z)
            if isinstance(r, str):
                return {"ok": False, "message": r}
            self._push_undo(p)
            x, y, z, zb = r.x, r.y, r.z_top, r.z_base
            p.supports.append(r)
            self._supports_changed(p, ribs_now)
            self._edit("add_support", p, x=round(x, 3), y=round(y, 3), z=round(z, 3), z_base=round(zb, 3),
                       auto_nearest=round(self._nearest_auto(p, x, y), 3))
            return {"ok": True, "part": self._part_json(p)}

    def _nearest_auto(self, p, x, y):
        return min((math.hypot(ax - x, ay - y) for ax, ay in p.auto_supports), default=-1)

    def remove_support(self, pid, idx, ribs_now: bool = True) -> dict:
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            g = p.supports.pop(int(idx))
            self._supports_changed(p, ribs_now)
            self._edit("remove_support", p, x=round(g.x, 3), y=round(g.y, 3), z=round(g.z_top, 3), z_base=round(g.z_base, 3),
                       was_auto=self._nearest_auto(p, g.x, g.y) < 1e-3)
            return {"ok": True, "part": self._part_json(p)}

    def move_support(self, pid, idx, X, Y, ribs_now: bool = True, z=None) -> dict:
        with self.lock:
            p = self._part(pid)
            idx = int(idx)
            r = self._spot(p, *p.to_local(float(X), float(Y)), ignore=idx, search=0.1, z=z)
            if isinstance(r, str):
                return {"ok": False, "message": r}
            self._push_undo(p)
            old = p.supports[idx]
            x, y, z, zb = r.x, r.y, r.z_top, r.z_base
            p.supports[idx] = r
            self._supports_changed(p, ribs_now)
            self._edit("move_support", p, frm=[round(old.x, 3), round(old.y, 3), round(old.z_top, 3)],
                       to=[round(x, 3), round(y, 3), round(z, 3)], z_base=round(zb, 3),
                       dist=round(math.hypot(x - old.x, y - old.y), 3),
                       was_auto=self._nearest_auto(p, old.x, old.y) < 1e-3)
            return {"ok": True, "part": self._part_json(p)}

    def gaps(self, pid) -> dict:
        """Места нависания дальше cover_radius от опор (в координатах детали) и число пятен."""
        from scipy import ndimage
        from scipy.spatial import cKDTree
        from ..supports_gen import _overhang_samples
        with self.lock:
            p = self._part(pid)
            if p.demand is None:
                pts, _ = _overhang_samples(p.mesh, self.sup)
                if len(pts):
                    o = np.column_stack([pts[:, :2], np.full(len(pts), -1.0)])
                    d = np.tile([0.0, 0.0, 1.0], (len(pts), 1))
                    locs, ridx, _ = p.mesh.ray.intersects_location(o, d, multiple_hits=False)
                    vis = np.zeros(len(pts), bool)
                    vis[ridx[np.abs(locs[:, 2] - pts[ridx, 2]) < 0.05]] = True
                    pts = pts[vis & (pts[:, 2] >= self.sup.min_height)]
                p.demand = pts
            pts = p.demand
            if not len(pts):
                return {"ok": True, "points": [], "spots": 0}
            if p.supports:
                dist = cKDTree(np.array([(g.x, g.y) for g in p.supports])).query(pts[:, :2])[0]
            else:
                dist = np.full(len(pts), 99.0)
            far = pts[dist > GAP_MM]
            spots = 0
            if len(far):
                c = 0.3
                ij = np.floor((far[:, :2] - far[:, :2].min(0)) / c).astype(int)
                grid = np.zeros(ij.max(0) + 1, bool)
                grid[ij[:, 0], ij[:, 1]] = True
                lab, n = ndimage.label(grid, structure=np.ones((3, 3)))
                sizes = ndimage.sum(grid, lab, range(1, n + 1))
                spots = int((np.asarray(sizes) >= 2).sum())   # одиночные точки — шум
            return {"ok": True, "points": np.round(far, 3).tolist(), "spots": spots}

    # --- деталь целиком
    def move(self, pid, dx, dy) -> dict:
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            old = (p.place.dx, p.place.dy)
            p.place = Placed(p.id, p.place.angle, float(dx), float(dy))
            self.failed = [f for f in self.failed if f != p.name]
            self.manual = True
            self._edit("move", p, frm=[round(v, 3) for v in old], to=[round(float(dx), 3), round(float(dy), 3)])
            return {"ok": True, "part": self._part_json(p), "problems": self.check()}

    def rotate(self, pid, deg=None, absolute=None) -> dict:
        """Поворот вокруг Z на платформе: на deg градусов или до absolute градусов. Опоры не меняются."""
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            a = math.radians(float(absolute)) if absolute is not None else p.place.angle + math.radians(float(deg))
            old = math.degrees(p.place.angle)
            p.place = Placed(p.id, a, p.place.dx, p.place.dy)
            self.manual = True
            self._edit("rotate", p, frm=round(old, 2), to=round(math.degrees(a), 2))
            return {"ok": True, "part": self._part_json(p), "problems": self.check()}

    def _apply_base(self, p: Part, m: np.ndarray, action: str, **log):
        """Новая ориентация детали: центр в начале координат, низ на 8 мм, опоры заново."""
        v = trimesh.transform_points(p.stl.vertices, m)
        lo, hi = v.min(0), v.max(0)
        sh = np.eye(4)
        sh[:3, 3] = [-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, self.lay.lift - lo[2]]
        p.base = sh @ m
        p.mesh = trimesh.Trimesh(vertices=trimesh.transform_points(p.stl.vertices, p.base),
                                 faces=np.array(p.stl.faces), process=False)
        p.supports = generate(p.mesh, p.id, self.sup)
        p.ribs = generate_ribs(p.supports, p.mesh, self.sup)
        p.ribs_dirty = False
        p.auto_supports = [(g.x, g.y) for g in p.supports]
        p.demand = None
        self._refresh_fp(p)
        self._edit(action, p, **log)
        return {"ok": True, "part": self._part_json(p), "problems": self.check(), "mesh_changed": [p.id]}

    def orient(self, pid, axis: str, deg: float) -> dict:
        """Повернуть деталь вокруг её центра на deg° вокруг оси X или Y (в координатах детали)
        и пересчитать опоры. Вокруг Z — это rotate(): опоры не меняются."""
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            c = p.mesh.bounds.mean(0)
            ax = {"x": [1, 0, 0], "y": [0, 1, 0]}[axis]
            R = trimesh.transformations.rotation_matrix(math.radians(float(deg)), ax, c)
            i = 0 if axis == "x" else 1
            p.tilt = list(p.tilt)
            p.tilt[i] = round((p.tilt[i] + float(deg)) % 360, 3)
            return self._apply_base(p, R @ p.base, "orient", axis=axis, deg=float(deg))

    def orient_reset(self, pid) -> dict:
        """«Как было»: автоматическая ориентация."""
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            p.tilt = [0.0, 0.0]
            return self._apply_base(p, p.auto_base.copy(), "orient_reset")

    def tilt(self, pid, axis, deg) -> dict:      # совместимость со старой кнопкой
        return self.orient(pid, axis, deg)

    def regenerate(self, pid) -> dict:
        with self.lock:
            p = self._part(pid)
            self._push_undo(p)
            p.supports = generate(p.mesh, p.id, self.sup)
            p.ribs = generate_ribs(p.supports, p.mesh, self.sup)
            p.ribs_dirty = False
            p.auto_supports = [(g.x, g.y) for g in p.supports]
            self._refresh_fp(p)
            self._edit("regenerate_supports", p)
            return {"ok": True, "part": self._part_json(p)}

    def remove_part(self, pid) -> dict:
        with self.lock:
            p = self.parts.pop(int(pid))
            self.failed = [f for f in self.failed if f != p.name]
            for k, q in enumerate(self.parts):
                self._number(q, k)
            self.undo_stack, self.redo_stack = [], []    # номера деталей сдвинулись
            self._edit("remove_part", p)
            return {"ok": True}

    # ------------------------------------------------------------ проверка
    def check(self) -> list[dict]:
        """Пересечения деталей (с зазором) и выход за рабочую зону — по растрам отпечатков."""
        import cv2
        cell = self.lay.cell
        R = self.lay.plate_d / 2 - self.lay.margin
        # та же сетка, что в раскладке (иначе сдвиг на полклетки даёт ложные «пересечения»)
        n_l = int(math.ceil(2 * R / cell)) + 3
        pad = 60
        org = -n_l * cell / 2 - pad * cell
        n = n_l + 2 * pad
        grow = max(1, int(math.ceil(self.lay.spacing / cell)))
        kern = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * grow + 1, 2 * grow + 1))
        from ..layout import _rotate_mask
        masks = []
        out = []
        yy, xx = np.mgrid[0:n, 0:n]
        outside_zone = (np.hypot(org + (xx + 0.5) * cell, org + (yy + 0.5) * cell) > R).astype(np.uint8)

        def shapes(mask) -> list:
            """Контуры области на растре → многоугольники в мм на платформе (для красной подсветки)."""
            cs, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            res = []
            for c in cs:
                c = c.reshape(-1, 2)
                if len(c) < 3:                      # тонкая полоска — раздуть до квадратика
                    x, y = c.mean(0)
                    c = np.array([[x - .5, y - .5], [x + .5, y - .5], [x + .5, y + .5], [x - .5, y + .5]])
                res.append(np.round(org + (c + 0.5) * cell, 3).tolist())
            return res
        for p in self.parts:
            if not p.place or not p.fp:
                continue
            img, x0, y0 = p.fp
            m, mx0, my0 = _rotate_mask(img, x0, y0, p.place.angle, cell)
            u = int(round((mx0 + p.place.dx - org) / cell))
            v = int(round((my0 + p.place.dy - org) / cell))
            # радиусы по самой детали, без обрезки по растру платформы
            vv, uu = np.nonzero(m)
            rr = np.hypot(org + (u + uu + 0.5) * cell, org + (v + vv + 0.5) * cell) if len(uu) else np.zeros(1)
            if rr.min() > R:
                out.append({"kind": "outside", "parts": [p.id], "text": f"{p.name}: не на платформе"})
                continue
            canvas = np.zeros((n, n), np.uint8)
            h, w = m.shape
            u0, v0, u1, v1 = max(u, 0), max(v, 0), min(u + w, n), min(v + h, n)
            if u1 > u0 and v1 > v0:
                canvas[v0:v1, u0:u1] = m[v0 - v:v1 - v, u0 - u:u1 - u]
            if rr.max() > R + cell:
                out.append({"kind": "outside", "parts": [p.id],
                            "text": f"{p.name}: выходит за рабочую зону на " + f"{rr.max() - R:.1f} мм".replace(".", ","),
                            "shapes": shapes(canvas & outside_zone)})
            masks.append((p, canvas))
        for a in range(len(masks)):
            da = cv2.dilate(masks[a][1], kern)
            for b in range(a + 1, len(masks)):
                if np.any(da & masks[b][1]):
                    pa, pb = masks[a][0], masks[b][0]
                    db = cv2.dilate(masks[b][1], kern)
                    real = bool(np.any(masks[a][1] & masks[b][1]))
                    out.append({"kind": "overlap", "parts": [pa.id, pb.id],
                                "text": f"{pa.name} и {pb.name}: " + ("пересекаются" if real else f"ближе {str(self.lay.spacing).replace('.', ',')} мм"),
                                "shapes": shapes(da & db)})
        return out

    # ------------------------------------------------------------ сохранение
    def build(self, out_dir: str, overwrite: bool = False) -> dict:
        out = Path(out_dir.strip().strip('"'))
        # пустое или неполное имя записало бы файлы туда, откуда запущена программа
        if not out_dir.strip() or not out.is_absolute():
            return {"ok": False, "message": "Укажите папку для WZA полностью, вместе с диском"}
        # повторно сохранить эту же платформу можно без вопросов, чужую печать — только с согласия
        if (out / "Slices.WZA").exists() and str(out) != self.last_output and not overwrite:
            return {"ok": False, "exists": True, "message": "В этой папке уже есть сохранённая печать"}
        self._run_bg(self._build_checked, out)
        return {"ok": True}

    def _build_checked(self, out: Path):
        try:
            self._build(out)
        except OSError as ex:
            raise RuntimeError(f"Не получилось записать в папку {out}: {ex.strerror or ex}. "
                               "Проверьте место на диске или выберите другую папку") from ex

    def unsaved(self) -> str:
        """Что пропадёт, если закрыть программу сейчас ('' — ничего)."""
        if self.status["busy"]:
            return "Программа ещё считает. Если закрыть её сейчас, результат не сохранится."
        if self.parts and not self.saved:
            return "Платформа не сохранена. Если закрыть программу, детали и правки опор пропадут."
        return ""

    def _build(self, out_dir: Path):
        t0 = time.time()
        self.finish_supports()
        with self.lock:
            probs = self.check()
            parts = [p for p in self.parts if p.place]
            meshes, sups, ribs = [], [], []
            for k, p in enumerate(parts):
                M = p.place.matrix()
                m = p.mesh.copy()
                m.apply_transform(M)
                meshes.append(m)
                for g in p.supports:
                    sups.append(g.moved(k, *p.to_platform(g.x, g.y), p.place.angle))
                for r in p.ribs:
                    a, b = p.to_platform(r.x0, r.y0), p.to_platform(r.x1, r.y1)
                    ribs.append(Rib(k, a[0], a[1], r.z0, b[0], b[1], r.z1))
            names = [p.name for p in parts]
            sources = [p.source for p in parts]
            log = list(self.log)
            auto = {p.name: p.auto_supports for p in parts}
        if probs:
            raise RuntimeError("Не сохраняю: " + "; ".join(pr["text"] for pr in probs)
                               + ". Разведите детали или уберите лишние (не поместившуюся деталь "
                                 "можно рассчитать отдельной платформой)")
        out_dir.mkdir(parents=True, exist_ok=True)
        t = self.recipe.thickness
        n = int(math.ceil(max(m.bounds[1, 2] for m in meshes) / t))
        self._set(stage="Нарезка", progress=0.05, message=plural(n, "слой", "слоя", "слоёв"))
        chunk = 100
        tasks = [(k, l0) for k in range(len(meshes)) for l0 in range(0, n, chunk)]
        secs = [[None] * n for _ in meshes]
        with ProcessPoolExecutor(max_workers=self.workers) as ex:
            for j, ((k, l0), r) in enumerate(zip(tasks, ex.map(
                    _slice_chunk, [(meshes[k], l0, min(n, l0 + chunk), t) for k, l0 in tasks]))):
                secs[k][l0:l0 + len(r)] = r
                self._set(progress=0.05 + 0.45 * (j + 1) / len(tasks))
        self._set(stage="Сборка WZA", progress=0.55, message="штриховка и контуры по слоям")
        rings = layer_rings(sups, n, t, self.sup, ribs=ribs)
        w = build_wza([PartSlices(k, names[k], secs[k]) for k in range(len(meshes))], n, self.recipe,
                      supports=rings, workers=self.workers, job_name=out_dir.name,
                      comment=f"Generated by truprep {VERSION}")
        self._set(stage="Запись", progress=0.95, message="")
        # сначала во временный файл: если программу закроют посреди записи, не останется обрубка с именем WZA
        tmp = out_dir / "Slices.tmp"
        try:
            w.write(str(tmp))
            os.replace(tmp, out_dir / "Slices.WZA")
        finally:
            tmp.unlink(missing_ok=True)
        root = ET.Element("Items", version="1.0")
        for m, src in zip(meshes, sources):
            it = ET.SubElement(root, "Item", InputFileName=src)
            c = (m.bounds[0] + m.bounds[1]) / 2
            ET.SubElement(it, "Position", X=f"{c[0]:.7g}", Y=f"{c[1]:.7g}", Z=f"{c[2]:.7g}")
        ET.ElementTree(root).write(out_dir / "Placement.xml", encoding="utf-8", xml_declaration=True)
        with open(out_dir / "edits.json", "w", encoding="utf-8") as f:
            json.dump({"version": VERSION, "edits": log, "auto_supports": auto,
                       "final_supports": {names[k]: [[g.x, g.y, g.z_top, g.z_base] for g in sups if g.part == k]
                                          for k in range(len(names))}},
                      f, ensure_ascii=False, indent=1)
        (out_dir / "Version.txt").write_text(f"truprep {VERSION}\n", encoding="utf-8")
        with self.lock:
            self.last_output = str(out_dir)
            self.saved = len(self.log) == len(log)        # пока считали, техник мог что-то поправить
            self.status["rev"] += 1
        self._set(stage="Готово", progress=1.0,
                  message=f"Сохранено за {time.time() - t0:.0f} с, {plural(n, 'слой', 'слоя', 'слоёв')}")
