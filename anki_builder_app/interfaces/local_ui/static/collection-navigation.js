// Presentation only: native deck paths and catalog lesson identities stay intact.
export function deckPath(name) { return name.split('::').join(' › '); }

export function renderDeckTree(container, decks, selected, choose) {
  const initialized = Boolean(container.querySelector('.deck-branch'));
  const expanded = new Set([...container.querySelectorAll('details[open]')].map(el => el.dataset.path));
  const root = {children: new Map()};
  for (const deck of decks) {
    let node = root, path = [];
    for (const part of deck.name.split('::')) {
      path.push(part);
      if (!node.children.has(part)) node.children.set(part, {name: part, path: path.join('::'), children: new Map()});
      node = node.children.get(part);
    }
    node.deck = deck;
  }
  container.replaceChildren();
  function append(parent, node) {
    let target = parent;
    if (node.children.size) {
      const group = document.createElement('details'); group.className = 'deck-branch'; group.dataset.path = node.path;
      group.open = expanded.has(node.path) || (!initialized && !node.path.includes('::')) || selected?.name.startsWith(node.path + '::');
      const summary = document.createElement('summary'); summary.textContent = node.name;
      group.append(summary); parent.append(group); target = group;
    }
    if (node.deck) {
      const button = document.createElement('button'); button.type = 'button'; button.className = 'deck-choice';
      button.setAttribute('aria-label', node.deck.name);
      button.setAttribute('aria-pressed', String(selected?.id === node.deck.id));
      const label = document.createElement('span'); label.textContent = node.children.size ? 'All in ' + node.name : node.name;
      const count = document.createElement('span'); count.textContent = node.deck.cards;
      button.append(label, count); button.title = deckPath(node.deck.name) + ' (including subdecks)';
      button.onclick = () => choose(node.deck); target.append(button);
    }
    for (const child of node.children.values()) append(target, child);
  }
  for (const node of root.children.values()) append(container, node);
}

export function lessonBrowser({api, select}) {
  let lessons;
  return {
    async load() {
      if (lessons) return;
      const data = await api('pathway');
      lessons = new Map(data.modules.map(item => [item.id, item]));
      for (const chapter of data.chapters) {
        const group = document.createElement('optgroup'); group.label = `${chapter.order}. ${chapter.title}`;
        for (const id of chapter.lessons) {
          const lesson = lessons.get(id), option = document.createElement('option');
          option.value = id; option.textContent = `${lesson.lesson_order}. ${lesson.title}`; group.append(option);
        }
        select.append(group);
      }
    },
    query(text) { return select.value ? `${text.trim() ? '(' + text + ') ' : ''}tag:lesson::${select.value}` : text; },
    describe(tags) {
      return tags.filter(tag => tag.startsWith('lesson::')).map(tag => {
        const lesson = lessons?.get(tag.slice(8));
        return lesson ? `${lesson.stage} · ${lesson.title}` : tag.slice(8);
      }).join(' / ');
    },
  };
}
