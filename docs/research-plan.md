# Plan — acción `research` (investigación a fondo con mmx)

> Estado: **v2 EN EJECUCIÓN** — reportes visuales (HTML + PDF).
> Fecha: 2026-07-10.

## Problema

`search` hace una búsqueda y responde hablando. No sirve para investigar a fondo
ni para entregar algo visual. Se quiere un **reporte visual** (gráficas de datos,
diagramas, pasos) generado tras varias búsquedas.

## Hechos verificados

- **mmx NO genera PDF** (recursos: text/image/video/music/search/vision/file;
  `file` es solo storage). El PDF se hace con **Chrome headless** (Flatpak
  `com.google.Chrome`, ya instalado) renderizando el HTML.
- Chrome flatpak escribe en su propio `/tmp`; hay que lanzarlo con
  `--filesystem=<dir de salida>` y rutas absolutas host-visibles.
- Verificado: Chart.js + Mermaid **inline** renderizan antes del `--print-to-pdf`
  (texto de nodos mermaid aparece en el PDF extraído).

## Decisiones (confirmadas con el usuario)

| Tema | Decisión |
|---|---|
| Formato | **Ambos siempre**: HTML interactivo + PDF estático. Abre PDF por defecto; HTML si pide "en web" |
| Gráficas de datos | **Chart.js** vendored (`vendor/chart.umd.min.js`) |
| Diagramas | **Mermaid** vendored (`vendor/mermaid.min.js`) — flowchart/sequence/state |
| Auto-contenido | Ambas libs **inline** en cada HTML (portable, ~3.8MB/reporte, PC local) |
| Contenido | M3 devuelve JSON estructurado (secciones con body/steps/chart/diagram); Python renderiza plantilla fija (robusto vs HTML crudo del LLM) |
| Reabrir | Reusa `catalog.jsonl` (log_entry action=research, file=pdf, html=…). El `open` ya resuelve rutas del catálogo |
| Resumen hablado | Corto (≤3 frases) y **mientras** se abre el archivo (xdg-open primero) |
| Ambigüedad | Si el usuario pide algo raro/no claro, `assist.py` no adivina — la regla la aplica el router vía `ask` |

## Cambios

- **Nuevo `report.py`**: `build_html(data)` (plantilla + libs inline + charts + mermaid),
  `render_pdf(html, pdf)` (Chrome flatpak headless), `save_report(data, stamp)`.
- **`assist.py`** rama `research`: M3 → JSON estructurado → `report.save_report` →
  abre PDF/HTML → resumen hablado corto → log al catálogo.
- **ROUTER**: research gana `format` = `pdf` (default) | `web`.
- **`vendor/`**: `chart.umd.min.js`, `mermaid.min.js`.

## Test

```bash
python3 -c "import ast; ast.parse(open('report.py').read()); ast.parse(open('assist.py').read())"
python3 report.py            # demo: construye HTML de muestra + PDF, asserts
echo 'Investiga a fondo Rust vs Go para servicios de red' | python3 assist.py
ls -la generated/research_*.pdf generated/research_*.html | tail -2
grep -c ERROR logs/assist.log logs/report.log
```

## Fuera de alcance

Navegación real de páginas (seguir links). Necesitaría Playwright/MCP.
