use anyhow::Result;
use ksni::menu::{CheckmarkItem, MenuItem, StandardItem};
use std::sync::mpsc::Sender;

use crate::app::{Cmd, TrayState};
use crate::icons;

pub struct SttTray {
    state: TrayState,
    /// Modo "IA lista" (modelos precargados) activo.
    warm: bool,
    /// Backend de voz MiniMax (nube) activo; si no, Kokoro local.
    tts_minimax: bool,
    tx: Sender<Cmd>,
}

impl ksni::Tray for SttTray {
    fn id(&self) -> String {
        "simple-stt".into()
    }

    fn title(&self) -> String {
        match self.state {
            TrayState::Idle => "Simple STT — mic apagado (clic para dictar)".into(),
            TrayState::Recording => "Simple STT — grabando (clic para terminar)".into(),
            TrayState::Busy => "Simple STT — transcribiendo…".into(),
        }
    }

    fn tool_tip(&self) -> ksni::ToolTip {
        ksni::ToolTip {
            title: self.title(),
            ..Default::default()
        }
    }

    // Iconos propios (dibujados en icons.rs), en varios tamaños para que
    // el tray escale sin borrosidad. SNI espera ARGB32 en orden de red.
    fn icon_pixmap(&self) -> Vec<ksni::Icon> {
        [22u32, 32, 48]
            .into_iter()
            .map(|size| {
                let rgba = icons::render_rgba(self.state, size);
                let argb: Vec<u8> = rgba
                    .chunks_exact(4)
                    .flat_map(|p| [p[3], p[0], p[1], p[2]])
                    .collect();
                ksni::Icon {
                    width: size as i32,
                    height: size as i32,
                    data: argb,
                }
            })
            .collect()
    }

    /// Clic izquierdo en el icono: dictar / detener.
    fn activate(&mut self, _x: i32, _y: i32) {
        let _ = self.tx.send(Cmd::Toggle);
    }

    fn menu(&self) -> Vec<MenuItem<Self>> {
        let toggle_label = match self.state {
            TrayState::Recording => "⏹ Detener y transcribir",
            TrayState::Busy => "⌛ Transcribiendo…",
            TrayState::Idle => "🎙 Dictar",
        };
        vec![
            StandardItem {
                label: toggle_label.into(),
                enabled: !matches!(self.state, TrayState::Busy),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::Toggle);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "💬 Conversar".into(),
                enabled: !matches!(self.state, TrayState::Busy),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::Assist);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "✂ Leer una zona de la pantalla".into(),
                enabled: !matches!(self.state, TrayState::Busy),
                activate: Box::new(|t: &mut Self| {
                    // centinela: assist.py se salta el router (SHORTCUTS) y abre
                    // el selector de inmediato, sin esperar ~4s al LLM
                    let _ = t.tx.send(Cmd::Ask("/look".into()));
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "🗂 Ver lo guardado".into(),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::Ask("/notas".into()));
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "🗨 Ventana de conversación".into(),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::OpenChat);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "✋ Detener todo".into(),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::StopAll);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "Ventana de pruebas".into(),
                activate: Box::new(|_t: &mut Self| {
                    let _ = std::process::Command::new(
                        std::env::current_exe()
                            .unwrap_or_else(|_| "simple-stt".into()),
                    )
                    .arg("test")
                    .spawn();
                }),
                ..Default::default()
            }
            .into(),
            MenuItem::Separator,
            CheckmarkItem {
                label: "⚡ IA siempre lista".into(),
                checked: self.warm,
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::Warm(None));
                }),
                ..Default::default()
            }
            .into(),
            CheckmarkItem {
                label: "🗣 Voz MiniMax (nube)".into(),
                checked: self.tts_minimax,
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::TtsBackend(None));
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "Salir".into(),
                activate: Box::new(|t: &mut Self| {
                    let _ = t.tx.send(Cmd::Quit);
                }),
                ..Default::default()
            }
            .into(),
        ]
    }
}

pub struct TrayHandle(ksni::blocking::Handle<SttTray>);

impl TrayHandle {
    pub fn set_state(&self, s: TrayState) {
        let _ = self.0.update(move |t: &mut SttTray| t.state = s);
    }

    pub fn set_warm(&self, w: bool) {
        let _ = self.0.update(move |t: &mut SttTray| t.warm = w);
    }

    pub fn set_tts(&self, w: bool) {
        let _ = self.0.update(move |t: &mut SttTray| t.tts_minimax = w);
    }
}

pub fn spawn(tx: Sender<Cmd>) -> Result<TrayHandle> {
    use ksni::blocking::TrayMethods;
    let handle = SttTray {
        state: TrayState::Idle,
        warm: false,
        tts_minimax: false,
        tx,
    }
    .spawn()
    .map_err(|e| anyhow::anyhow!("no pude crear el tray: {e}"))?;
    Ok(TrayHandle(handle))
}
