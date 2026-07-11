# Arquitectura

simple-stt es un único binario Rust que, según el argumento con el que se invoque, actúa como **daemon** (tray + micrófono + whisper), como **cliente CLI** (habla con el daemon por un socket unix) o como **ventana de pruebas** (subcomando `test`). El despacho está en `src/main.rs`: sin argumentos o con `daemon` arranca el daemon; `toggle`, `cancel`, `status`, `quit` y `selftest` son clientes de una sola línea sobre IPC; `test` abre la ventana egui; `stt <archivo.wav>` transcribe un WAV sin daemon, para depurar.

## Mapa de módulos

| Módulo | Archivo | Responsabilidad |
|---|---|---|
| `main` | `src/main.rs` | Despacho de subcomandos, ayuda, lector WAV mínimo para `stt`. |
| `app` | `src/app.rs` | Corazón del daemon: struct `Daemon`, enum `Cmd`, máquina de estados, bucle principal `run_loop`. |
| `audio` | `src/audio.rs` | Captura de micrófono con cpal en un hilo dedicado (`Recorder`); mezcla a mono y remuestreo a 16 kHz. |
| `stt` | `src/stt.rs` | Motor whisper (`Engine`): carga del modelo ggml y transcripción con whisper-rs. |
| `inject` | `src/inject.rs` | Escritura del texto en la ventana con foco: enigo → wtype → ydotool → portapapeles, en un hilo dedicado (`Injector`). |
| `ipc` | `src/ipc.rs` | Socket unix: servidor (dentro del daemon) y funciones de cliente. |
| `config` | `src/config.rs` | `config.toml`, rutas por plataforma, detección de núcleos físicos, descarga del modelo. |
| `icons` | `src/icons.rs` | Iconos del tray dibujados por código (SDFs), sin archivos de assets. |
| `hotkey_linux` | `src/hotkey_linux.rs` | Atajo global en KDE vía KGlobalAccel por DBus (solo Linux). |
| `tray_linux` | `src/tray_linux.rs` | Tray StatusNotifierItem con ksni (solo Linux). |
| `tray_macos` | `src/tray_macos.rs` | Tray + hotkey + event loop de macOS con tray-icon/tao/global-hotkey (solo macOS, sin probar aún). |
| `testwin` | `src/testwin.rs` | Ventana de pruebas eframe/egui (subcomando `test`). |

## Hilos del daemon

Todo converge en un único canal `mpsc::Sender<Cmd>`: cada subsistema corre en su hilo y se limita a enviar comandos; solo el bucle principal toca el estado.

| Hilo | Dónde se crea | Qué hace |
|---|---|---|
| principal | `app::run_daemon` (`run_loop`) | Máquina de estados: consume `Cmd` del canal hasta `Quit`. En macOS este bucle corre en un hilo llamado `daemon` porque el hilo principal lo ocupa el event loop de tao. |
| `audio` | `Recorder::spawn` (`src/audio.rs`) | Posee el stream de cpal; recibe `Start`/`Stop`/`Cancel` por canal. |
| `inject` | `Injector::spawn` (`src/inject.rs`) | Posee la conexión enigo (portal/libei); recibe `Warmup`/`Type` por canal. |
| `ipc` | `ipc::spawn_listener` | Acepta conexiones del socket unix y traduce líneas de texto a `Cmd`. |
| `hotkey` | `hotkey_linux::spawn` | Bloquea escuchando la señal DBus `globalShortcutPressed` de KGlobalAccel; cada pulsación envía `Cmd::Toggle`. |
| tray | `tray_linux::spawn` (ksni interno) | Sirve el protocolo StatusNotifierItem; clics y menú envían `Cmd`. |
| `whisper` | `Daemon::finish_recording` | Uno por transcripción batch (asistente): ejecuta `engine.transcribe(...)` y envía `Cmd::Done(generation, resultado)`. |
| `stream_worker` | `Daemon::start_recording` (solo dictado) | Captura → segmenta por VAD → transcribe → envía `Cmd::Chunk` por frase; al FINISH suelta la cola y manda `Cmd::StreamEnd`. |
| timer de autostop | `Daemon::start_recording` | Uno por grabación: duerme `max_seconds` y envía `Cmd::AutoStop(generation)`. |
| esperadores de inyección | `Daemon::deliver` / `Cmd::SelfTest` | Hilos cortos que esperan la respuesta del inyector sin bloquear el bucle principal. |

## Máquina de estados

El daemon tiene tres estados (`enum State` en `src/app.rs`): `Idle`, `Recording` y `Busy` (transcribiendo). Los eventos llegan como el enum `Cmd`:

```rust
pub enum Cmd {
    Toggle,                        // atajo, tray, CLI: inicia/detiene dictado
    Cancel,                        // descarta la grabación en curso
    Quit,                          // cierra el daemon
    Status(UnixStream),            // responde idle|recording|transcribing por el stream
    AutoStop(u64),                 // tope de grabación (con generación)
    Done(u64, Result<String>),     // transcripción terminada en el hilo whisper
    Chunk(u64, String),            // dictado por chunks: una frase lista, sigue grabando
    StreamEnd(u64, bool),          // dictado por chunks: fin del dictado (bool = hubo habla)
    Injected(Result<&'static str>),// inyección terminada (método usado o error)
    SelfTest(UnixStream),          // inyecta un espacio y responde el método usado
    Watch(UnixStream),             // suscriptor persistente (ventana de pruebas)
    Assist,                        // asistente: graba pregunta / termina / interrumpe respuesta
    AssistDone(u64, bool),         // pipeline del asistente terminado (generación, éxito)
    StopAll,                       // detiene todo: grabación, transcripción y respuesta
}
```

Transiciones principales:

- `Idle` + `Toggle` → carga el modelo si aún no está (`preload_model = false`), arranca la captura, lanza el timer de autostop → `Recording`.
- `Recording` + `Toggle` (o `AutoStop` vigente) → detiene la captura, obtiene las muestras a 16 kHz mono, lanza el hilo `whisper` → `Busy`.
- `Recording` + `Cancel` → descarta el audio → `Idle`.
- `Busy` + `Toggle` → no cambia de estado; notifica "Aún transcribiendo, espera un momento…".
- `Busy` + `Done` → difunde el texto a los watchers, lo entrega al inyector → `Idle`. Si el texto es vacío (silencio filtrado) notifica "No se detectó habla".

### Modo asistente

`Cmd::Assist` reutiliza la misma máquina: marca la grabación con el flag
`Daemon.assist`, y en `Done` la transcripción, en vez de inyectarse, se pasa
por stdin a `assist_cmd` (config) — un pipeline shell (`assist.py`, ver
[asistente.md](asistente.md)) lanzado con `process_group(0)`. El pgid queda en
`Daemon.speaking`; un nuevo `Cmd::Assist` mientras existe hace `kill(-pgid)` =
interrumpir. `Cmd::StopAll` es el superconjunto: mata el pipeline, cancela la
grabación y sube la generación para descartar cualquier transcripción en vuelo.
El progreso se muestra en una única notificación que se va reemplazando (id
fijo `STAGE_ID = 43121`, compartido con el `notify-send -r` de assist.py) y en
el widget OSD (`osd.py`, GTK3): `notify_stage` escribe `ms|título|cuerpo` en el
FIFO `$XDG_RUNTIME_DIR/simple-stt-osd.fifo` con apertura no bloqueante (sin
lector se ignora). El daemon lanza `osd_cmd` al arrancar y lo mata al salir. `osd.py` toma un
`flock` no bloqueante al arrancar (instancia única): si un daemon se reinicia y
deja un `osd.py` huérfano, los nuevos salen al no obtener el lock — sin dos
lectores sobre el mismo FIFO, no quedan overlays pegajosos.

### El patrón de "generation"

`Daemon.generation` es un contador `u64` que se incrementa al **empezar** y al **cancelar** cada grabación. Los mensajes diferidos (`AutoStop` del timer y `Done` del hilo whisper) llevan grabada la generación con la que nacieron, y el bucle principal los ignora si ya no coincide con la actual. Así:

- un timer de autostop de una grabación ya terminada o cancelada no corta la siguiente;
- el resultado de una transcripción cuya grabación fue cancelada se descarta silenciosamente (`Cmd::Done` con generación vieja retorna sin tocar nada).

### Dictado por chunks (streaming)

El dictado no es batch: en vez de esperar a soltar el atajo para transcribir todo
el buffer, `start_recording` lanza un **hilo de streaming** (`stream_worker`) que
corta el audio por silencios (VAD) y transcribe cada frase mientras sigues
hablando. Cada frase lista llega como `Cmd::Chunk(gen, texto)` → se inyecta y el
estado sigue en `Recording`. Al soltar (`Toggle`) o al autostop, solo queda una
cola corta pendiente → espera casi nula; el hilo la suelta y manda
`Cmd::StreamEnd(gen, hubo_habla)` → `Idle`.

- **Solo dictado.** El asistente (`assist`) mantiene el camino batch: necesita la
  pregunta completa antes de mandarla al cerebro.
- **Control:** campo `stream_ctl: Option<Arc<AtomicU8>>` (RUN=0, FINISH=1,
  CANCEL=2). `Some` ⇒ streaming activo. `finish_recording` marca FINISH; `Cancel`
  y `StopAll` marcan CANCEL.
- **Propiedad del micro (sin doble cierre):** en FINISH el hilo llama
  `recorder.stop()` (drena la cola + cierra); en CANCEL lo cierra main
  (`recorder.cancel()`) y el hilo solo sale. `AudioCmd::Take` drena mono 16 kHz
  **sin** cerrar el stream, para la lectura incremental.
- VAD y umbrales en `stt::next_segment` (RMS por frames de 30 ms, corte tras
  ~500 ms de silencio o forzado a ~12 s). Son perillas de calibración.

Detalle y descartes (por qué no streaming real de ventana deslizante):
[streaming-stt-plan.md](streaming-stt-plan.md).

## Ciclo completo de un dictado

```mermaid
sequenceDiagram
    participant U as Usuario
    participant H as hilo hotkey (KGlobalAccel)
    participant M as bucle principal (Daemon)
    participant A as hilo audio (cpal)
    participant W as hilo whisper
    participant I as hilo inject (enigo)

    U->>H: Ctrl+Alt+M
    H->>M: Cmd::Toggle
    M->>A: AudioCmd::Start
    Note over M: Idle → Recording (tray rojo, timer autostop)
    U->>H: Ctrl+Alt+M (segunda vez)
    H->>M: Cmd::Toggle
    M->>A: AudioCmd::Stop
    A-->>M: muestras 16 kHz mono f32
    Note over M: Recording → Busy (tray naranja)
    M->>W: spawn transcribe(samples)
    W-->>M: Cmd::Done(gen, texto)
    Note over M: Busy → Idle (tray idle)
    M->>I: InjectCmd::Type(texto, métodos)
    I-->>M: Cmd::Injected(Ok("enigo"))
    Note over U: el texto aparece donde estaba el foco
```

Si `Injected` devuelve `Ok("clipboard")` el daemon avisa con una notificación de que el texto quedó en el portapapeles (Ctrl+V); si devuelve error, notifica el fallo.

## Por qué hay hilos dedicados para audio e inyección

- **Audio (`src/audio.rs`)**: el `cpal::Stream` **no es `Send`** — no puede crearse en un hilo y moverse/tocarse desde otro. Por eso el struct `Recorder` es solo un `Sender<AudioCmd>`: el stream nace, vive y muere dentro de `audio_thread`, y el resto del programa lo controla por mensajes. Al recibir `Stop`, el hilo cierra el stream (drop) antes de mezclar/remuestrear, y devuelve las muestras por un canal de respuesta.
- **Inyección (`src/inject.rs`)**: la conexión de enigo al portal RemoteDesktop debe **reutilizarse** (crearla en cada dictado significaría un diálogo de permiso cada vez) y su creación puede **bloquear indefinidamente** si el diálogo de permiso queda sin responder. Metida en su propio hilo, un portal colgado nunca congela el bucle principal. Además enigo tiene `unwrap()` internos en el backend libei que pueden hacer panic; `new_enigo` y `via_enigo` los envuelven en `catch_unwind` para que el hilo inyector nunca muera. El `Warmup` en `Injector::spawn` dispara el diálogo de permiso una sola vez al arrancar el daemon, no en mitad del primer dictado.

Del mismo modo, la transcripción (segundos de CPU al 100%) corre en un hilo `whisper` por dictado, y las esperas de respuesta del inyector se hacen en hilos auxiliares: el bucle principal nunca bloquea, así que el tray y el IPC responden siempre.

## Diferencias Linux / macOS

En Linux (`app::run_daemon`, `cfg(target_os = "linux")`) el hilo principal ejecuta directamente `run_loop`. En macOS (`src/tray_macos.rs`) el hilo principal debe ser el event loop de tao (requisito de AppKit), así que el `Daemon` corre en un hilo aparte y actualiza el tray mediante `EventLoopProxy`; el hotkey global usa el crate `global-hotkey` en lugar de KGlobalAccel. El backend de macOS está escrito pero aún sin probar.
