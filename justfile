# Recetas estándar de desarrollo para BarCast

# Verificación completa (lint, tipos y tests)
check: lint typecheck test

# Verificación de tipos con ty
typecheck:
    uv run ty check

# Linting con ruff
lint:
    uv run ruff check .

# Formateo de código Python y Markdown
fmt:
    uv run ruff format .
    just fmt-md

# Formateo de documentación Markdown con deno
fmt-md:
    deno fmt design/

# Ejecución de pruebas con pytest
test:
    uv run pytest

# Arranque del servidor en desarrollo (accesible en red local)
run:
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
