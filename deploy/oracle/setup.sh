#!/usr/bin/env bash
# Sets up, or updates, the order agent on an Oracle Cloud Always Free Ubuntu VM (Ampere A1, ARM).
# Run it on the VM, as the default "ubuntu" user:   bash ~/setup.sh
# Running it again updates the app (git pull, uv sync) and restarts it; the login is kept.
#
# What it builds (docs/deployment.md has the why):
#   browser --HTTPS--> Caddy (port 443, login, certificate for <ip>.sslip.io) --> bot.py on 127.0.0.1:7860
#   browser <--UDP--> bot.py   (the call audio, WebRTC; STUN tells the bot its public address)
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Saifullah1999Pk/order-agent.git}"
BRANCH="${BRANCH:-main}"
APP_DIR="${APP_DIR:-$HOME/order-agent}"
PORT=7860
STUN="stun:stun.l.google.com:19302"
APP_ONLY="${APP_ONLY:-0}"          # 1 = stop after the app and its models (used to test this script in a container)
NEW_LOGIN="${NEW_LOGIN:-0}"        # 1 = ask for a new login name and password for the call page
UV="$HOME/.local/bin/uv"
SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"

step() { printf '\n== %s\n' "$*"; }

install_packages() {
  step "System packages"
  $SUDO apt-get update -y
  local pkgs=(git curl ca-certificates build-essential libgomp1)
  [ "$APP_ONLY" = 1 ] || pkgs+=(caddy netfilter-persistent iptables-persistent)
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y "${pkgs[@]}"
  if [ ! -x "$UV" ]; then
    step "uv (Python and the app's packages)"
    curl -LsSf https://astral.sh/uv/install.sh | sh
  fi
}

fetch_kokoro() {
  # Pipecat would download these itself, but straight to the final name: a dropped connection leaves a cut-off
  # model that looks complete, and the bot fails on every start (seen in the ARM test, 2026-12-08). Here a file
  # is resumed and retried, size-checked against the server, and only then given the name Pipecat looks for.
  local dir="$HOME/.cache/pipecat/kokoro-onnx" base="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
  local name want have
  mkdir -p "$dir"
  for name in kokoro-v1.0.onnx voices-v1.0.bin; do
    want=$(curl -fsSIL "$base/$name" | awk 'tolower($1) == "content-length:" { n = $2 } END { print n + 0 }')
    have=$(stat -c %s "$dir/$name" 2>/dev/null || echo 0)
    [ "$want" -gt 0 ] && [ "$have" = "$want" ] && continue
    rm -f "$dir/$name"
    curl -fL --retry 10 --retry-all-errors --retry-delay 3 -C - -o "$dir/$name.part" "$base/$name"
    have=$(stat -c %s "$dir/$name.part")
    if [ "$want" -gt 0 ] && [ "$have" != "$want" ]; then
      echo "$name: got $have bytes, expected $want. Run this script again to resume." >&2
      exit 1
    fi
    mv "$dir/$name.part" "$dir/$name"
  done
}

install_app() {
  step "The app ($BRANCH)"
  if [ -d "$APP_DIR/.git" ]; then
    git -C "$APP_DIR" fetch origin "$BRANCH"
    git -C "$APP_DIR" checkout "$BRANCH"
    git -C "$APP_DIR" pull --ff-only origin "$BRANCH"
  else
    git clone --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
  fi
  cd "$APP_DIR"
  "$UV" sync --frozen --no-dev

  step "Speech models (downloaded once, so the first call does not wait for them)"
  fetch_kokoro
  PYTHONIOENCODING=utf-8 "$UV" run --frozen --no-dev python - <<'PY'
from faster_whisper import WhisperModel
from pipecat.services.kokoro.tts import KokoroTTSService

from order_agent.config import Settings

WhisperModel(Settings.model_fields["whisper_model"].default, device="cpu", compute_type="int8")
KokoroTTSService(settings=KokoroTTSService.Settings(voice="af_heart"))
print("models ready")
PY
}

check_key() {
  # Only the Gemini key belongs on the server: hearing and the voice run on the VM, and Groq is for testing only.
  if ! grep -q '^GOOGLE_API_KEY=..*' "$APP_DIR/.env" 2>/dev/null; then
    echo
    echo "The Gemini key is missing. Run:   nano $APP_DIR/.env"
    echo "paste one line, GOOGLE_API_KEY=your-key, save (Ctrl+O, Enter, Ctrl+X), then run this script again."
    exit 1
  fi
}

open_firewall() {
  # Oracle's Ubuntu images reject everything but SSH in iptables, even when the cloud's security list allows it.
  step "Firewall on the VM: web (80, 443) and call audio (UDP)"
  local rule n
  for rule in "-p tcp --dport 80" "-p tcp --dport 443" "-p udp --dport 1024:65535"; do
    # shellcheck disable=SC2086
    if ! $SUDO iptables -C INPUT $rule -j ACCEPT 2>/dev/null; then
      n=$($SUDO iptables -L INPUT --line-numbers | awk '$2 == "REJECT" { print $1; exit }')
      # shellcheck disable=SC2086
      if [ -n "$n" ]; then $SUDO iptables -I INPUT "$n" $rule -j ACCEPT; else $SUDO iptables -A INPUT $rule -j ACCEPT; fi
    fi
  done
  $SUDO netfilter-persistent save
}

setup_caddy() {
  local ip
  ip=$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')
  HOST="${ip//./-}.sslip.io"
  if $SUDO grep -q "^# order-agent" /etc/caddy/Caddyfile 2>/dev/null && [ "$NEW_LOGIN" != 1 ]; then
    step "HTTPS: keeping the existing login (NEW_LOGIN=1 bash setup.sh to change it)"
    return
  fi
  step "HTTPS and a login for the call page (so strangers cannot use your Gemini quota)"
  local user pass hash
  read -rp "Login name for the call page: " user
  read -rsp "Password for the call page: " pass; echo
  hash=$(caddy hash-password --plaintext "$pass")
  $SUDO tee /etc/caddy/Caddyfile >/dev/null <<EOF
# order-agent: the call page over HTTPS (the browser only allows the mic on HTTPS), behind a login.
$HOST {
	basicauth {
		$user $hash
	}
	reverse_proxy 127.0.0.1:$PORT
}
EOF
  $SUDO systemctl restart caddy
}

install_service() {
  step "The bot as a service (starts on boot, restarts if it crashes)"
  $SUDO tee /etc/systemd/system/order-agent.service >/dev/null <<EOF
[Unit]
Description=order-agent voice bot
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$APP_DIR
Environment=PYTHONIOENCODING=utf-8
ExecStart=$UV run --frozen --no-dev python bot.py -t webrtc --host 127.0.0.1 --port $PORT --ice-servers $STUN
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable order-agent
  $SUDO systemctl restart order-agent
}

install_packages
install_app
if [ "$APP_ONLY" = 1 ]; then
  step "Done (app only)"
  exit 0
fi
check_key
open_firewall
setup_caddy
install_service
step "Done"
echo "Call page:  https://$HOST/client/"
echo "Bot log:    journalctl -u order-agent -f"
