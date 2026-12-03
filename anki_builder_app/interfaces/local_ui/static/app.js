import {profileSettingsPage} from './profile-settings.js';
import {deckPath, renderDeckTree, lessonBrowser} from './collection-navigation.js';
import {preferences, settingsPage} from './preferences.js';
import {stopCardAudio, setAudioRate, useRemoteCardAudio} from './card-audio.js';
import {renderCard} from './cards.js';
import {languageLab} from './multilingual.js';
import {connectHost} from './host.js';
import {renderProgress} from './progress.js';
import {activityStats} from './activity-layout.js';
import {connectedDecks} from './connected-decks.js';

const $ = (id) => document.getElementById(id);
let host, selected = null, current, busy = false, view = 'study', decks = [], noteTypes = [];
let listing = {items: [], page: 1, pages: 1, total: 0, offset: 0}, browseQuery, picked = new Map(), inspected = null;
let dirty = false, previewBack = false, undo = {}, deletion = null, pendingDelete = null;
let options = null;
let previewContent = null, reviewContext = null, browseLesson = null;
const reviewStorageKey = 'anki-review-scope-v1';

function storeReviewScope() {
  try {
    if (selected) sessionStorage.setItem(reviewStorageKey, JSON.stringify({id: selected.id, lesson: reviewContext}));
    else sessionStorage.removeItem(reviewStorageKey);
  } catch { /* Review works without storage. */ }
}

function restoreReviewScope() {
  try {
    const saved = JSON.parse(sessionStorage.getItem(reviewStorageKey));
    selected = decks.find(deck => deck.id === saved?.id && (!deck.guided || saved.lesson?.key)) || null;
    reviewContext = selected?.guided ? saved.lesson : null;
  } catch { /* Open at the deck picker. */ }
}

const confirmDialog = $('confirm-dialog');
$('confirm-cancel').onclick = () => confirmDialog.close('cancel');
$('confirm-action').onclick = () => confirmDialog.close('confirm');
function confirmAction(title, message, label) {
  $('confirm-title').textContent = title;
  $('confirm-message').textContent = message;
  $('confirm-action').textContent = label;
  confirmDialog.returnValue = '';
  return new Promise(resolve => {
    confirmDialog.addEventListener('close', () => resolve(confirmDialog.returnValue === 'confirm'), {once: true});
    confirmDialog.showModal();
  });
}
let lab = null, settings = null, profileSettings = null;
const connected = connectedDecks({
  picker: $('connected-deck-picker'), browser: $('connected-browser'), api, action, choose: chooseConnectedDeck,
});
// Discord's iframe can forbid native form submission. These forms only call
// application APIs, so run their handlers after browser validation.
function submitForm(form) {
  if (form.reportValidity()) form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
}

document.addEventListener('click', event => {
  const button = event.target.closest('button[type="submit"]');
  if (!button?.form?.onsubmit || button.disabled) return;
  event.preventDefault();
  submitForm(button.form);
});
document.addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.isComposing ||
      !event.target.matches?.('input:not([type]), input[type="text"], input[type="number"]')) return;
  const form = event.target.form;
  if (!form?.onsubmit || !form.querySelector('button[type="submit"]:enabled')) return;
  event.preventDefault();
  if (!event.repeat) submitForm(form);
});

const prefs = preferences({getItem: key => localStorage.getItem(key), setItem: (key, value) => localStorage.setItem(key, value)});
const lessons = lessonBrowser({api, select: $('browse-lesson')});
function applyPreferences(value) { setAudioRate(value.audioRate); $('period').value = value.progressDays; }
const phoneLayout = matchMedia('(max-width: 740px)');
function adaptNavigation() {
  if (!phoneLayout.matches && view !== 'study') $('deck-drawer').open = true;
  else if (!$('deck-drawer').contains(document.activeElement)) $('deck-drawer').open = false;
  if (!dirty && !$('note-editor').contains(document.activeElement)) $('note-editor').open = !phoneLayout.matches;
}
phoneLayout.addEventListener('change', adaptNavigation);
adaptNavigation();

async function requestApi(path, body, signal) {
  try {
    return await fetch(`/api/${path}`, {
      headers: {...(host.session_token ? {'Authorization': `Bearer ${host.session_token}`} : {}),
        ...(host.launch_token ? {'X-Activity-Launch': host.launch_token} : {}),
        ...(body === undefined ? {} : {'Content-Type': 'application/json', 'X-Local-Token': host.token || ''})},
      ...(body === undefined ? {} : {method: 'POST', body: JSON.stringify(body)}),
      signal,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error('Connection lost. Refresh to check saved state before retrying.');
  }
}

async function api(path, body) {
  const response = await requestApi(path, body);
  const value = await response.json().catch(() => null);
  if (!value) {
    const error = new Error('The server response was unavailable. Refresh the current view and try again.');
    error.status = response.status;
    throw error;
  }
  if (!response.ok) {
    const error = new Error(typeof value.detail === 'string' ? value.detail : 'Check your input and try again.');
    error.status = response.status; throw error;
  }
  return value;
}

async function fetchMedia(name, signal) {
  const response = await requestApi('media?' + new URLSearchParams({name}), undefined, signal);
  if (!response.ok) throw new Error('This card media is unavailable.');
  return response.blob();
}

function frame(id, html, audio) { renderCard(id, html, audio, fetchMedia); }

function controls() {
  document.querySelectorAll('button, input, select, textarea').forEach((el) => {
    if (!confirmDialog.contains(el)) el.disabled = busy || !host;
  });
  if (busy || !host) return;
  lab?.controls();
  profileSettings?.controls();
  connected.controls();
  $('undo').disabled = !undo.label;
  $('undo').title = undo.label ? `Undo ${undo.label}` : 'Undo';
  $('undo').setAttribute('aria-label', $('undo').title);
  for (const id of ['move', 'suspend', 'resume', 'delete']) $(id).disabled = picked.size === 0;
  $('selection-count').textContent = `${picked.size} selected`;
  $('previous').disabled = listing.page <= 1;
  $('next-page').disabled = listing.page >= listing.pages;
  const index = inspectedIndex();
  const position = listing.offset + index;
  $('preview-navigation').hidden = index < 0;
  $('preview-position').textContent = index < 0 ? '' : `Card ${position + 1} of ${listing.total}`;
  $('preview-previous').disabled = index < 0 || position === 0;
  $('preview-next').disabled = index < 0 || position + 1 >= listing.total;
  $('save-note').disabled = !dirty;
  $('deck-options').disabled = !selected || selected.filtered;
  $('deck-options').hidden = !selected || selected.filtered || view === 'lab' || view === 'settings' || Boolean(connected.selected);
  for (const id of ['add-note', 'undo']) $(id).hidden = Boolean(connected.selected);
  for (const [index, row] of [...$('card-rows').children].entries()) {
    const checkbox = row.querySelector('input');
    if (checkbox) checkbox.checked = picked.has(listing.items[index]?.id);
  }
  $('select-page').checked = listing.items.length > 0 && listing.items.every((item) => picked.has(item.id));
  $('select-page').indeterminate = listing.items.some((item) => picked.has(item.id)) && !$('select-page').checked;
  if (host?.read_only) {
    for (const id of ['add-note', 'undo', 'move', 'suspend', 'resume', 'delete', 'save-note',
      'deck-options', 'demo', 'draft-preview', 'reveal', 'note-tags', 'deck-name']) $(id).disabled = true;
    document.querySelectorAll('#create-deck button, #ratings button, #note-fields textarea, [data-view="study"]').forEach((el) => { el.disabled = true; });
  }
}

async function action(message, operation) {
  if (busy) return;
  const status = $('status');
  const previousStatus = status.textContent;
  const trigger = document.activeElement;
  const initialView = view;
  const dialog = [...document.querySelectorAll('dialog[open]')].at(-1);
  const notice = dialog?.querySelector('[data-dialog-status]');
  busy = true; controls();
  if (notice) {
    notice.classList.remove('is-error');
    notice.textContent = message;
  }
  else status.textContent = message;
  try {
    await operation();
    if (status.textContent === message) status.textContent = previousStatus;
    if (notice) notice.textContent = '';
  } catch (error) {
    if (notice && dialog.open) {
      notice.classList.add('is-error');
      notice.textContent = error.message;
      notice.focus();
    } else status.textContent = error.message;
  } finally {
    busy = false;
    controls();
    if (view === 'study' && !document.querySelector('dialog[open]') && document.activeElement === document.body) {
      if (!$('review-recovery').hidden) ($('refresh-review').hidden ? $('return-to-lesson') : $('refresh-review')).focus({preventScroll: true});
      else if (!$('review').hidden) ($('ratings').hidden ? $('reveal') : $('ratings').children[2])?.focus({preventScroll: true});
    }
    if (view === initialView && document.activeElement === document.body && trigger?.getClientRects().length) {
      trigger.focus({preventScroll: true});
    }
  }
}

for (const dialog of document.querySelectorAll('#add-dialog, #move-dialog, #delete-dialog, #options-dialog')) {
  const notice = document.createElement('p');
  notice.dataset.dialogStatus = '';
  notice.className = 'dialog-status';
  notice.setAttribute('role', 'alert');
  notice.tabIndex = -1;
  dialog.querySelector('.dialog-actions').before(notice);
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  dialog.addEventListener('close', () => { notice.textContent = ''; });
}

async function discardEdits() {
  if (dirty && !await confirmAction('Discard note changes?', 'Your unsaved changes to this note will be lost.', 'Discard changes')) return false;
  if (dirty && inspected) {
    noteFields($('note-fields'), inspected.fields); $('note-tags').value = inspected.tags.join(' ');
    previewContent = inspected; previewBack = false; frame('preview-card', inspected.front_html, inspected.audio);
    $('flip-preview').textContent = 'Show back'; $('edit-state').textContent = 'Saved';
    $('preview-caption').textContent = 'Saved card preview. This does not record a review.';
  }
  dirty = false; return true;
}

function browsingConnected() { return view === 'browse' && connected.selected; }

function renderBrowseSource() {
  const enabled = ['browse', 'study'].includes(view) && host?.connected_decks;
  $('activity-deck-label').hidden = !enabled;
  $('all-decks').textContent = enabled ? 'All Activity decks' : 'All decks';
  $('connected-deck-picker').hidden = !enabled;
  const deck = browsingConnected();
  $('activity-browser').hidden = Boolean(deck);
  $('connected-browser').hidden = !deck;
  if (connected.selected) $('deck-title').textContent = deckPath(connected.selected.name);
}

async function chooseConnectedDeck(deck) {
  if (!await discardEdits()) return;
  if (view === 'study') {
    selected = null; reviewContext = null; storeReviewScope();
    connected.select(deck);
    $('review-lesson-scope').hidden = true;
    renderBrowseSource(); renderDeckNavigation();
    await loadReview();
    if (phoneLayout.matches) document.querySelector('.workspace').scrollIntoView({block: 'start'});
    return;
  }
  await connected.open(deck);
  renderBrowseSource();
  renderDeckNavigation();
  $('counts').textContent = '';
  $('status').textContent = '';
  stopCardAudio();
  if (phoneLayout.matches) document.querySelector('.workspace').scrollIntoView({block: 'start'});
}

$('connected-refresh').onclick = () => action('Refreshing linked decks…', async () => {
  const deck = await connected.load();
  if (connected.selected && !deck) {
    setView(view);
    renderDeckNavigation();
    if (view === 'study') await loadReview(); else await loadBrowse();
  } else if (deck) await chooseConnectedDeck(deck);
});

function setView(nextView) {
  stopCardAudio();
  view = nextView;
  connected.select(null);
  document.body.dataset.view = view;
  if (phoneLayout.matches || (view === 'study' && (selected || !host?.connected_decks))) $('deck-drawer').open = false;
  else $('deck-drawer').open = true;
  for (const name of ['study', 'browse', 'progress', 'lab', 'settings']) $(`${name}-view`).hidden = name !== view;
  document.querySelectorAll('[data-view]').forEach((el) => el.setAttribute('aria-pressed', String(el.dataset.view === view)));
  $('section-label').textContent = {study: 'CARD REVIEW', browse: 'CARD BROWSER', progress: 'LEARNING PROGRESS', lab: 'LANGUAGE LAB', settings: 'PREFERENCES'}[view];
  $('deck-title').textContent = view === 'settings' ? 'Your settings' : view === 'lab' ? 'Your multilingual workspace' :
    view === 'study' && reviewContext ? reviewContext.title : deckPath(selected?.name || 'All decks');
  renderBrowseSource();
  $('counts').textContent = '';
  $('review-lesson-scope').hidden = view !== 'study' || !reviewContext;
  $('review-lesson-scope').querySelector('span').textContent = reviewContext?.cumulative ? 'Includes earlier lessons' : 'This lesson only';
}

async function changeView(nextView) {
  if (!await discardEdits() || (view === 'settings' && (!await settings.canLeave() || !await profileSettings.canLeave()))) return;
  if (view === 'settings') { settings.discard(); profileSettings.discard(); }
  const enteringBrowse = view !== 'browse';
  setView(nextView);
  renderDeckNavigation();
  if (view === 'lab') await lab.load();
  else if (view === 'study') {
    if (host.connected_decks) await connected.load();
    await loadReview();
  }
  else if (view === 'browse') await openBrowse(enteringBrowse);
  else if (view === 'progress') await loadProgress();
  else { await profileSettings.load(); $('status').textContent = 'Manage profile settings and browser preferences.'; }
  if (host.host === 'discord' && view !== 'progress') {
    activityStats(await api('progress?' + new URLSearchParams({deck: selected?.id || '', days: 7})), selected?.name || 'All decks');
  }
}

document.querySelectorAll('[data-view]').forEach((button) => {
  button.onclick = () => action('Opening workspace...', () => changeView(button.dataset.view));
});
$('explore-progress').onclick = () => action('Loading progress...', () => changeView('progress'));

function deckOptions(select, defaultId) {
  select.replaceChildren();
  for (const deck of decks.filter(item => !item.filtered)) {
    const option = document.createElement('option'); option.value = deck.id; option.textContent = deck.name;
    select.append(option);
  }
  if ([...select.options].some(option => option.value === defaultId)) select.value = defaultId;
}

async function loadDecks() {
  decks = await api('decks');
  renderDeckNavigation();
}

function chooseDeck(deck) {
  return action('Opening deck...', async () => {
    if (!await discardEdits()) return;
    if (browseLesson) {
      $('search').value = ''; $('browse-lesson').value = '';
    }
    browseLesson = null; reviewContext = null;
    selected = deck; storeReviewScope(); picked.clear(); inspected = null; $('inspector').hidden = true;
    renderDeckNavigation(); await changeView(view);
    if (phoneLayout.matches) document.querySelector('.workspace').scrollIntoView({block: 'start'});
  });
}
function renderDeckNavigation() {
  const visibleDecks = decks.filter(deck => !deck.guided);
  const linked = connected.selected;
  $('all-decks').setAttribute('aria-pressed', String(!selected && !linked));
  $('deck-current').textContent = linked?.name || reviewContext?.title || selected?.name || 'All decks';
  if (view === 'browse') return renderDeckTree($('decks'), visibleDecks, linked ? null : selected, chooseDeck);
  $('decks').replaceChildren();
  for (const deck of visibleDecks) {
    const button = document.createElement('button'); button.className = 'deck-choice';
    button.setAttribute('aria-pressed', String(!linked && deck.id === selected?.id));
    button.setAttribute('aria-label', deck.name);
    button.style.setProperty('--deck-depth', String(deck.name.split('::').length - 1));
    const name = document.createElement('span'); name.textContent = deck.name.split('::').at(-1);
    const count = document.createElement('span'); count.textContent = `${deck.cards}`;
    button.append(name, count); button.title = `${deck.name}: ${deck.cards} cards (including subdecks)`;
    button.onclick = () => chooseDeck(deck);
    $('decks').append(button);
  }
}
$('all-decks').onclick = () => action('Opening collection...', async () => {
  if (!await discardEdits()) return;
  if (browseLesson) {
    $('search').value = ''; $('browse-lesson').value = '';
  }
  browseLesson = null; reviewContext = null;
  selected = null; storeReviewScope(); picked.clear(); inspected = null; $('inspector').hidden = true;
  renderDeckNavigation(); await changeView(view === 'study' ? 'progress' : view);
});

function showReviewRecovery(message, queueChanged = false) {
  stopCardAudio();
  current = null;
  $('review').hidden = true;
  $('study-empty').hidden = true;
  $('review-recovery').hidden = false;
  $('refresh-review').hidden = queueChanged;
  $('status').textContent = message;
}

function linkedReview(body) {
  return api(`activity/connected-decks/${connected.selected.id}/study`, body);
}

function present(card) {
  stopCardAudio();
  if (current?.token !== card.token) window.scrollTo(0, 0);
  current = card;
  $('review-recovery').hidden = true;
  $('refresh-review').hidden = true;
  $('study-empty').hidden = true; $('review').hidden = card.finished;
  $('counts').textContent = `${card.counts.new} new / ${card.counts.learning} learning / ${card.counts.review} due`;
  $('status').textContent = card.finished ? (reviewContext ? 'Nothing due in this lesson right now. Return to the lesson to preview cards or choose what to study next.' : 'Nothing due right now. Browse this deck, check progress or choose another deck.') :
    card.revealed ? 'Answer' : 'Question';
  if (!card.finished && card.assessment?.skill === 'written_comprehension') {
    $('status').textContent = `${card.assessment.language_name} / ${card.revealed ? 'Answer' : 'Comprehension'}`;
  }
  if (connected.selected) activityStats({
    due: card.counts.learning + card.counts.review, total_cards: null, today_reviews: null,
  }, connected.selected.name);
  if (card.finished) return;
  $('study-card-stage').dataset.side = card.revealed ? 'answer' : 'question';
  const html = card.revealed ? card.back : card.front;
  if (connected.selected) {
    const path = `activity/connected-decks/${connected.selected.id}/study`;
    renderCard('card', html, card.audio, async (name, signal) => {
      const response = await requestApi(path, {token: card.token, media: name}, signal);
      if (!response.ok) throw new Error('This linked card media is unavailable.');
      const media = await response.json();
      return new Blob([Uint8Array.from(atob(media.data), c => c.charCodeAt(0))], {type: media.type});
    });
  } else frame('card', html, card.audio);
  $('reveal').hidden = card.revealed; $('ratings').hidden = !card.revealed; $('ratings').replaceChildren();
  if (card.revealed) ['Again', 'Hard', 'Good', 'Easy'].forEach((label, index) => {
    const button = document.createElement('button'); button.textContent = label;
    button.setAttribute('aria-keyshortcuts', String(index + 1));
    const interval = document.createElement('small'); interval.textContent = card.intervals[index]; button.append(interval);
    button.onclick = () => saveRating(index + 1);
    $('ratings').append(button);
  });
}

async function loadReview(notice = '') {
  if (!selected && !connected.selected) {
    current = null; $('review-recovery').hidden = true;
    $('review').hidden = true; $('study-empty').hidden = false;
    $('status').textContent = 'Choose a deck to study. Browse and Progress can show the whole collection.'; return;
  }
  try {
    const suffix = reviewContext ? '?' + new URLSearchParams({lesson: reviewContext.key}) : '';
    present(connected.selected ? await linkedReview({}) : await api(`review/${selected.id}${suffix}`));
    if (notice) $('status').textContent = notice + ' ' + $('status').textContent;
  } catch (error) {
    showReviewRecovery([notice, error.message].filter(Boolean).join(' '), Boolean(reviewContext && error.status === 409));
  }
}

function revealAnswer() {
  if (!current || current.revealed || current.finished) return;
  return action('Showing answer...', async () => {
    try { present(connected.selected ? await linkedReview({token: current.token}) : await api('reveal', {token: current.token})); }
    catch { await loadReview('The open card changed or could not be revealed.'); }
  });
}

function saveRating(rating) {
  if (!current?.revealed) return;
  return action('Saving review...', async () => {
    let notice = '';
    try {
      const answer = {token: current.token, rating};
      if (connected.selected) await linkedReview(answer); else await api('answer', answer);
    }
    catch { notice = 'The rating could not be confirmed. Check the current card before rating again.'; }
    await loadReview(notice);
    if (connected.selected) return;
    try { await refreshUndo(); } catch { undo = {}; }
  });
}

$('reveal').onclick = revealAnswer;
$('refresh-review').onclick = () => action('Refreshing review...', () => loadReview());
$('return-to-lesson').onclick = () => returnToLesson(reviewContext);
$('browse-return-to-lesson').onclick = () => returnToLesson(browseLesson);
function returnToLesson(lesson) {
  if (!lesson) return;
  return action('Opening lesson...', async () => {
    await changeView('lab');
    if (view === 'lab') lab.openLesson(lesson);
  });
}

function reviewShortcut(event) {
  if (view !== 'study' || busy || !current || current.finished || host?.read_only ||
      event.repeat || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      document.querySelector('dialog[open]') || event.target.closest?.('input, select, textarea, [contenteditable]')) return;
  if (event.code === 'Space' && !current.revealed && !event.target.closest?.('button, summary, a')) {
    event.preventDefault(); revealAnswer();
  } else if (/^[1-4]$/.test(event.key) && current.revealed) {
    event.preventDefault(); saveRating(Number(event.key));
  }
}

document.addEventListener('keydown', reviewShortcut);
$('card').addEventListener('load', () => {
  $('card').contentDocument?.addEventListener('keydown', reviewShortcut);
});

function selection() { return Object.fromEntries(picked); }
async function openBrowse(refreshLinked = true) {
  await loadBrowse();
  if (refreshLinked && host.connected_decks) await connected.load();
}
async function loadBrowse(page = 1, query = new URLSearchParams({
  deck: selected?.id || '',
  lesson: browseLesson ? `${browseLesson.moduleId}/${browseLesson.language}/${Number(browseLesson.cumulative)}` : '',
  q: lessons.query($('search').value), state: $('state').value, sort: $('sort').value,
})) {
  await lessons.load();
  $('browse-return-to-lesson').hidden = !browseLesson;
  $('browse-context').textContent = browseLesson ? browseLesson.title : selected ? `${deckPath(selected.name)} · Includes subdecks` : 'All decks · Your whole collection';
  const params = new URLSearchParams(query);
  params.set('page', page);
  listing = await api('cards?' + params);
  browseQuery = query;
  picked.clear(); $('card-rows').replaceChildren();
  for (const item of listing.items) {
    const tr = document.createElement('tr'); tr.dataset.active = String(inspected?.id === item.id);
    const cell = document.createElement('td');
    const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.setAttribute('aria-label', `Select ${item.front}`);
    checkbox.onchange = () => {
      if (checkbox.checked) picked.set(item.id, item.token); else picked.delete(item.id);
      controls();
    };
    cell.append(checkbox); tr.append(cell);
    const content = document.createElement('td');
    const button = document.createElement('button'); button.type = 'button'; button.className = 'card-link'; button.textContent = item.front || '(Empty field)';
    button.onclick = () => action('Opening card...', async () => {
      if (await inspect(item.id) && phoneLayout.matches) $('inspector-title').scrollIntoView({block: 'start'});
    });
    const subtype = document.createElement('small'); subtype.textContent = `${item.note_type} / ${item.card_type}`;
    const lesson = document.createElement('small'); lesson.className = 'lesson-context'; lesson.textContent = lessons.describe(item.tags);
    content.append(button, subtype, lesson); tr.append(content);
    for (const text of [deckPath(item.deck), `${item.state} / ${item.due}`, String(item.reviews)]) {
      const td = document.createElement('td'); td.textContent = text; tr.append(td);
    }
    $('card-rows').append(tr);
  }
  if (!listing.items.length) {
    const tr = document.createElement('tr'), td = document.createElement('td'); td.colSpan = 5;
    td.textContent = 'No cards match this search.'; tr.append(td); $('card-rows').append(tr);
  }
  $('page-label').textContent = `Page ${listing.page} of ${listing.pages} / ${listing.total} cards`;
  $('status').textContent = `${listing.total} cards. Open a card to ${host.read_only ? 'preview its note' : 'preview or edit its note'}.`;
}
function noteFields(container, values) {
  container.replaceChildren();
  for (const [name, value] of Object.entries(values)) {
    const label = document.createElement('label'); label.textContent = name;
    const input = document.createElement('textarea'); input.dataset.field = name; input.value = value; input.maxLength = 30000;
    label.append(input); container.append(label);
  }
}
function fieldsFrom(container) {
  return Object.fromEntries([...container.querySelectorAll('[data-field]')].map((el) => [el.dataset.field, el.value]));
}
const tagsFrom = (id) => $(id).value.trim().split(/\s+/).filter(Boolean);
function inspectedIndex() {
  return listing.items.findIndex(item => item.id === inspected?.id);
}

async function inspect(id, showBack = false) {
  if (!await discardEdits()) return;
  inspected = await api(`cards/${id}`);
  previewContent = inspected;
  previewBack = showBack; $('inspector').hidden = false; $('inspector-title').textContent = inspected.front || 'Selected card';
  $('card-meta').textContent = `${inspected.state} / ${inspected.reviews} reviews / ${inspected.lapses} lapses / ${inspected.interval} day interval`;
  $('sibling-warning').textContent = `This note generates ${inspected.sibling_count} card(s). Field and tag edits apply to the whole note.`;
  noteFields($('note-fields'), inspected.fields); $('note-tags').value = inspected.tags.join(' ');
  $('edit-state').textContent = 'Saved';
  $('flip-preview').textContent = previewBack ? 'Show front' : 'Show back';
  frame('preview-card', previewBack ? inspected.back_html : inspected.front_html, inspected.audio);
  $('preview-caption').textContent = 'Saved card preview. This does not record a review.';
  [...$('card-rows').children].forEach((tr, index) => {
    tr.dataset.active = String(listing.items[index]?.id === id);
  });
  $('status').textContent = `Viewing ${inspected.card_type} in ${inspected.deck}. Previewing does not save or rate it.`;
  return true;
}
for (const [id, direction] of [['preview-previous', -1], ['preview-next', 1]]) {
  $(id).onclick = () => action('Opening card...', async () => {
    const index = inspectedIndex();
    const position = listing.offset + index + direction;
    if (index < 0 || position < 0 || position >= listing.total) return;
    const showBack = previewBack;
    if (!await discardEdits()) return;
    let target = listing.items[index + direction];
    if (!target) {
      const page = listing.page + direction;
      await loadBrowse(page, browseQuery);
      if (listing.page !== page) return;
      target = direction > 0 ? listing.items[0] : listing.items.at(-1);
    }
    if (target) await inspect(target.id, showBack);
  });
}

function markDirty() {
  dirty = true; $('edit-state').textContent = 'Unsaved changes';
  $('preview-caption').textContent = 'Preview may be out of date. Use Preview changes to render your draft.'; controls();
}
$('note-fields').oninput = markDirty; $('note-tags').oninput = markDirty;
$('flip-preview').onclick = () => {
  previewBack = !previewBack; frame('preview-card', previewBack ? previewContent.back_html : previewContent.front_html, previewContent.audio);
  $('flip-preview').textContent = previewBack ? 'Show front' : 'Show back';
};
$('draft-preview').onclick = () => action('Rendering unsaved draft...', async () => {
  previewContent = await api(`cards/${inspected.id}/preview`, {token: inspected.token, fields: fieldsFrom($('note-fields')), tags: tagsFrom('note-tags')});
  frame('preview-card', previewBack ? previewContent.back_html : previewContent.front_html, previewContent.audio);
  $('preview-caption').textContent = 'Unsaved draft preview. Use Save changes to commit.';
  $('status').textContent = 'Draft rendered. Note fields and review history have not been saved or changed.';
});
$('search-form').onsubmit = (event) => { event.preventDefault(); action('Searching cards...', async () => {
  if (!await discardEdits()) return; inspected = null; $('inspector').hidden = true; await loadBrowse();
}); };
for (const id of ['state', 'sort', 'browse-lesson']) $(id).onchange = () => submitForm($('search-form'));
for (const [id, delta] of [['previous', -1], ['next-page', 1]]) $(id).onclick = () => action('Loading cards...', async () => {
  if (await discardEdits()) { inspected = null; $('inspector').hidden = true; await loadBrowse(listing.page + delta, browseQuery); }
});
$('select-page').onchange = () => {
  const checked = $('select-page').checked; picked.clear();
  listing.items.forEach((item) => { if (checked) picked.set(item.id, item.token); });
  $('card-rows').querySelectorAll('input').forEach((el) => { el.checked = checked; }); controls();
};
async function refreshUndo() { undo = await api('undo'); }
async function afterMutation(message) {
  dirty = false; current = null; inspected = null; picked.clear(); $('inspector').hidden = true; $('review').hidden = true;
  await loadDecks(); await refreshUndo();
  if (view === 'browse') await loadBrowse(listing.page);
  if (view === 'progress') await loadProgress();
  if (view === 'study') await loadReview();
  if (view === 'lab') await lab.load();
  $('status').textContent = message;
}
$('edit-note').onsubmit = (event) => { event.preventDefault(); action('Saving note...', async () => {
  const id = inspected.id;
  await api(`cards/${id}/edit`, {token: inspected.token, fields: fieldsFrom($('note-fields')), tags: tagsFrom('note-tags')});
  dirty = false; await loadDecks(); await loadBrowse(listing.page); await inspect(id); await refreshUndo();
  $('status').textContent = 'Note saved. Review history and scheduling were retained.';
}); };
$('move').onclick = () => action('Opening move options...', async () => {
  if (!await discardEdits() || !picked.size) return;
  deckOptions($('destination'), selected?.id); $('move-dialog').showModal();
});
$('move-form').onsubmit = (event) => { event.preventDefault(); action('Moving cards...', async () => {
  const result = await api('move', {selected: selection(), deck_id: $('destination').value});
  $('move-dialog').close(); await afterMutation(`Moved ${result.cards} card(s). Their review history was retained.`);
}); };
$('delete').onclick = () => action('Checking deletion impact...', async () => {
  if (!await discardEdits()) return;
  pendingDelete = selection(); deletion = await api('delete-preview', {selected: pendingDelete});
  $('delete-impact').textContent = `Delete ${deletion.notes} note(s) and all ${deletion.cards} generated card(s) across: ${deletion.decks.join(', ')}.`;
  $('confirm-delete').textContent = `Delete ${deletion.notes} note(s), ${deletion.cards} card(s)`;
  $('delete-dialog').showModal(); $('status').textContent = 'Review the full note and sibling-card impact. Nothing has been deleted.';
});
$('confirm-delete').onclick = () => action('Deleting notes...', async () => {
  await api('delete', {selected: pendingDelete, confirmed_note_ids: deletion.note_ids});
  $('delete-dialog').close(); await afterMutation(`Deleted ${deletion.notes} note(s) and ${deletion.cards} card(s). Undo is available.`);
});
for (const [id, suspended] of [['suspend', true], ['resume', false]]) $(id).onclick = () => action('Updating study state...', async () => {
  if (!await discardEdits()) return;
  const result = await api('suspend', {selected: selection(), suspended});
  await afterMutation(`${suspended ? 'Suspended' : 'Resumed'} ${result.cards} card(s).`);
});
$('undo').onclick = () => action('Undoing last operation...', async () => {
  if (!await discardEdits()) return;
  await api('undo', {step: undo.step}); await afterMutation('Last operation undone. Collection refreshed.');
});
$('create-deck').onsubmit = (event) => { event.preventDefault(); action('Creating deck...', async () => {
  await api('decks', {name: $('deck-name').value}); $('deck-name').value = ''; await loadDecks(); await refreshUndo();
  $('status').textContent = 'Deck created. Select it from your collection.';
}); };
$('add-note').onclick = () => action('Preparing note editor...', async () => {
  if (!await discardEdits()) return;
  noteTypes = await api('note-types'); deckOptions($('add-deck'), selected?.id);
  $('add-type').replaceChildren();
  for (const type of noteTypes.filter((type) => ['Basic', 'Basic (and reversed card)', 'Cloze'].includes(type.name))) {
    const option = document.createElement('option'); option.value = type.name; option.textContent = type.name; $('add-type').append(option);
  }
  $('add-type').value = 'Basic'; addFields(); $('add-tags').value = ''; $('add-dialog').showModal();
});
function addFields() { noteFields($('add-fields'), Object.fromEntries(noteTypes.find((type) => type.name === $('add-type').value).fields.map((name) => [name, '']))); }
$('add-type').onchange = addFields;
$('add-form').onsubmit = (event) => { event.preventDefault(); action('Saving new note...', async () => {
  const result = await api('notes', {deck_id: $('add-deck').value, note_type: $('add-type').value, fields: fieldsFrom($('add-fields')), tags: tagsFrom('add-tags')});
  $('add-dialog').close(); await afterMutation(`Saved note with ${result.cards} card(s).`);
}); };
document.querySelectorAll('[data-close]').forEach((button) => { button.onclick = () => $(button.dataset.close).close(); });
$('demo').onclick = () => action('Adding separate demo decks...', async () => {
  if (!await discardEdits() || !await confirmAction('Add demo decks?', 'This adds 18 sample cards and 8 sample reviews to your collection.', 'Add demo decks')) return;
  const result = await api('demo', {}); await afterMutation(result.message);
});
async function loadProgress() {
  const data = await api('progress?' + new URLSearchParams({deck: selected?.id || '', days: $('period').value}));
  activityStats(data, selected?.name || 'All decks');
  renderProgress(data, (id) => action('Opening card...', async () => {
    if (!await discardEdits()) return;
    browseLesson = null; setView('browse'); renderDeckNavigation(); $('browse-lesson').value = ''; $('search').value = `cid:${id}`; $('state').value = 'all'; await openBrowse(); await inspect(id);
  }));
  $('status').textContent = `${data.total_cards} cards / ${data.due} due now / ${data.suspended} suspended / ${data.buried} buried`;
}
$('period').onchange = () => action('Loading progress...', loadProgress);
$('refresh-progress').onclick = () => action('Refreshing progress...', loadProgress);
$('deck-options').onclick = () => action('Opening deck options...', async () => {
  if (!await discardEdits()) return;
  options = await api(`deck-options/${selected.id}`);
  $('options-context').textContent = `${options.deck} / Current preset: ${options.preset}`;
  $('new-limit').value = options.new_per_day; $('review-limit').value = options.reviews_per_day;
  $('options-dialog').showModal();
});
$('options-form').onsubmit = (event) => { event.preventDefault(); action('Saving deck options...', async () => {
  await api(`deck-options/${options.deck_id}`, {token: options.token, new_per_day: Number($('new-limit').value), reviews_per_day: Number($('review-limit').value)});
  $('options-dialog').close(); await afterMutation('Deck limits saved. Other deck presets and existing schedules were retained.');
}); };
window.addEventListener('beforeunload', (event) => { if (dirty || settings?.isDirty() || profileSettings?.isDirty()) { event.preventDefault(); event.returnValue = ''; } });
action('Opening local collection...', async () => {
  host = await connectHost().catch(error => {
    $('host-status').textContent = error.message;
    throw error;
  });
  useRemoteCardAudio(host.speech_languages || [], async (language, text, signal) => {
    const response = await requestApi('speech', {language, text}, signal);
    if (!response.ok) {
      if (response.status === 401) throw new Error('Reopen the Activity to play audio.');
      if (response.status === 422) throw new Error('This preview is too long to play.');
      if (response.status === 404) throw new Error('A recording is unavailable for this phrase.');
      if (response.status === 429) throw new Error('Audio is busy. Try again in a moment.');
      throw new Error('Audio is unavailable. Try again in a moment.');
    }
    return response.arrayBuffer();
  });
  applyPreferences(prefs.read());
  settings = settingsPage({confirmAction, root: $('settings-view'), preferences: prefs, host, apply: applyPreferences, action, report: message => { $('status').textContent = message; }});
  profileSettings = profileSettingsPage({confirmAction, root: $('profile-settings-panel'), api, action, accountStatus: message => { document.querySelector('[data-account-status]').textContent = message; }, readOnly: Boolean(host.read_only), report: message => { $('status').textContent = message; }});
  lab = languageLab({api, action, confirmAction, frame, readOnly: Boolean(host.read_only), afterMutation,
    openCards: async (lesson) => {
      if (!await discardEdits()) return;
      browseLesson = lesson; reviewContext = null;
      selected = null; picked.clear(); inspected = null; $('inspector').hidden = true;
      $('browse-lesson').value = '';
      $('search').value = ''; $('state').value = 'all';
      renderDeckNavigation(); await changeView('browse');
      if (listing.items.length) await inspect(listing.items[0].id);
      if (phoneLayout.matches && listing.items.length) $('inspector').scrollIntoView({block: 'start'});
    },
    openDeck: async (language, nextView, lesson = null) => {
      if (!await discardEdits()) return;
      await loadDecks();
      const deck = decks.find((item) => item.id === language.deck_id);
      if (!deck) throw new Error('This practice deck is unavailable. Refresh the language set.');
      browseLesson = null; reviewContext = lesson;
      selected = deck;
      if (nextView === 'study') storeReviewScope();
      picked.clear(); inspected = null; $('inspector').hidden = true;
      $('browse-lesson').value = ''; $('search').value = ''; $('state').value = 'all';
      renderDeckNavigation(); await changeView(nextView);
    },
  });
  $('status').textContent = 'Opening your collection…';
  ({decks, undo} = await api('workspace'));
  renderDeckNavigation();
  if (host.read_only) {
    if (host.link_state) $('path-start').hidden = true;
    document.querySelector('.demo-callout').hidden = true;
    document.querySelector('#create-deck').closest('details').hidden = true;
    document.querySelector('.deck-panel .scope-note').textContent = host.link_state ? 'Lesson preview' : 'Separate synthetic demo. Browse cards and progress; edits and review ratings are disabled.';
    await changeView(host.link_state ? 'lab' : 'browse');
  } else {
    restoreReviewScope(); setView('study'); renderDeckNavigation();
    if (host.connected_decks) {
      document.querySelector('.demo-callout').hidden = true;
      document.querySelector('.deck-panel .scope-note').textContent = 'Linked deck ratings sync with Anki. Language Lab progress is saved in your Activity collection.';
      $('deck-drawer').open = !selected;
      await connected.load();
    }
    await loadReview();
  }
});
