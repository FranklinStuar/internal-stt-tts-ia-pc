# Investigación a fondo (`research`)

Acción del router para investigar un tema en profundidad y entregar un **informe
visual** — no una respuesta hablada de cuatro frases como `search`, sino un
documento con secciones, gráficas de datos y diagramas.

## Diferencia con `search`

| | `search` | `research` |
|---|---|---|
| Para | un dato puntual (clima, precio, una noticia) | investigar a fondo, comparar, un informe |
| Búsquedas | una | 2–4 (el tema se descompone en subconsultas) |
| Salida | 4 frases habladas ("Según la web,…") | informe **PDF + HTML** + resumen hablado corto |
| Modelo síntesis | rápido (M2.7) | profundo (M3) |

Disparadores típicos: *"investiga a fondo…", "hazme un informe sobre…",
"compara X con Y en detalle", "averigua todo sobre…"*.

## Qué genera

Dos archivos en `generated/`, siempre:

- `research_<ts>.pdf` — estático, se **abre por defecto** (Chrome headless).
- `research_<ts>.html` — interactivo (gráficas con hover/zoom), se abre si pides
  el resultado **"en web"** / "como página" / "en html".

Ambos son **autocontenidos**: Chart.js y Mermaid van embebidos, así que el HTML
se puede reabrir después sin depender del repo. Los dos quedan registrados en
`generated/catalog.jsonl`, de modo que luego puedes pedir *"ábreme el informe de
Rust"* y la acción `open` lo resuelve.

Al terminar, el asistente **abre el archivo mientras** te da un resumen hablado
corto de lo que encontró.

## Contenido del informe

Cada informe lleva título, resumen ejecutivo, entre 3 y 6 secciones, conclusión
y fuentes. Dentro de las secciones, M3 decide cuándo incluir:

- **Gráficas de datos** (Chart.js): barras, líneas, torta, radar — cuando hay
  números comparables.
- **Diagramas** (Mermaid): flujos, procesos, arquitecturas.
- **Pasos** numerados: para secuencias.

## Cómo funciona (pipeline)

```
pregunta ─▶ _subqueries (M3)          descompone en 2–4 búsquedas
        ─▶ mmx search query × N       dossier (las N búsquedas EN PARALELO)
        ─▶ REPORT_SYS (M3)            informe en MARKDOWN con bloques
        ─▶ report.parse_report        markdown → dict estructurado
        ─▶ report.build_html          plantilla + libs inline → HTML
        ─▶ report.render_pdf          Chrome headless → PDF
        ─▶ xdg-open + resumen hablado
```

**Por qué markdown y no JSON:** pedir al LLM un JSON gigante con toda la prosa
se rompe con cualquier comilla o coma sin escapar. En markdown la prosa nunca se
parsea como JSON; solo los bloques ```` ```chart ```` (specs pequeños) se parsean,
y de forma tolerante. Si el markdown viene raro, hay *fallback* a un informe de
una sola sección con el texto crudo.

## Piezas

- `assist.py` — rama `research`: `_subqueries`, `REPORT_SYS`, `_build_report_data`.
- `report.py` — `parse_report` (markdown→dict), `build_html`, `render_pdf`,
  `save_report`. Ejecutable como demo: `python3 report.py`.
- `vendor/chart.umd.min.js`, `vendor/mermaid.min.js` — libs embebidas.
- Logs: `logs/report.log` (HTML/PDF) y `logs/assist.log` (router, subconsultas).

## Detalles técnicos

- **Conciencia de fecha:** `hoy_es()` calcula la fecha de hoy en español sin
  depender del locale y la inyecta en `_subqueries`, `_build_report_data`, la
  respuesta rápida de `search` y `REPORT_SYS`. Los prompts exigen usar SOLO los
  resultados web (no la memoria del modelo), priorizar lo reciente y mirar el
  campo `date`; antes el LLM devolvía años/datos viejos.
- **Búsquedas en paralelo:** las 2–4 subconsultas corren con
  `ThreadPoolExecutor` (~1.7 s total en vez de 5–7 s en serie); se preserva el
  orden. (`search` hace una sola consulta, no aplica.)
- **Chrome vía Flatpak** (`com.google.Chrome`). mmx **no** genera PDF; solo
  renderiza Chrome. Su `/tmp` está aislado, por eso `render_pdf` lo lanza con
  `--filesystem=<dir de salida>` y rutas absolutas.
- Los charts se crean con `animation:false` para que el PDF capture el dibujo ya
  pintado; `--virtual-time-budget` da tiempo a que Mermaid termine antes del
  print.
- El HTML pesa ~3.8 MB (libs inline); el PDF, ~100 KB. Aceptable para uso local.

## Prueba manual

```bash
python3 report.py            # demo self-contenida: parser + HTML + PDF, con asserts
echo 'Investiga a fondo Rust vs Go para servicios de red' | python3 assist.py
ls -la generated/research_*.{pdf,html} | tail -2
grep -c ERROR logs/report.log logs/assist.log     # 0 en happy path
```

## Fuera de alcance

Navegación real de páginas (seguir enlaces, leer un artículo entero) — requeriría
un navegador controlado (Playwright/MCP). Hoy la fuente es la búsqueda web de mmx.
