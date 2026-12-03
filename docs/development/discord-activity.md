# Discord Activity setup

The [local study workspace](local-ui.md) can run as a Discord Activity using the Embedded App SDK.
The host uses the standalone UI and native Anki dependencies. It can serve a
shared preview collection or a personal collection for each Discord account.
The Activity can request word and example audio from the remote TTS service.

## Register the application and bot

Use this procedure for a fresh development application, or verify each setting
on the existing application. The Activity adapter uses the same Discord
application identity as its bot, but runs without the bot gateway process.

### 1. Create the application and capture its identity

1. Open the [Discord Developer Portal](https://discord.com/developers/applications)
   and choose **New Application**. Give it a name and choose the owning developer
   team if other developers need access.
2. On **General Information**, record the **Application ID** (OAuth client ID)
   and **Public Key** in the ignored local application configuration below.
3. Open **Bot**. New applications generally already have a bot user; use
   **Add Bot** if the Portal offers it. Set its display name/icon as desired.
   Obtain a bot token only if you need metadata lookup or the separate gateway
   bot. Resetting a token invalidates the old one: do not reset an existing
   running bot's token just to enable the Activity.
4. Under **OAuth2**, obtain the same application's **Client Secret** for the
   backend. This is different from the bot token and the public verification key.

| Value | Where it goes | Purpose |
| --- | --- | --- |
| Application ID | `.local-ui-activity/application.json`, `id` | Public SDK/OAuth application identity |
| Public Key | Same JSON, `verify_key` | Public Ed25519 key for signed proxy verification |
| Client Secret | `.env.tmp`, `DISCORD_CLIENT_SECRET` | Backend-only SDK authorization-code exchange |
| Bot Token | `.env.tmp`, `DISCORD_BOT_TOKEN`, if needed | Setup metadata lookup or separate bot gateway; not used by the Activity host |

Keep existing credentials in the local environment file and add missing keys
with a local editor. The format is:

```dotenv
DISCORD_CLIENT_SECRET=<same-application-oauth-client-secret>
DISCORD_BOT_TOKEN=<optional-bot-token>
```

Prepare the ignored file and configuration directory without overwriting them:

```bash
umask 077
touch .env.tmp
chmod 600 .env.tmp
mkdir -p .local-ui-activity
chmod 700 .local-ui-activity
```

Save `.local-ui-activity/application.json` using the public values from step 2,
then run `chmod 600 .local-ui-activity/application.json`:

```json
{"id": "<application-id>", "verify_key": "<application-public-key>"}
```

Keep actual Discord IDs in explicit local configuration. Keep credentials and
authorization codes out of tracked examples, URLs, frontend bundles and
diagnostic output. The bot-authenticated
`GET /api/v10/oauth2/applications/@me` endpoint can also supply `id` and
`verify_key` during setup; the bot token is not sent to the running Activity.
DeepL is unnecessary for this rehearsal.

### 2. Configure installation and entry-point permissions

1. Under **Installation -> Installation Contexts**, enable **User Install**
   and **Guild Install** if testing across servers, DMs and group DMs.
2. Set the install scopes for commands to **applications.commands**. Add
   **bot** to Guild Install only when the separate gateway bot should join
   that server. The read-only Activity does not require a bot member or
   Administrator permission.
3. Use the application's **Install Link** to authorize the intended test
   context. Server installation requires an account with **Manage Server**.
   Ensure the test channel permits **Use Application Commands** and **Use
   Activities** where those permissions apply to the launch context.
4. Enable **Developer Mode** on the tester's Discord account. Non-distributed
   Activities are limited to their owner/developer-team members; a bot invite
   alone does not grant development access.

### 3. Enable the Activity and platforms

1. Under **Activities -> Settings**, enable **Activities** and save. Discord
   creates the default **Launch** entry-point command; keep the default
   Discord-handled launch for this POC. No custom interactions endpoint or
   command-registration script is needed for this default entry point.
2. Under **Supported Platforms**, enable **Web**, **iOS** and **Android**, then
   save. A platform's unsupported message occurs before the Activity's HTML or
   SDK can fix it. The documented bot API cannot update these Portal settings.
3. Leave orientation unlocked when testing portrait and landscape.
4. **Maximum participants** limits users in one Activity instance, not total
   users of the application. Use one for individual-study testing; raise it
   for a deliberate shared-session experiment. The current read-only demo
   shows the same synthetic collection and has no collaborative review or
   synchronized navigation. This setting does not enforce collection ownership.

### 4. Configure OAuth and the proxy mappings

1. Under **OAuth2 -> Redirects**, add `https://127.0.0.1` and save. This is
   Discord's SDK tutorial placeholder; the SDK returns authorization to the
   Activity rather than navigating to a local callback. The Funnel page URL
   is not an OAuth callback. The host requests only **identify** for sign-in;
   installation scopes in step 2 are a separate setting.
2. Under **Activities -> URL Mappings**, set prefix `/` and target
   `activity.example.com`, without `https://`. Root is the entry mapping.
3. If using the optional `/app/ui` mapping, use the same target and place the
   more-specific prefix before `/`. The browser loads assets and APIs from the
   root of the app's `discordsays.com` origin, so either launch alias works
   with or without a final slash.
4. Enable **Proxy Authentication** and save. The host verifies the same
   application's Public Key before serving the launch HTML. Direct visits to
   the Funnel root return 401 by design.
5. In Discord's launcher, leave **Activity URL Override** unchecked. It
   bypasses the proxy for direct development URLs. See Discord's
   [local development guide](https://docs.discord.com/developers/activities/development-guides/local-development).

### 5. Optional gateway bot configuration

No privileged bot intent is needed for the SDK Activity. If subsequently
running this repository's separate slash-command/gateway bot, its current
[bot adapter](../../anki_builder_app/interfaces/discord/bot.py) explicitly
requests **Message Content Intent**, which must also be enabled under
**Bot -> Privileged Gateway Intents**. Invite that bot with the **bot** and
**applications.commands** scopes, then grant only the channel permissions
needed by the enabled features (for example View Channel, Send Messages,
Embed Links and Attach Files for card/audio messages). Do not grant
Administrator merely for Activity launch.

The full bot requires the repository's injected services and separate runtime
configuration; `.env.tmp` here configures only the lightweight rehearsal.
Follow [local setup](setup.md)
and the [command guide](../../anki_builder_app/interfaces/discord/commands/README.md)
when enabling those features. Registering this application does not deploy the
full bot, synchronize personal decks or install corpora/models.

## Platform support

The same web Activity serves every platform; there is no separate mobile
package, native SDK, App Store submission or local Anki installation needed
for this POC. Native Anki collection operations run on the Python host.

| Client | Portal setting | App considerations and validation |
| --- | --- | --- |
| iPhone / iPad Discord app | iOS | Mobile SDK launch, WebKit storage restrictions, safe areas, touch input, keyboard and rotation. WebKit mobile browser tests pass; real-device launch and keyboard checks are still required. |
| Android Discord app | Android | Mobile SDK launch, current Android System WebView, touch input, keyboard and rotation. Chromium Android-device emulation passes; real-device checks are still required. |
| Windows / macOS / Linux Discord desktop | Web | Same SDK and web UI; no OS-specific executable. Desktop Chromium tests pass. Validate supported Discord versions and normal keyboard navigation on intended OSes. |
| Discord web, including ChromeOS | Web | Browser engine and storage policies matter. Chromium and WebKit tests cover the host boundary; Firefox and actual ChromeOS remain manual compatibility checks. |

SDK launch parameters distinguish `desktop` and `mobile`, not `ios` and
`android`. The host accepts mobile WebViews without requiring a browser parent
iframe and lets the SDK handle its own transport. It also supports iframe
and desktop popout transport without OS sniffing.

The signed launch injects a short-lived opaque admission token into HTML. The
host removes its meta element after reading it and sends `X-Activity-Launch`
on API requests, keeping it in memory only. This works when the WebView blocks
third-party cookies; the token has exactly the existing launch expiry and
does not replace OAuth identity verification. The cookie remains available
for clients that permit it. The UI includes safe-area padding, dynamic viewport
heights, 44px mobile button targets and 16px mobile inputs to avoid focus zoom.

Before declaring real-device support, test signed launch and OAuth, front/back
preview, progress, portrait/landscape rotation, search with the onscreen
keyboard, background/resume and relaunch after session expiry. Also check iOS
with a hardware keyboard. Browser emulation cannot certify native Discord
WebViews. Leave orientation unlocked for testing both layouts.

### Minimized Activity tiles

Picture-in-Picture and Grid modes show a fixed, non-interactive quick-stats
card instead of cropped workspace controls. It displays the selected deck (or
All decks), **Due**, **Cards** and **Today**. Today counts recorded review
answers in the current UTC day. Counts come from the existing native Anki
progress API, refresh when changing scope/view or loading progress, and remain
a snapshot while minimized; they are not a live background polling service.
Unavailable initial counts show `--` rather than a fabricated zero.

After SDK authentication, the adapter subscribes to `ACTIVITY_LAYOUT_MODE_UPDATE`
(`FOCUSED=0`, `PIP=1`, `GRID=2`). Its fallback uses the smaller of layout and
visual viewport dimensions, intersected with the area remaining after Discord's
`--discord-safe-area-inset-*` values: a usable area at most 420 CSS pixels in both
dimensions, or at most 240 pixels in either dimension, uses the tile. This
covers shallow iOS surfaces as well as square tiles. Ordinary portrait and
landscape layouts stay usable. While editing a field, viewport resizing alone
does not activate the tile, to avoid keyboard-induced switches; explicit
Discord minimized events still take precedence.

Discord's safe-area variables take precedence over browser `env(safe-area-inset-*)`
values for both full and compact layouts. A resize observer detects inset-only
changes without a window/visual viewport resize. If the SDK rejects or times
out the layout subscription, the sign-in banner reports **Minimized display
updates could not connect** instead of silently relying on viewport detection.
The handshake-only mode without OAuth still attempts subscription after READY.

Do not assume every native iOS minimized surface resizes the web page. The
desktop-only SDK `setConfig/use_interactive_pip` setting cannot enable mobile
interactive PiP; see Discord's [SDK reference](https://docs.discord.com/developers/developer-tools/embedded-app-sdk#setconfig)
and [mobile safe-area guidance](https://docs.discord.com/developers/activities/development-guides/mobile).

The stats card fits the visible viewport independently of workspace scroll
position. Shallow surfaces omit the deck label or brand before stats; narrow
surfaces stack the three counts. The workspace remains mounted with its search,
selection and preview state, and hidden controls are inert. Expanding restores
scroll position and focus. This does not pause or extend SDK/session expiry.
Browser checks cover PIP/Grid transitions, a scrolled workspace, 240x240,
390x180 and 120x100 tiles, expansion and focused-input resizing in WebKit and
Chromium, including Discord inset-only changes at an unchanged page size.
The user confirmed the compact stats appear in native iOS Discord after the
safe-area, subscription-order and versioned-asset update. That validates this
device's minimized display, not every iOS/Android version or keyboard behavior;
browser emulation alone does not prove native client behavior.

Future audio needs a user gesture on mobile; imports, exports and external
links need WebView-appropriate download/share handling and SDK external-link
commands. Offline review, background scheduling and native AnkiMobile/AnkiDroid
integration are separate features. None is needed for the current text-card
preview/progress slice.

## Start the small host

From the repository root, prepare Python 3.11 with only developer tools and
the [small UI lock](local-ui.md#small-installation):

```bash
uv sync --python 3.11 --only-group dev --inexact
uv pip install --python .venv/bin/python --require-hashes -r anki_builder_app/interfaces/local_ui/requirements.lock
```

Use a separate synthetic collection directory. Start the host in the foreground:

```bash
.venv/bin/python -m anki_builder_app.interfaces.local_ui \
  --host 127.0.0.1 --port 8766 \
  --data-dir .local-ui-activity/collection \
  --allow-host activity.example.com \
  --activity-origin https://activity.example.com
```

### Remote card audio

Pass `--tts-env-file /path/to/tts.env` to use a configured speech service. The file supplies its URL and server-side API key.

Open a card preview and choose **Listen in Chinese**, **Listen in Japanese** or
**Listen in English**. After Discord sign-in, the host sends the selected text
to the remote Edge engine. Playback uses the browser audio speed preference.
Spanish and French use the device's browser voices. If remote audio is busy
or temporarily unavailable, the button reports the error and supports retry.
Audio requests leave the synthetic collection unchanged.

With no process holding that collection, optional `LocalCollection.add_demo()`
can seed labelled synthetic cards/reviews before startup. Do not reuse `.local-ui`
or a personal/production collection. The command refuses the default local
collection path in Activity mode. Keep local editing/review on port 8765.

To seed the richer demo before starting the host:

```bash
.venv/bin/python - <<'PY'
from pathlib import Path
from anki_builder_app.interfaces.local_ui.collection import LocalCollection

collection = LocalCollection(Path('.local-ui-activity/collection').resolve())
collection.open()
try:
    print(collection.add_demo()['message'])
finally:
    collection.close()
PY
```

Route the Activity HTTPS hostname to the loopback host using your configured reverse proxy.

Launch from Discord's Activity launcher in a test channel. The SDK requests
`identify`. The server exchanges the code and verifies Discord `/users/@me`
before issuing the Activity session. Session tokens live in memory. Restart
or expiry requires reopening the Activity. After the SDK confirms sign-in, one
authenticated workspace request loads deck counts and undo state together. A
saved review scope still opens its review queue from that collection.

To enable personal collections, add
`--activity-collections-dir .local-ui-activity/accounts` to the command above.
Configure the connected-decks service to verify registration. Until the learner links Anki through `/setup`, the Activity opens the lesson map for preview. Reopen the Activity after setup to study. A service outage also allows previews while saving requires account verification.

Use a dedicated directory and run a single process. The server opens a
separate native Anki database for each verified Discord account. Decks,
notes, ratings and progress persist across launches. New personal collections start with Anki’s Default deck. Preparing lessons creates the Language Lab subdecks. The standalone rehearsal still seeds its Local sample deck. This storage is local
to the Activity host. Review and preview can display images and play recordings
already present in the signed-in account's collection. AnkiWeb sync, package
import/export and media uploads are outside this browser client. Back up the accounts directory as you would
any Anki collection after stopping the host.

Without the personal-collection flag, the Activity serves the shared
read-only demo. Without an OAuth client secret, only the signed proxy and SDK
handshake and shared browsing are available.

### Study linked decks

In Study, choose a deck under **Linked Anki decks**, reveal the answer and rate recall. The account gateway opens the registered profile and its native Anki scheduler records the review on the original card. A rating queues account sync. Reopening an outdated card refreshes the queue. Activity-owned Language Lab decks keep their existing lesson history in the separate Activity collection. Release the account backend and its Anki add-on together before updating the Activity client.

## Multilingual multi-deck rehearsal

Open the [guided language map](local-ui.md#guided-language-paths) in Language Lab.
**Preview cards** and **Browse** work before saving a lesson. In personal mode,
**Start lesson** prepares the lesson and opens the native Anki queue. Use
**Show answer** to reveal the reading, meaning and example. **Again**, **Hard**,
**Good** and **Easy** display the scheduler's next intervals and save the chosen
rating to that account. The rating bar stays visible while the answer scrolls.
Use Space to reveal and 1–4 to rate with a keyboard. The shared demo provides
preview practice. Personal collection actions use in-workspace confirmations
that work inside Discord's embedded frame.

Choose **Show Shanghainese path** to study 91 word-and-example pairs across all
30 lessons. The cards show Wugniu romanization for both the word and the example sentence,
with word and example-sentence translations in English, Mandarin, Spanish,
Japanese and French. The visible language path toggles also choose the
translations shown on Shanghainese card backs in the browser. Each translation
has separate word and example playback. Spanish and French use device voices.
The translations are starter drafts based on the corpus glosses.
Sentence readings use dictionary spellings with no tone marks. Use the
Shanghainese recordings to hear the connected pronunciation.
Use **Next lesson** to navigate the path.

### Shanghainese playback

The course pairs isolated words with separate example sentences recorded by
Fu Congcong (傅琮琮) for Shtooka and Tatoeba under
[CC BY 3.0 US](https://creativecommons.org/licenses/by/3.0/us/). The
[Shtooka collection index](https://www.yojik.eu/audiocollections/audiocollections.html)
lists the word, numeral and sentence archives. Readings use tone-free Wugniu
syllable spelling as documented by [Rime Wugniu](https://github.com/rime/rime-wugniu).
The recording conveys the spoken tone and sandhi.

Engineering `tts-service` 0.5.0 serves the checked catalog. Pass the same
protected speech configuration to `--tts-env-file` and
`--shanghainese-speech-env-file` to use that service for both.

To prepare an independent catalog, download the three publisher archives
and run the following with FFmpeg installed:

```sh
python3 scripts/prepare_shanghainese_recordings.py \
  wuu-tatoeba-congcong_flac.tar.xz NEW_CATALOG_DIR \
  --words wuu-balm-congcong_flac.tar.xz \
  --numbers wuu-balm-congcong-num_flac.tar.xz
```

For a loopback speech instance, set `TTS_ENGINES=shanghainese` and
`TTS_SHANGHAINESE_RECORDINGS_DIR=NEW_CATALOG_DIR` and supply a protected
`API_TOKEN_FILE`. Pass the instance's URL and token to the Activity using
`--shanghainese-speech-env-file`. Local SDK/proxy tests exercise embedding
and account access with a Discord fixture. Test live launches in the registered
Discord Activity.

## Proxy authentication boundary

Following Discord's [proxy authentication specification](https://github.com/discord/discord-api-docs/blob/main/developers/activities/development-guides/multiplayer-experience.mdx#validating-proxy-request-headers),
verify `X-Signature-Ed25519` over the decoded bytes of
`X-Discord-Proxy-Payload` with the application's public Ed25519 key. Require the
signed `created_at` to match `X-Signature-Timestamp` and check `expires_at`.
Reject invalid/missing/expired launch signatures with 401 before serving HTML.
Static JS/CSS are public: the live proxy signs navigation but does not always
sign subresource requests. A verified launch sets a random, HttpOnly, Secure,
SameSite=None, Partitioned cookie scoped to this application's proxy domain;
it admits subsequent API requests for at most five minutes and never beyond
the signed payload expiry. The HTML launch token described above uses the same
server-side admission session for cookie-restricted clients. Invalid supplied
signatures cannot fall back to either token or cookie. Reopen the Activity when
the launch expires. Signature/header sizes
are bounded. The official JavaScript and
Python examples disagree on signature encoding; accept strict base64 (JS) or
128-character hex (Python), both yielding the same verified 64-byte signature.
The live Discord launch verified the signature successfully.

This signed context is time-limited and reusable until expiry; it does not sign
the HTTP method, URL or body. Do not treat it as a one-use operation token or
as collection ownership. OAuth separately verifies user identity with Discord. Remote speech requires
both proxy admission and an authenticated Activity session from the allowed
origin. The speech endpoint accepts at most 500 characters per request and
allows one upstream request at a time.
The backend uses bounded single-use authorization challenges, validates token
exchange Origin, bounds session lifetime/capacity and sanitizes provider errors.
Activity CSP permits Discord parents; local-only mode keeps framing disabled.

## Verification and troubleshooting

```bash
.venv/bin/python -m unittest discover -s tests/unit/interfaces/local_ui -q
.venv/bin/python -m unittest tests.e2e.local_ui.test_activity tests.e2e.local_ui.test_study -q
```

HTTP tests exercise real native Anki storage with signed requests and a fake
Discord OAuth port. Browser tests execute the real bundled SDK against a
deterministic Discord parent/proxy in desktop Chromium, iPhone WebKit and
Android Chromium device emulation, including
READY, authorize/authenticate, unsigned subresources after a signed navigation,
cookie-restricted API admission, top-level mobile WebView transport, both proxy
aliases, previews, progress and portrait/landscape layouts. Chromium scenarios
are mandatory when the UI dependencies are installed. WebKit scenarios run
when that optional browser is installed and otherwise report explicit skips;
the existing CI image contains Chromium. Install just the optional browser
with `.venv/bin/python -m playwright install webkit` to exercise it locally.
Both engines were installed and exercised for this mobile rehearsal.
The live Discord rehearsal has served verified HTML, completed the server's
OAuth token/identity exchange and served authenticated card-browser/progress
requests. Native iOS/Android acceptance still requires the real-device checks
listed above; request logs alone do not establish the client OS or layout.

- 401 before HTML: check Proxy Authentication, the application's public key,
  and whether the URL is being opened through Discord.
- OAuth fails: check the same application's client secret and redirect setup.
  The UI never displays raw provider errors or credentials.
- SDK timeout: close/reopen through the launcher; a standalone browser cannot
  supply Discord's parent-frame protocol.
- Missing app in launcher: check developer access, Activities, platform and
  installation settings. This adapter does not register commands or change
  installation permissions automatically.

The SDK bundle is tracked so Python-only runtime needs no Node process or CDN.
At host startup, the UI and theme content determine a revision-specific static
path. CSS, the entry module and all relative JS/vendor imports share this path,
so newly launched clients request new URLs after an update. Restart the local
host after changing assets, then fully close/relaunch the Activity; no-store
headers alone do not prove a native client refreshed every cached module.
To rebuild it, run `npm ci` and `npm run build` under
`tools/local_ui_frontend/`. Keep the package lock and
`static/vendor/THIRD_PARTY_NOTICES.txt` with the bundle.
