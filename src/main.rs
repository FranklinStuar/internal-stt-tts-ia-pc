mod app;
mod audio;
mod config;
#[cfg(target_os = "linux")]
mod hotkey_linux;
mod icons;
mod inject;
mod ipc;
mod stt;
mod testwin;
#[cfg(target_os = "linux")]
mod tray_linux;
#[cfg(target_os = "macos")]
mod tray_macos;

use anyhow::Result;

const USAGE: &str = "\
simple-stt — dictado por voz que escribe donde tengas el foco

Uso:
  simple-stt daemon    Arranca el daemon (tray + micrófono). Por defecto si no hay argumentos.
  simple-stt toggle    Inicia/detiene la grabación (asócialo a Ctrl+Alt+M).
  simple-stt assist    Pregunta al asistente de voz / interrumpe su respuesta (Ctrl+Alt+V).
  simple-stt ask TXT   Pregunta ESCRITA al asistente (responde hablando; útil en reuniones).
  simple-stt chat      Abre la ventana de conversación (escribir o hablar, con historial).
  simple-stt warm [on|off]  Modo \"IA lista\": whisper + voz precargados en RAM (sin arg: conmuta).
  simple-stt cancel    Descarta la grabación en curso.
  simple-stt stop      Detiene todo: grabación, transcripción y respuesta hablada.
  simple-stt status    Estado del daemon.
  simple-stt quit      Cierra el daemon.
  simple-stt test      Abre la ventana de pruebas (dicta y ve el texto en vivo).
  simple-stt stt F.wav Transcribe un WAV (PCM 16-bit) y lo imprime — para depurar.
  simple-stt selftest  Prueba la inyección de texto (escribe un espacio) y dice el método.
  simple-stt type TXT  Inyecta TXT donde esté el foco — para depurar la inyección.
";

fn main() -> Result<()> {
    let arg = std::env::args().nth(1);
    match arg.as_deref() {
        None | Some("daemon") => app::run_daemon(),
        Some("toggle") => ipc::send_command("toggle"),
        Some("assist") => ipc::send_command("assist"),
        Some("ask") => {
            let text: Vec<String> = std::env::args().skip(2).collect();
            let text = text.join(" ").replace('\n', " ");
            if text.trim().is_empty() {
                eprintln!("uso: simple-stt ask <pregunta>");
                std::process::exit(2);
            }
            ipc::send_command(&format!("ask {text}"))
        }
        Some("chat") => ipc::send_command("chat"),
        Some("warm") => {
            let arg = std::env::args().nth(2).unwrap_or_default();
            match arg.as_str() {
                "" => ipc::send_command("warm"),
                "on" | "off" => ipc::send_command(&format!("warm {arg}")),
                other => {
                    eprintln!("uso: simple-stt warm [on|off] (no '{other}')");
                    std::process::exit(2);
                }
            }
        }
        Some("cancel") => ipc::send_command("cancel"),
        Some("stop") => ipc::send_command("stop"),
        Some("status") => ipc::send_command("status"),
        Some("quit") => ipc::send_command("quit"),
        Some("selftest") => ipc::send_command("selftest"),
        Some("type") => {
            let text: Vec<String> = std::env::args().skip(2).collect();
            ipc::send_command(&format!("type {}", text.join(" ")))
        }
        Some("test") => testwin::run(),
        Some("stt") => {
            let file = std::env::args().nth(2).unwrap_or_default();
            if file.is_empty() {
                eprintln!("uso: simple-stt stt <archivo.wav>");
                std::process::exit(2);
            }
            transcribe_file(&file)
        }
        Some("-h") | Some("--help") | Some("help") => {
            print!("{USAGE}");
            Ok(())
        }
        Some(other) => {
            eprintln!("argumento desconocido: {other}\n\n{USAGE}");
            std::process::exit(2);
        }
    }
}

/// Depuración: transcribe un WAV PCM 16-bit y muestra tiempo y texto.
fn transcribe_file(path: &str) -> Result<()> {
    let cfg = config::Config::load()?;
    let model = config::ensure_model(&cfg)?;
    let (samples, channels, rate) = read_wav_pcm16(path)?;
    let samples = audio::to_whisper_mono(&samples, channels, rate);
    let engine = stt::Engine::load(&model, &cfg.language, cfg.effective_threads())?;
    let t0 = std::time::Instant::now();
    let text = engine.transcribe(&samples)?;
    eprintln!(
        "[{} muestras a 16 kHz, transcrito en {:.2}s]",
        samples.len(),
        t0.elapsed().as_secs_f32()
    );
    println!("{text}");
    Ok(())
}

/// Lector WAV mínimo: solo PCM 16-bit little-endian.
fn read_wav_pcm16(path: &str) -> Result<(Vec<f32>, u16, u32)> {
    use anyhow::Context;
    let bytes = std::fs::read(path).with_context(|| format!("no pude leer {path}"))?;
    anyhow::ensure!(bytes.len() > 44 && &bytes[..4] == b"RIFF" && &bytes[8..12] == b"WAVE",
        "no es un WAV válido");
    let mut pos = 12;
    let mut fmt: Option<(u16, u16, u32)> = None; // (formato, canales, tasa)
    while pos + 8 <= bytes.len() {
        let id = &bytes[pos..pos + 4];
        let size = u32::from_le_bytes(bytes[pos + 4..pos + 8].try_into()?) as usize;
        let body = pos + 8;
        match id {
            b"fmt " if body + 16 <= bytes.len() => {
                fmt = Some((
                    u16::from_le_bytes(bytes[body..body + 2].try_into()?),
                    u16::from_le_bytes(bytes[body + 2..body + 4].try_into()?),
                    u32::from_le_bytes(bytes[body + 4..body + 8].try_into()?),
                ));
            }
            b"data" => {
                let (format, channels, rate) =
                    fmt.context("WAV sin chunk fmt antes de data")?;
                anyhow::ensure!(format == 1, "solo soporto WAV PCM (formato {format})");
                let end = (body + size).min(bytes.len());
                let samples: Vec<f32> = bytes[body..end]
                    .chunks_exact(2)
                    .map(|b| i16::from_le_bytes([b[0], b[1]]) as f32 / i16::MAX as f32)
                    .collect();
                return Ok((samples, channels, rate));
            }
            _ => {}
        }
        pos = body + size + (size & 1);
    }
    anyhow::bail!("WAV sin chunk data")
}
