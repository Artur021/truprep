"""Окно программы без окна: расчёт, правки техника, проверка, сохранение."""
import json
import math
import time
from pathlib import Path

from truprep.app.session import Session
from truprep.wza import WZA

REF = Path(__file__).resolve().parents[1] / "ref" / "2026-12-15"


def _wait(s):
    for _ in range(600):
        if not s.status["busy"]:
            break
        time.sleep(0.1)
    assert not s.status["error"], s.status["error"]


def test_session_roundtrip(tmp_path):
    s = Session(workers=2)
    s.load([str(p) for p in sorted(REF.glob("*inlay_cad.stl"))])
    time.sleep(0.2)
    _wait(s)
    assert len(s.parts) == 2 and not s.check()
    p = s.parts[0]
    n = len(p.supports)
    g = p.supports[0]
    X, Y = p.to_platform(g.x, g.y)
    assert s.remove_support(0, 0)["ok"] and len(p.supports) == n - 1
    assert s.add_support(0, X, Y)["ok"] and len(p.supports) == n
    assert not s.add_support(0, X, Y)["ok"]                 # второй раз туда же — нельзя
    assert s.rotate(1, 30)["ok"]
    # навести одну деталь на другую — проверка должна это увидеть
    q = s.parts[1]
    s.move(1, p.place.dx, p.place.dy)
    assert any(pr["kind"] == "overlap" for pr in s.check())
    s.move(1, 200, 0)                                        # за платформой — сохранять нельзя
    assert any(pr["kind"] == "outside" for pr in s.check())
    s.build(str(tmp_path / "bad"))
    time.sleep(0.2)
    for _ in range(100):
        if not s.status["busy"]:
            break
        time.sleep(0.1)
    assert "Не сохраняю" in s.status["error"] and not (tmp_path / "bad" / "Slices.WZA").exists()
    s.move(1, p.place.dx + 15, p.place.dy)
    assert not s.check()
    assert s.tilt(1, "x", 5)["ok"] and q.tilt[0] == 5
    out = tmp_path / "out"
    s.build(str(out))
    time.sleep(0.2)
    _wait(s)
    w = WZA.read(str(out / "Slices.WZA"))
    assert len(w.layers) > 100
    log = json.loads((out / "edits.json").read_text(encoding="utf-8"))
    acts = [e["action"] for e in log["edits"]]
    for a in ("remove_support", "add_support", "rotate", "move", "tilt"):
        assert a in acts
    assert (out / "Placement.xml").exists()
