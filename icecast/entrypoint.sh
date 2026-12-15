#!/bin/sh
set -eu
: "${ICECAST_SOURCE_PASSWORD:?}" "${ICECAST_ADMIN_PASSWORD:?}"
# Not /tmp: a second start of the same container could not rewrite it there, because the kernel's
# fs.protected_regular stops even root opening another user's file in a sticky world-writable folder (#44).
CONF=/etc/icecast2/carolsync.xml
rm -f "$CONF"
umask 077                                       # it holds the passwords: readable by icecast2 only
envsubst '${ICECAST_SOURCE_PASSWORD} ${ICECAST_ADMIN_PASSWORD}' < /etc/icecast2/icecast.xml.tmpl > "$CONF"
chown icecast2 "$CONF"
exec su -s /bin/sh icecast2 -c "exec icecast2 -c $CONF"
