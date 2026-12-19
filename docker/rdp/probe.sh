#!/bin/sh
# Drive the real RDP client in a disposable virtual display. stdout is a PNG.
set -eu
export DISPLAY=:81
Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp >&2 &
sleep 1
printf '%s\n' "$RDP_PASSWORD" | xfreerdp /from-stdin:force /v:desktop /u:deskuser \
    /cert:ignore /sec:tls /size:1280x800 /f -clipboard /log-level:WARN >&2 &
client=$!
trap 'kill "$client" 2>/dev/null || true' EXIT
wait_for_color() {
    for attempt in $(seq 1 50); do
        kill -0 "$client"
        if import -window root -crop "$1" -depth 8 txt:- | grep -qi "$2"; then return 0; fi
        sleep 1
    done
    echo "Timed out waiting for $3" >&2
    exit 1
}
wait_for_color '1x1+2+2' '#182F47' 'the application switcher'
xdotool key 1
# The active return turns blue only after the authenticated data request completes.
wait_for_color '40x40+100+194' '#DBEAFE' 'a selected Drake return'
sleep 1
import -window root png:-
