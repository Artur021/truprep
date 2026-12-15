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

from ..layout import LayoutRecipe, Placed, footprint, layout, orient
from ..pipeline import _slice_chunk
from ..slicer import PartSlices, Recipe, build_wza
from ..supports_gen import (GenSupport, Rib, SupportRecipe, _point_ok, generate, generate_ribs,
                            layer_rings)
from .. import __version__ as VERSION

FLAT_DEG = 15.0          # «плоские» места: грань смотрит вниз почти горизонтально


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
    tilt: list = field(default_factory=lambda: [0.0, 0.0])   # наклон техником вокруг X, Y, °
    auto_supports: list = field(default_factory=list)       # что поставила автоматика

    def to_platform(self, x, y):
        c, s = math.cos(self.place.angle), math.sin(self.place.angle)
        return c * x - s * y + self.place.dx, s * x + c * y + self.place.dy

    def to_local(self, X, Y):
        c, s = math.cos(self.place.angle), math.sin(self.place.angle)
        x, y = X - self.place.dx, Y - self.place.dy
        return c * x + s * y, -s * x + c * y


def _prep(args):
    """В отдельном процессе: ориентация, поддержки, рёбра, отпечаток."""
    i, path, sup, lay = args
    stl = trimesh.load(str(path), force="mesh")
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
        self.status = {"busy": False, "stage": "", "progress": 0.0, "message": "", "error": ""}
        self.last_output: str = ""

    # ------------------------------------------------------------ служебное
    def _set(self, **kw):
        self.status.update(kw)

    def _edit(self, action: str, part: Part | None = None, **data):
        e = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action}
        if part is not None:
            e["part"] = part.name
        e.update(data)
        self.log.append(e)

    def _run_bg(self, fn, *a):
        if self.status["busy"]:
            raise RuntimeError("Программа ещё считает предыдущее задание")
        self._set(busy=True, error="", progress=0.0)

        def run():
            try:
                fn(*a)
            except Exception as ex:          # показать в окне, а не упасть молча
                self._set(error=f"{type(ex).__name__}: {ex}", message="Ошибка")
                traceback.print_exc()
            finally:
                self._set(busy=False)
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------ загрузка
    def load(self, files: list[str]):
        self._run_bg(self._load, [Path(f) for f in files])

    def _load(self, files: list[Path]):
        t0 = time.time()
        self._set(stage="Ориентация и поддержки", message=f"{len(files)} деталей…", progress=0.05)
        with ProcessPoolExecutor(max_workers=min(self.workers, max(1, len(files)))) as ex:
            res = []
            for k, r in enumerate(ex.map(_prep, [(i, f, self.sup, self.lay) for i, f in enumerate(files)])):
                res.append(r)
                self._set(progress=0.05 + 0.7 * (k + 1) / len(files), message=f"{k + 1} из {len(files)}")
        parts = []
        for i, stl, om, m, s, rb, fp in res:
            # сетка, прошедшая через другой процесс, тянет за собой кэш поиска лучей,
            # который после распаковки отвечает неверно (опоры «не ставятся»); пересобираем
            om = trimesh.Trimesh(vertices=np.array(om.vertices), faces=np.array(om.faces), process=False)
            stl = trimesh.Trimesh(vertices=np.array(stl.vertices), faces=np.array(stl.faces), process=False)
            p = Part(i, files[i].stem, str(files[i]), stl, m, om, s, rb, fp)
            p.auto_supports = [(g.x, g.y) for g in s]
            parts.append(p)
        with self.lock:
            self.parts = parts
            self.log = []
            self._edit("load", files=[str(f) for f in files])
        self._set(stage="Раскладка", progress=0.8, message="")
        self._layout()
        self._set(stage="Готово", progress=1.0,
                  message=f"{len(parts)} деталей, {sum(len(p.supports) for p in parts)} опор, "
                          f"{time.time() - t0:.0f} с")

    def _layout(self):
        with self.lock:
            lr = layout([p.fp for p in self.parts], self.lay, workers=self.workers)
            for p in self.parts:
                p.place = None
            for pl in lr.placed:
                self.parts[pl.index].place = pl
            self.failed = [self.parts[i].name for i in lr.failed]
            # не поместившиеся — рядом с платформой, целиком за краем, чтобы техник видел и решал
            x = self.lay.plate_d / 2 + 5
            for i in lr.failed:
                b = self.parts[i].mesh.bounds
                w = b[1, 0] - b[0, 0]
                self.parts[i].place = Placed(i, 0.0, x + w / 2, 0.0)
                x += w + 5
            self._edit("auto_layout", strategy=lr.strategy, failed=self.failed)

    def auto_layout(self):
        self._run_bg(self._auto_layout_bg)

    def _auto_layout_bg(self):
        self._set(stage="Раскладка", progress=0.3, message="")
        self._layout()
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
                "edits": len([e for e in self.log if e["action"] not in ("load", "auto_layout")]),
                "problems": self.check(),
                "output": self.last_output,
            }

    def _part_json(self, p: Part) -> dict:
        b = p.mesh.bounds
        return {
            "id": p.id, "name": p.name, "faces": int(len(p.mesh.faces)),
            "angle": math.degrees(p.place.angle) if p.place else 0.0,
            "dx": p.place.dx if p.place else 0.0, "dy": p.place.dy if p.place else 0.0,
            "tilt": p.tilt, "bounds": b.round(3).tolist(),
            "supports": [[round(g.x, 4), round(g.y, 4), round(g.z_top, 4)] for g in p.supports],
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
        ss = [GenSupport(p.id, g.x, g.y, g.z_top) for g in p.supports]
        p.supports = ss
        p.ribs = generate_ribs(ss, p.mesh, self.sup)

    def add_support(self, pid, X, Y) -> dict:
        with self.lock:
            p = self._part(pid)
            x, y = p.to_local(float(X), float(Y))
            z = _point_ok(p.mesh, x, y, self.sup)
            if z is None:
                # рядом, до 0,3 мм — техник целится мышкой
                best = None
                for rr in (0.1, 0.2, 0.3):
                    for a in np.linspace(0, 2 * math.pi, 12, endpoint=False):
                        zz = _point_ok(p.mesh, x + rr * math.cos(a), y + rr * math.sin(a), self.sup)
                        if zz is not None:
                            best = (x + rr * math.cos(a), y + rr * math.sin(a), zz)
                            break
                    if best:
                        break
                if best is None:
                    return {"ok": False, "message": "Сюда опору поставить нельзя: над точкой нет нависания "
                                                    "или трубка заденет деталь"}
                x, y, z = best
            near = min((math.hypot(g.x - x, g.y - y) for g in p.supports), default=9)
            if near < self.sup.d_bottom + 0.05:
                return {"ok": False, "message": f"Слишком близко к соседней опоре ({near:.2f} мм)"}
            p.supports.append(GenSupport(p.id, x, y, z))
            self._rebuild_ribs(p)
            self._refresh_fp(p)
            self._edit("add_support", p, x=round(x, 3), y=round(y, 3), z=round(z, 3),
                       auto_nearest=round(self._nearest_auto(p, x, y), 3))
            return {"ok": True, "part": self._part_json(p)}

    def _nearest_auto(self, p, x, y):
        return min((math.hypot(ax - x, ay - y) for ax, ay in p.auto_supports), default=-1)

    def remove_support(self, pid, idx) -> dict:
        with self.lock:
            p = self._part(pid)
            g = p.supports.pop(int(idx))
            self._rebuild_ribs(p)
            self._refresh_fp(p)
            self._edit("remove_support", p, x=round(g.x, 3), y=round(g.y, 3), z=round(g.z_top, 3),
                       was_auto=self._nearest_auto(p, g.x, g.y) < 1e-3)
            return {"ok": True, "part": self._part_json(p)}

    def move(self, pid, dx, dy) -> dict:
        with self.lock:
            p = self._part(pid)
            old = (p.place.dx, p.place.dy)
            p.place = Placed(p.id, p.place.angle, float(dx), float(dy))
            self.failed = [f for f in self.failed if f != p.name]
            self._edit("move", p, frm=[round(v, 3) for v in old], to=[round(float(dx), 3), round(float(dy), 3)])
            return {"ok": True, "part": self._part_json(p), "problems": self.check()}

    def rotate(self, pid, deg) -> dict:
        with self.lock:
            p = self._part(pid)
            p.place = Placed(p.id, p.place.angle + math.radians(float(deg)), p.place.dx, p.place.dy)
            self._edit("rotate", p, deg=float(deg))
            return {"ok": True, "part": self._part_json(p), "problems": self.check()}

    def tilt(self, pid, axis, deg) -> dict:
        """Наклонить деталь (вокруг X или Y её центра) и пересчитать её опоры."""
        with self.lock:
            p = self._part(pid)
            ax = [1, 0, 0] if axis == "x" else [0, 1, 0]
            c = p.mesh.bounds.mean(0)
            R = trimesh.transformations.rotation_matrix(math.radians(float(deg)), ax, c)
            m = R @ p.base
            v = trimesh.transform_points(p.stl.vertices, m)
            lo, hi = v.min(0), v.max(0)
            sh = np.eye(4)
            sh[:3, 3] = [-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, self.lay.lift - lo[2]]
            p.base = sh @ m
            p.mesh = p.stl.copy()
            p.mesh.apply_transform(p.base)
            p.tilt[0 if axis == "x" else 1] += float(deg)
            p.supports = generate(p.mesh, p.id, self.sup)
            p.ribs = generate_ribs(p.supports, p.mesh, self.sup)
            p.auto_supports = [(g.x, g.y) for g in p.supports]
            self._refresh_fp(p)
            self._edit("tilt", p, axis=axis, deg=float(deg), total=p.tilt)
            return {"ok": True, "part": self._part_json(p), "problems": self.check()}

    def regenerate(self, pid) -> dict:
        with self.lock:
            p = self._part(pid)
            p.supports = generate(p.mesh, p.id, self.sup)
            p.ribs = generate_ribs(p.supports, p.mesh, self.sup)
            p.auto_supports = [(g.x, g.y) for g in p.supports]
            self._refresh_fp(p)
            self._edit("regenerate_supports", p)
            return {"ok": True, "part": self._part_json(p)}

    def remove_part(self, pid) -> dict:
        with self.lock:
            p = self.parts.pop(int(pid))
            self.failed = [f for f in self.failed if f != p.name]
            for k, q in enumerate(self.parts):
                q.id = k
                q.supports = [GenSupport(k, g.x, g.y, g.z_top) for g in q.supports]
                q.ribs = [Rib(k, r.x0, r.y0, r.z0, r.x1, r.y1, r.z1) for r in q.ribs]
                if q.place:
                    q.place = Placed(k, q.place.angle, q.place.dx, q.place.dy)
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
            if rr.max() > R + cell:
                out.append({"kind": "outside", "parts": [p.id],
                            "text": f"{p.name}: выходит за рабочую зону на {rr.max() - R:.1f} мм"})
            canvas = np.zeros((n, n), np.uint8)
            h, w = m.shape
            u0, v0, u1, v1 = max(u, 0), max(v, 0), min(u + w, n), min(v + h, n)
            if u1 > u0 and v1 > v0:
                canvas[v0:v1, u0:u1] = m[v0 - v:v1 - v, u0 - u:u1 - u]
            masks.append((p, canvas))
        for a in range(len(masks)):
            da = cv2.dilate(masks[a][1], kern)
            for b in range(a + 1, len(masks)):
                if np.any(da & masks[b][1]):
                    pa, pb = masks[a][0], masks[b][0]
                    out.append({"kind": "overlap", "parts": [pa.id, pb.id],
                                "text": f"{pa.name} и {pb.name}: ближе {self.lay.spacing} мм или пересекаются"})
        return out

    # ------------------------------------------------------------ сохранение
    def build(self, out_dir: str):
        self._run_bg(self._build, Path(out_dir))

    def _build(self, out_dir: Path):
        t0 = time.time()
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
                    sups.append(GenSupport(k, *p.to_platform(g.x, g.y), g.z_top))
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
        self._set(stage="Нарезка", progress=0.05, message=f"{n} слоёв")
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
        w.write(str(out_dir / "Slices.WZA"))
        root = ET.Element("Items", version="1.0")
        for m, src in zip(meshes, sources):
            it = ET.SubElement(root, "Item", InputFileName=src)
            c = (m.bounds[0] + m.bounds[1]) / 2
            ET.SubElement(it, "Position", X=f"{c[0]:.7g}", Y=f"{c[1]:.7g}", Z=f"{c[2]:.7g}")
        ET.ElementTree(root).write(out_dir / "Placement.xml", encoding="utf-8", xml_declaration=True)
        with open(out_dir / "edits.json", "w", encoding="utf-8") as f:
            json.dump({"version": VERSION, "edits": log, "auto_supports": auto,
                       "final_supports": {names[k]: [[g.x, g.y, g.z_top] for g in sups if g.part == k]
                                          for k in range(len(names))}},
                      f, ensure_ascii=False, indent=1)
        (out_dir / "Version.txt").write_text(f"truprep {VERSION}\n", encoding="utf-8")
        self.last_output = str(out_dir)
        self._set(stage="Готово", progress=1.0,
                  message=f"Сохранено: {out_dir} ({n} слоёв, {time.time() - t0:.0f} с)")
