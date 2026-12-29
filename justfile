# Recetas estándar de desarrollo para BarCast

# Verificación completa (lint, tipos, complejidad y tests)
check: lint typecheck complexity test

# Verificación de tipos con ty
typecheck:
    uv run ty check

# Linting con ruff
lint:
    uv run ruff check .

# Verificación de complejidad cognitiva con complexipy
complexity:
    uv run complexipy --sort desc --failed app tests

# Formateo de código Python y Markdown
fmt:
    uv run ruff format .
    just fmt-md

# Formateo de documentación Markdown con deno
fmt-md:
    deno fmt README.md design/ plan-implementación.md deploy/README.md

# Ejecución de pruebas con pytest
test:
    uv run pytest

# Arranque del servidor en desarrollo (accesible en red local)
run:
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Instala el icono SVG y el lanzador en Escritorio y menú de aplicaciones
install-desktop:
    ./deploy/install-desktop.sh

# Elimina el icono y los accesos directos instalados
uninstall-desktop:
    ./deploy/install-desktop.sh --uninstall
