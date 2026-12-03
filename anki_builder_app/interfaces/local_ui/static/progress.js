const $ = (id) => document.getElementById(id);
function text(tag, value) { const el = document.createElement(tag); el.textContent = value; return el; }
function bars(id, pairs, rating = false) {
  $(id).replaceChildren();
  const max = Math.max(1, ...pairs.map(([, value]) => value));
  for (const [label, value] of pairs) {
    const row = document.createElement('div'); row.className = 'bar-row';
    const track = document.createElement('div'); track.className = 'bar-track';
    const fill = document.createElement('div'); fill.className = `bar-fill ${rating ? 'rating' : ''}`;
    fill.style.width = `${100 * value / max}%`; track.append(fill);
    row.append(text('span', label), track, text('strong', value)); $(id).append(row);
  }
}
export function renderProgress(data, openCard) {
  $('metrics').replaceChildren();
  const metrics = [
    [data.reviews, 'Review answers', `${data.today_reviews} today (UTC)`],
    [data.studied_cards, 'Distinct cards studied', `${data.active_days} active day(s)`],
    [data.minutes < 0.1 ? '<0.1' : data.minutes.toFixed(1), 'Minutes studied', 'Recorded answer time'],
    [data.review_pass_rate === null ? '--' : `${data.review_pass_rate}%`, 'Review pass rate', `${data.review_attempts} scheduled-review answers`],
  ];
  if (!data.reviews) metrics[2][0] = '0';
  for (const [value, label, note] of metrics) {
    const tile = document.createElement('div'); tile.className = 'metric';
    tile.append(text('strong', value), text('span', label), text('small', note)); $('metrics').append(tile);
  }
  $('activity-chart').replaceChildren();
  const max = Math.max(1, ...data.activity.map((day) => day.reviews));
  for (const day of data.activity) {
    const bar = document.createElement('div'); bar.className = 'day';
    bar.style.height = `${day.reviews ? Math.max(4, day.reviews / max * 120) : 2}px`;
    bar.style.opacity = day.reviews ? '.85' : '.15';
    bar.title = `${day.date}: ${day.reviews} review(s)`; $('activity-chart').append(bar);
  }
  $('activity-chart').setAttribute('aria-label', data.activity.map((day) => `${day.date}: ${day.reviews}`).join('; '));
  $('activity-summary').textContent = `${data.activity[0].date} to ${data.activity.at(-1).date}: ${data.reviews} answers over ${data.days} days / ${data.active_days} days with recorded activity`;
  bars('rating-chart', ['Again', 'Hard', 'Good', 'Easy'].map((label, i) => [label, data.ratings[i]]), true);
  bars('interval-chart', Object.entries(data.distribution));
  bars('forecast-chart', data.forecast.map((value, i) => [i === 0 ? 'Today + overdue' : `In ${i} day(s)`, value]));
  $('attention').replaceChildren();
  for (const card of data.attention) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'attention-card';
    button.append(text('span', card.front || '(Empty field)'), text('small', `${card.again} recent Again / ${card.lapses} lifetime lapses / ${card.reviews} reviews`));
    button.onclick = () => openCard(card.id); $('attention').append(button);
  }
  if (!data.attention.length) $('attention').append(text('p', 'No Again answers in this period or lifetime lapses in this selection.'));
  $('progress-note').textContent = `${data.demo_reviews} of these review events belong to labelled synthetic demo cards. ` +
    'History follows current deck membership; moving cards changes deck-level totals. ' +
    'Pass rate counts non-Again answers on ordinary scheduled-review events only, excluding learning, relearning and filtered review. ' +
    'No rate is shown without review events. These statistics describe study activity, not language proficiency.';
}
