use anyhow::Result;
use std::io::Write as _;
use std::os::unix::net::UnixStream;
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::Arc;
use std::time::Duration;

use crate::audio::Recorder;
use crate::config::{self, Config};
use crate::inject;
use crate::ipc;
use crate::stt;

pub enum Cmd {
    Toggle,
    /// Asistente de voz: graba pregunta / termina grabación / interrumpe respuesta.
    Assist,
    /// Pregunta escrita: mismo pipeline del asistente, sin micrófono ni whisper.
    Ask(String),
    /// Modo "IA lista": whisper + servidor TTS en RAM. None = conmutar.
    Warm(Option<bool>),
    /// Backend de voz: true = MiniMax (nube), false = Kokoro local. None = conmutar.
    TtsBackend(Option<bool>),
    /// Abre la ventana de conversación (chat.py; instancia única, GtkApplication).
    OpenChat,
    /// Pipeline del asistente terminado (generación, éxito).
    AssistDone(u64, bool),
    /// Detiene todo: grabación, transcripción en curso (se descarta) y respuesta hablada.
    StopAll,
    Cancel,
    Quit,
    Status(UnixStream),
    /// Tope de grabación alcanzado (con generación para ignorar timers viejos).
    AutoStop(u64),
    /// Transcripción terminada en el hilo de trabajo.
    Done(u64, Result<String>),
    /// Dictado por chunks: una frase lista para inyectar (sigue grabando).
    Chunk(u64, String),
    /// Dictado por chunks: fin del dictado. bool = hubo habla.
    StreamEnd(u64, bool),
    /// Inyección de texto terminada (método usado o error).
    Injected(Result<&'static str>),
    /// Diagnóstico: inyecta el texto dado y responde con el método usado.
    SelfTest(UnixStream, String),
    /// Suscriptor que recibe cada transcripción como línea (ventana de pruebas).
    Watch(UnixStream),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayState {
    Idle,
    Recording,
    Busy,
}

enum State {
    Idle,
    Recording,
    Busy,
}

pub struct Daemon {
    cfg: Config,
    recorder: Recorder,
    injector: inject::Injector,
    engine: Option<Arc<stt::Engine>>,
    state: State,
    /// La grabación en curso es para el asistente (respuesta hablada), no dictado.
    assist: bool,
    /// pgid del pipeline del asistente mientras habla (para interrumpirlo).
    speaking: Arc<std::sync::Mutex<Option<i32>>>,
    generation: u64,
    /// Control del hilo de dictado por chunks (RUN/FINISH/CANCEL). Some = activo.
    stream_ctl: Option<Arc<AtomicU8>>,
    /// Modo "IA lista": modelos precargados para respuesta inmediata.
    warm: bool,
    /// Servidor TTS residente (speak.py --serve) mientras warm está activo.
    speak_server: Option<std::process::Child>,
    /// Backend de voz activo: true = MiniMax (nube). Lo lee speak.py del archivo de estado.
    tts_minimax: bool,
    tx: Sender<Cmd>,
    set_tray: Box<dyn Fn(TrayState) + Send>,
    set_warm: Box<dyn Fn(bool) + Send>,
    set_tts: Box<dyn Fn(bool) + Send>,
    watchers: Vec<UnixStream>,
}

/// Archivo de estado que elige el backend de voz. Lo escribe el daemon, lo lee speak.py.
fn tts_backend_file() -> std::path::PathBuf {
    config::data_dir().join("tts-backend")
}

fn read_tts_minimax() -> bool {
    std::fs::read_to_string(tts_backend_file())
        .map(|s| s.trim() == "minimax")
        .unwrap_or(false)
}

fn write_tts_minimax(minimax: bool) {
    let path = tts_backend_file();
    if minimax {
        if let Some(dir) = path.parent() {
            let _ = std::fs::create_dir_all(dir);
        }
        if let Err(e) = std::fs::write(&path, "minimax") {
            eprintln!("no pude escribir {}: {e:#}", path.display());
        }
    } else {
        let _ = std::fs::remove_file(&path);
    }
}

impl Daemon {
    pub fn new(
        cfg: Config,
        tx: Sender<Cmd>,
        set_tray: Box<dyn Fn(TrayState) + Send>,
        set_warm: Box<dyn Fn(bool) + Send>,
        set_tts: Box<dyn Fn(bool) + Send>,
    ) -> Result<Self> {
        let recorder = Recorder::spawn()?;
        let injector = inject::Injector::spawn()?;
        let tts_minimax = read_tts_minimax();
        let mut daemon = Self {
            cfg,
            recorder,
            injector,
            engine: None,
            state: State::Idle,
            assist: false,
            speaking: Arc::new(std::sync::Mutex::new(None)),
            generation: 0,
            stream_ctl: None,
            warm: false,
            speak_server: None,
            tts_minimax,
            tx,
            set_tray,
            set_warm,
            set_tts,
            watchers: Vec::new(),
        };
        // Refleja en el tray el backend persistido al arrancar.
        (daemon.set_tts)(daemon.tts_minimax);
        if daemon.cfg.preload_model {
            daemon.load_engine()?;
        }
        Ok(daemon)
    }

    fn load_engine(&mut self) -> Result<()> {
        if self.engine.is_some() {
            return Ok(());
        }
        let model = config::ensure_model(&self.cfg)?;
        eprintln!("Cargando modelo {} …", model.display());
        let engine = stt::Engine::load(
            &model,
            &self.cfg.language,
            self.cfg.effective_threads(),
        )?;
        self.engine = Some(Arc::new(engine));
        eprintln!("Modelo cargado.");
        Ok(())
    }

    /// Devuelve false cuando hay que salir.
    pub fn handle(&mut self, cmd: Cmd) -> bool {
        match cmd {
            Cmd::Toggle => match self.state {
                State::Idle => {
                    self.assist = false;
                    self.start_recording();
                }
                State::Recording => self.finish_recording(),
                State::Busy => {
                    self.notify("Simple STT", "Aún transcribiendo, espera un momento…");
                }
            },
            Cmd::Assist => {
                let playing = self.speaking.lock().unwrap().take();
                if let Some(pgid) = playing {
                    // SAFETY: kill(-pgid) señala al grupo de procesos del pipeline.
                    unsafe { libc_kill(-pgid, 15) };
                    self.notify_stage("Simple STT ✋", "Respuesta interrumpida", 2500);
                    (self.set_tray)(TrayState::Idle);
                } else {
                    match self.state {
                        State::Idle => {
                            self.assist = true;
                            self.start_recording();
                        }
                        State::Recording if self.assist => self.finish_recording(),
                        State::Recording => {
                            self.notify("Simple STT", "Hay un dictado en curso (Ctrl+Alt+M para terminarlo)");
                        }
                        State::Busy => {
                            self.notify("Simple STT", "Aún transcribiendo, espera un momento…");
                        }
                    }
                }
            }
            Cmd::Ask(text) => {
                // Pregunta escrita (reuniones): interrumpe lo que esté hablando
                // y va directo al cerebro, como si la hubiera dictado.
                if let Some(pgid) = self.speaking.lock().unwrap().take() {
                    // SAFETY: señala al grupo de procesos del pipeline.
                    unsafe { libc_kill(-pgid, 15) };
                }
                match self.state {
                    State::Idle => {
                        self.generation += 1;
                        (self.set_tray)(TrayState::Busy);
                        self.notify_stage(
                            "Simple STT 🧠",
                            &format!("«{text}»\nPensando…"),
                            120_000,
                        );
                        self.run_assist(&text);
                    }
                    _ => self.notify(
                        "Simple STT",
                        "Hay una grabación o transcripción en curso; termínala primero",
                    ),
                }
            }
            Cmd::Warm(want) => {
                let want = want.unwrap_or(!self.warm);
                if want == self.warm {
                    // idempotente: solo reafirma el estado en el tray
                    (self.set_warm)(self.warm);
                } else if want {
                    self.warm_on();
                } else {
                    self.warm_off();
                }
            }
            Cmd::TtsBackend(want) => {
                let want = want.unwrap_or(!self.tts_minimax);
                if want != self.tts_minimax {
                    self.tts_minimax = want;
                    write_tts_minimax(want);
                }
                (self.set_tts)(self.tts_minimax);
                self.notify(
                    "Simple STT",
                    if self.tts_minimax { "Voz: MiniMax (nube)" } else { "Voz: local" },
                );
            }
            Cmd::OpenChat => {
                if self.cfg.chat_cmd.is_empty() {
                    self.notify("Simple STT", "chat_cmd vacío en config.toml");
                } else if let Err(e) = std::process::Command::new("sh")
                    .arg("-c")
                    .arg(&self.cfg.chat_cmd)
                    .spawn()
                {
                    eprintln!("no pude lanzar chat_cmd: {e:#}");
                    self.notify("Simple STT — error", &format!("Chat: {e}"));
                }
            }
            Cmd::AssistDone(generation, ok) => {
                if generation == self.generation && matches!(self.state, State::Idle) {
                    (self.set_tray)(TrayState::Idle);
                }
                if !ok {
                    self.notify("Simple STT — error", "El asistente falló (revisa el journal)");
                }
            }
            Cmd::StopAll => {
                let playing = self.speaking.lock().unwrap().take();
                if let Some(pgid) = playing {
                    // SAFETY: señala al grupo de procesos del pipeline.
                    unsafe { libc_kill(-pgid, 15) };
                }
                if let Some(ctl) = self.stream_ctl.take() {
                    ctl.store(CTL_CANCEL, Ordering::SeqCst);
                }
                if matches!(self.state, State::Recording) {
                    self.recorder.cancel();
                }
                // Descarta cualquier Done/AutoStop en vuelo (whisper termina al vacío).
                self.generation += 1;
                self.assist = false;
                self.state = State::Idle;
                (self.set_tray)(TrayState::Idle);
                self.notify_stage("Simple STT ✋", "Detenido", 2000);
            }
            Cmd::Cancel => {
                if matches!(self.state, State::Recording) {
                    if let Some(ctl) = self.stream_ctl.take() {
                        ctl.store(CTL_CANCEL, Ordering::SeqCst);
                    }
                    self.generation += 1;
                    self.recorder.cancel();
                    self.state = State::Idle;
                    (self.set_tray)(TrayState::Idle);
                    self.notify_stage("Simple STT", "Grabación descartada", 2500);
                }
            }
            Cmd::AutoStop(generation) => {
                if generation == self.generation
                    && matches!(self.state, State::Recording)
                {
                    self.finish_recording();
                }
            }
            Cmd::Done(generation, result) => {
                if generation != self.generation {
                    return true; // resultado de una grabación cancelada
                }
                self.state = State::Idle;
                let assist = std::mem::take(&mut self.assist);
                match result {
                    Ok(text) if text.is_empty() => {
                        (self.set_tray)(TrayState::Idle);
                        self.notify_stage("Simple STT", "No se detectó habla", 2500);
                    }
                    Ok(text) => {
                        self.broadcast(&text);
                        if assist {
                            // tray sigue en Busy hasta AssistDone
                            self.notify_stage(
                                "Simple STT 🧠",
                                &format!("«{text}»\nPensando…"),
                                120_000,
                            );
                            self.run_assist(&text);
                        } else {
                            (self.set_tray)(TrayState::Idle);
                            self.notify_stage("Simple STT ✍️", &text, 3000);
                            self.deliver(&text);
                        }
                    }
                    Err(e) => {
                        (self.set_tray)(TrayState::Idle);
                        eprintln!("error de transcripción: {e:#}");
                        self.notify_stage("Simple STT — error", &format!("{e:#}"), 5000);
                    }
                }
            }
            Cmd::Chunk(generation, text) => {
                if generation == self.generation && !text.is_empty() {
                    self.broadcast(&text);
                    // Espacio de separación entre frases del dictado.
                    self.deliver(&format!("{text} "));
                }
            }
            Cmd::StreamEnd(generation, spoke) => {
                if generation == self.generation {
                    self.state = State::Idle;
                    (self.set_tray)(TrayState::Idle);
                    if spoke {
                        self.notify_stage("Simple STT ✍️", "Dictado listo", 2000);
                    } else {
                        self.notify_stage("Simple STT", "No se detectó habla", 2500);
                    }
                }
            }
            Cmd::Injected(result) => match result {
                Ok(INJECTOR_STUCK) => {
                    // El hilo inyector quedó bloqueado dentro de enigo: se
                    // abandona (no se puede matar con seguridad) y se crea otro.
                    if let Ok(inj) = inject::Injector::spawn() {
                        self.injector = inj;
                    }
                    self.notify(
                        "Simple STT 📋",
                        "El tecleo se colgó; el texto está en el portapapeles (Ctrl+V). Inyector reiniciado.",
                    );
                }
                Ok("clipboard") => {
                    self.notify(
                        "Simple STT 📋",
                        "No pude escribir directamente; el texto está en el portapapeles (Ctrl+V)",
                    );
                }
                Ok(_) => {}
                Err(e) => {
                    eprintln!("inyección falló: {e:#}");
                    self.notify(
                        "Simple STT — error",
                        &format!("No pude escribir el texto: {e:#}"),
                    );
                }
            },
            Cmd::SelfTest(stream, text) => {
                let (reply_tx, reply_rx) = std::sync::mpsc::channel();
                self.injector
                    .type_text(text, self.cfg.injection.clone(), reply_tx);
                std::thread::spawn(move || {
                    let msg = match reply_rx.recv_timeout(Duration::from_secs(30)) {
                        Ok(Ok(method)) => format!("ok: método '{method}'"),
                        Ok(Err(e)) => format!("err: {e:#}"),
                        Err(_) => "err: sin respuesta del inyector en 30s (¿diálogo de permiso pendiente o hilo muerto?)".into(),
                    };
                    let mut stream = stream;
                    let _ = writeln!(stream, "{msg}");
                });
            }
            Cmd::Watch(stream) => {
                self.watchers.push(stream);
            }
            Cmd::Status(mut stream) => {
                let s = match self.state {
                    State::Idle => "idle",
                    State::Recording => "recording",
                    State::Busy => "transcribing",
                };
                let _ = writeln!(stream, "{s}");
            }
            Cmd::Quit => {
                if let Some(mut c) = self.speak_server.take() {
                    let _ = c.kill();
                    let _ = c.wait();
                }
                ipc::cleanup_socket();
                return false;
            }
        }
        true
    }

    /// Activa el modo "IA lista": whisper en RAM + servidor TTS residente.
    fn warm_on(&mut self) {
        if let Err(e) = self.load_engine() {
            eprintln!("warm: no pude cargar el modelo: {e:#}");
            self.notify("Simple STT — error", &format!("Modelo: {e:#}"));
            return;
        }
        if self.speak_server.is_none() && !self.cfg.speak_server_cmd.is_empty() {
            match std::process::Command::new("sh")
                .arg("-c")
                .arg(&self.cfg.speak_server_cmd)
                .spawn()
            {
                Ok(c) => self.speak_server = Some(c),
                Err(e) => eprintln!("no pude lanzar speak_server_cmd: {e:#}"),
            }
        }
        self.warm = true;
        (self.set_warm)(true);
        self.notify_stage("Simple STT ⚡", "IA lista: modelos cargados en RAM", 3000);
    }

    /// Libera la memoria del modo "IA lista"; todo vuelve a cargarse al usarse.
    fn warm_off(&mut self) {
        self.engine = None; // el hilo whisper en vuelo conserva su Arc
        if let Some(mut c) = self.speak_server.take() {
            let _ = c.kill();
            let _ = c.wait();
        }
        self.warm = false;
        (self.set_warm)(false);
        self.notify_stage(
            "Simple STT 💤",
            "IA en reposo: memoria liberada (se cargará al usarla)",
            3000,
        );
    }

    fn start_recording(&mut self) {
        if self.engine.is_none() {
            self.notify("Simple STT", "Cargando modelo (primera vez)…");
            if let Err(e) = self.load_engine() {
                eprintln!("no pude cargar el modelo: {e:#}");
                self.notify("Simple STT — error", &format!("Modelo: {e:#}"));
                return;
            }
        }
        self.generation += 1;
        self.recorder.start();
        self.state = State::Recording;
        (self.set_tray)(TrayState::Recording);
        let que = if self.assist { "pregunta" } else { "dictado" };
        self.notify_stage(
            "Simple STT 🔴",
            &format!("Grabando {que}… (mismo atajo para terminar)"),
            self.cfg.max_seconds as u32 * 1000,
        );
        let generation = self.generation;
        let tx = self.tx.clone();
        let max = self.cfg.max_seconds;
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(max));
            let _ = tx.send(Cmd::AutoStop(generation));
        });
        // Dictado: transcribe por chunks mientras hablas (el asistente va batch).
        if !self.assist {
            let ctl = Arc::new(AtomicU8::new(CTL_RUN));
            self.stream_ctl = Some(ctl.clone());
            let engine = self.engine.clone().expect("engine cargado al grabar");
            let recorder = self.recorder.clone();
            let tx = self.tx.clone();
            std::thread::Builder::new()
                .name("stream".into())
                .spawn(move || stream_worker(engine, recorder, ctl, generation, tx))
                .ok();
        }
    }

    fn finish_recording(&mut self) {
        // Dictado por chunks: el hilo suelta la cola pendiente y avisa con StreamEnd.
        if let Some(ctl) = self.stream_ctl.take() {
            ctl.store(CTL_FINISH, Ordering::SeqCst);
            self.state = State::Busy;
            (self.set_tray)(TrayState::Busy);
            self.notify_stage("Simple STT ⏳", "Transcribiendo la cola…", 30_000);
            return;
        }
        let samples = match self.recorder.stop() {
            Ok(s) => s,
            Err(e) => {
                eprintln!("error al detener grabación: {e:#}");
                self.state = State::Idle;
                (self.set_tray)(TrayState::Idle);
                return;
            }
        };
        self.state = State::Busy;
        (self.set_tray)(TrayState::Busy);
        self.notify_stage("Simple STT ⏳", "Transcribiendo…", 60_000);
        let engine = self.engine.clone().expect("engine cargado al grabar");
        let generation = self.generation;
        let tx = self.tx.clone();
        std::thread::Builder::new()
            .name("whisper".into())
            .spawn(move || {
                let result = engine.transcribe(&samples);
                let _ = tx.send(Cmd::Done(generation, result));
            })
            .ok();
    }

    /// Lanza el pipeline del asistente (cerebro | tts) con la pregunta por stdin.
    /// Corre en su propio grupo de procesos: Cmd::Assist lo mata para interrumpir.
    fn run_assist(&mut self, text: &str) {
        use std::os::unix::process::CommandExt as _;
        let mut child = match std::process::Command::new("sh")
            .arg("-c")
            .arg(&self.cfg.assist_cmd)
            .stdin(std::process::Stdio::piped())
            .process_group(0)
            .spawn()
        {
            Ok(c) => c,
            Err(e) => {
                eprintln!("no pude lanzar assist_cmd: {e:#}");
                self.notify("Simple STT — error", &format!("Asistente: {e}"));
                (self.set_tray)(TrayState::Idle);
                return;
            }
        };
        let pgid = child.id() as i32;
        *self.speaking.lock().unwrap() = Some(pgid);
        let mut stdin = child.stdin.take();
        let question = text.to_string();
        let speaking = self.speaking.clone();
        let tx = self.tx.clone();
        let generation = self.generation;
        std::thread::Builder::new()
            .name("assist".into())
            .spawn(move || {
                if let Some(mut s) = stdin.take() {
                    let _ = s.write_all(question.as_bytes());
                } // el drop cierra stdin → EOF para $(cat)
                let status = child.wait();
                // Si Cmd::Assist ya hizo take() (interrupción), no es un fallo.
                let interrupted = speaking.lock().unwrap().take() != Some(pgid);
                let ok = interrupted || matches!(&status, Ok(s) if s.success());
                let _ = tx.send(Cmd::AssistDone(generation, ok));
            })
            .ok();
    }

    /// Envía la transcripción a los suscriptores `watch` (ventana de pruebas).
    fn broadcast(&mut self, text: &str) {
        let line = text.replace('\n', " ");
        self.watchers
            .retain(|s| writeln!(&mut (&*s), "{line}").is_ok());
    }

    fn deliver(&self, text: &str) {
        if self.cfg.also_copy {
            let _ = inject::via_clipboard(text);
        }
        let (reply_tx, reply_rx) = std::sync::mpsc::channel();
        self.injector
            .type_text(text.to_string(), self.cfg.injection.clone(), reply_tx);
        // Espera el resultado sin bloquear el bucle principal.
        let tx = self.tx.clone();
        let text = text.to_string();
        std::thread::spawn(move || {
            // Watchdog: enigo puede colgarse sin timeout (handshake del portal o
            // socket EIS parado). Si el inyector no contesta, el texto va al
            // portapapeles con wl-copy (independiente de enigo) y se avisa.
            let result = match reply_rx.recv_timeout(Duration::from_secs(10)) {
                Ok(r) => r,
                Err(_) => inject::via_clipboard(&text).map(|()| INJECTOR_STUCK).map_err(|e| {
                    e.context("inyector colgado y el portapapeles también falló")
                }),
            };
            let _ = tx.send(Cmd::Injected(result));
        });
    }

    /// Notificación de progreso: siempre el mismo id, cada etapa reemplaza a la
    /// anterior (grabando → transcribiendo → pensando → respuesta). El
    /// assist_cmd la actualiza también con `notify-send -r STAGE_ID`.
    fn notify_stage(&self, summary: &str, body: &str, ms: u32) {
        osd_write(&format!("{ms}|{summary}|{body}"));
        if !self.cfg.notifications {
            return;
        }
        let _ = notify_rust::Notification::new()
            .appname("simple-stt")
            .id(STAGE_ID)
            .summary(summary)
            .body(body)
            .timeout(notify_rust::Timeout::Milliseconds(ms))
            .show();
    }

    fn notify(&self, summary: &str, body: &str) {
        if !self.cfg.notifications {
            return;
        }
        let _ = notify_rust::Notification::new()
            .appname("simple-stt")
            .summary(summary)
            .body(body)
            .timeout(notify_rust::Timeout::Milliseconds(2500))
            .show();
    }
}

/// Id fijo de la notificación de progreso (compartido con notify-send -r del assist_cmd).
const STAGE_ID: u32 = 43121;

/// Marcador: el watchdog de `deliver` copió al portapapeles porque el hilo
/// inyector no respondió (enigo colgado); hay que recrear el inyector.
const INJECTOR_STUCK: &str = "inyector colgado → portapapeles";

// Estados del control del hilo de dictado por chunks.
const CTL_RUN: u8 = 0;
const CTL_FINISH: u8 = 1;
const CTL_CANCEL: u8 = 2;

/// Hilo de dictado por chunks: mientras grabas, corta el audio por pausas y
/// transcribe cada frase (Cmd::Chunk) para inyectarla ya. Al recibir FINISH
/// suelta la cola pendiente; al recibir CANCEL descarta y sale (main cierra el
/// mic). whisper corre secuencial aquí, sin concurrencia.
fn stream_worker(
    engine: Arc<stt::Engine>,
    recorder: Recorder,
    ctl: Arc<AtomicU8>,
    generation: u64,
    tx: Sender<Cmd>,
) {
    let mut pending: Vec<f32> = Vec::new();
    let mut spoke = false;
    loop {
        let mode = ctl.load(Ordering::SeqCst);
        if mode == CTL_CANCEL {
            return; // main ya canceló el recorder
        }
        pending.extend(recorder.take());
        while let Some(cut) = stt::next_segment(&pending) {
            let seg: Vec<f32> = pending.drain(..cut).collect();
            if let Ok(t) = engine.transcribe(&seg) {
                if !t.is_empty() {
                    spoke = true;
                    let _ = tx.send(Cmd::Chunk(generation, t));
                }
            }
        }
        // Pausa larga: no dejes que el silencio infle el buffer sin fin.
        if pending.len() > 16_000 && stt::is_silent(&pending) {
            pending.clear();
        }
        if mode == CTL_FINISH {
            break;
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    // Cola final: cierra el mic y transcribe lo que quede.
    pending.extend(recorder.stop().unwrap_or_default());
    if let Ok(t) = engine.transcribe(&pending) {
        if !t.is_empty() {
            spoke = true;
            let _ = tx.send(Cmd::Chunk(generation, t));
        }
    }
    let _ = tx.send(Cmd::StreamEnd(generation, spoke));
}

/// Escribe una línea "ms|título|cuerpo" en el FIFO del widget OSD (osd.py).
/// Apertura no bloqueante: sin lector (OSD apagado) falla con ENXIO y se ignora.
#[cfg(target_os = "linux")]
fn osd_write(line: &str) {
    use std::os::unix::fs::OpenOptionsExt as _;
    let run = std::env::var("XDG_RUNTIME_DIR").unwrap_or_else(|_| "/tmp".into());
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .write(true)
        .custom_flags(0o4000) // O_NONBLOCK
        .open(format!("{run}/simple-stt-osd.fifo"))
    {
        let _ = writeln!(f, "{}", line.replace('\n', " "));
    }
}

#[cfg(not(target_os = "linux"))]
fn osd_write(_line: &str) {}

extern "C" {
    #[link_name = "kill"]
    fn libc_kill(pid: i32, sig: i32) -> i32;
}

/// Bucle principal compartido: consume comandos hasta Quit.
pub fn run_loop(mut daemon: Daemon, rx: Receiver<Cmd>) {
    while let Ok(cmd) = rx.recv() {
        if !daemon.handle(cmd) {
            break;
        }
    }
}

#[cfg(target_os = "linux")]
pub fn run_daemon() -> Result<()> {
    let cfg = Config::load()?;
    let (tx, rx) = std::sync::mpsc::channel();
    ipc::spawn_listener(tx.clone())?;
    crate::hotkey_linux::spawn(
        tx.clone(),
        cfg.hotkey_linux.clone(),
        cfg.hotkey_assist_linux.clone(),
    );
    let tray = Arc::new(crate::tray_linux::spawn(tx.clone())?);
    let tray2 = tray.clone();
    let tray3 = tray.clone();
    let set_tray: Box<dyn Fn(TrayState) + Send> =
        Box::new(move |s| tray.set_state(s));
    let set_warm: Box<dyn Fn(bool) + Send> =
        Box::new(move |w| tray2.set_warm(w));
    let set_tts: Box<dyn Fn(bool) + Send> =
        Box::new(move |w| tray3.set_tts(w));
    // Widget OSD de etapas (osd.py): vive lo que vive el daemon.
    let mut osd = (!cfg.osd_cmd.is_empty())
        .then(|| {
            std::process::Command::new("sh")
                .arg("-c")
                .arg(&cfg.osd_cmd)
                .spawn()
                .map_err(|e| eprintln!("no pude lanzar osd_cmd: {e:#}"))
                .ok()
        })
        .flatten();
    let daemon = Daemon::new(cfg, tx, set_tray, set_warm, set_tts)?;
    eprintln!("simple-stt listo. Usa `simple-stt toggle` (Ctrl+Alt+M) para dictar.");
    run_loop(daemon, rx);
    if let Some(c) = osd.as_mut() {
        let _ = c.kill();
        let _ = c.wait();
    }
    ipc::cleanup_socket();
    Ok(())
}

#[cfg(target_os = "macos")]
pub fn run_daemon() -> Result<()> {
    crate::tray_macos::run_daemon()
}
