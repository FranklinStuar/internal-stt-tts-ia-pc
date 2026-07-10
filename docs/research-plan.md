# Plan — acción `research` (investigación a fondo con mmx)

> Estado: **EN EJECUCIÓN**. Alcance mínimo, mismas herramientas (mmx).
> Fecha: 2026-07-10.

## Problema

La acción `search` actual hace **una** búsqueda web (`mmx search query`) y
responde 4 frases habladas. Sirve para un dato puntual ("¿qué clima hace?"),
no para investigar un tema ("investiga a fondo X", "compara A vs B").

## Decisión

Nueva acción **`research`** en el mismo `assist.py`, mismo mmx, sin dependencias
nuevas ni archivos de módulo nuevos.

| Tema | Decisión |
|---|---|
| Herramienta | `mmx search query` (varias veces) + `mmx text chat` con `MiniMax-M3` para descomponer y sintetizar |
| Descomposición | M3 parte la pregunta en 2–4 subconsultas web complementarias |
| Salida | informe markdown en `generated/research_<ts>.md`, se abre con `xdg-open` + resumen hablado (4 frases) |
| Diferencia con `search` | search = dato rápido hablado; research = varias búsquedas → informe escrito |
| Router | se agrega `research` a la lista de acciones + descripción que distingue de `search` |

## Cambios (un solo archivo: `assist.py`)

1. `ROUTER`: añadir `research` a la lista de acciones y una línea que lo describe
   y lo diferencia de `search`.
2. Helper `_subqueries(question) -> list[str]`: M3 devuelve array JSON de 2–4
   búsquedas; fallback = `[question]` si el JSON falla (mismo patrón que el
   parseo del router).
3. Rama `elif action == "research":` — descompone, busca cada subconsulta,
   arma un dossier, M3 redacta el informe, guarda `.md`, lo abre, habla resumen.

## Errores

- Sin resultados en ninguna subconsulta → log ERROR + habla "no encontré nada".
- Fallo de M3 en síntesis → guarda lo que haya, no crashea.
- Reutiliza el wrapper `mmx()` (nunca lanza excepción) y `chat()`.

## Test manual

```bash
python3 -c "import ast; ast.parse(open('assist.py').read())"
echo 'Investiga a fondo las ventajas de Rust sobre Go para servicios de red' | python3 assist.py
ls -la generated/research_*.md | tail -1   # informe generado
grep -c ERROR logs/assist.log               # 0 en happy path
```

## Commit

```
feat: acción research — investigación a fondo con mmx (multi-búsqueda + informe)
```
