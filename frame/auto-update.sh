#!/bin/bash
# Fork addition: keep the frame on the newest commit of its release branch.
#
# Run nightly by birdframe-update.timer. When origin has something new it
# fast-forwards the checkout, re-runs install.sh with the options the existing
# config selects, and pushes a fresh image. Anything unexpected (local edits, a
# diverged branch, a config it cannot classify) leaves the frame as it was.
#
#   ./auto-update.sh           update if origin has a newer commit
#   ./auto-update.sh --check   only report whether an update is available
set -euo pipefail
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

# The braces make bash read the whole script before running any of it, so the
# pull replacing this file cannot change what is executing.
{
  BRANCH=avian-visitors
  FRAME=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
  REPO=$(dirname -- "$FRAME")
  STATE=$HOME/.birdframe
  CONFIG=$STATE/config.toml
  INSTALLED=$STATE/.installed-commit
  CHECK_ONLY=0
  [ "${1:-}" != --check ] || CHECK_ONLY=1

  skip() { echo "auto-update: $1; nothing changed"; exit 0; }

  [ -f "$CONFIG" ] || skip "no frame config at $CONFIG"
  cd "$REPO"
  exec 9>"$STATE/.auto-update.lock"
  flock -n 9 || skip "another update is already running"

  [ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCH" ] || skip "checkout is not on $BRANCH"
  git fetch --quiet --no-tags origin "$BRANCH"
  local_head=$(git rev-parse HEAD)
  remote_head=$(git rev-parse FETCH_HEAD)
  installed_head=$(cat "$INSTALLED" 2>/dev/null || true)

  if [ "$local_head" = "$remote_head" ]; then
    # First run on an already-installed frame: adopt the current commit.
    [ -n "$installed_head" ] || { [ "$CHECK_ONLY" = 1 ] || printf '%s\n' "$local_head" >"$INSTALLED"; installed_head=$local_head; }
    [ "$installed_head" != "$local_head" ] || skip "up to date at ${local_head:0:8}"
    echo "auto-update: ${local_head:0:8} is checked out but its install did not finish; retrying"
  else
    git merge-base --is-ancestor "$local_head" "$remote_head" \
      || skip "this checkout has commits that are not on origin/$BRANCH"
    [ -z "$(git status --porcelain --untracked-files=no)" ] \
      || skip "tracked files have local edits"
    echo "auto-update: ${local_head:0:8} -> ${remote_head:0:8} available"
  fi
  [ "$CHECK_ONLY" = 0 ] || exit 0

  # Work out the installer options from the existing config before touching the
  # checkout. install.sh itself re-verifies them against the same config.
  install_args_text=$(/usr/bin/python3 - "$CONFIG" <<'PY'
import sys
try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

with open(sys.argv[1], "rb") as handle:
    cfg = tomllib.load(handle)

def text(value):
    return value.strip() if isinstance(value, str) else ""

if cfg.get("species_source") == "birdweather":
    station = cfg.get("bw_station_id")
    if station not in (None, "", 0, False):
        print("--station-id"); print(station)
    elif text(cfg.get("zip")):
        print("--bird-weather"); print("--zip"); print(text(cfg["zip"]))
    else:
        sys.exit(3)
elif cfg.get("shoot") is False and text(cfg.get("image_url")):
    print("--image-url"); print(text(cfg["image_url"]))
elif cfg.get("shoot") is True and text(cfg.get("base_url")):
    pass  # local mode: mirrors the mic, no options
else:
    sys.exit(3)
PY
  ) || skip "could not tell which install mode $CONFIG selects"
  install_args=()
  if [ -n "$install_args_text" ]; then
    mapfile -t install_args <<<"$install_args_text"
  fi

  if [ "$local_head" != "$remote_head" ]; then
    git merge --ff-only --quiet "$remote_head"
  fi
  new_head=$(git rev-parse HEAD)

  # Hand over to the new version's installer. Until it succeeds the marker
  # stays on the old commit, so the next run retries instead of reporting
  # "up to date" on a half-installed frame.
  "$FRAME/install.sh" "${install_args[@]}"
  printf '%s\n' "$new_head" >"$INSTALLED"
  echo "auto-update: installed ${new_head:0:8}"

  "$FRAME/.venv/bin/python" "$FRAME/display.py" --config "$CONFIG" --force --wait-lock \
    || echo "auto-update: refresh after the update failed; the regular timer retries"
  exit 0
}
