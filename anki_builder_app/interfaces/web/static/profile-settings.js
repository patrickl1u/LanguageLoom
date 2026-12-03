// A profile draft is bound to the opened profile and its server revision.
export function profileSettingsPage({root, api, action, report, accountStatus, readOnly, confirmAction}) {
  const select = root.querySelector('[data-profile-select]');
  const form = root.querySelector('form');
  const notice = root.querySelector('[data-profile-notice]');
  let saved = null, dirty = false, available = false;
  function controls() {
    form.querySelectorAll('input, select, button').forEach(el => { el.disabled = !saved || readOnly; });
    form.querySelector('[type="submit"]').disabled = !saved || !dirty || readOnly;
    select.disabled = !available;
  }
  function present(data) {
    saved = data.settings; dirty = false;
    for (const field of ['voice_id', 'example_difficulty', 'chinese_display']) form.elements[field].value = saved[field];
    root.querySelector('[data-profile-target]').textContent = `${data.profile.name} · ${data.profile.deck}`;
    notice.textContent = 'Saved profile settings'; controls();
  }
  async function open(id) { present(await api(`profile-settings/${encodeURIComponent(id)}`)); }
  function canLeave() {
    return !dirty || confirmAction('Discard profile changes?', 'Your unsaved profile settings will be lost.', 'Discard changes');
  }
  select.onchange = () => {
    const id = select.value;
    action('Opening profile settings...', async () => {
      if (!await canLeave()) { select.value = saved.profile_id; return; }
      try { await open(id); }
      catch (error) { if (saved) select.value = saved.profile_id; throw error; }
    });
  };
  form.oninput = () => { dirty = true; notice.textContent = 'Unsaved profile settings'; controls(); };
  form.onreset = event => {
    event.preventDefault();
    if (saved) action('Refreshing profile settings...', () => open(saved.profile_id));
  };
  form.onsubmit = event => {
    event.preventDefault();
    action('Saving profile settings...', async () => {
      const id = saved.profile_id;
      try {
        const result = await api(`profile-settings/${encodeURIComponent(id)}`, {
          expected: saved, voice_id: form.elements.voice_id.value,
          example_difficulty: form.elements.example_difficulty.value,
          chinese_display: form.elements.chinese_display.value,
        });
        saved = result.settings; dirty = false;
        notice.textContent = 'Profile settings saved. Future operations use these values.';
        report('Profile settings saved.');
      } catch (error) {
        if (error.status === 409) {
          await open(id);
          notice.textContent = 'Settings changed in another panel. Saved values refreshed; review and reselect your changes.';
        }
        throw error;
      }
      controls();
    });
  };
  return {
    controls, canLeave, discard: () => { dirty = false; }, isDirty: () => dirty,
    async load() {
      const data = await api('profile-settings');
      available = data.available && data.profiles.length > 0;
      if (data.available) accountStatus(data.scope);
      root.querySelector('[data-profile-scope]').textContent = data.available ? 'Settings for future operations on this profile.' : data.scope;
      select.replaceChildren();
      for (const profile of data.profiles) {
        const option = document.createElement('option'); option.value = profile.id;
        option.textContent = `${profile.name} · ${profile.deck}`; select.append(option);
      }
      form.elements.voice_id.replaceChildren();
      for (const voice of data.voices || []) {
        const option = document.createElement('option'); option.value = voice.id; option.textContent = voice.label;
        form.elements.voice_id.append(option);
      }
      if (available) {
        if (data.profiles.some(profile => profile.id === saved?.profile_id)) select.value = saved.profile_id;
        await open(select.value);
      } else {
        saved = null; dirty = false;
        notice.textContent = data.available ? 'No personal Chinese profiles are available for this account.' : 'Connect an account to change the settings used by Discord.';
      }
      controls();
    },
  };
}
