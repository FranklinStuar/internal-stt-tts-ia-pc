# Asistente de voz (Ctrl+Alt+V)

Además del dictado (Ctrl+Alt+M escribe lo que dices), el daemon tiene un modo
conversación: haces una pregunta por voz y el asistente responde **hablando**
(TTS local Kokoro vía `speak.py`). El cerebro es MiniMax (`mmx`) orquestado por
`assist.py`.

## Uso

1. **Ctrl+Alt+V** → graba la pregunta (notificación 🔴).
2. Habla y pulsa **Ctrl+Alt+V** otra vez → transcribe y ejecuta.
3. La respuesta suena por los altavoces.
4. **Ctrl+Alt+V durante la respuesta la interrumpe** (también si aún está
   pensando o sonando una canción).

Equivalentes: menú del tray "💬 Conversar", o `simple-stt assist` en terminal.
"✋ Detener todo" (tray o `simple-stt stop`) para cualquier cosa en curso:
grabación, transcripción (se descarta el resultado) o respuesta.

**Pregunta escrita (reuniones):** `simple-stt ask "tu pregunta"` entra al
mismo pipeline como si la hubieras dictado — sin micrófono ni whisper, la
respuesta suena igual. Si el asistente estaba hablando, lo interrumpe y
atiende la nueva pregunta.

**Ventana de conversación** (`chat.py`; tray → "🗨 Ventana de conversación"
o `simple-stt chat`): burbujas con el hilo reciente (lee
`generated/history.json`, se refresca sola y muestra "pensando…" mientras
llega la respuesta), campo de texto (Enter → `simple-stt ask`), botón 🎙
(`simple-stt assist`) y ✋ (`simple-stt stop`). En cada burbuja: 🔊 para
volver a oír ese mensaje y ✕ para borrarlo solo a él del contexto. ➕
empieza conversación nueva ya (la actual queda en el historial) y 🗑 borra
la conversación entera sin archivar.

**Historial (🕘):** al caducar la memoria (5 min sin hablar) la
conversación no se pierde — assist.py la archiva en
`generated/conversations/`. El botón 🕘 abre un diálogo con buscador y
scroll (escala a cientos): doble clic retoma una conversación (vuelve a ser
el contexto vivo, la activa se archiva antes), ✏ le pone un nombre amigable
(alias en `generated/conv-names.json`; el archivo interno conserva su
nombre y el alias sigue a la conversación al retomarla y re-archivarse) y
🗑 la elimina del disco (con confirmación)
— vacía `history.json`, que es el contexto que se envía a MiniMax, así que
lo borrado deja de viajar al modelo. Instancia única
(GtkApplication): abrirla de nuevo solo la trae al frente. Muestra la
ventana de memoria conversacional (5 min / 12 turnos), no un historial
eterno — el historial completo con archivos está en `catalog.jsonl`.

**Modo "IA lista"** (`simple-stt warm [on|off]` o checkbox "⚡ IA siempre
lista" del tray): precarga whisper y lanza `speak.py --serve` (servidor
Kokoro residente, socket `$XDG_RUNTIME_DIR/simple-stt-speak.sock`, ~500 MB).
`speak.py` detecta el servidor solo y le manda el texto → se ahorra ~1 s de
carga por respuesta; la interrupción sigue funcionando (al morir el cliente
el servidor corta el audio). Al desactivarlo se libera toda la memoria y el
sistema vuelve al modo bajo demanda de siempre.

El progreso por etapas se ve en dos sitios que muestran lo mismo:
🔴 grabando → ⏳ transcribiendo → 🧠 «tu pregunta» + pensando → 🔊 respuesta.

- **Widget OSD** (`osd.py`): caja flotante abajo-centro de la pantalla, estilo
  Siri/Spotlight. El daemon lo lanza al arrancar (`osd_cmd` en config) y le
  escribe líneas `ms|título|cuerpo` por el FIFO
  `$XDG_RUNTIME_DIR/simple-stt-osd.fifo`; con `ms ≤ 10000` se oculta solo.
  GTK3 sobre XWayland porque en KDE Wayland una ventana normal no puede
  posicionarse ni quedar siempre encima sin layer-shell.
- **Notificación** de respaldo (id fijo `43121`, se va reemplazando;
  `assist.py` la actualiza con `notify-send -r`).

## Diagnóstico y logs

Cuando algo falla (imagen, canción, TTS, conversación), todo queda en
`logs/<script>.log` con timestamp, contexto y traceback. Ver
[docs/logs.md](logs.md) para la guía completa. Caso típico: pedir una imagen
de "1920px" y ver por qué salió mal — si el prompt refinado se pasa del
límite de mmx (>1500 chars) el log explica el truncado; si mmx murió con
exit≠0, queda registrado el `stderr` real.

## Flujo

```
Ctrl+Alt+V ─ graba ─ whisper ─▶ assist_cmd (config.toml) ─▶ assist.py
                                    │ (grupo de procesos propio:
                                    │  Ctrl+Alt+V lo mata entero)
                                    ▼
                       router LLM (mmx text chat → JSON)
              ┌─────────┬─────────┬─────────┬────────┬────────┬───────┐
            chat      search    music     image    play     open    ask
           responde   web +    genera    genera   catálogo  xdg-   repregunta
           directo   resumen   canción   imagen   (ffplay)  open   y espera
```

El daemon (Rust) solo conoce el contrato de `assist_cmd`: recibe la pregunta
transcrita por stdin y debe sonar. Todo lo demás vive en `assist.py` — cambiar
de cerebro (p. ej. a un agente local) es editar una línea de config, sin
recompilar.

## Dos modelos: rápido para hablar, profundo para crear

- `FAST_MODEL = MiniMax-M2.7-highspeed` — router y toda respuesta hablada
  (sin thinking: contesta en segundos).
- `DEEP_MODEL = MiniMax-M3` — refinar prompts creativos (música e imagen) y
  sintetizar los informes de `research`, donde el thinking sí aporta.

El refinado corre **en paralelo** (`refine_in_background`, hilo + closure
estilo promesa de JS): mientras M3 piensa el prompt rico en inglés, el
asistente ya está avisando por voz que empieza a generar; al terminar de
hablar recoge el resultado (`join` con timeout de 90 s, si no llega usa el
prompt original).

## Acciones del router (`assist.py`)

| Acción | Cuándo | Qué hace |
|---|---|---|
| `chat` | conocimiento general | responde directo (máx. 4 frases habladas) |
| `search` | actualidad, clima, datos locales | busca en web y responde empezando con "Según la web," |
| `research` | "investiga a fondo…", informe, comparar | varias búsquedas → informe visual (PDF + HTML con gráficas y diagramas), lo abre y resume. Ver [research.md](research.md) |
| `music` | "hazme una canción…" | `mmx music generate` → `generated/cancion_*.mp3` → la reproduce |
| `image` | "crea una imagen…" | `mmx image generate` → `generated/imagen_*.jpg` → la abre |
| `play` | "reproduce la cumbia del café" | busca en el catálogo y reproduce **sin regenerar** |
| `open` | "muéstrame los screenshots" | abre carpeta conocida o archivo del catálogo con xdg-open |
| `ask` | falta un dato clave | repregunta en voz; tu siguiente Ctrl+Alt+V es la respuesta |

## Catálogo y memoria

- **`generated/catalog.jsonl`** — una línea JSON por interacción (fecha,
  pregunta, prompt, archivo). El router lo recibe en su prompt: así resuelve
  "la cumbia de la mañanita del café" a un mp3 concreto. JSONL y no SQLite a
  propósito: el matching difuso lo hace el LLM leyendo descripciones; migrar a
  SQLite solo si el catálogo deja de caber en el prompt.
- **`generated/history.json`** — conversación reciente (máx. 12 turnos, caduca
  a los 5 min → `HISTORY_TTL`). Permite seguimientos: "haz una canción sobre
  el descanso" … "también agrega el café de la mañana" → un solo prompt
  combinado. El turno del usuario se guarda antes de ejecutar, así que
  sobrevive aunque interrumpas a mitad.
- Carpetas conocidas para `open`: las XDG (descargas, documentos, imágenes,
  música, vídeos, escritorio), `~/Pictures/Screenshots` y `generated/`.

## Configuración

En `~/.config/simple-stt/config.toml`:

```toml
hotkey_assist_linux = "Ctrl+Alt+V"

# Contrato: pregunta por stdin, audio por los altavoces.
assist_cmd = '''/ruta/al/proyecto/assist.py'''
```

`assist.py` tiene arriba las rutas de `mmx` (ojo: apunta al node de nvm — si
actualizas node, actualízala) y de `speak.py`, más el TTL del historial.

## Latencias típicas (Ryzen 5 7520U)

| Tramo | Tiempo |
|---|---|
| whisper (pregunta de ~10 s) | ~2-4 s |
| router + respuesta chat | ~5-10 s |
| búsqueda web + resumen | ~10-20 s |
| primera palabra hablada (Kokoro streaming) | ~1-2 s tras tener texto |
| canción / imagen | ~2 min / ~15 s (avisa hablando antes) |
