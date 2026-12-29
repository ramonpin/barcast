# Plan de Implementación: Revisión UI/UX para Escala (~300 Vídeos y ~20 Anuncios)

## Objetivo y Contexto

La UI/UX actual de **BarCast** funciona bien con unos pocos vídeos de prueba,
pero presenta cuellos de botella severos de usabilidad y rendimiento al escalar
a **~300 vídeos en emisión y ~20 anuncios**:

1. **Catálogos sin búsqueda ni paginación:** el Panel principal (`/`), el Mando
   móvil (`/m`) y Biblioteca (`/library`) renderizan los ~320 registros de golpe
   en el DOM.
2. **Editor de Playlists bloqueante:** `/playlists/{id}` y `/m/playlists/{id}`
   usan un `<select>` nativo con 300 opciones y recargan la página entera en
   cada inserción, reordenación o borrado.
3. **Cola activa y tormenta SSE:** `PlayerEngine._heartbeat_tick()` llama cada 1
   segundo a `broadcast_player_state()`, re-renderizando y enviando todo
   `#queue-panel` y `#mobile-queue-panel` (hasta ~400 filas con una playlist de
   300 vídeos + anuncios proyectados), reseteando scroll/desplegables y sin
   botón rápido «Siguiente».
4. **Acceso a ~20 anuncios limitado:** el Panel (`/`) recorta a `active_ads[:4]`
   y `/m` solo ofrece inyección aleatoria; `/ads` y `/m/ads` no tienen búsqueda,
   filtros ni acciones masivas y muestran todas las reglas avanzadas expandidas
   encima del pool.
5. **Conversor enterrado y sin feedback global:** en `/library` el Conversor
   FFmpeg queda debajo de las 300 filas, y acciones disparadas fuera del Panel
   (`+ Cola` en `/library`, `Inyectar` en `/ads`, `Reproducir en Sala` en
   `/playlists`) no muestran confirmación visual.

Este plan resuelve los 5 bloques en **escritorio (`4:3` táctil y `16:9` ratón)**
y **móvil (`/m`)**, manteniendo el funcionamiento **100 % offline**, la
navegación de 5 pestañas en escritorio y 4 pestañas fijas inferiores en móvil,
la invariante de bloqueo de archivos `raw/` y el límite de complejidad cognitiva
(`complexipy <= 15`).

```mermaid
flowchart LR
    DB["SQLite3 (WAL) + list_media_page / bulk ops"] --> CAT["app/ui/catalog.py (Paginación, A-Z, Ordenación, Toast)"]
    DB --> QUEUE["Cola en ventana (En curso + 25 + ⤒ Siguiente)"]
    CAT --> DESK["Escritorio (/, /playlists/{id}, /library, /ads)"]
    CAT --> MOB["Móvil (/m, /m/playlists/{id}, /m/ads)"]
    QUEUE --> DESK
    QUEUE --> MOB
    HB["Heartbeat 1s"] -->|"Solo patch_signals JSON"| BUS["EventBus SSE"]
    EV["Cambios discretos"] -->|"patch_elements acotado"| BUS
```

---

## Decisiones de Diseño Aprobadas

> [!IMPORTANT] Todas las decisiones siguientes reflejan los criterios
> confirmados antes de la implementación:
>
> - **Navegación de ~300 vídeos:** Paginación (25/pág en escritorio, 20/pág en
  > móvil) + búsqueda live con debounce (200 ms) + barra rápida **A–Z**
  > (`Todas`, `#`, `A`..`Z` con letras vacías atenuadas) + ordenación (`A → Z`,
  > `Z → A`, `Recientes`, `Más largos`, `Más cortos`).
> - **Cola activa grande (100–300 vídeos):** Ventana por defecto **"En curso +
  > próximos 25"**, historial **Ya reproducidos** plegable (`<details>`),
  > expansión bajo demanda del resto (`+50` / `Ver todos`) y acción rápida
  > **«Siguiente» (`⤒`)** para subir cualquier ítem justo tras el vídeo actual.
> - **Editor de Playlists (escritorio y móvil):** Sustitución del `<select>` por
  > un catálogo buscable y paginado con `+ Añadir` instantáneo vía Datastar SSE
  > (sin recarga), badge `En lista`, filtro `Ocultar ya en lista` y acciones
  > masivas (`+ Añadir filtrados` y `+ Añadir todos`). Reordenación (`⤒`, `↑`,
  > `↓`) y borrado (`✕`) también sin recargar.
> - **Selector rápido de ~20 anuncios:** Modal/drawer rápido accesible desde
  > Panel (`/`) y Mando móvil (`/m`) para buscar e inyectar cualquiera de los
  > ~20 anuncios en 1 toque.
> - **Notificaciones toast globales:** Contenedor `#barcast-toast` (escritorio)
  > y `#mobile-toast` (móvil) en ambos shells para confirmar acciones ejecutadas
  > desde cualquier pestaña.
> - **Reorganización de `/library`:** Progreso de conversión activo fijado
  > arriba + sub-pestañas (`Catálogo`, `Conversor (N)`, `Subir`) con `data-show`
  > para que Conversor y Subida nunca queden bajo 300 filas.
> - **Gestor de ~20 anuncios (`/ads` y `/m/ads`):** Búsqueda, filtros (`Todos`,
  > `Activos`, `Inactivos`, `Alta`, `Media`, `Baja`), acciones masivas
  > (`Activar todos` / `Desactivar todos`), peso/cuota relativa en bolsa
  > barajada y **Reglas avanzadas** plegables.

---

## Cambios Propuestos

### 1. Capa de Datos, Motor de Reproducción, SSE y Caché

#### [MODIFY] [database.py](file:///dev/shm/barcast/app/database.py)

- Añadir índice compuesto en `SCHEMA_SQL`:

  ```sql
  CREATE INDEX IF NOT EXISTS idx_media_stage_type_title
      ON media_files (stage, media_type, title COLLATE NOCASE);
  ```

- Definir dataclass inmutable `MediaPage`:

  ```python
  @dataclass(slots=True, frozen=True)
  class MediaPage:
      items: list[MediaFile]
      total: int
      page: int
      page_size: int
      total_pages: int
      available_letters: tuple[str, ...]
  ```

- Definir mapa whitelisted `MEDIA_SORT_SQL` (`title_asc`, `title_desc`,
  `newest`, `duration_desc`, `duration_asc`) y helpers privados pequeños
  (`_build_media_where`, `_letter_clause`, `_extract_available_letters`) para
  mantener `complexipy <= 15`.
- Añadir métodos en `Database`:
  - `list_media_page(*, stage=None, media_type=None, format_status=None, active=None, ad_priority=None, search=None, letter=None, exclude_ids=None, sort="title_asc", page=1, page_size=25) -> MediaPage`:
    consulta paginada con `COUNT(*)`, `LIMIT/OFFSET` y cálculo de
    `available_letters` sobre el ámbito filtrado sin letra (contemplando vocales
    acentuadas `Á/É/Í/Ó/Ú` y `Ñ` agrupadas en su letra base y `#` para
    números/símbolos).
  - `list_media_ids(...) -> list[int]`: devuelve los IDs que cumplen el mismo
    filtro y ordenación (usado por `+ Añadir filtrados` y `+ Añadir todos` en
    playlists).
  - `get_playlist_media_ids(playlist_id: int) -> set[int]`: IDs ya presentes en
    la playlist.
  - `add_playlist_items_bulk(playlist_id: int, media_ids: list[int], *, skip_duplicates: bool = True) -> int`:
    inserta en bloque dentro de una sola transacción SQLite y actualiza
    `playlists.updated_at`.
  - `clear_playlist_items(playlist_id: int) -> int`: vacía los ítems de una
    playlist.
  - `move_playlist_item_to_top(playlist_id: int, item_id: int) -> bool`: mueve
    un ítem a la posición `0`.
  - `move_queue_item_after(item_id: int, after_item_id: int | None) -> bool`:
    mueve un elemento existente de `playback_queue` justo a la posición
    posterior a `after_item_id` (o a `0` si es `None`) renumerando posiciones.
  - `set_all_cast_ads_active(active: bool) -> int`: activa o desactiva todos los
    anuncios en `stage = 'cast' AND media_type = 'ad'`.

#### [MODIFY] [player.py](file:///dev/shm/barcast/app/player.py)

- Añadir parámetro opcional
  `on_heartbeat_signals: Callable[[], None] | None = None` a
  `PlayerEngine.__init__` (con fallback a `self._on_state_change` para
  compatibilidad total con tests existentes).
- En `_heartbeat_tick`: invocar `self._notify_signals()` en lugar de
  `self._notify_ui()`, evitando re-renderizar el HTML de la cola cada segundo.
- Añadir método `move_queue_item_next(self, item_id: int) -> bool`:
  - Comprueba `state = self.db.get_player_state()`; si
    `item_id == state.current_queue_item_id`, devuelve `False`.
  - Ejecuta
    `self.db.move_queue_item_after(item_id, state.current_queue_item_id)`.
  - Llama a `self.request_preload_sync()` y `self._notify_ui()`.

#### [MODIFY] [main.py](file:///dev/shm/barcast/app/main.py)

- Conectar `on_heartbeat_signals=lambda: broadcast_player_signals(application)`
  al instanciar `PlayerEngine`.
- En `serve_thumbnail`: añadir cabecera HTTP
  `Cache-Control: public, max-age=3600` al `FileResponse` para evitar
  revalidaciones repetidas de cientos de miniaturas.

#### [MODIFY] [broadcast.py](file:///dev/shm/barcast/app/broadcast.py)

- Añadir `broadcast_player_signals(application: FastAPI) -> None`: publica
  **únicamente** `patch_signals` a `desktop:panel` y `mobile:player`.
- Mantener `broadcast_player_state(application)` solo para eventos discretos,
  renderizando la cola con ventana por defecto (`limit=25`), nunca 300–400
  filas.
- Actualizar `broadcast_converter_state(application)` para enviar la página 1
  acotada (`list_media_page(page=1, page_size=25)`) en lugar de
  `db.list_media()` sin límite.

---

### 2. Módulo Compartido de Catálogo, A–Z, Paginación y Toast

#### [NEW] [catalog.py](file:///dev/shm/barcast/app/ui/catalog.py)

Módulo reutilizable de helpers puros de presentación y parseo (baja complejidad
cognitiva):

- Constantes:
  - `DESKTOP_PAGE_SIZE = 25`
  - `MOBILE_PAGE_SIZE = 20`
  - `QUEUE_DEFAULT_WINDOW = 25`
  - `AZ_LETTERS = ("#", "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M", "N", "Ñ", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z")`
  - `SORT_OPTIONS` (`title_asc`, `title_desc`, `newest`, `duration_desc`,
    `duration_asc`)
- `CatalogQuery` dataclass + `extract_catalog_query(request, signals, ...)` para
  extraer `search`, `filter`, `letter`, `sort`, `page` y `hide_added` desde
  señales Datastar o query params (con saneamiento seguro).
- `render_az_bar(*, active_letter, available_letters, letter_signal, page_signal, endpoint, mobile=False) -> h.Element`:
  - Chip `Todas` + botones `#` y `A..Z`.
  - Letras sin resultados en `available_letters` se renderizan con clase
    `is-empty` (atenuadas) y `disabled=True` (salvo si está activa).
  - Al pulsar una letra:
    `$letterSignal = 'L'; $pageSignal = 1; @get('endpoint')`.
- `render_pagination_bar(*, page, total_pages, total, page_size, page_signal, endpoint, mobile=False) -> h.Element`:
  - Muestra `Mostrando X–Y de Z` + botones `← Anterior`, `Pág. P / T`,
    `Siguiente →` con targets táctiles ≥ 44–48 px.
- `render_toast(message: str, *, kind: str = "success", mobile: bool = False) -> h.Element`:
  - Parchea `#barcast-toast` (escritorio) o `#mobile-toast` (móvil) con un
    elemento hijo con `id` único/secuencial para reiniciar la animación CSS de
    entrada y auto-ocultado (`3.8s`), más botón `✕` de cierre manual.
- `slice_queue_window(queue, current_item_id, limit=25) -> QueueWindow`:
  - Devuelve `played`, `visible` (actual + hasta `limit` siguientes),
    `remaining_count`, `remaining_duration_sec` y `total_duration_sec`.

---

### 3. Shells Globales (Contenedor Toast)

#### [MODIFY] [layout.py](file:///dev/shm/barcast/app/ui/desktop/layout.py)

- Añadir contenedor vacío
  `h.div(id="barcast-toast", class_="toast-host", aria_live="polite")` dentro de
  `<body>` (antes de `render_osk()`).

#### [MODIFY] [layout.py](file:///dev/shm/barcast/app/ui/mobile/layout.py)

- Añadir contenedor vacío
  `h.div(id="mobile-toast", class_="m-toast-host", aria_live="polite")` encima
  de la `bottom-tab-bar`.

---

### 4. Cola Activa Escalable, Panel Principal (`/`) y Mando Móvil (`/m`)

#### [MODIFY] [player_bar.py](file:///dev/shm/barcast/app/ui/desktop/player_bar.py)

- **`render_queue_panel(queue, state, settings, active_ads_count, *, window_limit=25, show_played=False)`**:
  - Usa `slice_queue_window(...)` para mostrar **En curso + próximos
    `window_limit`**.
  - Cabecera con contador total + duración restante
    (`Cola activa · 248 vídeos · 14h 22m restantes`).
  - Si hay `played`: bloque `<details class="queue-fold">` con resumen
    `Ya reproducidos (K)` (plegado por defecto, renderiza filas compactas con
    botón `▶`).
  - Cada ítem futuro que no sea el inmediatamente siguiente añade botón **`⤒`**
    (`title="Reproducir siguiente"`, `@post('/queue/{item.id}/move-next')`).
  - Si `remaining_count > 0`: barra inferior con botón
    **`Ver +50 en cola (+M restantes)`**
    (`@get('/queue/panel?limit={window_limit + 50}')`) y **`Mostrar todos`**.
- **Acceso rápido a emisión (`#panel-quick-cast-list`)**:
  - Señales iniciales en `/` ampliadas con `panelSearch`, `panelFilter`
    (`"videos"` | `"ads"` | `"all"`), `panelLetter`, `panelSort`, `panelPage`,
    `adPickerOpen`, `adPickerSearch`, `adPickerOnlyActive`.
  - Toolbar **fuera** de `#panel-quick-cast-list` (nunca pierde foco ni cierra
    OSK): input `id="panel-cast-search"` (`data-osk="text"`,
    `data-on:input__debounce.200ms`), botón limpiar `✕`, botón OSK `⌨`, chips
    (`Vídeos`, `Anuncios`, `Todos`) y selector de ordenación.
  - Barra A–Z compacta + lista paginada `25/pág` dentro de
    `#panel-quick-cast-list` (`render_panel_catalog(...)`).
  - En filas de anuncios, botón `★ Inyectar` junto a `+ Cola` / `Ahora`.
- **Modal rápido de ~20 anuncios (`#ad-picker-modal`)**:
  - Sustituye los 4 botones arbitrarios `active_ads[:4]` por un botón
    **`Elegir anuncio (N)`** en `#now-playing-card` y en el acceso rápido
    (`data-on:click="$adPickerOpen = true"`).
  - Modal con buscador (`id="ad-picker-search"`, `data-osk="text"`), toggle
    `Solo activos` y contenedor `#ad-picker-list` con todos los anuncios
    (miniatura, duración, prioridad, estado y botón `★ Inyectar`).

#### [MODIFY] [player_view.py](file:///dev/shm/barcast/app/ui/mobile/player_view.py)

- Mantener **Reproduciendo ahora** y **Volumen** en la parte superior.
- Sustituye el botón único de anuncio por una fila de 2 acciones:
  - `★ Anuncio aleatorio` (`@post('/m/player/inject-ad')`)
  - `Elegir anuncio (N)` (`data-on:click="$mAdPickerOpen = true"`) que abre el
    modal/sheet `#mobile-ad-picker` con buscador + lista completa de los ~20
    anuncios.
- Añadir selector de 2 pestañas internas mediante señal `$mPanelTab` (`"queue"`
  | `"catalog"`):
  - **Pestaña `Cola (N)`:** `#mobile-queue-panel` con ventana **En curso +
    próximos 25**, `<details>` para `Ya reproducidos`, botón `⤒`
    (`@post('/m/queue/{item.id}/move-next')`), y botón `+50 restantes`.
  - **Pestaña `Catálogo (300)`:** buscador live + tira A–Z deslizable
    horizontalmente + ordenación + `#mobile-player-catalog` paginado (`20/pág`
    vía `GET /m/player/catalog`), evitando cargar 300 filas al abrir `/m`.

---

### 5. Editor de Playlists Sin Recargas (Escritorio y Móvil)

#### [MODIFY] [playlists.py](file:///dev/shm/barcast/app/ui/desktop/playlists.py)

- `render_playlist_editor_page` pasa a devolver `(signals_json, content)` con
  señales: `plSearch`, `plLetter`, `plSort`, `plPage`, `plHideAdded`,
  `plItemsSearch`, `plItemsPage`.
- **Columna izquierda — Configuración (compacta/plegable) + Catálogo de vídeos
  (`videos/cast/`)**:
  - Elimina el `<select>` de 300 opciones.
  - Toolbar con buscador (`data-osk="text"`), limpiar `✕`, ordenación, checkbox
    `Ocultar ya en lista` y barra A–Z.
  - Barra de acciones masivas:
    - **`+ Añadir filtrados (K)`** (`@post('/playlists/{id}/items/bulk-add')`,
      añade todos los vídeos del filtro/búsqueda actual sin duplicados).
    - **`+ Añadir todos (N)`**
      (`@post('/playlists/{id}/items/bulk-add?scope=all')`).
  - Contenedor `#playlist-catalog-panel` paginado (`25/pág` vía
    `GET /playlists/{id}/catalog`) con filas que muestran miniatura, título,
    duración, badge `En lista` (si `v.id in playlist_media_ids`) y botón
    **`+ Añadir`** (`@post('/playlists/{id}/items/add/{v.id}')`) sin recarga.
- **Columna derecha — Vídeos en esta playlist (`#playlist-items-panel`)**:
  - Cabecera con contador + duración total + botón **`Vaciar lista`**
    (`@post('/playlists/{id}/items/clear')`).
  - Buscador interno (`id="pl-items-search"`) y paginación (`25/pág` vía
    `GET /playlists/{id}/items-list`).
  - Controles por ítem vía Datastar sin recarga: **`⤒`** (al principio),
    **`↑`**, **`↓`**, **`✕`**.

#### [MODIFY] [playlists_view.py](file:///dev/shm/barcast/app/ui/mobile/playlists_view.py)

- `render_mobile_playlist_editor_page` devuelve `(signals_json, content)` con 3
  pestañas internas (`$mPlTab`: `"items"` | `"add"` | `"options"`):
  - **`En lista (N)`:** búsqueda + paginación `20/pág` + controles instantáneos
    SSE (`⤒`, `↑`, `↓`, `✕`) + `Vaciar lista`.
  - **`Añadir vídeos (300)`:** búsqueda + tira A–Z + ordenación +
    `Ocultar ya en lista` + acciones masivas (`+ Añadir filtrados` /
    `+ Añadir todos`) + paginación `20/pág` con badge `En lista` y `+ Añadir`
    sin recarga.
  - **`Opciones`:** nombre, `shuffle`, `loop`, guardar y eliminar playlist.

---

### 6. Reorganización de Biblioteca y Conversor (`/library`)

#### [MODIFY] [library.py](file:///dev/shm/barcast/app/ui/desktop/library.py)

- Señales iniciales ampliadas con `search`, `filter`, `letter`, `sort`, `page`,
  `libTab` (`"catalog"` | `"converter"` | `"upload"`).
- Estructura superior clara:
  1. Tarjetas de estadísticas (`#library-stats`).
  2. **Barra de progreso activa fijada** (`#library-active-job-banner`) si hay
     conversión en curso (visible en cualquier sub-pestaña).
  3. **Selector de sub-pestañas** (`Catálogo (cast/ + raw/)`,
     `Conversor FFmpeg (N pendientes)`, `Subir archivo`) con `data-show` —
     mantiene todos los paneles en el DOM (preservando tests existentes) y
     elimina el scroll sobre 300 vídeos para llegar al conversor.
- En el explorador (`Catálogo`):
  - Toolbar fuera de `#library-list-container`: buscador + botón limpiar `✕` +
    OSK `⌨` + chips de filtro + selector de ordenación.
  - Barra rápida **A–Z** (`#library-az-container` actualizado junto con la
    lista).
  - Contenedor `#library-list-container` paginado (`25/pág`, contador
    `Mostrando X–Y de Z`) y filas más limpias (sin texto redundante
    `"Miniatura JPG"`, mejor aprovechamiento horizontal en 4:3).
  - Al terminar un trabajo en `converter_ui.py` / `broadcast_converter_state`,
    actualizar stats, conversor y lista paginada sin desbordar el DOM.

---

### 7. Gestor de ~20 Anuncios (`/ads` y `/m/ads`)

#### [MODIFY] [settings_ui.py](file:///dev/shm/barcast/app/ui/desktop/settings_ui.py)

- `render_ads_page` pasa a devolver `(signals_json, content)` con señales:
  `adMode`, `adSearch`, `adStatusFilter` (`"all"` | `"active"` | `"inactive"`),
  `adPriorityFilter` (`"0"` | `"1"` | `"2"` | `"3"`).
- **Pool de anuncios (`#ads-pool-container`)**:
  - Toolbar fuera del contenedor parcheable: buscador (`data-osk="text"`), chips
    de estado (`Todos`, `Activos`, `Inactivos`), chips de prioridad (`Todas`,
    `Alta`, `Media`, `Baja`) y botones masivos **`Activar todos`** /
    **`Desactivar todos`**.
  - Cabecera resumen: `X activos / Y totales · Peso total en bolsa: W`.
  - En cada anuncio activo, badge con su cuota ponderada aproximada (`~14%`),
    chips `Baja`/`Media`/`Alta`, botón `Activo`/`Inactivo` y `★ Inyectar` (con
    toast).
  - Contenedor con altura acotada y scroll independiente en modo `16:9`
    (`.ads-pool-list`).
- **Formulario de reglas del motor**:
  - Vincula los radio buttons de `ads_mode` a `$adMode` para mostrar solo los
    parámetros del modo elegido (`every_n` → `Cada N` + `K/pausa`;
    `interval_min` → `Intervalo`; `probability` → `Probabilidad`), manteniendo
    todos los inputs presentes en el formulario POST.
  - Agrupa `Cooldown`, `Bolsa barajada`, `Vídeos cortos`, `Ajuste de volumen` y
    `Horario comercial` dentro de `<details class="advanced-fold">` con resumen
    en vivo de qué reglas avanzadas están activas.

#### [MODIFY] [ads_view.py](file:///dev/shm/barcast/app/ui/mobile/ads_view.py)

- `render_mobile_ads_page` pasa a devolver `(signals_json, content)` con
  pestañas internas `$mAdsTab` (`"pool"` por defecto | `"rules"`), así en móvil
  el personal llega inmediatamente al pool de ~20 anuncios sin cruzar 18 campos
  de formulario.
- Pool móvil con buscador, chips (`Todos`, `Activos`, `Inactivos`),
  `Activar todos` / `Desactivar todos`, cuota ponderada `%`, prioridad,
  `ON`/`OFF` e inyección con toast.
- Pestaña `Reglas` con campos contextuales al modo elegido y sección `<details>`
  para reglas avanzadas.

---

### 8. Rutas HTTP / Datastar y Estilos CSS

#### [MODIFY] [routes_desktop.py](file:///dev/shm/barcast/app/routes_desktop.py)

Nuevos endpoints y actualizaciones (manteniendo compatibilidad retroactiva con
todos los endpoints y tests existentes):

- `GET /panel/catalog` — devuelve `SSE.patch_elements` de
  `#panel-quick-cast-list` (paginado 25/pág, búsqueda, filtro, A–Z, ordenación).
- `GET /panel/ads-picker` — filtra `#ad-picker-list` en el modal selector de
  anuncios.
- `GET /queue/panel` — devuelve `#queue-panel` con `limit` ampliado (`+50` o
  `all`) y flag `show_played`.
- `POST /queue/{item_id}/move-next` — mueve el ítem justo después del actual +
  toast `"Movido a siguiente"`.
- `GET /playlists/{playlist_id}/catalog` — catálogo paginado (25/pág) de
  `videos/cast/` para el editor.
- `GET /playlists/{playlist_id}/items-list` — ítems paginados (25/pág) de la
  playlist.
- `POST /playlists/{playlist_id}/items/add/{media_id}` — añade 1 vídeo sin
  recarga (parchea `#playlist-items-panel` + `#playlist-catalog-panel` + toast).
- `POST /playlists/{playlist_id}/items/bulk-add` — añade todos los filtrados o
  todos (`scope=all`) sin duplicados (parchea paneles + toast
  `"Añadidos N vídeos"`).
- `POST /playlists/{playlist_id}/items/{item_id}/move-top` — mueve ítem a
  posición 0 sin recarga.
- `POST /playlists/{playlist_id}/items/clear` — vacía la playlist sin recarga.
- `POST /playlists/{playlist_id}/items`, `.../move`, `.../remove` — si
  `request.headers.get("datastar-request") == "true"`, devuelve
  `DatastarResponse` parcial; si es form POST clásico, mantiene
  `303 RedirectResponse` (compatibilidad 100 % con tests existentes).
- `GET /ads/pool` — filtra `#ads-pool-container` por búsqueda, estado y
  prioridad.
- `POST /ads/bulk-toggle` (`active: int`) — activa/desactiva todos los anuncios
  en `cast/` + `broadcast_ads_state` + toast.
- Añadir `render_toast(...)` a respuestas SSE de `/queue/add/{media_id}`,
  `/player/play/{media_id}`, `/player/inject-ad`, `/playlists/{id}/activate`,
  `/ads/{id}/toggle` y `/ads/bulk-toggle`.
- `GET /library/list` y `POST /library/scan` — pasan a usar
  `db.list_media_page(..., page_size=25)` respetando `search`, `filter`,
  `letter`, `sort`, `page` (conservando fallback de query params).

#### [MODIFY] [routes_mobile.py](file:///dev/shm/barcast/app/routes_mobile.py)

Equivalentes móviles bajo `/m`:

- `GET /m/player/catalog` (`20/pág`), `GET /m/player/ads-picker`,
  `GET /m/queue/panel`, `POST /m/queue/{item_id}/move-next`.
- `GET /m/playlists/{playlist_id}/catalog` (`20/pág`),
  `GET /m/playlists/{playlist_id}/items-list` (`20/pág`),
  `POST /m/playlists/{playlist_id}/items/add/{media_id}`,
  `POST /m/playlists/{playlist_id}/items/bulk-add`,
  `POST /m/playlists/{playlist_id}/items/{item_id}/move-top`,
  `POST /m/playlists/{playlist_id}/items/clear`, más soporte dual Datastar/303
  en `items`, `move` y `remove`.
- `GET /m/ads/pool`, `POST /m/ads/bulk-toggle`.
- Toasts móviles (`#mobile-toast`) en acciones de cola, reproducción, inyección
  de anuncios, activación de playlist y edición masiva.

#### [MODIFY] [desktop.css](file:///dev/shm/barcast/app/static/desktop.css) y [mobile.css](file:///dev/shm/barcast/app/static/mobile.css)

- Estilos para:
  - Barra **A–Z** (`.az-bar`, `.az-btn`, `.az-btn.is-active`,
    `.az-btn.is-empty`; en móvil tira horizontal
    `overflow-x: auto; scroll-snap-type: x proximity` con botones `44x44px`; en
    4:3 táctil botones cómodos `min-height: 44px`).
  - Barra de **paginación** (`.pagination-bar`, `.pagination-info`,
    `.pagination-controls`).
  - **Sub-pestañas** internas (`.subtabs-bar`, `.subtab-btn.is-active`,
    `.subtab-count`) y pestañas segmentadas móviles (`.m-segmented`).
  - **Desplegables** `.queue-fold` y `.advanced-fold` (`<details>`/`<summary>`
    con indicador visual y targets táctiles ≥ 48 px).
  - **Modal selector de anuncios** (`.ad-modal`, `.ad-modal-list`,
    `.m-sheet-backdrop`, `.m-sheet` en móvil).
  - **Toasts globales** (`.toast-host`, `.toast-card` con
    `@keyframes toast-life` + soporte `prefers-reduced-motion: reduce`;
    `.m-toast-host` posicionado sobre la `bottom-tab-bar`).
  - Ajustes responsive de `.media-row` en `4:3` táctil y scroll contenido para
    `.ads-pool-list` en `16:9`.

---

## Riesgos, Invariantes y Guardrails

> [!WARNING] Restricciones críticas a vigilar durante la ejecución:
>
> - **Complejidad cognitiva (`complexipy <= 15`):** `just check` falla si
  > cualquier función en `app/` o `tests/` supera complejidad 15. Cada
  > renderizador y endpoint debe delegar en helpers pequeños y enfocados.
> - **Sin robo de foco ni cierre de OSK:** ningún `<input>` de búsqueda o filtro
  > puede residir dentro de un contenedor parcheado por `SSE.patch_elements`.
> - **Invariante `raw/`:** ningún archivo con `stage == 'raw'` puede mostrar
  > botones `+ Cola`, `Reproducir` ni aparecer en catálogos de Panel, Mando
  > móvil o Editor de Playlists.
> - **Compatibilidad de tests existentes:** preservar respuestas `303` en los
  > `POST` clásicos de playlists cuando no llevan `Datastar-Request: true`,
  > mantener las 5 pestañas de escritorio y 4 pestañas inferiores de móvil, y no
  > añadir `osk.js` a `/m`.

---

## Plan de Verificación

### 1. Tests Automatizados

Añadir un nuevo archivo de pruebas
[test_scale_ui.py](file:///dev/shm/barcast/tests/test_scale_ui.py) que siembre
**300 vídeos en `cast/` y 20 anuncios en `cast/`** (+ 5 archivos en `raw/`) y
verifique:

- Paginación (`25/pág` escritorio, `20/pág` móvil), filtro por letra A–Z
  (incluyendo letras con acentos y `#`), búsqueda y las 5 ordenaciones en
  `Database.list_media_page`, `/library/list`, `/panel/catalog` y
  `/m/player/catalog`.
- Que `GET /` y `GET /m` **no** renderizan los 300 vídeos en el HTML inicial
  (solo primera página ≤ 25/20 filas) y que una cola de 150 vídeos solo
  renderiza la ventana `En curso + 25` por defecto con `Ya reproducidos` y
  expansión `+50`.
- `POST /queue/{id}/move-next` y `POST /m/queue/{id}/move-next` colocan el vídeo
  exactamente tras el actual y respetan la posición si ya está reproduciéndose.
- Que `PlayerEngine._heartbeat_tick` solo dispara `on_heartbeat_signals`
  (señales ligeras) y **no** `broadcast_player_state` (HTML de cola).
- Editor de playlists en escritorio y móvil: búsqueda paginada, badge
  `En lista`, `+ Añadir` vía Datastar SSE sin recarga, `+ Añadir filtrados` (sin
  duplicados), `+ Añadir todos` (300 ítems), `move-top` y `clear`, manteniendo
  rechazo `403` para archivos `raw/`.
- Modal selector de anuncios (`/panel/ads-picker` y `/m/player/ads-picker`)
  mostrando los 20 anuncios, y `/ads` + `/m/ads` con filtros de estado/prioridad
  y `bulk-toggle`.
- Presencia de `Cache-Control` en `/thumbs/{id}` y emisión de eventos toast
  (`#barcast-toast` / `#mobile-toast`) en acciones SSE.

Ejecutar verificación completa del proyecto:

```bash
just check
```

(`uv run ruff check .`, `uv run ty check`,
`uv run complexipy --sort desc --failed app tests`, `uv run pytest`).

### 2. Verificación Manual Recomendada

1. Arrancar `just run` con una BD sembrada con ~300 vídeos y ~20 anuncios (en
   modo simulado `BARCAST_MOCK_CAST=1` o con Chromecast real).
2. Probar en **Escritorio `4:3` táctil** y **`16:9` ratón**:
   - En `/`: buscar un vídeo con OSK, saltar por la barra A–Z, abrir
     `Elegir anuncio (20)` e inyectar un anuncio concreto; activar una playlist
     de 300 vídeos y comprobar que la cola muestra el actual + próximos 25, que
     `⤒` sube un tema a siguiente, y que el despliegue de `Ya reproducidos` no
     se colapsa cada segundo.
   - En `/playlists/{id}`: crear una playlist usando búsqueda + `+ Añadir` sin
     recarga y `+ Añadir filtrados`; reordenar con `⤒`/`↑`/`↓` sin perder el
     scroll.
   - En `/library`: cambiar entre sub-pestañas `Catálogo`, `Conversor` y
     `Subir`; pulsar `+ Cola` y verificar el toast visual.
   - En `/ads`: filtrar los 20 anuncios por Activos/Inactivos/Prioridad, probar
     `Activar todos`/`Desactivar todos` y comprobar las reglas avanzadas
     plegables.
3. Probar en **Móvil (`/m`)**:
   - Alternar `Cola` / `Catálogo` en `/m`, navegar la tira A–Z horizontal con
     una mano, abrir el selector de los 20 anuncios y editar una playlist grande
     desde `/m/playlists/{id}`.
