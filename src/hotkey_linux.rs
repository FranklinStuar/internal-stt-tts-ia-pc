//! Atajo global en KDE: el daemon se registra en KGlobalAccel como una app
//! normal y escucha la señal `globalShortcutPressed`. El atajo queda activo
//! mientras el daemon viva y aparece en Preferencias del sistema → Atajos
//! (componente "simple-stt"), donde el usuario puede cambiarlo.
//!
//! (El mecanismo anterior — atajo "_launch" de un .desktop — queda inactivo
//! en caliente hasta relogin; este funciona al instante.)

use anyhow::{Context, Result};
use std::sync::mpsc::Sender;

use crate::app::Cmd;

const COMPONENT: &str = "simple-stt";

pub fn spawn(tx: Sender<Cmd>, shortcut: String, shortcut_assist: String) {
    std::thread::Builder::new()
        .name("hotkey".into())
        .spawn(move || {
            if let Err(e) = run(&tx, &shortcut, &shortcut_assist) {
                eprintln!(
                    "atajo global no disponible ({e:#}); usa `simple-stt toggle` o el tray"
                );
            }
        })
        .ok();
}

fn run(tx: &Sender<Cmd>, shortcut: &str, shortcut_assist: &str) -> Result<()> {
    let conn = zbus::blocking::Connection::session().context("sesión DBus")?;
    let kga = zbus::blocking::Proxy::new(
        &conn,
        "org.kde.kglobalaccel",
        "/kglobalaccel",
        "org.kde.KGlobalAccel",
    )
    .context("proxy KGlobalAccel (¿no es KDE?)")?;

    register(&kga, "toggle", "Iniciar/detener dictado", shortcut)?;
    register(&kga, "assist", "Asistente de voz (preguntar/interrumpir)", shortcut_assist)?;

    let component = zbus::blocking::Proxy::new(
        &conn,
        "org.kde.kglobalaccel",
        "/component/simple_stt",
        "org.kde.kglobalaccel.Component",
    )?;
    let signals = component
        .receive_signal("globalShortcutPressed")
        .context("suscripción a globalShortcutPressed")?;
    eprintln!("atajos globales activos: {shortcut} (dictado), {shortcut_assist} (asistente)");
    for msg in signals {
        let Ok((comp, act, _timestamp)) = msg.body().deserialize::<(String, String, i64)>()
        else {
            continue;
        };
        if comp != COMPONENT {
            continue;
        }
        match act.as_str() {
            "toggle" => {
                let _ = tx.send(Cmd::Toggle);
            }
            "assist" => {
                let _ = tx.send(Cmd::Assist);
            }
            _ => {}
        }
    }
    Ok(())
}

fn register(
    kga: &zbus::blocking::Proxy<'_>,
    action: &str,
    label: &str,
    shortcut: &str,
) -> Result<()> {
    let keycode = parse_shortcut(shortcut)?;
    let action_id: Vec<&str> = vec![COMPONENT, action, "Simple STT", label];
    kga.call_method("doRegister", &(&action_id,))
        .context("doRegister")?;
    // SetPresent = 2: registra el atajo por defecto; si el usuario lo cambió
    // en Preferencias, KGlobalAccel conserva y devuelve el suyo.
    let active: Vec<i32> = kga
        .call("setShortcut", &(&action_id, vec![keycode], 2u32))
        .context("setShortcut")?;
    if active != vec![keycode] {
        eprintln!("atajo '{action}' activo con keycode {active:?} (personalizado por el usuario)");
    }
    Ok(())
}

/// "Ctrl+Alt+M" → keycode Qt (modificadores | tecla).
fn parse_shortcut(s: &str) -> Result<i32> {
    let mut code: i32 = 0;
    let mut key: Option<char> = None;
    for part in s.split('+') {
        match part.trim().to_ascii_lowercase().as_str() {
            "ctrl" | "control" => code |= 0x0400_0000,
            "alt" => code |= 0x0800_0000,
            "meta" | "super" | "win" => code |= 0x1000_0000,
            "shift" => code |= 0x0200_0000,
            p if p.chars().count() == 1 => key = p.chars().next(),
            other => anyhow::bail!("no entiendo la tecla '{other}' en '{s}'"),
        }
    }
    let key = key.with_context(|| format!("falta la tecla final en '{s}' (p. ej. Ctrl+Alt+M)"))?;
    Ok(code | key.to_ascii_uppercase() as i32)
}
