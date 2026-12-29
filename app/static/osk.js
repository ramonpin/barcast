/* Teclado en pantalla (OSK) para BarCast - modo kiosco 4:3 táctil.
 * Usa `pointerdown` + preventDefault() para no robar el foco al <input> activo
 * y dispara el evento nativo `input` para que Datastar reaccione igual que con teclado físico.
 */
(() => {
  const drawer = document.getElementById("barcast-osk");
  if (!drawer) return;

  const alphaLayout = drawer.querySelector('[data-osk-layout="alpha"]');
  const numericLayout = drawer.querySelector('[data-osk-layout="numeric"]');
  const targetLabel = document.getElementById("osk-target-label");

  /** @type {HTMLInputElement | HTMLTextAreaElement | null} */
  let activeInput = null;

  function isEditableInput(el) {
    return (
      el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
    );
  }

  function isAutoOpenEnabled() {
    const root = document.documentElement;
    return (
      root.dataset.uiMode === "4_3_touch" && root.dataset.oskAuto === "1"
    );
  }

  function setLayout(mode) {
    if (!alphaLayout || !numericLayout) return;
    const useNumeric = mode === "numeric";
    alphaLayout.hidden = useNumeric;
    numericLayout.hidden = !useNumeric;
  }

  function preferredLayoutFor(input) {
    if (
      input.dataset.osk === "numeric" ||
      input.getAttribute("inputmode") === "numeric"
    ) {
      return "numeric";
    }
    return "alpha";
  }

  function openFor(input, forceNumeric = null) {
    if (!isEditableInput(input) || input.disabled || input.readOnly) return;
    activeInput = input;
    const mode = forceNumeric ?? preferredLayoutFor(input);
    setLayout(mode);
    if (targetLabel) {
      const label =
        input.getAttribute("aria-label") ||
        input.getAttribute("placeholder") ||
        "Teclado táctil";
      targetLabel.textContent = label;
    }
    drawer.hidden = false;
    drawer.classList.add("osk-open");
    document.body.classList.add("has-osk-open");
  }

  function hideOsk() {
    drawer.classList.remove("osk-open");
    drawer.hidden = true;
    document.body.classList.remove("has-osk-open");
  }

  function dispatchInput(input) {
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function insertText(text) {
    if (!activeInput) return;
    const input = activeInput;
    const start =
      typeof input.selectionStart === "number"
        ? input.selectionStart
        : input.value.length;
    const end =
      typeof input.selectionEnd === "number"
        ? input.selectionEnd
        : input.value.length;
    const nextValue =
      input.value.slice(0, start) + text + input.value.slice(end);
    input.value = nextValue;
    const cursor = start + text.length;
    if (typeof input.setSelectionRange === "function") {
      try {
        input.setSelectionRange(cursor, cursor);
      } catch {
        // Algunos tipos de input no admiten selección; los numéricos usan type="text".
      }
    }
    dispatchInput(input);
  }

  function backspace() {
    if (!activeInput) return;
    const input = activeInput;
    const start =
      typeof input.selectionStart === "number"
        ? input.selectionStart
        : input.value.length;
    const end =
      typeof input.selectionEnd === "number"
        ? input.selectionEnd
        : input.value.length;
    if (start === 0 && end === 0) return;

    let nextValue;
    let cursor;
    if (start !== end) {
      nextValue = input.value.slice(0, start) + input.value.slice(end);
      cursor = start;
    } else {
      nextValue = input.value.slice(0, start - 1) + input.value.slice(end);
      cursor = start - 1;
    }
    input.value = nextValue;
    if (typeof input.setSelectionRange === "function") {
      try {
        input.setSelectionRange(cursor, cursor);
      } catch {
        // Ignorar si el input no soporta setSelectionRange.
      }
    }
    dispatchInput(input);
  }

  function clearInput() {
    if (!activeInput) return;
    activeInput.value = "";
    dispatchInput(activeInput);
  }

  // No robar nunca el foco al pulsar teclas del OSK.
  drawer.addEventListener("pointerdown", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    const btn = target.closest("button");
    if (!btn) return;
    event.preventDefault();

    const action = btn.dataset.oskAction;
    if (action) {
      if (action === "backspace") {
        backspace();
      } else if (action === "clear") {
        clearInput();
      } else if (action === "mode-numeric") {
        setLayout("numeric");
      } else if (action === "mode-alpha") {
        setLayout("alpha");
      } else if (action === "hide") {
        hideOsk();
      } else if (action === "enter") {
        if (activeInput) {
          activeInput.dispatchEvent(new Event("change", { bubbles: true }));
          if (activeInput.form) {
            activeInput.form.requestSubmit();
          }
        }
        hideOsk();
      }
      return;
    }

    const key = btn.dataset.oskKey;
    if (key !== undefined) {
      insertText(key);
    }
  });

  // Apertura automática en modo 4:3 táctil cuando un input declara data-osk.
  document.addEventListener("focusin", (event) => {
    const target = event.target;
    if (!isEditableInput(target)) return;
    if (!target.hasAttribute("data-osk")) return;
    activeInput = target;
    if (isAutoOpenEnabled()) {
      openFor(target);
    }
  });

  // Botones manuales [data-osk-trigger="<id>"] para abrir/cerrar en cualquier modo.
  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    const trigger = target.closest("[data-osk-trigger]");
    if (!(trigger instanceof HTMLElement)) return;

    const inputId = trigger.dataset.oskTrigger;
    if (!inputId) return;
    const input = document.getElementById(inputId);
    if (!isEditableInput(input)) return;

    if (!drawer.hidden && activeInput === input) {
      hideOsk();
      return;
    }
    input.focus();
    openFor(input);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !drawer.hidden) {
      hideOsk();
    }
  });
})();
