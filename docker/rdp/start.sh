#!/bin/sh
set -eu
: "${RDP_PASSWORD:?Set a disposable password for the local deskuser account}"
printf 'deskuser:%s\n' "$RDP_PASSWORD" | chpasswd
unset RDP_PASSWORD
sh /usr/share/xrdp/socksetup
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=localhost \
  -keyout /run/xrdp/desktop.key -out /run/xrdp/desktop.crt 2>/dev/null
chown xrdp:xrdp /run/xrdp/desktop.key
sed -i -e 's|^port=3389$|port=tcp://127.0.0.1:3390|' \
  -e 's|^certificate=.*|certificate=/run/xrdp/desktop.crt|' \
  -e 's|^key_file=.*|key_file=/run/xrdp/desktop.key|' \
  -e 's/^security_layer=.*/security_layer=tls/' -e 's/^autorun=.*/autorun=Xorg/' \
  -e 's/^rdpdr=.*/rdpdr=false/' -e 's/^cliprdr=.*/cliprdr=false/' /etc/xrdp/xrdp.ini
sed -i -e 's/^AllowRootLogin=.*/AllowRootLogin=false/' -e 's/^MaxSessions=.*/MaxSessions=1/' \
  -e 's/^KillDisconnected=.*/KillDisconnected=false/' /etc/xrdp/sesman.ini
for setting in 'port=tcp://127.0.0.1:3390' security_layer=tls rdpdr=false cliprdr=false; do
  grep -Fxq "$setting" /etc/xrdp/xrdp.ini || { echo "xrdp configuration missing $setting" >&2; exit 1; }
done
grep -Fxq 'AllowRootLogin=false' /etc/xrdp/sesman.ini
dbus-uuidgen --ensure
/usr/sbin/xrdp-sesman
/usr/sbin/xrdp
exec python3 /opt/rdp/relay.py
