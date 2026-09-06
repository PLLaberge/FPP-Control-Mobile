#!/bin/bash
# Self-heal only: if the systemd unit is somehow not running (a reboot where
# it raced fppd's start, someone stopped it by hand and forgot), nudge it
# back on. NOT a restart on every fppd start — see preStart.sh. `systemctl
# start` on an already-running unit is a no-op, so this never interrupts
# anything.
systemctl is-active --quiet fppctl || systemctl start fppctl 2>/dev/null || true
exit 0
