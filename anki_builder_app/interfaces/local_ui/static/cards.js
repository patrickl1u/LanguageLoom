import {attachCardAudio, stopCardAudio} from './card-audio.js';
import {defaultPathLanguages, readPathLanguages} from './preferences.js';

// Parent-side measurement; card documents never receive script execution permission.
const mounted = new WeakMap();

function imageName(source) {
  if (!source || /[:/\\]/.test(source)) return '';
  try { return decodeURIComponent(source); } catch { return source; }
}

function extractRecordings(fragment, audio) {
  const recordings = [];
  const walker = document.createTreeWalker(fragment, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.parentElement?.closest('style, code, pre')) continue;
    node.data = node.data.replace(/\[anki:play:([qa]):(\d+)\]/g, (_, side, index) => {
      const filename = audio[side]?.[Number(index)];
      if (filename) recordings.push(filename);
      return '';
    });
  }
  return recordings;
}

export function renderCard(id, html, audioFiles = {}, fetchMedia) {
  stopCardAudio();
  const frame = document.getElementById(id);
  document.getElementById(`${id}-audio`)?.remove();
  mounted.get(frame)?.disconnect();
  const parsed = document.createElement('template');
  parsed.innerHTML = html;
  const selected = readPathLanguages() || defaultPathLanguages;
  for (const references of parsed.content.querySelectorAll('.shanghainese-references')) {
    for (const section of references.querySelectorAll('[data-reference-lang]')) {
      if (!selected.includes(section.dataset.referenceLang)) section.remove();
    }
    if (!references.querySelector('[data-reference-lang]')) references.remove();
  }
  parsed.content.querySelectorAll('script, iframe, frame, object, embed, base, meta, link, form').forEach((el) => el.remove());
  for (const el of parsed.content.querySelectorAll('*')) {
    for (const attr of [...el.attributes]) {
      if (attr.name.toLowerCase().startsWith('on') || attr.name.startsWith('data-anki-image')) el.removeAttribute(attr.name);
    }
  }
  for (const source of parsed.content.querySelectorAll('source')) source.remove();
  for (const tag of parsed.content.querySelectorAll('img')) {
    const name = imageName(tag.getAttribute('src'));
    tag.removeAttribute('src');
    tag.removeAttribute('srcset');
    if (name) tag.dataset.ankiImage = name;
  }
  const recordings = fetchMedia ? extractRecordings(parsed.content, audioFiles) : [];
  frame.setAttribute('sandbox', 'allow-same-origin');
  frame.setAttribute('scrolling', 'no');
  frame.onload = () => {
    mounted.get(frame)?.disconnect();
    const content = frame.contentDocument;
    if (!content?.body || !frame.contentWindow.location.href.startsWith('about:srcdoc')) return;
    const audio = attachCardAudio(content, frame, recordings, fetchMedia);
    const controller = new AbortController();
    const urls = new Set();
    for (const tag of content.querySelectorAll('img[data-anki-image]')) {
      if (!fetchMedia) break;
      fetchMedia(tag.dataset.ankiImage, controller.signal).then(file => {
        if (!file.type.startsWith('image/') || controller.signal.aborted) return;
        const url = URL.createObjectURL(file);
        urls.add(url);
        tag.src = url;
      }).catch(() => {
        if (!controller.signal.aborted && !tag.alt) tag.alt = 'Card image unavailable';
      });
    }
    let pending;
    const fit = () => {
      if (!frame.clientWidth || frame.contentDocument !== content) return;
      audio.layout();
      const height = Math.ceil(content.body.getBoundingClientRect().height) + 4;
      if (Math.abs(frame.clientHeight - height) > 1) {
        frame.style.height = `${height}px`;
        audio.layout();
      }
    };
    const schedule = () => {
      cancelAnimationFrame(pending);
      pending = requestAnimationFrame(fit);
    };
    const observer = new ResizeObserver(schedule);
    observer.observe(content.body);
    observer.observe(frame.parentElement);
    observer.observe(audio.panel);
    window.addEventListener('resize', schedule);
    mounted.set(frame, {disconnect() {
      observer.disconnect(); cancelAnimationFrame(pending);
      controller.abort();
      for (const url of urls) URL.revokeObjectURL(url);
      audio.disconnect(); window.removeEventListener('resize', schedule);
      content.removeEventListener('toggle', schedule, true);
    }});
    content.addEventListener('toggle', schedule, true);
    schedule();
  };
  const cardClass = id === 'card' ? 'card practice-card' : 'card';
  frame.srcdoc = '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src blob:; form-action \'none\'">' +
    '<style>' +
    'html{margin:0!important;padding:0!important;overflow:hidden!important}' +
    'body.card{box-sizing:border-box!important;margin:0!important;min-height:0!important;height:auto!important;overflow:visible!important;overflow-wrap:anywhere;padding:16px!important}' +
    'body.card *{box-sizing:border-box;max-width:100%}' +
    '@media(max-width:740px){body.card{padding:12px!important}.word{font-size:30px!important;margin:12px 0!important}.language{font-size:10px!important}.meaning-check,.references{margin:12px auto!important}.meaning-check{padding:10px 0!important}.meaning-check h2{font-size:20px!important}.translation{padding:8px 0!important}.translation strong{font-size:22px!important}}' +
    'body.practice-card .translations{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,120px),1fr));gap:0 16px;max-width:none}body.practice-card .references,body.practice-card .meaning-check{max-width:none;margin:12px auto}body.practice-card .word{margin:12px 0;font-size:clamp(2.5rem,6vw,4.5rem);line-height:1.2}body.practice-card .translation{padding:8px 0}' +
    'body.practice-card .inline-audio-row{display:grid;grid-template-columns:minmax(0,1fr) 40px;gap:8px;align-items:center;min-height:40px}body.practice-card .inline-audio-row strong{min-width:0;margin:0}body.practice-card .inline-audio-slot{display:block;width:40px;height:40px}' +
    'body.side-audio:has(.word[lang]){text-align:left}body.side-audio .word{font-size:clamp(2.5rem,6vw,3.75rem)}body.side-audio .reading,body.side-audio .context{margin:0.3em 0}body.side-audio .meaning-check{padding:0.65rem 0}body.side-audio .meaning-check h2{margin:0}body.side-audio h3{margin:0.85rem 0 0.3rem}body.side-audio section>p{margin:0.4em 0}body.side-audio .inline-audio-row{display:block;min-height:0}body.side-audio .inline-audio-slot{display:none}' +
    '</style></head><body class="' + cardClass + '">' + parsed.innerHTML + '</body></html>';
}
