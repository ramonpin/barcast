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
