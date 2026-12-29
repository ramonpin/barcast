# Despliegue como servicio `systemd` — BarCast

Esta guía permite ejecutar **BarCast** de forma continua en el ordenador o
Raspberry Pi del bar para que siga emitiendo al Chromecast, inyectando anuncios
y completando conversiones FFmpeg aunque no haya navegadores abiertos.

## Instalación

1. Copia el repositorio a `/opt/barcast` (o ajusta `WorkingDirectory` en
   `barcast.service`).
2. Asegúrate de tener `ffmpeg`, `ffprobe` y `uv` instalados y ejecuta una vez:

   ```bash
   cd /opt/barcast && uv sync
   ```

3. Instala y activa la unidad de servicio:

   ```bash
   sudo cp deploy/barcast.service /etc/systemd/system/barcast.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now barcast
   ```

## Comprobación y logs

```bash
sudo systemctl status barcast
journalctl -u barcast -f
```

## Lanzador de escritorio (ventana de terminal)

Si prefieres arrancar BarCast manualmente desde un icono en el escritorio o en
el menú de aplicaciones (en una ventana de terminal con las trazas en vivo):

- `deploy/barcast.svg`: icono SVG de BarCast (se copia a
  `~/.local/share/icons/hicolor/scalable/apps/barcast.svg`).
- `deploy/run-barcast.sh`: arranca `uvicorn` mostrando la carpeta, URLs local y
  LAN, y detiene limpiamente el servidor al cerrar la ventana o pulsar `Ctrl+C`.
- `deploy/install-desktop.sh`: instala los accesos directos en el Escritorio y
  en `~/.local/share/applications/` apuntando a la ruta actual del repositorio.

### Instalación

```bash
just install-desktop
```

O sin `just`:

```bash
./deploy/install-desktop.sh
```

Opciones disponibles: `--no-desktop`, `--no-menu` y `--uninstall`.

> Si mueves el repositorio a otra carpeta permanente, vuelve a ejecutar
> `just install-desktop` desde la nueva ubicación para actualizar las rutas.

### Desinstalación

```bash
just uninstall-desktop
```
