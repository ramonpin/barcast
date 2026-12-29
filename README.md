# BarCast

Librería local de vídeos y anuncios para Chromecast pensada para bares y
locales. Gestiona listas de reproducción, inyecta anuncios configurables (vídeos
o imágenes estáticas) y convierte archivos en bruto al perfil óptimo de
reproducción sin depender de servicios externos ni de tener navegadores
abiertos.

## Características principales

- **Emisión continua en Chromecast:** control directo con `pychromecast` en hilo
  serializado y cola nativa (`QUEUE_LOAD` / `QUEUE_INSERT`) para transiciones
  sin cortes. Incluye reconexión al último dispositivo, recuperación automática
  tras caídas y funcionamiento independiente del navegador (puedes cerrar la
  pestaña sin interrumpir la emisión).
- **Dos interfaces sincronizadas en vivo (SSE):** frontend reactivo con Datastar
  y `htpy` servido 100 % en local (sin CDN ni paso de compilación):
  - **Escritorio / terminal de barra (`/`):** modos `4:3 Táctil` (con teclado en
    pantalla integrado) y `16:9 Ratón`, además de código QR para abrir el mando
    móvil.
  - **Móvil (`/m`):** control de reproducción, cola, listas, anuncios y
    conversor adaptados a pantalla pequeña.
- **Motor de anuncios configurable en caliente:**
  - Modos excluyentes: frecuencia fija (`every_n`), intervalo de tiempo
    (`interval_min`), probabilidad aleatoria (`probability`) y solo manual
    (`manual_only`).
  - Prioridades por anuncio (`Baja`, `Media`, `Alta`), bolsa barajada para no
    repetir, _cooldown_ por minutos o vídeos, horario comercial con cruce de
    medianoche, exclusión tras vídeos cortos, ajuste relativo de volumen
    (restaura el volumen base al terminar) e inyección manual en la siguiente
    posición de la cola.
- **Pipeline `raw/ → cast/ → backup/` independiente para vídeos y anuncios:**
  - Escáner con caché `(tamaño, mtime)` mediante `ffprobe` y detección binaria
    de átomo MP4 `faststart`.
  - Conversor FFmpeg secuencial (1 trabajo a la vez, baja prioridad con
    `nice`/`ionice`) que decide automáticamente entre mover directo (`move`),
    remux rápido sin recodificar (`remux`) o recodificar a H.264 High 4.1
    `yuv420p` + AAC estéreo + `+faststart` (`convert`).
  - Progreso en tiempo real por SSE, cancelación segura y escritura atómica con
    temporales y deduplicación de nombres.
  - Subida HTTP en streaming hasta 1 GB desde escritorio y móvil.
- **Anuncios como imágenes estáticas:** soporta `.jpg`, `.jpeg`, `.png`, `.webp`
  y `.bmp` en `anuncios/raw/`. FFmpeg los convierte en `.mp4` 16:9 centrados
  sobre fondo desenfocado (sin recortar texto ni precios) con pista AAC
  silenciosa. La duración es configurable por defecto en Ajustes, de forma
  opcional al subir y con botones `−5s` / `+5s` en el conversor antes de
  procesar. Incluye subida rápida dedicada en `/ads` y `/m/ads`.

## Stack tecnológico

- **Backend:** Python 3.11+, FastAPI, Uvicorn
- **Frontend:** Datastar (bundle local en `app/static/datastar.js`), `htpy`
- **Chromecast:** `pychromecast`
- **Persistencia:** SQLite3 (modo WAL y claves foráneas)
- **Multimedia:** `ffmpeg`, `ffprobe`, `segno` (QR en SVG), `python-multipart`
- **Calidad y entorno:** `uv`, `just`, `ruff`, `ty`, `complexipy`, `pytest`

## Requisitos

- Python `>= 3.11`
- [`uv`](https://docs.astral.sh/uv/)
- `ffmpeg` y `ffprobe` disponibles en el `PATH`
- Opcionales: [`just`](https://github.com/casey/just) (recetas estándar) y
  `deno` (formateo de Markdown)

## Instalación y arranque rápido

```bash
uv sync
just run
```

Sin `just`:

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Para probar la aplicación sin un Chromecast físico en la red:

```bash
BARCAST_MOCK_CAST=1 just run
```

Una vez iniciado el servidor, accede desde la red local a:

- **Escritorio / terminal de barra:** `http://<IP_LOCAL>:8000/`
- **Mando móvil:** `http://<IP_LOCAL>:8000/m`

Las carpetas de medios y la base de datos SQLite se crean automáticamente en el
primer arranque.

## Variables de entorno

| Variable            | Descripción                                                  | Valor por defecto |
| ------------------- | ------------------------------------------------------------ | ----------------- |
| `BARCAST_MOCK_CAST` | Usa un Chromecast simulado en memoria (`1`, `true` o `yes`). | Desactivado       |
| `BARCAST_DB_PATH`   | Ruta del archivo de base de datos SQLite3.                   | `barcast.db`      |

## Organización de carpetas de medios

Todas las rutas son configurables desde **Ajustes**:

```text
media/
├── videos/
│   ├── raw/       # Bandeja de entrada de vídeos sin procesar
│   ├── cast/      # Vídeos MP4 listos para emisión
│   └── backup/    # Originales movidos tras procesarse (opcional)
├── anuncios/
│   ├── raw/       # Bandeja de entrada de anuncios (vídeo o imagen estática)
│   ├── cast/      # Anuncios MP4 listos para emisión
│   └── backup/    # Originales movidos tras procesarse (opcional)
└── .thumbs/       # Miniaturas JPG generadas automáticamente
```

> Los archivos en `raw/` nunca se reproducen ni se añaden a la cola hasta que
> pasan a `cast/`.

## Estructura del repositorio

```text
.
├── app/
│   ├── main.py              # Entrada FastAPI, lifespan, streaming y QR
│   ├── database.py          # Esquema SQLite3 (WAL/FK) y repositorios
│   ├── scanner.py           # Escáner con caché y soporte de imágenes en anuncios/raw/
│   ├── mp4_inspect.py       # Detección binaria de faststart y miniaturas
│   ├── converter.py         # Subidas en streaming y cola FFmpeg raw/ -> cast/
│   ├── chromecast.py        # Driver pychromecast serializado y simulador
│   ├── player.py            # FSM del reproductor, crash recovery y AdInjector
│   ├── events.py            # Bus SSE segmentado por canal y vista
│   ├── broadcast.py         # Difusión SSE entre escritorio y móvil
│   ├── routes_desktop.py    # Rutas de escritorio (/)
│   ├── routes_mobile.py     # Rutas móviles (/m)
│   ├── static/              # Datastar, CSS y teclado en pantalla (OSK)
│   └── ui/                  # Vistas htpy separadas para desktop/ y mobile/
├── deploy/                  # Unidad systemd y guía de despliegue
├── design/                  # Documentación de arquitectura y bocetos UI
└── tests/                   # Suite pytest (unitarios, integración y E2E)
```

## Despliegue como servicio `systemd`

Para ejecutar BarCast de forma continua en un servidor Linux o Raspberry Pi,
consulta la guía en [deploy/README.md](deploy/README.md) y la unidad de ejemplo
[deploy/barcast.service](deploy/barcast.service).

Si prefieres un icono en el escritorio que abra el servidor en una ventana de
terminal con trazas (y lo detenga al cerrar la ventana), ejecuta
`just install-desktop` (más detalles en [deploy/README.md](deploy/README.md)).

## Desarrollo y calidad

El `justfile` agrupa las comprobaciones estándar del proyecto:

```bash
just check      # Ejecuta lint, typecheck, complexity y test
just test       # Ejecuta pytest
just lint       # Ejecuta ruff check .
just typecheck  # Ejecuta ty check
just complexity # Verifica complejidad cognitiva con complexipy
just fmt        # Formatea Python con ruff y Markdown con deno fmt
```

## Seguridad y red local

BarCast está pensado para ejecutarse exclusivamente en la **LAN/VLAN privada del
personal del bar** y no incluye autenticación. No lo expongas al WiFi de
clientes ni a Internet.

## Licencia

Este proyecto se distribuye bajo la licencia **MIT**.
