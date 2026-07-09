#!/usr/bin/env python3
"""Cerebro del asistente de voz: enruta la pregunta (stdin) a mmx y responde hablando.

Acciones: chat (responde directo), search (web + resumen), music, image,
play (reproduce una creación del catálogo sin regenerar), open (abre carpeta
o archivo). Cada interacción queda en generated/catalog.jsonl; el router
recibe el catálogo y las carpetas conocidas para resolver "la cumbia del café"
o "los screenshots" a una ruta concreta.

Las etapas actualizan la notificación de progreso del daemon (id 43121) y
hablan con speak.py (Kokoro local). Corre en el grupo de procesos del daemon:
Ctrl+Alt+V / "Detener todo" lo interrumpe entero.
"""
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
GENERATED = HERE / "generated"
# ponytail: catálogo JSONL; SQLite cuando no quepa en el prompt del router
CATALOG = GENERATED / "catalog.jsonl"
HISTORY = GENERATED / "history.json"
HISTORY_TTL = 600  # s sin hablar → conversación nueva
MMX = str(Path.home() / ".nvm/versions/node/v22.19.0/bin/mmx")
SPEAK = str(HERE / "speak.py")

ROUTER = """Eres el enrutador de un asistente de voz en español. Devuelve SOLO un JSON sin markdown:
{"action":"chat|search|music|image|play|open|ask","prompt":"...","file":"...","reply":"..."}
- search: actualidad, noticias, clima, horarios, eventos, datos locales o que cambian con el tiempo. prompt = consulta de búsqueda.
- music: pide CREAR una canción o música nueva. prompt = descripción del estilo. reply = aviso corto de que empiezas a generarla y que tardará un par de minutos.
- image: pide CREAR una imagen o dibujo nuevo. prompt = descripción detallada. reply = aviso corto.
- play: pide reproducir/escuchar algo que ya está en el catálogo. file = ruta exacta del catálogo. reply = aviso corto.
- open: pide ver/abrir una carpeta conocida o un archivo del catálogo. file = ruta exacta. reply = aviso corto.
- ask: la petición es ambigua y te falta UN dato para proceder (qué deporte, qué estilo, cuál de varios). reply = la pregunta, corta y directa.
- chat: todo lo demás. reply = la respuesta hablada: máximo cuatro frases, sin markdown, sin listas, sin URLs.
Si piden reproducir/ver algo que NO está en el catálogo, usa music/image/chat según corresponda.
La conversación reciente manda: si el mensaje extiende o corrige la petición anterior ("también…", "agrega…", "mejor que sea…"), combina todo en un prompt completo y autónomo. Si responde a una pregunta que tú hiciste, ejecuta ya la acción original con ese dato.
Hoy es {date}.

Conversación reciente:
{history}

Carpetas conocidas:
{folders}

Catálogo de creaciones (fecha | tipo | descripción | ruta):
{catalog}"""


def notify(title, body):
    subprocess.run(
        ["notify-send", "-r", "43121", "-a", "simple-stt", "-t", "8000", title, body],
        check=False,
    )


def speak(text):
    notify("Simple STT 🔊", text)
    subprocess.run([SPEAK, text], check=False)


def mmx(*args, timeout=300):
    r = subprocess.run(
        [MMX, *args, "--quiet"], capture_output=True, text=True, timeout=timeout
    )
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
    return r.stdout.strip()


def chat(system, message):
    return mmx("text", "chat", "--system", system, "--message", message)


def load_history():
    try:
        h = json.loads(HISTORY.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    cutoff = datetime.now().timestamp() - HISTORY_TTL
    return [t for t in h if t.get("ts", 0) > cutoff][-12:]


def remember(history, role, content):
    history.append({"role": role, "content": content, "ts": datetime.now().timestamp()})
    HISTORY.write_text(json.dumps(history, ensure_ascii=False))


def log_entry(**kw):
    kw["ts"] = datetime.now().isoformat(timespec="seconds")
    with open(CATALOG, "a") as f:
        f.write(json.dumps(kw, ensure_ascii=False) + "\n")


def catalog_lines(n=50):
    try:
        lines = CATALOG.read_text().splitlines()
    except FileNotFoundError:
        return "(vacío)"
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("file"):
            desc = e.get("prompt") or e.get("question", "")
            out.append(f'{e.get("ts", "")[:10]} | {e.get("action")} | {desc} | {e["file"]}')
    return "\n".join(out[-n:]) or "(vacío)"


def known_folders():
    folders = {}
    for key, name in [
        ("DOWNLOAD", "descargas"), ("DOCUMENTS", "documentos"),
        ("PICTURES", "imágenes"), ("MUSIC", "música"),
        ("VIDEOS", "vídeos"), ("DESKTOP", "escritorio"),
    ]:
        p = subprocess.run(["xdg-user-dir", key], capture_output=True, text=True).stdout.strip()
        if p and p != str(Path.home()):
            folders[name] = p
    pics = folders.get("imágenes")
    if pics:
        for sub in ("Screenshots", "Capturas", "Capturas de pantalla"):
            sp = Path(pics) / sub
            if sp.is_dir():
                folders["screenshots / capturas de pantalla"] = str(sp)
                break
    folders["creaciones del asistente (generated)"] = str(GENERATED)
    return "\n".join(f"- {k}: {v}" for k, v in folders.items())


def main():
    question = sys.stdin.read().strip()
    if not question:
        sys.exit("sin pregunta")
    GENERATED.mkdir(exist_ok=True)

    history = load_history()
    hist_text = "\n".join(f'{t["role"]}: {t["content"]}' for t in history) or "(nueva)"
    system = (ROUTER
              .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
              .replace("{folders}", known_folders())
              .replace("{catalog}", catalog_lines())
              .replace("{history}", hist_text))
    # el turno del usuario se guarda ya: sobrevive aunque interrumpan lo demás
    remember(history, "usuario", question)
    raw = chat(system, question)
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        r = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        r = {}
    action = r.get("action", "chat")
    prompt = r.get("prompt") or question
    reply = r.get("reply") or raw
    file = r.get("file", "")
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"

    if action == "search":
        notify("Simple STT 🔎", f"Buscando: {prompt}")
        results = mmx("search", "query", "--q", prompt, "--output", "json")[:2500]
        answer = chat(
            "Asistente de voz. Responde en español usando estos resultados de búsqueda: "
            "máximo cuatro frases habladas, sin markdown, sin listas, sin URLs. "
            "Empieza con 'Según la web,'.",
            f"{question}\n\nResultados: {results}",
        )
        speak(answer or "La búsqueda no devolvió nada.")
        remember(history, "asistente", answer or "búsqueda sin resultados")
        log_entry(action=action, question=question, prompt=prompt, reply=answer)
    elif action == "music":
        speak(reply)
        out = GENERATED / f"cancion_{stamp}.mp3"
        notify("Simple STT 🎵", "Generando música… (~2 min)")
        mmx("music", "generate", "--prompt", prompt, "--lyrics-optimizer",
            "--out", str(out), timeout=600)
        if out.exists():
            log_entry(action=action, question=question, prompt=prompt, file=str(out))
            remember(history, "asistente", f"Generé la canción ({prompt}) en {out.name}")
            speak("Lista la canción. La reproduzco.")
            subprocess.run(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(out)],
                check=False,
            )
        else:
            speak("Falló la generación de la canción.")
    elif action == "image":
        speak(reply)
        out = GENERATED / f"imagen_{stamp}.jpg"
        notify("Simple STT 🖼️", "Generando imagen…")
        mmx("image", "generate", "--prompt", prompt, "--out", str(out))
        if out.exists():
            log_entry(action=action, question=question, prompt=prompt, file=str(out))
            remember(history, "asistente", f"Generé la imagen ({prompt}) en {out.name}")
            speak("Lista la imagen. Te la muestro.")
            subprocess.run(["xdg-open", str(out)], check=False)
        else:
            speak("Falló la generación de la imagen.")
    elif action == "play":
        f = Path(file)
        if f.is_file():
            speak(reply)
            subprocess.run(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(f)],
                check=False,
            )
            log_entry(action=action, question=question, file=str(f))
            remember(history, "asistente", f"Reproduje {f.name}")
        else:
            speak("No encuentro ese audio en el catálogo.")
    elif action == "open":
        f = Path(file)
        if f.exists():
            speak(reply)
            subprocess.run(["xdg-open", str(f)], check=False)
            log_entry(action=action, question=question, file=str(f))
            remember(history, "asistente", f"Abrí {f}")
        else:
            speak("No encuentro esa ruta.")
    elif action == "ask":
        speak(reply)
        remember(history, "asistente", reply)
    else:
        speak(reply if reply else "No tengo respuesta.")
        remember(history, "asistente", reply)
        log_entry(action="chat", question=question, reply=reply)


if __name__ == "__main__":
    main()
