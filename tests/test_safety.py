"""Работа техника не должна пропадать молча: битые файлы, чужая папка, обрыв записи."""
import time

import pytest
import trimesh

from truprep.app.session import Session
from truprep.wza import WZA


def _wait(s):
    time.sleep(0.1)
    for _ in range(1200):
        if not s.status["busy"]:
            return
        time.sleep(0.1)
    raise AssertionError("таймаут")


@pytest.fixture
def ready(tmp_path):
    f = tmp_path / "a.stl"
    trimesh.creation.box((8, 5, 2)).export(f)
    s = Session(workers=2)
    s.add([str(f)])
    _wait(s)
    assert len(s.parts) == 1, s.status["error"]
    return s


def test_bad_files_explained(tmp_path):
    good = tmp_path / "good.stl"
    trimesh.creation.icosphere(3, 4).export(good)
    (tmp_path / "empty.stl").write_bytes(b"")
    (tmp_path / "cut.stl").write_bytes(good.read_bytes()[:20000])
    s = Session(workers=2)
    s.add([str(tmp_path / n) for n in ("empty.stl", "cut.stl", "good.stl")])
    _wait(s)
    assert [p.name for p in s.parts] == ["good"]
    assert s.status["error"].count("не читается как STL") == 2


def test_folder_must_be_full(ready):
    for bad in ("", "  ", "печать"):
        assert not ready.build(bad)["ok"]
    assert not ready.status["busy"]


def test_overwrite_only_with_consent(ready, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "Slices.WZA").write_bytes(b"old")
    r = ready.build(str(out))
    assert r.get("exists") and (out / "Slices.WZA").read_bytes() == b"old"
    assert ready.unsaved()
    assert ready.build(str(out), overwrite=True)["ok"]
    _wait(ready)
    assert not ready.status["error"] and not ready.unsaved()
    assert (out / "Slices.WZA").stat().st_size > 10000 and not (out / "Slices.tmp").exists()
    assert ready.build(str(out))["ok"]                    # свою же печать — без вопроса
    _wait(ready)


def test_failed_write_keeps_old(ready, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "Slices.WZA").write_bytes(b"old")

    def full(self, path):
        open(path, "wb").write(b"half")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(WZA, "write", full)
    ready.build(str(out), overwrite=True)
    _wait(ready)
    assert "Не получилось записать" in ready.status["error"]
    assert (out / "Slices.WZA").read_bytes() == b"old" and not (out / "Slices.tmp").exists()
    assert ready.unsaved()
