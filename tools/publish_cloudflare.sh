#!/bin/sh
# Upload the Cydia repo (host/repo, built by tools/make_repo.py) to a Cloudflare R2
# bucket that is served publicly at http://cydia.s1dc.net/.
#
# One-time: `npx wrangler login` (opens a browser; the token stays on this machine).
# Usage:    sh tools/publish_cloudflare.sh [bucket]      (default bucket: ibillboard-cydia)
set -eu

BUCKET="${1:-ibillboard-cydia}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="$ROOT/host/repo"

python3 -I "$ROOT/tools/make_repo.py"

put() { # key file content-type cache-control
  npx --yes wrangler r2 object put "$BUCKET/$1" --file "$2" --content-type "$3" \
    --cache-control "$4" --remote >/dev/null
  echo "uploaded $1"
}

# Packages files are binary to Cloudflare (octet-stream) so it never re-compresses
# them on the way out, which old APT/Cydia would choke on.
# Indexes change on every release: no-cache. Debs are versioned in their names: cache long.
for f in "$REPO"/debs/*.deb; do
  put "debs/$(basename "$f")" "$f" application/octet-stream "public, max-age=31536000, immutable"
done
put Packages     "$REPO/Packages"     application/octet-stream no-cache
put Packages.gz  "$REPO/Packages.gz"  application/octet-stream no-cache
put Packages.bz2 "$REPO/Packages.bz2" application/octet-stream no-cache
put Release      "$REPO/Release"      "text/plain; charset=utf-8" no-cache

echo
echo "Done. Checking it is reachable over plain http (old Cydia needs this):"
curl -s -o /dev/null -w "  http://cydia.s1dc.net/Release -> %{http_code}\n" http://cydia.s1dc.net/Release || true
echo "  (200 is right. 301 means something still forces https: see README.)"
