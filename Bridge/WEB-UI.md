# Jarvis browser interface

The phone/browser client lives in `Bridge/web/`. It is plain HTML, CSS and JavaScript, with no external fonts, dependencies or analytics. The bridge serves each asset with `Cache-Control: no-store` and its existing CSP.

## Appearance changes

1. Inspect the current worktree diff. Preserve the backend and any unrelated voice fixes.
2. Edit `web/index.html` for layout/styles, `web/app.js` for presentation state, and `web/manifest.webmanifest` for launch appearance. Preserve `jarvis-voice-token` and `jarvis-voice-client-id`; changing storage keys would lose existing pairing.
3. Keep voice state explicit (`idle`, `connecting`, `live`, `muted`, `ending`). Preserve the Responses tool loop, result acknowledgement and cleanup semantics. Render transcript data using text nodes, not HTML.
4. Check light/dark/system themes, keyboard focus and Escape on the settings dialog, reduced motion, narrow/short mobile screens and desktop. Exercise pairing, start, mute/unmute, streamed transcripts, end/cleanup, errors and denied microphone permission with a simulated transport. Distinguish these checks from physical microphone/speaker acceptance.
5. Run `node --check Bridge/web/app.js`, `zsh -n Bridge/install-bridge.sh`, and `python3 Bridge/run_delegation_tests.py` from the repository root. The delegation suite covers the browser tool loop as well as Bridge endpoints.
6. Back up the installed `~/Library/Application Support/Jarvis/Bridge/web/` assets, then run `./Bridge/install-bridge.sh --web-only`. This updates only the three web assets without restarting the service, accessing credentials, or copying backend code. Use the full installer only when backend deployment is actually intended.
7. Compare source, installed and trusted-HTTPS assets byte-for-byte. Check `/health` and confirm the service PID/backend hash are unchanged. Inspect browser renders from the deployed canonical origin, not only local HTML.

The named LAN/WireGuard address is kept in the private Bridge `public-url` file. Users only need to refresh; appearance updates do not require new pairing.
The visible build label comes from `/build.json`, generated for each managed
website artifact. Keep the label tied to that artifact and preserve the
`jarvis-voice-token` storage key through UI changes.

Appearance preference is stored as `jarvis-theme`, separate from credentials. Settings contain technical setup/diagnostics; the main screen stays focused on voice. The conversation view clears on reload or a new session; it is not a persistent chat-history browser.

## Transcript-first layout

Keep the transcript permanently visible in its own scroll region, with a non-scrolling bottom control dock. Mute/Unmute is the primary labelled 96px-high target (80px on short landscape screens); End remains separate and Settings stays in the header. Use plain functional copy. Preserve this hierarchy in future design changes.
