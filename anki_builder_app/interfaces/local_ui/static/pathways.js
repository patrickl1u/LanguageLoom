import {lessonPreview} from './lesson-preview.js';
import {defaultPathLanguages, readPathLanguages, setPathLanguages} from './preferences.js';

const COLORS = {es: '#b5723d', en: '#568577', zh: '#467c9e', ja: '#b26772', fr: '#8b873b', wuu: '#806491'};
const SCOPE_KEY = 'anki.pathway.cumulative.v1';

export function languagePathway({api, action, readOnly, afterMutation, openDeck, openCards, frame}) {
  const $ = (id) => document.getElementById(id);
  let data = null, visible = null, chosenModule = 'greetings.courtesy', chosenLanguage = 'es';
  const preview = lessonPreview(frame, api);
  const module = () => data?.modules.find((item) => item.id === chosenModule);
  const lesson = () => module()?.lessons[chosenLanguage];
  const nextLesson = () => data.modules.find(item => item.depth > module().depth && item.lessons[chosenLanguage]);
  const lessonTitle = () => lesson().title || module().title;
  const context = () => ({
    moduleId: chosenModule, language: chosenLanguage, cumulative,
    title: `${name(chosenLanguage)} · ${lessonTitle()}`,
  });
  let cumulative = true;
  try { cumulative = localStorage.getItem(SCOPE_KEY) !== 'false'; } catch { /* Session-only preference. */ }
  function scope() {
    if (!data) return null;
    const rows = cumulative ? data.modules.filter((item) => item.depth <= module().depth) : [module()];
    const states = rows.map((item) => item.lessons[chosenLanguage]).filter(Boolean);
    const ids = [...new Set(states.flatMap((item) => item.card_ids))];
    return {card_ids: ids, cards: ids.length, expected: states.reduce((sum, item) => sum + item.expected, 0),
      practiced: states.reduce((sum, item) => sum + item.practiced, 0), reviews: states.reduce((sum, item) => sum + item.reviews, 0),
      words: states.flatMap((item) => item.words), terms: states.flatMap((item) => item.terms), needs_update: states.some((item) => item.needs_update)};
  }
  function setScope(enabled) {
    cumulative = enabled;
    try { localStorage.setItem(SCOPE_KEY, String(cumulative)); } catch { /* Session-only preference. */ }
    syncScope();
    if ($('path-lesson-dialog').open) choose(chosenModule, chosenLanguage);
  }
  function syncScope() {
    $('path-cumulative').checked = cumulative;
    $('path-lesson-cumulative').checked = cumulative;
  }
  const name = (code) => data.languages.find((item) => item.id === code).name;
  function el(tag, text = '', className = '') {
    const node = document.createElement(tag); node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function loadVisibility() {
    const saved = readPathLanguages();
    const supported = new Set(data.languages.map((item) => item.id));
    visible = new Set(saved ? saved.filter(code => supported.has(code)) : defaultPathLanguages);
    if (!visible.size) visible.add('es');
    if (!saved && data.modules.some((item) => item.lessons.fr.cards)) visible.add('fr');
    setPathLanguages(visible, false);
  }
  function controls() {
    if (!data) return;
    for (const button of $('path-languages').querySelectorAll('button')) {
      button.disabled = visible.size === 1 && visible.has(button.dataset.language);
    }
    const selected = scope();
    const ready = Boolean(selected?.cards === selected?.expected && selected?.cards && !selected.needs_update);
    const previewReady = Boolean(selected?.terms.length);
    $('path-start').disabled = readOnly ? !previewReady : Boolean(selected?.needs_update);
    $('path-start').textContent = ready && !readOnly ? 'Study lesson' : 'Start lesson';
    $('path-preview').disabled = !previewReady;
    $('path-browse').disabled = !previewReady;
    $('path-next-lesson').hidden = !nextLesson();
    preview.controls();
  }
  function choose(moduleId, code) {
    chosenModule = moduleId; chosenLanguage = code;
    for (const button of $('path-graph').querySelectorAll('.path-node')) {
      button.setAttribute('aria-pressed', String(button.dataset.module === moduleId && button.dataset.language === code));
    }
    const selected = scope();
    $('path-lesson-language').textContent = `${name(code)} / ${String(module().depth + 1).padStart(2, '0')} / ${module().stage} / Lesson ${module().lesson_order + 1}`;
    $('path-lesson-title').textContent = lessonTitle();
    $('path-lesson-subtitle').textContent = lesson().subtitle || module().subtitle;
    $('path-language-note').textContent = lesson().language_note;
    $('path-language-note').closest('details').open = false;
    const source = $('path-language-source');
    source.hidden = !lesson().source_url;
    if (lesson().source_url) source.href = lesson().source_url;
    $('path-lesson-words').replaceChildren(...selected.words.map((word) => {
      const item = el('li', word); item.lang = code; return item;
    }));
    $('path-lesson-progress').textContent = selected.cards
      ? `${cumulative ? 'Cumulative' : 'Lesson only'} / ${selected.practiced} of ${selected.expected} targets practiced / ${selected.reviews} reviews`
      : `${cumulative ? 'Cumulative' : 'Lesson only'} / ${selected.expected} targets`;
    $('path-lesson-note').textContent = readOnly ? 'Practice at your own pace. Reviews are not recorded here.'
      : selected.needs_update ? 'Update this set’s card layout in Vocabulary sets first.'
      : selected.cards === selected.expected ? 'Study the new and due cards in this lesson.'
      : 'Starting adds missing cards for the selected lessons to your collection.';
    controls();
    if (!$('path-lesson-dialog').open) {
      $('path-lesson-dialog').showModal();
      $('path-lesson-title').focus();
    }
  }
  function renderGraph() {
    const languages = data.languages.filter((item) => visible.has(item.id));
    const graph = $('path-graph'); graph.replaceChildren();
    graph.style.setProperty('--path-count', languages.length);
    const cols = document.createElement('colgroup');
    const gutter = document.createElement('col'); gutter.className = 'path-module-col'; cols.append(gutter);
    for (const _language of languages) { const col = document.createElement('col'); col.className = 'path-language-col'; cols.append(col); }
    graph.append(cols);
    const head = document.createElement('thead'), forkRow = document.createElement('tr');
    const rootLabel = el('th', 'SHARED MILESTONES', 'path-root-label'); rootLabel.scope = 'col'; forkRow.append(rootLabel);
    const forkCell = document.createElement('td'); forkCell.colSpan = languages.length; forkCell.className = 'path-fork';
    forkCell.append(el('span', 'One curriculum', 'path-root'));
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 1000 55'); svg.setAttribute('preserveAspectRatio', 'none'); svg.setAttribute('aria-hidden', 'true');
    languages.forEach((language, index) => {
      const x = (index + .5) * 1000 / languages.length;
      const path = document.createElementNS(svg.namespaceURI, 'path');
      path.setAttribute('d', `M500 0 C500 30 ${x} 15 ${x} 55`);
      path.setAttribute('stroke', COLORS[language.id]); path.setAttribute('fill', 'none'); path.setAttribute('vector-effect', 'non-scaling-stroke');
      svg.append(path);
    });
    forkCell.append(svg); forkRow.append(forkCell); head.append(forkRow);
    const labels = document.createElement('tr'); labels.append(el('th', 'Follow the path down', 'path-depth-label'));
    for (const language of languages) {
      const cell = el('th', '', 'path-language-heading'); cell.scope = 'col'; cell.style.setProperty('--lane-color', COLORS[language.id]);
      const practiced = data.modules.reduce((sum, item) => sum + (item.lessons[language.id]?.practiced ?? 0), 0);
      const total = data.modules.reduce((sum, item) => sum + (item.lessons[language.id]?.expected ?? 0), 0);
      const status = readOnly && language.id === 'wuu' ? `${total} recorded phrases` : `${practiced} / ${total} practiced`;
      cell.append(el('span', language.id.toUpperCase(), 'path-code'), el('strong', language.name), el('small', status)); labels.append(cell);
    }
    head.append(labels); graph.append(head);
    const body = document.createElement('tbody');
    let chapter = '';
    for (const item of data.modules) {
      if (chapter !== item.chapter_id) {
        chapter = item.chapter_id;
        const chapterRow = el('tr', '', 'path-chapter-row');
        const chapterCell = el('th', `${String(item.chapter_order + 1).padStart(2, '0')} / ${item.stage}`);
        chapterCell.colSpan = languages.length + 1; chapterCell.scope = 'rowgroup';
        chapterRow.append(chapterCell); body.append(chapterRow);
      }
      const row = document.createElement('tr'); row.className = 'pathway-row'; row.dataset.module = item.id; row.dataset.depth = item.depth;
      const label = el('th', '', 'path-module'); label.scope = 'row';
      label.append(el('span', `Lesson ${item.lesson_order + 1}`, 'path-module-number'), el('strong', item.title), el('small', item.subtitle)); row.append(label);
      for (const language of languages) {
        const cell = el('td', '', 'pathway-cell'); cell.style.setProperty('--lane-color', COLORS[language.id]);
        const state = item.lessons[language.id];
        row.append(cell);
        if (!state) continue;
        const button = el('button', '', 'path-node'); button.type = 'button'; button.dataset.state = state.state;
        button.dataset.language = language.id; button.dataset.module = item.id; button.title = state.words[0] || item.title;
        button.setAttribute('aria-label', `${language.name}: ${state.title || item.title}`);
        button.setAttribute('aria-pressed', String(chosenModule === item.id && chosenLanguage === language.id));
        const stateLabel = el('span', state.state === 'practiced' ? 'Practiced' : state.state === 'practicing' ? 'In practice' : state.cards ? 'Ready' : 'New', 'path-node-state');
        stateLabel.dataset.code = language.id.toUpperCase(); button.append(stateLabel);
        const word = el('strong', state.words[0] || item.title, 'path-node-word'); word.lang = language.id; button.append(word);
        button.append(el('small', state.cards ? `${state.practiced} / ${state.expected} practiced` : `${state.expected} targets`));
        button.onclick = () => choose(item.id, language.id);
        cell.append(button);
      }
      body.append(row);
    }
    graph.append(body);
  }
  function renderLanguages() {
    $('path-languages').replaceChildren();
    for (const language of data.languages) {
      const active = visible.has(language.id);
      const button = el('button', language.name, 'path-toggle'); button.type = 'button'; button.dataset.language = language.id;
      button.style.setProperty('--lane-color', COLORS[language.id]); button.setAttribute('aria-pressed', String(active));
      button.setAttribute('aria-label', `${active ? 'Hide' : 'Show'} ${language.name} path`);
      button.onclick = () => {
        if (visible.has(language.id) && visible.size > 1) visible.delete(language.id); else visible.add(language.id);
        setPathLanguages(visible, true); renderLanguages(); renderGraph(); controls();
        $('path-languages').querySelector(`[data-language="${language.id}"]`).focus();
      };
      $('path-languages').append(button);
    }
  }
  async function load() {
    data = await api('pathway');
    if (!visible) loadVisibility();
    syncScope();
    const practiced = data.modules.some((item) => (item.lessons[chosenLanguage]?.practiced ?? 0) > 0);
    $('path-continue').textContent = practiced ? 'Continue path' : 'Begin with greetings';
    $('path-coverage').textContent = data.coverage.map((item) => `${name(item.language)} ${item.covered}/${item.total}`).join(' / ');
    $('path-sources').replaceChildren(...data.sources.map((source) => {
      const item = el('li', `${name(source.language)}: `);
      const link = el('a', `${source.attribution} (${source.license})`);
      link.href = source.url; link.target = '_blank'; link.rel = 'noopener noreferrer'; item.append(link); return item;
    }));
    renderLanguages(); renderGraph(); controls();
  }
  $('path-cumulative').onchange = () => setScope($('path-cumulative').checked);
  $('path-lesson-cumulative').onchange = () => setScope($('path-lesson-cumulative').checked);
  $('path-next-lesson').onclick = () => {
    const next = nextLesson();
    if (next) choose(next.id, chosenLanguage);
  };
  $('path-lesson-close').onclick = () => $('path-lesson-dialog').close();
  $('path-continue').onclick = () => {
    const code = visible.has(chosenLanguage) ? chosenLanguage : data.languages.find((item) => visible.has(item.id)).id;
    const available = data.modules.filter((item) => item.lessons[code]);
    const next = available.find((item) => item.lessons[code].practiced < item.lessons[code].expected) || available.at(-1);
    choose(next.id, code);
  };
  function openLessonCards(mode) {
    const selected = scope();
    if (selected.cards < selected.expected || (mode === 'preview' && readOnly)) {
      preview.open(mode, context().title, chosenLanguage, selected.terms);
    } else if (mode === 'preview') {
      preview.open('saved', context().title, chosenLanguage, selected.card_ids);
    } else {
      action('Opening lesson cards...', async () => {
        $('path-lesson-dialog').close();
        await openCards(context());
      });
    }
  }
  $('path-preview').onclick = () => openLessonCards('preview');
  $('path-browse').onclick = () => openLessonCards('browse');
  $('path-start').onclick = () => {
    if (readOnly) { preview.open('practice', context().title, chosenLanguage, scope().terms); return; }
    const selected = scope();
    if (!selected || selected.needs_update) return;
    const path = `pathway/${chosenModule}`;
    const selection = {language: chosenLanguage, cumulative};
    const openedLesson = context();
    action('Opening lesson...', async () => {
      $('path-lesson-dialog').close();
      if (selected.cards < selected.expected) {
        const result = await api(`${path}/prepare`, selection);
        await afterMutation(result.message);
      }
      const session = await api(`${path}/study`, selection);
      await openDeck(session, 'study', {...openedLesson, key: session.lesson_key});
    });
  };
  return {load, controls, openLesson({moduleId, language, cumulative: includeEarlier}) {
    if (!data?.modules.some(item => item.id === moduleId && item.lessons[language])) return;
    if (!visible.has(language)) {
      visible.add(language); setPathLanguages(visible, true); renderLanguages(); renderGraph();
    }
    cumulative = includeEarlier; syncScope();
    choose(moduleId, language);
  }};
}
