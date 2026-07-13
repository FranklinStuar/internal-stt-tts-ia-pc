# Pendientes de macOS

Lo que ya está **escrito pero sin probar en un Mac**, y lo que falta por hacer.
Al pasar a macOS: empezar por aquí.

## Escrito, sin probar

| Qué | Dónde | Riesgo conocido |
|---|---|---|
| Ítem de tray "Leer una zona de la pantalla" | `src/tray_macos.rs` | El código nunca se ha compilado en macOS (aquí solo compila el `cfg` de Linux). Manda `Cmd::Ask` con la misma frase que la versión Linux, así que el router y el resto del flujo son idénticos. |
| Captura de región | `assist.py::grab_region` → `screencapture -i -x <out>` | Necesita permiso de **Grabación de pantalla** para el proceso padre (Terminal / el .app del daemon). Sin permiso, `screencapture` devuelve una imagen negra o vacía, no un error: `grab_region` lo detecta como archivo vacío y responde "No pude tomar la captura". |
| Carpeta de capturas del sistema | `assist.py::shots_dir` → `defaults read com.apple.screencapture location`, con fallback a `~/Desktop` | Si el usuario nunca cambió la ubicación, `defaults read` sale con error y stdout vacío → cae al fallback. Correcto, pero sin verificar en un Mac real. |
| Backend de daemon (audio, inject, hotkey, tray) | todo `*_macos.rs` | Ya estaba escrito y sin probar antes de este trabajo. No es deuda nueva. |

## Por hacer

- **Compilar en el Mac**: `cargo build --release`. Es lo primero; el `cfg(target_os = "macos")` de `tray_macos.rs` no se ha compilado nunca con el ítem nuevo (posible error tonto de tipos en el `MenuId`).
- **Permisos**: dar Grabación de pantalla y Accesibilidad al binario/Terminal en Ajustes → Privacidad y seguridad. Sin el primero no hay captura; sin el segundo no hay inyección de texto.
- **Probar el flujo `look` entero**: tray → selector → VLM → nota en `generated/notas/` → voz. Y `recall` después.
- **Checkboxes que faltan en el menú de mac**: "IA siempre lista" y "Voz MiniMax". Ya marcado con un `ponytail:` en `tray_macos.rs`; el menú de Linux (`tray_linux.rs`) es la referencia.
- **`install/macos.sh`**: escrito, nunca ejecutado.

## Lo que NO hace falta tocar

`assist.py` es el mismo archivo en las dos plataformas: la única rama por sistema
operativo es `MACOS = sys.platform == "darwin"` (captura y carpeta de capturas).
El router, el VLM, las notas y `recall` no dependen del sistema.
