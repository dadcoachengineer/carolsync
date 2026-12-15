#!/bin/sh
set -eu
: "${ICECAST_SOURCE_PASSWORD:?}" "${ICECAST_ADMIN_PASSWORD:?}"
envsubst '${ICECAST_SOURCE_PASSWORD} ${ICECAST_ADMIN_PASSWORD}' \
  < /etc/icecast2/icecast.xml.tmpl > /tmp/icecast.xml
chown icecast2 /tmp/icecast.xml
exec su -s /bin/sh icecast2 -c "exec icecast2 -c /tmp/icecast.xml"
