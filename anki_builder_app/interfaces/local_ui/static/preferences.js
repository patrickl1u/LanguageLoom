const pathLanguagesKey = 'anki.pathway.languages.v1';
export const defaultPathLanguages = ['es', 'en', 'zh', 'ja'];
let pathLanguages;
export function readPathLanguages() {
  if (pathLanguages) return pathLanguages;
  try {
    const value = JSON.parse(localStorage.getItem(pathLanguagesKey));
    if (Array.isArray(value)) return value;
  } catch { /* Restricted storage uses the defaults. */ }
  return null;
}
export function setPathLanguages(languages, persist) {
  pathLanguages = [...languages];
  if (persist) {
    try { localStorage.setItem(pathLanguagesKey, JSON.stringify(pathLanguages)); } catch { /* Session-only selection. */ }
  }
}

// Browser preferences are intentionally separate from account and Anki state.
const key = 'anki-workspace-preferences-v1';
const defaults = {audioRate: 1, progressDays: 30};
export function preferences(storage) {
  let saved = {...defaults};
  try {
    const value = JSON.parse(storage.getItem(key));
    if ([0.75, 1, 1.25].includes(value?.audioRate)) saved.audioRate = value.audioRate;
    if ([7, 30, 90].includes(value?.progressDays)) saved.progressDays = value.progressDays;
  } catch { /* Restricted storage uses session defaults; saving reports failure. */ }
  return {
    read: () => ({...saved}),
    save(value) {
      if (![0.75, 1, 1.25].includes(value.audioRate) || ![7, 30, 90].includes(value.progressDays)) throw new Error('Choose an available preference.');
      try { storage.setItem(key, JSON.stringify(value)); }
      catch { throw new Error('Preferences could not be saved. Allow browser storage and try again.'); }
      saved = {...value};
    },
  };
}

export function settingsPage({root, preferences, host, apply, action, report, confirmAction}) {
  const form = root.querySelector('#browser-preferences'), rate = form.elements.audioRate, days = form.elements.progressDays;
  const state = root.querySelector('[data-settings-state]');
  let dirty = false;
  root.querySelector('[data-account-status]').textContent = host.host === 'discord'
    ? (host.read_only ? 'Discord demo · read-only collection.' : 'Discord account · reviews save to your personal Activity collection.')
    : 'Local workspace · reviews save to this device.';
  function reset() {
    const value = preferences.read(); rate.value = value.audioRate; days.value = value.progressDays;
    dirty = false; state.textContent = 'Saved preferences';
  }
  form.oninput = () => { dirty = true; state.textContent = 'Unsaved preferences'; };
  form.onreset = () => { queueMicrotask(reset); };
  form.onsubmit = event => {
    event.preventDefault(); action('Saving preferences...', async () => {
      preferences.save({audioRate: Number(rate.value), progressDays: Number(days.value)});
      apply(preferences.read()); reset(); state.textContent = 'Saved in this browser.';
      report('Preferences saved in this browser.');
    });
  };
  reset();
  return {
    canLeave() {
      return !dirty || confirmAction('Discard browser preferences?', 'Your unsaved browser preferences will be lost.', 'Discard changes');
    },
    discard: reset,
    isDirty: () => dirty,
  };
}
