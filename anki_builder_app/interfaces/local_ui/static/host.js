// Host-specific identity and embedding belong here, outside study interactions.
import {activityLayout} from './activity-layout.js';

const launchMeta = document.querySelector('meta[name="activity-launch"]');
const launchToken = launchMeta?.content || '';
launchMeta?.remove();

async function request(path, body) {
  const response = await fetch(path, {
    headers: {...(launchToken ? {'X-Activity-Launch': launchToken} : {}),
      ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
    ...(body === undefined ? {} : {method: 'POST', body: JSON.stringify(body)}),
  });
  const value = await response.json().catch(() => null);
  if (!value) throw new Error('The session service is unavailable. Close and reopen the Activity or reload this page.');
  if (!response.ok) throw new Error(value.detail || 'Could not open this session. Refresh to try again.');
  return value;
}

function deadline(operation) {
  let timer;
  return Promise.race([operation, new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('Discord connection timed out. Close and reopen the Activity.')), 30000);
  })]).finally(() => clearTimeout(timer));
}

function watchLayout(layout, sdk, banner) {
  void deadline(layout.connect(sdk)).catch(() => {
    banner.append(' Minimized display updates could not connect. Reopen the Activity.');
  });
}

export async function connectHost() {
  const banner = document.getElementById('host-status');
  const config = await request('/api/activity/config');
  if (!config.enabled) {
    const session = await request('/api/session');
    banner.hidden = true;
    return session;
  }
  const layout = activityLayout();
  document.querySelector('.local-badge').textContent = config.read_only ? 'Discord Activity demo' : 'Discord Anki';
  banner.textContent = 'Connecting to Discord…';
  if (!new URLSearchParams(location.search).has('frame_id')) {
    throw new Error('Launch this Activity inside Discord to connect the Embedded App SDK.');
  }
  const {DiscordSDK} = await import('./vendor/discord-sdk.js');
  const sdk = new DiscordSDK(config.client_id, {disableConsoleLogOverride: true});
  await deadline(sdk.ready());
  if (!config.auth_enabled) {
    banner.textContent = 'Discord SDK connected. Sign-in needs the OAuth client secret. Browsing a read-only synthetic demo.';
    watchLayout(layout, sdk, banner);
    return {host: 'discord', read_only: true, launch_token: launchToken, speech_languages: config.speech_languages};
  }
  const {challenge} = await request('/api/activity/challenge');
  const authorization = await deadline(sdk.commands.authorize({
    client_id: config.client_id, response_type: 'code', state: challenge, prompt: 'none', scope: config.scopes,
  }));
  const session = await request('/api/activity/token', {code: authorization.code, challenge, state: challenge});
  const auth = await deadline(sdk.commands.authenticate({access_token: session.access_token}));
  if (auth?.user?.id !== session.user.id) throw new Error('Discord identity changed. Reopen the Activity.');
  banner.textContent = session.read_only ? `Signed in as ${session.user.name}. Read-only synthetic demo.`
    : `Signed in as ${session.user.name}. Study linked decks in Anki. Language Lab lessons use your Activity collection.`;
  if (session.link_state === 'setup_required') banner.textContent = 'Preview lessons here. Link Anki with /setup, then reopen the Activity to study.';
  if (session.link_state === 'unavailable') banner.textContent = 'Lesson previews are available. Reopen the Activity when your linked account is available.';
  watchLayout(layout, sdk, banner);
  return {host: 'discord', read_only: session.read_only, link_state: session.link_state, session_token: session.session_token, launch_token: launchToken,
    speech_languages: config.speech_languages, connected_decks: config.connected_decks};
}
