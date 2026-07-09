# Wake word "Amaru" — escucha permanente ligera + corte por silencio

## Contexto

El asistente de voz hoy se activa con Ctrl+Alt+V. El usuario quiere activarlo por voz, estilo Alexa: un detector **permanente y ligero** (sin whisper siempre activo) que al oír "amaru" empiece a grabar la pregunta, y que **deje de escuchar tras 3s de silencio**. Motor elegido: **openWakeWord** (ONNX, ~1-2% CPU en reposo, proceso Python residente como speak.py). Todo local.

## Idea clave (mínimo cambio)

El IPC del daemon ya tiene los verbos necesarios (`src/ipc.rs`): `assist` (idle→graba pregunta, grabando→termina, hablando→interrumpe), `cancel`, `status`. Un proceso Python `listen.py` con el mic siempre abierto hace TODO el ciclo hablando por el socket. El daemon Rust solo necesita: lanzar/supervisar el proceso y un toggle en el tray.

## Componentes

### 1. `listen.py` (nuevo, raíz del proyecto — patrón speak.py)

Shebang al venv persistente `~/.local/share/simple-stt/kokoro-venv` (se reutiliza: ya trae onnxruntime; añadir `openwakeword` y `sounddevice` con uv).

Máquina de estados:

- **VIGILANDO**: stream sounddevice 16kHz mono int16, bloques de 1280 muestras (80ms) → `openwakeword.Model([amaru.onnx])`. Si score > umbral **y** `status` del daemon == `idle` (cubre reposo Y hablando; suprime durante dictado Ctrl+Alt+M) → envía `assist`, resetea buffer del modelo, espera ~300ms y consulta `status`:
  - `recording` → pasa a ESCUCHANDO (era inicio de pregunta).
  - `idle` → era interrupción de respuesta hablada → cooldown 2s, sigue VIGILANDO.
- **ESCUCHANDO** (grabación de pregunta en curso, la hace el daemon con su propio stream — PipeWire permite dos capturas): VAD silero por frame (openwakeword lo trae integrado, `openwakeword.vad.VAD`). Marca `hubo_voz` al primer frame con voz. Si silencio continuo > `silence_secs` (3.0):
  - con `hubo_voz` → envía `assist` (termina grabación → whisper → asistente).
  - sin voz alguna → envía `cancel` (no gastar whisper en silencio; el daemon ya notifica).
  - Además pull de `status` cada ~1s: si ya no es `recording` (usuario terminó con hotkey) → vuelve a VIGILANDO.
- **Robustez**: bucle exterior que reabre el stream ante error (suspend/resume de tapa cerrada); si el socket no conecta, reintenta con backoff (daemon caído).

Flags CLI: `--model RUTA --threshold 0.5 --silence 3.0` (los pasa el daemon desde config).

### 2. Daemon Rust — cambios mínimos

- **`src/config.rs`**: 4 campos nuevos en `Config` con defaults: `wake_enabled: bool = false`, `wake_model: String = ""` (vacío → `data_dir()/models/amaru.onnx`, mismo patrón que `model_path()`), `wake_threshold: f32 = 0.5`, `wake_silence_secs: f32 = 3.0`.
- **`src/app.rs`**: supervisor del listener — función que hace spawn de `listen.py` (por PATH, como speak.py en assist_cmd) con los flags, y un hilo que lo respawnea si muere (sleep 2s entre intentos). Nuevo `Cmd::WakeToggle` (arranca/mata el child, actualiza checkbox del tray); matar child en `Cmd::Quit`. Estado (Child pid) en el struct `Daemon`.
- **`src/ipc.rs`**: verbo `wake` → `Cmd::WakeToggle`.
- **`src/tray_linux.rs`**: ítem de menú checkbox "Escuchar «Amaru»" → envía `Cmd::WakeToggle`; refleja estado.
- **`src/main.rs`**: subcomando `wake` (CLI → IPC) + línea en USAGE.

Sin tocar: `audio.rs`, `stt.rs`, `hotkey_linux.rs`, flujo assist existente.

### 3. Modelo "amaru" (paso del usuario, una vez)

- Notebook oficial de openWakeWord (`automatic_model_training.ipynb`, Colab con GPU gratis, ~30-60 min): genera muestras sintéticas TTS y entrena → `amaru.onnx` → `~/.local/share/simple-stt/models/`.
- **Ojo pronunciación**: el generador usa TTS inglés; dar variantes fonéticas ("amaru", "ah mah roo", "a mah roo") para que case con la pronunciación española.
- **Desacople**: para probar TODO el pipeline antes de entrenar, usar el modelo preentrenado `hey_jarvis` de los releases de openWakeWord como placeholder (config `wake_model` apuntándole). El código no depende del entrenamiento.

## Comportamiento resultante

- "Amaru" → graba pregunta → 3s de silencio → whisper → mmx → Kokoro habla.
- "Amaru" mientras habla → interrumpe respuesta.
- "Amaru" sin decir nada después → cancela a los 3s, sin gastar whisper.
- Hotkeys siguen funcionando igual; wake word se apaga/enciende desde el tray o `simple-stt wake`.
- KDE mostrará el indicador de micrófono en uso permanente mientras esté activo (honesto y esperable).
- Pantalla apagada/bloqueada: sigue escuchando. Suspensión por tapa: se pausa con el sistema y se recupera al despertar (bucle de reapertura del stream).

## Verificación

1. `uv pip install openwakeword sounddevice` en el venv; descargar `hey_jarvis_v0.1.onnx` como placeholder.
2. `listen.py` suelto en terminal (daemon corriendo): decir "hey jarvis" → ver que arranca grabación (tray rojo); hablar y callar 3s → respuesta hablada; "hey jarvis" durante la respuesta → se interrumpe; wake sin hablar → "Grabación descartada" a los 3s.
3. `cargo build --release`, reinstalar, reiniciar daemon con `wake_enabled=true`: verificar spawn automático, toggle del tray, respawn (`kill` al listen.py → revive), `simple-stt quit` lo mata.
4. Cuando el usuario entrene `amaru.onnx`: cambiar `wake_model` y repetir la prueba de voz.
