#!/bin/sh
# Give the data folder to PUID:PGID, then run as that user instead of root.
set -e
umask 077
if [ "$(id -u)" = 0 ]; then
  u="${PUID:-1000}"; g="${PGID:-1000}"
  for d in "$DATA_DIR" "$BACKUP_DIR"; do
    [ -n "$d" ] || continue
    mkdir -p "$d"
    [ "$(stat -c %u:%g "$d")" = "$u:$g" ] || chown -R "$u:$g" "$d"
  done
  exec setpriv --reuid "$u" --regid "$g" --clear-groups "$@"
fi
exec "$@"
