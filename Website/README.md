# Website

The browser client runs on desktop and mobile. To try it, run this command from the repository root with Python 3.12.

```sh
python3 Bridge/demo.py
```

The [demo](../Bridge/demo.py) starts a local server and opens your browser. Enter the provider key in the terminal and the temporary pairing token in the browser. See the [quick start](../README.md#1-try-the-website) for microphone setup and usage costs. The demo disables tools.

## Where to make changes

| File | Responsibility |
| --- | --- |
| [public/index.html](public/index.html) | Layout, controls and styles |
| [public/app.js](public/app.js) | WebRTC, pairing, voice state and the Responses tool loop |
| [public/manifest.webmanifest](public/manifest.webmanifest) | Launch appearance |
| [test_web_responses.js](test_web_responses.js) | Offline replay of browser events |
| [live_voice_smoke.js](live_voice_smoke.js) | Optional [spoken test](../Bridge/TESTING.md#spoken-website-path) against a configured service |

The direct site and any embedded view use the same HTML, CSS and JavaScript. No frontend build step is needed. [Bridge](../Bridge/jarvis_voice_bridge.py) serves the three public assets, sets the content security policy and handles authenticated API requests. Opening the HTML file directly skips the server the client needs.

When adding a public asset, update the [component inputs](../Deploy/components.py), [installer](../Bridge/install-bridge.sh), Bridge routes and [demo routes](../Bridge/demo.py) together. Keep test scripts, credentials and local configuration outside the served files.

## Test changes offline

Run these checks from the repository root with Node 22 and the [offline test environment](../AGENTS.md#full-offline-suite).

```sh
node --check Website/public/app.js
node --check Website/live_voice_smoke.js
node Website/test_web_responses.js
python3 Bridge/run_delegation_tests.py
```

The browser replay is the quick check. The final command includes that replay and tests the Bridge endpoints. Syntax checking the smoke script does not start a live session. For installer changes, also run `zsh -n Bridge/install-bridge.sh` and `python3 -m unittest Deploy.test_installer -q` on a Mac.

## Review the interface

- Keep the transcript in its own scroll region above the fixed controls. Render text with text nodes and clear it on reload or a new session. Keep Mute/Unmute prominent, End separate and Settings in the header.
- Preserve the `idle`, `connecting`, `live`, `muted` and `ending` transitions. Check acknowledgement, interruption, duplicate results and cleanup after a disconnect.
- Preserve `jarvis-voice-token` and `jarvis-voice-client-id` for existing pairings. Keep the `jarvis-theme` preference separate. Never publish pairing data, session URLs or transcripts.
- Test light, dark and system themes, keyboard focus, Escape in Settings, reduced motion and small landscape screens. Simulate failed pairing and denied microphone access. Verify microphone input and speaker playback separately on a device.

## Deployment

The [default private deployment](../docs/DEPLOYMENT.md#3-enable-deployment-and-test-staging) installs a snapshot of the demo. Stop and relaunch it to use the new revision.

On a [full installation](../docs/DEPLOYMENT.md#website-source-and-runtime), the website and Bridge have separate builds. A managed website update replaces the three assets and their build label while Bridge keeps running. Verify the served build ID, refresh the site on its usual origin and check any embedded view. A UI-only release should preserve existing pairing and the Bridge process.
