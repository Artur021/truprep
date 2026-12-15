"""Тесты формата WZA на эталонных файлах CAMbridge из папки ref/.

Каждый новый эталон (папка TRUMPF_TruPrint_1000_Performance_*) кладётся
в ref/ — тесты подхватывают все *.WZA автоматически.
"""
import glob
import hashlib
import os

import numpy as np
import pytest

from truprep.wza import WZA, WZAError

REF = sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "ref", "**", "*.WZA"), recursive=True))


@pytest.mark.parametrize("path", REF)
def test_roundtrip_byte_identical(path):
    data = open(path, "rb").read()
    out = WZA.from_bytes(data).to_bytes()
    assert out == data
    assert hashlib.md5(out[:-32]).hexdigest().upper().encode() == out[-32:]


@pytest.mark.parametrize("path", REF)
def test_structure(path):
    w = WZA.read(path)
    assert w.layers and abs(w.layer_thickness - 0.02) < 1e-6
    for layer in w.layers:
        for part in layer.parts:
            for r in part.records:
                if r.tag == "M":       # контуры замкнуты
                    assert np.allclose(r.points[0], r.points[-1])
                if r.tag == "H":       # штриховка — пары точек
                    assert len(r.points) % 2 == 0


def test_bad_checksum_rejected():
    data = bytearray(open(REF[0], "rb").read())
    data[200] ^= 0xFF
    with pytest.raises(WZAError):
        WZA.from_bytes(bytes(data))


def test_edit_and_rewrite_keeps_valid_checksum():
    w = WZA.read(REF[0])
    w.job_name = "Тест"
    again = WZA.from_bytes(w.to_bytes())
    assert again.job_name == "Тест" and len(again.layers) == len(w.layers)
