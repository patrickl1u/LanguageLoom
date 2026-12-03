import {deckPath} from './collection-navigation.js';

function cardAnswer(card) {
  const answer = document.createElement('div');
  answer.className = 'linked-card-answer';
  const sections = card.back_sections ?? (card.back ? [{text: card.back}] : []);
  for (const section of sections) {
    const block = document.createElement('div');
    const reading = section.kind === 'reading';
    block.className = reading ? 'linked-answer-reading' : 'linked-answer-section';
    const label = reading ? 'Reading' : section.label;
    if (label) {
      const heading = document.createElement('p');
      heading.className = 'linked-answer-label';
      heading.textContent = label;
      block.append(heading);
    }
    const body = document.createElement('p');
    body.dir = 'auto';
    body.textContent = section.text;
    block.append(body);
    answer.append(block);
  }
  if (!sections.length) answer.textContent = 'Empty answer';
  return answer;
}

export function connectedDecks({picker, browser, api, action, choose}) {
  const list = picker.querySelector('#connected-decks');
  const status = picker.querySelector('#connected-status');
  const cards = browser.querySelector('#connected-cards');
  const empty = browser.querySelector('#connected-empty');
  const pagination = browser.querySelector('#connected-pagination');
  const pageLabel = browser.querySelector('#connected-page');
  const previous = browser.querySelector('#connected-previous');
  const next = browser.querySelector('#connected-next');
  let page = 1, hasPrevious = false, hasNext = false, selected = null;

  function select(deck) {
    selected = deck;
    for (const button of list.children) {
      button.setAttribute('aria-pressed', String(button.dataset.deckId === deck?.id));
    }
  }

  async function load() {
    try {
      const result = await api('activity/connected-decks');
      list.replaceChildren(...(result.decks || []).map(deck => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'deck-choice';
        button.textContent = deckPath(deck.name);
        button.setAttribute('aria-pressed', String(deck.id === selected?.id));
        button.onclick = () => action('Opening linked deck…', () => choose(deck));
        button.dataset.deckId = deck.id;
        return button;
      }));
      status.textContent = result.state === 'setup_required' ? 'Link your Anki account through Enki, then refresh your decks.' :
        result.decks.length ? '' : 'Your linked Anki collection has no decks.';
      return selected && result.decks?.find(deck => deck.id === selected.id);
    } catch (error) {
      list.replaceChildren();
      status.textContent = error.message;
      return null;
    }
  }

  async function open(deck, requestedPage = 1) {
    const result = await api(`activity/connected-decks/${encodeURIComponent(deck.id)}?page=${requestedPage}`);
    if (result.state === 'setup_required') {
      await load();
      throw new Error('Link your Anki account through Enki, then refresh your decks.');
    }
    select({id: deck.id, name: result.name});
    page = result.page;
    hasPrevious = result.previous;
    hasNext = result.next;
    pagination.hidden = !hasPrevious && !hasNext;
    pageLabel.textContent = `Page ${page}`;
    empty.hidden = result.cards.length !== 0;
    cards.replaceChildren(...result.cards.map(card => {
      const item = document.createElement('li');
      const details = document.createElement('details');
      details.className = 'linked-card';

      const summary = document.createElement('summary');
      const front = document.createElement('span');
      front.className = 'linked-card-front';
      front.dir = 'auto';
      front.textContent = card.front || 'Empty front';

      const reveal = document.createElement('span');
      reveal.className = 'linked-card-reveal';
      reveal.setAttribute('aria-hidden', 'true');
      const revealLabel = document.createTextNode('Show answer');
      const arrow = document.createElement('span');
      arrow.className = 'linked-card-chevron';
      reveal.append(revealLabel, arrow);
      summary.append(front, reveal);
      details.addEventListener('toggle', () => {
        revealLabel.data = details.open ? 'Hide answer' : 'Show answer';
      });

      details.append(summary, cardAnswer(card));
      item.append(details);
      return item;
    }));
  }

  function controls() {
    previous.disabled = !hasPrevious;
    next.disabled = !hasNext;
  }

  previous.onclick = () => action('Loading cards…', () => open(selected, page - 1));
  next.onclick = () => action('Loading cards…', () => open(selected, page + 1));
  return {load, open, select, controls, get selected() { return selected; }};
}
