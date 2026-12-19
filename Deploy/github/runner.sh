#!/bin/bash
# Run as the logged-in Mac user on a dedicated trusted host.
set -euo pipefail
umask 077
[[ $(uname -s) == Darwin ]] || { echo 'macOS required'; exit 1; }
test -f .github/workflows/voice-kit.yml
repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
owner=$(gh api user --jq .login)
[[ "$repo" == "$owner/"* && $(gh api "repos/$repo" --jq '.private and .permissions.admin') == true ]] || exit 1
dir="$HOME/.voice-kit-runner"
[[ ! -e "$dir/.runner" ]] || { echo 'Runner already registered. Use ./svc.sh status in the runner directory.'; exit 1; }
case $(uname -m) in
  arm64) arch=arm64 ;;
  x86_64) arch=x64 ;;
  *) exit 2 ;;
esac
brew install python@3.12 node@22 openssl@3 uv
mkdir -p "$dir"
cd "$dir"
asset=$(gh api repos/actions/runner/releases/latest --jq ".assets[] | select(.name | startswith(\"actions-runner-osx-$arch-\")) | [.browser_download_url,.digest] | @tsv")
read -r url digest <<< "$asset"
[[ "$url" == https://github.com/actions/runner/releases/download/* && "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
curl -fsSL "$url" -o runner.tar.gz
echo "${digest#sha256:}  runner.tar.gz" | shasum -a 256 -c -
tar -xzf runner.tar.gz
export PATH="$(brew --prefix node@22)/bin:$(brew --prefix openssl@3)/bin:$PATH"
registration=$(gh api --method POST "repos/$repo/actions/runners/registration-token" --jq .token)
ACTIONS_RUNNER_INPUT_TOKEN="$registration" ./config.sh --unattended --url "https://github.com/$repo" --name voice-kit-mac --labels voice-kit
unset registration
./svc.sh install
./svc.sh start
./svc.sh status
echo "Worker installed. Review access before enabling with gh variable set VOICE_DEPLOY --body enabled --repo $repo"
