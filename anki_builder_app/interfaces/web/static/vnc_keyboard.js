import KeyTable from "/static/vendor/novnc/core/input/keysym.js";
import keysyms from "/static/vendor/novnc/core/input/keysymdef.js";

const KEYBOARD_KEYS = [
  ["⇥", KeyTable.XK_Tab, "Tab", "Tab"],
  ["↵", KeyTable.XK_Return, "Enter", "Enter"],
  ["⌫", KeyTable.XK_BackSpace, "Backspace", "Backspace"],
  ["Del", KeyTable.XK_Delete, "Delete", "Delete"],
  ["Esc", KeyTable.XK_Escape, "Escape", "Escape"],
  ["←", KeyTable.XK_Left, "ArrowLeft", "Arrow left"],
  ["↑", KeyTable.XK_Up, "ArrowUp", "Arrow up"],
  ["↓", KeyTable.XK_Down, "ArrowDown", "Arrow down"],
  ["→", KeyTable.XK_Right, "ArrowRight", "Arrow right"],
];

const SPECIAL_KEY_BY_CODE = new Map(
  KEYBOARD_KEYS.map(([, keysym, code]) => [code, keysym]),
);
let keyboardSequence = 0;

export function mountVncKeyboard(screen, sendKey) {
  if (!screen || typeof sendKey !== "function") {
    throw new TypeError("A VNC screen and key sender are required.");
  }

  const consoleElement = document.createElement("div");
  consoleElement.className = "vnc-console";
  screen.parentElement.insertBefore(consoleElement, screen);

  const keyboard = document.createElement("div");
  keyboard.className = "vnc-keyboard";
  consoleElement.append(keyboard, screen);

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "secondary vnc-keyboard-toggle";
  toggle.textContent = "Open keyboard";
  toggle.setAttribute("aria-expanded", "false");
  toggle.disabled = true;

  const panel = document.createElement("div");
  panel.className = "vnc-keyboard-panel";
  keyboardSequence += 1;
  panel.id = `vnc-keyboard-${keyboardSequence}`;
  panel.hidden = true;
  toggle.setAttribute("aria-controls", panel.id);

  const inputLabel = document.createElement("label");
  inputLabel.className = "vnc-keyboard-input";
  inputLabel.textContent = "Keyboard input";

  const capture = document.createElement("input");
  capture.type = "text";
  capture.inputMode = "text";
  capture.autocomplete = "off";
  capture.autocapitalize = "none";
  capture.setAttribute("autocorrect", "off");
  capture.spellcheck = false;
  capture.placeholder = "Type into Anki";
  capture.disabled = true;
  inputLabel.append(capture);

  const keys = document.createElement("div");
  keys.className = "vnc-keyboard-keys";
  keys.setAttribute("role", "group");
  keys.setAttribute("aria-label", "Remote navigation keys");
  for (const [label, keysym, code, accessibleName] of KEYBOARD_KEYS) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary vnc-keyboard-key";
    button.textContent = label;
    button.dataset.code = code;
    button.disabled = true;
    button.setAttribute("aria-label", accessibleName);
    button.addEventListener("pointerdown", (event) => event.preventDefault());
    button.addEventListener("click", () => {
      if (!connected || panel.hidden) {
        return;
      }
      sendKey(keysym, code);
      capture.focus({ preventScroll: true });
    });
    keys.append(button);
  }
  panel.append(inputLabel, keys);
  keyboard.append(toggle, panel);

  let connected = false;
  let composing = false;
  const dialog = document.createElement("dialog");
  dialog.className = "vnc-keyboard-dialog";
  dialog.setAttribute("aria-label", "Anki keyboard");
  let placeholder = null;
  let savedPage = null;
  let viewport = null;
  let viewportFrame = 0;
  let viewportInitialized = false;

  function fitViewport() {
    viewportFrame = 0;
    // Let pinch zoom magnify/pan the existing layout rather than shrinking it
    // back to fit. Refit when the user returns to the normal viewport scale.
    if (!savedPage || (
      viewportInitialized && viewport && Math.abs(viewport.scale - 1) > 0.01
    )) {
      return;
    }
    Object.assign(dialog.style, {
      left: `${viewport?.offsetLeft || 0}px`,
      top: `${viewport?.offsetTop || 0}px`,
      width: `${viewport?.width || window.innerWidth}px`,
      height: `${viewport?.height || window.innerHeight}px`,
    });
    viewportInitialized = true;
  }

  function scheduleViewportFit() {
    if (!viewportFrame) {
      viewportFrame = window.requestAnimationFrame(fitViewport);
    }
  }

  function openFocusedView() {
    savedPage = {
      x: window.scrollX,
      y: window.scrollY,
      rootOverflow: document.documentElement.style.overflow,
      bodyOverflow: document.body.style.overflow,
    };
    placeholder = document.createComment("VNC console position");
    consoleElement.before(placeholder);
    // Move the existing screen, never recreate its RFB connection or canvas.
    consoleElement.prepend(screen);
    dialog.append(consoleElement);
    document.body.append(dialog);
    document.documentElement.style.overflow = "hidden";
    document.body.style.overflow = "hidden";
    viewport = window.visualViewport;
    // Every opening needs fresh bounds, even if the page is already zoomed.
    viewportInitialized = false;
    viewport?.addEventListener("resize", scheduleViewportFit);
    viewport?.addEventListener("scroll", scheduleViewportFit);
    window.addEventListener("resize", scheduleViewportFit);
    window.addEventListener("orientationchange", scheduleViewportFit);
    fitViewport();
    toggle.textContent = "Close";
    capture.autofocus = true;
    dialog.showModal();
  }

  function closeKeyboard() {
    panel.hidden = true;
    toggle.textContent = "Open keyboard";
    toggle.removeAttribute("aria-label");
    toggle.setAttribute("aria-expanded", "false");
    composing = false;
    capture.value = "";
    capture.blur();
    if (!savedPage) {
      return;
    }
    viewport?.removeEventListener("resize", scheduleViewportFit);
    viewport?.removeEventListener("scroll", scheduleViewportFit);
    window.removeEventListener("resize", scheduleViewportFit);
    window.removeEventListener("orientationchange", scheduleViewportFit);
    window.cancelAnimationFrame(viewportFrame);
    viewportFrame = 0;
    viewport = null;
    dialog.close();
    placeholder.replaceWith(consoleElement);
    placeholder = null;
    consoleElement.prepend(keyboard);
    dialog.remove();
    capture.autofocus = false;
    document.documentElement.style.overflow = savedPage.rootOverflow;
    document.body.style.overflow = savedPage.bodyOverflow;
    if (connected) {
      toggle.focus({ preventScroll: true });
    }
    window.scrollTo(savedPage.x, savedPage.y);
    savedPage = null;
  }

  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeKeyboard();
  });
  window.addEventListener("pagehide", closeKeyboard);

  function sendText() {
    if (!connected || panel.hidden || !capture.value) {
      capture.value = "";
      return;
    }
    const value = capture.value;
    capture.value = "";
    for (const character of value) {
      sendKey(keysyms.lookup(character.codePointAt(0)), "");
    }
  }

  function sendSpecialKey(code) {
    const keysym = SPECIAL_KEY_BY_CODE.get(code);
    if (keysym === undefined || !connected || panel.hidden) {
      return false;
    }
    sendKey(keysym, code);
    return true;
  }

  toggle.addEventListener("click", () => {
    if (!connected) {
      return;
    }
    if (!panel.hidden) {
      closeKeyboard();
      return;
    }
    panel.hidden = false;
    toggle.textContent = "Close keyboard";
    toggle.setAttribute("aria-label", "Close keyboard");
    toggle.setAttribute("aria-expanded", "true");
    if (window.matchMedia("(max-width: 760px), (pointer: coarse)").matches) {
      openFocusedView();
    }
    // Keep this within the tap handler so iOS permits its native keyboard.
    capture.focus({ preventScroll: true });
  });

  capture.addEventListener("compositionstart", () => {
    composing = true;
  });
  capture.addEventListener("compositionend", () => {
    composing = false;
    sendText();
  });
  capture.addEventListener("input", (event) => {
    if (!composing && !event.isComposing) {
      sendText();
    }
  });
  capture.addEventListener("beforeinput", (event) => {
    if (composing || event.isComposing) {
      return;
    }
    if (event.inputType === "deleteContentBackward") {
      event.preventDefault();
      sendSpecialKey("Backspace");
    } else if (event.inputType === "deleteContentForward") {
      event.preventDefault();
      sendSpecialKey("Delete");
    } else if (
      event.inputType === "insertLineBreak" ||
      event.inputType === "insertParagraph"
    ) {
      event.preventDefault();
      sendSpecialKey("Enter");
    }
  });
  capture.addEventListener("keydown", (event) => {
    // In the dialog, physical Tab/Shift+Tab navigate local controls and Escape
    // closes it. The explicit Tab/Esc buttons still send those keys to Anki.
    if (dialog.open && (event.code === "Tab" || event.code === "Escape")) {
      return;
    }
    if (event.isComposing || !sendSpecialKey(event.code)) {
      return;
    }
    event.preventDefault();
  });

  return {
    setConnected(value) {
      connected = Boolean(value);
      toggle.disabled = !connected;
      capture.disabled = !connected;
      for (const button of keys.querySelectorAll("button")) {
        button.disabled = !connected;
      }
      if (!connected) {
        closeKeyboard();
      }
    },
  };
}
