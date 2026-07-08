#!/usr/bin/env bash
# Instalador de simple-stt para macOS.
# Compila con aceleración Metal, descarga el modelo y deja el daemon
# como LaunchAgent (autoarranque). El hotkey global (Cmd+Alt+M por
# defecto) lo registra el propio daemon; cámbialo en config.toml.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="$HOME/.local/bin"
MODEL_DIR="$HOME/Library/Application Support/simple-stt/models"
MODEL_FILE="$MODEL_DIR/ggml-small-q5_1.bin"
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin"
AGENT="$HOME/Library/LaunchAgents/com.franklin.simple-stt.plist"

echo "== simple-stt: instalación en macOS =="

command -v cargo >/dev/null || { echo "Falta Rust: instala con 'brew install rustup' y 'rustup default stable'"; exit 1; }
command -v cmake >/dev/null || { echo "Falta cmake: 'brew install cmake'"; exit 1; }

echo "-- Compilando (release, Metal)…"
cargo build --release --manifest-path "$REPO_DIR/Cargo.toml"
TARGET_DIR="$(cargo metadata --format-version 1 --no-deps --manifest-path "$REPO_DIR/Cargo.toml" 2>/dev/null \
  | sed -n 's/.*"target_directory":"\([^"]*\)".*/\1/p')"
BIN_SRC="${TARGET_DIR:-$REPO_DIR/target}/release/simple-stt"

mkdir -p "$BIN_DIR" "$MODEL_DIR"
install -m 755 "$BIN_SRC" "$BIN_DIR/simple-stt"
echo "-- Binario en $BIN_DIR/simple-stt"

if [[ ! -f "$MODEL_FILE" ]]; then
  echo "-- Descargando modelo (~190 MB)…"
  curl -L --fail --progress-bar -o "$MODEL_FILE.part" "$MODEL_URL"
  mv "$MODEL_FILE.part" "$MODEL_FILE"
fi
echo "-- Modelo: $MODEL_FILE"

# Config por defecto: español fijado (auto-detección duplica el tiempo).
CONFIG="$HOME/Library/Application Support/simple-stt/config.toml"
if [[ ! -f "$CONFIG" ]]; then
  printf '# opciones: ver README\nlanguage = "es"\n' > "$CONFIG"
  echo "-- Config creada: $CONFIG (language = \"es\")"
fi

cat > "$AGENT" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.franklin.simple-stt</string>
  <key>ProgramArguments</key>
  <array>
    <string>$BIN_DIR/simple-stt</string>
    <string>daemon</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
</dict>
</plist>
EOF
launchctl unload "$AGENT" 2>/dev/null || true
launchctl load "$AGENT"
echo "-- LaunchAgent cargado (icono en la barra de menús)."

echo
echo "Listo. Hotkey por defecto: Cmd+Alt+M. Para cambiarlo edita"
echo "  $CONFIG"
echo "clave hotkey_mac (formato p. ej. \"Cmd+Shift+KeyD\") y reinicia el daemon."
echo
echo "IMPORTANTE (una sola vez): macOS pedirá permisos de Micrófono y de"
echo "Accesibilidad (para escribir el texto). Acepta ambos en"
echo "Ajustes del Sistema → Privacidad y seguridad."
