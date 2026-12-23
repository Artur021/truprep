"""Окно собранного truprep.exe в настоящей Windows: снимок экрана и вопрос при закрытии.

    python packaging/window_exe.py dist/truprep/truprep.exe shots
"""
import ctypes
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

import trimesh
from PIL import ImageGrab

exe, shots, port = sys.argv[1], Path(sys.argv[2]), 4798
shots.mkdir(exist_ok=True)
u = ctypes.WinDLL("user32")
WM_CLOSE, WM_COMMAND, YES, NO = 0x10, 0x111, 6, 7


def call(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def find(test, seconds=40):
    """Видимое окно, у которого test(заголовок, класс)."""
    for _ in range(seconds * 2):
        hit = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def look(h, _):
            t, c = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(300)
            u.GetWindowTextW(h, t, 300)
            u.GetClassNameW(h, c, 300)
            if u.IsWindowVisible(h) and test(t.value, c.value):
                hit.append(h)
            return True
        u.EnumWindows(look, 0)
        if hit:
            return hit[0]
        time.sleep(0.5)
    return None


def shot(name):
    ImageGrab.grab().save(shots / f"{name}.png")


tmp = Path(tempfile.mkdtemp())
for k, r in enumerate((6.0, 4.0, 5.0)):
    m = trimesh.creation.annulus(r_min=r - 1.2, r_max=r, height=5.0)
    m.export(tmp / f"test_crown_{k + 1}.stl")
proc = subprocess.Popen([exe, "--port", str(port)])
try:
    for _ in range(60):
        try:
            call("/api/ping")
            break
        except Exception:
            time.sleep(1)
    call("/api/add", {"files": [str(p) for p in sorted(tmp.glob("*.stl"))]})
    main = find(lambda t, c: t.startswith("truprep —"))
    assert main, "окно не появилось"
    u.ShowWindow(main, 3)                                 # на весь экран
    for _ in range(120):
        if not call("/api/status")["busy"]:
            break
        time.sleep(1)
    assert len(call("/api/scene")["parts"]) == 3
    time.sleep(12)
    shot("1-window")

    dialog = lambda t, c: t == "truprep" and c == "#32770"
    u.PostMessageW(main, WM_CLOSE, 0, 0)
    d = find(dialog, 15)
    time.sleep(1)
    shot("2-close")
    assert d, "при закрытии с несохранённой платформой нет вопроса"
    u.PostMessageW(d, WM_COMMAND, NO, 0)
    time.sleep(3)
    assert proc.poll() is None and len(call("/api/scene")["parts"]) == 3, "после «Нет» программа закрылась"
    u.PostMessageW(main, WM_CLOSE, 0, 0)
    d = find(dialog, 15)
    assert d, "второй раз вопроса нет"
    u.PostMessageW(d, WM_COMMAND, YES, 0)
    proc.wait(30)
    print("OK: окно открылось, вопрос при закрытии работает")
finally:
    if proc.poll() is None:
        shot("9-fail")
        proc.kill()
