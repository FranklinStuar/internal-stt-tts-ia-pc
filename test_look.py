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


def test_tabla_y_borrado():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        assist.NOTES = d / "notas"
        assist.CATALOG = d / "catalog.jsonl"

        for stamp, q, dato in [("20260713_100000", "los totales", "Total: 1.234,50"),
                               ("20260713_110000", "el RUC", "RUC: 20551234567")]:
            note = assist.save_note(stamp, q, Path(f"/tmp/{stamp}.png"), dato)
            assist.log_entry(action="look", question=q, prompt=q,
                             file=str(note), image=f"/tmp/{stamp}.png")

        html = assist.notes_index().read_text()
        assert "1.234,50" in html and "20551234567" in html, "la tabla trae las dos lecturas"
        assert html.index("20551234567") < html.index("1.234,50"), "más reciente primero"
        assert len(assist.note_rows()) == 2

        borrada = assist.forget_last()  # la del RUC (la última)
        assert borrada.name == "nota_20260713_110000.md" and not borrada.exists()
        rows = assist.note_rows()
        assert len(rows) == 1 and "1.234,50" in rows[0][4], "queda solo la primera"
        assert "20551234567" not in assist.CATALOG.read_text(), "y sale del catálogo"

        assert assist.forget_last().name == "nota_20260713_100000.md"
        assert assist.forget_last() is None, "sin notas → None, no revienta"


if __name__ == "__main__":
    test_latest_screenshot()
    test_save_note()
    test_tabla_y_borrado()
    print("ok")
