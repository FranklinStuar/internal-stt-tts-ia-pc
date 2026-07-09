use anyhow::{Context, Result};
use serde::Deserialize;
use std::path::PathBuf;

pub const DEFAULT_MODEL_FILE: &str = "ggml-small-q5_1.bin";
pub const DEFAULT_MODEL_URL: &str =
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin";

#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct Config {
    /// Ruta al modelo ggml de whisper. Vacío = ubicación por defecto en datos locales.
    pub model_path: String,
    /// URL de descarga si el modelo no existe todavía.
    pub model_url: String,
    /// "auto" detecta idioma; "es", "en", ... fuerzan uno (más rápido y estable).
    pub language: String,
    /// 0 = usar todos los núcleos físicos disponibles (máx 8).
    pub threads: usize,
    /// Tope de grabación en segundos; al llegar se transcribe automáticamente.
    pub max_seconds: u64,
    /// Cargar el modelo al arrancar (respuesta inmediata) o al primer uso (menos RAM en reposo).
    pub preload_model: bool,
    /// Métodos de inyección de texto en orden de preferencia.
    pub injection: Vec<String>,
    /// Copiar también al portapapeles cada transcripción.
    pub also_copy: bool,
    /// Mostrar notificaciones de escritorio.
    pub notifications: bool,
    /// Hotkey global en macOS (formato de global-hotkey, p. ej. "Cmd+Alt+M").
    pub hotkey_mac: String,
    /// Hotkey global en Linux/KDE; el daemon lo registra en KGlobalAccel.
    /// También puedes cambiarlo en Preferencias del sistema → Atajos → simple-stt.
    pub hotkey_linux: String,
    /// Hotkey del asistente de voz (pregunta → respuesta hablada; también interrumpe).
    pub hotkey_assist_linux: String,
    /// Pipeline shell del asistente: recibe la transcripción por stdin y debe
    /// reproducir la respuesta (cerebro | tts). Corre en su propio grupo de
    /// procesos para poder interrumpirlo con el mismo atajo.
    pub assist_cmd: String,
    /// Comando del widget OSD (osd.py): el daemon lo lanza al arrancar y lo
    /// cierra al salir. Vacío = sin OSD. Lee el FIFO simple-stt-osd.fifo.
    pub osd_cmd: String,
    /// Servidor TTS residente para el modo "IA lista" (simple-stt warm):
    /// se lanza al activarlo y se mata al desactivarlo. Vacío = solo whisper.
    pub speak_server_cmd: String,
    /// Ventana de conversación (chat.py): escribir o hablar y ver el hilo.
    pub chat_cmd: String,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            model_path: String::new(),
            model_url: DEFAULT_MODEL_URL.to_string(),
            language: "auto".to_string(),
            threads: 0,
            max_seconds: 120,
            preload_model: true,
            injection: vec![
                "enigo".into(),
                "wtype".into(),
                "ydotool".into(),
                "clipboard".into(),
            ],
            also_copy: false,
            notifications: true,
            hotkey_mac: "Cmd+Alt+M".to_string(),
            hotkey_linux: "Ctrl+Alt+M".to_string(),
            hotkey_assist_linux: "Ctrl+Alt+V".to_string(),
            // notify-send -r 43121 actualiza la notificación de progreso del daemon (STAGE_ID).
            assist_cmd: "q=\"$(cat)\"; resp=\"$(mmx text chat --quiet --system 'Eres un asistente de voz en español. Responde breve: máximo cuatro frases habladas, sin markdown, sin listas, sin URLs.' --message \"Usuario: $q\")\" && notify-send -r 43121 -a simple-stt -t 8000 'Simple STT 🔊' \"$resp\"; printf '%s' \"$resp\" | speak.py".to_string(),
            osd_cmd: String::new(),
            speak_server_cmd: "speak.py --serve".to_string(),
            chat_cmd: "chat.py".to_string(),
        }
    }
}

impl Config {
    pub fn load() -> Result<Self> {
        let path = config_file();
        if !path.exists() {
            return Ok(Self::default());
        }
        let raw = std::fs::read_to_string(&path)
            .with_context(|| format!("no pude leer {}", path.display()))?;
        toml::from_str(&raw).with_context(|| format!("config inválida en {}", path.display()))
    }

    pub fn model_path(&self) -> PathBuf {
        if self.model_path.is_empty() {
            data_dir().join("models").join(DEFAULT_MODEL_FILE)
        } else if let Some(rest) = self.model_path.strip_prefix("~/") {
            dirs::home_dir().unwrap_or_default().join(rest)
        } else {
            PathBuf::from(&self.model_path)
        }
    }

    pub fn effective_threads(&self) -> i32 {
        if self.threads > 0 {
            return self.threads as i32;
        }
        // whisper.cpp rinde peor con hyperthreads: usa núcleos físicos.
        (physical_cores().min(8)) as i32
    }
}

fn physical_cores() -> usize {
    let logical = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4);
    #[cfg(target_os = "linux")]
    {
        // "cpu cores" en /proc/cpuinfo = núcleos físicos por socket.
        if let Ok(info) = std::fs::read_to_string("/proc/cpuinfo") {
            if let Some(n) = info
                .lines()
                .find(|l| l.starts_with("cpu cores"))
                .and_then(|l| l.split(':').nth(1))
                .and_then(|v| v.trim().parse::<usize>().ok())
            {
                if n > 0 {
                    return n;
                }
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(out) = std::process::Command::new("sysctl")
            .args(["-n", "hw.physicalcpu"])
            .output()
        {
            if let Ok(n) = String::from_utf8_lossy(&out.stdout).trim().parse::<usize>() {
                if n > 0 {
                    return n;
                }
            }
        }
    }
    logical
}

pub fn config_file() -> PathBuf {
    dirs::config_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("simple-stt")
        .join("config.toml")
}

pub fn data_dir() -> PathBuf {
    dirs::data_local_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("simple-stt")
}

/// Descarga el modelo con curl si no existe. Bloquea hasta terminar.
pub fn ensure_model(cfg: &Config) -> Result<PathBuf> {
    let path = cfg.model_path();
    if path.exists() {
        return Ok(path);
    }
    let dir = path.parent().context("ruta de modelo sin directorio")?;
    std::fs::create_dir_all(dir)?;
    let tmp = path.with_extension("part");
    eprintln!(
        "Descargando modelo ({} → {}) …",
        cfg.model_url,
        path.display()
    );
    let status = std::process::Command::new("curl")
        .args(["-L", "--fail", "--progress-bar", "-o"])
        .arg(&tmp)
        .arg(&cfg.model_url)
        .status()
        .context("no pude ejecutar curl (¿instalado?)")?;
    if !status.success() {
        let _ = std::fs::remove_file(&tmp);
        anyhow::bail!("descarga del modelo falló (curl status {status})");
    }
    std::fs::rename(&tmp, &path)?;
    eprintln!("Modelo listo: {}", path.display());
    Ok(path)
}
