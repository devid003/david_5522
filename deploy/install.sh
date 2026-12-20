#!/usr/bin/env bash
# Devinity VPS installer (Ubuntu/Debian). Run as root:
#   curl -fsSL https://raw.githubusercontent.com/devid003/david_5522/main/deploy/install.sh | bash
set -euo pipefail
DIR=/opt/devinity
echo "==> Installing Docker and git"
apt-get update -qq && apt-get install -y -qq git curl ca-certificates cron > /dev/null
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
if ! swapon --show | grep -q .; then                     # a little swap so big videos don't run out of memory
  echo "==> Adding 4 GB swap"
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi
if command -v ufw >/dev/null; then ufw allow 22/tcp >/dev/null; ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null; fi
# Oracle Cloud's Ubuntu blocks every port but SSH with iptables: open 80 and 443 and keep it after reboot
if command -v iptables >/dev/null && iptables -S INPUT 2>/dev/null | grep -q "reject-with icmp-host-prohibited"; then
  echo "==> Opening ports 80 and 443 (Oracle Cloud firewall)"
  for p in 443 80; do iptables -C INPUT -p tcp --dport $p -m state --state NEW -j ACCEPT 2>/dev/null || iptables -I INPUT 6 -p tcp --dport $p -m state --state NEW -j ACCEPT; done
  command -v netfilter-persistent >/dev/null && netfilter-persistent save >/dev/null 2>&1 || true
fi
echo "==> Getting the code"
if [ -d "$DIR/.git" ]; then git -C "$DIR" fetch -q && git -C "$DIR" reset -q --hard origin/main
else git clone -q https://github.com/devid003/david_5522 "$DIR"; fi
cd "$DIR/deploy"
if [ ! -f .env ]; then
  cp env.example .env && chmod 600 .env
  echo
  echo "!!  Now fill in $DIR/deploy/.env  (nano $DIR/deploy/.env)"
  echo "!!  Copy the values from Render -> Environment, set DOMAIN and PUBLIC_URL, then run this installer again."
  exit 0
fi
grep -q '^DOMAIN=devinity.example.com' .env && { echo "Set DOMAIN in .env first (nano $DIR/deploy/.env)"; exit 1; }
echo "==> Starting (first build takes a few minutes)"
if grep -q '^VIDEO_WORKER=help' .env; then
  # Teamwork: this VPS makes one video at a time; when it's busy or off, GitHub makes the rest.
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=github/' .env || echo CLIPPER_RUNNER=github >> .env
  grep -q '^WORKERS=' .env && sed -i 's/^WORKERS=.*/WORKERS=1/' .env || echo WORKERS=1 >> .env
  export COMPOSE_PROFILES=video
elif grep -q '^VIDEO_WORKER=1' .env; then
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=local/' .env || echo CLIPPER_RUNNER=local >> .env
  grep -q '^HAND_OVER_AFTER=' .env || echo HAND_OVER_AFTER=0 >> .env      # all videos here: no GitHub to hand over to
  export COMPOSE_PROFILES=video
else
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=github/' .env || echo CLIPPER_RUNNER=github >> .env
fi
docker compose up -d --build
echo "==> Auto-update every 5 minutes (when new code is pushed)"
cat > /usr/local/bin/devinity-update <<'UP'
#!/usr/bin/env bash
cd /opt/devinity || exit 0
git fetch -q origin main || exit 0
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
git reset -q --hard origin/main && cd deploy
grep -qE '^VIDEO_WORKER=(1|help)' .env && export COMPOSE_PROFILES=video
docker compose up -d --build >> /var/log/devinity-update.log 2>&1
UP
chmod +x /usr/local/bin/devinity-update
( crontab -l 2>/dev/null | grep -v devinity-update; echo "*/5 * * * * /usr/local/bin/devinity-update" ) | crontab -
docker image prune -f >/dev/null || true
echo
echo "✅ Done. Open https://$(grep '^DOMAIN=' .env | cut -d= -f2)  (HTTPS may take a minute the first time)"
echo "   Logs:  cd $DIR/deploy && docker compose logs -f web worker"
