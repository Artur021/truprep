"""Пробный запуск собранного truprep.exe: расчёт двух деталей и сохранение WZA.

Проверяет то, что ломается только в .exe под Windows: запуск рабочих
процессов (multiprocessing spawn), файлы окна, запись результата.
"""
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import trimesh

exe, port = sys.argv[1], 4799
tmp = Path(tempfile.mkdtemp())
for k, (r0, r1) in enumerate([(1.05, 5.0), (0.0, 3.0)]):
    m = trimesh.creation.annulus(r_min=r0, r_max=r1, height=2.0) if r0 else trimesh.creation.cylinder(r1, 2.0)
    m.apply_translation((0, 0, 10))
    m.export(tmp / f"part{k}.stl")


def call(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def wait():
    for _ in range(300):
        s = json.loads(call("/api/status"))
        if not s["busy"]:
            assert not s["error"], s["error"]
            return s
        time.sleep(1)
    raise SystemExit("таймаут")


proc = subprocess.Popen([exe, "--no-window", "--port", str(port)])
try:
    for _ in range(60):
        try:
            call("/api/ping")
            break
        except Exception:
            time.sleep(1)
    assert b"<html" in call("/"), "нет страницы окна"
    assert len(call("/vendor/three.module.min.js")) > 100000, "нет three.js"
    call("/api/load", {"files": [str(p) for p in sorted(tmp.glob("*.stl"))]})
    time.sleep(1)
    print("расчёт:", wait()["message"])
    scene = json.loads(call("/api/scene"))
    assert len(scene["parts"]) == 2 and not scene["problems"], scene["problems"]
    rim = sum(len(p["supports"]) for p in scene["parts"])
    out = tmp / "out"
    call("/api/build", {"out": str(out)})
    time.sleep(1)
    print("сохранение:", wait()["message"])
    assert (out / "Slices.WZA").stat().st_size > 10000
    print(f"OK: {rim} опор, WZA {(out / 'Slices.WZA').stat().st_size} байт")
finally:
    proc.terminate()
