"""Совместить исходные STL эталонной платформы с её WZA и сохранить матрицы M_<i>.npy.

python tools/register_ref.py <папка эталона> <stl детали 0> <stl детали 1> ...
(порядок STL — как в Placement.xml)
"""
import sys
import time
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from truprep.register import describe, part_cloud, register  # noqa: E402
from truprep.wza import WZA  # noqa: E402

folder = Path(sys.argv[1])
w = WZA.read(str(folder / "Slices.WZA"))
for i, stl in enumerate(sys.argv[2:]):
    t0 = time.time()
    mesh = trimesh.load(folder / stl)
    cloud = part_cloud(w, i, step=2)
    m, err = register(mesh, cloud, n_surface=150000)
    np.save(folder / f"M_{i}.npy", m)
    print(f"{i} {stl}: невязка {err:.4f} мм, {describe(m)}, {time.time()-t0:.0f} с", flush=True)
