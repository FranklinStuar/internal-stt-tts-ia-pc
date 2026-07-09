use anyhow::{Context, Result};
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::mpsc::Sender;

use crate::app::Cmd;

pub fn socket_path() -> PathBuf {
    let dir = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    dir.join(format!("simple-stt-{}.sock", uid()))
}

fn uid() -> u32 {
    // SAFETY: getuid no tiene precondiciones.
    unsafe { libc_getuid() }
}

extern "C" {
    #[link_name = "getuid"]
    fn libc_getuid() -> u32;
}

/// Cliente: manda un comando de una línea y devuelve la respuesta.
pub fn query(cmd: &str) -> Result<String> {
    let path = socket_path();
    let mut stream = UnixStream::connect(&path).with_context(|| {
        format!(
            "no pude conectar a {} — ¿está corriendo el daemon? (simple-stt daemon)",
            path.display()
        )
    })?;
    writeln!(stream, "{cmd}")?;
    let mut reply = String::new();
    BufReader::new(stream).read_line(&mut reply)?;
    Ok(reply.trim().to_string())
}

/// Cliente CLI: manda el comando e imprime la respuesta.
pub fn send_command(cmd: &str) -> Result<()> {
    let reply = query(cmd)?;
    if !reply.is_empty() {
        println!("{reply}");
    }
    Ok(())
}

/// Conexión persistente que recibe cada transcripción como una línea.
pub fn connect_watch() -> Result<UnixStream> {
    let mut stream = UnixStream::connect(socket_path())?;
    writeln!(stream, "watch")?;
    Ok(stream)
}

/// Servidor: escucha comandos y los reenvía al hilo principal.
pub fn spawn_listener(tx: Sender<Cmd>) -> Result<()> {
    let path = socket_path();
    // Si quedó un socket huérfano de una sesión anterior, comprueba si está vivo.
    if path.exists() {
        if UnixStream::connect(&path).is_ok() {
            anyhow::bail!("ya hay un daemon corriendo ({})", path.display());
        }
        std::fs::remove_file(&path)?;
    }
    let listener = UnixListener::bind(&path)
        .with_context(|| format!("no pude crear socket {}", path.display()))?;
    std::thread::Builder::new()
        .name("ipc".into())
        .spawn(move || {
            for stream in listener.incoming().flatten() {
                handle_client(stream, &tx);
            }
        })?;
    Ok(())
}

fn handle_client(stream: UnixStream, tx: &Sender<Cmd>) {
    let read_half = match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    };
    let mut line = String::new();
    if BufReader::new(read_half).read_line(&mut line).is_err() {
        return;
    }
    match line.trim() {
        "toggle" => ack_and_send(stream, tx, Cmd::Toggle),
        "assist" => ack_and_send(stream, tx, Cmd::Assist),
        // pregunta escrita: mismo pipeline del asistente, sin micrófono
        t if t.starts_with("ask ") => {
            ack_and_send(stream, tx, Cmd::Ask(t[4..].trim().to_string()))
        }
        "chat" => ack_and_send(stream, tx, Cmd::OpenChat),
        "warm" => ack_and_send(stream, tx, Cmd::Warm(None)),
        "warm on" => ack_and_send(stream, tx, Cmd::Warm(Some(true))),
        "warm off" => ack_and_send(stream, tx, Cmd::Warm(Some(false))),
        "stop" => ack_and_send(stream, tx, Cmd::StopAll),
        "cancel" => ack_and_send(stream, tx, Cmd::Cancel),
        "quit" => ack_and_send(stream, tx, Cmd::Quit),
        // status/selftest responde el propio daemon escribiendo en el stream
        "status" => {
            let _ = tx.send(Cmd::Status(stream));
        }
        "selftest" => {
            let _ = tx.send(Cmd::SelfTest(stream, " ".into()));
        }
        // depuración: inyecta el texto dado donde esté el foco
        t if t.starts_with("type ") => {
            let _ = tx.send(Cmd::SelfTest(stream, t[5..].to_string()));
        }
        // conexión persistente: el daemon escribirá cada transcripción
        "watch" => {
            let _ = tx.send(Cmd::Watch(stream));
        }
        other => {
            let _ = writeln!(&stream, "err: comando desconocido '{other}'");
        }
    }
}

fn ack_and_send(stream: UnixStream, tx: &Sender<Cmd>, cmd: Cmd) {
    let _ = writeln!(&stream, "ok");
    let _ = tx.send(cmd);
}

pub fn cleanup_socket() {
    let _ = std::fs::remove_file(socket_path());
}
