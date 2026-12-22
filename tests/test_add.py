"""«В работу»: детали из разных папок добавляются на одну платформу."""
import time

import trimesh

from truprep.app.session import Session


def _wait(s):
    time.sleep(0.1)
    for _ in range(600):
        if not s.status["busy"]:
            return
        time.sleep(0.1)
    raise AssertionError("таймаут")


def _bar(path, x, y):
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((x, y, 2)).export(path)
    return str(path)


def _pos(p):
    return p.place.angle, p.place.dx, p.place.dy


def test_add_from_folders(tmp_path):
    a = _bar(tmp_path / "16" / "Upperjaw.stl", 20, 6)
    b = _bar(tmp_path / "17" / "Upperjaw.stl", 14, 5)          # то же имя в другой папке
    c = _bar(tmp_path / "17" / "low.stl", 10, 4)
    s = Session(workers=2)
    s.add([a])
    s.add([b, c])                                              # вторая папка, пока считается первая
    _wait(s)
    assert not s.status["error"]
    assert [p.name for p in s.parts] == ["Upperjaw", "Upperjaw (2)", "low"]
    assert [p.id for p in s.parts] == [0, 1, 2] and not s.check() and not s.failed
    assert all(g.part == p.id for p in s.parts for g in p.supports)
    # правки и положение прежних деталей не трогаем
    s.remove_support(0, 0)
    s.move(0, 5.0, 20.0)
    n, before = len(s.parts[0].supports), [_pos(p) for p in s.parts]
    bad = tmp_path / "18" / "broken.stl"
    bad.parent.mkdir()
    bad.write_text("это не STL")
    s.add([str(bad), _bar(tmp_path / "18" / "x.stl", 12, 12)])
    _wait(s)
    assert "broken.stl" in s.status["error"]                   # битый файл назван, остальные добавлены
    assert len(s.parts) == 4 and len(s.parts[0].supports) == n
    assert [_pos(p) for p in s.parts[:3]] == before and not s.check()
    # сохранение и новая платформа
    s.build(str(tmp_path / "out"))
    _wait(s)
    assert s.saved and not s.status["error"]
    assert s.clear()["ok"] and not s.parts and not s.log and not s.last_output


def test_add_too_much(tmp_path):
    s = Session(workers=2)
    s.add([_bar(tmp_path / "1" / f"p{k}.stl", 60, 28) for k in range(2)])
    _wait(s)
    assert not s.failed
    s.move(0, s.parts[0].place.dx, s.parts[0].place.dy)        # техник взялся раскладывать сам
    before = [_pos(p) for p in s.parts]
    s.add([_bar(tmp_path / "2" / f"q{k}.stl", 60, 28) for k in range(2)])
    _wait(s)
    assert [_pos(p) for p in s.parts[:2]] == before            # прежние стоят
    assert s.failed and all(p.place for p in s.parts)          # лишние — за краем, с сообщением
    assert "Не поместились" in s.status["message"]
    assert {q["kind"] for q in s.check()} == {"outside"}       # за краем друг на друга не наезжают
    s.build(str(tmp_path / "out"))
    _wait(s)
    assert "Не сохраняю" in s.status["error"]
