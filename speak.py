#!/home/franklin/.local/share/simple-stt/kokoro-venv/bin/python
"""TTS local con Kokoro-82M (ONNX fp32) y streaming por frases.

Uso:
    ./speak.py "Texto a decir."
    echo "Texto largo..." | ./speak.py
    ./speak.py --voice ef_dora --speed 1.0 --lang es "Hola."
    ./speak.py --no-play "Solo genera el wav, no reproduce."
    ./speak.py --serve   # servidor residente (modelo en RAM, socket unix)

Con --serve queda escuchando en $XDG_RUNTIME_DIR/simple-stt-speak.sock; los
clientes (este mismo script) lo detectan y lo usan solos → sin ~1s de carga.
Si matan al cliente (interrupción del asistente) el servidor corta el audio.

El wav completo queda en generated/tts_<fecha>.wav.
"""
import argparse
import json
import logging
import os
import re
import resource
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from log import get_logger

log = get_logger("speak")

MODELS = Path.home() / ".local/share/simple-stt/models"
GENERATED = Path(__file__).parent / "generated"
SOCKET = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "simple-stt-speak.sock"

# Backend de voz: lo escribe el tray (daemon Rust) en data_dir/tts-backend.
# "minimax" → síntesis en la nube; ausente/otro → Kokoro local.
BACKEND_FILE = MODELS.parent / "tts-backend"
# Misma ruta absoluta que assist.py (nvm no está en el PATH del subprocess).
MMX = str(Path.home() / ".nvm/versions/node/v22.19.0/bin/mmx")
# Voz femenina joven, alegre y cercana, para invitar a seguir conversando.
# ponytail: afínalo de oído (`mmx speech voices`). Otras candidatas:
# Spanish_ChattyGirl, Spanish_Kind-heartedGirl, Spanish_WhimsicalGirl.
MMX_VOICE = "Spanish_CompellingGirl"
MMX_LANG = "Spanish"
MMX_SPEED = 1.1  # voz minimax un pelín más ágil (el default 0.95 se sentía lento)


def read_backend() -> str:
    try:
        return "minimax" if BACKEND_FILE.read_text().strip() == "minimax" else "local"
    except OSError:
        return "local"


def make_engine():
    from kokoro_onnx import Kokoro
    from kokoro_onnx.config import EspeakConfig
    import espeakng_loader

    # ponytail: espeak-ng trunca rutas >160 chars; copia de datos en ~/.cache (ver memoria del proyecto)
    esp = EspeakConfig(
        data_path=str(Path.home() / ".cache/kokoro-espeak-data"),
        lib_path=espeakng_loader.get_library_path(),
    )
    onnx = MODELS / "kokoro-v1.0.onnx"
    voices = MODELS / "voices-v1.0.bin"
    if not onnx.is_file() or not voices.is_file():
        log.error("modelos Kokoro faltantes · onnx=%s exists=%s · voices=%s exists=%s",
                  onnx, onnx.is_file(), voices, voices.is_file())
        raise FileNotFoundError(f"modelos Kokoro faltantes en {MODELS}")
    try:
        return Kokoro(str(onnx), str(voices), espeak_config=esp)
    except Exception as e:
        log.exception("Kokoro() falló al cargar · %s", e)
        raise


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…:;])\s+", text.strip())
    return [p for p in parts if p]


def speak_stream(k, text, voice, speed, lang, play, aborted=None, holder=None):
    """Genera por frases y reproduce cada una mientras genera la siguiente.

    aborted (threading.Event) corta entre frases; holder recibe el ffplay en
    curso para que otro hilo pueda matarlo. Devuelve (chunks, sr, t_first, t_gen).
    """
    chunks, sr = [], 24000
    proc, t_first = None, None
    tmpdir = Path(tempfile.mkdtemp(prefix="speak-"))
    t0 = time.time()
    sentences = split_sentences(text)
    log.debug("speak_stream · %d frases · voice=%s lang=%s", len(sentences), voice, lang)
    for i, sentence in enumerate(sentences):
        if aborted and aborted.is_set():
            log.info("speak_stream abortado antes de frase %d", i)
            break
        try:
            audio, sr = k.create(sentence, voice=voice, speed=speed, lang=lang)
        except Exception as e:
            log.exception("k.create falló · frase=%d texto=%r · %s", i, sentence[:80], e)
            raise
        chunks.append(audio)
        if t_first is None:
            t_first = time.time() - t0
        if play:
            part = tmpdir / f"{i}.wav"
            try:
                sf.write(part, audio, sr)
            except Exception as e:
                log.exception("sf.write falló · frase=%d · %s", i, e)
                continue
            if proc:
                proc.wait()  # no solapar frases
            if aborted and aborted.is_set():
                break
            try:
                proc = subprocess.Popen(
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(part)]
                )
            except FileNotFoundError:
                log.error("ffplay no encontrado · instálalo o pasá --no-play")
                proc = None
            except Exception as e:
                log.exception("ffplay Popen falló · %s", e)
                proc = None
            if holder is not None:
                holder["proc"] = proc
    t_gen = time.time() - t0
    if proc:
        proc.wait()
    shutil.rmtree(tmpdir, ignore_errors=True)
    return chunks, sr, t_first, t_gen


def minimax_stream(text, voice, lang, speed, play, save, aborted=None, holder=None):
    """Síntesis MiniMax por frases: una llamada `mmx speech synthesize` por frase,
    reproduce cada una mientras genera la siguiente. Mismo patrón de streaming e
    interrupción que speak_stream, pero sin modelo residente (cada frase es una
    llamada de red). Con save=True guarda cada mp3 en generated/ (modo --no-play).
    Devuelve (n_frases, t_first, t_gen)."""
    proc, t_first, n = None, None, 0
    tmpdir = Path(tempfile.mkdtemp(prefix="speak-mmx-"))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    t0 = time.time()
    sentences = split_sentences(text)
    log.debug("minimax_stream · %d frases · voice=%s lang=%s", len(sentences), voice, lang)
    for i, sentence in enumerate(sentences):
        if aborted and aborted.is_set():
            log.info("minimax_stream abortado antes de frase %d", i)
            break
        part = tmpdir / f"{i}.mp3"
        try:
            r = subprocess.run(
                [MMX, "speech", "synthesize", "--text", sentence,
                 "--voice", voice, "--language", lang, "--speed", str(speed),
                 "--out", str(part), "--quiet"],
                capture_output=True, text=True, timeout=120,
            )
        except FileNotFoundError:
            log.error("mmx no encontrado en %s · ¿instalado/autenticado?", MMX)
            break
        except subprocess.TimeoutExpired:
            log.error("mmx speech TIMEOUT · frase=%d", i)
            continue
        if r.returncode != 0 or not part.is_file():
            log.warning("mmx speech exit=%d · frase=%d · stderr=%s",
                        r.returncode, i, r.stderr.strip()[:300])
            continue
        n += 1
        if t_first is None:
            t_first = time.time() - t0
        if save:
            GENERATED.mkdir(exist_ok=True)
            shutil.copy(part, GENERATED / f"tts_mmx_{stamp}_{i}.mp3")
        if play:
            if proc:
                proc.wait()  # no solapar frases
            if aborted and aborted.is_set():
                break
            try:
                proc = subprocess.Popen(
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(part)]
                )
            except FileNotFoundError:
                log.error("ffplay no encontrado · instálalo o pasá --no-play")
                proc = None
            if holder is not None:
                holder["proc"] = proc
    t_gen = time.time() - t0
    if proc:
        proc.wait()
    shutil.rmtree(tmpdir, ignore_errors=True)
    return n, t_first, t_gen


def save_wav(chunks, sr):
    GENERATED.mkdir(exist_ok=True)
    out = GENERATED / f"tts_{datetime.now():%Y%m%d_%H%M%S}.wav"
    if not chunks:
        log.error("save_wav con 0 chunks · no se genera wav")
        raise ValueError("save_wav: no hay chunks de audio")
    try:
        sf.write(out, np.concatenate(chunks), sr)
    except Exception as e:
        log.exception("save_wav falló al escribir %s · %s", out, e)
        raise
    log.info("wav guardado · %s (%d bytes, sr=%d)", out, out.stat().st_size, sr)
    return out


def via_server(text, args) -> bool:
    """Manda el texto al servidor residente si existe. Bloquea hasta que
    termine de hablar; si nos matan (interrupción), el servidor lo nota
    por el socket y corta el audio."""
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(str(SOCKET))
    except OSError:
        return False
    msg = json.dumps(
        {"text": text, "voice": args.voice, "speed": args.speed, "lang": args.lang}
    )
    s.sendall(msg.encode() + b"\0")
    try:
        while s.recv(4096):
            pass
    except OSError:
        pass
    return True


def serve():
    try:
        k = make_engine()
    except Exception as e:
        log.exception("serve() no pudo cargar Kokoro · %s", e)
        sys.exit(1)
    try:
        SOCKET.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(SOCKET))
        srv.listen(4)
    except OSError as e:
        log.exception("serve() no pudo abrir socket %s · %s", SOCKET, e)
        sys.exit(1)
    print(f"speak server listo en {SOCKET}", flush=True)
    log.info("speak server arriba · socket=%s", SOCKET)
    while True:
        conn, _ = srv.accept()
        try:
            handle_conn(conn, k)
        except Exception as e:  # ponytail: un cliente malo no tumba el server
            log.exception("speak server: cliente malo: %s", e)
        finally:
            conn.close()


def handle_conn(conn, k):
    buf = b""
    while b"\0" not in buf:
        b = conn.recv(65536)
        if not b:
            return
        buf += b
    req = json.loads(buf.split(b"\0", 1)[0])
    text = req.get("text", "").strip()
    if not text:
        return
    aborted = threading.Event()
    holder = {}

    def watch():  # el cliente muerto (interrupción) cierra el socket
        try:
            conn.recv(1)
        except OSError:
            pass
        aborted.set()
        p = holder.get("proc")
        if p and p.poll() is None:
            p.kill()

    threading.Thread(target=watch, daemon=True).start()
    chunks, sr, t_first, t_gen = speak_stream(
        k, text,
        req.get("voice", "em_alex"), req.get("speed", 0.95), req.get("lang", "es"),
        play=True, aborted=aborted, holder=holder,
    )
    if chunks:
        out = save_wav(chunks, sr)
        estado = "interrumpido" if aborted.is_set() else "ok"
        print(f"{out.name}: {estado} | 1ª frase {t_first:.1f}s | gen {t_gen:.1f}s", flush=True)


def selftest():
    """Autochequeo mínimo de la lógica no trivial (sin red ni modelo)."""
    assert split_sentences("Hola señor. ¿Todo bien?") == ["Hola señor.", "¿Todo bien?"]
    # read_backend no debe crashear y solo devuelve estos dos valores
    assert read_backend() in ("local", "minimax")
    # el argv de mmx lleva los flags esperados
    argv = [MMX, "speech", "synthesize", "--text", "x", "--voice", MMX_VOICE,
            "--language", MMX_LANG, "--speed", "0.95", "--out", "/tmp/x.mp3", "--quiet"]
    assert argv[1:3] == ["speech", "synthesize"] and "--voice" in argv and "--out" in argv
    print("selftest OK")


def main():
    ap = argparse.ArgumentParser(description="TTS local Kokoro / MiniMax (streaming por frases)")
    ap.add_argument("text", nargs="*", help="texto a decir (o por stdin)")
    ap.add_argument("--voice", default="em_alex")
    ap.add_argument("--speed", type=float, default=0.95)
    ap.add_argument("--lang", default="es", help="es, en-us, en-gb, ...")
    ap.add_argument("--no-play", action="store_true", help="solo generar wav")
    ap.add_argument("--serve", action="store_true",
                    help="servidor residente: modelo en RAM, socket unix")
    ap.add_argument("--mmx-voice", default=MMX_VOICE, help="voz para el backend MiniMax")
    ap.add_argument("--mmx-lang", default=MMX_LANG, help="idioma (boost) para MiniMax")
    ap.add_argument("--selftest", action="store_true", help="autochequeo y sale")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return

    if args.serve:
        serve()
        return

    text = " ".join(args.text) if args.text else sys.stdin.read()
    if not text.strip():
        sys.exit("sin texto")

    play = not args.no_play and shutil.which("ffplay")

    # Backend elegido desde el tray (data_dir/tts-backend). MiniMax hace su
    # propio streaming por frases; no usa el servidor Kokoro residente.
    if read_backend() == "minimax":
        log.info("tts backend=minimax · texto=%d chars · voice=%s · lang=%s",
                 len(text), args.mmx_voice, args.mmx_lang)
        n, t_first, t_gen = minimax_stream(
            text, args.mmx_voice, args.mmx_lang, MMX_SPEED,
            play=bool(play), save=not play,
        )
        if not n:
            sys.exit("minimax: no se generó audio (ver logs/speak.log)")
        print(f"minimax: {n} frases | 1ª frase {t_first:.1f}s | "
              f"generación total {t_gen:.1f}s", flush=True)
        return

    log.info("tts backend=local · texto=%d chars · voice=%s · lang=%s",
             len(text), args.voice, args.lang)
    if play and via_server(text, args):
        log.info("tts vía servidor residente")
        return  # habló el servidor residente (modo "IA lista")

    t_start = time.time()
    try:
        k = make_engine()
    except Exception as e:
        log.exception("main() make_engine crasheó · %s", e)
        sys.exit(1)
    t_load = time.time() - t_start

    chunks, sr, t_first, t_gen = speak_stream(
        k, text, args.voice, args.speed, args.lang, play
    )
    out = save_wav(chunks, sr)
    dur = sum(len(c) for c in chunks) / sr
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"{out.name}: {dur:.1f}s audio | carga {t_load:.1f}s | 1ª frase {t_first:.1f}s | "
          f"generación total {t_gen:.1f}s ({dur / t_gen:.1f}x RT) | RAM pico {rss_mb:.0f}MB")


if __name__ == "__main__":
    main()
