#!/bin/zsh
set -euo pipefail

token="$(/usr/bin/security find-generic-password -w \
  -s ai.openclaw.jarvis-voice-bridge -a client-token)"

echo "Jarvis voice bridge addresses:"
ifconfig | awk '
  /^[a-z0-9]+:/ { iface=$1; sub(":", "", iface) }
  /inet / && $2 != "127.0.0.1" { print "  http://" $2 ":18765  (" iface ")" }
'
echo
echo "Pairing token (enter directly into the website; do not send in chat):"
echo "$token"
