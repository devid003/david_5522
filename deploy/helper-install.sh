#!/usr/bin/env bash
# Devinity VIDEO HELPER installer (Ubuntu 24.04). Turns a spare server (e.g. Contabo) into a video maker for the site.
# Run as root:  curl -fsSL https://raw.githubusercontent.com/devid003/david_5522/main/deploy/helper-install.sh | bash
set -euo pipefail
DIR=/opt/devinity
SITE_DEFAULT="https://davedevid.duckdns.org"
echo "==> Installing Docker, git and the SSH guard"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq < /dev/null && apt-get install -y -qq git curl ca-certificates cron fail2ban > /dev/null < /dev/null
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh < /dev/null
if ! swapon --show | grep -q .; then
  echo "==> Adding 4 GB swap"
  fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi
mkdir -p /etc/fail2ban/jail.d
printf '[sshd]\nenabled = true\nbackend = systemd\nmaxretry = 5\nfindtime = 10m\nbantime = 1h\nbantime.increment = true\nbantime.maxtime = 1w\n' > /etc/fail2ban/jail.d/devinity.conf
systemctl enable --now fail2ban >/dev/null 2>&1 || true
systemctl restart fail2ban >/dev/null 2>&1 || true
echo "==> Firewall: only SSH can come in (this server has no website to open)"
printf 'net.ipv4.tcp_syncookies = 1\nnet.ipv4.tcp_max_syn_backlog = 8192\nnet.core.somaxconn = 8192\nnet.core.netdev_max_backlog = 5000\nnet.ipv4.tcp_fin_timeout = 15\nnet.netfilter.nf_conntrack_max = 262144\nnet.ipv4.tcp_synack_retries = 2\nnet.ipv4.conf.all.accept_redirects = 0\n' > /etc/sysctl.d/90-devinity-shield.conf
sysctl -q --system >/dev/null 2>&1 || true
command -v ufw >/dev/null || apt-get install -y -qq ufw > /dev/null 2>&1 < /dev/null || true
SSHP=$({ sshd -T 2>/dev/null || /usr/sbin/sshd -T 2>/dev/null || true; } | awk '$1=="port"{print $2}' | sort -u)
if command -v ufw >/dev/null && ufw allow 22/tcp >/dev/null 2>&1; then      # SSH is allowed BEFORE the firewall turns on
  for p in $SSHP; do ufw allow "$p"/tcp >/dev/null 2>&1 || true; done
  ufw default deny incoming >/dev/null 2>&1 && ufw default allow outgoing >/dev/null 2>&1 && ufw --force enable >/dev/null 2>&1 || true
fi
echo "==> Getting the code"
if [ -d "$DIR/.git" ]; then git -C "$DIR" fetch -q && git -C "$DIR" reset -q --hard origin/main
else git clone -q https://github.com/devid003/david_5522 "$DIR"; fi
cd "$DIR/deploy"
if [ ! -f helper.env ]; then
  echo
  read -r -p "Website address [$SITE_DEFAULT]: " SITE < /dev/tty || true
  SITE=${SITE:-$SITE_DEFAULT}
  read -r -s -p "Paste CLIPPER_SECRET (from the main server, it won't show): " SECRET < /dev/tty; echo
  [ -n "$SECRET" ] || { echo "No secret given. Run this again."; exit 1; }
  CPUS=$(nproc)
  MEMMB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo); WM=$(( MEMMB > 2000 ? MEMMB - 900 : MEMMB * 3 / 4 ))
  W=$CPUS; BYRAM=$(( WM / 1600 )); [ "$BYRAM" -lt 1 ] && BYRAM=1; [ "$W" -gt "$BYRAM" ] && W=$BYRAM; [ "$W" -gt 8 ] && W=8; [ "$W" -lt 1 ] && W=1   # one video per CPU (4 CPU / 8 GB = 4), RAM permitting
  umask 077
  printf 'SITE_URL=%s\nCLIPPER_SECRET=%s\nWORKERS=%s\nWORKER_MEM=%sm\n' "$SITE" "$SECRET" "$W" "$WM" > helper.env
fi
if ! grep -q '^HELPER_NAME=' helper.env; then                  # the name shown on the Overview page
  case "$(hostname)" in vmi*) HN="Contabo";; *) HN="$(hostname | cut -c1-20)";; esac
  echo "HELPER_NAME=$HN video helper" >> helper.env
fi
[ -e .env ] || ln -s helper.env .env          # so plain "docker compose ..." commands know the settings (no warnings)
cat > /usr/local/bin/devinity-logs <<'LG'
#!/usr/bin/env bash
cd /opt/devinity/deploy && docker compose -p devinity-helper -f helper-compose.yml logs --tail="${1:-30}" worker
LG
chmod +x /usr/local/bin/devinity-logs
echo "==> Starting the video worker (first build takes a few minutes)"
docker compose -p devinity-helper -f helper-compose.yml --env-file helper.env up -d --build < /dev/null
cat > /usr/local/bin/devinity-helper-update <<'UP'
#!/usr/bin/env bash
cd /opt/devinity || exit 0
git fetch -q origin main || exit 0
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
# a video is being made right now: wait (up to 1 hour) so an update never cuts it off
BUSY=$(docker compose -p devinity-helper -f deploy/helper-compose.yml --env-file deploy/helper.env exec -T worker sh -c 'ls -1 /work 2>/dev/null | grep -v "^_" | wc -l' 2>/dev/null | tr -dc 0-9)
if [ "${BUSY:-0}" -gt 0 ]; then
  W=/var/lib/devinity-update-wait; [ -f $W ] || date +%s > $W
  [ $(( $(date +%s) - $(cat $W) )) -lt 3600 ] && exit 0
fi
rm -f /var/lib/devinity-update-wait
git reset -q --hard origin/main && cd deploy
docker compose -p devinity-helper -f helper-compose.yml --env-file helper.env up -d --build >> /var/log/devinity-update.log 2>&1
docker image prune -f >/dev/null 2>&1 || true
UP
chmod +x /usr/local/bin/devinity-helper-update
{ crontab -l 2>/dev/null | grep -v devinity-helper-update || true; echo "*/5 * * * * /usr/local/bin/devinity-helper-update"; } | crontab -
docker image prune -f >/dev/null < /dev/null || true
echo
echo "✅ Video helper is running. It updates itself every 5 minutes."
echo "   Check it:  devinity-logs"
