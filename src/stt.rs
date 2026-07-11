use anyhow::{Context, Result};
use std::path::Path;
use whisper_rs::{FullParams, SamplingStrategy, WhisperContext, WhisperContextParameters};

pub struct Engine {
    ctx: WhisperContext,
    language: Option<String>,
    threads: i32,
}

impl Engine {
    pub fn load(model: &Path, language: &str, threads: i32) -> Result<Self> {
        let mut params = WhisperContextParameters::default();
        params.use_gpu(true); // en CPU-only builds es no-op; en Metal (mac) acelera mucho
        params.flash_attn(true);
        let ctx = WhisperContext::new_with_params(
            model.to_str().context("ruta de modelo no UTF-8")?,
            params,
        )
        .with_context(|| format!("no pude cargar el modelo {}", model.display()))?;
        let language = match language {
            "" | "auto" => None,
            l => Some(l.to_string()),
        };
        Ok(Self {
            ctx,
            language,
            threads,
        })
    }

    /// `samples`: 16 kHz mono f32 en [-1, 1].
    pub fn transcribe(&self, samples: &[f32]) -> Result<String> {
        if samples.len() < 3200 {
            // < 0.2 s: nada útil que transcribir
            return Ok(String::new());
        }
        // Con silencio/ruido de fondo whisper alucina texto: si la energía es
        // ínfima, no hay habla que transcribir.
        let rms = (samples.iter().map(|s| s * s).sum::<f32>() / samples.len() as f32).sqrt();
        if rms < 0.004 {
            return Ok(String::new());
        }
        let mut state = self.ctx.create_state().context("create_state falló")?;
        let mut params = FullParams::new(SamplingStrategy::Greedy { best_of: 1 });
        params.set_n_threads(self.threads);
        params.set_language(self.language.as_deref());
        params.set_translate(false);
        params.set_print_special(false);
        params.set_print_progress(false);
        params.set_print_realtime(false);
        params.set_print_timestamps(false);
        params.set_suppress_blank(true);
        params.set_suppress_nst(true);
        params.set_no_context(true);
        params.set_token_timestamps(false);
        // El encoder procesa siempre una ventana de 30 s (1500 posiciones).
        // Para dictados cortos, recortar el contexto a la duración real
        // acelera mucho sin pérdida apreciable (mismo truco que el ejemplo
        // "stream" de whisper.cpp). 50 posiciones por segundo + margen.
        let secs = samples.len() as f64 / 16_000.0;
        let audio_ctx = ((secs * 50.0).ceil() as i32 + 128).min(1500);
        params.set_audio_ctx(audio_ctx);

        state.full(params, samples).context("transcripción falló")?;

        let mut text = String::new();
        for i in 0..state.full_n_segments() {
            if let Some(seg) = state.get_segment(i) {
                if let Ok(s) = seg.to_str_lossy() {
                    text.push_str(&s);
                }
            }
        }
        Ok(clean(&text))
    }
}

// --- Segmentación por pausas (VAD) para el dictado por chunks ---
// Perillas de calibración: afínalas de oído según el ruido de fondo real.
const FRAME: usize = 480; // 30 ms @ 16 kHz
const SILENCE_RMS: f32 = 0.006; // frame por debajo = silencio
const SILENCE_FRAMES: usize = 17; // ~510 ms de silencio cierran una frase
const MAX_SAMPLES: usize = 16_000 * 12; // corte forzado a 12 s sin pausas

/// Dado el buffer pendiente (mono 16 kHz), devuelve dónde cortar una frase ya
/// terminada: fin de una racha de habla seguida de ≥ `SILENCE_FRAMES` de
/// silencio, o `MAX_SAMPLES` si es un monólogo sin pausas. `None` = aún no.
pub fn next_segment(pending: &[f32]) -> Option<usize> {
    let voiced = |f: usize| -> bool {
        let s = &pending[f * FRAME..(f * FRAME + FRAME).min(pending.len())];
        let rms = (s.iter().map(|x| x * x).sum::<f32>() / s.len().max(1) as f32).sqrt();
        rms >= SILENCE_RMS
    };
    let frames = pending.len() / FRAME;
    let mut seen_speech = false;
    let mut silence_run = 0usize;
    for f in 0..frames {
        if voiced(f) {
            seen_speech = true;
            silence_run = 0;
        } else {
            silence_run += 1;
            // Fin de frase: hubo habla y ahora silencio suficiente. Cortar al
            // inicio de la racha de silencio (el silencio queda en el pendiente).
            if seen_speech && silence_run >= SILENCE_FRAMES {
                return Some((f + 1 - silence_run) * FRAME);
            }
        }
    }
    if pending.len() >= MAX_SAMPLES {
        return Some(MAX_SAMPLES);
    }
    None
}

/// ¿El pendiente es puro silencio? Para recortar pausas largas entre frases y
/// no acumular buffer sin fin.
pub fn is_silent(pending: &[f32]) -> bool {
    let rms = (pending.iter().map(|x| x * x).sum::<f32>() / pending.len().max(1) as f32).sqrt();
    rms < SILENCE_RMS
}

// Frases que whisper (entrenado con subtítulos de YouTube) alucina sobre
// silencio o ruido: "¡Suscríbete!", créditos de Amara, etc. En dictado real
// no aparecen, así que un segmento que las contiene es basura, no habla.
// ponytail: lista afinable; añade la que veas alucinar en logs.
const HALLUCINATIONS: &[&str] = &[
    "suscríbete",
    "suscribete",
    "suscríbanse",
    "suscribirte",
    "amara.org",
    "subtítulos realizados por",
    "subtitulos realizados por",
    "subtítulos por la comunidad",
];

fn clean(raw: &str) -> String {
    let t = raw.trim();
    // whisper marca ruido/no-habla con corchetes o paréntesis tipo [Música], (aplausos)
    if (t.starts_with('[') && t.ends_with(']')) || (t.starts_with('(') && t.ends_with(')')) {
        return String::new();
    }
    let low = t.to_lowercase();
    if HALLUCINATIONS.iter().any(|h| low.contains(h)) {
        return String::new();
    }
    t.to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn segment_cuts_on_pause() {
        // 0.5 s de habla + 0.6 s de silencio + 0.3 s de habla.
        let mut buf = vec![0.2f32; 8_000]; // habla (RMS alto)
        buf.extend(std::iter::repeat(0.0).take(9_600)); // silencio > SILENCE_FRAMES
        buf.extend(std::iter::repeat(0.2).take(4_800)); // más habla
        let cut = next_segment(&buf).expect("debe cortar tras la pausa");
        // Corta al inicio del silencio (~8_000), no arrastra la 2ª frase.
        assert!((7_500..8_500).contains(&cut), "cut = {cut}");
    }

    #[test]
    fn no_cut_without_pause() {
        let buf = vec![0.2f32; 16_000]; // 1 s de habla continua, corta
        assert_eq!(next_segment(&buf), None);
    }

    #[test]
    fn forced_cut_on_monologue() {
        let buf = vec![0.2f32; MAX_SAMPLES + 1000]; // > 12 s sin pausa
        assert_eq!(next_segment(&buf), Some(MAX_SAMPLES));
    }

    #[test]
    fn clean_drops_hallucinations() {
        assert_eq!(clean("¡Suscríbete!"), "");
        assert_eq!(clean("Subtítulos realizados por la comunidad de Amara.org"), "");
        assert_eq!(clean("[Música]"), "");
        // habla real intacta
        assert_eq!(clean("  hola qué tal  "), "hola qué tal");
    }
}
