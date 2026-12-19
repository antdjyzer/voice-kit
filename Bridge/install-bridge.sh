#!/bin/zsh
set -euo pipefail

service="ai.openclaw.jarvis-voice-bridge"
account="client-token"
repo_dir="${0:A:h:h}"
source_web="$repo_dir/Website/public"
web_assets=(index.html app.js manifest.webmanifest)
source_plist="$repo_dir/Bridge/com.ai.openclaw.jarvis-voice-bridge.plist"
target_plist="$HOME/Library/LaunchAgents/com.ai.openclaw.jarvis-voice-bridge.plist"
runtime_dir="$HOME/Library/Application Support/Jarvis/Bridge"
tls_dir="$runtime_dir/tls"

install_web_assets() {
  local asset
  for asset in "${web_assets[@]}"; do
    cp "$source_web/$asset" "$runtime_dir/web/.$asset.next"
    mv -f "$runtime_dir/web/.$asset.next" "$runtime_dir/web/$asset"
  done
}

mode="${1:-}"
if [[ $# -gt 1 || ( -n "$mode" && "$mode" != "--web-only" && "$mode" != "--bridge-only" ) ]]; then
  echo "Usage: $0 [--web-only|--bridge-only]" >&2
  exit 1
fi
# A standalone Bridge artifact has no website. Check full installs before changing the host.
if [[ "$mode" != "--bridge-only" ]]; then
  if [[ -L "$repo_dir/Website" || -L "$source_web" ]]; then
    echo "Website assets must be inside the checkout." >&2
    exit 1
  fi
  for asset in "${web_assets[@]}"; do
    if [[ ! -f "$source_web/$asset" || -L "$source_web/$asset" ]]; then
      echo "Missing or invalid website asset: $source_web/$asset" >&2
      exit 1
    fi
  done
fi
if [[ "$mode" == "--web-only" ]]; then
  if [[ ! -d "$runtime_dir/web" ]]; then
    echo "Install the bridge before updating its web assets." >&2
    exit 1
  fi
  install_web_assets
  echo "Jarvis web assets updated. Bridge and active sessions left running."
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/Jarvis" "$runtime_dir" "$tls_dir"
if ! /usr/bin/security find-generic-password -w -s "$service" -a "$account" >/dev/null 2>&1; then
  if [[ "$mode" == "--bridge-only" || -f "$runtime_dir/jarvis_voice_bridge.py" ]]; then
    echo "Existing bridge pairing token is unavailable; refusing to rotate it during an update." >&2
    exit 1
  fi
  token="$(/usr/bin/openssl rand -hex 32)"
  /usr/bin/security add-generic-password -U -s "$service" -a "$account" -w "$token" >/dev/null
fi

mkdir -p "$runtime_dir/voice/prompts"
cp "$repo_dir/Shared/voice/"*.json "$repo_dir/Shared/voice/"*.py "$runtime_dir/voice/"
for folder in . profiles tools; do
  mkdir -p "$runtime_dir/voice/prompts/$folder"
  cp "$repo_dir/Shared/voice/prompts/$folder/"*.md "$runtime_dir/voice/prompts/$folder/"
done
cp "$repo_dir/Bridge/jarvis_voice_bridge.py" "$runtime_dir/jarvis_voice_bridge.py"
cp "$repo_dir/Bridge/light_commands.py" "$runtime_dir/light_commands.py"
cp "$repo_dir/Bridge/voice_jobs.py" "$runtime_dir/voice_jobs.py"
cp "$repo_dir/Shared/calendar_today.py" "$runtime_dir/calendar_today.py"
mkdir -p "$runtime_dir/readers/calendar"
cp "$repo_dir/Shared/readers/calendar/icloud-caldav.py" "$runtime_dir/readers/calendar/"
cp "$repo_dir/Shared/readers/calendar/requirements.lock" "$runtime_dir/readers/calendar/"
/opt/homebrew/bin/uv venv --python 3.12.12 "$runtime_dir/.venv"
/opt/homebrew/bin/uv pip install --python "$runtime_dir/.venv/bin/python" -r "$runtime_dir/readers/calendar/requirements.lock"
cp "$repo_dir/Shared/fast_home.py" "$runtime_dir/fast_home.py"
if [[ "$mode" != "--bridge-only" ]]; then
  mkdir -p "$runtime_dir/web"
  install_web_assets
fi
network_interface="$(/sbin/route -n get default 2>/dev/null | /usr/bin/awk '/interface:/{print $2; exit}')"
lan_ip="$(/usr/sbin/ipconfig getifaddr "$network_interface")"
/usr/bin/python3 "$repo_dir/Bridge/bridge_tls.py" "$tls_dir" "$lan_ip"
python3 -c 'import sys,pathlib,html; print(pathlib.Path(sys.argv[1]).read_text().replace("__HOME__",html.escape(str(pathlib.Path.home()))))' "$source_plist" > "$target_plist"
launchctl bootout "gui/$UID/com.ai.openclaw.jarvis-voice-bridge" >/dev/null 2>&1 || true
bootstrapped=0
for attempt in 1 2 3 4; do
  if launchctl bootstrap "gui/$UID" "$target_plist"; then
    bootstrapped=1
    break
  fi
  sleep 1
done
if (( ! bootstrapped )); then
  echo "Bridge LaunchAgent could not be loaded after four attempts." >&2
  exit 1
fi
launchctl kickstart -k "gui/$UID/com.ai.openclaw.jarvis-voice-bridge"
echo "Jarvis Voice Bridge installed."
echo "Pairing token remains in macOS Keychain: $service / $account"
echo "Web setup: http://$lan_ip:18765/"
echo "Secure voice: https://$lan_ip:18766/"
