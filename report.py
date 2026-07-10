#!/usr/bin/env python3
"""Reportes visuales: JSON estructurado → HTML autocontenido (Chart.js + Mermaid
inline) → PDF vía Chrome headless (Flatpak). Lo usa la acción `research` de
assist.py, pero es importable y tiene demo propia (`python3 report.py`).

El HTML embebe las dos libs vendored para que el archivo sea portable (se puede
reabrir después sin el repo). El PDF se renderiza con Chrome flatpak, que necesita
--filesystem sobre el dir de salida porque su /tmp está aislado.
"""
import html as _html
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

from log import get_logger

log = get_logger("report")

HERE = Path(__file__).parent
GENERATED = HERE / "generated"
VENDOR = HERE / "vendor"
CHARTJS = VENDOR / "chart.umd.min.js"
MERMAID = VENDOR / "mermaid.min.js"
CHROME_APP = "com.google.Chrome"

CSS = """
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
body { font: 16px/1.6 system-ui, "Segoe UI", Roboto, sans-serif;
  max-width: 900px; margin: 0 auto; padding: 2.5rem 1.5rem; color: #1a1a1a;
  background: #fff; }
@media (prefers-color-scheme: dark) { body { color: #e8e8e8; background: #16181d; } }
h1 { font-size: 2rem; line-height: 1.2; margin: 0 0 .3rem; }
h2 { font-size: 1.35rem; margin: 2.2rem 0 .6rem; padding-bottom: .3rem;
  border-bottom: 2px solid #6a5acd; }
.meta { color: #888; font-size: .85rem; margin-bottom: 1.5rem; }
.summary { background: #f3f1fb; border-left: 4px solid #6a5acd;
  padding: 1rem 1.2rem; border-radius: 6px; margin: 1.5rem 0; }
@media (prefers-color-scheme: dark) { .summary { background: #23212e; } }
.summary strong { color: #6a5acd; }
p { margin: .6rem 0; }
ol.steps { margin: .8rem 0; padding-left: 1.3rem; }
ol.steps li { margin: .4rem 0; }
.chart-box { position: relative; height: 340px; margin: 1.2rem 0;
  padding: .8rem; border: 1px solid #ddd; border-radius: 8px; }
@media (prefers-color-scheme: dark) { .chart-box { border-color: #333; } }
.mermaid { text-align: center; margin: 1.4rem 0; }
.conclusion { margin-top: 2.5rem; padding: 1rem 1.2rem; border-radius: 6px;
  background: #eef7ee; border-left: 4px solid #3a9d3a; }
@media (prefers-color-scheme: dark) { .conclusion { background: #1c2620; } }
.sources { margin-top: 2rem; font-size: .85rem; color: #888; }
.sources li { margin: .2rem 0; word-break: break-all; }
"""


def _esc(s):
    return _html.escape(str(s or ""))


def _paras(body):
    """Texto plano con párrafos (\\n\\n) → <p>…</p>."""
    return "\n".join(f"<p>{_esc(p.strip())}</p>"
                     for p in str(body or "").split("\n\n") if p.strip())


def _section_html(sec, idx):
    parts = [f"<h2>{_esc(sec.get('heading', ''))}</h2>"]
    if sec.get("body"):
        parts.append(_paras(sec["body"]))
    steps = sec.get("steps")
    if steps:
        lis = "".join(f"<li>{_esc(s)}</li>" for s in steps)
        parts.append(f'<ol class="steps">{lis}</ol>')
    if sec.get("diagram"):
        # mermaid lee textContent crudo; no escapamos la sintaxis del diagrama
        parts.append(f'<pre class="mermaid">{sec["diagram"]}</pre>')
    if sec.get("chart"):
        parts.append(f'<div class="chart-box"><canvas id="chart{idx}"></canvas></div>')
    return "\n".join(parts)


def _chart_scripts(sections):
    """Un new Chart(...) por sección que traiga chart. animation:false para que
    el PDF capture el dibujo ya pintado."""
    out = []
    for i, sec in enumerate(sections):
        ch = sec.get("chart")
        if not ch:
            continue
        cfg = {
            "type": ch.get("type", "bar"),
            "data": {"labels": ch.get("labels", []),
                     "datasets": ch.get("datasets", [])},
            "options": {"animation": False, "responsive": True,
                        "maintainAspectRatio": False,
                        "plugins": {"title": {"display": bool(ch.get("title")),
                                              "text": ch.get("title", "")}}},
        }
        out.append(f"new Chart(document.getElementById('chart{i}'),"
                   f"{json.dumps(cfg, ensure_ascii=False)});")
    return "\n".join(out)


def build_html(data):
    """data: {title, summary, sections[{heading,body,steps?,chart?,diagram?}],
    conclusion, sources[]} → HTML autocontenido (libs inline)."""
    chartjs = CHARTJS.read_text() if CHARTJS.is_file() else ""
    mermaid = MERMAID.read_text() if MERMAID.is_file() else ""
    sections = data.get("sections", []) or []
    body = "\n".join(_section_html(s, i) for i, s in enumerate(sections))
    summary = _paras(data.get("summary", ""))
    conclusion = _paras(data.get("conclusion", ""))
    srcs = data.get("sources") or []
    sources = ("<div class='sources'><strong>Fuentes:</strong><ul>"
               + "".join(f"<li>{_esc(s)}</li>" for s in srcs) + "</ul></div>"
               ) if srcs else ""
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(data.get('title', 'Informe'))}</title>
<style>{CSS}</style>
<script>{chartjs}</script>
<script>{mermaid}</script>
</head><body>
<h1>{_esc(data.get('title', 'Informe'))}</h1>
<div class="meta">Informe generado por el asistente · {when}</div>
{f'<div class="summary"><strong>Resumen ejecutivo.</strong> {summary}</div>' if summary else ''}
{body}
{f'<div class="conclusion"><strong>Conclusión.</strong> {conclusion}</div>' if conclusion else ''}
{sources}
<script>
mermaid.initialize({{startOnLoad: true, securityLevel: 'loose',
  theme: window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'default'}});
{_chart_scripts(sections)}
</script>
</body></html>"""


_FENCE_RE = re.compile(r"```(chart|mermaid)[ \t]*\r?\n(.*?)```", re.S | re.I)
_STEP_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(.*)")
_SRC_RE = re.compile(r"(?i)^\s*(?:fuentes?|sources?)\s*:")


def _extract(body):
    """Saca fences (chart/mermaid) y listas del cuerpo; devuelve (texto, steps,
    chart|None, diagram|None). El chart es JSON pequeño → tolerante (strict=False)."""
    chart = diagram = None

    def repl(m):
        nonlocal chart, diagram
        kind, content = m.group(1).lower(), m.group(2).strip()
        if kind == "mermaid" and diagram is None:
            diagram = content
        elif kind == "chart" and chart is None:
            try:
                chart = json.loads(content, strict=False)
            except json.JSONDecodeError:
                log.warning("chart JSON inválido, ignoro: %r", content[:120])
        return ""

    body = _FENCE_RE.sub(repl, body or "")
    steps, text_lines = [], []
    for ln in body.splitlines():
        if _SRC_RE.match(ln):  # la línea de fuentes se extrae aparte, no va al cuerpo
            continue
        ms = _STEP_RE.match(ln)
        (steps.append(ms.group(1).strip()) if ms else text_lines.append(ln))
    return "\n".join(text_lines).strip(), steps, chart, diagram


def parse_report(md, fallback_title="Informe"):
    """Markdown del LLM → dict que consume build_html. Robusto: la prosa nunca se
    parsea como JSON; solo los bloques ```chart``` (pequeños y tolerantes)."""
    md = md or ""
    mt = re.search(r"^#\s+(.+)$", md, re.M)
    title = mt.group(1).strip() if mt else fallback_title
    parts = re.split(r"^##\s+(.+)$", md, flags=re.M)
    pre = parts[0].replace(mt.group(0), "", 1) if mt else parts[0]
    summary, _, _, _ = _extract(pre)
    msrc = re.search(r"(?im)^\s*(?:fuentes?|sources?)\s*:\s*(.+)$", md)
    sources = [s.strip() for s in re.split(r"[;,]", msrc.group(1))
               if s.strip()] if msrc else []
    sections, conclusion = [], ""
    for k in range(1, len(parts), 2):
        head = parts[k].strip()
        text, steps, chart, diagram = _extract(parts[k + 1] if k + 1 < len(parts) else "")
        if re.search(r"conclusi", head, re.I):
            conclusion = text
            continue
        if re.search(r"(?i)^\s*(fuentes?|sources?)\s*$", head):
            continue
        sec = {"heading": head, "body": text}
        if steps:
            sec["steps"] = steps
        if chart:
            sec["chart"] = chart
        if diagram:
            sec["diagram"] = diagram
        sections.append(sec)
    return {"title": title, "summary": summary, "sections": sections,
            "conclusion": conclusion, "sources": sources}


def _valid_pdf(path):
    if not path.is_file() or path.stat().st_size < 100:
        return False
    try:
        with open(path, "rb") as f:
            return f.read(5) == b"%PDF-"
    except OSError:
        return False


def render_pdf(html_path, pdf_path, timeout=120):
    """Chrome flatpak headless: HTML → PDF. --filesystem sobre el dir porque el
    /tmp del flatpak está aislado. Devuelve True si el PDF es válido."""
    d = str(Path(html_path).parent)
    argv = ["flatpak", "run", f"--filesystem={d}", CHROME_APP,
            "--headless", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
            "--virtual-time-budget=12000",
            f"--print-to-pdf={pdf_path}", f"file://{html_path}"]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as e:
        log.error("flatpak no encontrado: %s", e)
        return False
    except subprocess.TimeoutExpired:
        log.error("Chrome PDF timeout %ss · %s", timeout, html_path)
        return False
    ok = _valid_pdf(Path(pdf_path))
    if not ok:
        log.error("PDF inválido · rc=%d · stderr=%s", r.returncode, r.stderr.strip()[:400])
    return ok


def save_report(data, stamp=None):
    """Escribe generated/research_<stamp>.html y .pdf. Devuelve (html, pdf|None).
    El HTML siempre se escribe; el PDF puede ser None si Chrome falla."""
    GENERATED.mkdir(exist_ok=True)
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    html_path = GENERATED / f"research_{stamp}.html"
    pdf_path = GENERATED / f"research_{stamp}.pdf"
    html_path.write_text(build_html(data), encoding="utf-8")
    log.info("HTML escrito · %s (%d bytes)", html_path.name, html_path.stat().st_size)
    ok = render_pdf(html_path, pdf_path)
    if ok:
        log.info("PDF ok · %s (%d bytes)", pdf_path.name, pdf_path.stat().st_size)
    return html_path, (pdf_path if ok else None)


def demo():
    """Self-check: construye un reporte de muestra (chart + diagrama + steps),
    valida el HTML y renderiza el PDF."""
    data = {
        "title": "Informe de prueba — Rust vs Go",
        "summary": "Comparación de rendimiento para servicios de red.\n\nRust gana en latencia; Go en velocidad de desarrollo.",
        "sections": [
            {"heading": "Benchmarks", "body": "Datos de throughput.",
             "chart": {"type": "bar", "title": "req/s",
                       "labels": ["Rust", "Go"],
                       "datasets": [{"label": "req/s", "data": [150, 100]}]}},
            {"heading": "Flujo de decisión",
             "diagram": "graph TD; A[Inicio]-->B{Latencia crítica?}; B-->|sí|C[Rust]; B-->|no|D[Go];",
             "steps": ["Medir carga esperada", "Elegir lenguaje", "Prototipar"]},
        ],
        "conclusion": "Depende del contexto del proyecto.",
        "sources": ["evrone.com", "dev.to/gabrielanhaia"],
    }
    # parser markdown → data (robustez ante prosa con comillas/comas)
    md = ('# Rust vs Go\nResumen con "comillas" y comas, 1,5x.\n\n'
          '## Datos\ntexto\n```chart\n{"type":"bar","labels":["Rust","Go"],'
          '"datasets":[{"label":"req/s","data":[150,100]}]}\n```\n'
          '## Flujo\n```mermaid\ngraph TD; A-->B;\n```\n1. uno\n2. dos\n'
          '## Conclusión\nDepende.\nFuentes: evrone.com, dev.to\n')
    p = parse_report(md)
    assert p["title"] == "Rust vs Go", p["title"]
    assert p["sections"][0]["chart"]["type"] == "bar", "chart no parseado"
    assert p["sections"][1]["diagram"].startswith("graph TD"), "diagram no parseado"
    assert p["sections"][1]["steps"] == ["uno", "dos"], p["sections"][1].get("steps")
    assert p["conclusion"] == "Depende.", p["conclusion"]
    assert p["sources"] == ["evrone.com", "dev.to"], p["sources"]
    print("parse_report OK")
    h = build_html(data)
    assert "<canvas id=\"chart0\"></canvas>" in h, "falta canvas del chart"
    assert 'class="mermaid"' in h, "falta bloque mermaid"
    assert "Rust vs Go" in h, "falta título"
    assert len(h) > 500_000, "libs no embebidas (HTML muy chico)"
    print("build_html OK · %d bytes" % len(h))
    html_path, pdf_path = save_report(data, "demo")
    print("HTML:", html_path)
    if pdf_path and _valid_pdf(pdf_path):
        print("PDF OK:", pdf_path, pdf_path.stat().st_size, "bytes")
    else:
        print("PDF FALLÓ (¿Chrome flatpak disponible?)")
    # limpieza
    html_path.unlink(missing_ok=True)
    if pdf_path:
        pdf_path.unlink(missing_ok=True)


if __name__ == "__main__":
    demo()
