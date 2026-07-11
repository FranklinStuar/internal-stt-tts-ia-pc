# simple-stt

Dictado por voz local (sin nube) que **escribe el texto donde tengas el foco**:
un editor de notas, un input del navegador, la barra de direcciones… donde esté
el cursor cuando invocas el atajo.

- Motor: [whisper.cpp](https://github.com/ggerganov/whisper.cpp) (mismo runtime
  ggml de llama.cpp, especializado en voz) vía `whisper-rs`.
- Modelo por defecto: `ggml-small-q5_1` (~190 MB, multilingüe, va bien en
  español). Muy por debajo del límite de 1 GB.
- Linux (probado en Manjaro + KDE Plasma Wayland) y macOS (Apple Silicon o
  Intel, con aceleración Metal).
- Icono en el tray con estado: ⚪ listo · 🔴 grabando · 🟠 transcribiendo.

## Uso

1. Deja el cursor donde quieras insertar el texto.
2. Pulsa **Ctrl+Alt+M** (Linux) o **Cmd+Alt+M** (mac): empieza a grabar (icono rojo).
3. Habla: cada frase se **escribe al vuelo** en cuanto haces una pausa (dictado
   por chunks, casi en tiempo real — no esperas al final).
4. Pulsa el atajo otra vez: transcribe la cola pendiente y termina. La espera
   final es mínima porque casi todo ya se escribió mientras hablabas.

El mismo binario es daemon y cliente:

```
simple-stt daemon    # arranca tray + micrófono (autoarranque ya configurado)
simple-stt toggle    # inicia/detiene dictado (esto es lo que lanza el atajo)
simple-stt assist    # pregunta al asistente de voz / interrumpe su respuesta
simple-stt ask "..." # pregunta ESCRITA al asistente (responde hablando; para reuniones)
simple-stt chat      # ventana de conversación: escribe o habla y ve el hilo
simple-stt warm      # conmuta "IA lista": whisper + voz precargados en RAM (warm on|off)
simple-stt cancel    # descarta la grabación en curso
simple-stt stop      # detiene todo: grabación, transcripción y respuesta
simple-stt status    # idle | recording | transcribing
simple-stt quit      # cierra el daemon
simple-stt selftest  # prueba la inyección (escribe un espacio donde esté el foco)
simple-stt stt f.wav # transcribe un WAV y lo imprime (depuración)
```

## Asistente de voz

**Ctrl+Alt+V**: haz una pregunta por voz y responde **hablando** (TTS local).
Sabe conversar con contexto, buscar en web, generar canciones e imágenes,
reproducir lo ya creado ("reproduce la cumbia del café") y abrir carpetas o
archivos ("muéstrame los screenshots"). El mismo atajo interrumpe la
respuesta. Detalles: [docs/asistente.md](docs/asistente.md).

Cuando algo falla (imagen, canción, TTS, conversación) queda registrado en
`logs/<script>.log` con timestamp y traceback. Guía de diagnóstico:
[docs/logs.md](docs/logs.md).

- **Pregunta escrita**: `simple-stt ask "¿qué hora es en Tokio?"` — mismo
  cerebro y respuesta hablada, sin micrófono (útil en reuniones).
- **Ventana de conversación** (tray → "🗨 Ventana de conversación" o
  `simple-stt chat`): el hilo reciente en burbujas, campo para escribir
  (Enter envía), botón 🎙 para hablar y ✋ para detener.
- **Modo "IA lista"** (`simple-stt warm` o el checkbox ⚡ del tray): deja
  whisper y el TTS cargados en RAM (~800 MB extra) para que la respuesta
  empiece ~1-2 s antes. Al desactivarlo se libera la memoria y todo vuelve a
  cargarse bajo demanda, como siempre.

## Voz (TTS)

`./speak.py "texto"` habla en local con Kokoro-82M (streaming por frases,
~1s hasta la primera palabra). Salidas en `generated/`. Detalles, voces,
rendimiento y reinstalación: [docs/tts.md](docs/tts.md).

## Instalación

### Linux (Manjaro / KDE)

```bash
./install/linux.sh
```

Hace todo: compila, instala en `~/.local/bin`, descarga el modelo, registra el
atajo global **Ctrl+Alt+M** en KDE, añade el daemon al autoarranque y lo deja
corriendo. Para otro atajo: `SIMPLE_STT_SHORTCUT="Meta+D" ./install/linux.sh`.

La primera vez KDE pide permiso de "control remoto" (portal RemoteDesktop,
usado por libei): acéptalo. El permiso queda guardado (`~/.local/state/simple-stt/portal-token`)
y no vuelve a preguntar — usamos un enigo vendorizado (`vendor/enigo`) con un
parche que persiste el restore_token del portal.

### macOS

```bash
./install/macos.sh
```

Compila con Metal, instala el LaunchAgent (autoarranque) y descarga el modelo.
macOS pedirá permisos de **Micrófono** y **Accesibilidad** la primera vez —
acéptalos en Ajustes del Sistema → Privacidad y seguridad. El hotkey global lo
registra el propio daemon (`Cmd+Alt+M` por defecto).

## Configuración

`~/.config/simple-stt/config.toml` (opcional; valores por defecto razonables):

En macOS la config vive en `~/Library/Application Support/simple-stt/config.toml`.
El instalador la crea con `language = "es"`: fijar el idioma ahorra una pasada
completa del encoder (~2× más rápido que `"auto"`).

```toml
# "auto" detecta idioma; "es" fuerza español (~2x más rápido)
language = "es"

# 0 = automático (núcleos físicos, máx 8)
threads = 0

# tope de grabación; al llegar transcribe solo
max_seconds = 120

# true = modelo cargado siempre (~300 MB RAM, respuesta inmediata)
# false = carga al primer uso (menos RAM en reposo, primer dictado lento)
preload_model = true

# orden de métodos para escribir el texto
injection = ["enigo", "wtype", "ydotool", "clipboard"]

# copiar además cada transcripción al portapapeles
also_copy = false

notifications = true

# solo macOS; formato: modificadores + tecla, p. ej. "Cmd+Shift+KeyD"
hotkey_mac = "Cmd+Alt+M"

# atajos Linux/KDE (cambiables también en Preferencias → Atajos → Simple STT)
hotkey_linux = "Ctrl+Alt+M"
hotkey_assist_linux = "Ctrl+Alt+V"

# cerebro del asistente: recibe la pregunta por stdin y responde con audio
# (ver docs/asistente.md)
assist_cmd = '''/ruta/al/proyecto/assist.py'''

# widget OSD de etapas (caja flotante abajo-centro); vacío = solo notificaciones
osd_cmd = '''/ruta/al/proyecto/osd.py'''

# servidor TTS residente del modo "IA lista" (simple-stt warm); vacío = solo whisper
speak_server_cmd = '''/ruta/al/proyecto/speak.py --serve'''

# ventana de conversación (escribir o hablar, con el hilo reciente)
chat_cmd = '''/ruta/al/proyecto/chat.py'''

# otro modelo (ruta y URL de descarga); debe ser formato ggml de whisper.cpp
# model_path = "~/.local/share/simple-stt/models/ggml-base-q5_1.bin"
# model_url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin"
```

### Modelos alternativos (todos < 1 GB)

| Modelo               | Tamaño  | Nota                                    |
|----------------------|---------|-----------------------------------------|
| `ggml-base-q5_1`     | ~60 MB  | rápido, calidad justa                   |
| `ggml-small-q5_1`    | ~190 MB | **por defecto** — buen español          |
| `ggml-medium-q5_0`   | ~540 MB | mejor calidad, más lento en CPU         |

URLs: `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<modelo>.bin`

## Cómo escribe el texto (Linux Wayland)

Prueba en orden: enigo (protocolo virtual-keyboard de Wayland → libei/portal
RemoteDesktop → XWayland), luego `wtype`/`ydotool` si están instalados, y como
último recurso deja el texto en el portapapeles y avisa para pegar con Ctrl+V.
El orden es configurable (`injection`).

## Calidad de transcripción

- **Dictado por chunks (VAD):** el audio se corta por silencios y cada frase se
  transcribe mientras sigues hablando, así la escritura empieza casi al instante
  en vez de esperar al final. Solo para dictado; el asistente sigue en batch
  (necesita la pregunta completa). Detalles: [docs/streaming-stt-plan.md](docs/streaming-stt-plan.md).
- **Filtro de alucinaciones:** sobre silencio whisper inventa frases fijas
  ("¡Suscríbete!", créditos de Amara.org, etc.). Una denylist en `clean()`
  descarta el segmento que las contiene.
- **Acentos correctos al teclear:** en libei las vocales acentuadas y la ñ se
  componen con tecla muerta; se teclea carácter a carácter con 30 ms de pausa
  tras cada no-ASCII para que el compositor no deje el acento fuera de lugar.

## Eficiencia

- Modelo cuantizado q5_1 + decodificación greedy (`best_of=1`).
- whisper.cpp compilado con `-march=native` (SIMD del equipo) y en mac con
  Metal (`use_gpu`).
- Hilos limitados a núcleos físicos (hyperthreading empeora ggml).
- El audio se captura a la tasa nativa del micro y se remuestrea a 16 kHz mono
  solo al terminar.
