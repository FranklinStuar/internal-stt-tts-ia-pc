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

fn clean(raw: &str) -> String {
    let t = raw.trim();
    // whisper marca ruido/no-habla con corchetes o paréntesis tipo [Música], (aplausos)
    if (t.starts_with('[') && t.ends_with(']')) || (t.starts_with('(') && t.ends_with(')')) {
        return String::new();
    }
    t.to_string()
}
