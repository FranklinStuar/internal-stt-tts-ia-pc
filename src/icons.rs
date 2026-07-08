//! Iconos del tray dibujados por código (sin archivos de assets):
//! - Idle: bocadillo de diálogo tachado con barra roja (= mic apagado,
//!   no se está escuchando).
//! - Grabando: botón de record clásico (círculo rojo con aro blanco).
//! - Transcribiendo: círculo naranja con puntos suspensivos.
//!
//! Render con SDFs y antialiasing de 1 px; devuelve RGBA8.

use crate::app::TrayState;

pub fn render_rgba(state: TrayState, size: u32) -> Vec<u8> {
    let s = size as f32;
    let mut img = vec![0u8; (size * size * 4) as usize];
    match state {
        TrayState::Idle => {
            // bocadillo claro (legible en trays oscuros)
            paint(&mut img, size, (235, 235, 235, 255), |x, y| {
                bubble_sdf(x, y, s)
            });
            // tres líneas de "texto"
            for (i, w) in [0.46, 0.46, 0.30].iter().enumerate() {
                let cy = (0.28 + 0.14 * i as f32) * s;
                paint(&mut img, size, (60, 60, 60, 255), |x, y| {
                    sd_rect(x, y, 0.29 * s, cy - 0.030 * s, 0.29 * s + w * s, cy + 0.030 * s)
                });
            }
            // barra diagonal roja con halo claro: mic apagado, no se escucha
            let a = (0.18 * s, 0.14 * s);
            let b = (0.82 * s, 0.86 * s);
            paint(&mut img, size, (235, 235, 235, 255), |x, y| {
                sd_segment(x, y, a, b, 0.105 * s)
            });
            paint(&mut img, size, (222, 45, 45, 255), |x, y| {
                sd_segment(x, y, a, b, 0.062 * s)
            });
        }
        TrayState::Recording => {
            paint(&mut img, size, (245, 245, 245, 255), |x, y| {
                sd_circle(x, y, 0.5 * s, 0.5 * s, 0.44 * s)
            });
            paint(&mut img, size, (222, 45, 45, 255), |x, y| {
                sd_circle(x, y, 0.5 * s, 0.5 * s, 0.34 * s)
            });
        }
        TrayState::Busy => {
            paint(&mut img, size, (240, 160, 40, 255), |x, y| {
                sd_circle(x, y, 0.5 * s, 0.5 * s, 0.44 * s)
            });
            for cx in [0.30, 0.50, 0.70] {
                paint(&mut img, size, (255, 255, 255, 255), |x, y| {
                    sd_circle(x, y, cx * s, 0.52 * s, 0.075 * s)
                });
            }
        }
    }
    img
}

/// Bocadillo: rect redondeado + cola triangular abajo-izquierda.
fn bubble_sdf(x: f32, y: f32, s: f32) -> f32 {
    let body = sd_round_rect(x, y, 0.5 * s, 0.42 * s, 0.42 * s, 0.30 * s, 0.12 * s);
    let tail = sd_triangle(
        x,
        y,
        (0.24 * s, 0.62 * s),
        (0.46 * s, 0.66 * s),
        (0.24 * s, 0.90 * s),
    );
    body.min(tail)
}

// ---- SDFs (distancia con signo; negativo = dentro) ----

fn sd_circle(x: f32, y: f32, cx: f32, cy: f32, r: f32) -> f32 {
    ((x - cx).powi(2) + (y - cy).powi(2)).sqrt() - r
}

fn sd_round_rect(x: f32, y: f32, cx: f32, cy: f32, hw: f32, hh: f32, r: f32) -> f32 {
    let dx = (x - cx).abs() - (hw - r);
    let dy = (y - cy).abs() - (hh - r);
    let ox = dx.max(0.0);
    let oy = dy.max(0.0);
    (ox * ox + oy * oy).sqrt() + dx.max(dy).min(0.0) - r
}

/// Segmento de `a` a `b` con grosor `2r` (extremos redondeados).
fn sd_segment(x: f32, y: f32, a: (f32, f32), b: (f32, f32), r: f32) -> f32 {
    let (px, py) = (x - a.0, y - a.1);
    let (ex, ey) = (b.0 - a.0, b.1 - a.1);
    let t = ((px * ex + py * ey) / (ex * ex + ey * ey)).clamp(0.0, 1.0);
    let dx = px - ex * t;
    let dy = py - ey * t;
    (dx * dx + dy * dy).sqrt() - r
}

fn sd_rect(x: f32, y: f32, x0: f32, y0: f32, x1: f32, y1: f32) -> f32 {
    let cx = (x0 + x1) / 2.0;
    let cy = (y0 + y1) / 2.0;
    sd_round_rect(x, y, cx, cy, (x1 - x0) / 2.0, (y1 - y0) / 2.0, 0.0)
}

fn sd_triangle(x: f32, y: f32, a: (f32, f32), b: (f32, f32), c: (f32, f32)) -> f32 {
    // distancia con signo a un triángulo (según Inigo Quilez)
    let (px, py) = (x, y);
    let e0 = (b.0 - a.0, b.1 - a.1);
    let e1 = (c.0 - b.0, c.1 - b.1);
    let e2 = (a.0 - c.0, a.1 - c.1);
    let v0 = (px - a.0, py - a.1);
    let v1 = (px - b.0, py - b.1);
    let v2 = (px - c.0, py - c.1);
    let dist = |v: (f32, f32), e: (f32, f32)| {
        let t = ((v.0 * e.0 + v.1 * e.1) / (e.0 * e.0 + e.1 * e.1)).clamp(0.0, 1.0);
        let dx = v.0 - e.0 * t;
        let dy = v.1 - e.1 * t;
        dx * dx + dy * dy
    };
    let d = dist(v0, e0).min(dist(v1, e1)).min(dist(v2, e2)).sqrt();
    let cross = |a: (f32, f32), b: (f32, f32)| a.0 * b.1 - a.1 * b.0;
    let s0 = cross(e0, v0);
    let s1 = cross(e1, v1);
    let s2 = cross(e2, v2);
    let inside = (s0 >= 0.0 && s1 >= 0.0 && s2 >= 0.0) || (s0 <= 0.0 && s1 <= 0.0 && s2 <= 0.0);
    if inside {
        -d
    } else {
        d
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Vuelca los tres iconos como PPM (fondo gris oscuro, como un tray) para
    /// inspección visual: cargo test -- --ignored dump_icons
    #[test]
    #[ignore]
    fn dump_icons() {
        let dir = std::env::var("ICON_DUMP_DIR").unwrap_or_else(|_| "/tmp".into());
        for (state, name) in [
            (TrayState::Idle, "idle"),
            (TrayState::Recording, "recording"),
            (TrayState::Busy, "busy"),
        ] {
            let size = 96u32;
            let rgba = render_rgba(state, size);
            let mut ppm = format!("P6\n{size} {size}\n255\n").into_bytes();
            for p in rgba.chunks_exact(4) {
                let a = p[3] as f32 / 255.0;
                // compón sobre gris oscuro tipo barra de tareas
                for c in 0..3 {
                    ppm.push((p[c] as f32 * a + 40.0 * (1.0 - a)) as u8);
                }
            }
            std::fs::write(format!("{dir}/icon-{name}.ppm"), ppm).unwrap();
        }
    }
}

/// Pinta `color` donde sdf < 0, con 1 px de antialiasing, componiendo encima.
fn paint(img: &mut [u8], size: u32, color: (u8, u8, u8, u8), sdf: impl Fn(f32, f32) -> f32) {
    for py in 0..size {
        for px in 0..size {
            let d = sdf(px as f32 + 0.5, py as f32 + 0.5);
            let cov = (0.5 - d).clamp(0.0, 1.0);
            if cov <= 0.0 {
                continue;
            }
            let i = ((py * size + px) * 4) as usize;
            let a = cov * color.3 as f32 / 255.0;
            let dst_a = img[i + 3] as f32 / 255.0;
            let out_a = a + dst_a * (1.0 - a);
            if out_a > 0.0 {
                for (k, c) in [color.0, color.1, color.2].into_iter().enumerate() {
                    let dst = img[i + k] as f32 / 255.0;
                    let src = c as f32 / 255.0;
                    img[i + k] =
                        (((src * a + dst * dst_a * (1.0 - a)) / out_a) * 255.0) as u8;
                }
            }
            img[i + 3] = (out_a * 255.0) as u8;
        }
    }
}
