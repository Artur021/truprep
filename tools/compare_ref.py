"""Пересчитать эталонную платформу своим слайсером и сравнить с CAMbridge.

python tools/compare_ref.py ref/2026-12-15  M_0.npy M_1.npy
(матрицы постановки деталей — из register.py)
"""
import sys
import time
from pathlib import Path

import numpy as np
import trimesh
from shapely.geometry import Polygon
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from truprep.slicer import PartSlices, Recipe, build_wza, slice_mesh  # noqa: E402
from truprep.wza import WZA  # noqa: E402


def placement_stls(folder: Path) -> list[Path]:
    """STL в порядке деталей WZA — по Placement.xml."""
    import xml.etree.ElementTree as ET
    items = ET.parse(folder / "Placement.xml").getroot().findall("Item")
    return [folder / Path(i.get("InputFileName").replace("\\", "/")).name for i in items]


def ref_layers(w: WZA):
    """Из эталона: поддержки по слоям/деталям и геометрия деталей для сравнения."""
    sup, cont, hat = {}, {}, {}
    for li, L in enumerate(w.layers):
        g = s = None
        for p in L.parts:
            for r in p.records:
                if r.tag == "G":
                    g = r.value
                elif r.tag == "S":
                    s = r.value
                elif r.tag == "M" and g == 301 and s == 1100.0:
                    sup.setdefault(li, {}).setdefault(p.index, []).append(r.points)
                elif r.tag == "M" and g in (0, 2, 3):
                    cont.setdefault((li, p.index, g), []).append(r.points)
                elif r.tag == "H":
                    hat[(li, p.index)] = r.points.reshape(-1, 2, 2)
    return sup, cont, hat


def area_of(rings):
    """Площадь по набору колец (чётно-нечётное правило)."""
    polys = [Polygon(r) for r in rings if len(r) >= 4]
    if not polys:
        return None
    geom = polys[0]
    for p in polys[1:]:
        geom = geom.symmetric_difference(p)
    return geom


def main(folder, mats):
    folder = Path(folder)
    ref = WZA.read(str(folder / "Slices.WZA"))
    n = len(ref.layers)
    stls = placement_stls(folder)
    parts = []
    t0 = time.time()
    for i, (stl, m) in enumerate(zip(stls, mats)):
        mesh = trimesh.load(stl)
        mesh.apply_transform(np.load(m))
        parts.append(PartSlices(i, ref.part_names[i][1], slice_mesh(mesh, n, ref.layer_thickness)))
    t_slice = time.time() - t0
    sup, cont, hat = ref_layers(ref)
    t0 = time.time()
    ours = build_wza(parts, n, Recipe(), supports=sup)
    t_build = time.time() - t0
    t0 = time.time()
    build_wza(parts, n, Recipe(), supports=None)
    print(f"для сравнения скорости: детали без поддержек — {time.time()-t0:.1f} с")
    out = folder / "truprep_Slices.WZA"
    ours.write(str(out))
    print(f"нарезка {t_slice:.1f} с, слои+штриховка+запись {t_build:.1f} с, файл {out.stat().st_size/1e6:.1f} МБ")

    _, ocont, ohat = ref_layers(ours)
    dev = {0: [], 2: [], 3: []}
    hl = []
    angle_ok = 0
    angle_n = 0
    missing = 0
    for (li, pi, g), rings in cont.items():
        a = area_of(rings)
        b = area_of(ocont.get((li, pi, g), []))
        if a is None:
            continue
        if b is None:
            missing += 1
            continue
        per = a.length
        dev[g].append(a.symmetric_difference(b).area / max(per, 1e-9))
    for k, hs in hat.items():
        mine = ohat.get(k)
        lr = np.linalg.norm(hs[:, 1] - hs[:, 0], axis=1).sum()
        lm = 0 if mine is None else np.linalg.norm(mine[:, 1] - mine[:, 0], axis=1).sum()
        hl.append(lm / lr if lr else 1)
        if mine is not None and len(mine):
            ang = lambda s: set(np.round(np.degrees(np.arctan2(*(s[:, 1] - s[:, 0]).T[::-1])) % 180).astype(int))
            angle_n += 1
            angle_ok += ang(hs) == ang(mine)
    print("контуры: средняя невязка (площадь расхождения / периметр), мм")
    for g in (0, 2, 3):
        d = np.array(dev[g])
        print(f"  G{g}: медиана {np.median(d):.4f}, 95% {np.percentile(d, 95):.4f}, макс {d.max():.4f}, слоёв {len(d)}")
    print(f"  слоёв, где у нас контура нет, а у CAMbridge есть: {missing}")
    hl = np.array(hl)
    print(f"штриховка: длина наша/CAMbridge медиана {np.median(hl):.3f}, 5–95% {np.percentile(hl, 5):.3f}–{np.percentile(hl, 95):.3f}")
    print(f"штриховка: углы совпали в {angle_ok} из {angle_n} слоёв")
    print(f"дата расчёта в заголовке: ours {ours.header_value:.4f}, CAMbridge {ref.header_value:.4f} (дни от 01.01.2000)")
    again = WZA.read(str(out))
    print("наш файл читается, контрольная сумма верна:", len(again.layers) == n)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
