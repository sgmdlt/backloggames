#!/bin/sh
set -eu
# A freshly mounted volume can be owned by root. The application runs unprivileged.
if [ "$(id -u)" = 0 ]; then
    chown backlog:backlog /data
    exec setpriv --reuid=backlog --regid=backlog --clear-groups "$@"
fi
exec "$@"
