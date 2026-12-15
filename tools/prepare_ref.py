"""Рассчитать платформу с нуля по STL эталона и сравнить с CAMbridge.

python tools/prepare_ref.py ref/2026-12-15_1610
"""
import sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_ref import placement_stls  # noqa
from truprep.pipeline import Job, prepare, write_platform  # noqa
from truprep.wza import WZA  # noqa
from full_platform import support_path  # noqa

folder = Path(sys.argv[1])
job = Job([Path(p) for p in placement_stls(folder)])
t0 = time.time()
plat = prepare(job)
out = folder / "truprep_auto_Slices.WZA"
w = write_platform(plat, out, job)
total = time.time() - t0
WZA.read(str(out))
ref = WZA.read(str(folder / "Slices.WZA"))
print(f"итого {total:.1f} с; слоёв {plat.n_layers} (CAMbridge {len(ref.layers)}); "
      f"опор {sum(len(p.supports) for p in plat.parts)}; путь поддержек {support_path(w):.0f} м "
      f"(CAMbridge {support_path(ref):.0f} м); не поместились: {plat.failed}")
for p in plat.parts:
    b = p.mesh.bounds
    print(f"  {p.name[:40]:40s} центр {((b[0]+b[1])/2).round(1)} размер {(b[1]-b[0]).round(1)} опор {len(p.supports)}")

# проверка: зазор между деталями (вершины и основания опор) и до края платформы
from scipy.spatial import cKDTree  # noqa
pts = []
for p in plat.parts:
    v = p.mesh.vertices[:, :2]
    s = np.array([(g.x, g.y) for g in p.supports]).reshape(-1, 2)
    pts.append((v, s))
gaps = []
for a in range(len(pts)):
    for b in range(a + 1, len(pts)):
        d = cKDTree(pts[a][0]).query(pts[b][0])[0].min()
        ds = cKDTree(np.vstack([pts[a][0], pts[a][1]])).query(pts[b][1])[0].min() - 0.337 if len(pts[b][1]) else 9
        gaps.append(min(d, ds))
edge = 48 - max(np.hypot(*np.vstack([q[0] for q in pts]).T).max(), 0)
print(f"наименьший зазор между деталями {min(gaps) if gaps else float('nan'):.2f} мм, до края зоны (R=48) {edge:.2f} мм")
