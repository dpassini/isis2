#!/bin/bash
# install.sh -- install or upgrade hm-webapp on Debian 13.
#
#   sudo ./install.sh
#
# Environment (all optional):
#   PXE_IP=10.0.0.1            this server's address on the PXE network
#   PXE_SUBNET=10.0.0.0/24     denied access to the admin UI
#   UI_PORT=8080               admin UI port (management side)
#   SKIP_APT=1                 do not run apt (fail if python/curl packages missing)
#
# Safe to re-run: upgrades the code, keeps /var/lib/hm-webapp (database) and
# /etc/hm-webapp.env (settings and UI password).

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(tr -d '[:space:]' < "$HERE/VERSION")"
PXE_IP="${PXE_IP:-10.0.0.1}"
PXE_SUBNET="${PXE_SUBNET:-10.0.0.0/24}"
UI_PORT="${UI_PORT:-8080}"

PREFIX=/opt/hm-webapp
DATA=/var/lib/hm-webapp
ENVF=/etc/hm-webapp.env
HTTP_ROOT=/srv/http
# Set by setup_images_store(): where hm-webapp writes uploads (also in HM_IMAGES_DIR).
IMAGES_STORE=""

log()  { echo -e "\n==> $*"; }
warn() { echo "WARNING: $*" >&2; }
die()  { echo "ERROR: $*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "Run as root (sudo)."
command -v nginx >/dev/null || die "nginx not found. Run setup-pxe-server.sh first."

ensure_debian_deps() {
  local pkgs=(python3 python3-venv python3-pip curl openssl)
  local missing=() p
  for p in "${pkgs[@]}"; do
    dpkg -s "$p" &>/dev/null || missing+=("$p")
  done
  if [[ ${#missing[@]} -eq 0 ]]; then
    log "Debian packages already installed (skipping apt)"
    return 0
  fi
  if [[ "${SKIP_APT:-0}" == 1 ]]; then
    die "Missing packages: ${missing[*]}. Install them or re-run without SKIP_APT=1."
  fi
  log "Installing Debian packages: ${missing[*]}"
  if ! apt-get update -qq; then
    warn "apt-get update failed. Common cause: system clock ahead/behind real time."
    warn "Try: timedatectl status && sudo timedatectl set-ntp true"
    warn "Continuing with cached package indexes..."
  fi
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
}

log "Installing hm-webapp $VERSION"
ensure_debian_deps

getent passwd hm-webapp >/dev/null || \
  useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin hm-webapp
install -d -o hm-webapp -g hm-webapp -m 750 "$DATA"

setup_images_store() {
  local real="$DATA/images"
  install -d -o hm-webapp -g hm-webapp -m 755 "$real"

  if mountpoint -q "$HTTP_ROOT/images" 2>/dev/null; then
    log "Image store: $HTTP_ROOT/images (separate mount — leaving it in place)"
    IMAGES_STORE="$HTTP_ROOT/images"
    chown hm-webapp:hm-webapp "$IMAGES_STORE"
    chmod 755 "$IMAGES_STORE"
    return 0
  fi

  if [[ -L "$HTTP_ROOT/images" ]]; then
    log "Image store: $HTTP_ROOT/images -> $(readlink -f "$HTTP_ROOT/images")"
    IMAGES_STORE="$(readlink -f "$HTTP_ROOT/images")"
    return 0
  fi

  if [[ -d "$HTTP_ROOT/images" ]]; then
    if [[ -n "$(ls -A "$HTTP_ROOT/images" 2>/dev/null)" ]]; then
      warn "Merging existing files from $HTTP_ROOT/images into $real"
      runuser -u hm-webapp -- cp -an "$HTTP_ROOT/images/." "$real/" || true
    fi
    rm -rf "$HTTP_ROOT/images"
  fi
  ln -sfn "$real" "$HTTP_ROOT/images"
  IMAGES_STORE="$real"
  log "Image store: $real (symlinked as $HTTP_ROOT/images)"
}

setup_images_store
[[ -n "$IMAGES_STORE" ]] || die "setup_images_store did not set IMAGES_STORE"

log "Copying application to $PREFIX"
install -d "$PREFIX"
rm -rf "$PREFIX/hm_webapp"
cp -a "$HERE/hm_webapp" "$PREFIX/hm_webapp"
cp -a "$HERE/VERSION" "$HERE/requirements.txt" "$PREFIX/"
find "$PREFIX/hm_webapp" -name __pycache__ -prune -exec rm -rf {} +

log "Python virtualenv and dependencies (needs internet)"
[[ -x "$PREFIX/venv/bin/python" ]] || python3 -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/pip" install -q -r "$PREFIX/requirements.txt"

NEWPASS=""
if [[ ! -f "$ENVF" ]]; then
  log "Creating $ENVF"
  NEWPASS="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 16)"
  cat > "$ENVF" <<EOF
HM_DB=$DATA/hm.db
HM_IMAGES_DIR=$IMAGES_STORE
HM_SERVER_IP=$PXE_IP
HM_HTTP_BASE=http://$PXE_IP
HM_AGENT_PORT=80
HM_UI_USER=admin
HM_UI_PASSWORD=$NEWPASS
EOF
  chown root:hm-webapp "$ENVF"
  chmod 640 "$ENVF"
else
  log "Keeping existing $ENVF"
  if grep -q '^HM_IMAGES_DIR=' "$ENVF"; then
    old="$(grep '^HM_IMAGES_DIR=' "$ENVF" || true)"
    sed -i "s|^HM_IMAGES_DIR=.*|HM_IMAGES_DIR=$IMAGES_STORE|" "$ENVF"
    [[ "$old" == "HM_IMAGES_DIR=$IMAGES_STORE" ]] || \
      warn "Set HM_IMAGES_DIR=$IMAGES_STORE. Was: $old"
  else
    echo "HM_IMAGES_DIR=$IMAGES_STORE" >> "$ENVF"
  fi
fi

log "systemd service"
install -m644 "$HERE/deploy/hm-webapp.service" /etc/systemd/system/hm-webapp.service
systemctl daemon-reload
systemctl enable hm-webapp >/dev/null 2>&1
if ! runuser -u hm-webapp -- test -w "$IMAGES_STORE"; then
  die "$IMAGES_STORE is not writable by hm-webapp (chown hm-webapp:hm-webapp)."
fi
systemctl restart hm-webapp

log "nginx"
install -d /etc/nginx/snippets
install -m644 "$HERE/deploy/nginx-pxe-snippet.conf" /etc/nginx/snippets/hm-webapp-pxe.conf
SITE=/etc/nginx/sites-available/pxe
if [[ -f "$SITE" ]]; then
  if ! grep -q 'hm-webapp-pxe.conf' "$SITE"; then
    sed -i '/autoindex on;/a\    include /etc/nginx/snippets/hm-webapp-pxe.conf;' "$SITE"
    grep -q 'hm-webapp-pxe.conf' "$SITE" || warn "Could not patch $SITE; add 'include /etc/nginx/snippets/hm-webapp-pxe.conf;' to its server block."
  fi
else
  warn "$SITE not found. Add 'include /etc/nginx/snippets/hm-webapp-pxe.conf;' to your PXE server block."
fi
sed "s|__PXE_SUBNET__|$PXE_SUBNET|g; s|__UI_PORT__|$UI_PORT|g" \
  "$HERE/deploy/nginx-ui.conf.template" > /etc/nginx/conf.d/hm-webapp-ui.conf
nginx -t
systemctl reload nginx

log "iPXE bootstrap script"
if [[ -f "$HTTP_ROOT/boot.ipxe" && ! -f "$HTTP_ROOT/boot.ipxe.phase1" ]]; then
  cp -a "$HTTP_ROOT/boot.ipxe" "$HTTP_ROOT/boot.ipxe.phase1"
  echo "    saved the old script as boot.ipxe.phase1"
fi
sed "s|__SERVER_IP__|$PXE_IP|g" "$HERE/deploy/boot.ipxe" > "$HTTP_ROOT/boot.ipxe"
chmod 644 "$HTTP_ROOT/boot.ipxe"

log "Health check"
ok=""
for _ in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8000/healthz >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
[[ -n "$ok" ]] || die "App did not come up. See: journalctl -u hm-webapp -n 50"
curl -fsS http://127.0.0.1:8000/api/version; echo
RUN_VER="$(curl -fsS http://127.0.0.1:8000/api/version | python3 -c 'import sys,json; print(json.load(sys.stdin)["version"])')"
[[ "$RUN_VER" == "$VERSION" ]] || die "App reports version $RUN_VER but $VERSION was installed."
UP_CODE="$(curl -sS -o /tmp/hm-upload-probe.out -w '%{http_code}' -X POST \
  'http://127.0.0.1:8000/api/agent/upload/manifest.json?mac=08:00:27:99:99:01&image=probe' \
  -H 'Content-Type: application/octet-stream' --data '{}')"
if [[ "$UP_CODE" != "200" ]] || ! grep -q '^ok bytes=' /tmp/hm-upload-probe.out; then
  die "Upload probe failed (HTTP $UP_CODE): $(tr -d '\n' < /tmp/hm-upload-probe.out | head -c 300). See: journalctl -u hm-webapp -n 30"
fi
rm -f /tmp/hm-upload-probe.out

cat <<EOF

hm-webapp $VERSION is running.

  Admin UI : http://<this server's management IP>:$UI_PORT/     (addresses: $(hostname -I 2>/dev/null | xargs))
  Login    : admin / ${NEWPASS:-(unchanged; see $ENVF)}
  PXE side : http://$PXE_IP/boot  and  http://$PXE_IP/api/agent/*
  Logs     : journalctl -fu hm-webapp
  Database : $DATA/hm.db

NEXT: the PXE image needs the matching agent (hm-agent 0.2.x). Rebuild it:
      sudo ./build-image.sh agent
EOF
