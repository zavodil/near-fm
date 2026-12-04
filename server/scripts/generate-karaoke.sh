#!/bin/bash
# Generate karaoke assets for a song: instrumental + vocals stems and word-timed lyrics.
# Usage: generate-karaoke.sh <song_uuid> [output_root]
#
# - Runs the near-fm-karaoke image (server/scripts/karaoke), building it if missing
# - Output: <output_root>/<uuid>/{instrumental.mp3,vocals.mp3,karaoke.json}
#   (default output_root: karaoke/ at the repo root, like video/)
# - karaoke.json is written last, atomically: its presence means the set is complete
# - CPU-capped (KARAOKE_CPUS, default 6 of 12) and niced, so the site stays responsive

set -euo pipefail

UUID="${1:?usage: generate-karaoke.sh <song_uuid> [output_root]}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${2:-$(cd "$HERE/../.." && pwd)/karaoke}"
IMAGE="${KARAOKE_IMAGE:-near-fm-karaoke}"
API="${KARAOKE_API:-https://api.near.fm}"
CPUS="${KARAOKE_CPUS:-6}"

if ! [[ "$UUID" =~ ^[0-9a-f-]{36}$ ]]; then
  echo "ERROR: not a song uuid: $UUID" >&2
  exit 1
fi

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  docker build -q -t "$IMAGE" "$HERE/karaoke" >&2
fi

# The container runs as the output root's owner, so files belong to the same user as
# the rest of the checkout even when this script runs as root.
mkdir -p "$ROOT"
OWNER="$(stat -c %u:%g "$ROOT")"
OUT="$ROOT/$UUID"
mkdir -p "$OUT"
chown "$OWNER" "$OUT" 2>/dev/null || true

nice -n 10 docker run --rm --cpus "$CPUS" --network host \
  --user "$OWNER" \
  -v "$OUT":/out \
  "$IMAGE" --song "$UUID" --api "$API" --out /out
