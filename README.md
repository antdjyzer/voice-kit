# Jarvis Voice Kit

**Start with the website.** Talk to Jarvis, interrupt a reply and ask a follow-up. All you need is a Mac or Linux desktop with Python 3.12, a browser with microphone access and an OpenAI API key with access to the [configured live model](Shared/voice/models.json).

## 1. Try the website

Download or clone this repository. Open a terminal in its root directory and run this command. The demo uses the Python standard library.

```sh
python3 Bridge/demo.py
```

1. Enter your OpenAI API key at the hidden terminal prompt, or supply it through `OPENAI_API_KEY`. Live audio goes to OpenAI and may incur charges.
2. The [website](Website/) opens automatically. If it doesn't, open the local URL printed in the terminal on the same computer.
3. In **Settings**, paste the temporary **pairing token** from the terminal and save. Keep your API key out of the browser.
4. Start a conversation and allow microphone access. Try “Explain how a heat pump works.” Interrupt with “Can you give me the short version?”

The demo binds to loopback and disables tools. It works without Home Assistant, an agent or extra hardware. Stop with Ctrl-C. Server state is temporary. Clear site storage to remove browser pairing data and use a fresh token each time you launch.

**No API key yet?** The admin panel and architecture map work offline. Agents can [verify the website with a mocked session](AGENTS.md).

The [Website folder](Website/) contains the [browser client](Website/public/) and its tests. [Bridge](Bridge/) serves the client and handles pairing and authenticated requests. A full installation can update the website independently of the backend.

## Set up your own private deployment

From a clean clone with GitHub CLI authenticated, run `bash Deploy/github/create.sh my-voice` to create your own private repository with GitHub Actions. [Set up the Mac worker and test staging](docs/DEPLOYMENT.md) before enabling deployment. Passing branch pushes install to **staging**. Passing pushes to **main** install to **production**. The website can run without any of this setup.

## 2. Open the admin panel

In another terminal at the repository root, run the following command or double-click **Jarvis Admin.command** on macOS.

```sh
python3 -m Admin.server
```

Choose **Prompts → Preview assembled startup instructions**. The demo uses the Household profile with tools disabled. Saving edits changes files in [Shared/voice](Shared/voice) in this checkout. Save personal settings only in a private repository or an unpushed local copy. Keep the editor URL private and restart the demo to load changes. Ctrl-C stops the editor.

## 3. Explore the architecture

Open [the interactive map](docs/architecture-app/index.html) from the downloaded checkout. Select **Browser** and follow a calendar read, a light command or a longer agent job. The [system walkthrough](docs/architecture-app/context.md) explains how the full bridge authenticates devices, routes commands and delivers results after a conversation ends.

## 4. Plan Home Assistant and Hermes integration

The [full website bridge](Bridge/jarvis_voice_bridge.py) is separate from the demo. For Home Assistant, review the [room mappings](Shared/light_commands.py) and bridge routes, configure your own HA_URL and HA_TOKEN privately, then test with one dedicated light.

The included agent transport targets OpenClaw. **Hermes requires a new adapter.** Follow the [Hermes integration notes](docs/architecture-app/context.md#bringing-hermes) and test the handoff with a fake backend before enabling actions. See [tool development](docs/ADDING-A-TOOL.md) and [cached reads](docs/fast-tools.md).

The full service scripts are macOS deployment examples. They assume Keychain, launchd, TLS and an existing agent. Reserved example addresses, example room mappings, London time and sample profiles need review. Automatic deployment is opt-in in your own copy. Keep real credentials, personal prompts and device assignments outside any shared history.

**Before enabling live tools**, review [who can hear results and what authority the gateway requests](docs/architecture-app/context.md#access-review). The sample household and guest profiles permit calendar reads. Disable these in Admin before connecting private calendars unless that access is intentional.

## 5. Add optional clients

- For Echo use Python 3.12, a virtual environment and `python -m pip install -r Echo/requirements.txt`. Run `python Echo/run_regressions.py`. A separate audio controller is needed for hardware.
- Android/build.py expects JDK 17, Android SDK 35 and build tools 35.0.0. Set JAVA_HOME and ANDROID_HOME. Review signing and provisioning before building. Supply your own certificates and proxy address.

## Add or extend a tool

Start with two requests that sound alike but need different behaviour.
For example, a new timetable tool might answer “What's my first lesson
tomorrow?” while “What have I got on tomorrow?” stays with `family_calendar`.

1. [Choose the route](docs/ADDING-A-TOOL.md#choose-the-route).
   Extend a tool when the same permission and source cover the feature.
   Give a new data source or action its own access and retry rules.
2. [Add evals](docs/ADDING-A-TOOL.md#add-routing-evals) for the new request,
   the closest existing request and a case where nothing should run.
   Test the underlying result with a fake source.
3. [Choose the prompt](docs/ADDING-A-TOOL.md#which-prompts-to-edit).
   GPT Live decides whether to delegate. Luna chooses a function and
   arguments. Both see the enabled descriptions in [tools.json](Shared/voice/tools.json).
4. [Wire both paths](docs/ADDING-A-TOOL.md#implement-the-change).
   The website and embed use Bridge. Echo and Android use the adapter.
   Check that a disabled profile can neither see nor invoke the tool.
5. [Test each seam](docs/ADDING-A-TOOL.md#test-each-seam) and run the
   [offline checks](AGENTS.md#full-offline-suite). Compare old and new cases across
   tools. Report provider, generated speech and device checks separately.

The [full guide](docs/ADDING-A-TOOL.md) includes a change template, a
copyable eval and checks for duplicate calls, retries and result delivery.

## Going further

Use the [agent checklist](AGENTS.md) for offline tests and deployment preparation.

## Licence

Released under the [MIT License](LICENSE).
