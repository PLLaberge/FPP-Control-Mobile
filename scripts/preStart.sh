#!/bin/bash
# No-op on purpose. This is a controller for a running show; tying its
# start/stop to fppd's own restart cycle (the pattern FPP's plugin guidelines
# otherwise recommend) would drop the control page every time a playlist
# reloads. systemd (see deploy/fppctl.service.template) runs it independently.
exit 0
