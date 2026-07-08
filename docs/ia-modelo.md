# IA y modelo de voz

## Motor: whisper.cpp vía whisper-rs

La transcripción la hace [whisper.cpp](https://github.com/ggerganov/whisper.cpp), la implementación en C/C++ del modelo Whisper de OpenAI, a través de los bindings [whisper-rs](https://crates.io/crates/whisper-rs) 0.16 (`Cargo.toml`). Todo corre en local: ni el audio ni el texto salen de la máquina.

¿Por qué whisper.cpp y no llama.cpp? Comparten el mismo runtime de tensores (**ggml**) — cuantización, SIMD, backends de GPU —, pero llama.cpp está especializado en modelos de lenguaje de texto y whisper.cpp en el pipeline concreto de Whisper: espectrograma mel, encoder de audio y decoder de texto. Para voz→texto, whisper.cpp es la pieza correcta del mismo ecosistema.

Toda la integración vive en `src/stt.rs` (`struct Engine`): `Engine::load` carga el modelo una vez (con `use_gpu(true)` y `flash_attn(true)` en `WhisperContextParameters`) y `Engine::transcribe` crea un estado nuevo por dictado. En macOS `whisper-rs` se compila con la feature `metal` (`Cargo.toml`), con lo que `use_gpu(true)` activa la GPU; en builds solo-CPU es un no-op.

## Modelo por defecto: ggml-small-q5_1

- **Archivo**: `ggml-small-q5_1.bin`, ~190 MB (constantes `DEFAULT_MODEL_FILE` y `DEFAULT_MODEL_URL` en `src/config.rs`).
- **Qué es**: Whisper *small* multilingüe (va bien en español), cuantizado a ~5 bits (q5_1). Cumple de sobra el requisito del proyecto de mantenerse por debajo de 1 GB.
- **Dónde vive**: `~/.local/share/simple-stt/models/` en Linux, `~/Library/Application Support/simple-stt/models/` en macOS (`config::data_dir()` usa `dirs::data_local_dir()`).
- **Cómo llega ahí**: los instaladores (`install/linux.sh`, `install/macos.sh`) lo descargan con `curl`; y si falta en tiempo de ejecución, `config::ensure_model` lo descarga automáticamente desde HuggingFace (`curl -L --fail --progress-bar` a un `.part` que se renombra al terminar, para no dejar descargas a medias como modelo válido).

### Modelos alternativos

Cualquier modelo en formato ggml de whisper.cpp sirve; se cambia con `model_path` y `model_url` en `config.toml` (ver `docs/backend.md`). URLs: `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<modelo>.bin`.

| Modelo | Tamaño | Nota |
|---|---|---|
| `ggml-base-q5_1` | ~60 MB | rápido, calidad justa |
| `ggml-small-q5_1` | ~190 MB | **por defecto** — buen español |
| `ggml-medium-q5_0` | ~540 MB | mejor calidad, más lento en CPU |

## Optimizaciones de latencia

Todas están en `src/stt.rs` y `src/config.rs`, y responden a un objetivo: que un dictado corto tarde segundos, no decenas de segundos, en una CPU de portátil.

1. **Idioma fijado (`language = "es"`)**. Con `"auto"`, whisper hace una pasada extra del encoder para detectar el idioma. Fijarlo con `params.set_language(...)` la elimina: **~2× más rápido**. Por eso los instaladores crean la config con `language = "es"`; el valor por defecto del código es `"auto"` (`src/config.rs`).

2. **`audio_ctx` recortado a la duración real**. El encoder de Whisper procesa siempre una ventana de 30 s (1500 posiciones), aunque el audio dure 5. `Engine::transcribe` calcula `audio_ctx = ceil(segundos × 50) + 128`, con tope 1500 — 50 posiciones por segundo más un margen —, el mismo truco que usa el ejemplo `stream` de whisper.cpp. Para dictados cortos el encoder hace una fracción del trabajo sin pérdida apreciable.

3. **Decodificación greedy** (`SamplingStrategy::Greedy { best_of: 1 }`): sin beam search ni candidatos múltiples; para dictado la ganancia de calidad de estrategias más caras no compensa.

4. **Flash attention** (`flash_attn(true)` al cargar el contexto).

5. **Hilos = núcleos físicos, no hyperthreads**. whisper.cpp/ggml rinde peor con hyperthreading. `Config::effective_threads` (con `threads = 0`, el valor por defecto) usa `physical_cores().min(8)`: en Linux lee `cpu cores` de `/proc/cpuinfo`, en macOS `sysctl -n hw.physicalcpu`, con fallback al paralelismo lógico (`src/config.rs`).

6. **Filtro de silencio por RMS**. Con silencio o ruido de fondo whisper *alucina* texto. `Engine::transcribe` calcula el RMS de las muestras y si es `< 0.004` devuelve cadena vacía sin invocar el modelo (también descarta clips de menos de 0,2 s). El daemon lo traduce en la notificación "No se detectó habla".

7. **Descarte de marcas de no-habla**. Whisper etiqueta ruido como `[Música]` o `(aplausos)`; la función `clean` de `src/stt.rs` devuelve vacío si toda la salida es un bloque entre corchetes o paréntesis. Además `set_suppress_blank(true)` y `set_suppress_nst(true)` reducen esos tokens en origen.

**Medición real**: un clip de 11 s pasó de **20 s** de transcripción (idioma `auto` + ventana completa del encoder) a **4,2 s** (idioma `es` fijado + `audio_ctx` recortado) en un Ryzen 5 7520U con carga de fondo. Las optimizaciones 1 y 2 son las que dominan.

En macOS, además, la compilación con la feature `metal` mueve el encoder/decoder a la GPU (pendiente de probar en hardware real).

## Formato de entrada

Whisper espera **16 kHz, mono, f32 en [-1, 1]**. La captura se hace a la tasa y canales nativos del micrófono y la conversión (mezcla a mono + remuestreo lineal) ocurre una sola vez al parar la grabación, en `audio::to_whisper_mono` (`src/audio.rs`). El subcomando de depuración `simple-stt stt archivo.wav` (`src/main.rs`) pasa por la misma función, así que reproduce el pipeline real.
