#!/bin/sh
set -eu
xset s off
openbox &
exec dbus-run-session -- firefox-esr --kiosk --no-remote --private-window http://emulators:44080/_emulator/desktop?kiosk
