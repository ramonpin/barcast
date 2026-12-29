# Plan de Implementación por Fases — BarCast

Este documento divide la implementación de **BarCast** en **5 fases
incrementales**, alineadas con la especificación de
[dise_o_de_arquitectura_barcast.md](design/dise_o_de_arquitectura_barcast.md) y
los bocetos visuales de `design/ui/pc/` y `design/ui/movil/`.

> [!IMPORTANT] Ante cualquier discrepancia visual en los bocetos iniciales (por
> ejemplo, ausencia de botones `+ Cola`/`Reproducir` en archivos `raw/`, 5
> pestañas de escritorio con `Playlists` y `Ajustes` con Chromecast integrado, 4
> pestañas fijas en móvil con `Ajustes` en cabecera, ausencia de botón `Pausar`
> en el conversor o exclusión de historial/vistas/Hora Feliz en v1), prevalece
> siempre la especificación de `design/dise_o_de_arquitectura_barcast.md`.

---

## 1. Principios y Decisiones Acordadas

1. **Cada fase genera una versión verificable:** Al terminar cada fase el
   proyecto arranca con `just run`, pasa `just check` (`ruff check`, `ty check`,
   `complexipy` y `pytest`), no deja botones rotos ni código muerto y cuenta con
   criterios de verificación automatizados y manuales.
2. **Abstracción de Chromecast con modo simulado (`BARCAST_MOCK_CAST=1`):** Se
   definirá una interfaz común (`ChromecastBackend` como `typing.Protocol`) con
   dos implementaciones:
   - `PyChromecastController` (driver real sobre `pychromecast` en hilo dedicado
     serializado).
   - `MockChromecastController` (simulador en memoria activable vía variable de
     entorno `BARCAST_MOCK_CAST=1`), permitiendo verificar reproducción, eventos
     `IDLE`/`FINISHED`/`CANCELLED`/`ERROR`, `media_session_id`, volumen y
     anuncios en cualquier máquina y en CI sin hardware físico.
3. **Pruebas de integración HTTP, Range y SSE en `just check`:** En la Fase 1 se
   añadirán `httpx2` (requerido por `fastapi.testclient.TestClient`) y
   `pytest-asyncio` al grupo `dev` de `pyproject.toml`.
4. **Calidad y herramientas obligatorias en todas las fases:**
   - Gestión de entorno y dependencias con `uv`.
   - Linting y formato Python con `uv run ruff check .` y `uv run ruff format .`
     (target `py311`, longitud de línea 100).
   - Verificación estática de tipos con `uv run ty check`.
   - Verificación de complejidad cognitiva con
     `uv run complexipy --sort desc --failed app tests`.
   - Formateo de archivos Markdown con `deno fmt`.
   - **Invariante de dominio:** ningún archivo en `stage = 'raw'` puede
     reproducirse, añadirse a playlists/cola ni servirse por
     `/stream/{video_id}`.
   - **100 % offline en LAN:** `app/static/datastar.js` servido localmente (sin
     CDN), compatible con `datastar-py==1.0.3` (`datastar-patch-elements` y
     `datastar-patch-signals`).

### Mapa de Progresión por Fases

```mermaid
flowchart LR
    F1["Fase 1 (v0.1)\nSQLite + Escáner + Miniaturas\n+ Layout Escritorio y OSK"] -->
    F2["Fase 2 (v0.2)\nStreaming Range + Chromecast/Mock\n+ QR + Bus SSE"] -->
    F3["Fase 3 (v0.3)\nPlaylists + Cola Persistida\n+ FSM + Motor de Anuncios"] -->
    F4["Fase 4 (v0.4)\nInterfaz Móvil /m\nSincronizada en Vivo"] -->
    F5["Fase 5 (v1.0)\nConversor FFmpeg + Subidas 1GB\n+ Servicio systemd"]
```

### Resumen de Hitos Verificables

| Fase       | Versión | Capacidad demostrable al cerrar la fase                                                                                                                             | Verificación clave                                                                                                  |
| :--------- | :------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------ |
| **Fase 1** | `v0.1`  | Servidor web navegable en 5 pestañas, SQLite WAL, escaneo con caché + miniaturas JPG, modo `4:3 táctil` / `16:9 ratón` por cookie y teclado OSK.                    | `just check` + escaneo de vídeos reales en `media/` + cambio de modo sin FOUC + uso de OSK.                         |
| **Fase 2** | `v0.2`  | Streaming HTTP Range (`GET`/`HEAD` `206`) solo sobre `cast/`, control Chromecast real o `BARCAST_MOCK_CAST=1`, QR móvil SVG y sincronización multi-pestaña por SSE. | `just check` (Range 206, SSE, mock cast) + control simultáneo desde 2 pestañas y prueba opcional en Chromecast LAN. |
| **Fase 3** | `v0.3`  | Reproducción autónoma continua con playlists, cola persistida, máquina de estados, crash recovery e inyector de anuncios con 4 modos y todas sus reglas.            | `just check` (FSM + todas las reglas de anuncios + crash recovery) + cierre y reapertura del navegador sin corte.   |
| **Fase 4** | `v0.4`  | Web móvil independiente `/m` (4 pestañas inferiores + Ajustes en cabecera) sincronizada en tiempo real con escritorio.                                              | `just check` (rutas `/m*` + sync cruzada) + control desde móvil vía QR junto a pantalla de escritorio.              |
| **Fase 5** | `v1.0`  | Conversor FFmpeg `raw/` → `cast/` (mover, remux, convertir), progreso SSE, cancelación, subida streaming hasta 1 GB y unidad `systemd`.                             | `just check` (pipeline FFmpeg real + subidas + E2E) + subida desde móvil, conversión en vivo y emisión.             |

---

## 2. Fase 1 (`v0.1`) — Base de Datos, Escáner con Caché, Miniaturas y Layout Adaptativo

### Objetivo de la Fase

Establecer los cimientos de datos, inspección multimedia e interfaz de
escritorio. Al finalizar esta fase se podrá arrancar el servidor, escanear las
carpetas `videos/` y `anuncios/` (`raw/` y `cast/`), ver sus metadatos y
miniaturas, alternar entre los modos `4:3 táctil` y `16:9 ratón` sin parpadeo y
utilizar el teclado en pantalla (OSK) en los buscadores.

### Entregables y Archivos

1. **Tooling y dependencias de desarrollo (`pyproject.toml`, `justfile`):**
   - Añadir `httpx2` y `pytest-asyncio` en `[dependency-groups].dev` y
     configurar `asyncio_mode = "auto"` en `[tool.pytest.ini_options]`.
   - Actualizar la receta `fmt-md` en `justfile` para formatear también los
     archivos `.md` de raíz (como `plan-implementación.md`) además de `design/`.
2. **Capa de persistencia (`app/database.py`):**
   - Helper de conexión SQLite3 (`barcast.db`, ruta sobreescribible por variable
     de entorno `BARCAST_DB_PATH` o parámetro de app para tests aislados) que
     ejecuta en cada apertura:
     - `PRAGMA journal_mode = WAL;`
     - `PRAGMA foreign_keys = ON;`
     - `PRAGMA busy_timeout = 5000;`
   - Creación idempotente del esquema completo de la Sección 7: `media_files`,
     `playlists`, `playlist_items`, `playback_queue`, `player_state`
     (`CHECK (id = 1)`), `conversion_jobs` y `settings`.
   - Siembra de claves por defecto en `settings` (carpetas `./media/...`,
     `server_port=8000`, `default_ui_mode=4_3_touch`, `osk_auto_open=1`,
     parámetros de anuncios y FFmpeg) y fila única `player_state(id=1)`.
   - Modelos/dataclasses tipados y funciones CRUD básicas para `settings` y
     `media_files`.
3. **Inspector binario MP4 y miniaturas (`app/mp4_inspect.py`):**
   - `has_faststart(path: Path) -> bool`: lectura binaria de boxes MP4 de nivel
     superior (`size == 1` 64-bit y `size == 0` hasta EOF) devolviendo `True`
     solo si `moov` precede a `mdat` (< 1 ms, sin invocar procesos externos).
   - `generate_thumbnail(source: Path, dest: Path, duration_sec: float | None) -> bool`:
     generación asíncrona de miniatura JPG en `thumbnails_folder` vía `ffmpeg`
     (`asyncio.create_subprocess_exec`), tomando un fotograma seguro incluso en
     vídeos cortos (< 5 s).
4. **Escáner multimedia independiente con caché (`app/scanner.py`):**
   - Creación automática de los directorios configurados
     (`videos/{raw,cast,backup}`, `anuncios/{raw,cast,backup}` y `.thumbs`).
   - Escaneo de las 4 raíces activas (`videos/raw`, `videos/cast`,
     `anuncios/raw`, `anuncios/cast`) usando caché `(file_size, file_mtime)`
     contra SQLite para omitir `ffprobe` en archivos sin cambios.
   - Invocación asíncrona de `ffprobe` compatible con 4.4+/6.x
     (`-v error -show_entries format=duration:stream=codec_type,codec_name,width,height,pix_fmt -of json`).
   - Clasificación precisa de `format_status`:
     - En `cast/`: `'ready'` (o `'error'` si no es legible).
     - En `raw/`: `'ready_to_move'` (MP4 + H.264 `yuv420p` + AAC + `faststart` +
       `height <= converter_max_height`), `'needs_remux'` (códecs y altura
       válidos pero contenedor no MP4 o sin `faststart`), o
       `'needs_conversion'`.
   - Reconciliación con disco: eliminar/desmarcar registros cuyo fichero haya
     desaparecido.
5. **Frontend base de escritorio y OSK (`app/ui/desktop/`, `app/static/`):**
   - Descargar y versionar localmente el bundle `app/static/datastar.js`
     compatible con `datastar-py==1.0.3`.
   - `app/static/desktop.css`: tema oscuro fiel a `design/ui/pc/`, con layouts
     adaptativos controlados por `data-ui-mode="4_3_touch"` (botones mínimos
     `48x48px`, rejilla 2 columnas, controles paso a paso sin depender de
     `:hover`) y `data-ui-mode="16_9_mouse"` (panorámico multi-columna denso con
     soporte `:hover`).
   - `app/ui/desktop/layout.py`: shell HTML en `htpy`, lectura de cookie
     `barcast_ui_mode` (fallback a `settings.default_ui_mode`), cabecera con
     selector `4:3 Táctil` / `16:9 Ratón`, indicador de estado y navegación de
     las 5 pestañas (`Panel`, `Playlists`, `Biblioteca y Conversor`, `Anuncios`,
     `Ajustes`).
   - `app/ui/desktop/osk.py` y `app/static/osk.js`: teclado táctil inferior con
     distribuciones QWERTY Español (`Ñ`) y Numérico, eventos `pointerdown` con
     `event.preventDefault()` (sin perder el foco del `<input>`), campos
     numéricos con `type="text" inputmode="numeric"` y disparo de evento nativo
     `input`.
   - `app/ui/desktop/library.py`: explorador real de `cast/` y bandejas `raw/`
     con búsqueda, filtros por tipo/estado, estadísticas reales (conteo y
     espacio libre en disco) y cumplimiento estricto del invariante: **ningún
     archivo `raw/` muestra botones `+ Cola` ni `Reproducir`**.
   - `app/main.py` y `app/routes_desktop.py`: inicialización en `lifespan`,
     servicio de `/static`, rutas navegables para las 5 pestañas (las secciones
     de fases posteriores muestran estados vacíos informativos sin enlaces
     rotos), `POST /ui-mode` (persistencia en cookie) y `POST /library/scan`.

### Verificación de Fase 1

- **Tests automatizados (`tests/`):**
  - `tests/test_database.py`: PRAGMAs `WAL`/`FK`, `CHECK (id = 1)`, borrados en
    cascada y valores por defecto en `settings`.
  - `tests/test_mp4_inspect.py`: buffers MP4 sintéticos (`moov` antes de `mdat`,
    `mdat` antes de `moov`, box 64-bit, archivo inválido/truncado) y generación
    de miniatura JPG sobre vídeo sintético creado con `ffmpeg`.
  - `tests/test_scanner.py`: escaneo sobre `tmp_path` con vídeos generados por
    `ffmpeg` (H.264/AAC `faststart`, MP4 sin `faststart`, MKV remuxeable, vídeo
    incompatible), validación de caché `(file_size, file_mtime)` (sin
    re-ejecutar `ffprobe` si no cambia) y reconciliación al borrar ficheros.
  - `tests/test_desktop_phase1.py`: `TestClient` verificando `200 OK` en las 5
    pestañas, entrega local de `/static/datastar.js`, persistencia de cookie
    `barcast_ui_mode` y ausencia de botones de reproducción en ítems `raw/`.
- **Comando de cierre:** `just check` (lint + typecheck + pytest) en verde.
- **Verificación manual:**
  1. Ejecutar `just run` y abrir `http://localhost:8000/`.
  2. Colocar un MP4 válido en `media/videos/cast/` y otro archivo en
     `media/videos/raw/`, pulsar **Sincronizar carpeta** en `/library` y
     comprobar su clasificación, metadatos y ausencia de botones de reproducción
     en `raw/`.
  3. Alternar `4:3 Táctil` ↔ `16:9 Ratón`, recargar la página (`F5`) y confirmar
     que el modo persiste sin parpadeo (FOUC).
  4. En modo `4:3 Táctil`, enfocar el buscador de `/library`, escribir texto con
     `Ñ` y borrar usando el OSK verificando que el foco nunca se pierde.

---

## 3. Fase 2 (`v0.2`) — Streaming HTTP Range, Driver Chromecast (`pychromecast` + Mock), QR y Bus SSE

### Objetivo de la Fase

Habilitar el streaming seguro de medios listos para emisión, la conexión y
control básico de Chromecast (real o simulado), la generación del QR de acceso
móvil y la sincronización en tiempo real mediante Datastar SSE segmentado por
vista.

### Entregables y Archivos

1. **Streaming HTTP Range y recursos de medios (`app/main.py`):**
   - `GET` y `HEAD /stream/{media_id}`:
     - Verifica en SQLite que el registro existe y tiene `stage == 'cast'`.
     - Verifica con `Path.resolve().is_relative_to(...)` que el archivo está
       estrictamente dentro de `videos_cast_folder` o `ads_cast_folder` (bloqueo
       de path traversal y de cualquier archivo en `raw/`).
     - Responde con `Accept-Ranges: bytes`, soporte de `Range: bytes=start-end`
       (`206 Partial Content`, `Content-Range`, `Content-Length`), manejo de
       rangos inválidos (`416 Range Not Satisfiable`) y envío en streaming por
       chunks.
   - `GET /thumbs/{media_id}`: sirve la miniatura JPG validando su pertenencia a
     `thumbnails_folder` (fallback limpio si no existe).
   - `GET /qr.svg`: genera localmente en memoria el SVG con `segno` apuntando a
     `http://<HOST_ANUNCIADO>:<PUERTO>/m`.
2. **Driver de Chromecast y autodetección de IP (`app/chromecast.py`):**
   - Protocolo `ChromecastBackend` y modelos de estado (`CastDeviceInfo`,
     `MediaPlaybackStatus`, `ConnectionState`).
   - `resolve_advertise_host(settings, target_ip)`: respeta
     `settings.server_advertise_host` si está configurado; en caso contrario
     abre un socket UDP `connect((target_ip, 8009))` y lee `getsockname()[0]`
     (sin emitir paquetes).
   - `PyChromecastController`:
     - Serializa todas las llamadas bloqueantes de `pychromecast` con un
       `asyncio.Lock` y `asyncio.to_thread`.
     - Implementa descubrimiento mDNS, conexión/desconexión,
       `play_media(url, "video/mp4", title=..., thumb=...)`, `pause`, `play`,
       `stop`, `seek`, `set_volume` y `set_volume_muted`.
     - Registra `MediaStatusListener` y `ConnectionStatusListener` reenviando
       eventos al event loop con `loop.call_soon_threadsafe`.
   - `MockChromecastController` (seleccionable mediante `BARCAST_MOCK_CAST=1`):
     - Simula dispositivos descubribles, reproducción con progreso temporal
       real, `media_session_id` incremental, volumen, mute y transiciones
       controlables (`FINISHED`, `CANCELLED`, `ERROR`) para pruebas
       automatizadas y manuales.
3. **Bus de eventos Datastar SSE (`app/events.py`):**
   - Suscripciones segmentadas por interfaz (`desktop` / `mobile`) y vista
     (`panel`, `playlists`, `library`, `ads`, `settings`).
   - Emisión diferenciada con `datastar_py.ServerSentEventGenerator`:
     - `patch_signals` para telemetría continua (tiempo actual, duración,
       porcentaje, volumen, mute, estado de conexión).
     - `patch_elements` solo para bloques concretos con ID estable (tarjeta de
       reproducción, barra de estado, listado de dispositivos), sin reemplazar
       jamás `<input>` editables activos ni cerrar el OSK.
   - Limpieza segura de clientes desconectados y comportamiento no-op cuando no
     hay navegadores conectados.
4. **Controles en vivo y ajustes de red/dispositivo (`app/routes_desktop.py`,
   `app/ui/desktop/player_bar.py`, `app/ui/desktop/settings_ui.py`):**
   - Endpoint `GET /events?view=...` con `DatastarResponse` (snapshot inicial +
     stream continuo).
   - Panel principal (`/`): tarjeta "Reproduciendo Ahora" con miniatura, barra
     de progreso reactiva, controles reproducir/pausar/detener/seek, volumen
     (`-`, `+`, slider, silenciar), acceso rápido a `cast/` para lanzar un vídeo
     directamente y botón/modal con el QR móvil (`/qr.svg`).
   - Pestaña `Ajustes` (`/settings`): descubrimiento y selección de Chromecast
     (accesible también desde el badge de cabecera), IP/puerto anunciados, rutas
     de carpetas y preferencia de modo UI/OSK.

### Verificación de Fase 2

- **Tests automatizados (`tests/`):**
  - `tests/test_streaming.py`: `HEAD` con `Accept-Ranges` y `Content-Length`,
    `GET` completo (`200`), `GET` parcial con `Range: bytes=0-99` (`206` y
    `Content-Range`), `Range` fuera de límites (`416`), bloqueo de archivos
    `raw/` y path traversal (`403`/`404`), `/thumbs/{id}` y `/qr.svg`.
  - `tests/test_chromecast.py`: descubrimiento, `play_media`, `pause`/`play`,
    `seek`, volumen/mute y callbacks sobre `MockChromecastController`;
    resolución de IP con override manual vs autodetección UDP.
  - `tests/test_events_sse.py`: suscripción por `(channel, view)`, recepción de
    `datastar-patch-signals` y `datastar-patch-elements`, aislamiento entre
    vistas, baja limpia de suscriptores y emisión con 0 clientes.
- **Comando de cierre:** `just check` en verde.
- **Verificación manual:**
  1. Arrancar con `BARCAST_MOCK_CAST=1 just run` y abrir `/` en dos pestañas.
  2. Seleccionar el Chromecast simulado en `/settings`, lanzar un vídeo desde el
     acceso rápido de `/`, pausar y ajustar volumen en una pestaña y comprobar
     la sincronización en tiempo real en la segunda.
  3. Abrir el modal **QR Móvil** y verificar que codifica
     `http://<IP_LAN>:8000/m`.
  4. _(Opcional con Chromecast físico en LAN)_ Arrancar `just run`, descubrir el
     Chromecast real en `/settings` y reproducir un vídeo de
     `media/videos/cast/` comprobando pausa y salto de tiempo sin cortes.

---

## 4. Fase 3 (`v0.3`) — Playlists, Cola Persistida, Máquina de Estados y Motor de Anuncios

### Objetivo de la Fase

Implementar el núcleo autónomo de emisión en segundo plano: playlists, cola
activa persistida en SQLite, máquina de estados tolerante a fallos con crash
recovery y el _Ad Injector_ completamente configurable en caliente. Al terminar
esta fase el servidor funciona de forma continua aunque se cierren todas las
pestañas del navegador.

### Entregables y Archivos

1. **Motor de reproducción y máquina de estados (`app/player.py`):**
   - Estados explícitos: `STOPPED`, `LOADING`, `PLAYING`, `PAUSED`, `ADVANCING`,
     `RECONNECTING`.
   - Tarea asíncrona (`PlayerLoop`) gestionada por el `lifespan` de FastAPI que
     combina listeners reactivos del `ChromecastBackend` con un heartbeat cada
     1–2 segundos.
   - **Seguimiento de `media_session_id`:** ignora eventos `IDLE` anteriores a
     la sesión activa y evita avanzar dos veces ante el mismo `IDLE / FINISHED`.
   - **Políticas ante eventos:**
     - `IDLE + FINISHED`: consulta al `AdInjector` y avanza al siguiente anuncio
       o vídeo de `playback_queue` (aplicando `loop`/`shuffle` si la cola
       proviene de una playlist activa).
     - `IDLE + CANCELLED` o cambio de aplicación externa en Chromecast: pasa a
       `STOPPED` sin sobreescribir la sesión externa.
     - `IDLE + ERROR` / `INTERRUPTED`: registra error y salta al siguiente ítem
       con un límite de **3 fallos consecutivos** antes de detenerse en
       `STOPPED`.
   - **Gestión segura de volumen en anuncios:** al iniciar un anuncio con
     `ads_volume_adjust_enabled`, guarda `base_volume` en `player_state`, aplica
     `clamp(base_volume + ads_volume_delta_pct / 100.0, 0.0, 1.0)` y restaura
     siempre `base_volume` al terminar, saltar o detener el anuncio.
2. **Recuperación tras caída (_crash recovery_) en `lifespan` (`app/main.py`,
   `app/database.py`):**
   - Elimina huérfanos `*.tmp.mp4` en carpetas `cast/` y `*.upload.tmp` en
     carpetas `raw/`.
   - Marca como `'failed'` (con motivo de reinicio) los trabajos en
     `conversion_jobs` que quedaron en `'running'` y resincroniza
     `media_files.format_status` con el estado real en disco.
   - Restaura `playback_queue` y `player_state` (`base_volume`,
     `videos_since_last_ad`, `last_ad_at`, `shuffle_bag_json`).
3. **Motor de Anuncios (`AdInjector` en `app/player.py`):**
   - Interruptor general `ads_enabled`.
   - 4 modos mutuamente excluyentes (`ads_mode`):
     1. `every_n`: inyecta `ads_count_per_break` anuncios cada `ads_every_n`
        vídeos.
     2. `interval_min`: inyecta al finalizar el vídeo actual si transcurrieron
        al menos `ads_interval_min` minutos desde `last_ad_at`.
     3. `probability`: probabilidad configurable `0 %`–`100 %` al terminar cada
        vídeo.
     4. `manual_only`: desactiva inserciones automáticas manteniendo el disparo
        manual.
   - Reglas avanzadas:
     - Prioridad ponderada por anuncio (`ad_priority`: `1`, `2`, `3`) y bolsa
       barajada persistida (`shuffle_bag_json`) para evitar repeticiones
       consecutivas.
     - Cooldown mínimo por tiempo (`ads_cooldown_min`) y por número de vídeos
       (`ads_cooldown_videos`).
     - Horario comercial (`ads_schedule_enabled`, `ads_schedule_start`,
       `ads_schedule_end`) con soporte explícito para cruce de medianoche
       (`start > end` ⇒ `now >= start or now <= end`).
     - Omisión tras vídeos cortos (`ads_skip_short_videos_enabled`,
       `ads_short_video_max_sec`).
     - Activación individual (`media_files.active = 1`) restringida a
       `stage = 'cast'`.
   - **Inyección manual:** botón "Inyectar anuncio ahora" (concreto o aleatorio)
     que inserta en `playback_queue` con `source = 'ad_manual'` justo después
     del ítem en curso, sin cortar el vídeo actual.
   - **Previsualización en cola:** proyección determinista en modo `every_n`,
     indicador de regla activa en `interval_min`/`probability`, y visibilidad
     inmediata de los `ad_manual` en la siguiente posición.
4. **Playlists y Vistas de Escritorio (`app/ui/desktop/playlists.py`,
   `player_bar.py`, `settings_ui.py` / `ads_ui.py`, `routes_desktop.py`):**
   - CRUD completo de playlists en `/playlists` (crear, editar nombre, añadir,
     quitar y reordenar vídeos `cast/`, `shuffle`, `loop`, activar en Chromecast
     copiando a `playback_queue` sin acoplar futuras ediciones de la cola).
   - Cola activa editable en `/`: añadir vídeo desde biblioteca rápida, quitar,
     mezclar, limpiar, proyectar próximos anuncios y accesos rápidos de
     inyección manual.
   - Pestaña completa `Anuncios` (`/ads`): interruptor maestro, selector
     excluyente de modo, reglas avanzadas, ajuste de volumen con paso `-`/`+`,
     pool de anuncios con prioridad y toggle individual.

### Verificación de Fase 3

- **Tests automatizados (`tests/`):**
  - `tests/test_player_fsm.py`: ciclo completo de estados con
    `MockChromecastController`, filtrado de `IDLE` transitorios por
    `media_session_id`, no doble disparo, `CANCELLED` → `STOPPED`, límite de 3
    `ERROR` consecutivos → `STOPPED`, y restauración exacta de `base_volume` en
    fin normal, salto y parada.
  - `tests/test_ad_injector.py`: cobertura completa de los 4 modos,
    `ads_count_per_break > 1`, prioridad ponderada y `shuffle_bag` persistido,
    cooldown por tiempo y vídeos, horario normal y con cruce de medianoche
    (`18:00`–`02:30`), vídeos cortos pospuestos, y encolado manual
    `source = 'ad_manual'` sin interrumpir el vídeo actual.
  - `tests/test_playlists_queue.py`: CRUD de playlists, aislamiento entre
    ediciones de `playback_queue` y `playlist_items`, y rechazo `400`/`422` al
    intentar añadir archivos `stage = 'raw'`.
  - `tests/test_crash_recovery.py`: limpieza de `*.tmp.mp4` y `*.upload.tmp`,
    transición de jobs `'running'` → `'failed'`, y restauración de cola y
    `player_state` al reiniciar el `lifespan`.
- **Comando de cierre:** `just check` en verde.
- **Verificación manual:**
  1. Con `BARCAST_MOCK_CAST=1 just run`, crear una playlist de 3 vídeos y tener
     al menos 2 anuncios activos en `media/anuncios/cast/`.
  2. Configurar modo `every_n` (1 anuncio cada 2 vídeos) con atenuación de
     volumen `-12 %`, activar la playlist y comprobar la proyección en cola.
  3. Cerrar por completo la pestaña del navegador mientras se reproduce, esperar
     unos segundos y volver a abrir `/`: comprobar que el servidor siguió
     avanzando, inyectó el anuncio, restauró el volumen base y resincronizó la
     interfaz al instante.

---

## 5. Fase 4 (`v0.4`) — Interfaz Web Independiente para Móviles (`/m`)

### Objetivo de la Fase

Construir la experiencia móvil dedicada _mobile-first_ bajo el prefijo `/m`,
completamente independiente en vistas, CSS y canal SSE respecto al escritorio, y
sincronizada en tiempo real con todos los clientes conectados.

### Entregables y Archivos

1. **Estilos y Shell Móvil (`app/static/mobile.css`,
   `app/ui/mobile/layout.py`):**
   - `mobile.css` diseñado para manejo con una mano en tema oscuro (referencia
     `design/ui/movil/`), áreas táctiles generosas y soporte de
     `safe-area-inset`.
   - Shell HTML en `htpy` con `/static/datastar.js` local y **sin** `osk.js`
     (usa el teclado nativo de iOS/Android).
   - Cabecera fija con estado del Chromecast e icono directo a **Ajustes**
     (`/m/settings`).
   - Barra inferior fija (_Bottom Tab Bar_) con las **4 pestañas exactas**:
     `Mando` (`/m`), `Listas` (`/m/playlists`), `Anuncios` (`/m/ads`) y
     `Conversor` (`/m/converter`).
2. **Pantallas móviles independientes (`app/ui/mobile/`):**
   - `player_view.py` (`/m`, `/m/player`): tarjeta "Reproduciendo Ahora" con
     miniatura y barra de progreso (`patch_signals`), controles Pausa/Reanudar,
     Saltar y Parar, volumen (`-`, `+`, slider y Silenciar), botón destacado
     "Inyectar anuncio ahora" (encola al terminar el vídeo actual), cola
     editable con borrado rápido y añadir vídeo de `videos/cast/`.
   - `playlists_view.py` (`/m/playlists`, `/m/playlists/new`,
     `/m/playlists/{id}`): tarjeta de playlist activa, listado con botón
     "Reproducir en Sala", creación rápida y edición de nombre, vídeos `cast/`,
     `shuffle` y `loop`.
   - `ads_view.py` (`/m/ads`): interruptor maestro, selector excluyente de modo,
     reglas avanzadas, pool de anuncios con prioridad (`Baja`/`Media`/`Alta`),
     toggle individual y disparo manual.
   - `converter_view.py` (`/m/converter`): muestra el estado real de las
     bandejas `raw/` (acción detectada: _Mover directo_, _Remux rápido_ o
     _Convertir_), espacio libre en disco y botón funcional de sincronización de
     carpetas (los controles de encolado FFmpeg y subida streaming se activan en
     Fase 5, mostrados claramente sin endpoints rotos).
   - `settings_view.py` (`/m/settings`): descubrimiento y selección de
     Chromecast, estado e IP anunciada, sincronización manual de carpetas y
     enlace a vista de escritorio (`/`).
3. **Router y canal SSE móvil (`app/routes_mobile.py`, `app/main.py`):**
   - Registro del router móvil en `app/main.py`.
   - Stream `GET /m/events?view=...` independiente del canal de escritorio.
   - Todas las mutaciones reutilizan la misma capa de servicios (`player`,
     `database`, `scanner`, `chromecast`) y difunden actualizaciones tanto a
     clientes `mobile` como `desktop`.

### Verificación de Fase 4

- **Tests automatizados (`tests/`):**
  - `tests/test_mobile_routes.py`: render `200 OK` de todas las rutas `/m*`,
    presencia exacta de las 4 pestañas inferiores + enlace a `/m/settings` en
    cabecera, ausencia de `osk.js`, y cumplimiento del invariante `raw/`.
  - `tests/test_cross_client_sync.py`: acciones desde `/m` (pausa, volumen,
    cambio de playlist, toggle/inyección de anuncio) emiten eventos SSE a
    suscriptores `desktop` y `mobile`, y viceversa.
- **Comando de cierre:** `just check` en verde.
- **Verificación manual:**
  1. Abrir `/` en el ordenador y escanear el código QR con un teléfono en la
     misma red local (o abrir `/m` en modo responsivo móvil en paralelo).
  2. Navegar por las 4 pestañas inferiores y `/m/settings`.
  3. Cambiar volumen, saltar vídeo, activar una playlist e inyectar un anuncio
     desde `/m`, verificando reflejo instantáneo en `/`.

---

## 6. Fase 5 (`v1.0`) — Conversor Asíncrono FFmpeg (`raw/` → `cast/`), Subidas Streaming y Servicio

### Objetivo de la Fase

Completar el ciclo de vida de contenidos multimedia y dejar el sistema listo
para despliegue continuo en el ordenador del bar: conversión/remux/movimiento
automático `raw/` → `cast/` con progreso SSE y cancelación, subidas HTTP de
archivos grandes (hasta 1 GB) desde escritorio y móvil, y servicio `systemd`.

### Entregables y Archivos

1. **Cola asíncrona de conversión FFmpeg (`app/converter.py`):**
   - Worker en segundo plano (`asyncio.Task` en `lifespan`, **1 trabajo a la
     vez**) que ejecuta subprocesos con baja prioridad en Linux (`nice -n 10` /
     `ionice -c 3` cuando estén disponibles) y `-threads` configurable
     (`converter_threads`).
   - Tres estrategias según clasificación del escáner:
     - `move` (`ready_to_move`): promoción directa a `cast/` sin recodificar.
     - `remux` (`needs_remux`): `ffmpeg -c copy -movflags +faststart` hacia
       `<dest>.tmp.mp4` + renombrado atómico `os.replace`.
     - `convert` (`needs_conversion`): `ffmpeg` al perfil óptimo (`libx264`,
       perfil `high`, nivel `4.1`, `yuv420p`, escalado si supera
       `converter_max_height`, `-crf`, AAC estéreo `-b:a`,
       `-movflags +faststart`) hacia `<dest>.tmp.mp4` + renombrado atómico al
       finalizar con código `0`.
   - **Deduplicación e integridad en BD:**
     - Si el nombre destino ya existe en `cast/`, genera `nombre (2).mp4`,
       `nombre (3).mp4`, etc.
     - Al promocionar `raw/` → `cast/`, ejecuta `UPDATE` sobre la misma fila en
       `media_files` (preservando la FK `conversion_jobs.media_id`) y genera o
       actualiza la miniatura JPG en `./media/.thumbs/`.
     - Aplica `raw_post_action` sobre el original en `raw/`: `move_to_backup`
       (hacia su carpeta `backup/` dedicada) o `delete`.
   - **Progreso en tiempo real y cancelación:**
     - Parseo en vivo de `-progress pipe:1 -nostats` (`progress` `0–100`,
       `speed`, `eta_sec`) emitido por `SSE.patch_signals` a `/library` y
       `/m/converter`.
     - Acción **Cancelar** (sin "Pausar"): finaliza el subproceso FFmpeg de
       forma segura, elimina `<dest>.tmp.mp4`, marca el job como `'cancelled'` y
       restaura `media_files.format_status`.
2. **Subidas HTTP en streaming hasta 1 GB (`app/routes_desktop.py`,
   `app/routes_mobile.py`):**
   - Recepción `multipart/form-data` en streaming por chunks hacia
     `*.upload.tmp` en `videos/raw/` o `anuncios/raw/` seguido de renombrado
     atómico (nunca en RAM ni vía JSON de Datastar).
   - **Selector obligatorio de destino:** `video` o `ad` (rechaza con `422` si
     falta o es inválido) y saneamiento estricto del nombre de fichero.
   - Interruptor opcional **"Procesar automáticamente al subir"** que escanea y
     encola el archivo recién subido de forma inmediata.
3. **UI completa del conversor en escritorio y móvil
   (`app/ui/desktop/converter_ui.py`, `library.py`, `settings_ui.py`,
   `app/ui/mobile/converter_view.py`):**
   - Tarjeta de trabajo activo con barra de progreso en vivo, velocidad/ETA y
     botón **Cancelar**.
   - Acciones **Procesar** individual y **Procesar todos** sobre las bandejas
     `raw/`, cola de trabajos pendientes/recientes y formulario de subida con
     selector **Vídeo / Anuncio** + auto-procesado.
   - Configuración completa en `/settings` de parámetros FFmpeg
     (`converter_max_height`, `converter_crf`, `converter_audio_bitrate`,
     `converter_threads`, `converter_auto_process`) y `raw_post_action`.
4. **Modo servicio continuo (`deploy/barcast.service`, `deploy/README.md`):**
   - Unidad `systemd` lista para instalar en el equipo/Raspberry Pi del bar
     (`Restart=on-failure`, arranque con red activa, ejecución vía
     `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000`) y guía breve de
     instalación y consulta de logs con `journalctl`.

### Verificación de Fase 5

- **Tests automatizados (`tests/`):**
  - `tests/test_converter.py`: pruebas con `ffmpeg` real sobre vídeos sintéticos
    cortos en `tmp_path` cubriendo `move`, `remux` (verificando
    `has_faststart() == True`), `convert` (verificando H.264 `yuv420p` + AAC +
    `faststart` y escalado máximo), deduplicación `nombre (2).mp4`, preservación
    de `media_files.id` (`UPDATE`), `raw_post_action` (`move_to_backup` y
    `delete`) y cancelación con limpieza de `.tmp.mp4`.
  - `tests/test_upload.py`: subida streaming por chunks a `videos/raw/` y
    `anuncios/raw/`, obligatoriedad de `target_type`, saneamiento de nombre,
    límite de tamaño y auto-encolado al subir.
  - `tests/test_e2e_pipeline.py`: flujo completo desde subida de un anuncio en
    bruto → conversión automática a `anuncios/cast/` → verificación en pool de
    anuncios → reproducción con `MockChromecastController` e inyección del
    anuncio convertido.
- **Comando de cierre final:** `just check` (lint + typecheck + suite completa
  de pytest) y `just fmt-md` sin errores ni diferencias.
- **Verificación manual:**
  1. Subir un archivo `.mkv`/`.avi` como **Vídeo** y un clip corto como
     **Anuncio** desde `/m/converter` con "Procesar automáticamente al subir".
  2. Observar la barra de progreso en tiempo real simultáneamente en móvil
     (`/m/converter`) y escritorio (`/library`).
  3. Confirmar que al terminar desaparecen de `raw/` (según `raw_post_action`),
     aparecen en `cast/` con miniatura y pueden añadirse a la cola o entrar en
     la rotación de anuncios.
  4. Probar **Cancelar** sobre un trabajo en curso y confirmar que no quedan
     archivos `.tmp.mp4` huérfanos en `cast/`.

---

## 7. Riesgos Técnicos y Puntos de Atención

- **Compatibilidad `datastar.js` ↔ `datastar-py==1.0.3`:** verificar en la Fase
  1 que la versión local de `app/static/datastar.js` procesa los eventos
  `datastar-patch-elements` y `datastar-patch-signals` emitidos por
  `datastar-py==1.0.3`.
- **Preservación de foco y OSK con SSE:** nunca usar `patch_elements` sobre
  contenedores que envuelvan `<input>` editables; limitar las actualizaciones
  periódicas a `patch_signals` y los parches DOM a contenedores aislados.
- **Event loop libre de bloqueos:** toda interacción con `pychromecast`
  (incluyendo descubrimiento mDNS) debe pasar por el `asyncio.Lock` +
  `asyncio.to_thread`, y los listeners síncronos deben comunicar cambios vía
  `loop.call_soon_threadsafe`.
- **Compatibilidad Python 3.11+ en entorno 3.14:** el entorno local ejecuta
  Python 3.14 mientras `pyproject.toml` declara `requires-python = ">=3.11"`;
  mantener compatibilidad sintáctica 3.11+ validada por `ruff` y `ty`.
- **Integridad de rutas y sistema de archivos:** validar siempre
  `Path.resolve().is_relative_to(...)` en `/stream/{media_id}`,
  `/thumbs/{media_id}` y subidas HTTP, y usar siempre archivos temporales
  (`.tmp.mp4` / `.upload.tmp`) + `os.replace` atómico.
