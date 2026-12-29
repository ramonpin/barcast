# Diseño de Arquitectura: Librería de Vídeos para Bar (BarCast)

## 1. Visión General y Stack Tecnológico

El objetivo es crear una aplicación web local, rápida y pensada para ser
manejada tanto desde el ordenador/terminal táctil de la barra como desde el
teléfono móvil del personal en sala. Gestiona listas de reproducción de vídeos
locales, inyecta anuncios configurables desde su propia carpeta dedicada en un
Chromecast y cuenta con una herramienta secundaria para procesar vídeos y
anuncios en bruto y moverlos optimizados a sus respectivas carpetas de emisión.

- **Lenguaje:** Python 3.11+ (`requires-python = ">=3.11"`).
- **Framework Web:** **FastAPI** (con `uvicorn`, escuchando en `0.0.0.0:8000`
  por defecto para acceso en red local). Al ser asíncrono, maneja de forma
  nativa las conexiones persistentes SSE (_Server-Sent Events_) de Datastar, la
  cola de conversión en segundo plano y el streaming de archivos grandes sin
  bloquear la interfaz.
- **Frontend Reactivo y Vistas:** **Datastar** (`datastar-py`) + **`htpy`**.
  Todas las vistas y componentes HTML se escriben directamente en Python como
  funciones reutilizables, sin plantillas externas ni pasos de compilación
  (_build steps_). El bundle JavaScript de Datastar se sirve **localmente**
  desde `app/static/datastar.js` (sin depender de CDN, garantizando
  funcionamiento 100 % offline en el bar). Las vistas de **Escritorio/Terminal**
  (`/`) y **Móvil** (`/m`) se mantienen completamente separadas en módulos
  independientes para diseñar cada UX a medida, compartiendo el mismo backend y
  motor de reproducción.
- **Control de Chromecast:** **`pychromecast`** directamente. Sustituye a `catt`
  para evitar la dependencia innecesaria de `yt-dlp`, disponer de listeners
  reactivos (`MediaStatusListener` y `ConnectionStatusListener`), reconexión
  robusta ante microcortes WiFi y envío de metadatos/carátula con
  `play_media(url, "video/mp4", title=..., thumb=...)`. Todas las llamadas
  síncronas de `pychromecast` se ejecutan en un hilo dedicado serializado
  (`asyncio.to_thread` + `Lock`) para no bloquear nunca el event loop.
- **Base de Datos:** **SQLite3** (archivo local `barcast.db` con modo WAL y
  claves foráneas activas).
- **Conversor / Analizador y Miniaturas:** **`ffmpeg` y `ffprobe`** ejecutados
  de forma asíncrona (`asyncio.create_subprocess_exec`) para inspeccionar
  archivos en bruto, generar miniaturas JPG, convertirlos al perfil óptimo de
  Chromecast y promocionarlos a su carpeta de emisión correspondiente.
- **Dependencias adicionales:** `python-multipart` (subidas HTTP en streaming
  por chunks) y `segno` (generación local de códigos QR en SVG sin Pillow).
- **Tooling del proyecto:** `uv` (entorno y dependencias), `ruff` (linting y
  formateo Python), `ty` (verificación de tipos), `pytest` (tests) y `just`
  (recetas estándar).
- **Seguridad y acceso en red local:** Sin autenticación en v1; la aplicación
  está pensada para ejecutarse exclusivamente en la LAN/VLAN privada del
  personal del bar (no exponer al WiFi de clientes ni a Internet).

---

## 2. Arquitectura Clave: `pychromecast`, Streaming Local, Datastar y Ejecución Continua

Utilizamos una arquitectura cliente-servidor desacoplada, persistente y
reactiva:

1. **Streaming desde FastAPI (`/stream/{video_id}` y `/thumbs/{media_id}`):**
   - `/stream/{video_id}` acepta **`GET` y `HEAD`**, responde con
     `Accept-Ranges: bytes` y `206 Partial Content` (imprescindible para
     _buffering_, pausa y saltos fluidos en Chromecast).
   - Antes de servir un archivo se valida tanto en SQLite (`stage == 'cast'`)
     como en disco (`Path.resolve()` contenido estrictamente dentro de la
     carpeta `cast/` configurada para su tipo).
   - `/thumbs/{media_id}` sirve las miniaturas JPG generadas en
     `./media/.thumbs/`.
2. **Detección de IP local anunciada (`<IP_LOCAL_PC>`):**
   - Para evitar anunciar `127.0.0.1` o subredes internas de Docker/VPN, la IP
     de salida hacia el Chromecast se descubre abriendo un socket UDP
     `connect((chromecast_ip, 8009))` y leyendo `getsockname()[0]` (sin enviar
     paquetes).
   - Se permite un override manual opcional en `settings`
     (`server_advertise_host` y `server_port`), compartido también para generar
     la URL del código QR móvil.
3. **Control vía `pychromecast` en hilo serializado:**
   - Enviamos la URL local al Chromecast mediante
     `media_controller.play_media(url, "video/mp4", title=..., thumb=...)`.
   - Todas las operaciones bloqueantes (descubrimiento mDNS, conexión,
     reproducción, pausa, stop, seek, volumen y mute) se serializan con un
     `asyncio.Lock` y se ejecutan fuera del event loop mediante
     `asyncio.to_thread`.
4. **Motor de Reproducción (_Player Loop_) con máquina de estados:**
   - Una tarea asíncrona (`asyncio.Task`) gestionada por el ciclo de vida de
     FastAPI (_lifespan_) combina eventos de `MediaStatusListener` /
     `ConnectionStatusListener` con un _heartbeat_ periódico cada 1–2 segundos
     para progreso y salud de conexión.
   - **Estados explícitos:** `STOPPED`, `LOADING`, `PLAYING`, `PAUSED`,
     `ADVANCING`, `RECONNECTING`.
   - **Seguimiento de `media_session_id`:** evita falsos `IDLE` transitorios
     durante la carga inicial y dobles disparos si el Chromecast permanece en
     `IDLE / FINISHED` en el siguiente tick.
   - **Política ante eventos:**
     - `IDLE` + `FINISHED` (del `media_session_id` activo): consulta al _Ad
       Injector_ y avanza al siguiente anuncio o vídeo.
     - `IDLE` + `CANCELLED` o cambio de aplicación externa en el Chromecast:
       pasa a `STOPPED` sin sobreescribir lo que esté enviando otro usuario.
     - `IDLE` + `ERROR` / `INTERRUPTED`: registra el error y salta al siguiente
       elemento con un límite de **3 reintentos/fallos consecutivos** antes de
       detenerse en `STOPPED` para evitar bucles infinitos.
5. **Recuperación tras caída (_crash recovery_) en `lifespan`:**
   - Al arrancar el servidor, elimina archivos huérfanos `*.tmp.mp4` en `cast/`
     y `*.upload.tmp` en `raw/`.
   - Marca como `'failed'` (con motivo de reinicio) los trabajos de
     `conversion_jobs` que hubieran quedado en `'running'` y restablece
     `media_files.format_status` coherente con el disco.
   - Restaura la cola activa (`playback_queue`) y el estado/volumen base
     (`player_state`) persistidos en SQLite.
6. **Independencia total del navegador (Ejecución continua en segundo plano):**
   - **El navegador actúa solo como mando a distancia:** Ninguna lógica de
     reproducción, temporizador de anuncios ni cola de vídeos depende de
     pestañas abiertas ni de JavaScript en el cliente.
   - **Cierre sin interrupciones:** Al cerrar la pestaña o el navegador por
     completo, el proceso del servidor Python (`uvicorn`) sigue activo emitiendo
     al Chromecast, avanzando automáticamente en la playlist, inyectando
     anuncios y completando conversiones de `ffmpeg` sin cortes.
   - **Reconexión instantánea y multi-dispositivo:** Al volver a abrir la web
     (desde la pantalla táctil de la barra, otro PC o un móvil en la red local),
     Datastar se reconecta automáticamente al stream SSE correspondiente y
     sincroniza al instante la interfaz con el estado real del servidor.
   - **Modo servicio (Opcional):** Preparado para ejecutarse como servicio del
     sistema (`systemd` en Linux/Raspberry Pi o servicio en segundo plano en
     Windows) para arrancar automáticamente con el ordenador del bar.
7. **Bus de eventos Datastar SSE (`events.py`) por vista y no destructivo:**
   - Suscripciones segmentadas por interfaz y vista activa (`/events?view=...`
     para escritorio/terminal y `/m/events?view=...` para móvil), enviando a
     cada cliente únicamente los fragmentos relevantes para la pantalla que
     tiene abierta.
   - **`SSE.patch_signals` (JSON ligero):** para actualizaciones continuas de
     alta frecuencia (barra de progreso cada 1–2 s, tiempo transcurrido,
     volumen, porcentaje de conversión).
   - **`SSE.patch_elements`:** únicamente para cambios discretos en contenedores
     granulares (cambio de pista, modificación de cola, estado de trabajos,
     cambios de lista) sin reemplazar nunca `<input>` editables activos ni
     cerrar el teclado en pantalla (OSK).
   - Si no hay ningún navegador conectado, simplemente se omite el envío sin
     afectar al reproductor ni al conversor.

---

## 3. Motor de Anuncios Totalmente Configurable (_Ad Injector_)

Los anuncios cuentan con su **propia carpeta dedicada**, completamente
independiente de la carpeta de vídeos musicales/normales (con su propia bandeja
de entrada `./media/anuncios/raw/` y su propia carpeta de emisión
`./media/anuncios/cast/`, ambas configurables a cualquier ruta del disco). El
sistema permite configurar por completo su comportamiento en caliente desde la
web (tanto en ordenador como en móvil), sin reiniciar el servidor:

- **Interruptor general (`ads_enabled`):** Activar/desactivar anuncios en
  cualquier momento (útil en eventos especiales).
- **Modos de disparo mutuamente excluyentes (`ads_mode`):**
  1. **`every_n` (Frecuencia fija):** Reproducir $K$ anuncios
     (`ads_count_per_break`) cada $N$ vídeos (`ads_every_n`).
  2. **`interval_min` (Intervalo de tiempo):** Reproducir anuncio(s) si han
     pasado al menos $X$ minutos desde la última pausa publicitaria (esperando
     siempre a que termine el vídeo actual para no cortarlo).
  3. **`probability` (Probabilidad aleatoria):** Al finalizar cada vídeo, lanzar
     un anuncio con una probabilidad configurable del $0\%$ al $100\%$.
  4. **`manual_only` (Solo manual / bajo demanda):** Desactiva las inserciones
     automáticas manteniendo operativo el disparo manual.
- **Reglas de selección y control:**
  - **Prioridad por anuncio (`ad_priority`):** `1` (Baja), `2` (Media, por
    defecto) o `3` (Alta) para ponderar la frecuencia relativa de aparición de
    cada promoción en el pool.
  - **Sistema de "bolsa barajada" (_shuffle bag_) / no repetir consecutivo:**
    opcional; garantiza que no se repita ningún anuncio hasta agotar el ciclo
    ponderado de anuncios activos (persistido en
    `player_state.shuffle_bag_json`).
  - **Tiempo mínimo de enfriamiento (_cooldown_):** evita que salgan anuncios
    demasiado seguidos (mínimo `ads_cooldown_min` minutos y/o
    `ads_cooldown_videos` vídeos entre pausas publicitarias).
  - **Horario comercial (`ads_schedule_enabled`, `ads_schedule_start`,
    `ads_schedule_end`, ej. `18:00`–`02:30`):** con soporte explícito para
    rangos que cruzan medianoche (`start > end` ⇒ `now >= start or now <= end`).
  - **Evitar anuncios tras vídeos cortos (`ads_skip_short_videos_enabled`,
    `ads_short_video_max_sec`, ej. `120` s):** si el vídeo recién terminado dura
    menos del umbral configurado, se pospone el disparo hasta finalizar un vídeo
    que alcance la duración mínima.
  - **Ajuste relativo de volumen durante anuncios (`ads_volume_adjust_enabled`,
    `ads_volume_delta_pct`, ej. `-12%`):** al iniciar un anuncio se guarda
    `base_volume` (persistido en `player_state`), se aplica
    `clamp(base_volume + delta, 0.0, 1.0)` y se restaura siempre `base_volume`
    al terminar, saltar o detener el anuncio.
  - **Anuncios habilitados individualmente (`active`):** activar/desactivar
    anuncios concretos desde la biblioteca sin borrarlos de su carpeta.
  - **Disparo manual ("Inyectar anuncio ahora"):** encola un anuncio concreto o
    uno aleatorio **justo al terminar el vídeo actual** (sin cortar la
    reproducción en curso), registrándolo en `playback_queue` con
    `source = 'ad_manual'`.
  - **Previsualización en cola:** en modo `every_n` la cola muestra de forma
    determinista los próximos anuncios proyectados; en `interval_min` y
    `probability` muestra un indicador de estado/regla activa; los anuncios
    inyectados manualmente aparecen siempre en la siguiente posición de la cola.

> **Fuera de alcance en v1:** historial de reproducción, contador de vistas por
> anuncio y modo Hora Feliz (presentes como ideas visuales en algún boceto
> inicial, pero excluidos del alcance de la primera versión).

---

## 4. Componente Secundario: Conversor, Escáner y Miniaturas (`En Bruto` → `Emisión`)

Para garantizar una reproducción fluida y sin errores en cualquier generación de
Chromecast, el sistema separa estrictamente los **vídeos normales** de los
**anuncios**, y dentro de cada uno separa los archivos **en bruto** de los
archivos **listos para castear**. Todas las rutas son 100 % configurables desde
Ajustes (pudiendo apuntar incluso a distintos discos o rutas del sistema).

### Organización de Carpetas (Pipelines Independientes)

1. **Carpeta dedicada de Vídeos (`./media/videos/`):**
   - `raw/` (**En bruto**): Bandeja de entrada donde se copian o suben los
     vídeos musicales/generales sin procesar. **Nunca** se envían al Chromecast.
   - `cast/` (**Emisión**): Contiene exclusivamente vídeos `.mp4` verificados y
     optimizados listos para reproducir en listas.
   - `backup/` (**Respaldo opcional**): Originales movidos aquí tras completarse
     su paso a `cast/`.
2. **Carpeta dedicada de Anuncios (`./media/anuncios/`):**
   - `raw/` (**En bruto**): Bandeja de entrada exclusiva para anuncios y
     promociones nuevos sin procesar. No entran en rotación todavía.
   - `cast/` (**Emisión**): Contiene exclusivamente anuncios `.mp4` optimizados
     listos para ser inyectados por el _Ad Injector_.
   - `backup/` (**Respaldo opcional**): Originales de anuncios movidos aquí tras
     pasar a `cast/`.
3. **Carpeta de Miniaturas (`./media/.thumbs/`):**
   - Almacena las miniaturas JPG generadas automáticamente con `ffmpeg` durante
     el escaneo o la conversión (ruta configurable vía `thumbnails_folder`).

### Perfil Óptimo de Transmisión

El objetivo es generar archivos `.mp4` que el Chromecast decodifique por
hardware sin esfuerzo y empiecen a reproducirse al instante:

- **Contenedor:** MP4 con el átomo `moov` al inicio (`-movflags +faststart`)
  para reproducción progresiva inmediata vía HTTP.
- **Vídeo:** H.264 (`libx264`), perfil `high`, nivel `4.1`, formato de píxel
  `yuv420p` (máxima compatibilidad), resolución máxima configurable (ej. `1080p`
  o `720p`) y calidad constante (`-crf 22` o `-crf 23`).
- **Audio:** AAC estéreo (`-c:a aac -b:a 192k -ac 2`, bitrate configurable vía
  `converter_audio_bitrate`).

### Flujo de Inspección, Procesado y Paso de Carpeta (`raw/` → `cast/`)

1. **Inspección rápida (`ffprobe` + detector binario de `faststart`):**
   - **Caché de escaneo:** se compara `(file_size, file_mtime)` contra SQLite
     para no re-ejecutar `ffprobe` sobre archivos que no han cambiado.
   - **Compatibilidad de CLI:** los comandos de `ffprobe` usan únicamente flags
     compatibles con versiones `4.4+` y `6.x` (p. ej.
     `-v error -show_entries ... -of json`).
   - **Detección nativa de `faststart` (`app/mp4_inspect.py`):** como la salida
     JSON estándar de `ffprobe` no informa del orden de los átomos MP4, una
     rutina en Python (< 1 ms) lee las cabeceras de los boxes MP4 de nivel
     superior para comprobar si `moov` precede a `mdat`.
   - **Clasificación:**
     - `ready_to_move`: ya cumple al 100 % el perfil óptimo (MP4 + H.264
       `yuv420p` + AAC + `faststart`). Se mueve instantáneamente a `cast/` sin
       recodificar.
     - `needs_remux`: códecs compatibles pero contenedor no óptimo (ej. `.mkv` o
       MP4 sin `faststart`). Copia rápida de flujos
       (`-c copy -movflags +faststart`) hacia `cast/`.
     - `needs_conversion`: códecs incompatibles (ej. HEVC/H.265, AVI, AC3, etc.)
       o resolución superior al límite. Recodificación con `ffmpeg` al perfil
       óptimo hacia `cast/`.
2. **Escritura atómica, colisiones e integridad en BD:**
   - Durante la conversión o remux, el archivo se escribe con extensión
     `.tmp.mp4` y solo se renombra atómicamente a `.mp4` en `cast/` cuando
     `ffmpeg` termina con código `0`.
   - Si ya existe un archivo con el mismo nombre en `cast/`, se deduplica el
     destino (`nombre (2).mp4`) para evitar sobreescrituras y colisiones en
     `UNIQUE(filepath)`.
   - Al promocionar `raw/` → `cast/`, se hace `UPDATE` sobre la misma fila en
     `media_files` (preservando la integridad referencial con
     `conversion_jobs.media_id`) y se genera/actualiza la miniatura JPG en
     `./media/.thumbs/`.
3. **Limpieza automática de la carpeta en bruto:** Una vez verificado el archivo
   final en `cast/`, el archivo original sale de `raw/` según `raw_post_action`:
   - **Opción A (`move_to_backup`):** se mueve a su carpeta `backup/`
     correspondiente.
   - **Opción B (`delete`):** se elimina de `raw/` para ahorrar espacio.
4. **Cola asíncrona (1 trabajo a la vez):**
   - Ejecución secuencial en segundo plano con baja prioridad (`nice`/`ionice`
     en Linux y `-threads` configurable vía `converter_threads`) para no afectar
     a la reproducción en directo.
   - Progreso en tiempo real parseado desde `-progress pipe:1` (`progress`,
     `speed`, `eta_sec`) emitido vía `SSE.patch_signals` a escritorio y móvil.
   - **Control:** se ofrece acción **Cancelar** (sin "Pausar", ya que
     `SIGSTOP`/`SIGCONT` no es portable ni fiable con subprocesos).
5. **Subida directa de archivos grandes (hasta 1 GB):**
   - Siempre vía `multipart/form-data` en streaming por chunks hacia un archivo
     temporal `.upload.tmp` seguido de renombrado atómico (nunca se lee el
     archivo completo en RAM ni se envía por JSON de Datastar).
   - **Selector obligatorio de destino:** **Vídeo** (`videos/raw/`) o
     **Anuncio** (`anuncios/raw/`), con interruptor opcional de _"Procesar
     automáticamente al subir"_.
6. **Invariante de UI sobre archivos `raw/`:**
   - Ningún archivo en `stage = 'raw'` puede añadirse a la cola ni reproducirse
     en el Chromecast. La interfaz **no** debe mostrar botones `+ Cola` ni
     `Reproducir` para archivos pendientes de procesado.

---

## 5. Interfaz de Ordenador / Terminal de Barra (`/`)

La aplicación de escritorio/terminal incorpora un **selector de modo de pantalla
y entrada** accesible desde la barra superior y desde Ajustes. La preferencia se
persiste **por navegador/dispositivo mediante Cookie HTTP** (`barcast_ui_mode`,
con fallback a `settings.default_ui_mode` en SQLite) para que `htpy` renderice
directamente el modo correcto desde el servidor sin parpadeos (FOUC) ni
desincronizaciones SSE.

### Navegación Unificada de Escritorio (5 pestañas superiores)

1. **`Panel` (`/`):** control de reproducción en vivo, barra de progreso,
   volumen, botón _"Inyectar anuncio ahora"_, cola activa editable, acceso
   rápido a biblioteca (`cast/`) y botón/modal con **código QR** para abrir `/m`
   en el móvil.
2. **`Playlists` (`/playlists`):** CRUD completo de listas de reproducción,
   ordenación, modo aleatorio/bucle y activación directa en el Chromecast.
3. **`Biblioteca y Conversor` (`/library`):** explorador de emisión (`cast/`),
   bandejas de entrada (`raw/` sin acciones de reproducción directa), subida de
   archivos (Vídeo/Anuncio) y cola de conversión FFmpeg en vivo.
4. **`Anuncios` (`/ads`):** interruptor maestro, selector excluyente de modo,
   reglas avanzadas (prioridad, cooldown, horario comercial, evitar vídeos
   cortos, ajuste de volumen) y pool de anuncios con activación individual.
5. **`Ajustes` (`/settings`):** descubrimiento y selección de dispositivos
   Chromecast (accesible también desde el indicador de estado en cabecera), IP/
   puerto anunciados, rutas de carpetas, parámetros de FFmpeg y preferencias de
   interfaz/OSK.

### Modos de Interfaz Soportados

Cambiar de modo alterna `data-ui-mode="4_3_touch"` o `data-ui-mode="16_9_mouse"`
en el elemento raíz y adapta tanto la rejilla CSS como los componentes
renderizados por `htpy`:

1. **Modo `4:3 + táctil` (Terminal de barra / Kiosco):**
   - Área mínima de toque de `48px x 48px` con espaciado generoso.
   - Controles paso a paso (`-` / `+`) en lugar de campos numéricos pequeños o
     deslizadores finos, y sin acciones ocultas tras `:hover`.
   - Rejilla equilibrada de 2 columnas diseñada para proporción `4:3` sin
     desplazamiento horizontal.
   - Teclado en pantalla (OSK) habilitado automáticamente al tocar campos de
     texto o búsqueda.
2. **Modo `16:9 + ratón` (Monitor panorámico / Escritorio):**
   - **Distribución panorámica multi-columna:** aprovecha el ancho `16:9`
     colocando en paralelo el control de reproducción + cola activa y la
     biblioteca/catálogo rápido (o paneles de configuración/pool), reduciendo el
     scroll vertical y mostrando más información simultáneamente.
   - **Densidad y precisión:** controles más compactos con soporte completo para
     estados `:hover`, rueda del ratón y gestión fina de listas.
   - **Teclado en pantalla desactivado por defecto:** se asume uso de teclado
     físico y ratón (activable manualmente en Ajustes).

### Teclado en Pantalla Integrado (_On-Screen Keyboard_)

Componente propio en `app/ui/desktop/osk.py` y `app/static/osk.js` para operar
sin teclado físico en modo kiosco:

- **Despliegue inteligente:** panel inferior superpuesto (_bottom drawer_) al
  enfocar campos de texto o pulsar el icono de teclado en los buscadores.
- **Dos distribuciones:** **Alfanumérico (QWERTY Español con `Ñ`)** y
  **Numérico**.
- **Detalles técnicos obligatorios:**
  - Los botones del teclado escuchan `pointerdown` llamando a
    `event.preventDefault()` para **no robar el foco** del `<input>` activo.
  - Los campos numéricos que usen OSK utilizan `type="text" inputmode="numeric"`
    (en `type="number"`, `selectionStart` no está soportado de forma estándar).
  - Al pulsar una tecla virtual se actualiza el valor y se dispara el evento
    nativo `input` para que Datastar reaccione igual que con teclado físico.

### Prototipos de Interfaz (UX — Escritorio)

> [!NOTE] Los bocetos siguientes son la referencia visual inicial; en caso de
> diferencia en pestañas, botones o reglas (p. ej. ausencia de `+ Cola` en
> archivos `raw/`, pestaña `Playlists`, `Ajustes` con Chromecast integrado o
> exclusión de extras no incluidos en v1), prevalece la especificación de este
> documento. Además, los 3 bocetos iniciales `4:3` mostraban el texto
> `9:16 Ratón` en el selector por una errata previa; el modo correcto es
> **`16:9 Ratón`**.

#### Panel Principal: Control de Reproducción y Cola (Modo `4:3 + táctil`)

![Panel Principal - Modo 4:3 Táctil](ui/pc/reproductor_videos.webp)

#### Panel Principal: Control de Reproducción y Cola (Modo `16:9 + ratón`)

![Panel Principal - Modo 16:9 Ratón](ui/pc/reproductor_videos_16_9.webp)

#### Biblioteca de Medios y Conversor FFmpeg

![Biblioteca y Conversor - Modo 4:3 Táctil](ui/pc/conversor_videos.webp)

#### Configuración del Gestor de Anuncios (con Teclado Táctil Activo)

![Gestor de Anuncios - Modo 4:3 Táctil](ui/pc/geestor_anuncios.webp)

---

## 6. Interfaz Web Independiente para Móviles (`/m`)

La versión móvil consiste en **páginas HTML y componentes `htpy` completamente
independientes** bajo el prefijo `/m` (con su propia hoja de estilos
`mobile.css` y su propio canal SSE `/m/events?view=...`).

### Navegación Unificada y Principios (_Mobile-First_)

- **Barra inferior fija (_Bottom Tab Bar_) con 4 pestañas:** **Mando** (`/m`),
  **Listas** (`/m/playlists`), **Anuncios** (`/m/ads`) y **Conversor**
  (`/m/converter`).
- **Botón de Ajustes en cabecera (`/m/settings`):** selector de dispositivo
  Chromecast, estado de conexión e IP anunciada, sincronización manual de
  carpetas y enlace para cambiar a la vista de escritorio.
- **Sin teclado virtual propio:** usa el teclado nativo de iOS/Android.
- **Acceso rápido:** código QR visible en escritorio apuntando a
  `http://<HOST_ANUNCIADO>:<PUERTO>/m`.
- **Sincronización en vivo:** cualquier cambio desde móvil o escritorio se
  refleja al instante en todos los clientes conectados vía Datastar SSE.

### Pantallas de la Aplicación Móvil

#### 1. Mando y Cola Activa (`/m` o `/m/player`)

- Tarjeta **"Reproduciendo Ahora"** con miniatura, título, barra de progreso
  (vía `patch_signals`), **Pausa / Reanudar**, **Saltar vídeo** y **Parar**.
- Control de volumen del Chromecast (`-`, `+`, porcentaje en vivo, deslizador y
  **Silenciar**).
- Cola de reproducción activa con eliminación rápida de ítems, añadir vídeo
  suelto desde `videos/cast/` y botón **"Inyectar anuncio ahora"** (encola al
  terminar el vídeo actual).

#### 2. Gestión de Listas de Reproducción (`/m/playlists`)

- Listado de playlists con miniatura, número de vídeos, duración total y botón
  para activar/reproducir en el Chromecast.
- Creación rápida (`/m/playlists/new`) y edición (`/m/playlists/{id}`) de
  nombre, vídeos (`cast/`), modo aleatorio (_shuffle_) y bucle (_loop_).

#### 3. Control de Anuncios (`/m/ads`)

- Interruptor maestro (`ads_enabled`), selector excluyente de modo (`every_n`,
  `interval_min`, `probability`, `manual_only`) y reglas avanzadas (cooldown,
  horario comercial, vídeos cortos, ajuste de volumen).
- Pool de anuncios (`anuncios/cast/`) con prioridad (`Baja`/`Media`/`Alta`),
  interruptor individual y disparo manual.

#### 4. Conversor de Vídeos (`/m/converter`)

- Tarjeta del trabajo activo con progreso en tiempo real (`0%`–`100%`),
  velocidad/ETA y botón **Cancelar** (sin "Pausar").
- Bandejas `raw/` pendientes de procesar (vídeo o anuncio, acción detectada:
  _Mover directo_, _Remux rápido_ o _Convertir_), con **"Procesar"** individual
  y **"Procesar todos"**.
- Subida directa desde el móvil en streaming (`multipart/form-data`) con
  **selector obligatorio de destino: Vídeo o Anuncio** e interruptor de
  **"Procesar automáticamente al subir"**.
- Cola de trabajos y botón de sincronización de carpetas.

#### 5. Ajustes Móvil (`/m/settings`)

- Descubrimiento/selección de Chromecast, estado del servidor e IP anunciada,
  resincronización de carpetas y enlace a vista de escritorio (`/`).

### Prototipos de Interfaz Móvil (UX)

> [!NOTE] Los bocetos siguientes sirven de referencia visual inicial; en caso de
> diferencia (p. ej. 4ª pestaña fija en `Conversor` con `Ajustes` en cabecera,
> ausencia de botón `Pausar` en conversión, selector Vídeo/Anuncio en subida o
> cola de anuncios al terminar el vídeo actual), prevalece la especificación de
> este documento.

#### Mando y Cola Activa (`/m`)

![Mando y Cola - Móvil](ui/movil/reproductor_videos.webp)

#### Gestión de Listas de Reproducción (`/m/playlists`)

![Listas de Reproducción - Móvil](ui/movil/gestor_listas.webp)

#### Control de Anuncios (`/m/ads`)

![Control de Anuncios - Móvil](ui/movil/gerstor_anuncios.webp)

#### Conversor de Vídeos (`/m/converter`)

![Conversor de Vídeos - Móvil](ui/movil/conversor_video.webp)

---

## 7. Esquema de Base de Datos (SQLite3)

Al abrir cada conexión SQLite se ejecutan obligatoriamente:

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

### `media_files` (Vídeos y Anuncios en Emisión y en Bruto)

| Campo            | Tipo        | Descripción                                                                                    |
| :--------------- | :---------- | :--------------------------------------------------------------------------------------------- |
| `id`             | INTEGER PK  | Identificador único                                                                            |
| `title`          | TEXT        | Nombre amigable                                                                                |
| `filepath`       | TEXT UNIQUE | Ruta actual en disco (`media/videos/...` o `media/anuncios/...`)                               |
| `stage`          | TEXT        | `'raw'` (bandeja de entrada) o `'cast'` (listo en carpeta de emisión)                          |
| `media_type`     | TEXT        | `'video'` o `'ad'`                                                                             |
| `file_size`      | INTEGER     | Tamaño en bytes (caché de escaneo)                                                             |
| `file_mtime`     | REAL        | Marca de tiempo de modificación en disco (caché de escaneo)                                    |
| `duration_sec`   | REAL        | Duración exacta extraída con `ffprobe`                                                         |
| `width`          | INTEGER     | Ancho en píxeles                                                                               |
| `height`         | INTEGER     | Alto en píxeles                                                                                |
| `video_codec`    | TEXT        | Códec de vídeo detectado (ej. `h264`, `hevc`)                                                  |
| `pix_fmt`        | TEXT        | Formato de píxel (ej. `yuv420p`)                                                               |
| `audio_codec`    | TEXT        | Códec de audio detectado (ej. `aac`, `ac3`)                                                    |
| `faststart`      | BOOLEAN     | `1` si el átomo `moov` precede a `mdat` (verificado por inspector binario MP4)                 |
| `thumbnail_path` | TEXT        | Ruta relativa de la miniatura JPG en `./media/.thumbs/` (nullable)                             |
| `format_status`  | TEXT        | `'ready'`, `'ready_to_move'`, `'needs_remux'`, `'needs_conversion'`, `'converting'`, `'error'` |
| `ad_priority`    | INTEGER     | Prioridad de rotación para anuncios: `1` (Baja), `2` (Media, defecto), `3` (Alta)              |
| `active`         | BOOLEAN     | Habilitado para reproducción (solo aplica cuando `stage = 'cast'`)                             |
| `created_at`     | TEXT        | Marca ISO-8601 UTC de alta                                                                     |
| `updated_at`     | TEXT        | Marca ISO-8601 UTC de última actualización                                                     |

### `playlists` y `playlist_items`

- **`playlists`:** `id` (INTEGER PK), `name` (TEXT), `shuffle` (BOOLEAN), `loop`
  (BOOLEAN), `created_at` (TEXT), `updated_at` (TEXT).
- **`playlist_items`:** `id` (INTEGER PK), `playlist_id` (INTEGER FK →
  `playlists.id ON DELETE CASCADE`), `media_id` (INTEGER FK →
  `media_files.id ON DELETE CASCADE`), `position` (INTEGER).

### `playback_queue` (Cola Activa Persistida)

Separada de `playlist_items` para que editar la cola en directo (quitar o añadir
vídeos sueltos o inyectar anuncios) no modifique las playlists guardadas y
sobreviva a reinicios del servidor.

| Campo      | Tipo       | Descripción                                     |
| :--------- | :--------- | :---------------------------------------------- |
| `id`       | INTEGER PK | Identificador único del elemento en cola        |
| `media_id` | INTEGER FK | Referencia a `media_files.id ON DELETE CASCADE` |
| `position` | INTEGER    | Orden en la cola                                |
| `source`   | TEXT       | `'playlist'`, `'manual'` o `'ad_manual'`        |
| `added_at` | TEXT       | Marca ISO-8601 UTC de inserción                 |

### `player_state` (Estado Persistido del Motor — fila única `id = 1`)

| Campo                   | Tipo       | Descripción                                                   |
| :---------------------- | :--------- | :------------------------------------------------------------ |
| `id`                    | INTEGER PK | Restringido a `id = 1` (`CHECK (id = 1)`)                     |
| `active_playlist_id`    | INTEGER FK | Referencia a `playlists.id ON DELETE SET NULL` (nullable)     |
| `current_queue_item_id` | INTEGER    | ID del elemento actual en `playback_queue` (nullable)         |
| `current_media_id`      | INTEGER FK | Referencia a `media_files.id ON DELETE SET NULL` (nullable)   |
| `current_is_ad`         | BOOLEAN    | Indica si el ítem en reproducción es un anuncio               |
| `base_volume`           | REAL       | Volumen base (`0.0`–`1.0`) a restaurar tras cada anuncio      |
| `videos_since_last_ad`  | INTEGER    | Contador para `every_n` y `ads_cooldown_videos`               |
| `last_ad_at`            | TEXT       | Marca ISO-8601 UTC de la última pausa publicitaria (nullable) |
| `shuffle_bag_json`      | TEXT       | Estado JSON de la bolsa barajada ponderada de anuncios        |
| `updated_at`            | TEXT       | Marca ISO-8601 UTC de última actualización                    |

### `conversion_jobs` (Historial y cola del conversor `raw/` → `cast/`)

| Campo         | Tipo       | Descripción                                                   |
| :------------ | :--------- | :------------------------------------------------------------ |
| `id`          | INTEGER PK | Identificador del trabajo                                     |
| `media_id`    | INTEGER FK | Referencia a `media_files.id ON DELETE SET NULL` (nullable)   |
| `source_path` | TEXT       | Ruta del archivo original en su carpeta `raw/`                |
| `target_path` | TEXT       | Ruta de destino generada en su carpeta `cast/`                |
| `action`      | TEXT       | `'move'`, `'remux'` o `'convert'`                             |
| `status`      | TEXT       | `'queued'`, `'running'`, `'done'`, `'failed'` o `'cancelled'` |
| `progress`    | INTEGER    | Porcentaje ($0$ a $100$)                                      |
| `speed`       | TEXT       | Velocidad reportada por FFmpeg (ej. `2.4x`, nullable)         |
| `eta_sec`     | INTEGER    | Tiempo estimado restante en segundos (nullable)               |
| `error_msg`   | TEXT       | Detalle en caso de error o cancelación                        |
| `created_at`  | TEXT       | Marca ISO-8601 UTC de creación                                |
| `started_at`  | TEXT       | Marca ISO-8601 UTC de inicio (nullable)                       |
| `finished_at` | TEXT       | Marca ISO-8601 UTC de finalización (nullable)                 |

### `settings` (Configuración clave-valor)

Almacena todas las preferencias en caliente:

- **Red y Chromecast:** `chromecast_name`, `chromecast_ip`,
  `server_advertise_host` (vacío = autodetección UDP), `server_port` (`8000`).
- **Carpetas de Vídeos:** `videos_raw_folder`, `videos_cast_folder`,
  `videos_backup_folder`.
- **Carpetas de Anuncios:** `ads_raw_folder`, `ads_cast_folder`,
  `ads_backup_folder`.
- **Miniaturas:** `thumbnails_folder` (`./media/.thumbs`).
- **Post-procesado:** `raw_post_action` (`move_to_backup` | `delete`).
- **Motor de anuncios:** `ads_enabled`, `ads_mode` (`every_n` | `interval_min` |
  `probability` | `manual_only`), `ads_every_n`, `ads_count_per_break`,
  `ads_interval_min`, `ads_probability`, `ads_cooldown_min`,
  `ads_cooldown_videos`, `ads_shuffle_bag`, `ads_schedule_enabled`,
  `ads_schedule_start` (ej. `18:00`), `ads_schedule_end` (ej. `02:30`),
  `ads_skip_short_videos_enabled`, `ads_short_video_max_sec` (ej. `120`),
  `ads_volume_adjust_enabled`, `ads_volume_delta_pct` (ej. `-12`).
- **Conversor FFmpeg:** `converter_max_height` (`1080` | `720`), `converter_crf`
  (ej. `23`), `converter_audio_bitrate` (ej. `192k`), `converter_threads` (`0` =
  auto o número fijo), `converter_auto_process`.
- **Interfaz:** `default_ui_mode` (`4_3_touch` | `16_9_mouse`), `osk_auto_open`.

---

## 8. Estructura de Archivos del Proyecto

```text
barcast/
├── app/
│   ├── main.py                  # FastAPI: lifespan (crash recovery), routers, /stream (GET/HEAD Range), /thumbs y QR
│   ├── routes_desktop.py        # Rutas y SSE (/events?view=...) exclusivas de escritorio/terminal
│   ├── routes_mobile.py         # Rutas (/m/*) y SSE (/m/events?view=...) exclusivas de móvil
│   ├── database.py              # SQLite3 (WAL, FK, busy_timeout), migraciones y repositorios
│   ├── mp4_inspect.py           # Inspector binario de átomos MP4 (faststart) y generación de miniaturas JPG
│   ├── scanner.py               # Escaneo con caché (size/mtime) de vídeos y anuncios (raw/ y cast/) + ffprobe
│   ├── chromecast.py            # Wrapper pychromecast en hilo dedicado + listeners + autodetección IP LAN
│   ├── player.py                # Máquina de estados persistente (solo cast/), cola y AdInjector avanzado
│   ├── converter.py             # Cola FFmpeg raw/ -> cast/ (escritura atómica, progreso, cancelación, backup)
│   ├── events.py                # Bus de eventos SSE multi-canal y por vista (patch_signals / patch_elements)
│   ├── ui/                      # Vistas en Python puro con htpy separadas por experiencia
│   │   ├── desktop/             # Experiencia Ordenador / Terminal de barra (4:3 táctil y 16:9 ratón)
│   │   │   ├── layout.py        # Shell HTML, cookie barcast_ui_mode, navegación 5 pestañas, Datastar local
│   │   │   ├── osk.py           # Componente de teclado en pantalla (QWERTY Español + numérico)
│   │   │   ├── player_bar.py    # Panel principal: reproducción en vivo, cola y QR móvil
│   │   │   ├── playlists.py     # Gestión y activación de listas de reproducción
│   │   │   ├── library.py       # Catálogo de emisión (cast/) y bandejas de entrada (raw/)
│   │   │   ├── converter_ui.py  # Panel del conversor y barras de progreso en vivo
│   │   │   └── settings_ui.py   # Ajustes, descubrimiento Chromecast, anuncios, rutas y FFmpeg
│   │   └── mobile/              # Experiencia Móvil independiente (/m)
│   │       ├── layout.py        # Shell móvil: Bottom Tab Bar (4 pestañas) + icono Ajustes en cabecera
│   │       ├── player_view.py   # Mando en vivo, volumen Chromecast, saltar y cola editable
│   │       ├── playlists_view.py# Cambio, creación y edición de playlists
│   │       ├── ads_view.py      # Interruptor maestro, modos, reglas avanzadas y pool activo
│   │       ├── converter_view.py# Conversor FFmpeg móvil, subida streaming (Vídeo/Anuncio) y progreso
│   │       └── settings_view.py # Dispositivo Chromecast, red/IP, sincronización y enlace a escritorio
│   └── static/
│       ├── datastar.js          # Bundle local de Datastar (funcionamiento 100 % offline)
│       ├── desktop.css          # Estilos en tema oscuro con layouts 4:3 táctil y 16:9 ratón
│       ├── mobile.css           # Estilos dedicados mobile-first para manejo con una mano
│       └── osk.js               # Lógica del teclado virtual (pointerdown sin pérdida de foco)
├── media/
│   ├── .thumbs/                 # Miniaturas JPG generadas automáticamente con ffmpeg
│   ├── videos/                  # Carpeta exclusiva de vídeos musicales / generales
│   │   ├── raw/                 # Bandeja de entrada en bruto (no se castea)
│   │   ├── cast/                # Vídeos optimizados listos para Chromecast
│   │   └── backup/              # Respaldo opcional de originales procesados
│   └── anuncios/                # Carpeta exclusiva de vídeos de anuncios
│       ├── raw/                 # Bandeja de entrada de anuncios en bruto (no entran en rotación)
│       ├── cast/                # Anuncios optimizados listos para emitir
│       └── backup/              # Respaldo opcional de anuncios originales procesados
├── tests/                       # Pruebas unitarias y de integración (pytest)
├── design/                      # Documentación de arquitectura y bocetos UI (pc/ y movil/)
├── barcast.db                   # Base de datos SQLite (WAL)
├── justfile                     # Recetas estándar: check, typecheck, lint, fmt, test, run
├── pyproject.toml               # Configuración de uv, ruff, ty y pytest
└── uv.lock                      # Lockfile reproducible de dependencias
```

---

## 9. Plan de Implementación por Fases

Para construir la aplicación de forma ordenada, verificable y lista para probar
rápido en la red local:

1. **Fase 1 (Base, Escáner con Caché, Miniaturas y Layout Adaptativo):** Esquema
   SQLite3 (`WAL`, `FK`, `playback_queue`, `player_state`), `mp4_inspect.py`
   (detector binario `faststart` + miniaturas JPG), escáner independiente para
   `videos/` y `anuncios/` (`raw/` y `cast/`) con caché
   `(file_size, file_mtime)`, layout de escritorio en `htpy` + `datastar.js`
   local con cookie `barcast_ui_mode` (4:3 táctil / 16:9 ratón), navegación de 5
   pestañas y OSK (`pointerdown` sin pérdida de foco). Tests unitarios del
   inspector MP4 y escáner.
2. **Fase 2 (Chromecast con `pychromecast`, Streaming y Bus SSE):** Endpoint
   `/stream/{video_id}` (`GET`/`HEAD` con HTTP Range restringido a `cast/`),
   `/thumbs/{media_id}`, autodetección UDP de IP LAN + override manual, wrapper
   `pychromecast` en hilo dedicado serializado con listeners reactivos, código
   QR SVG (`segno`) y bus de eventos SSE segmentado por vista (`patch_signals` /
   `patch_elements`).
3. **Fase 3 (Cola Persistida, Máquina de Estados y Motor de Anuncios):** CRUD de
   playlists, `playback_queue` y `player_state` persistidos, _Player Loop_ con
   máquina de estados y seguimiento de `media_session_id`, recuperación tras
   caída en `lifespan`, e inyector de anuncios con 4 modos excluyentes,
   prioridad ponderada, bolsa barajada, cooldown, horario comercial con cruce de
   medianoche, umbral de vídeos cortos y ajuste/restauración de volumen. Tests
   unitarios de la máquina de estados y de todas las reglas de anuncios.
4. **Fase 4 (Interfaz Móvil Independiente `/m`):** Rutas y vistas dedicadas en
   `app/ui/mobile/` con Bottom Tab Bar (`Mando`, `Listas`, `Anuncios`,
   `Conversor`) e icono de `Ajustes` (`/m/settings`) en cabecera, sincronizadas
   en tiempo real con escritorio.
5. **Fase 5 (Conversor `raw/` → `cast/`, Subidas Streaming y Servicio):** Cola
   asíncrona FFmpeg (mover directo, _remux_ o recodificación con escritura
   atómica, deduplicación en colisión, `UPDATE` en `media_files`, progreso y
   cancelación), subidas `multipart/form-data` en streaming hasta 1 GB con
   selector obligatorio Vídeo/Anuncio, validación completa con `just check`
   (lint, typecheck y pytest) y guía/unit `systemd` para ejecución continua como
   servicio.
