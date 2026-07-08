#!/usr/bin/env bash
# Instalador de simple-stt para Linux (KDE Plasma / Manjaro).
# Compila, instala el binario, descarga el modelo, registra el atajo
# Ctrl+Alt+M y deja el daemon en autoarranque.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="$HOME/.local/bin"
APP_DIR="$HOME/.local/share/applications"
AUTOSTART_DIR="$HOME/.config/autostart"
MODEL_DIR="$HOME/.local/share/simple-stt/models"
MODEL_FILE="$MODEL_DIR/ggml-small-q5_1.bin"
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin"
SHORTCUT="${SIMPLE_STT_SHORTCUT:-Ctrl+Alt+M}"

echo "== simple-stt: instalación en Linux =="

echo "-- Compilando (release)…"
cargo build --release --manifest-path "$REPO_DIR/Cargo.toml"
TARGET_DIR="$(cargo metadata --format-version 1 --no-deps --manifest-path "$REPO_DIR/Cargo.toml" 2>/dev/null \
  | sed -n 's/.*"target_directory":"\([^"]*\)".*/\1/p')"
BIN_SRC="${TARGET_DIR:-$REPO_DIR/target}/release/simple-stt"

mkdir -p "$BIN_DIR" "$APP_DIR" "$AUTOSTART_DIR" "$MODEL_DIR"
install -m 755 "$BIN_SRC" "$BIN_DIR/simple-stt"
echo "-- Binario en $BIN_DIR/simple-stt"

if [[ ! -f "$MODEL_FILE" ]]; then
  echo "-- Descargando modelo (~190 MB)…"
  curl -L --fail --progress-bar -o "$MODEL_FILE.part" "$MODEL_URL"
  mv "$MODEL_FILE.part" "$MODEL_FILE"
fi
echo "-- Modelo: $MODEL_FILE"

# Config por defecto: español fijado (auto-detección duplica el tiempo).
CONFIG="$HOME/.config/simple-stt/config.toml"
if [[ ! -f "$CONFIG" ]]; then
  mkdir -p "$(dirname "$CONFIG")"
  printf '# opciones: ver README\nlanguage = "es"\n' > "$CONFIG"
  echo "-- Config creada: $CONFIG (language = \"es\")"
fi

# Lanzador oculto para el atajo global de KDE.
cat > "$APP_DIR/simple-stt-toggle.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Simple STT (dictar)
Comment=Inicia o detiene el dictado por voz
Exec=$BIN_DIR/simple-stt toggle
Icon=audio-input-microphone
NoDisplay=true
StartupNotify=false
EOF

# Autoarranque del daemon al iniciar sesión.
cat > "$AUTOSTART_DIR/simple-stt-daemon.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Simple STT daemon
Comment=Dictado por voz con whisper.cpp
Exec=$BIN_DIR/simple-stt daemon
Icon=audio-input-microphone
X-GNOME-Autostart-enabled=true
StartupNotify=false
EOF

# El atajo global lo registra el propio daemon en KGlobalAccel al arrancar
# (config: hotkey_linux en config.toml, por defecto Ctrl+Alt+M). Aparece en
# Preferencias del sistema → Atajos → "Simple STT" y ahí se puede cambiar.
if [[ "$SHORTCUT" != "Ctrl+Alt+M" ]] && ! grep -q '^hotkey_linux' "$CONFIG" 2>/dev/null; then
  printf 'hotkey_linux = "%s"\n' "$SHORTCUT" >> "$CONFIG"
  echo "-- hotkey_linux = \"$SHORTCUT\" añadido a $CONFIG"
fi
echo "-- Atajo global: $SHORTCUT (lo activa el daemon al arrancar)"

# Arranca el daemon ya si no está corriendo.
if ! "$BIN_DIR/simple-stt" status >/dev/null 2>&1; then
  nohup "$BIN_DIR/simple-stt" daemon >/dev/null 2>&1 &
  disown
  echo "-- Daemon arrancado (icono de micrófono en el tray)."
fi

echo
echo "Listo. Pulsa $SHORTCUT para dictar; púlsalo otra vez para transcribir."
echo "Config opcional: ~/.config/simple-stt/config.toml (ver README)."
