import {languagePathway} from './pathways.js';

// The lab selects native Anki decks and previews; it owns no scheduling state.
export function languageLab({api, action, confirmAction, frame, readOnly, afterMutation, openDeck, openCards}) {
  const $ = (id) => document.getElementById(id);
  let data = null, setId = '', languageId = 'es', entryId = '', preview = null, back = false;
  const group = () => data?.sets.find((item) => item.id === setId);
  const language = () => group()?.languages.find((item) => item.id === languageId);
  const entry = () => group()?.entries.find((item) => item.id === entryId);
  const pathway = languagePathway({api, action, readOnly, afterMutation, openDeck, openCards, frame});
  const node = (tag, text, className) => {
    const el = document.createElement(tag); el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function options(select, items, current) {
    select.replaceChildren();
    for (const item of items) {
      const option = node('option', item.name); option.value = item.id; select.append(option);
    }
    if (items.some((item) => item.id === current)) select.value = current;
  }
  function controls() {
    pathway.controls();
    $('lab-create-panel').hidden = readOnly;
    $('lab-read-only').hidden = !readOnly;
    const needsUpdate = Boolean(group()?.needs_comprehension_update);
    $('lab-upgrade').hidden = !needsUpdate;
    $('lab-upgrade').disabled = readOnly || !needsUpdate;
    $('lab-upgrade').title = readOnly ? 'Update this set through the isolated local host.' : '';
    $('lab-study').disabled = readOnly || needsUpdate || !language() || !language().cards;
    $('lab-study').title = readOnly ? 'Ratings require study access.' : '';
    $('lab-add-french').disabled = readOnly || needsUpdate || !group() || group().languages.some((lang) => lang.id === 'fr');
    $('lab-add-french').textContent = group()?.languages.some((lang) => lang.id === 'fr') ? 'French included' : 'Add French';
    $('lab-add-french').title = readOnly ? 'Adding a language requires study access.' : '';
    $('lab-flip').disabled = !preview;
    for (const id of ['lab-browse', 'lab-progress']) $(id).disabled = !language();
  }
  async function showPreview() {
    preview = null; back = false; $('lab-flip').textContent = 'Show back';
    const translation = entry()?.translations.find((item) => item.language === languageId);
    if (!translation?.card_id) {
      frame('lab-card', '<p>No card exists for this meaning and language.</p>');
      $('lab-preview-note').textContent = 'No scheduled card to preview. Choose another meaning.';
      return;
    }
    preview = await api(`cards/${translation.card_id}`);
    frame('lab-card', preview.front_html, preview.audio);
    $('lab-preview-note').textContent = `${preview.state} / ${preview.reviews} reviews`;
  }
  async function render() {
    const selected = group();
    $('lab-empty').hidden = Boolean(selected);
    $('lab-content').hidden = !selected;
    if (!selected) {
      $('status').textContent = readOnly ? 'No vocabulary sets are available to preview.' : 'Create a small sample set to explore multilingual Anki cards.';
      return;
    }
    if (!language()) languageId = selected.languages[0]?.id || '';
    if (!entry()) entryId = selected.entries[0]?.id || '';
    options($('lab-set'), data.sets, setId);
    options($('lab-entry'), selected.entries.map((item) => ({id: item.id, name: item.meaning})), entryId);
    $('lab-set-summary').textContent = `${selected.notes} shared notes / ${selected.cards} cards / ${selected.languages.length} directions`;
    $('lab-directions').replaceChildren();
    for (const lang of selected.languages) {
      const button = node('button', '', 'lab-direction'); button.type = 'button';
      button.setAttribute('aria-pressed', String(lang.id === languageId));
      button.setAttribute('aria-label', `${lang.name} comprehension`);
      button.append(node('span', lang.id.toUpperCase(), 'lab-code'), node('strong', lang.name),
        node('small', `${lang.cards} cards / ${lang.reviews} reviews`));
      button.onclick = () => action('Switching prompt language...', async () => { languageId = lang.id; await render(); });
      $('lab-directions').append(button);
    }
    const lang = language();
    $('lab-route').textContent = `${lang.name} comprehension`;
    $('lab-deck-name').textContent = lang.deck;
    $('lab-deck-stats').textContent = `${lang.cards} comprehension cards / ${lang.reviews} saved reviews / ${lang.suspended} suspended`;
    await showPreview();
    $('status').textContent = selected.needs_comprehension_update
      ? 'Card layout update available.'
      : `${selected.name} / ${lang.name}`;
  }
  async function load() {
    data = await api('language-sets');
    if (!group()) setId = data.sets[0]?.id || '';
    const sample = $('lab-sample').value;
    options($('lab-sample'), data.samples, sample);
    if (!$('lab-language-options').children.length) {
      for (const lang of data.catalog.filter((item) => item.id !== 'fr')) {
        const label = node('label', ''); const input = document.createElement('input');
        input.type = 'checkbox'; input.value = lang.id; input.checked = true;
        label.append(input, node('span', lang.name)); $('lab-language-options').append(label);
      }
    }
    await render();
    await pathway.load();
    $('status').textContent = '';
  }
  $('lab-set').onchange = () => action('Opening vocabulary set...', async () => { setId = $('lab-set').value; entryId = ''; await render(); });
  $('lab-entry').onchange = () => action('Rendering native card...', async () => { entryId = $('lab-entry').value; await showPreview(); });
  $('lab-flip').onclick = () => {
    if (!preview) return;
    back = !back; frame('lab-card', back ? preview.back_html : preview.front_html, preview.audio);
    $('lab-flip').textContent = back ? 'Show front' : 'Show back';
  };
  $('lab-sample').onchange = () => { $('lab-name').value = data.samples.find((item) => item.id === $('lab-sample').value).name; };
  $('lab-create-form').onsubmit = (event) => {
    event.preventDefault();
    if (readOnly) return;
    const languages = [...$('lab-language-options').querySelectorAll('input:checked')].map((el) => el.value);
    if (languages.length < 2) { $('status').textContent = 'Choose at least two languages.'; return; }
    const sample = data.samples.find((item) => item.id === $('lab-sample').value);
    action('Creating native language decks...', async () => {
      if (!await confirmAction('Create vocabulary set?', `Add ${sample.notes} shared notes and ${sample.notes * languages.length} cards in ${languages.length} practice decks.`, 'Create set')) return;
      const result = await api('language-sets', {name: $('lab-name').value, sample: sample.id, languages});
      setId = result.id; entryId = ''; $('lab-create-panel').open = false;
      await afterMutation(result.message);
    });
  };
  $('lab-upgrade').onclick = () => {
    if (readOnly || !group()?.needs_comprehension_update) return;
    action('Updating comprehension layouts without resetting history...', async () => {
      if (!await confirmAction('Update card layouts?', `Update ${group().name} to comprehension cards and keep existing schedules and reviews.`, 'Update layouts')) return;
      const result = await api(`language-sets/${setId}/comprehension`, {});
      await afterMutation(result.message);
    });
  };
  $('lab-add-french').onclick = () => {
    if (readOnly || !group()) return;
    action('Adding French without resetting existing cards...', async () => {
      if (!await confirmAction('Add French?', `Add one French card per note and French translations to the card backs in ${group().name}.`, 'Add French')) return;
      const result = await api(`language-sets/${setId}/languages`, {language: 'fr'});
      await afterMutation(result.message);
    });
  };
  for (const [id, view] of [['lab-study', 'study'], ['lab-browse', 'browse'], ['lab-progress', 'progress']]) {
    $(id).onclick = () => action('Opening practice deck...', async () => {
      if (readOnly && view === 'study') return;
      if (language()) await openDeck(language(), view);
    });
  }
  return {load, controls, openLesson: pathway.openLesson};
}
