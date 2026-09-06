#!/bin/bash
# Undo every side effect fpp_install.sh made OUTSIDE the plugin directory —
# FPP deletes the directory itself, but nothing else. Idempotent: safe to run
# twice, and safe against a partial/failed install.
#
# bash, not sh — see fpp_install.sh. Also sources ${FPPDIR}/scripts/common.
set -e
. "${FPPDIR}/scripts/common"

systemctl disable --now fppctl 2>/dev/null || true
rm -f /etc/systemd/system/fppctl.service
systemctl daemon-reload

# Deliberately NOT removing $MEDIADIR/plugindata/FPP-Control-Mobile — that is
# the quick-switch button list and the session-signing key, and a reinstall
# (or an update that looks like one) should not lose them or log everyone out.
echo "FPP Control Mobile service removed. Settings were left in place at"
echo "${MEDIADIR}/plugindata/FPP-Control-Mobile — delete it by hand for a clean slate."
