#!/usr/bin/env bash
# SING TOGETHER 2027 — set up or upgrade a whole server (Ubuntu 22.04+ / Debian 12+)
#
#   curl -fsSL https://raw.githubusercontent.com/bypassmarkets-dotcom/WaterMusic/main/scripts/setup-server.sh | sudo bash
#   ... | sudo bash -s -- music.example.com      # with your own domain
#
# Without a domain the address is <server-ip>.sslip.io, which needs no sign-up.
# Safe to run again: it backs up, updates the code and keeps .env, rooms and lyrics.
set -euo pipefail

main() {
  local app=/opt/sing-together user=watermusic data=/var/lib/watermusic
  local repo=https://github.com/bypassmarkets-dotcom/WaterMusic.git
  local domain="${1:-}" ip env url

  step() { printf '\n== %s\n' "$*"; }
  die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }
  as_app() { runuser -u "$user" -- env HOME="$data" XDG_STATE_HOME="$data/state" "$@"; }

  [ "$(id -u)" = 0 ] || die "run this as root (use sudo)"
  command -v apt-get >/dev/null || die "this script needs Ubuntu or Debian"
  export DEBIAN_FRONTEND=noninteractive

  step "Installing packages"
  apt-get update -qq
  apt-get install -y -qq ca-certificates curl git gnupg python3 python3-venv
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is needed"

  step "Choosing the address"
  env="$app/.env"
  if [ -z "$domain" ] && [ -f "$env" ]; then
    domain="$(sed -n 's#^WATERMUSIC_PUBLIC_URL=https://##p' "$env" | tail -1)"
  fi
  ip="$(curl -4 -fsS --max-time 15 https://api.ipify.org)" || die "could not find this server's public IPv4 address"
  [ -n "$domain" ] || domain="${ip//./-}.sslip.io"
  [[ "$domain" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$ ]] || die "'$domain' is not a domain name"
  getent ahostsv4 "$domain" | awk '{print $1}' | grep -qxF "$ip" \
    || die "$domain does not point to $ip yet. Add an A record for it, wait a few minutes and run this again"
  url="https://$domain"
  echo "$url"

  if ! command -v caddy >/dev/null; then
    step "Installing Caddy (HTTPS)"
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
      | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
    chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
    apt-get install -y -qq caddy
  fi

  step "Installing the app"
  id "$user" >/dev/null 2>&1 || useradd --system --home-dir "$data" --shell /usr/sbin/nologin "$user"
  install -d -o "$user" -g "$user" -m 700 "$data" "$data/state" "$data/backups"
  if [ -d "$app/.git" ]; then
    ( cd "$app" && as_app bash scripts/backup.sh "$data/backups" )
    as_app git -C "$app" pull -q --ff-only
  else
    install -d -o "$user" -g "$user" "$app"
    as_app git clone -q "$repo" "$app"
  fi
  [ -x "$app/.venv/bin/python" ] || as_app python3 -m venv "$app/.venv"
  as_app "$app/.venv/bin/pip" install -q --disable-pip-version-check -r "$app/requirements.txt"

  [ -f "$env" ] || install -o "$user" -g "$user" -m 600 "$app/.env.example" "$env"
  set_env WATERMUSIC_HOST 127.0.0.1 "$env"
  set_env WATERMUSIC_PORT 8080 "$env"
  set_env WATERMUSIC_PUBLIC_URL "$url" "$env"
  set_env XDG_STATE_HOME "$data/state" "$env"

  step "Starting"
  install -m 644 "$app/deploy/sing-together.service" /etc/systemd/system/sing-together.service
  if [ -f /etc/caddy/Caddyfile ] && ! grep -q 'SING TOGETHER' /etc/caddy/Caddyfile; then
    cp -p /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.before-sing-together"
  fi
  sed "s/music\.example\.com/$domain/" "$app/deploy/Caddyfile" > /etc/caddy/Caddyfile
  if command -v ufw >/dev/null && ufw status | grep -q '^Status: active'; then
    ufw allow 80/tcp >/dev/null
    ufw allow 443/tcp >/dev/null
  fi
  systemctl daemon-reload
  systemctl enable -q sing-together caddy
  systemctl restart sing-together caddy

  step "Checking"
  wait_for http://127.0.0.1:8080/wm/health 20 || die "the app did not start. See: journalctl -u sing-together -n 50"
  echo "app: ok"
  wait_for "$url/wm/health" 90 \
    || die "HTTPS is not ready. Open ports 80 and 443 in the provider's firewall, then run this again. See: journalctl -u caddy -n 50"
  echo "https: ok"
  if ( cd "$app" && as_app .venv/bin/python -c 'import server, sys; sys.exit(not server.yt_search("karaoke"))' ) 2>/dev/null; then
    echo "YouTube search: ok"
  else
    echo "YouTube search: FAILED. YouTube may be refusing this server; pasting links can still work."
  fi

  printf '\nREADY\n  Page for everyone:  %s\n  Big screen:         %s/host/ROOM-NAME\n' "$url" "$url"
}

set_env() {  # name value file
  if grep -q "^$1=" "$3"; then
    sed -i "s#^$1=.*#$1=$2#" "$3"
  else
    printf '%s=%s\n' "$1" "$2" >> "$3"
  fi
}

wait_for() {  # url seconds
  local end=$((SECONDS + $2))
  until curl -fsS --max-time 5 -o /dev/null "$1" 2>/dev/null; do
    [ "$SECONDS" -lt "$end" ] || return 1
    sleep 2
  done
}

main "$@"
