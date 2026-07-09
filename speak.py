#!/home/franklin/.local/share/simple-stt/kokoro-venv/bin/python
"""TTS local con Kokoro-82M (ONNX fp32) y streaming por frases.

Uso:
    ./speak.py "Texto a decir."
    echo "Texto largo..." | ./speak.py
    ./speak.py --voice ef_dora --speed 1.0 --lang es "Hola."
    ./speak.py --no-play "Solo genera el wav, no reproduce."

El wav completo queda en generated/tts_<fecha>.wav.
"""
import argparse
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

MODELS = Path.home() / ".local/share/simple-stt/models"
GENERATED = Path(__file__).parent / "generated"


def make_engine():
    from kokoro_onnx import Kokoro
    from kokoro_onnx.config import EspeakConfig
    import espeakng_loader

    # ponytail: espeak-ng trunca rutas >160 chars; copia de datos en ~/.cache (ver memoria del proyecto)
    esp = EspeakConfig(
        data_path=str(Path.home() / ".cache/kokoro-espeak-data"),
        lib_path=espeakng_loader.get_library_path(),
    )
    return Kokoro(str(MODELS / "kokoro-v1.0.onnx"), str(MODELS / "voices-v1.0.bin"), espeak_config=esp)


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…:;])\s+", text.strip())
    return [p for p in parts if p]


def main():
    ap = argparse.ArgumentParser(description="TTS Kokoro local (streaming por frases)")
    ap.add_argument("text", nargs="*", help="texto a decir (o por stdin)")
    ap.add_argument("--voice", default="em_alex")
    ap.add_argument("--speed", type=float, default=0.95)
    ap.add_argument("--lang", default="es", help="es, en-us, en-gb, ...")
    ap.add_argument("--no-play", action="store_true", help="solo generar wav")
    args = ap.parse_args()

    text = " ".join(args.text) if args.text else sys.stdin.read()
    if not text.strip():
        sys.exit("sin texto")

    play = not args.no_play and shutil.which("ffplay")
    t_start = time.time()
    k = make_engine()
    t_load = time.time() - t_start

    GENERATED.mkdir(exist_ok=True)
    chunks, sr = [], 24000
    proc, t_first = None, None
    tmpdir = Path(tempfile.mkdtemp(prefix="speak-"))

    t0 = time.time()
    for i, sentence in enumerate(split_sentences(text)):
        audio, sr = k.create(sentence, voice=args.voice, speed=args.speed, lang=args.lang)
        chunks.append(audio)
        if t_first is None:
            t_first = time.time() - t0
        if play:
            part = tmpdir / f"{i}.wav"
            sf.write(part, audio, sr)
            if proc:
                proc.wait()  # no solapar frases
            proc = subprocess.Popen(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(part)]
            )
    t_gen = time.time() - t0

    full = np.concatenate(chunks)
    out = GENERATED / f"tts_{datetime.now():%Y%m%d_%H%M%S}.wav"
    sf.write(out, full, sr)

    if proc:
        proc.wait()
    shutil.rmtree(tmpdir, ignore_errors=True)

    dur = len(full) / sr
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"{out.name}: {dur:.1f}s audio | carga {t_load:.1f}s | 1ª frase {t_first:.1f}s | "
          f"generación total {t_gen:.1f}s ({dur / t_gen:.1f}x RT) | RAM pico {rss_mb:.0f}MB")


if __name__ == "__main__":
    main()
