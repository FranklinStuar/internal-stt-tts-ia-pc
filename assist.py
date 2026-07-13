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
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import report
from log import get_logger

log = get_logger("assist")

HERE = Path(__file__).parent
GENERATED = HERE / "generated"
# ponytail: catálogo JSONL; SQLite cuando no quepa en el prompt del router
CATALOG = GENERATED / "catalog.jsonl"
HISTORY = GENERATED / "history.json"
# datos extraídos de capturas: un markdown por lectura, indexado en el catálogo
NOTES = GENERATED / "notas"
# conversaciones caducadas, retomables desde la ventana (chat.py)
CONVERSATIONS = GENERATED / "conversations"
HISTORY_TTL = 300  # 5 min sin hablar → conversación nueva (la vieja, al historial)
MMX = str(Path.home() / ".nvm/versions/node/v22.19.0/bin/mmx")
SPEAK = str(HERE / "speak.py")
# rápido sin thinking para conversar; el profundo solo refina prompts creativos
FAST_MODEL = "MiniMax-M3"
DEEP_MODEL = "MiniMax-M3"

# detectar "1920x1080" / "1920×1080" en el prompt → se pasa a mmx como --width/--height
_DIM_RE = re.compile(r"(\d{3,4})\s*[xX×]\s*(\d{3,4})")
# detectar "1920px" / "1920 pixeles" / "1920 píxeles" → solo ancho, mmx decide alto
_WIDTH_RE = re.compile(r"(\d{3,4})\s*(?:px|p[ií]xeles|pixeles)", re.I)

ROUTER = """Eres el enrutador de un asistente de voz en español. Devuelve SOLO un JSON sin markdown:
{"action":"chat|search|research|music|image|play|open|logs|look|recall|ask","prompt":"...","file":"...","format":"...","reply":"..."}
- search: dato rápido y puntual (clima, hora, un precio, una noticia). prompt = consulta de búsqueda. Se responde hablando en pocas frases.
- research: pide INVESTIGAR a fondo, un informe, un análisis, comparar opciones, o "investiga/averigua en detalle sobre X". prompt = tema a investigar. reply = aviso corto de que vas a investigar y tarda un momento. format = "web" si pide el resultado "en web"/"como página"/"en html"; si no, "pdf". A diferencia de search, hace varias búsquedas y genera un informe visual (PDF + HTML con gráficas y diagramas).
- music: pide CREAR una canción o música nueva. prompt = descripción del estilo. reply = aviso corto de que empiezas a generarla y que tardará un par de minutos.
- image: pide CREAR una imagen o dibujo nuevo. prompt = descripción detallada. reply = aviso corto.
- play: pide reproducir/escuchar algo que ya está en el catálogo. file = ruta exacta del catálogo. reply = aviso corto.
- open: pide ver/abrir una carpeta conocida o un archivo del catálogo. file = ruta exacta. reply = aviso corto.
- look: pide LEER lo que hay en pantalla o en una captura: "mira la captura", "qué dice esta pantalla", "sácame los datos de esa tabla", "captura esta zona y apúntame los totales". prompt = qué datos extraer (si no lo dice, "todos los datos y textos de la imagen"). reply = aviso corto. file = ruta de la imagen SOLO si el usuario nombra una del catálogo; si no, vacío.
  format = "region" si el usuario quiere ELEGIR/MARCAR/SELECCIONAR una parte de la pantalla, o pide capturar "solo" una zona, "una parte", "un trozo", "los subtítulos", "el pie de la imagen", "lo de abajo/arriba/la derecha", o dice "captura" en presente (aún no la ha hecho) → se abre el selector de región y él marca el área.
  format = "last" si se refiere a una captura que YA hizo ("la última captura", "la que acabo de hacer", "esa imagen").
  Ante la duda, "region": es mejor dejarle marcar la zona que leer la pantalla entera.
- notes: pide VER/REVISAR todo lo guardado de las capturas: "muéstrame la tabla", "qué tienes guardado", "abre las notas", "quiero revisar todo lo que has leído". Abre una tabla con todas las lecturas. reply = aviso corto.
- forget: pide BORRAR la ÚLTIMA lectura de captura: "borra la última captura", "elimina lo que acabas de guardar", "olvida esa lectura", "no la quiero aquí". reply = aviso corto.
- recall: pregunta por datos que ya se leyeron de capturas anteriores: "cuánto era el total de la factura de ayer", "qué decía la pantalla del cliente X", "búscame el RUC que apunté". prompt = la pregunta. Se responde con las notas guardadas.
- logs: el usuario pregunta por qué falló o no funcionó algo, qué salió mal, el origen de un error, pide revisar los registros/logs, o pide MÁS DETALLES de un error del que le acabas de hablar. No lleva prompt; el handler lee los logs y explica.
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
    """Envuelve el CLI mmx. Devuelve stdout (vacío en error). Nunca tira excepción;
    todo fallo queda en logs/assist.log + stderr."""
    log.debug("mmx argv=%s timeout=%ss", list(args), timeout)
    try:
        r = subprocess.run(
            [MMX, *args, "--quiet"], capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError as e:
        log.error("mmx binary no encontrado en %s: %s", MMX, e)
        return ""
    except subprocess.TimeoutExpired:
        log.error("mmx TIMEOUT tras %ss · argv[0:3]=%s", timeout, list(args)[:3])
        return ""
    except Exception as e:
        log.exception("mmx crasheó inesperado · argv[0:3]=%s · %s", list(args)[:3], e)
        return ""
    if r.returncode != 0:
        log.warning("mmx exit=%d · argv[0:3]=%s · stderr=%s",
                    r.returncode, list(args)[:3], r.stderr.strip()[:500])
    return r.stdout.strip()


# Tope de tokens para respuestas HABLADAS: acota el tiempo de generación (mmx no
# streamea en pipe, así que speak() no arranca hasta terminar el LLM). ~4-5 frases.
# ponytail: cap duro porque el "máximo cuatro frases" del prompt M3 lo ignora a veces.
SPOKEN_MAX_TOKENS = 260


def chat(system, message, model=FAST_MODEL, max_tokens=None):
    args = ["text", "chat", "--model", model, "--system", system,
            "--message", message]
    if max_tokens:
        args += ["--max-tokens", str(max_tokens)]
    return mmx(*args)


def read_logs(max_chars=3500):
    """Cola de los logs para diagnosticar fallos. Solo guardan WARNING/ERROR, así
    que todo es señal. Log más reciente primero; corta cada uno y respeta el tope."""
    logs = sorted((HERE / "logs").glob("*.log"),
                  key=lambda f: f.stat().st_mtime, reverse=True)
    out, used = [], 0
    for f in logs:
        try:
            txt = f.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not txt:
            continue
        block = f"=== {f.name} ===\n{txt[-1500:]}"[: max_chars - used]
        out.append(block)
        used += len(block)
        if used >= max_chars:
            break
    return "\n\n".join(out) or "(logs vacíos)"


_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def hoy_es(con_hora=False):
    """Fecha de hoy en español, sin depender del locale del sistema.
    con_hora=True añade la hora local (para datos en vivo: clima, marcadores)."""
    n = datetime.now()
    fecha = f"{n.day} de {_MESES[n.month - 1]} de {n.year}"
    return f"{fecha}, {n:%H:%M}" if con_hora else fecha


def _subqueries(question):
    """M3 parte la pregunta en 2-4 búsquedas web concretas. Fallback: [question]."""
    today = hoy_es(con_hora=True)
    raw = chat(
        "Divide esta pregunta de investigación en 2 a 4 búsquedas web concretas y "
        "complementarias. Devuelve SOLO un array JSON de strings, sin markdown.\n"
        f"Hoy es {today}. Si la pregunta depende del tiempo (resultados, precios, "
        "noticias, eventos, 'hoy', 'último', 'reciente'), incluye el mes y año actuales "
        "en las búsquedas para forzar información fresca.",
        question, model=DEEP_MODEL)
    m = re.search(r"\[.*\]", raw, re.S)
    try:
        qs = json.loads(m.group(0)) if m else []
    except json.JSONDecodeError:
        qs = []
    qs = [q.strip() for q in qs if isinstance(q, str) and q.strip()][:4]
    return qs or [question]


REPORT_SYS = (
    "Eres analista de investigación. Con los resultados de búsqueda redacta un "
    "informe en español en MARKDOWN, con esta estructura exacta:\n"
    "# Título del informe\n"
    "Un párrafo de resumen ejecutivo.\n\n"
    "## Sección (incluye entre 3 y 6 secciones)\n"
    "Texto en párrafos. Usa listas numeradas para pasos secuenciales.\n"
    "Cuando haya datos numéricos comparables, inserta un bloque (JSON válido en "
    "una sola línea):\n"
    '```chart\n{"type":"bar","title":"...","labels":["A","B"],"datasets":[{"label":"...","data":[1,2]}]}\n```\n'
    "Para procesos, flujos o arquitecturas, inserta un diagrama:\n"
    "```mermaid\ngraph TD; A[Inicio]-->B[Fin];\n```\n"
    "## Conclusión\n"
    "Texto de cierre.\n\n"
    "Fuentes: fuente1, fuente2\n\n"
    "Cita datos concretos de los resultados, no inventes. Solo el bloque chart "
    "es JSON; todo lo demás es texto normal.\n"
    "Usa SOLO la información de los resultados, nunca tu memoria: si un dato "
    "contradice la fecha de hoy o parece viejo, descártalo o avísalo. Prioriza "
    "lo más reciente (mira el campo 'date' de cada resultado) e indica la fecha "
    "de los datos clave. No des por hecho ningún año: usa el de los resultados."
)


def _build_report_data(question, dossier):
    """M3 sintetiza el dossier en markdown; report.parse_report lo estructura.
    Robusto: la prosa nunca se parsea como JSON."""
    today = hoy_es()
    raw = chat(REPORT_SYS,
               f"Hoy es {today}.\nPregunta: {question}\n\nResultados:\n" + "\n\n".join(dossier),
               model=DEEP_MODEL)
    data = report.parse_report(raw, fallback_title=question[:80])
    if not data.get("sections"):
        data["sections"] = [{"heading": "Hallazgos", "body": raw}]
    return data


def refine_in_background(kind, prompt):
    """Lanza a M3 a enriquecer el prompt creativo; se recoge tras hablar el aviso."""
    box = {}

    def work():
        try:
            box["p"] = chat(
                f"Eres experto en prompts de generación de {kind}. Reescribe la petición "
                "como un prompt rico y concreto en inglés (género/estilo, ánimo, "
                "instrumentación o composición, detalles). Devuelve SOLO el prompt.",
                prompt,
                model=DEEP_MODEL,
            )
        except Exception as e:
            log.exception("refine_in_background(%s) crasheó: %s", kind, e)

    t = threading.Thread(target=work)
    t.start()
    return lambda: (t.join(timeout=90), box.get("p"))[1]


# mmx rechaza prompts >1500 chars → cortamos con margen antes de llamar
PROMPT_MAX_CHARS = 1450


def safe_prompt(*prompts):
    """Devuelve el primer prompt no vacío truncado a PROMPT_MAX_CHARS y loguea si recorta."""
    for p in prompts:
        if p and p.strip():
            if len(p) > PROMPT_MAX_CHARS:
                trunc = p[:PROMPT_MAX_CHARS].rstrip()
                log.warning(
                    "prompt truncado · %d → %d chars · primeros 80=%r",
                    len(p), len(trunc), trunc[:80]
                )
                return trunc
            return p
    return ""


def detect_image_size(*prompts):
    """Si algún prompt pide tamaño concreto, devuelve (w, h|none, args). Si no, None.

    mmx ignora el "1920px" textual en el prompt y siempre devuelve 1024x1024;
    hay que pasárselo como --width/--height explícitos.
    """
    for p in prompts:
        if not p:
            continue
        m = _DIM_RE.search(p)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            # mmx requiere múltiplos de 8, rango [512, 2048]
            if w % 8 == 0 and h % 8 == 0 and 256 <= w <= 2048 and 256 <= h <= 2048:
                return w, h, ["--width", str(w), "--height", str(h)]
        m = _WIDTH_RE.search(p)
        if m:
            w = int(m.group(1))
            if w % 8 == 0 and 512 <= w <= 2048:
                return w, None, ["--width", str(w)]
    return None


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


# captura más nueva que esto = "la que acabo de hacer"; más vieja, se pide una nueva
SHOT_MAX_AGE = 600  # 10 min
SHOT_EXTS = (".png", ".jpg", ".jpeg", ".webp")


MACOS = sys.platform == "darwin"


def shots_dir():
    """Dónde caen las capturas del sistema. macOS: Escritorio (o la ruta que el
    usuario haya puesto en com.apple.screencapture). Linux: carpeta de imágenes."""
    if MACOS:
        loc = subprocess.run(["defaults", "read", "com.apple.screencapture", "location"],
                             capture_output=True, text=True).stdout.strip()
        d = Path(loc).expanduser() if loc else Path.home() / "Desktop"
        return d if d.is_dir() else None
    pics = subprocess.run(["xdg-user-dir", "PICTURES"],
                          capture_output=True, text=True).stdout.strip()
    return Path(pics) if pics and pics != str(Path.home()) else None


def latest_screenshot(folder=None, max_age=SHOT_MAX_AGE, now=None):
    """Captura reciente de la carpeta de screenshots (o None si no hay o es vieja)."""
    folder = folder or shots_dir()
    if not folder:
        return None
    folder = Path(folder)
    shots = [p for p in folder.rglob("*")
             if p.suffix.lower() in SHOT_EXTS and p.is_file()]
    if not shots:
        return None
    newest = max(shots, key=lambda p: p.stat().st_mtime)
    age = (now or time.time()) - newest.stat().st_mtime
    return newest if age <= max_age else None


def grab_region(out):
    """Selector de región del sistema (bloquea hasta que el usuario marca la zona).
    macOS: screencapture -i (necesita permiso de Grabación de pantalla).
    Linux/KDE: spectacle. Devuelve la ruta, o None si canceló o falló."""
    cmd = (["screencapture", "-i", "-x", str(out)] if MACOS
           else ["spectacle", "-b", "-n", "-r", "-o", str(out)])
    try:
        subprocess.run(cmd, check=False, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        log.error("captura de región falló (%s): %s", cmd[0], e)
        return None
    # cancelar deja el archivo sin crear (macOS) o vacío (spectacle)
    return out if out.exists() and out.stat().st_size else None


VISION_SYS = (
    "Extrae la información de esta captura de pantalla en español. Transcribe los "
    "datos TAL CUAL aparecen (nombres, cifras, fechas, códigos, totales), sin "
    "inventar ni redondear. Si hay una tabla, devuélvela como tabla markdown. "
    "No describas el diseño ni los colores; solo los datos.\n"
    "Lo que se necesita: "
)


def vision(image, prompt):
    """VLM de MiniMax sobre una imagen. Devuelve el texto extraído ('' si falla)."""
    raw = mmx("vision", "describe", "--image", str(image),
              "--prompt", VISION_SYS + prompt, timeout=180)
    try:  # vision responde JSON aunque el resto de comandos den texto plano
        return json.loads(raw).get("content", "").strip()
    except json.JSONDecodeError:
        return raw


def read_notes(max_chars=6000):
    """Notas de capturas, más recientes primero, hasta llenar el tope."""
    notes = sorted(NOTES.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
    out, used = [], 0
    for f in notes:
        block = f.read_text(encoding="utf-8", errors="replace")[: max_chars - used]
        out.append(block)
        used += len(block)
        if used >= max_chars:
            break
    return "\n\n---\n\n".join(out) or "(no hay notas guardadas)"


# Frases exactas que mandan los botones del tray: acción directa, sin router.
SHORTCUTS = {
    "/look": {"action": "look", "format": "region",
              "prompt": "todos los datos y textos de la imagen"},
    "/notas": {"action": "notes"},
}


def note_rows():
    """Lecturas guardadas, más recientes primero: (fecha, petición, imagen, nota, datos)."""
    rows = []
    try:
        lines = CATALOG.read_text().splitlines()
    except FileNotFoundError:
        return rows
    for line in lines:
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("action") != "look":
            continue
        note = Path(e.get("file", ""))
        if not note.is_file():  # borrada: no la muestres
            continue
        body = note.read_text(encoding="utf-8", errors="replace")
        # el cuerpo va tras la cabecera que escribe save_note (# fecha / Petición / Captura)
        datos = body.split("\n\n", 2)[-1].strip()
        rows.append((e.get("ts", "")[:16].replace("T", " "), e.get("question", ""),
                     e.get("image", ""), str(note), datos))
    rows.reverse()
    return rows


def notes_index():
    """Tabla HTML con todo lo leído. Devuelve la ruta (None si no hay nada)."""
    rows = note_rows()
    if not rows:
        return None
    def esc(s):
        return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    trs = "\n".join(
        f"<tr><td class=f>{esc(ts)}</td><td>{esc(q)}</td>"
        f"<td><a href='file://{esc(img)}'>ver captura</a></td>"
        f"<td><pre>{esc(datos)}</pre></td>"
        f"<td><a href='file://{esc(note)}'>nota</a></td></tr>"
        for ts, q, img, note, datos in rows)
    html = f"""<!doctype html><meta charset=utf-8><title>Lecturas guardadas</title>
<style>body{{font:15px system-ui;margin:2rem;background:#faf9f7;color:#1a1a1a}}
h1{{font-size:1.4rem}}table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #ddd;padding:.5rem .6rem;vertical-align:top;text-align:left}}
th{{background:#eee}}td.f{{white-space:nowrap;color:#666}}
pre{{margin:0;white-space:pre-wrap;font:13px ui-monospace;max-height:22rem;overflow:auto}}
@media(prefers-color-scheme:dark){{body{{background:#1b1b1b;color:#eee}}
th{{background:#2a2a2a}}th,td{{border-color:#444}}a{{color:#8ab4f8}}}}</style>
<h1>Lecturas guardadas ({len(rows)})</h1>
<table><tr><th>Fecha</th><th>Petición</th><th>Captura</th><th>Datos extraídos</th><th></th></tr>
{trs}</table>"""
    out = NOTES / "index.html"
    NOTES.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out


def forget_last():
    """Borra la última lectura (nota + línea del catálogo). Devuelve la nota borrada."""
    rows = note_rows()
    if not rows:
        return None
    note = Path(rows[0][3])
    note.unlink(missing_ok=True)
    kept = [l for l in CATALOG.read_text().splitlines()
            if l.strip() and json.loads(l).get("file") != str(note)]
    CATALOG.write_text("\n".join(kept) + "\n")
    return note


def save_note(stamp, question, image, text):
    NOTES.mkdir(parents=True, exist_ok=True)
    note = NOTES / f"nota_{stamp}.md"
    note.write_text(
        f"# {hoy_es(con_hora=True)}\n\nPetición: {question}\nCaptura: {image}\n\n{text}\n",
        encoding="utf-8")
    return note


def main():
    question = sys.stdin.read().strip()
    if not question:
        sys.exit("sin pregunta")
    GENERATED.mkdir(exist_ok=True)
    log.info("asistente arranca · pregunta=%r", question[:200])

    history = load_history()
    hist_text = "\n".join(f'{t["role"]}: {t["content"]}' for t in history) or "(nueva)"
    try:
        folders = known_folders()
    except Exception as e:
        log.exception("known_folders crasheó: %s", e)
        folders = ""
    system = (ROUTER
              .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
              .replace("{folders}", folders)
              .replace("{catalog}", catalog_lines())
              .replace("{history}", hist_text))
    # el turno del usuario se guarda ya: sobrevive aunque interrumpan lo demás
    remember(history, "usuario", question)
    raw = ""
    if question in SHORTCUTS:
        # botón del tray: ya sabemos qué quiere, saltarse el router (ahorra ~4s
        # de LLM antes de abrir el selector de región)
        r = SHORTCUTS[question]
        log.info("atajo %s → %s", question, r["action"])
    else:
        raw = chat(system, question, max_tokens=SPOKEN_MAX_TOKENS)
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            r = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError as e:
            log.error("router JSON inválido · raw=%r · %s", raw[:300], e)
            r = {}
    action = r.get("action", "chat")
    prompt = r.get("prompt") or question
    reply = r.get("reply") or raw
    file = r.get("file", "")
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    log.info("router → action=%s prompt=%r", action, prompt[:200])

    if action == "search":
        notify("Simple STT 🔎", f"Buscando: {prompt}")
        results = mmx("search", "query", "--q", prompt, "--output", "json")[:2500]
        if not results:
            log.error("search sin resultados · prompt=%r", prompt)
        answer = chat(
            "Asistente de voz. Responde en español usando SOLO estos resultados de "
            "búsqueda, nunca tu memoria: máximo cuatro frases habladas, sin markdown, "
            "sin listas, sin URLs. Prioriza lo más reciente y descarta datos que "
            "contradigan la fecha de hoy. Empieza con 'Según la web,'.",
            f"Hoy es {hoy_es(con_hora=True)}.\n{question}\n\nResultados: {results}",
            max_tokens=SPOKEN_MAX_TOKENS,
        )
        # primero al historial: la ventana de conversación lo muestra antes
        # de que empiece el audio (da tiempo a detener si no interesa)
        remember(history, "asistente", answer or "búsqueda sin resultados")
        log_entry(action=action, question=question, prompt=prompt, reply=answer)
        speak(answer or "La búsqueda no devolvió nada.")
    elif action == "research":
        fmt = (r.get("format") or "pdf").lower()
        notify("Simple STT 🔬", f"Investigando: {prompt}")
        remember(history, "asistente", reply or "Investigando, dame un momento.")
        speak(reply or "Investigando, dame un momento.")
        subqs = _subqueries(prompt)
        log.info("research · format=%s · subconsultas=%s", fmt, subqs)
        # búsquedas en paralelo: ~1.7s cada una, en serie sumaban 5-7s
        def _buscar(q):
            return q, mmx("search", "query", "--q", q, "--output", "json")[:3000]

        dossier = []
        with ThreadPoolExecutor(max_workers=len(subqs)) as pool:
            for q, res in pool.map(_buscar, subqs):
                if res:
                    dossier.append(f"### {q}\n{res}")
        if not dossier:
            log.error("research sin resultados · prompt=%r", prompt)
            speak("No encontré información para investigar eso.")
        else:
            data = _build_report_data(question, dossier)
            html_path, pdf_path = report.save_report(data, stamp)
            # web = HTML interactivo; por defecto PDF (fallback a HTML si Chrome falló)
            target = html_path if fmt == "web" else (pdf_path or html_path)
            subprocess.run(["xdg-open", str(target)], check=False)  # abre mientras resumo
            spoken = chat(
                "Resume en máximo tres frases cortas, español hablado, sin markdown "
                "ni listas ni URLs, qué encontraste. Empieza con 'Según mi investigación,'.",
                json.dumps({"title": data.get("title"), "summary": data.get("summary"),
                            "conclusion": data.get("conclusion")}, ensure_ascii=False),
                max_tokens=SPOKEN_MAX_TOKENS)
            remember(history, "asistente", spoken or f"Informe en {target.name}")
            log_entry(action="research", question=question, prompt=prompt,
                      file=str(pdf_path or html_path), html=str(html_path))
            speak(spoken or f"Informe listo: {target.name}.")
    elif action == "music":
        remember(history, "asistente", reply)  # visible en la ventana ya
        get_refined = refine_in_background("música", prompt)  # M3 piensa…
        speak(reply)                                          # …mientras hablamos
        out = GENERATED / f"cancion_{stamp}.mp3"
        notify("Simple STT 🎵", "Generando música… (~2 min)")
        refined = get_refined() or prompt
        final_prompt = safe_prompt(refined, prompt)
        log.info("music · prompt_final=%d chars · out=%s", len(final_prompt), out)
        mmx("music", "generate", "--prompt", final_prompt,
            "--lyrics-optimizer", "--out", str(out), timeout=600)
        if out.exists():
            size = out.stat().st_size
            if size == 0:
                log.error("music archivo VACÍO · out=%s", out)
                speak("Falló la generación de la canción.")
            else:
                log.info("music OK · %s (%d bytes)", out, size)
                log_entry(action=action, question=question, prompt=prompt, file=str(out))
                remember(history, "asistente", f"Generé la canción ({prompt}) en {out.name}")
                speak("Lista la canción. La reproduzco.")
                subprocess.run(
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(out)],
                    check=False,
                )
        else:
            log.error("music NO generada · prompt_refinado=%r · esperado=%s",
                      refined[:300], out)
            speak("Falló la generación de la canción.")
    elif action == "image":
        remember(history, "asistente", reply)  # visible en la ventana ya
        get_refined = refine_in_background("imágenes", prompt)  # M3 piensa…
        speak(reply)                                            # …mientras hablamos
        refined = get_refined() or prompt
        final_prompt = safe_prompt(refined, prompt)
        out = GENERATED / f"imagen_{stamp}.jpg"

        # si el usuario pidió tamaño concreto (1920px, 1920x1080) lo pasamos a mmx;
        # si no, mmx decide y casi siempre devuelve 1024x1024
        size = detect_image_size(refined, prompt)
        size_args = size[2] if size else []
        if size:
            log.info("image tamaño detectado: %sx%s · args=%s",
                     size[0], size[1] or "auto", size_args)
            notify(f"Simple STT 🖼️ {size[0]}px", "Generando imagen…")
        else:
            notify("Simple STT 🖼️", "Generando imagen…")

        log.info("image · prompt_final=%d chars · out=%s", len(final_prompt), out)
        mmx("image", "generate", "--prompt", final_prompt,
            "--out", str(out), *size_args)
        if out.exists():
            with open(out, "rb") as f:
                head = f.read(3)
            size_bytes = out.stat().st_size
            if head != b"\xff\xd8\xff":
                log.error("image archivo NO es JPEG · out=%s head=%r size=%d",
                          out, head, size_bytes)
                speak("Falló la generación de la imagen.")
                remember(history, "asistente", f"Falló la imagen: archivo inválido ({out.name})")
            elif size_bytes < 1024:
                log.warning("image archivo MUY pequeño · out=%s size=%d",
                            out, size_bytes)
                speak("La imagen salió rara. Te la muestro igual.")
                log_entry(action=action, question=question, prompt=prompt, file=str(out))
                remember(history, "asistente", f"Generé la imagen ({prompt}) en {out.name}")
                subprocess.run(["xdg-open", str(out)], check=False)
            else:
                log.info("image OK · %s (%d bytes)", out, size_bytes)
                log_entry(action=action, question=question, prompt=prompt, file=str(out))
                remember(history, "asistente", f"Generé la imagen ({prompt}) en {out.name}")
                speak("Lista la imagen. Te la muestro.")
                subprocess.run(["xdg-open", str(out)], check=False)
        else:
            log.error("image NO generada · prompt_refinado=%r · esperado=%s",
                      refined[:300], out)
            speak("Falló la generación de la imagen.")
            remember(history, "asistente", f"Falló la imagen ({prompt}): no se creó el archivo")
    elif action == "look":
        if file and Path(file).is_file():
            shot = Path(file)
        elif (r.get("format") or "").lower() == "region":
            shot = None  # pidió marcar la zona: nunca reutilizar una captura vieja
        else:
            shot = latest_screenshot()
        if not shot:  # sin imagen fresca (o la quiso elegir): que marque la región
            notify("Simple STT ✂️", "Marca la zona que quieres que lea…")
            shot = grab_region(GENERATED / f"captura_{stamp}.png")
        if not shot:
            log.error("look sin imagen · file=%r", file)
            speak("No pude tomar la captura.")
        else:
            notify("Simple STT 👁️", f"Leyendo {shot.name}…")
            log.info("look · imagen=%s · pide=%r", shot, prompt[:120])
            text = vision(shot, prompt)
            if not text:
                log.error("look vision vacío · imagen=%s", shot)
                speak("No pude leer la captura. Pregúntame por los registros si quieres el detalle.")
                remember(history, "asistente", f"Falló la lectura de {shot.name}")
            else:
                note = save_note(stamp, question, shot, text)
                log_entry(action="look", question=question, prompt=prompt,
                          file=str(note), image=str(shot))
                remember(history, "asistente", f"Leí {shot.name}:\n{text[:1500]}")
                # ponytail: extracción corta se lee tal cual; larga, resumen hablado
                spoken = text if len(text) < 500 else chat(
                    "Resume estos datos extraídos de una captura en máximo cuatro frases, "
                    "español hablado, sin markdown ni listas. Di las cifras clave. "
                    "Termina con 'Lo guardé, pregúntame cuando quieras'.",
                    text, max_tokens=SPOKEN_MAX_TOKENS)
                speak(spoken)
    elif action == "notes":
        index = notes_index()
        if not index:
            speak("Todavía no he guardado ninguna lectura.")
        else:
            n = len(note_rows())
            subprocess.run(["xdg-open", str(index)], check=False)
            remember(history, "asistente", f"Abrí la tabla con {n} lecturas guardadas")
            speak(f"Te abro la tabla. Tengo {n} lecturas guardadas.")
    elif action == "forget":
        note = forget_last()
        if not note:
            speak("No hay ninguna lectura que borrar.")
        else:
            log.info("forget · borrada %s", note)
            remember(history, "asistente", f"Borré la última lectura ({note.name})")
            speak("Listo, borré la última lectura. La captura sigue donde estaba.")
    elif action == "recall":
        notify("Simple STT 🗂️", "Buscando en lo que guardé…")
        answer = chat(
            "Eres asistente de voz. Responde SOLO con lo que digan estas notas "
            "(datos que leíste antes de capturas de pantalla). Español hablado, "
            "máximo cuatro frases, sin markdown ni listas. Di las cifras exactas, "
            "no las redondees. Si el dato no está en las notas, dilo claramente.",
            f"Notas:\n{read_notes()}\n\nPregunta: {question}",
            max_tokens=SPOKEN_MAX_TOKENS)
        remember(history, "asistente", answer or "No encontré ese dato.")
        log_entry(action="chat", question=question, reply=answer)
        speak(answer or "No encontré ese dato en lo que guardé.")
    elif action == "logs":
        notify("Simple STT 🩺", "Revisando registros…")
        answer = chat(
            "Eres asistente de voz. El usuario pregunta por qué falló algo. Con estos "
            "registros (solo contienen avisos y errores), diagnostica el ÚLTIMO fallo "
            "en español hablado, sin markdown ni rutas ni URLs largas.\n"
            "Reglas:\n"
            "- Di de quién fue: tu petición, la red, o el servicio de IA. Si el error "
            "viene de MiniMax o del comando 'mmx' (mensajes tipo 'API error', 'rpc "
            "timeout', 'mmx exit'), di CLARO que 'fue un error de MiniMax'.\n"
            "- Por defecto resume en máximo tres frases y, si fue un error de MiniMax, "
            "TERMINA preguntando: '¿Quieres más detalles del error?'.\n"
            "- Pero si en la conversación reciente el usuario está pidiendo más "
            "detalles (dijo 'sí', 'dame detalles', 'el error completo'…), NO vuelvas a "
            "preguntar: explica en palabras el mensaje de error técnico (código, qué "
            "tardó, qué servicio), sin leer hostnames ni URLs.\n"
            "- Si no ves ningún error reciente, dilo claramente.",
            f"Conversación reciente:\n{hist_text}\n\nPregunta: {question}\n\n"
            f"Registros:\n{read_logs()}",
            max_tokens=SPOKEN_MAX_TOKENS)
        remember(history, "asistente", answer or "No pude leer los registros.")
        log_entry(action="chat", question=question, reply=answer)
        speak(answer or "No encontré nada en los registros.")
    elif action == "play":
        f = Path(file)
        if f.is_file():
            speak(reply)
            try:
                subprocess.run(
                    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(f)],
                    check=False,
                )
            except Exception as e:
                log.exception("play ffplay crasheó: %s", e)
            log_entry(action=action, question=question, file=str(f))
            remember(history, "asistente", f"Reproduje {f.name}")
        else:
            log.warning("play no encontrado · file=%s", file)
            speak("No encuentro ese audio en el catálogo.")
    elif action == "open":
        f = Path(file)
        if f.exists():
            speak(reply)
            try:
                subprocess.run(["xdg-open", str(f)], check=False)
            except Exception as e:
                log.exception("open xdg-open crasheó: %s", e)
            log_entry(action=action, question=question, file=str(f))
            remember(history, "asistente", f"Abrí {f}")
        else:
            log.warning("open no encontrado · file=%s", file)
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
