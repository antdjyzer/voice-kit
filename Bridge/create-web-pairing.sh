#!/bin/zsh
set -euo pipefail

runtime_dir="$HOME/Library/Application Support/Jarvis/Bridge"
if (( $# == 0 )); then
  if [[ -n "${JARVIS_PUBLIC_URL:-}" ]]; then
    base_url="$JARVIS_PUBLIC_URL"
  elif [[ -f "$runtime_dir/public-url" ]]; then
    base_url="$(<"$runtime_dir/public-url")"
  else
    echo "Set JARVIS_PUBLIC_URL or create $runtime_dir/public-url" >&2
    exit 2
  fi
  if [[ "$base_url" != https://* ]]; then
    echo "Jarvis public URL must use HTTPS" >&2
    exit 2
  fi
  base_url="${base_url%/}/"
elif (( $# == 1 )) && [[ "$1" == --direct ]]; then
  network_interface="$(/sbin/route -n get default 2>/dev/null | /usr/bin/awk '/interface:/{print $2; exit}')"
  lan_ip="$(/usr/sbin/ipconfig getifaddr "$network_interface")"
  base_url="https://$lan_ip:18766/"
else
  echo "Usage: $0 [--direct]" >&2
  exit 2
fi
code="$(/usr/bin/openssl rand -hex 12)"
expires="$(($(date +%s) + 900))"

/usr/bin/printf '{"code":"%s","expires":%s}\n' "$code" "$expires" > "$runtime_dir/web-pairing.json"
chmod 600 "$runtime_dir/web-pairing.json"

echo "$base_url#pair=$code"
