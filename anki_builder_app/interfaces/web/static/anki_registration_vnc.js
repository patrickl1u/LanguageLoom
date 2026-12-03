import RFB from "/static/vendor/novnc/core/rfb.js";
import { mountVncKeyboard } from "/static/vnc_keyboard.js";

const screen = document.getElementById("registration-vnc-screen");

function setStatus(message) {
  if (!screen) {
    return;
  }
  const status =
    screen.querySelector("[data-vnc-status]") || document.createElement("span");
  status.dataset.vncStatus = "";
  status.textContent = message;
  status.hidden = !message;
  if (!status.parentElement) {
    screen.appendChild(status);
  }
}

if (!screen) {
  setStatus("VNC target is missing.");
} else {
  const path = screen.dataset.vncWs || "/admin/anki-registration/vnc";
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${protocol}//${window.location.host}${path}`;
  const timeoutSeconds = Number(screen.dataset.vncTimeoutSeconds);
  let rfb = null;
  let sessionTimedOut = false;
  const reconnect = document.createElement("button");
  reconnect.type = "button";
  reconnect.textContent = "Reconnect to AnkiWeb Login";
  reconnect.hidden = true;
  reconnect.addEventListener("click", () => window.location.reload());
  screen.after(reconnect);
  window.addEventListener("pagehide", () => rfb?.disconnect());
  const keyboard = mountVncKeyboard(screen, (keysym, code) => {
    if (rfb) {
      rfb.sendKey(keysym, code);
    }
  });
  try {
    rfb = new RFB(screen, url, { credentials: { password: "" } });
    rfb.viewOnly = false;
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    rfb.focusOnClick = true;
    rfb.addEventListener("connect", () => {
      reconnect.hidden = true;
      keyboard.setConnected(true);
      setStatus("");
    });
    rfb.addEventListener("disconnect", () => {
      keyboard.setConnected(false);
      reconnect.hidden = sessionTimedOut;
      setStatus(
        sessionTimedOut
          ? "Registration session timed out. Reloading..."
          : "Disconnected. Close other setup tabs, then reconnect to continue your remaining login time.",
      );
    });
    rfb.addEventListener("securityfailure", () => {
      keyboard.setConnected(false);
      reconnect.hidden = false;
      setStatus("VNC security negotiation failed.");
    });
  } catch (error) {
    keyboard.setConnected(false);
    reconnect.hidden = false;
    setStatus(`VNC connection failed: ${error}`);
  }

  if (Number.isFinite(timeoutSeconds) && timeoutSeconds > 0) {
    const timeoutDelayMs = Math.max(0, timeoutSeconds * 1000 - 250);
    window.setTimeout(() => {
      sessionTimedOut = true;
      keyboard.setConnected(false);
      setStatus("Registration session timed out. Reloading...");
      if (rfb) {
        rfb.disconnect();
      }
      window.setTimeout(() => window.location.reload(), 1000);
    }, timeoutDelayMs);
  }
}
