#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
RUNNER="${PROJECT_DIR}/deploy/run-barcast.sh"
ICON_SRC="${PROJECT_DIR}/deploy/barcast.svg"

if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP)"
else
  DESKTOP_DIR="${HOME}/Desktop"
fi
if [[ -z "${DESKTOP_DIR}" ]]; then
  DESKTOP_DIR="${HOME}/Desktop"
fi

DATA_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}"
APPS_DIR="${DATA_HOME}/applications"
ICON_DIR="${DATA_HOME}/icons/hicolor/scalable/apps"
ICON_DEST="${ICON_DIR}/barcast.svg"
MENU_FILE="${APPS_DIR}/barcast.desktop"
DESKTOP_FILE="${DESKTOP_DIR}/BarCast.desktop"

DO_UNINSTALL=0
INSTALL_DESKTOP=1
INSTALL_MENU=1

usage() {
  cat <<EOF
Uso: $(basename "$0") [opciones]

Instala el icono SVG y los accesos directos de BarCast para ejecutar
el servidor en una ventana de terminal con sus trazas.

Opciones:
  --uninstall    Elimina los accesos directos y el icono instalados
  --no-desktop   No crea el acceso directo en el Escritorio
  --no-menu      No crea el acceso directo en el menú de aplicaciones
  -h, --help     Muestra esta ayuda
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --uninstall)
      DO_UNINSTALL=1
      shift
      ;;
    --no-desktop)
      INSTALL_DESKTOP=0
      shift
      ;;
    --no-menu)
      INSTALL_MENU=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Opción desconocida: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

refresh_caches() {
  if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -d "${DATA_HOME}/icons/hicolor" ]]; then
    gtk-update-icon-cache -f -t "${DATA_HOME}/icons/hicolor" >/dev/null 2>&1 || true
  fi
  if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "${APPS_DIR}" ]]; then
    update-desktop-database "${APPS_DIR}" >/dev/null 2>&1 || true
  fi
}

if [[ "$DO_UNINSTALL" -eq 1 ]]; then
  rm -f "${DESKTOP_FILE}" "${MENU_FILE}" "${ICON_DEST}"
  refresh_caches
  echo "BarCast desinstalado del Escritorio, menú e iconos."
  exit 0
fi

if [[ ! -f "${RUNNER}" ]]; then
  echo "ERROR: No se encontró el lanzador ${RUNNER}." >&2
  exit 1
fi
if [[ ! -f "${ICON_SRC}" ]]; then
  echo "ERROR: No se encontró el icono ${ICON_SRC}." >&2
  exit 1
fi

chmod +x "${RUNNER}"

mkdir -p "${ICON_DIR}"
cp "${ICON_SRC}" "${ICON_DEST}"

escape_exec_arg() {
  local value="$1"
  if [[ "$value" =~ [[:space:]\"\'\`\$\&\|\;\(\)\<\>\\] ]]; then
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    value="${value//\$/\\\$}"
    value="${value//\`/\\\`}"
    printf '"%s"' "$value"
  else
    printf '%s' "$value"
  fi
}

EXEC_CMD="$(escape_exec_arg "${RUNNER}")"

DESKTOP_CONTENT="$(cat <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=BarCast
GenericName=Servidor local para Chromecast
Comment=Ejecuta el servidor BarCast en una ventana de terminal con trazas
Exec=${EXEC_CMD}
Path=${PROJECT_DIR}
Icon=${ICON_DEST}
Terminal=true
StartupNotify=false
Categories=AudioVideo;Video;Network;
Keywords=barcast;chromecast;video;anuncios;servidor;
EOF
)"

echo "Instalando BarCast desde: ${PROJECT_DIR}"
echo "  Icono     : ${ICON_DEST}"

if [[ "$INSTALL_MENU" -eq 1 ]]; then
  mkdir -p "${APPS_DIR}"
  printf '%s\n' "${DESKTOP_CONTENT}" > "${MENU_FILE}"
  chmod 644 "${MENU_FILE}"
  echo "  Menú      : ${MENU_FILE}"
fi

if [[ "$INSTALL_DESKTOP" -eq 1 ]]; then
  if [[ -d "${DESKTOP_DIR}" ]]; then
    printf '%s\n' "${DESKTOP_CONTENT}" > "${DESKTOP_FILE}"
    chmod +x "${DESKTOP_FILE}"
    if command -v gio >/dev/null 2>&1; then
      CHECKSUM="$(sha256sum "${DESKTOP_FILE}" | awk '{print $1}')"
      gio set -t string "${DESKTOP_FILE}" metadata::xfce-exe-checksum "${CHECKSUM}" 2>/dev/null || true
    fi
    echo "  Escritorio: ${DESKTOP_FILE}"
  else
    echo "  Aviso     : no existe el directorio del Escritorio (${DESKTOP_DIR}); omitido." >&2
  fi
fi

refresh_caches

echo
echo "Listo. Para desinstalarlo:"
echo "  just uninstall-desktop   (o ${PROJECT_DIR}/deploy/install-desktop.sh --uninstall)"
