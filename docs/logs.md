# Logging y diagnóstico de fallos

Sistema de logs unificado para los scripts Python del proyecto (`assist.py`,
`speak.py`, `chat.py`, `osd.py`). Cubre imagen, audio (TTS), conversaciones y
cualquier integración futura que se conecte vía `mmx` u otro CLI.

## El módulo `log.py`

Helper único en la raíz del repo. Cada script pide su logger con `name` y
todo va a `logs/<name>.log`. Reentrante: si dos scripts piden el mismo `name`
solo configura los handlers una vez (útil si `assist.py` y un helper futuro
comparten logger).

```python
from log import get_logger
log = get_logger("assist")
log.error("mmx falló: %s", err)
```

### Política de niveles

| Nivel | A archivo | A stderr | Cuándo |
|---|---|---|---|
| `DEBUG` | ✓ | — | detalle fino (argv completo, cada frase del TTS). Silenciado por defecto, subirlo si necesitás. |
| `INFO`  | ✓ | — | "asistente arranca", "wav guardado", "image OK". Útil para entender el flujo. |
| `WARNING` | ✓ | — | "prompt truncado", "play no encontrado". Algo va mal pero la acción continúa. |
| `ERROR` | ✓ | ✓ | excepción atrapada, exit≠0 que importa, archivo corrupto. **Lo que pediste: enterarte cuando algo falla.** |

### Rotación

`RotatingFileHandler(2 MB × 3 backups)` por logger — `logs/assist.log`,
`logs/assist.log.1`, etc. No se llena el disco aunque el daemon lleve meses
corriendo.

## Dónde mirar

| Script | Log | Qué encontrar |
|---|---|---|
| `assist.py` | `logs/assist.log` | router, mmx (image / music / search / router), prompt truncation, JSON inválido del LLM |
| `speak.py` | `logs/speak.log` | carga del motor Kokoro, generación por frases, ffplay faltante, server cliente malo |
| `chat.py` | `logs/chat.log` | `simple-stt` no encontrado, `speak.py` no encontrado, `killpg` falló |
| `osd.py` | `logs/osd.log` | `mkfifo`, GTK init |

`tail -F logs/assist.log` mientras hacés algo por voz te muestra el flujo en
vivo (los errores también salen a `stderr`, pero el archivo conserva el
historial aunque cierres la terminal).

## Lo que se cubre hoy

### `assist.py` (`assist.py:88` `mmx`, `assist.py:283` image, `assist.py:262` music)

- **`mmx()` envuelta en try/except** — antes cualquier `TimeoutExpired` o
  `FileNotFoundError` mataba el proceso silenciosamente. Ahora loguea:
  - `ERROR mmx binary no encontrado en <path>: [Errno 2]…`
  - `ERROR mmx TIMEOUT tras <N>s · argv[0:3]=…`
  - `ERROR mmx crasheó inesperado · argv[0:3]=…` (con traceback)
  - `WARNING mmx exit=<código> · argv[0:3]=… · stderr=<truncado a 500 chars>`
- **Detección de tamaño** (`detect_image_size`, `assist.py:164`) — si el usuario
  dice "1920x1080" o "1920px", el prompt se acompaña de `--width 1920
  [--height 1080]`. Sin esto, mmx ignora el "1920px" textual y siempre devuelve
  1024×1024.
- **`safe_prompt()`** (`assist.py:143`) — trunca el prompt refinado a **1450
  chars** y cae al original si se pasa. La API de mmx rechaza `>1500` con
  `invalid params, prompt length must be less than 1500`. Loguea WARNING con
  preview al truncar.
- **Validación post-generación** — magic bytes JPEG (`\xff\xd8\xff`) + tamaño
  mínimo (1024 bytes). Un archivo vacío o corrupto se detecta, no se abre
  silenciosamente.
- Router: `WARNING/ERROR` por JSON inválido del LLM, action inválida, search
  sin resultados, archivo no encontrado en `play`/`open`.

### `speak.py`

- `make_engine()` chequea que existan los `.onnx` y `.bin` antes de fallar
  dentro de Kokoro. Loguea paths chequeados.
- `speak_stream()` envuelve `k.create()` y `sf.write()` por frase — si una
  explota el resto del audio sigue, no se pierde todo.
- `save_wav()` rechaza 0 chunks con `ERROR` (antes habría petado en
  `np.concatenate([])`).
- `serve()` loguea fallas de `make_engine` y de socket; por-client exceptions
  no tumban el server ("un cliente malo no tumba el server" — la intención
  original se mantiene, ahora también queda en disco).

### `chat.py` y `osd.py`

- `chat.py`: `cmd()`, `say_msg()` envuelven `Popen` con try/except.
  `killpg` (`stop_say`) ya estaba envuelto, ahora los fallos también quedan
  registrados.
- `osd.py`: `mkfifo` y `Osd()` init con try/except + log.

## Cómo reaccionar ante un fallo nuevo

1. `tail -50 logs/assist.log` (o el script que corresponda).
2. La línea de WARNING/ERROR trae el contexto mínimo (qué se intentó, con qué
   parámetros, qué dijo `stderr`, qué archivo faltaba).
3. Si el bug es sistémico (todos los prompts largos, mmx rechaza sistemáticamente,
   etc.), ya está la traza — no hay que reproducir a ciegas.

## Por qué esto importa

Antes de este sistema, los tres bugs reales detrás del "volvió a fallar la
imagen" eran **invisibles** — sin log, sin traceback, sin stderr:

1. `mmx()` no estaba envuelta en `try/except` → cualquier excepción mataba el
   proceso sin decir "Falló".
2. mmx ignoraba "1920px" en el prompt → siempre salía 1024×1024 sin aviso.
3. mmx rechaza prompts >1500 chars con exit=1 silencioso → el refino de M3 los
   generaba a veces; el proceso hablaba "Falló la generación" y no había forma
   de saber por qué.

Los tres quedan arreglados y registrados en `logs/assist.log`.
