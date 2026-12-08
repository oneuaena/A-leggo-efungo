#!/bin/sh
set -eu

# Docker copies the image's unprivileged home into a new named volume. The
# upstream CUA entrypoint prepares per-container /run state, then starts the
# desktop supervisord as PID 1.
test -d /home/cua/workspace
exec "$@"
