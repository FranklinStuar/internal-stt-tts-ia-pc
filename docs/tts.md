# TTS local — Kokoro-82M (speak.py)

Voz local sin nube con [Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M)
en ONNX fp32. Streaming por frases: empieza a hablar ~1s después de invocar,
mientras genera el resto en segundo plano.

> Nota: Kokoro **no** corre en llama.cpp (arquitectura StyleTTS2, no
> transformer soportado). Por eso se usa `kokoro-onnx` + onnxruntime.

## Uso

```bash
./speak.py "Texto a decir."                    # reproduce (ffplay) + guarda wav
echo "texto largo" | ./speak.py                # por stdin
./speak.py --no-play "solo genera el archivo"
./speak.py --voice af_heart --lang en-us --speed 1.0 "English text."
./speak.py --serve                             # servidor residente (modo "IA lista")
```

**Servidor residente (`--serve`)**: deja el modelo cargado (~500 MB RAM) y
escucha en `$XDG_RUNTIME_DIR/simple-stt-speak.sock`. Cualquier `./speak.py
"texto"` posterior lo detecta y lo usa solo → se ahorra ~1 s de carga por
frase. Protocolo: el cliente manda `JSON{text,voice,speed,lang}` + `\0` y
queda leyendo hasta EOF; si el cliente muere (interrupción del asistente),
el servidor lo nota por el socket y corta el audio. Lo gestiona el daemon
con `simple-stt warm on|off` (`speak_server_cmd` en config).

Todos los wav quedan en `generated/tts_<fecha>.wav` (excluido de git).

Defaults: voz `em_alex` (masculina española, estilo mayordomo), velocidad
0.95, idioma `es`.

Voces útiles: `em_alex`, `em_santa` (masc. es), `ef_dora` (fem. es),
`af_heart` (fem. en-us), `bm_george`, `bm_lewis` (masc. británicas — Jarvis
real). Lista completa: [voces de Kokoro](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md).

## Rendimiento (Ryzen 5 7520U, CPU)

- Primera frase audible: **~0.9s** (+1.8s de carga del modelo).
- Generación: ~1.8x tiempo real (18s de audio en ~10s).
- Consumo durante generación: ~3.3 núcleos al 100%, RAM pico ~600MB. Libera al
  terminar; ráfagas de 1-3s para frases cortas de asistente.
- int8 probado y descartado: 3x MÁS LENTO en este CPU (Zen2 sin VNNI).
- GPU descartada: Radeon 610M (gfx1037) sin soporte ROCm, 2 CUs.

Si compite con whisper por CPU: limitar onnxruntime a 2 hilos con
`SessionOptions` (intra_op_num_threads) en `make_engine()`.

## Archivos

| Qué | Dónde |
|---|---|
| Script CLI | `speak.py` (raíz del repo) |
| Venv Python | `~/.local/share/simple-stt/kokoro-venv` (py3.12, kokoro-onnx + soundfile) |
| Modelo + voces | `~/.local/share/simple-stt/models/kokoro-v1.0.onnx` (325MB) y `voices-v1.0.bin` (28MB) |
| Datos espeak | `~/.cache/kokoro-espeak-data` (copia, ver trampa abajo) |
| Salidas | `generated/` |

## Reinstalar desde cero

```bash
# uv (si falta): curl -LsSf https://astral.sh/uv/install.sh | sh
uv venv --python 3.12 ~/.local/share/simple-stt/kokoro-venv
uv pip install --python ~/.local/share/simple-stt/kokoro-venv/bin/python kokoro-onnx soundfile

cd ~/.local/share/simple-stt/models
curl -LO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -LO https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin

# datos espeak en ruta corta (ver trampa 1)
cp -r ~/.local/share/simple-stt/kokoro-venv/lib/python3.12/site-packages/espeakng_loader/espeak-ng-data \
      ~/.cache/kokoro-espeak-data
```

Python 3.12 obligatorio: el 3.14 del sistema no tiene wheels de varias deps.

## Trampas conocidas

1. **espeak-ng trunca rutas >160 chars** (buffer `path_home` fijo). Síntoma:
   `Error processing file '...//phontab': No such file`. Un symlink NO sirve
   (phonemizer hace `resolve()`); tiene que ser copia real en ruta corta.
   `speak.py` ya pasa `EspeakConfig(data_path=~/.cache/kokoro-espeak-data)`.
2. **kokoro-onnx pisa el data_path** en su `Tokenizer.__init__` — configurar
   espeak vía `EspeakConfig` en el constructor de `Kokoro(...)`, no con
   `EspeakWrapper.set_data_path()` a secas.
3. El venv de uv **no trae pip**: instalar paquetes con
   `uv pip install --python <venv>/bin/python ...`.
