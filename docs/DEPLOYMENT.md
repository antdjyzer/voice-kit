# Give this installation its own staging and production

Start from a **fresh Git clone** of the kit. Run on a dedicated Mac under the adopter's own login. The distribution carries a [workflow template](../Deploy/github/voice-kit.yml). The setup script copies it into the new repository as `.github/workflows/voice-kit.yml`. Future workflow edits belong in that active file. The distribution has no connection to the new runner.

| Event | Checks | Local effect when enabled |
| --- | --- | --- |
| Pull request, tag or manual workflow run | GitHub-hosted | None |
| Push to any branch except main | GitHub-hosted | Replace the single staging slot after success |
| Push to main | GitHub-hosted | Replace production after success |
| Failed checks | Failed | Keep the installed revision |

Staging and production are separate installation directories and deployment concurrency groups. They do not require GitHub Environments. The last successful eligible feature deployment wins the shared staging slot. A branch push can deploy even while its pull request is open. Only trusted maintainers should have write access. Protect main with review and the offline check where available. Merging a reviewed change runs tests on the resulting main commit.

## 1. Create a private copy

Prerequisites are Git, Homebrew and the GitHub CLI (`brew install gh`). Sign into your own account with `gh auth login` and check `gh api user --jq .login`. The CLI needs permission to create private repositories and push workflows. For a CLI OAuth login add workflow permission with `gh auth refresh -h github.com -s workflow` if needed.

From the root of the fresh clone run the following, choosing a new name and an unused sibling directory.

```sh
bash Deploy/github/create.sh my-voice
cd ../my-voice
gh repo view --json nameWithOwner,visibility
gh run list --limit 3
```

The script exports the committed source, starts a new Git history and pushes main. The source remote stays unchanged. If the initial push fails after repository creation, resolve the permission issue and run `git push -u origin main` from the new directory. Confirm GitHub Actions is enabled and the offline job passes. Hosted minutes can incur charges.

## 2. Register the local worker

Only do this in the adopter's private copy. A self-hosted runner executes repository code with the login user's access. Anyone who can modify a workflow can bypass workflow conditions. Use a dedicated trusted host, keep the repo private, restrict writers and never run untrusted pull request code on it. The two slots share an OS account and are not a security boundary.

```sh
bash Deploy/github/runner.sh
gh api 'repos/{owner}/{repo}/actions/runners' --jq '.runners[] | [.name,.status]'
```

The installer uses Homebrew for Python 3.12, Node 22, OpenSSL 3 and uv. It checks the GitHub runner archive against its release digest, registers a repository worker labelled `voice-kit` and starts its login service. The Mac must be online and logged in. Keep the runner directory and all tokens outside Git. For service controls see [GitHub's runner guide](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/configure-the-application).

## 3. Enable deployment and test staging

Run in the new repo after the worker reports online. The first push already ran CI with deployment disabled.

```sh
gh variable set VOICE_STACK --body website
gh variable set VOICE_DEPLOY --body enabled
git switch -c test/first-install
git commit --allow-empty -m "Check staging installation"
git push -u origin HEAD
gh run list --branch test/first-install
```

Watch the matching run in Actions. After it passes, run on the Mac from your checkout.

```sh
python3.12 -m Deploy.website status staging
python3.12 -m Deploy.website run staging
```

The worker installs the tested website, bridge sources, shared policy and admin editor under the login user's Library/Application Support/VoiceKit directory. It runs a mocked session test before switching the current release. Each launch opens a tool-free loopback website on a random port with fresh pairing. Enter a provider key privately to talk. Installing a release does not start a paid session or restart an existing demo. Stop and relaunch to load an update. Edit policy in a branch, never inside installed releases.

## 4. Promote a reviewed change

Make a real change on the staging branch, push it and verify staging. Merge the reviewed pull request into main. An empty test commit alone has no file diff for a pull request. After main passes, check production independently.

```sh
python3.12 -m Deploy.website status production
python3.12 -m Deploy.website run production
```

To pause deployment set `gh variable set VOICE_DEPLOY --body disabled` and check for already queued jobs. To restore the previous website release run `python3.12 -m Deploy.website rollback staging` or substitute `production`, then relaunch. Revert the faulty commit in Git for a lasting fix. Releases remain on disk. Preserve current and previous targets when cleaning up. To retire the worker, stop and uninstall its service with `./svc.sh stop` and `./svc.sh uninstall` from `~/.voice-kit-runner`, then remove the runner in GitHub Settings.

## 5. Optional full stack for the local agent

Keep website mode until the operator's agent has provisioned and verified the Mac services. Set VOICE_DEPLOY to disabled before changing modes. The existing [staging](../Deploy/staging.py) and [production](../Deploy/production.py) installers update an established installation. They manage the website, Bridge, Echo adapter and owner relay. Android builds, physical speaker routing and network admin remain separate.

The agent supplies the host, DNS, TLS, proxy, provider permissions, Keychain entries, OpenClaw or an adapted transport, and any Home Assistant mapping. Review the example domains, runtime paths, launchd configuration and [access boundaries](architecture-app/context.md#access-review). Verify runner access to the login Keychain. Staging needs the existing production Echo Python environment, adapter token and Bridge TLS files. It can perform real actions. Separate credentials and resources wherever isolation is needed.

After provisioning, set the repository variable VOICE_HOST to the local service address and VOICE_STACK to full. Re-enable deployment, push a trusted branch first and inspect `python3.12 -m Deploy.staging status` before merging. Check `python3.12 -m Deploy.production status` after main. For full services use a reviewed revert and the service recovery procedures in the deployment modules. Website pointer rollback applies only to website mode.

## Website source and runtime

Edit [Website/public](../Website/public/) for direct and embedded clients. The default `VOICE_STACK=website` mode uses the demo and identifies the installed release by Git commit. Use `python3.12 -m Deploy.website status staging` or substitute `production` to check it.

In `VOICE_STACK=full`, the website and Bridge each have a build ID. The [website build](../Deploy/components.py) includes three public assets, the [offline browser replay](../Website/test_web_responses.js) and a generated `build.json`. Only the three assets and the build label go into the installed Bridge's `web/` directory. Edit the source files in the checkout, never this generated runtime copy.

1. Run the [website checks](../Website/README.md#test-changes-offline). For manual builds, use `python3 -m Deploy build website` and `python3 -m Deploy build bridge`. Stage and test each returned ID with `python3 -m Deploy stage COMPONENT BUILD_ID` and `python3 -m Deploy test COMPONENT BUILD_ID`.
2. To preview the two tested builds together, run `python3 -m Deploy preview bridge BRIDGE_ID --website-build WEBSITE_ID`. Keep the pairing URL private. Starting a voice session can use real provider and reader credentials. Stop with Ctrl-C.
3. Verify staging before promoting to main. Compare the full `build_id` served at `/build.json` with `builds.website` from `python3 -m Deploy.staging status` or `python3 -m Deploy.production status`. For a manual installation, check the website's `live.build_id` in `python3 -m Deploy status`. The on-screen label shows only the last eight characters and the build time.
4. For a website-only update on a provisioned host, use the tested website build. Check `/health`, compare served assets with the build and confirm that the Bridge process and backend files stayed unchanged. The raw installer's `--web-only` option copies assets without updating the managed build label or receipt.
