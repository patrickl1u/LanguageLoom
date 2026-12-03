(function () {
  const storageKey = "anki-builder-theme";
  const root = document.documentElement;
  const mediaQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function storedTheme() {
    try {
      const value = window.localStorage.getItem(storageKey);
      return value === "dark" || value === "light" ? value : "";
    } catch (_error) {
      return "";
    }
  }

  function systemTheme() {
    return mediaQuery && mediaQuery.matches ? "dark" : "light";
  }

  function selectedTheme() {
    return storedTheme() || systemTheme();
  }

  function persistTheme(theme) {
    try {
      window.localStorage.setItem(storageKey, theme);
    } catch (_error) {
      return;
    }
  }

  function syncButton(theme) {
    const button = document.getElementById("theme-toggle");
    const label = document.getElementById("theme-toggle-label");
    if (!button || !label) {
      return;
    }
    const dark = theme === "dark";
    button.setAttribute("aria-pressed", dark ? "true" : "false");
    button.title = dark ? "Switch to light mode" : "Switch to dark mode";
    label.textContent = dark ? "Light" : "Dark";
  }

  function applyTheme(theme, persist) {
    root.dataset.theme = theme;
    root.style.colorScheme = theme;
    if (persist) {
      persistTheme(theme);
    }
    syncButton(theme);
  }

  applyTheme(selectedTheme(), false);

  document.addEventListener("DOMContentLoaded", function () {
    const button = document.getElementById("theme-toggle");
    syncButton(root.dataset.theme || selectedTheme());
    if (!button) {
      return;
    }
    button.addEventListener("click", function () {
      const next = (root.dataset.theme || selectedTheme()) === "dark" ? "light" : "dark";
      applyTheme(next, true);
    });
  });

  if (mediaQuery && mediaQuery.addEventListener) {
    mediaQuery.addEventListener("change", function () {
      if (!storedTheme()) {
        applyTheme(systemTheme(), false);
      }
    });
  }
})();
