# Receptor Chromecast Propio de BarCast (Custom Web Receiver)

Esta guía explica cómo registrar un **Custom Web Receiver** privado en Google
Cast para eliminar **todos** los artefactos visuales del receptor por defecto
(`CC1AD845`): barra de texto vacía, tiempo de reproducción, barra de volumen y
logotipos/spinners de Cast.

El receptor (`GET /receiver`) se sirve directamente desde tu servidor BarCast
sobre HTTP local y se comunica con el backend mediante:

- `urn:x-cast:com.google.cast.media` (cola nativa `QUEUE_LOAD`, `QUEUE_INSERT`,
  `QUEUE_REMOVE` con `preloadTime`).
- `urn:x-cast:com.barcast.control` (control de volumen/silencio por software
  sobre `<video>`, sin invocar el HUD de volumen del sistema del Chromecast).

---

## 1. Cuenta en Google Cast SDK Developer Console

1. Accede a la
   [Google Cast SDK Developer Console](https://cast.google.com/publish/).
2. Registra tu cuenta de desarrollador (**pago único de 5 USD**).

## 2. Registrar el Chromecast como dispositivo de prueba

Al mantener la aplicación en modo **Unpublished** (privado, sin revisión de
Google), solo los dispositivos registrados pueden cargarla y además se permite
usar una URL local `http://` sin certificados HTTPS.

1. Obtén el **número de serie** de tu Chromecast:
   - En la etiqueta física del dispositivo o en la app **Google Home**
     (Configuración del dispositivo → Información del dispositivo → Número de
     serie).
2. En la consola de Google Cast, ve a **Cast Receiver Devices** → **Add New
   Device**.
3. Introduce el número de serie y una descripción (p. ej. `TV Bar`).
4. **Reinicia el Chromecast** (desenchufa y vuelve a conectar).
5. Espera unos 15 minutos hasta que el estado cambie a **Ready for Testing**.

## 3. Fijar la IP local del servidor BarCast

Como la URL del receptor se guarda en la consola de Google Cast, asigna una
**reserva DHCP (IP fija)** al ordenador o Raspberry Pi que ejecuta BarCast en tu
router (por ejemplo `192.168.1.50`).

## 4. Dar de alta el Custom Web Receiver

1. En la consola de Google Cast, ve a **Applications** → **Add New
   Application**.
2. Selecciona **Custom Receiver**.
3. Completa los datos básicos:
   - **Name:** `BarCast`
   - **Receiver Application URL:** `http://<IP_FIJA>:8000/receiver` (puedes
     copiar la URL exacta desde **Ajustes** en BarCast).
4. Guarda los cambios **sin publicar** la aplicación (déjala en estado
   _Unpublished_).
5. Copia el **Application ID** generado (8 caracteres hexadecimales, por ejemplo
   `A1B2C3D4`).

## 5. Configurar BarCast

1. Abre **Ajustes** en BarCast (`/` o `/m/settings`).
2. En **Red local e IP anunciada** (o **Receptor Cast** en móvil), pega el
   `Application ID` en **Application ID receptor personalizado**.
   - Si dejas el campo vacío, BarCast vuelve automáticamente al receptor por
     defecto `CC1AD845`.
3. Pulsa **Guardar red** (o **Guardar receptor** en móvil). Se aplica en
   caliente.
4. **Consejo de volumen:** ajusta una única vez el volumen físico de la TV o
   Chromecast a un nivel cómodo máximo y a partir de ahí controla todo (slider,
   silenciar y atenuación de anuncios) desde BarCast: no volverá a aparecer la
   barra de volumen en la TV.

## 6. Depuración remota (opcional)

Cuando el Chromecast está ejecutando tu receptor registrado en modo prueba,
puedes abrir **Chrome DevTools** remoto desde un PC en la misma red:

1. Abre `http://<IP_CHROMECAST>:9222` en Chrome.
2. Inspecciona la página `receiver.html` para ver la consola JS, red y estado
   del elemento `<video id="barcast-video">`.
