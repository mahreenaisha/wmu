#!/usr/bin/env bash
# Install wmu from GitHub and run setup.
#
#   curl -fsSL https://raw.githubusercontent.com/mahreenaisha/wmu/main/scripts/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/mahreenaisha/wmu/main/scripts/install.sh | bash -s -- --yes
set -euo pipefail

REPO_URL="${WMU_REPO_URL:-https://github.com/mahreenaisha/wmu.git}"
DEST="${WMU_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/wmu/src}"

if ! command -v git >/dev/null 2>&1; then
  echo "wmu install needs git." >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "wmu install needs python3." >&2
  exit 1
fi

mkdir -p "$(dirname "$DEST")"
if [[ -d "$DEST/.git" ]]; then
  git -C "$DEST" pull --ff-only
else
  git clone --depth 1 "$REPO_URL" "$DEST"
fi

exec python3 "$DEST/scripts/setup.py" "$@"
