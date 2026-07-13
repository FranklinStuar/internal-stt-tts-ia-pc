use anyhow::{Context, Result};
use global_hotkey::{hotkey::HotKey, GlobalHotKeyEvent, GlobalHotKeyManager, HotKeyState};
use tao::event::Event;
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, TrayIconBuilder};

use crate::app::{self, Cmd, Daemon, TrayState};
use crate::config::Config;
use crate::ipc;

enum UiEvent {
    Tray(TrayState),
    Menu(MenuId),
    HotkeyPressed,
}

pub fn run_daemon() -> Result<()> {
    let cfg = Config::load()?;
    let (tx, rx) = std::sync::mpsc::channel();
    ipc::spawn_listener(tx.clone())?;

    // El event loop de macOS debe vivir en el hilo principal.
    let event_loop = EventLoopBuilder::<UiEvent>::with_user_event().build();

    // Hotkey global (el manager debe seguir vivo).
    let hotkey_manager = GlobalHotKeyManager::new().context("GlobalHotKeyManager")?;
    let hotkey: HotKey = cfg
        .hotkey_mac
        .parse()
        .or_else(|_| "Cmd+Alt+KeyM".parse())
        .context("hotkey_mac inválido en config.toml")?;
    hotkey_manager
        .register(hotkey)
        .context("no pude registrar el hotkey global")?;
    let hk_proxy = event_loop.create_proxy();
    GlobalHotKeyEvent::set_event_handler(Some(move |e: GlobalHotKeyEvent| {
        if e.state() == HotKeyState::Pressed {
            let _ = hk_proxy.send_event(UiEvent::HotkeyPressed);
        }
    }));

    // Menú del tray.
    let menu = Menu::new();
    let toggle_item = MenuItem::new("Empezar a dictar", true, None);
    let cancel_item = MenuItem::new("Cancelar grabación", false, None);
    let look_item = MenuItem::new("Leer una zona de la pantalla", true, None);
    let notes_item = MenuItem::new("Ver lo guardado", true, None);
    let quit_item = MenuItem::new("Salir", true, None);
    menu.append(&toggle_item)?;
    menu.append(&cancel_item)?;
    menu.append(&look_item)?;
    menu.append(&notes_item)?;
    menu.append(&PredefinedMenuItem::separator())?;
    menu.append(&quit_item)?;
    let menu_proxy = event_loop.create_proxy();
    MenuEvent::set_event_handler(Some(move |e: MenuEvent| {
        let _ = menu_proxy.send_event(UiEvent::Menu(e.id().clone()));
    }));

    let tray = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_icon(icon_for(TrayState::Idle))
        .with_tooltip("Simple STT")
        .with_icon_as_template(true)
        .build()
        .context("no pude crear el icono de tray")?;

    // Estado del daemon en su propio hilo; actualiza el tray vía proxy.
    let tray_proxy = event_loop.create_proxy();
    let set_tray: Box<dyn Fn(TrayState) + Send> = Box::new(move |s| {
        let _ = tray_proxy.send_event(UiEvent::Tray(s));
    });
    // ponytail: sin checkbox de warm ni de backend de voz en el menú de mac todavía
    let daemon = Daemon::new(cfg, tx.clone(), set_tray, Box::new(|_| {}), Box::new(|_| {}))?;
    std::thread::Builder::new()
        .name("daemon".into())
        .spawn(move || {
            app::run_loop(daemon, rx);
            ipc::cleanup_socket();
            std::process::exit(0);
        })?;

    eprintln!("simple-stt listo. Hotkey global o menú del tray para dictar.");

    let (toggle_id, cancel_id, look_id, notes_id, quit_id) = (
        toggle_item.id().clone(),
        cancel_item.id().clone(),
        look_item.id().clone(),
        notes_item.id().clone(),
        quit_item.id().clone(),
    );
    event_loop.run(move |event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        if let Event::UserEvent(ui) = event {
            match ui {
                UiEvent::HotkeyPressed => {
                    let _ = tx.send(Cmd::Toggle);
                }
                UiEvent::Menu(id) => {
                    if id == toggle_id {
                        let _ = tx.send(Cmd::Toggle);
                    } else if id == cancel_id {
                        let _ = tx.send(Cmd::Cancel);
                    } else if id == look_id {
                        // centinela: assist.py se salta el router y abre el selector ya
                        let _ = tx.send(Cmd::Ask("/look".into()));
                    } else if id == notes_id {
                        let _ = tx.send(Cmd::Ask("/notas".into()));
                    } else if id == quit_id {
                        let _ = tx.send(Cmd::Quit);
                    }
                }
                UiEvent::Tray(state) => {
                    let _ = tray.set_icon(Some(icon_for(state)));
                    toggle_item.set_text(match state {
                        TrayState::Recording => "Detener y transcribir",
                        _ => "Empezar a dictar",
                    });
                    cancel_item.set_enabled(state == TrayState::Recording);
                }
            }
        }
    });
}

/// Icono generado: círculo relleno (plantilla monocroma en idle,
/// rojo grabando, naranja transcribiendo).
fn icon_for(state: TrayState) -> Icon {
    const S: usize = 22;
    let (r, g, b) = match state {
        TrayState::Idle => (0u8, 0u8, 0u8),
        TrayState::Recording => (220, 40, 40),
        TrayState::Busy => (240, 160, 30),
    };
    let mut rgba = vec![0u8; S * S * 4];
    let c = (S as f32 - 1.0) / 2.0;
    let radius = S as f32 * 0.38;
    for y in 0..S {
        for x in 0..S {
            let d = ((x as f32 - c).powi(2) + (y as f32 - c).powi(2)).sqrt();
            if d <= radius {
                let i = (y * S + x) * 4;
                rgba[i] = r;
                rgba[i + 1] = g;
                rgba[i + 2] = b;
                rgba[i + 3] = 255;
            }
        }
    }
    Icon::from_rgba(rgba, S as u32, S as u32).expect("icono RGBA válido")
}
