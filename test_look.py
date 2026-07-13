#!/usr/bin/env python3
"""Check de la acción look: elegir captura y guardar la nota. python3 test_look.py"""
import tempfile
import time
from pathlib import Path

import assist


def test_latest_screenshot():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        assert assist.latest_screenshot(d) is None, "carpeta vacía → None"

        (d / "Screenshots").mkdir()
        vieja = d / "Screenshots" / "vieja.png"
        vieja.write_bytes(b"x")
        nueva = d / "Screenshots" / "nueva.png"
        nueva.write_bytes(b"x")
        (d / "no-es-imagen.txt").write_text("x")

        now = time.time()
        import os
        os.utime(vieja, (now - 60, now - 60))
        os.utime(nueva, (now - 10, now - 10))

        assert assist.latest_screenshot(d, now=now) == nueva, "coge la más reciente"
        assert assist.latest_screenshot(d, max_age=5, now=now) is None, "vieja → None"


def test_save_note():
    with tempfile.TemporaryDirectory() as d:
        assist.NOTES = Path(d) / "notas"
        note = assist.save_note("20260713_101500", "sácame los totales",
                                Path("/tmp/x.png"), "| Cliente | Total |\n| ACME | 1.234,50 |")
        txt = note.read_text()
        assert "1.234,50" in txt and "sácame los totales" in txt
        assert "1.234,50" in assist.read_notes(), "read_notes ve la nota recién escrita"


if __name__ == "__main__":
    test_latest_screenshot()
    test_save_note()
    print("ok")
