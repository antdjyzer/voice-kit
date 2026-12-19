# Install and verify locally

## Start with the website

Use a fresh checkout and Python 3.12. From the root, verify the website session offline with a mocked provider. This needs only the standard library.

```sh
python3 -m unittest discover -s Bridge -p test_demo.py -q
```

For a live trial, have the user run `python3 Bridge/demo.py` in a private desktop terminal and follow [the website quick start](README.md#1-try-the-website). The terminal prints a pairing token. Never capture that output in chat or request the user's key. A mocked test does not verify live audio.

For the editor, run `python3 -m unittest Admin.test_server -q` then launch `python3 -m Admin.server` on the user's desktop. Keep the admin URL private. Headless agents should run tests and report the desktop commands.

Next explore the offline architecture map, review Home Assistant mappings and plan the Hermes transport if needed. Android and Echo hardware are optional.

## Website changes

Edit the [browser client](Website/public/) and follow its [offline checks](Website/README.md#test-changes-offline). Use the default Bridge suite in a checkout to cover both components. Reserve `--bridge-only` for a standalone Bridge build. A managed website release has a separate [build and verification process](docs/DEPLOYMENT.md#website-source-and-runtime).

## Private CI and deployment

For a requested installation follow [the deployment guide](docs/DEPLOYMENT.md). Confirm the adopter's GitHub identity and use a fresh clone. Create their independent private repo with Deploy/github/create.sh. Run Deploy/github/runner.sh only on their designated Mac in the new repo. Verify staging first. The active workflow is .github/workflows/voice-kit.yml in that repo. Keep certificates, keys and host settings local. Full mode requires site-specific provisioning by the local agent.

## Add or update a tool

Start with the [development guide](docs/ADDING-A-TOOL.md). Write [routing cases](docs/ADDING-A-TOOL.md#add-routing-evals) for the new behaviour and its nearest existing request. Use the [test matrix](docs/ADDING-A-TOOL.md#test-each-seam) to verify permissions, dispatch, delivery and recovery on both transports. The demo disables tools. Run offline tests with synthetic data before considering any live checks.

## Full offline suite

From the root, run the following offline checks with Node 22 and OpenSSL 3 on PATH. Use the same isolated virtual environment for Echo and Android proxy tests. Run python3 -m venv .venv then source .venv/bin/activate and python -m pip install -r Echo/requirements.txt.

```sh
python3 -m unittest Admin.test_server -q
python3 Bridge/run_delegation_tests.py
python3 Echo/run_regressions.py
python3 -m unittest discover -s Bridge -p test_demo.py -q
JARVIS_FAST_TOOLS_CONFIG=off PYTHONPATH=Shared:Bridge python3 -m unittest discover -s Shared/fast_tools/tests -q
python3 -m unittest discover -s Android -q
node --check Admin/app.js
node --check Website/public/app.js
node --check Website/live_voice_smoke.js
python3 -m unittest discover -s Deploy -p 'test_*.py' -q
```

Report skipped hardware and provider tests explicitly. Never run live probes, provision devices, install services or edit Keychain as part of offline setup. For a requested live deployment, identify the target and review all host, certificate and permission mappings first. Render __HOME__ in plist templates and Echo/relay-automation.js with the target home directory outside the checkout. The bridge installer renders its own plist. Keep network admin behind authenticated private access.

Use synthetic fixtures. Before sharing edits inspect staged filenames and content including profiles, domains and fixture data. Run gitleaks on the export. Never commit local builds, logs, pairing links or private configuration.
For optional hardware operations set ANDROID_SERIAL for USB pairing and ECHO_DEVICE_ID for staging route changes. Replace the example controller directory, host addresses and sample credentials locally before deployment.
