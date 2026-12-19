#!/bin/sh
set -eu
xset s off
openbox &
exec dbus-run-session -- firefox-esr --kiosk --no-remote --private-window http://emulators/_emulator/desktop
