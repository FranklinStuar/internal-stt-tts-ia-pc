//! Ventana de pruebas: botón de dictado, estado en vivo, historial de
//! transcripciones (vía IPC `watch`) y una zona de texto donde el daemon
//! escribe de verdad — prueba de punta a punta de la inyección.

use anyhow::Result;
use eframe::egui;
use std::io::{BufRead, BufReader};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::ipc;

pub fn run() -> Result<()> {
    let (tx, rx) = channel();
    std::thread::spawn(move || watch_loop(tx));

    let status = Arc::new(Mutex::new(String::from("conectando…")));
    {
        let status = status.clone();
        std::thread::spawn(move || loop {
            let s = ipc::query("status")
                .unwrap_or_else(|_| "daemon apagado (ejecuta: simple-stt daemon)".into());
            *status.lock().unwrap() = s;
            std::thread::sleep(Duration::from_millis(400));
        });
    }

    let app = TestApp {
        rx,
        status,
        transcripts: Vec::new(),
        editor: String::new(),
        focus_editor: true,
    };
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([600.0, 620.0])
            .with_app_id("simple-stt"),
        ..Default::default()
    };
    eframe::run_native(
        "Simple STT — Pruebas de dictado",
        options,
        Box::new(|_cc| Ok(Box::new(app))),
    )
    .map_err(|e| anyhow::anyhow!("no pude abrir la ventana: {e}"))
}

/// Reconecta al daemon y reenvía cada transcripción recibida.
fn watch_loop(tx: Sender<String>) {
    loop {
        if let Ok(stream) = ipc::connect_watch() {
            for line in BufReader::new(stream).lines().map_while(|l| l.ok()) {
                if tx.send(line).is_err() {
                    return; // ventana cerrada
                }
            }
        }
        std::thread::sleep(Duration::from_secs(1));
    }
}

struct TestApp {
    rx: Receiver<String>,
    status: Arc<Mutex<String>>,
    transcripts: Vec<String>,
    editor: String,
    focus_editor: bool,
}

impl eframe::App for TestApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        while let Ok(line) = self.rx.try_recv() {
            self.transcripts.push(line);
        }
        let status = self.status.lock().unwrap().clone();

        egui::CentralPanel::default().show(ctx, |ui| {
            ui.horizontal(|ui| {
                let (color, label) = match status.as_str() {
                    "idle" => (egui::Color32::from_rgb(80, 190, 100), "Listo"),
                    "recording" => (egui::Color32::from_rgb(225, 60, 60), "GRABANDO"),
                    "transcribing" => {
                        (egui::Color32::from_rgb(240, 160, 40), "Transcribiendo…")
                    }
                    other => (egui::Color32::GRAY, other),
                };
                let (rect, _) =
                    ui.allocate_exact_size(egui::vec2(14.0, 14.0), egui::Sense::hover());
                ui.painter().circle_filled(rect.center(), 6.0, color);
                ui.label(egui::RichText::new(label).strong().size(16.0));

                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let recording = status == "recording";
                    let text = if recording {
                        "■  Detener y transcribir"
                    } else {
                        "●  Dictar"
                    };
                    let button = egui::Button::new(
                        egui::RichText::new(text).size(16.0).color(egui::Color32::WHITE),
                    )
                    .fill(if recording {
                        egui::Color32::from_rgb(225, 60, 60)
                    } else {
                        egui::Color32::from_rgb(60, 120, 210)
                    });
                    if ui.add_sized([190.0, 34.0], button).clicked() {
                        std::thread::spawn(|| {
                            let _ = ipc::query("toggle");
                        });
                        // devuelve el cursor a la zona de escritura para
                        // que el texto dictado caiga ahí
                        self.focus_editor = true;
                    }
                    if recording && ui.button("Cancelar").clicked() {
                        std::thread::spawn(|| {
                            let _ = ipc::query("cancel");
                        });
                    }
                });
            });

            ui.add_space(6.0);
            ui.separator();
            ui.label(egui::RichText::new("Transcripciones recibidas").strong());
            egui::ScrollArea::vertical()
                .id_salt("transcripts")
                .max_height(200.0)
                .auto_shrink([false, false])
                .stick_to_bottom(true)
                .show(ui, |ui| {
                    if self.transcripts.is_empty() {
                        ui.weak("(aquí aparecerá cada dictado)");
                    }
                    for (i, t) in self.transcripts.iter().enumerate() {
                        ui.horizontal_wrapped(|ui| {
                            ui.weak(format!("{}.", i + 1));
                            ui.label(t);
                        });
                    }
                });

            ui.separator();
            ui.label(egui::RichText::new("Zona de escritura real").strong());
            ui.weak("Deja el cursor aquí y dicta: el daemon escribe el texto como si teclearas.");
            let response = ui.add_sized(
                [ui.available_width(), ui.available_height() - 8.0],
                egui::TextEdit::multiline(&mut self.editor)
                    .hint_text("…dicta con el botón o con el atajo global…"),
            );
            if self.focus_editor {
                response.request_focus();
                self.focus_editor = false;
            }
        });

        ctx.request_repaint_after(Duration::from_millis(250));
    }
}
