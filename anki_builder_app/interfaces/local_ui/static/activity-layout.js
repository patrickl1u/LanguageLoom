// Keep Discord's small tiles independent of the workspace's current scroll position.
export function activityLayout() {
  const root = document.documentElement;
  const placeholder = document.getElementById('activity-placeholder');
  const safeViewport = document.getElementById('activity-safe-viewport');
  const surfaces = [...document.body.children].filter((element) => element !== placeholder);
  let mode = 0, compact = false, position, focused, restoreFrame;

  function update() {
    const viewport = window.visualViewport;
    const safe = safeViewport.getBoundingClientRect();
    const left = Math.max(safe.left, viewport?.offsetLeft ?? 0);
    const top = Math.max(safe.top, viewport?.offsetTop ?? 0);
    const width = Math.max(0, Math.min(safe.right, (viewport?.offsetLeft ?? 0) + (viewport?.width ?? innerWidth)) - left);
    const height = Math.max(0, Math.min(safe.bottom, (viewport?.offsetTop ?? 0) + (viewport?.height ?? innerHeight)) - top);
    root.style.setProperty('--activity-tile-width', `${width}px`);
    root.style.setProperty('--activity-tile-height', `${height}px`);
    root.style.setProperty('--activity-tile-top', `${top}px`);
    root.style.setProperty('--activity-tile-left', `${left}px`);
    const editing = document.activeElement?.matches('input, textarea, select, [contenteditable="true"]');
    const small = (width <= 420 && height <= 420 || height <= 240 || width <= 240) && !editing;
    const next = mode === 1 || mode === 2 || small;
    if (next === compact) return;
    cancelAnimationFrame(restoreFrame);
    if (next) {
      position = {left: scrollX, top: scrollY};
      focused = document.activeElement;
      focused?.blur();
    }
    compact = next;
    root.dataset.activityCompact = String(compact);
    placeholder.hidden = !compact;
    for (const surface of surfaces) surface.inert = compact;
    if (!compact) {
      restoreFrame = requestAnimationFrame(() => {
        if (focused?.isConnected) focused.focus({preventScroll: true});
        if (position) window.scrollTo({...position, behavior: 'instant'});
      });
    }
  }

  addEventListener('resize', update);
  window.visualViewport?.addEventListener('resize', update);
  window.visualViewport?.addEventListener('scroll', update);
  new ResizeObserver(update).observe(safeViewport);
  update();
  return {
    connect(sdk) {
      return sdk.subscribe('ACTIVITY_LAYOUT_MODE_UPDATE', ({layout_mode}) => {
        mode = layout_mode;
        update();
      });
    },
  };
}

export function activityStats(data, scope) {
  const number = new Intl.NumberFormat('en', {notation: 'compact', maximumFractionDigits: 1});
  document.getElementById('tile-context').textContent = scope;
  for (const [id, value] of Object.entries({
    'tile-due': data.due, 'tile-cards': data.total_cards, 'tile-today': data.today_reviews,
  })) document.getElementById(id).textContent = value == null ? "—" : number.format(value);
}
