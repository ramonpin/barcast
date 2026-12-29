#!/usr/bin/env bash
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
cd "$PROJECT_DIR" || exit 1

export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/usr/local/bin:$PATH"

BARCAST_HOST="${BARCAST_HOST:-0.0.0.0}"
BARCAST_PORT="${BARCAST_PORT:-8000}"

printf '\033]0;BarCast — Servidor\007'

LAN_IP=""
if command -v hostname >/dev/null 2>&1; then
  LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi

echo "============================================================"
echo " BarCast — Servidor local"
echo " Carpeta : ${PROJECT_DIR}"
echo " Local   : http://localhost:${BARCAST_PORT}/"
if [[ -n "${LAN_IP}" ]]; then
  echo " LAN     : http://${LAN_IP}:${BARCAST_PORT}/"
  echo " Móvil   : http://${LAN_IP}:${BARCAST_PORT}/m"
fi
echo "============================================================"
echo " Cierra esta ventana o pulsa Ctrl+C para detener BarCast."
echo

if command -v uv >/dev/null 2>&1; then
  CMD=(uv run uvicorn app.main:app --host "$BARCAST_HOST" --port "$BARCAST_PORT" "$@")
elif [[ -x "${PROJECT_DIR}/.venv/bin/uvicorn" ]]; then
  CMD=("${PROJECT_DIR}/.venv/bin/uvicorn" app.main:app --host "$BARCAST_HOST" --port "$BARCAST_PORT" "$@")
else
  echo "ERROR: No se encontró 'uv' ni '${PROJECT_DIR}/.venv/bin/uvicorn'." >&2
  echo "Instala uv o ejecuta 'uv sync' en ${PROJECT_DIR}." >&2
  if [[ -t 0 ]]; then
    read -r -p "Pulsa Intro para cerrar..." || true
  fi
  exit 1
fi

SERVER_PID=""
STOPPING=0

stop_server() {
  if [[ "$STOPPING" -eq 1 ]]; then
    return
  fi
  STOPPING=1

  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    echo
    echo "Deteniendo BarCast..."
    if command -v pkill >/dev/null 2>&1; then
      pkill -TERM -P "$SERVER_PID" 2>/dev/null || true
    fi
    kill -TERM "$SERVER_PID" 2>/dev/null || true

    local i=0
    while [[ $i -lt 50 ]] && kill -0 "$SERVER_PID" 2>/dev/null; do
      sleep 0.1
      i=$((i + 1))
    done

    if kill -0 "$SERVER_PID" 2>/dev/null; then
      echo "Forzando cierre de procesos restantes..."
      if command -v pkill >/dev/null 2>&1; then
        pkill -KILL -P "$SERVER_PID" 2>/dev/null || true
      fi
      kill -KILL "$SERVER_PID" 2>/dev/null || true
    fi

    wait "$SERVER_PID" 2>/dev/null || true
  fi
}

trap 'stop_server; exit 0' HUP INT TERM
trap 'stop_server' EXIT

"${CMD[@]}" &
SERVER_PID=$!

wait "$SERVER_PID"
EXIT_CODE=$?
SERVER_PID=""

if [[ "$STOPPING" -eq 0 && "$EXIT_CODE" -ne 0 ]]; then
  echo
  echo "BarCast terminó con código de error ${EXIT_CODE}."
  if [[ -t 0 ]]; then
    read -r -p "Pulsa Intro para cerrar..." || true
  fi
fi

exit "$EXIT_CODE"
