#!/bin/bash
# Run from the distribution root. Never change its origin.
set -euo pipefail
name=${1:?Pass a new repository name}
[[ "$name" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || exit 2
owner=$(gh api user --jq .login)
repo="$owner/$name"
dest="../$name"
[[ ! -e "$dest" ]] || { echo "Destination exists: $dest"; exit 1; }
git ls-files --error-unmatch Deploy/github/voice-kit.yml >/dev/null
mkdir "$dest"
git archive HEAD | tar -xf - -C "$dest"
cd "$dest"
mkdir -p .github/workflows
cp Deploy/github/voice-kit.yml .github/workflows/voice-kit.yml
git init -q -b main
git config commit.gpgsign false
git add .
git -c user.name='Voice Kit' -c user.email='maintainer@example.invalid' commit -qm 'Initial voice installation'
gh repo create "$repo" --private --source=. --remote=origin
[[ $(gh api "repos/$repo" --jq .private) == true ]]
git remote set-url origin "https://github.com/$repo.git"
git config credential.https://github.com.helper ''
git config --add credential.https://github.com.helper '!gh auth git-credential'
git push -u origin main
echo "Created private $repo. Next: cd $dest && bash Deploy/github/runner.sh"
