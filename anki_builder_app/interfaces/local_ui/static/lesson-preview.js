import {stopCardAudio} from './card-audio.js';

export function lessonPreview(frame, api) {
  const $ = (id) => document.getElementById(id);
  const dialog = $('path-cards-dialog');
  let terms = [], language = '', mode = '', index = 0, meaning = false;
  let generation = 0, loading = false, savedCards = new Map();
  const notice = $('path-cards-error');

  function text(tag, value, className = '') {
    const item = document.createElement(tag);
    item.textContent = value;
    item.className = className;
    return item;
  }

  function controls() {
    $('path-card-previous').disabled = loading || index === 0;
    $('path-card-next').disabled = loading || index >= terms.length - 1;
    $('path-card-meaning').disabled = loading;
  }

  async function renderSaved() {
    const request = ++generation;
    const id = terms[index];
    $('path-card').hidden = true;
    $('path-card-audio')?.setAttribute('hidden', '');
    stopCardAudio();
    loading = true; notice.textContent = 'Loading card…'; $('path-card-retry').hidden = true;
    controls();
    try {
      const card = savedCards.get(id) || await api(`cards/${id}`);
      if (request !== generation || !dialog.open) return;
      savedCards.set(id, card);
      notice.textContent = '';
      $('path-card').hidden = false;
      frame('path-card', meaning ? card.back_html : card.front_html, card.audio);
    } catch (error) {
      if (request !== generation || !dialog.open) return;
      notice.textContent = error.message;
      $('path-card-retry').hidden = false;
    } finally {
      if (request === generation) { loading = false; controls(); }
    }
  }

  function render() {
    $('path-cards-position').textContent = `Card ${index + 1} of ${terms.length}`;
    $('path-card-meaning').textContent = meaning ? 'Hide meaning' : 'Show meaning';
    if (mode === 'saved') { void renderSaved(); return; }
    const term = terms[index];
    const card = document.createElement('div');
    const word = text('div', term.form, 'word');
    word.lang = language;
    card.append(word);
    if (meaning) {
      if (!term.references) card.append(text('p', term.meaning));
      if (term.reading) card.append(text('p', term.reading, 'reading'));
      if (term.example && term.example !== term.form) {
        const example = text('p', term.example, 'context');
        example.lang = language;
        const section = text('section', '', 'recorded-example');
        section.append(text('h3', 'Example'), example);
        if (term.example_reading) section.append(text('p', term.example_reading, 'reading example-reading'));
        card.append(section);
      }
      if (term.references) {
        const references = text('details', '', 'references shanghainese-references');
        references.open = true;
        const translations = text('div', '', 'translations');
        for (const {language: code, label, word, example} of term.references) {
          const section = text('section', '', 'translation');
          section.dataset.referenceLang = code;
          const wordNode = text('strong', word), exampleNode = text('p', example);
          wordNode.lang = code; exampleNode.lang = code;
          section.append(text('span', label, 'language'), wordNode, exampleNode);
          translations.append(section);
        }
        references.append(text('summary', 'Translations'), translations);
        card.append(references);
      }
    }
    frame('path-card', card.innerHTML);
    controls();
  }

  function step(offset) {
    const next = index + offset;
    if (loading || next < 0 || next >= terms.length) return;
    index = next;
    if (mode === 'practice') meaning = false;
    render();
  }

  function open(nextMode, title, code, items) {
    if (!items.length) return;
    mode = nextMode; language = code; terms = items; index = 0; meaning = mode === 'preview';
    savedCards = new Map(); notice.textContent = ''; $('path-card-retry').hidden = true;
    $('path-card-audio')?.setAttribute('hidden', '');
    $('path-cards-list-back').hidden = true;
    const browse = mode === 'browse';
    const list = $('path-cards-list');
    $('path-cards-title').textContent = title;
    $('path-card').hidden = browse;
    $('path-cards-navigation').hidden = browse;
    list.hidden = !browse;
    if (browse) {
      showList();
      list.replaceChildren(...terms.map((term, position) => {
        const item = document.createElement('li');
        const word = text('button', term.form);
        word.lang = language;
        word.type = 'button';
        word.className = 'secondary';
        word.onclick = () => {
          mode = 'preview'; index = position; meaning = true;
          list.hidden = true;
          $('path-card').hidden = false;
          $('path-cards-navigation').hidden = false;
          $('path-cards-list-back').hidden = false;
          render();
          $('path-cards-list-back').focus();
        };
        item.append(word, text('span', term.meaning));
        if (term.mandarin) {
          const gloss = text('span', term.mandarin);
          gloss.lang = 'zh';
          item.append(gloss);
        }
        if (term.reading) item.append(text('small', term.reading, 'muted'));
        return item;
      }));
    }
    dialog.showModal();
    if (!browse) render();
  }

  function showList() {
    stopCardAudio();
    $('path-card-audio')?.setAttribute('hidden', '');
    $('path-card').hidden = true;
    $('path-cards-navigation').hidden = true;
    $('path-cards-list-back').hidden = true;
    $('path-cards-list').hidden = false;
    $('path-cards-position').textContent = `${terms.length} lesson cards`;
  }

  $('path-preview-close').onclick = () => dialog.close();
  $('path-cards-list-back').onclick = () => {
    showList(); $('path-cards-list').querySelectorAll('button')[index]?.focus();
  };
  $('path-card-retry').onclick = () => void renderSaved();
  $('path-card-previous').onclick = () => step(-1);
  $('path-card-next').onclick = () => step(1);
  $('path-card-meaning').onclick = () => { meaning = !meaning; render(); };
  dialog.addEventListener('close', () => {
    generation++; loading = false; stopCardAudio();
  });
  return {open, controls};
}
