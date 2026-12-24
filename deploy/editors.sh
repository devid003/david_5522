#!/usr/bin/env bash
# Turn on the editors' website on its own address:  bash editors.sh my-editors.duckdns.org
set -euo pipefail
cd "$(dirname "$0")"
D=$(echo "${1:-}" | sed 's#^https\?://##; s#/.*##' | tr 'A-Z' 'a-z')
[[ "$D" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { echo "Use it like this:  bash editors.sh my-editors.duckdns.org"; exit 1; }
[ -f .env ] || { echo "Run install.sh first."; exit 1; }
MAIN=$(grep '^DOMAIN=' .env | tail -1 | cut -d= -f2 | tr -d '"')
[ "$D" != "$MAIN" ] || { echo "That is the main website's address. Use a new one."; exit 1; }
A=$(getent ahostsv4 "$D" | awk 'NR==1{print $1}' || true); B=$(getent ahostsv4 "$MAIN" | awk 'NR==1{print $1}' || true)
[ -n "$A" ] && [ "$A" = "$B" ] || { echo "$D doesn't point to this server yet. Set its IP on duckdns.org to the same one as $MAIN, wait a minute, then run this again."; exit 1; }
[ -z "$(tail -c1 .env)" ] || echo >> .env
sed -i '/^EDITOR_DOMAIN=/d' .env && echo "EDITOR_DOMAIN=$D" >> .env
grep -qE '^VIDEO_WORKER=(1|help|lite)' .env && export COMPOSE_PROFILES=video
docker compose up -d --build editors caddy
docker compose restart caddy > /dev/null
echo "Waiting for the website..."
for i in $(seq 1 40); do curl -fs --max-time 5 "https://$D/health" >/dev/null 2>&1 && { echo "✅ Ready: https://$D   Your side: https://$D/owner"; exit 0; }; sleep 3; done
echo "It is started, but https://$D doesn't answer yet. Send this:"; docker compose logs --tail 25 editors caddy
