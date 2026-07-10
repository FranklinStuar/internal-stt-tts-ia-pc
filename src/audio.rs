use anyhow::{anyhow, Context, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex};

pub const WHISPER_SAMPLE_RATE: u32 = 16_000;

pub enum AudioCmd {
    Start,
    /// Drena lo capturado hasta ahora (mono 16 kHz) sin cerrar el stream:
    /// lectura incremental para el dictado por chunks.
    Take(Sender<Vec<f32>>),
    /// Detiene y devuelve las muestras a 16 kHz mono.
    Stop(Sender<Result<Vec<f32>>>),
    Cancel,
}

/// El stream de cpal no es Send, así que vive en su propio hilo
/// y se controla por canal.
#[derive(Clone)]
pub struct Recorder {
    tx: Sender<AudioCmd>,
}

impl Recorder {
    pub fn spawn() -> Result<Self> {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::Builder::new()
            .name("audio".into())
            .spawn(move || audio_thread(rx))?;
        Ok(Self { tx })
    }

    pub fn start(&self) {
        let _ = self.tx.send(AudioCmd::Start);
    }

    pub fn cancel(&self) {
        let _ = self.tx.send(AudioCmd::Cancel);
    }

    /// Muestras capturadas desde el último `take`/`start` (mono 16 kHz).
    /// Vacío si no hay grabación activa. No cierra el stream.
    pub fn take(&self) -> Vec<f32> {
        let (tx, rx) = std::sync::mpsc::channel();
        if self.tx.send(AudioCmd::Take(tx)).is_err() {
            return Vec::new();
        }
        rx.recv().unwrap_or_default()
    }

    pub fn stop(&self) -> Result<Vec<f32>> {
        let (tx, rx) = std::sync::mpsc::channel();
        self.tx
            .send(AudioCmd::Stop(tx))
            .map_err(|_| anyhow!("hilo de audio muerto"))?;
        rx.recv().map_err(|_| anyhow!("hilo de audio muerto"))?
    }
}

struct Capture {
    _stream: cpal::Stream,
    buf: Arc<Mutex<Vec<f32>>>,
    sample_rate: u32,
    channels: u16,
}

fn audio_thread(rx: Receiver<AudioCmd>) {
    let mut capture: Option<Capture> = None;
    while let Ok(cmd) = rx.recv() {
        match cmd {
            AudioCmd::Start => {
                if capture.is_none() {
                    match start_capture() {
                        Ok(c) => capture = Some(c),
                        Err(e) => eprintln!("error al abrir micrófono: {e:#}"),
                    }
                }
            }
            AudioCmd::Cancel => {
                capture = None;
            }
            AudioCmd::Take(reply) => {
                let out = match &capture {
                    Some(c) => {
                        let raw = std::mem::take(&mut *c.buf.lock().unwrap());
                        to_whisper_mono(&raw, c.channels, c.sample_rate)
                    }
                    None => Vec::new(),
                };
                let _ = reply.send(out);
            }
            AudioCmd::Stop(reply) => {
                let result = match capture.take() {
                    Some(c) => {
                        let raw = std::mem::take(&mut *c.buf.lock().unwrap());
                        let (channels, sample_rate) = (c.channels, c.sample_rate);
                        drop(c); // cierra el stream antes de procesar
                        Ok(to_whisper_mono(&raw, channels, sample_rate))
                    }
                    None => Err(anyhow!("no había grabación activa")),
                };
                let _ = reply.send(result);
            }
        }
    }
}

fn start_capture() -> Result<Capture> {
    let host = cpal::default_host();
    let device = host
        .default_input_device()
        .context("no hay dispositivo de entrada (micrófono) por defecto")?;
    let config = device
        .default_input_config()
        .context("no pude leer configuración del micrófono")?;
    let sample_rate = config.sample_rate();
    let channels = config.channels();
    let stream_config: cpal::StreamConfig = config.clone().into();
    let buf = Arc::new(Mutex::new(Vec::<f32>::with_capacity(
        sample_rate as usize * 60,
    )));
    let err_fn = |e| eprintln!("error de stream de audio: {e}");

    let stream = match config.sample_format() {
        cpal::SampleFormat::F32 => {
            let buf = buf.clone();
            device.build_input_stream(
                stream_config.clone(),
                move |data: &[f32], _| buf.lock().unwrap().extend_from_slice(data),
                err_fn,
                None,
            )?
        }
        cpal::SampleFormat::I16 => {
            let buf = buf.clone();
            device.build_input_stream(
                stream_config.clone(),
                move |data: &[i16], _| {
                    buf.lock()
                        .unwrap()
                        .extend(data.iter().map(|&s| s as f32 / i16::MAX as f32))
                },
                err_fn,
                None,
            )?
        }
        cpal::SampleFormat::U16 => {
            let buf = buf.clone();
            device.build_input_stream(
                stream_config.clone(),
                move |data: &[u16], _| {
                    buf.lock().unwrap().extend(
                        data.iter()
                            .map(|&s| (s as f32 - 32768.0) / 32768.0),
                    )
                },
                err_fn,
                None,
            )?
        }
        other => anyhow::bail!("formato de audio no soportado: {other:?}"),
    };
    stream.play()?;
    Ok(Capture {
        _stream: stream,
        buf,
        sample_rate,
        channels,
    })
}

/// Mezcla a mono y remuestrea (lineal) a 16 kHz.
pub fn to_whisper_mono(raw: &[f32], channels: u16, sample_rate: u32) -> Vec<f32> {
    let channels = channels.max(1) as usize;
    let mono: Vec<f32> = if channels == 1 {
        raw.to_vec()
    } else {
        raw.chunks_exact(channels)
            .map(|frame| frame.iter().sum::<f32>() / channels as f32)
            .collect()
    };
    if sample_rate == WHISPER_SAMPLE_RATE || sample_rate == 0 {
        return mono;
    }
    let ratio = sample_rate as f64 / WHISPER_SAMPLE_RATE as f64;
    let out_len = (mono.len() as f64 / ratio) as usize;
    let mut out = Vec::with_capacity(out_len);
    for i in 0..out_len {
        let pos = i as f64 * ratio;
        let idx = pos as usize;
        let frac = (pos - idx as f64) as f32;
        let a = mono[idx.min(mono.len() - 1)];
        let b = mono[(idx + 1).min(mono.len() - 1)];
        out.push(a + (b - a) * frac);
    }
    out
}
