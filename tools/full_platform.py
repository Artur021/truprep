"""Собрать платформу целиком своим кодом: свои поддержки + свой слайсер.

python tools/full_platform.py ref/2026-12-15 ref/2026-12-15/M_0.npy ref/2026-12-15/M_1.npy
Детали ставятся по матрицам (пока — снятым с эталона), всё остальное считается заново.
"""
import sys
import time
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from truprep.slicer import PartSlices, Recipe, build_wza, slice_mesh  # noqa: E402
from truprep.supports_gen import generate, generate_ribs, layer_rings  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_ref import placement_stls  # noqa: E402
from truprep.wza import WZA  # noqa: E402


def support_path(w) -> float:
    """Длина пути лазера по поддержкам (G301, контуры), м."""
    tot = 0.0
    for L in w.layers:
        for pl in L.parts:
            g = None
            for rec in pl.records:
                if rec.tag == "G":
                    g = rec.value
                elif rec.tag == "M" and g == 301:
                    pts = np.asarray(rec.points)
                    tot += float(np.sum(np.hypot(*np.diff(pts, axis=0).T)))
    return tot / 1000


def main(folder, mats):
    folder = Path(folder)
    stls = [Path(p) for p in placement_stls(folder)]
    if not mats:
        mats = [folder / f"M_{i}.npy" for i in range(len(stls))]
    t = Recipe().thickness
    t0 = time.time()
    meshes, sups, ribs = [], [], []
    for i, (stl, m) in enumerate(zip(stls, mats)):
        mesh = trimesh.load(stl)
        mesh.apply_transform(np.load(m))
        meshes.append(mesh)
        s_i = generate(mesh, i)
        sups += s_i
        ribs += generate_ribs(s_i, mesh)
    t_sup = time.time() - t0
    n = int(np.ceil(max(m.bounds[1, 2] for m in meshes) / t))
    t0 = time.time()
    parts = [PartSlices(i, stl.stem, slice_mesh(m, n, t)) for i, (stl, m) in enumerate(zip(stls, meshes))]
    rings = layer_rings(sups, n, t, ribs=ribs)
    w = build_wza(parts, n, Recipe(), supports=rings, comment="truprep")
    t_build = time.time() - t0
    out = folder / "truprep_full_Slices.WZA"
    w.write(str(out))
    WZA.read(str(out))
    print(f"рёбер {len(ribs)}, путь поддержек {support_path(w):.1f} м")
    print(f"поддержек {len(sups)} ({t_sup:.1f} с), слоёв {n}, расчёт {t_build:.1f} с, файл {out.name} {out.stat().st_size/1e6:.1f} МБ")
    return sups


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
