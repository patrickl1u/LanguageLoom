// Speech playback runs in the parent UI; card templates remain script-free.
const languages = {es: ['Spanish', 'es-ES'], en: ['English', 'en-US'], zh: ['Chinese', 'zh-CN'],
  ja: ['Japanese', 'ja-JP'], fr: ['French', 'fr-FR'], wuu: ['Shanghainese', 'wuu-CN']};
let active = null;
let audioRate = 1;
let remoteLanguages = new Set();
let fetchSpeech;
let audioContext;
export function setAudioRate(value) { audioRate = value; }

export function useRemoteCardAudio(languages, requestSpeech) {
  remoteLanguages = new Set(languages);
  fetchSpeech = requestSpeech;
}

async function playClip(button, status, request, title) {
  const controller = new AbortController();
  let source;
  const playback = {button, reset() {
    controller.abort();
    if (source) {
      source.onended = null;
      source.stop();
      source.disconnect();
    }
    button.setAttribute('aria-pressed', 'false');
    button.title = title;
    status.textContent = '';
  }};
  active = playback;
  button.setAttribute('aria-pressed', 'true');
  button.title = `Stop audio: ${title}`;
  status.textContent = 'Preparing audio…';
  try {
    // Unlock playback directly from the click, before waiting for synthesis.
    audioContext ||= new AudioContext();
    await audioContext.resume();
    const audio = await request(controller.signal);
    const buffer = await audioContext.decodeAudioData(audio).catch(() => {
      throw new Error('This audio format could not play in this browser.');
    });
    if (active !== playback) return;
    const node = audioContext.createBufferSource();
    node.buffer = buffer;
    node.playbackRate.value = audioRate;
    node.connect(audioContext.destination);
    node.start();
    source = node;
    source.onended = () => {
      source.disconnect();
      source = null;
      if (active === playback) stopCardAudio();
    };
    status.textContent = '';
  } catch (error) {
    if (active !== playback) return;
    stopCardAudio();
    status.textContent = error instanceof Error ? error.message : 'Audio could not play. Try again.';
  }
}

export function stopCardAudio() {
  if (!active) return;
  const playback = active;
  active = null;
  window.speechSynthesis?.cancel();
  playback.reset();
}

export function attachCardAudio(content, frame, recordings, fetchMedia) {
  const panel = document.createElement('div');
  panel.id = `${frame.id}-audio`;
  panel.className = 'card-audio-panel';
  panel.setAttribute('aria-label', 'Card audio');
  for (const [index, name] of recordings.entries()) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'card-audio';
    const label = recordings.length === 1 ? 'Play recording' : `Play recording ${index + 1}`;
    button.textContent = label;
    button.title = label;
    button.setAttribute('aria-pressed', 'false');
    const status = document.createElement('span');
    status.className = 'audio-status';
    status.setAttribute('role', 'status');
    if (!window.AudioContext) {
      button.disabled = true;
      status.textContent = 'Audio is unavailable in this browser.';
    }
    button.onclick = () => {
      const stopping = active?.button === button;
      stopCardAudio();
      if (!stopping) void playClip(button, status, async (signal) => {
        const file = await fetchMedia(name, signal);
        if (!file.type.startsWith('audio/')) throw new Error('This recording format is unavailable.');
        return file.arrayBuffer();
      }, label);
    };
    panel.append(button, status);
  }
  frame.after(panel);
  // Inline controls stay in the trusted host, aligned over reserved card slots.
  const overlay = document.createElement('div');
  overlay.className = 'card-inline-audio';
  panel.after(overlay);
  const inline = [], referenceControls = [];
  const stage = frame.id === 'card' ? frame.parentElement : null;
  const wideViewport = stage && matchMedia('(min-width: 860px) and (min-aspect-ratio: 4/3)');
  let sideAudio = false;
  const synth = window.speechSynthesis;
  const targets = content.querySelectorAll('.word[lang], .context[lang], .translation strong[lang], .translation p[lang], .translation > div[lang] > strong, .translation > div[lang] > p');
  for (const target of targets) {
    const code = target.closest('[lang]').lang;
    const language = languages[code];
    const text = target.textContent.trim();
    if (!language || !text) continue;
    const remote = remoteLanguages.has(code);
    if (code === 'wuu' && !remote) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'card-audio';
    const label = `Listen in ${language[0]}`;
    const caption = stage
      ? `${language[0]} · ${target.matches('.word, strong') ? 'Word' : 'Example'}`
      : `${label}: ${text}`;
    const inTranslation = frame.id === 'card' && target.matches('.translation strong, .translation > div > strong');
    button.textContent = inTranslation ? '' : caption;
    button.setAttribute('aria-pressed', 'false');
    button.title = `${label}: ${text}`;
    button.setAttribute('aria-label', `${label}: ${text}`);
    const status = document.createElement('span');
    status.className = 'audio-status';
    status.setAttribute('role', 'status');
    if (remote ? !window.AudioContext : !synth || !window.SpeechSynthesisUtterance) {
      button.disabled = true;
      status.textContent = 'Audio is unavailable in this browser.';
    }
    button.addEventListener('click', () => {
      const stopping = active?.button === button;
      stopCardAudio();
      if (stopping) return;
      if (remote) {
        void playClip(button, status, (signal) => fetchSpeech(code, text, signal), `${label}: ${text}`);
        return;
      }
      const voices = synth.getVoices();
      const voice = voices.find((item) => item.lang.toLowerCase() === language[1].toLowerCase()) ||
        voices.find((item) => item.lang.split(/[-_]/)[0] === code);
      if (voices.length && !voice) {
        status.textContent = `No ${language[0]} voice is available on this device.`;
        return;
      }
      const utterance = new window.SpeechSynthesisUtterance(text);
      utterance.lang = language[1];
      utterance.rate = audioRate;
      if (voice) utterance.voice = voice;
      const playback = {button, reset() {
        button.setAttribute('aria-pressed', 'false');
        button.title = `${label}: ${text}`;
      }};
      active = playback;
      button.setAttribute('aria-pressed', 'true');
      button.title = `Stop audio in ${language[0]}: ${text}`;
      status.textContent = '';
      utterance.onend = () => {
        if (active !== playback) return;
        playback.reset(); active = null;
      };
      utterance.onerror = (event) => {
        if (active !== playback) return;
        playback.reset(); active = null;
        if (!['canceled', 'interrupted'].includes(event.error)) {
          status.textContent = 'Audio could not play. Check the device voice settings and try again.';
        }
      };
      synth.speak(utterance);
    });
    if (inTranslation) {
      const row = content.createElement('div');
      row.className = 'inline-audio-row';
      const slot = content.createElement('span');
      slot.className = 'inline-audio-slot';
      slot.setAttribute('aria-hidden', 'true');
      target.before(row);
      row.append(target, slot);
      button.classList.add('inline-card-audio');
      overlay.append(button);
      inline.push({button, slot, status, caption});
      panel.append(status);
    } else panel.append(button, status);
    const disclosure = target.closest('details');
    if (disclosure) referenceControls.push({button, status, disclosure});
  }
  return {
    panel,
    layout() {
      const wideAnswer = Boolean(wideViewport?.matches && stage.dataset.side === 'answer' &&
        (panel.querySelector('button') || inline.length));
      if (sideAudio !== wideAnswer) {
        sideAudio = wideAnswer;
        stage.toggleAttribute('data-side-audio', sideAudio);
        content.body.classList.toggle('side-audio', sideAudio);
        for (const {button, status, caption} of inline) {
          const focused = document.activeElement === button;
          button.classList.toggle('inline-card-audio', !sideAudio);
          button.textContent = sideAudio ? caption : '';
          if (sideAudio) status.before(button);
          else overlay.append(button);
          if (focused) button.focus({preventScroll: true});
        }
      }
      for (const {button, status, disclosure} of referenceControls) {
        button.hidden = !disclosure.open;
        status.hidden = !disclosure.open;
        if (button.hidden && active?.button === button) stopCardAudio();
      }
      const origin = overlay.getBoundingClientRect();
      const card = frame.getBoundingClientRect();
      for (const {button, slot} of inline) {
        const shown = !slot.closest('details:not([open])') && (sideAudio || slot.getClientRects().length > 0);
        button.hidden = !shown;
        if (sideAudio || !shown) continue;
        const rect = slot.getBoundingClientRect();
        button.style.left = `${card.left + rect.left - origin.left}px`;
        button.style.top = `${card.top + rect.top - origin.top}px`;
      }
    },
    disconnect() {
      stage?.removeAttribute('data-side-audio');
      overlay.remove();
    },
  };
}

window.addEventListener('pagehide', stopCardAudio);
