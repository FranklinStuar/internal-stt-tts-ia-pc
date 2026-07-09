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
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
GENERATED = HERE / "generated"
# ponytail: catálogo JSONL; SQLite cuando no quepa en el prompt del router
CATALOG = GENERATED / "catalog.jsonl"
HISTORY = GENERATED / "history.json"
# conversaciones caducadas, retomables desde la ventana (chat.py)
CONVERSATIONS = GENERATED / "conversations"
HISTORY_TTL = 300  # 5 min sin hablar → conversación nueva (la vieja, al historial)
MMX = str(Path.home() / ".nvm/versions/node/v22.19.0/bin/mmx")
SPEAK = str(HERE / "speak.py")
# rápido sin thinking para conversar; el profundo solo refina prompts creativos
FAST_MODEL = "MiniMax-M2.7-highspeed"
DEEP_MODEL = "MiniMax-M3"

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


OSD_FIFO = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "simple-stt-osd.fifo"


def notify(title, body):
    try:  # widget OSD del daemon; sin lector (ENXIO) se ignora
        fd = os.open(OSD_FIFO, os.O_WRONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "w") as f:
            f.write(f"8000|{title}|{body}".replace("\n", " ") + "\n")
    except OSError:
        pass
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


def chat(system, message, model=FAST_MODEL):
    return mmx("text", "chat", "--model", model, "--system", system,
               "--message", message)


def refine_in_background(kind, prompt):
    """Lanza a M3 a enriquecer el prompt creativo; se recoge tras hablar el aviso."""
    box = {}

    def work():
        box["p"] = chat(
            f"Eres experto en prompts de generación de {kind}. Reescribe la petición "
            "como un prompt rico y concreto en inglés (género/estilo, ánimo, "
            "instrumentación o composición, detalles). Devuelve SOLO el prompt.",
            prompt,
            model=DEEP_MODEL,
        )

    t = threading.Thread(target=work)
    t.start()
    return lambda: (t.join(timeout=90), box.get("p"))[1]


def load_history():
    try:
        h = json.loads(HISTORY.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    cutoff = datetime.now().timestamp() - HISTORY_TTL
    live = [t for t in h if t.get("ts", 0) > cutoff]
    if h and not live:
        archive_conversation(h)  # caducó entera → al historial retomable
    return live[-12:]


def archive_conversation(turns):
    """Guarda la conversación en conversations/. El nombre sale del ts del
    último turno → archivar la misma conversación dos veces no duplica."""
    CONVERSATIONS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(turns[-1].get("ts", 0)).strftime("%Y%m%d_%H%M%S")
    (CONVERSATIONS / f"{stamp}.json").write_text(
        json.dumps(turns, ensure_ascii=False)
    )
    # si la conversación viva tenía alias (chat.py), el alias la sigue al archivo
    names_file = GENERATED / "conv-names.json"
    try:
        names = json.loads(names_file.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        names = {}
    if names.get("active"):
        names[stamp] = names.pop("active")
        names_file.write_text(json.dumps(names, ensure_ascii=False))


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
        # primero al historial: la ventana de conversación lo muestra antes
        # de que empiece el audio (da tiempo a detener si no interesa)
        remember(history, "asistente", answer or "búsqueda sin resultados")
        log_entry(action=action, question=question, prompt=prompt, reply=answer)
        speak(answer or "La búsqueda no devolvió nada.")
    elif action == "music":
        remember(history, "asistente", reply)  # visible en la ventana ya
        get_refined = refine_in_background("música", prompt)  # M3 piensa…
        speak(reply)                                          # …mientras hablamos
        out = GENERATED / f"cancion_{stamp}.mp3"
        notify("Simple STT 🎵", "Generando música… (~2 min)")
        mmx("music", "generate", "--prompt", get_refined() or prompt,
            "--lyrics-optimizer", "--out", str(out), timeout=600)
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
        remember(history, "asistente", reply)  # visible en la ventana ya
        get_refined = refine_in_background("imágenes", prompt)  # M3 piensa…
        speak(reply)                                            # …mientras hablamos
        out = GENERATED / f"imagen_{stamp}.jpg"
        notify("Simple STT 🖼️", "Generando imagen…")
        mmx("image", "generate", "--prompt", get_refined() or prompt,
            "--out", str(out))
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
        remember(history, "asistente", reply)
        speak(reply)
    else:
        remember(history, "asistente", reply)
        log_entry(action="chat", question=question, reply=reply)
        speak(reply if reply else "No tengo respuesta.")


if __name__ == "__main__":
    main()
