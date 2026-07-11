use anyhow::{anyhow, Context, Result};
use enigo::{Direction, Enigo, Key, Keyboard, Settings};
use std::io::Write;
use std::process::{Command, Stdio};
use std::sync::mpsc::{Receiver, Sender};

pub enum InjectCmd {
    /// Prepara la conexión (en Wayland/KDE dispara el diálogo de permiso
    /// del portal una sola vez, al arrancar, no en mitad de un dictado).
    Warmup,
    /// Escribe el texto; responde con el método que funcionó.
    Type {
        text: String,
        methods: Vec<String>,
        reply: Sender<Result<&'static str>>,
    },
}

/// La conexión de enigo (portal/libei) debe reutilizarse: crearla por dictado
/// significaría un diálogo de permiso cada vez. Vive en su propio hilo para
/// que un portal sin responder nunca bloquee el daemon.
pub struct Injector {
    tx: Sender<InjectCmd>,
}

impl Injector {
    pub fn spawn() -> Result<Self> {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::Builder::new()
            .name("inject".into())
            .spawn(move || inject_thread(rx))?;
        let _ = tx.send(InjectCmd::Warmup);
        Ok(Self { tx })
    }

    pub fn type_text(&self, text: String, methods: Vec<String>, reply: Sender<Result<&'static str>>) {
        let _ = self.tx.send(InjectCmd::Type {
            text,
            methods,
            reply,
        });
    }
}

fn inject_thread(rx: Receiver<InjectCmd>) {
    let mut enigo: Option<Enigo> = None;
    while let Ok(cmd) = rx.recv() {
        match cmd {
            InjectCmd::Warmup => {
                if enigo.is_none() {
                    match new_enigo() {
                        Ok(e) => enigo = Some(e),
                        Err(e) => eprintln!("enigo no disponible: {e:#}"),
                    }
                }
            }
            InjectCmd::Type {
                text,
                methods,
                reply,
            } => {
                let _ = reply.send(try_methods(&mut enigo, &text, &methods));
            }
        }
    }
}

fn try_methods(
    enigo: &mut Option<Enigo>,
    text: &str,
    methods: &[String],
) -> Result<&'static str> {
    let mut errors = Vec::new();
    for m in methods {
        let attempt: Result<&'static str> = match m.as_str() {
            "enigo" => via_enigo(enigo, text).map(|()| "enigo"),
            "wtype" => via_cmd_stdin("wtype", &["-"], text).map(|()| "wtype"),
            "ydotool" => {
                via_cmd_stdin("ydotool", &["type", "--file", "-"], text).map(|()| "ydotool")
            }
            "clipboard" => via_clipboard(text).map(|()| "clipboard"),
            other => Err(anyhow!("método desconocido '{other}'")),
        };
        match attempt {
            Ok(name) => {
                if !errors.is_empty() {
                    // los métodos previos fallaron: dejar rastro en el journal
                    eprintln!("inyección degradada a '{name}': {}", errors.join(" | "));
                }
                return Ok(name);
            }
            Err(e) => errors.push(format!("{m}: {e:#}")),
        }
    }
    Err(anyhow!(
        "ningún método de inyección funcionó:\n  {}",
        errors.join("\n  ")
    ))
}

/// enigo tiene `.unwrap()` internos (backend libei/portal) que pueden hacer
/// panic; los capturamos para que el hilo inyector nunca muera.
fn new_enigo() -> Result<Enigo> {
    // Nuestro enigo vendorizado lee/guarda aquí el restore_token del portal:
    // el diálogo de permiso de KDE aparece solo la primera vez.
    #[cfg(target_os = "linux")]
    if std::env::var_os("ENIGO_RESTORE_TOKEN_FILE").is_none() {
        let token = dirs::state_dir()
            .unwrap_or_else(std::env::temp_dir)
            .join("simple-stt")
            .join("portal-token");
        std::env::set_var("ENIGO_RESTORE_TOKEN_FILE", &token);
    }
    std::panic::catch_unwind(|| Enigo::new(&Settings::default()))
        .map_err(|_| anyhow!("enigo hizo panic al conectar (¿portal RemoteDesktop denegado?)"))?
        .map_err(|e| anyhow!("Enigo::new: {e}"))
}

fn via_enigo(enigo: &mut Option<Enigo>, text: &str) -> Result<()> {
    if enigo.is_none() {
        *enigo = Some(new_enigo()?);
    }
    let con = enigo.as_mut().expect("recién creado");
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| type_paced(con, text)));
    let result = match result {
        Ok(Ok(())) => Ok(()),
        Ok(Err(e)) => Err(anyhow!("enigo.text: {e}")),
        Err(_) => Err(anyhow!("enigo hizo panic al escribir")),
    };
    if result.is_err() {
        // conexión rota (p. ej. permiso revocado): descartar para reintentar
        *enigo = None;
    }
    result
}

/// Teclea carácter a carácter con una pausa tras cada no-ASCII. En libei los
/// acentuados y la ñ se componen con tecla muerta (deadacute + vocal); enigo
/// dispara los caracteres sin pausa, así que el compositor aún compone el
/// acento cuando ya llegó la letra siguiente y el acento cae fuera de lugar.
/// La pausa deja que termine la composición antes del próximo carácter.
/// ponytail: ACCENT_DELAY_MS es la perilla; súbela si aún se descoloca.
fn type_paced(con: &mut Enigo, text: &str) -> enigo::InputResult<()> {
    const ACCENT_DELAY_MS: u64 = 30;
    for c in text.chars() {
        con.key(Key::Unicode(c), Direction::Click)?;
        if !c.is_ascii() {
            std::thread::sleep(std::time::Duration::from_millis(ACCENT_DELAY_MS));
        }
    }
    Ok(())
}

fn via_cmd_stdin(bin: &str, args: &[&str], text: &str) -> Result<()> {
    which(bin)?;
    let mut child = Command::new(bin)
        .args(args)
        .stdin(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    child
        .stdin
        .as_mut()
        .context("sin stdin")?
        .write_all(text.as_bytes())?;
    let out = child.wait_with_output()?;
    if !out.status.success() {
        anyhow::bail!("{bin} falló: {}", String::from_utf8_lossy(&out.stderr));
    }
    Ok(())
}

/// Último recurso: deja el texto en el portapapeles.
///
/// OJO: no usar via_cmd_stdin aquí — wl-copy se bifurca para servir el
/// portapapeles y el hijo hereda el pipe de stderr; wait_with_output() espera
/// el EOF de ese pipe y se queda colgado hasta que algo reemplace el
/// portapapeles. stderr a null + wait() simple.
pub fn via_clipboard(text: &str) -> Result<()> {
    #[cfg(target_os = "macos")]
    let bin = "pbcopy";
    #[cfg(target_os = "linux")]
    let bin = "wl-copy";
    which(bin)?;
    let mut child = Command::new(bin)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    child
        .stdin
        .take()
        .context("sin stdin")?
        .write_all(text.as_bytes())?;
    let status = child.wait()?;
    if !status.success() {
        anyhow::bail!("{bin} falló (status {status})");
    }
    Ok(())
}

fn which(bin: &str) -> Result<()> {
    let found = std::env::var_os("PATH")
        .map(|paths| std::env::split_paths(&paths).any(|dir| dir.join(bin).is_file()))
        .unwrap_or(false);
    if found {
        Ok(())
    } else {
        Err(anyhow!("'{bin}' no está instalado"))
    }
}
