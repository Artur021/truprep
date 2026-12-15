"""Совмещение исходного STL детали с её слоями в WZA.

Показывает, как CAMbridge и техник повернули и поставили деталь на
платформе: по наружному контуру детали (G=0) в каждом слое собирается
облако точек, и к нему подгоняется поверхность STL (поиск по начальным
поворотам + ICP). Итог — матрица 4×4 «STL → платформа» и средняя
невязка в мм.
"""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

from .wza import WZA

OUTER_G = 0


def part_cloud(w: WZA, part_index: int, step: int = 1) -> np.ndarray:
    """Точки наружного контура детали по слоям: (n, 3), z — середина слоя."""
    t = w.layer_thickness
    out = []
    g = None
    for li in range(0, len(w.layers), step):
        for part in w.layers[li].parts:
            for r in part.records:
                if r.tag == "G":
                    g = r.value
                elif r.tag == "M" and g == OUTER_G and part.index == part_index:
                    p = r.points.astype(float)
                    out.append(np.column_stack([p, np.full(len(p), (li + 0.5) * t)]))
    return np.vstack(out)


def _kabsch(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Жёсткое преобразование 4×4, переводящее точки a в b."""
    ca, cb = a.mean(0), b.mean(0)
    u, _, vt = np.linalg.svd((a - ca).T @ (b - cb))
    d = np.sign(np.linalg.det(vt.T @ u.T))
    r = vt.T @ np.diag([1, 1, d]) @ u.T
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = cb - r @ ca
    return m


def register(mesh, cloud: np.ndarray, n_cloud: int = 6000, n_surface: int = 300000,
             iters: int = 40, seed: int = 0) -> tuple[np.ndarray, float]:
    """Подгоняет mesh (trimesh) к облаку точек WZA.

    Возвращает (матрица 4×4 STL→платформа, средняя невязка мм).
    """
    rng = np.random.default_rng(seed)
    src = cloud[rng.choice(len(cloud), min(n_cloud, len(cloud)), replace=False)]
    surf = np.asarray(mesh.sample(n_surface, seed=seed) if "seed" in mesh.sample.__code__.co_varnames
                      else mesh.sample(n_surface))
    c_src, c_mesh = src.mean(0), surf.mean(0)

    def icp(m_init: np.ndarray, n_it: int) -> tuple[np.ndarray, float]:
        # двигаем облако WZA в систему STL (обратное преобразование), так дерево строится один раз
        inv = np.linalg.inv(m_init)
        err = np.inf
        for _ in range(n_it):
            moved = src @ inv[:3, :3].T + inv[:3, 3]
            d, j = tree.query(moved)
            err = float(d.mean())
            step = _kabsch(moved, surf[j])
            inv = step @ inv
        return np.linalg.inv(inv), err

    tree = cKDTree(surf)
    best = (None, np.inf)
    flips = [np.diag([1, 1, 1]), np.diag([1, -1, -1]), np.diag([-1, 1, -1]), np.diag([-1, -1, 1])]
    for f in flips:
        for ang in range(0, 360, 20):
            r = Rotation.from_euler("z", ang, degrees=True).as_matrix() @ f
            m = np.eye(4)
            m[:3, :3] = r
            m[:3, 3] = c_src - r @ c_mesh
            m2, e = icp(m, 6)
            if e < best[1]:
                best = (m2, e)
    return icp(best[0], iters)


def describe(m: np.ndarray) -> dict:
    """Поворот в градусах (ось X, Y, Z) и сдвиг в мм — для журнала."""
    ang = Rotation.from_matrix(m[:3, :3]).as_euler("xyz", degrees=True)
    return {"rotation_deg": [round(float(a), 1) for a in ang],
            "translation_mm": [round(float(v), 3) for v in m[:3, 3]]}
