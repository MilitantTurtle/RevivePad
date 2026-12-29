#!/bin/sh
set -e

W="${VIEW_WIDTH:-1024}"
H="${VIEW_HEIGHT:-768}"

mkdir -p /data/chrome-profile /data/extensions
rm -f /tmp/.X99-lock /data/chrome-profile/SingletonLock /data/chrome-profile/SingletonSocket /data/chrome-profile/SingletonCookie

# Start virtual X11 display so Chromium runs as a normal desktop browser (non-headless)
Xvfb :99 -screen 0 "${W}x${H}x24" -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &

i=0
while [ $i -lt 30 ]; do
  if [ -S /tmp/.X11-unix/X99 ]; then
    break
  fi
  sleep 0.2
  i=$((i + 1))
done

# Helper to compute enabled extension dirs from /data/settings.json
get_ext_dirs() {
  python3 -c '
import json, os, pathlib
if os.environ.get("ENABLE_EXTENSIONS", "1") == "0":
    raise SystemExit(0)
cfg = {}
p = pathlib.Path("/data/settings.json")
if p.exists():
    try: cfg = json.loads(p.read_text("utf-8"))
    except Exception: cfg = {}
ext_cfg = cfg.get("extensions", {})
dirs = []
for root in ("/opt/extensions", "/data/extensions"):
    rp = pathlib.Path(root)
    if not rp.is_dir(): continue
    for d in sorted(rp.iterdir()):
        if (d / "manifest.json").is_file():
            if ext_cfg.get(d.name, True):
                dirs.append(str(d))
print(",".join(dirs))
'
}

# Supervisor loop for Chromium (re-reads /data/settings.json on every restart)
(
  while true; do
    rm -f /data/chrome-profile/SingletonLock /data/chrome-profile/SingletonSocket /data/chrome-profile/SingletonCookie
    EXT_DIRS="$(get_ext_dirs)"
    EXT_ARGS=""
    if [ -n "$EXT_DIRS" ]; then
      EXT_ARGS="--load-extension=${EXT_DIRS}"
    fi
    # shellcheck disable=SC2086
    chromium \
      --no-sandbox \
      --disable-dev-shm-usage \
      --disable-gpu \
      --disable-software-rasterizer \
      --disable-background-networking \
      --disable-default-apps \
      --disable-sync \
      --disable-translate \
      --disable-notifications \
      --no-first-run \
      --no-default-browser-check \
      --password-store=basic \
      --use-mock-keychain \
      --user-data-dir=/data/chrome-profile \
      --remote-debugging-address=127.0.0.1 \
      --remote-debugging-port=9222 \
      --window-position=0,0 \
      --window-size="${W},${H}" \
      $EXT_ARGS \
      about:blank \
      >/tmp/chromium.log 2>&1 || true
    sleep 1
  done
) &

exec python3 -u /app/server.py
