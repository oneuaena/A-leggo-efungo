#!/bin/sh
set -eu

attempt=0
until DISPLAY=:1 xset q >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 75 ]; then
        echo "X display :1 did not become ready within 75 seconds" >&2
        exit 1
    fi
    sleep 1
done

exec /usr/local/libexec/aleggo/cua-driver serve \
    --socket /run/cua-desktop/aleggo-cua.sock \
    --permission-mode standard \
    --grant existing-profile \
    --cursor-reduced-motion on
