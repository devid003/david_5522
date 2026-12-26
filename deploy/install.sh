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
sed -i 's/^LITE=.*/LITE=0/' .env
if grep -q '^VIDEO_WORKER=help' .env; then
  # Teamwork: this VPS makes one video at a time; when it's busy or off, GitHub makes the rest.
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=github/' .env || echo CLIPPER_RUNNER=github >> .env
  grep -q '^WORKERS=' .env && sed -i 's/^WORKERS=.*/WORKERS=1/' .env || echo WORKERS=1 >> .env
  export COMPOSE_PROFILES=video
elif grep -q '^VIDEO_WORKER=lite' .env; then
  # Light helper: the strong servers make the videos; this VPS edits one small share of a video at a time.
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=github/' .env || echo CLIPPER_RUNNER=github >> .env
  for kv in LITE=1 WORKERS=1 WORKER_MEM=900m ENC_PRESET=faster; do
    k=${kv%%=*}; grep -q "^$k=" .env && sed -i "s/^$k=.*/$kv/" .env || echo "$kv" >> .env
  done
  export COMPOSE_PROFILES=video
elif grep -q '^VIDEO_WORKER=1' .env; then
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=local/' .env || echo CLIPPER_RUNNER=local >> .env
  grep -q '^HAND_OVER_AFTER=' .env || echo HAND_OVER_AFTER=0 >> .env      # all videos here: no GitHub to hand over to
  export COMPOSE_PROFILES=video
else
  grep -q '^CLIPPER_RUNNER=' .env && sed -i 's/^CLIPPER_RUNNER=.*/CLIPPER_RUNNER=github/' .env || echo CLIPPER_RUNNER=github >> .env
fi
mkdir -p /var/lib/devinity-guard
docker compose up -d --build
docker compose restart caddy >/dev/null 2>&1 || true      # read the latest Caddyfile
echo "==> Shield: SSH guard, flood limits and kernel protection"
apt-get install -y -qq fail2ban iptables > /dev/null 2>&1 || true
mkdir -p /etc/fail2ban/jail.d
cat > /etc/fail2ban/jail.d/devinity.conf <<'F2B'
[sshd]
enabled = true
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
bantime.increment = true
bantime.maxtime = 1w
F2B
systemctl enable --now fail2ban >/dev/null 2>&1 || true
systemctl restart fail2ban >/dev/null 2>&1 || true
cat > /etc/sysctl.d/90-devinity-shield.conf <<'SYS'
net.ipv4.tcp_syncookies = 1
net.ipv4.tcp_max_syn_backlog = 8192
net.core.netdev_max_backlog = 5000
net.ipv4.tcp_fin_timeout = 15
net.ipv4.ip_local_port_range = 1024 65535
net.netfilter.nf_conntrack_max = 262144
net.ipv4.icmp_ratelimit = 100
net.ipv4.tcp_synack_retries = 2
net.ipv4.conf.all.rp_filter = 1
net.ipv4.icmp_echo_ignore_broadcasts = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.core.somaxconn = 8192
SYS
sysctl -q --system >/dev/null 2>&1 || true
cat > /usr/local/bin/devinity-shield <<'SH'
#!/usr/bin/env bash
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# Per-visitor limits on the website ports (Docker sends them through DOCKER-USER):
# at most 80 open connections and 40 new ones a second (burst 120) from one address.
iptables -N DEVSHIELD 2>/dev/null || iptables -F DEVSHIELD
iptables -A DEVSHIELD -m conntrack --ctstate INVALID -j DROP
iptables -A DEVSHIELD -p tcp -m connlimit --connlimit-above 80 --connlimit-mask 32 -j DROP
iptables -A DEVSHIELD -p tcp -m conntrack --ctstate NEW -m hashlimit --hashlimit-name devweb --hashlimit-mode srcip \
  --hashlimit-above 40/second --hashlimit-burst 120 -j DROP
iptables -A DEVSHIELD -j RETURN
iptables -N DOCKER-USER 2>/dev/null || true
for p in 80 443; do
  iptables -C DOCKER-USER -p tcp -m conntrack --ctorigdstport $p -j DEVSHIELD 2>/dev/null || \
    iptables -I DOCKER-USER -p tcp -m conntrack --ctorigdstport $p -j DEVSHIELD
done
# the same limits for IPv6 visitors (those arrive on INPUT)
if ip6tables -S INPUT >/dev/null 2>&1; then
  ip6tables -N DEVSHIELD 2>/dev/null || ip6tables -F DEVSHIELD
  ip6tables -A DEVSHIELD -m conntrack --ctstate INVALID -j DROP
  ip6tables -A DEVSHIELD -p tcp -m connlimit --connlimit-above 80 --connlimit-mask 64 -j DROP
  ip6tables -A DEVSHIELD -p tcp -m conntrack --ctstate NEW -m hashlimit --hashlimit-name devweb6 --hashlimit-mode srcip \
    --hashlimit-srcmask 64 --hashlimit-above 40/second --hashlimit-burst 120 -j DROP
  ip6tables -A DEVSHIELD -j RETURN
  ip6tables -C INPUT -p tcp -m multiport --dports 80,443 -j DEVSHIELD 2>/dev/null || \
    ip6tables -I INPUT -p tcp -m multiport --dports 80,443 -j DEVSHIELD
fi
SH
chmod +x /usr/local/bin/devinity-shield
cat > /etc/systemd/system/devinity-shield.service <<'UNIT'
[Unit]
Description=Devinity flood limits
After=docker.service
Requires=docker.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/devinity-shield
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable devinity-shield >/dev/null 2>&1 || true
cat > /usr/local/bin/devinity-guard <<'GD'
#!/usr/bin/env bash
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin      # cron does not look in sbin by itself
# Every minute: are the server's own guards still there? Numbers only, never an address. Puts the firewall back if it is gone.
num() { echo "${1:-0}" | tr -dc 0-9 | sed 's/^$/0/'; }
rules() { [ "$(iptables -S DEVSHIELD 2>/dev/null | grep -c -- '-j DROP')" -ge 2 ] && [ "$(iptables -S DOCKER-USER 2>/dev/null | grep -c -- '-j DEVSHIELD')" -ge 2 ]; }
rules || /usr/local/bin/devinity-shield >/dev/null 2>&1
FW=false; rules && FW=true
DROP=$( { iptables -L DEVSHIELD -v -n -x; ip6tables -L DEVSHIELD -v -n -x; } 2>/dev/null | awk '$3=="DROP"{s+=$1} END{printf "%d", s}')
SY=false; [ "$(sysctl -n net.ipv4.tcp_syncookies 2>/dev/null)" -ge 1 ] 2>/dev/null && SY=true
F=$(fail2ban-client status sshd 2>/dev/null); SSH=false; [ -n "$F" ] && SSH=true
SN=$(num "$(echo "$F" | grep 'Currently banned' | sed 's/.*://')"); ST=$(num "$(echo "$F" | grep 'Total banned' | sed 's/.*://')")
D=/var/lib/devinity-guard; mkdir -p $D
printf '{"at":%s,"firewall":%s,"dropped":%s,"syncookies":%s,"ssh":%s,"ssh_now":%s,"ssh_total":%s}' \
  "$(date +%s)" $FW "$(num "$DROP")" $SY $SSH "$SN" "$ST" > $D/.new && chmod 644 $D/.new && mv $D/.new $D/status.json
GD
chmod +x /usr/local/bin/devinity-guard
echo "==> Auto-update every 5 minutes (when new code is pushed)"
cat > /usr/local/bin/devinity-update <<'UP'
#!/usr/bin/env bash
cd /opt/devinity || exit 0
git fetch -q origin main || exit 0
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
# a video is being made right now: wait (up to 1 hour) so an update never cuts it off
BUSY=$(docker compose -f deploy/docker-compose.yml exec -T worker sh -c 'ls -1 /work 2>/dev/null | grep -v "^_" | wc -l' 2>/dev/null | tr -dc 0-9)
if [ "${BUSY:-0}" -gt 0 ]; then
  W=/var/lib/devinity-update-wait; [ -f $W ] || date +%s > $W
  [ $(( $(date +%s) - $(cat $W) )) -lt 3600 ] && exit 0
fi
rm -f /var/lib/devinity-update-wait
git reset -q --hard origin/main && cd deploy
grep -qE '^VIDEO_WORKER=(1|help|lite)' .env && export COMPOSE_PROFILES=video
docker compose up -d --build >> /var/log/devinity-update.log 2>&1
UP
chmod +x /usr/local/bin/devinity-update
{ crontab -l 2>/dev/null | grep -v 'devinity-update\|devinity-guard' || true; echo "*/5 * * * * /usr/local/bin/devinity-update"; echo "* * * * * /usr/local/bin/devinity-guard"; } | crontab -
docker image prune -f >/dev/null || true
systemctl restart devinity-shield >/dev/null 2>&1 || /usr/local/bin/devinity-shield || true
/usr/local/bin/devinity-guard || true
echo
echo "✅ Done. Open https://$(grep '^DOMAIN=' .env | cut -d= -f2)  (HTTPS may take a minute the first time)"
echo "   Logs:  cd $DIR/deploy && docker compose logs -f web worker"
