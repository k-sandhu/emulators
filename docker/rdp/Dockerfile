FROM debian:bookworm-slim AS desktop
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    xrdp xorgxrdp xserver-xorg-core xauth x11-xserver-utils openbox dbus-x11 firefox-esr \
    fonts-liberation fonts-dejavu-core ca-certificates openssl python3-minimal \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash deskuser
COPY startwm.sh /etc/xrdp/startwm.sh
COPY policies.json /usr/lib/firefox-esr/distribution/policies.json
COPY start.sh relay.py /opt/rdp/
RUN chmod 755 /etc/xrdp/startwm.sh /opt/rdp/start.sh
EXPOSE 3389
ENTRYPOINT ["/opt/rdp/start.sh"]

FROM debian:bookworm-slim AS probe
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    freerdp2-x11 xvfb xdotool xauth imagemagick && rm -rf /var/lib/apt/lists/*
COPY probe.sh /opt/rdp/
ENTRYPOINT ["sh", "/opt/rdp/probe.sh"]
