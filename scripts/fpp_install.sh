#!/bin/bash
# Runs after FPP clones this repo into $PLUGINDIR/FPP-Control-Mobile. Must be
# idempotent — FPP re-runs this on every update, not just the first install.
#
# bash, not sh: FPP's own ${FPPDIR}/scripts/common (sourced below) uses
# bash-only syntax. On Raspberry Pi OS /bin/sh is dash, which cannot parse it
# ("Syntax error: redirection unexpected" is dash choking on common, not this
# script). Same lesson as the sister plugin's install script.
set -e
. "${FPPDIR}/scripts/common"

REPO_NAME="FPP-Control-Mobile"
PORT="8001"
PLUGIN_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${MEDIADIR}/plugindata/${REPO_NAME}"

cd "$PLUGIN_DIR"

# A fresh venv every install/update, never the system python3 — FPP's python
# is a PEP-668 externally-managed environment, and the FPP-recommended
# alternative (dependencies.python in pluginInfo.json) installs system-wide
# with `pip install --break-system-packages`, risking a clash with FPP's own
# packages or another plugin's. Recreating the venv each run is cheap at this
# size and avoids stale-wheel surprises after an update.
rm -rf venv
python3 -m venv venv
venv/bin/pip install --quiet --upgrade pip
venv/bin/pip install --quiet -r requirements.txt

# Runtime state — the quick-switch button list (config.json) and the
# cookie-signing key (secret) — lives outside the git-managed plugin
# directory, in FPP's plugindata area, so an uninstall/reinstall (which
# replaces $PLUGIN_DIR) cannot take it. There is no database and no seed
# step: the service creates both files itself on first use, so this only has
# to make the directory and hand it to the user the service runs as. A dir
# owned by root here would mean "cannot write session key" the first time
# anyone loads the page, with no earlier symptom — the same class of bug the
# sister plugin hit with its database in 2026-08-21.
mkdir -p "$DATA_DIR"
chown -R "${FPPUSER}:${FPPGROUP}" "$DATA_DIR"

# Render the systemd unit. sed rather than envsubst — envsubst is not
# guaranteed present on every FPP image, sed always is.
sed \
  -e "s#__PLUGIN_DIR__#${PLUGIN_DIR}#g" \
  -e "s#__DATA_DIR__#${DATA_DIR}#g" \
  -e "s#__FPP_USER__#${FPPUSER}#g" \
  -e "s#__FPP_GROUP__#${FPPGROUP}#g" \
  -e "s#__PORT__#${PORT}#g" \
  "${PLUGIN_DIR}/deploy/fppctl.service.template" > /etc/systemd/system/fppctl.service

systemctl daemon-reload
systemctl enable fppctl
# restart, not `enable --now` — on an *update* the service is already running,
# and `enable --now` would leave the old code running until the next reboot
# (the sister plugin has the same latent bug). A restart here is a ~1s blip
# and picks up new code every time.
systemctl restart fppctl

echo "FPP Control Mobile installed. Service: systemctl status fppctl"
echo "Local URL: http://localhost:${PORT}/"
echo "Before exposing this past your LAN (e.g. a Cloudflare Tunnel), set"
echo "FPPCTL_ADMIN_TOKEN in /etc/systemd/system/fppctl.service — see the"
echo "comment in that file — then: systemctl daemon-reload && systemctl restart fppctl"
