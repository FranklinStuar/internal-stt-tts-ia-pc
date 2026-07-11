# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Qué es

Dictado por voz local (whisper.cpp) que escribe donde tengas el foco, más un
asistente de voz que responde hablando. Dos mitades:

- **Binario Rust** (`src/`): daemon (tray + micrófono + whisper + inyección de
  texto) y cliente CLI. Es el núcleo.
- **Scripts Python** (raíz): el "cerebro" del asistente y sus periféricos. El
  daemon los lanza como procesos externos configurados en `config.toml`.

Docs de diseño en `docs/` — consúltalas antes de tocar áreas grandes:
`arquitectura.md` (daemon), `asistente.md` + `research.md` (Python),
`streaming-stt-plan.md` (dictado por chunks), `tts.md`, `logs.md`.

## Comandos

```bash
# Build / test (Rust)
cargo build --release
cargo test                      # tests unitarios (stt VAD/clean, icons)
cargo test segment_cuts_on_pause  # un test concreto por nombre (substring)

# Instalación completa (compila, instala en ~/.local/bin, modelo, atajo KDE, autoarranque)
./install/linux.sh              # Linux/KDE; SIMPLE_STT_SHORTCUT="Meta+D" ./install/linux.sh
./install/macos.sh              # macOS (backend escrito, sin probar)

# Ejecutar sin instalar
cargo run --release             # daemon (tray + micrófono)
cargo run --release -- stt f.wav  # transcribe un WAV sin daemon (depurar STT)

# Cliente: el binario instalado habla con el daemon por socket unix
simple-stt toggle|assist|ask "..."|chat|warm|cancel|stop|status|quit|selftest

# Python (probar aislado)
python3 report.py               # demo self-contenida del generador de informes (asserts)
echo 'pregunta' | python3 assist.py   # ejerce el router del asistente
```

No hay linter configurado. El binario es único: sin args o `daemon` arranca el
daemon; los demás subcomandos son clientes de una línea sobre IPC.

## Arquitectura del daemon (Rust)

Modelo **actor de un solo hilo**: todos los subsistemas corren en su propio hilo
y solo **envían `Cmd`** por un `mpsc::Sender<Cmd>` compartido. Únicamente el
bucle principal (`app::run_loop`) toca el estado (`enum State`: `Idle` /
`Recording` / `Busy`). Esto es la clave para entender el código: si añades una
capacidad, casi siempre es (1) un variante nuevo de `Cmd`, (2) manejarlo en el
match del bucle. Nunca compartas estado mutable entre hilos.

Hilos: `audio` (cpal, no-`Send`, posee el stream), `inject` (enigo/portal
libei, reutiliza la conexión para no repedir permiso), `ipc`, `hotkey` (Linux:
KGlobalAccel por DBus), `tray` (ksni), y hilos efímeros por transcripción.

**Patrón de "generation"** (`app.rs`): contador `u64` que sube al empezar/cancelar
cada grabación. Los mensajes diferidos (`AutoStop`, `Done`, `Chunk`, `StreamEnd`)
llevan su generación y el bucle los ignora si ya no coincide. Así una grabación
cancelada no deja timers ni transcripciones zombis. Respeta esto al añadir
trabajo asíncrono.

**Dictado vs asistente — dos caminos distintos:**
- **Dictado** = *streaming por chunks*. `start_recording` lanza `stream_worker`,
  que corta por silencios (VAD en `stt::next_segment`) y transcribe cada frase
  mientras hablas → `Cmd::Chunk` la inyecta al vuelo; al soltar, `Cmd::StreamEnd`.
  Control por `stream_ctl: Option<Arc<AtomicU8>>` (RUN/FINISH/CANCEL). Cuidado con
  la propiedad del micro para no cerrar el stream dos veces (ver `arquitectura.md`).
- **Asistente** = *batch*. Necesita la pregunta completa: graba todo, transcribe
  en un hilo `whisper`, y en vez de inyectar pasa el texto por stdin a
  `assist_cmd`. El pipeline corre con `process_group(0)`; su pgid queda en
  `Daemon.speaking` y un nuevo `Assist` lo mata (= interrumpir). `StopAll` mata
  todo.

## El cerebro del asistente (Python)

`assist.py` es un **router**: recibe la pregunta por stdin, un LLM decide la
`action` (chat / search / research / música / imagen / open / …) y ejecuta la
rama. Responde hablando vía `speak.py`.

- **Dependencia externa `mmx`** (CLI de MiniMax): toda IA (texto, búsqueda web,
  imagen, audio) va por `mmx(...)`. Dos modelos: `FAST_MODEL` (M2.7) para
  respuestas rápidas, `DEEP_MODEL` (M3) para descomponer, sintetizar informes y
  refinar prompts creativos.
- `report.py` — research: markdown del LLM → HTML/PDF autocontenido (Chart.js +
  Mermaid embebidos desde `vendor/`). Se pide **markdown, no JSON**, porque el
  JSON gigante se rompe con cualquier comilla sin escapar.
- `speak.py` — TTS. Local (Kokoro-82M, venv propio con shebang absoluto) o
  MiniMax, conmutable. Tiene modo `--serve` (servidor residente para "IA lista").
- `chat.py` (ventana GTK), `osd.py` (overlay GTK de etapas; instancia única con
  `flock`), `log.py` (logs unificados en `logs/<script>.log`).

Estos scripts se acoplan al daemon **solo por config** (`assist_cmd`, `osd_cmd`,
`speak_server_cmd`, `chat_cmd` en `config.toml`) y por convenciones de IPC
(`STAGE_ID` de notificación compartido, FIFO del OSD en `$XDG_RUNTIME_DIR`).
Salidas generadas en `generated/` con `catalog.jsonl` para reabrirlas por voz.

## Notas que muerden

- **`vendor/enigo`**: fork parcheado (`[patch.crates-io]` en Cargo.toml) que
  persiste el `restore_token` del portal RemoteDesktop entre sesiones — sin él,
  KDE repide permiso de "control remoto" en cada arranque. No lo revirtas a
  crates.io.
- **Acentos en libei**: se teclea carácter a carácter con 30 ms de pausa tras
  cada no-ASCII (`inject.rs`); sin la pausa el compositor deja el acento fuera de
  lugar. No lo "optimices" a un `text()` de golpe.
- **Filtro de alucinaciones** (`stt::clean`): denylist de frases que whisper
  inventa sobre silencio ("¡Suscríbete!", créditos de Amara.org…). El segmento
  que las contiene se descarta.
- **VAD**: umbrales de `next_segment` son perillas de calibración (ruido de fondo
  real varía) — no valores mágicos intocables.
- El idioma se fija en config (`language = "es"`) a propósito: ~2× más rápido que
  `"auto"` (ahorra una pasada del encoder).
