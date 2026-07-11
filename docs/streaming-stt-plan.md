# Plan: dictado por chunks (STT casi en tiempo real)

## Problema
Arquitectura batch: no pasa nada hasta que sueltas el atajo; **entonces** whisper
procesa todo el buffer de una. Con `small-q5_1` en CPU (sin GPU en Linux) eso son
varios segundos de espera al final. Se siente lento.

## Por qué no streaming real
whisper no es modelo de streaming: procesa ventanas de 30 s. El "tiempo real"
clásico (ventana deslizante que re-transcribe) trae **revisiones** (el texto
cambia al llegar más contexto) — veneno para inyectar en un campo — y multiplica
la CPU x3-5. Inviable en CPU pura.

## Enfoque elegido: chunks por pausa (VAD)
Cortar el audio por **silencios** y transcribir cada frase *mientras sigues
hablando*. Cuando sueltas, solo queda la cola corta pendiente → espera casi nula.
Sin revisiones: cada chunk es final (delimitado por silencio).

- Solo para **dictado**. El asistente sigue en batch (necesita la pregunta
  completa antes de mandarla al cerebro).
- Un único hilo de trabajo hace todo el ciclo: capturar → segmentar → transcribir
  → inyectar → finalizar. Whisper corre secuencial (sin concurrencia en CPU).

## Cambios

### `audio.rs`
- `AudioCmd::Take(Sender<Vec<f32>>)`: drena el buffer crudo y devuelve mono 16 kHz
  **sin cerrar** el stream (para lectura incremental). `Recorder::take()`.
- `derive(Clone)` en `Recorder` (es solo un `Sender`, clonable) para pasar un
  handle al hilo de streaming.

### `stt.rs`
- `next_segment(pending) -> Option<usize>`: dado el buffer 16 kHz pendiente,
  devuelve el índice de corte = fin de una racha de habla seguida de
  ≥ ~500 ms de silencio; o corte forzado a los ~12 s (monólogo sin pausas).
  RMS por frames de 30 ms. Umbrales = **perillas de calibración** (afínalas de
  oído; el ruido de fondo real varía).

### `app.rs`
- `Cmd::Chunk(u64, String)`: inyecta `texto + " "`, sigue en Recording.
- `Cmd::StreamEnd(u64, bool)`: fin del dictado → Idle. El bool = "hubo habla"
  (para el aviso "No se detectó habla" si no).
- Campo `stream_ctl: Option<Arc<AtomicU8>>` (RUN=0, FINISH=1, CANCEL=2).
  `Some` ⇒ streaming activo.
- `start_recording`: si es dictado, lanza el hilo de streaming; si es asistente,
  camino batch de siempre.
- `finish_recording`: si hay `stream_ctl`, marca FINISH (el hilo suelta la cola +
  StreamEnd) → Busy; si no, batch de siempre.
- `Cancel`/`StopAll`: si hay `stream_ctl`, marca CANCEL (main cierra el mic).

### Propiedad del micrófono (sin doble cierre)
- FINISH: el hilo llama `recorder.stop()` (drena cola + cierra). Main no.
- CANCEL: main llama `recorder.cancel()` (cierra). El hilo solo sale.

## Descartado (YAGNI)
- Streaming real de ventana deslizante (revisiones + CPU).
- Resamplear todo junto: cada `take()` resamplea su trozo; el error de borde
  (1 muestra cada ~150 ms) es inaudible para whisper.
- `also_copy` fino por-chunk: se reusa `deliver` tal cual.
