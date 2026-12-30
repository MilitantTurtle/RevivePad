"""Legacy iPad Browser Hub — streams real Chromium tabs to Safari 12+ PWAs over WebSocket.
Single shared Chromium process with on-demand screencasting, idle tab auto-close,
uBlock Origin Lite + SponsorBlock support, and PBKDF2-SHA256 passcode lock.
"""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import struct
import time
import urllib.parse
import zipfile
import zlib
from pathlib import Path
from aiohttp import web, ClientSession, WSMsgType

PORT = int(os.environ.get("PORT", "8690"))
VIEW_W = int(os.environ.get("VIEW_WIDTH", "1024"))
VIEW_H = int(os.environ.get("VIEW_HEIGHT", "768"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
AUTH_FILE = DATA_DIR / "auth.json"
APPS_FILE = DATA_DIR / "apps.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
YT_STATE_FILE = DATA_DIR / "yt_state.json"
DEFAULT_APPS_FILE = Path(__file__).parent / "apps.default.json"
EXT_ROOTS = (Path("/opt/extensions"), DATA_DIR / "extensions")
EXT_LABELS = {
    "ubol": "uBlock Origin Lite (Ad & Tracker Blocker)",
    "sponsorblock": "SponsorBlock (YouTube Sponsor Skipper)",
}
WEB_DIR = Path(__file__).parent / "web"
CDP_HTTP = "http://127.0.0.1:9222"
COOKIE_NAME = "ipd_auth"
MOBILE_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Mobile Safari/537.36"

_fail_log = {}
_icon_cache = {}
_hls_jobs = {}  # job_id -> {"dir": Path, "proc": Process, "ts": float, "v_url": str, "a_url": str}
HLS_ROOT = Path("/tmp/revivepad-hls")

# Tiny 5x7 bitmap glyphs for crisp auto-generated Home Screen icons (no Pillow needed)
_FONT_5X7 = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
}


def _hex_to_rgb(hx: str):
    hx = (hx or "#5865F2").lstrip("#")
    if len(hx) != 6:
        return (88, 101, 242)
    try:
        return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
    except ValueError:
        return (88, 101, 242)


def _render_icon_png(color_hex: str, glyph: str) -> bytes:
    key = (color_hex, glyph)
    if key in _icon_cache:
        return _icon_cache[key]
    W = H = 180
    br, bg, bb = _hex_to_rgb(color_hex)
    ch = (glyph or "W").strip()[:1].upper()
    bmp = _FONT_5X7.get(ch, _FONT_5X7["W"])
    scale = 14
    gw, gh = 5 * scale, 7 * scale
    ox, oy = (W - gw) // 2, (H - gh) // 2
    rows = []
    for y in range(H):
        row = bytearray([0])
        # Subtle vertical gradient
        shade = 1.0 - (y / float(H)) * 0.16
        r0, g0, b0 = int(br * shade), int(bg * shade), int(bb * shade)
        for x in range(W):
            r, g, b = r0, g0, b0
            gx, gy = x - ox, y - oy
            if 0 <= gx < gw and 0 <= gy < gh:
                if bmp[gy // scale][gx // scale] == "1":
                    r, g, b = 255, 255, 255
            row.extend((r, g, b, 255))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    _icon_cache[key] = png
    return png


def _load_apps_config() -> dict:
    src = APPS_FILE if APPS_FILE.exists() else DEFAULT_APPS_FILE
    try:
        cfg = json.loads(src.read_text("utf-8"))
        if isinstance(cfg, dict) and isinstance(cfg.get("apps"), list):
            return cfg
    except Exception:
        pass
    return json.loads(DEFAULT_APPS_FILE.read_text("utf-8"))


def _save_apps_config(cfg: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = APPS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), "utf-8")
    tmp.replace(APPS_FILE)


def _load_settings() -> dict:
    if SETTINGS_FILE.exists():
        try:
            d = json.loads(SETTINGS_FILE.read_text("utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {
        "extensions": {},
        "dark_mode": True,
        "invidious_url": "",
        "invidious_insecure": True,
        "sponsorblock_yt": True,
    }


def _save_settings(cfg: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), "utf-8")
    tmp.replace(SETTINGS_FILE)


def _list_extensions():
    settings = _load_settings()
    ext_cfg = settings.get("extensions", {})
    found = []
    for root in EXT_ROOTS:
        if not root.is_dir():
            continue
        for d in sorted(root.iterdir()):
            mf = d / "manifest.json"
            if not mf.is_file():
                continue
            version = ""
            name = EXT_LABELS.get(d.name, d.name)
            try:
                m = json.loads(mf.read_text("utf-8"))
                version = str(m.get("version", ""))
                if d.name not in EXT_LABELS and m.get("name") and not str(m.get("name")).startswith("__MSG_"):
                    name = str(m.get("name"))
            except Exception:
                pass
            found.append({
                "id": d.name,
                "name": name,
                "version": version,
                "enabled": bool(ext_cfg.get(d.name, True)),
                "custom": (root == DATA_DIR / "extensions"),
            })
    return found


def _extract_ext_archive(raw: bytes, dest_dir: Path):
    """Extract a .zip or .crx (CRX2/CRX3) archive safely into dest_dir with manifest.json at root."""
    idx = raw.find(b"PK\x03\x04")
    if idx < 0:
        raise ValueError("Not a valid ZIP or CRX extension archive")
    zf = zipfile.ZipFile(io.BytesIO(raw[idx:]))
    names = [n for n in zf.namelist() if not n.startswith("__MACOSX/")]
    # Detect if everything is wrapped in a single top-level directory
    prefix = ""
    if "manifest.json" not in names:
        candidates = [n for n in names if n.endswith("/manifest.json") and n.count("/") == 1]
        if candidates:
            prefix = candidates[0][:-len("manifest.json")]
        else:
            raise ValueError("Archive does not contain a manifest.json")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = dest_dir.resolve()
    for info in zf.infolist():
        name = info.filename
        if name.startswith("__MACOSX/") or (prefix and not name.startswith(prefix)):
            continue
        rel = name[len(prefix):] if prefix else name
        if not rel or rel.endswith("/"):
            continue
        target = (dest_dir / rel).resolve()
        if not str(target).startswith(str(root_resolved) + os.sep):
            raise ValueError("Unsafe path in archive")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
    mf = dest_dir / "manifest.json"
    if not mf.is_file():
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise ValueError("manifest.json missing after extraction")
    return json.loads(mf.read_text("utf-8"))


def _read_cgroup_memory():
    # Works on Docker cgroups v2 (Debian 13) and falls back to v1
    used_mb = None
    limit_mb = None
    for up, lp in (
        ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.max"),
        ("/sys/fs/cgroup/memory/memory.usage_in_bytes", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    ):
        try:
            u = int(Path(up).read_text().strip())
            used_mb = round(u / (1024 * 1024))
            raw_l = Path(lp).read_text().strip()
            if raw_l != "max":
                lv = int(raw_l)
                if lv < (1 << 50):
                    limit_mb = round(lv / (1024 * 1024))
            break
        except Exception:
            continue
    return used_mb, limit_mb


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:24] or f"app-{secrets.token_hex(2)}"


def _get_app(app_id: str):
    cfg = _load_apps_config()
    for a in cfg.get("apps", []):
        if a.get("id") == app_id:
            return a, cfg
    return None, cfg


def _load_auth():
    if not AUTH_FILE.exists():
        return None
    try:
        return json.loads(AUTH_FILE.read_text("utf-8"))
    except Exception:
        return None


def _save_auth(obj):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = AUTH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), "utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(AUTH_FILE)


def _hash_pin(pin: str, salt_hex: str) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), 150000)
    return dk.hex()


def _make_token(secret_hex: str, ttl_days: int = 365) -> str:
    exp = int(time.time()) + ttl_days * 86400
    nonce = secrets.token_hex(8)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(bytes.fromhex(secret_hex), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_token(token: str, auth_cfg: dict) -> bool:
    if not token or not auth_cfg:
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    exp_s, nonce, sig = parts
    try:
        if int(exp_s) < int(time.time()):
            return False
    except ValueError:
        return False
    payload = f"{exp_s}.{nonce}"
    expected = hmac.new(bytes.fromhex(auth_cfg["secret"]), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _is_authed(request: web.Request) -> bool:
    auth_cfg = _load_auth()
    if not auth_cfg:
        return False
    tok = request.cookies.get(COOKIE_NAME) or request.headers.get("X-IPD-Auth") or request.query.get("token", "")
    return _verify_token(tok, auth_cfg)


def _check_rate_limit(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _fail_log.get(ip, []) if now - t < 60]
    _fail_log[ip] = recent
    return len(recent) < 6


def _record_fail(ip: str):
    _fail_log.setdefault(ip, []).append(time.time())


def _normalize_nav_input(raw: str, search_tmpl: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if re.match(r"^https?://", s, re.I):
        return s
    # Looks like a domain/host (no spaces, has a dot or localhost)
    if " " not in s and ("." in s or s.startswith("localhost")):
        return "https://" + s
    q = urllib.parse.quote_plus(s)
    return (search_tmpl or "https://duckduckgo.com/?q={q}").replace("{q}", q)


class TabSession:
    """Manages a single Chromium tab via CDP, with on-demand screencasting."""
    def __init__(self, hub: "CDPBrowserHub", app_cfg: dict):
        self.hub = hub
        self.app_id = app_cfg["id"]
        self.app_cfg = app_cfg
        self.target_id = None
        self.cdp_ws = None
        self.clients = set()
        self.msg_id = 0
        self.pending = {}
        self.streaming = False
        self.quality = 72
        self.mobile = bool(app_cfg.get("mobile", False))
        self.stage_w = VIEW_W
        self.stage_h = VIEW_H
        self.view_w = VIEW_W
        self.view_h = VIEW_H
        self.last_frame = None
        self.last_url = app_cfg.get("url", "")
        self.last_used = time.time()
        self._reader_task = None
        self._lock = asyncio.Lock()

    async def ensure_open(self) -> bool:
        async with self._lock:
            if self.cdp_ws and not self.cdp_ws.closed and self.target_id:
                return True
            targets = await self.hub.list_pages()
            target = None
            if self.target_id:
                for t in targets:
                    if t.get("id") == self.target_id:
                        target = t
                        break
            if not target:
                # Open a new tab in the shared Chromium browser
                url = self.app_cfg.get("url", "about:blank")
                enc = urllib.parse.quote(url, safe=":/?&=%#")
                try:
                    async with self.hub.http.put(f"{CDP_HTTP}/json/new?{enc}", timeout=5) as resp:
                        if resp.status == 200:
                            target = await resp.json()
                except Exception as e:
                    print(f"[tab:{self.app_id}] createTarget failed: {e}")
                    return False
            if not target or not target.get("webSocketDebuggerUrl"):
                return False
            self.target_id = target["id"]
            self.last_url = target.get("url") or self.last_url
            try:
                self.cdp_ws = await self.hub.http.ws_connect(
                    target["webSocketDebuggerUrl"], max_msg_size=16 * 1024 * 1024
                )
            except Exception as e:
                print(f"[tab:{self.app_id}] ws connect failed: {e}")
                self.cdp_ws = None
                return False
            self.streaming = False
            if self._reader_task and not self._reader_task.done():
                self._reader_task.cancel()
            self._reader_task = asyncio.create_task(self._read_loop())
            await self.send_cdp("Page.enable")
            await self.apply_viewport_and_ua()
            await self.apply_color_scheme()
            return True

    async def apply_viewport_and_ua(self):
        if self.mobile:
            self.view_w = max(360, int(round(self.stage_w * 0.75)))
            self.view_h = max(360, int(round(self.stage_h * 0.75)))
            await self.send_cdp("Emulation.setUserAgentOverride", {
                "userAgent": MOBILE_UA,
                "platform": "Linux armv8l",
            })
            await self.send_cdp("Emulation.setDeviceMetricsOverride", {
                "width": self.view_w,
                "height": self.view_h,
                "deviceScaleFactor": 1.5,
                "mobile": True,
            })
        else:
            self.view_w = self.stage_w
            self.view_h = self.stage_h
            await self.send_cdp("Emulation.setUserAgentOverride", {"userAgent": ""})
            await self.send_cdp("Emulation.setDeviceMetricsOverride", {
                "width": self.view_w,
                "height": self.view_h,
                "deviceScaleFactor": 1,
                "mobile": False,
            })

    def _dark_mode_enabled(self) -> bool:
        return bool(_load_settings().get("dark_mode", True))

    async def apply_color_scheme(self):
        scheme = "dark" if self._dark_mode_enabled() else "light"
        await self.send_cdp("Emulation.setEmulatedMedia", {
            "features": [{"name": "prefers-color-scheme", "value": scheme}]
        })

    async def activate(self):
        if self.target_id:
            try:
                async with self.hub.http.get(f"{CDP_HTTP}/json/activate/{self.target_id}", timeout=3):
                    pass
            except Exception:
                pass

    async def close_tab(self):
        async with self._lock:
            self.streaming = False
            if self._reader_task and not self._reader_task.done():
                self._reader_task.cancel()
            if self.cdp_ws and not self.cdp_ws.closed:
                try:
                    await self.cdp_ws.close()
                except Exception:
                    pass
            self.cdp_ws = None
            if self.target_id:
                tid = self.target_id
                self.target_id = None
                try:
                    async with self.hub.http.get(f"{CDP_HTTP}/json/close/{tid}", timeout=3):
                        pass
                except Exception:
                    pass
            self.last_frame = None
            print(f"[tab:{self.app_id}] closed idle tab to save RAM")

    async def _read_loop(self):
        ws = self.cdp_ws
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_cdp_msg(json.loads(msg.data))
                elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"[tab:{self.app_id}] cdp read error: {e}")
        finally:
            if self.cdp_ws is ws:
                self.cdp_ws = None
                self.streaming = False
                for fut in self.pending.values():
                    if not fut.done():
                        fut.cancel()
                self.pending.clear()

    async def send_cdp(self, method: str, params: dict = None, wait: bool = False):
        if not self.cdp_ws or self.cdp_ws.closed:
            return None
        self.msg_id += 1
        cid = self.msg_id
        payload = {"id": cid, "method": method}
        if params:
            payload["params"] = params
        fut = None
        if wait:
            fut = asyncio.get_event_loop().create_future()
            self.pending[cid] = fut
        try:
            await self.cdp_ws.send_str(json.dumps(payload))
        except Exception:
            self.pending.pop(cid, None)
            return None
        if wait:
            try:
                return await asyncio.wait_for(fut, timeout=5)
            except Exception:
                self.pending.pop(cid, None)
                return None
        return None

    async def _handle_cdp_msg(self, data: dict):
        if "id" in data:
            fut = self.pending.pop(data["id"], None)
            if fut and not fut.done():
                fut.set_result(data.get("result"))
            return
        method = data.get("method")
        if method == "Page.screencastFrame":
            params = data.get("params", {})
            sid = params.get("sessionId")
            b64 = params.get("data")
            if sid is not None:
                await self.send_cdp("Page.screencastFrameAck", {"sessionId": sid})
            if b64:
                jpeg = base64.b64decode(b64)
                self.last_frame = jpeg
                await self._broadcast_bytes(jpeg)
        elif method == "Page.frameNavigated":
            frame = data.get("params", {}).get("frame", {})
            if not frame.get("parentId") and frame.get("url"):
                self.last_url = frame["url"]
                await self._broadcast_json({"type": "url", "url": self.last_url})
        elif method == "Page.loadEventFired":
            if self.clients:
                asyncio.create_task(self._refresh_screencast())

    async def _broadcast_bytes(self, jpeg: bytes):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_bytes(jpeg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.remove_client(ws)

    async def _broadcast_json(self, obj: dict):
        txt = json.dumps(obj)
        for ws in list(self.clients):
            try:
                await ws.send_str(txt)
            except Exception:
                pass

    async def _start_screencast(self):
        if self.streaming or not self.cdp_ws or self.cdp_ws.closed:
            return
        self.streaming = True
        await self.send_cdp("Page.startScreencast", {
            "format": "jpeg",
            "quality": self.quality,
            "maxWidth": self.stage_w,
            "maxHeight": self.stage_h,
            "everyNthFrame": 1,
        })

    async def _stop_screencast(self):
        if not self.streaming or not self.cdp_ws or self.cdp_ws.closed:
            self.streaming = False
            return
        self.streaming = False
        await self.send_cdp("Page.stopScreencast")

    async def _refresh_screencast(self):
        await asyncio.sleep(0.25)
        if not self.clients or not self.cdp_ws or self.cdp_ws.closed:
            return
        await self._stop_screencast()
        await self._start_screencast()

    async def add_client(self, ws: web.WebSocketResponse):
        ok = await self.ensure_open()
        if not ok:
            await ws.send_str(json.dumps({"type": "error", "message": "Chromium starting, retrying..."}))
            return False
        self.last_used = time.time()
        await self.activate()
        self.clients.add(ws)
        await ws.send_str(json.dumps({
            "type": "meta",
            "w": self.view_w,
            "h": self.view_h,
            "quality": self.quality,
            "mobile": self.mobile,
            "url": self.last_url,
            "app": self.app_id,
        }))
        if self.last_frame:
            try:
                await ws.send_bytes(self.last_frame)
            except Exception:
                pass
        if not self.streaming:
            await self._start_screencast()
        else:
            await self._stop_screencast()
            await self._start_screencast()
        # Grab one immediate frame so an idle/already-loaded tab never shows blank
        if not self.last_frame:
            shot = await self.send_cdp("Page.captureScreenshot", {"format": "jpeg", "quality": self.quality}, wait=True)
            b64 = (shot or {}).get("data")
            if b64:
                jpeg = base64.b64decode(b64)
                self.last_frame = jpeg
                try:
                    await ws.send_bytes(jpeg)
                except Exception:
                    pass
        return True

    async def remove_client(self, ws: web.WebSocketResponse):
        self.clients.discard(ws)
        self.last_used = time.time()
        if not self.clients and self.streaming:
            await self._stop_screencast()

    async def handle_input(self, msg: dict, search_tmpl: str):
        self.last_used = time.time()
        t = msg.get("type")
        if t == "click":
            x = int(msg.get("x", 0))
            y = int(msg.get("y", 0))
            btn = "right" if msg.get("button") == "right" else "left"
            clicks = int(msg.get("clicks", 1))
            buttons = 2 if btn == "right" else 1
            await self.send_cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
            for c in range(1, clicks + 1):
                await self.send_cdp("Input.dispatchMouseEvent", {
                    "type": "mousePressed", "x": x, "y": y, "button": btn, "buttons": buttons, "clickCount": c
                })
                await self.send_cdp("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": x, "y": y, "button": btn, "buttons": 0, "clickCount": c
                })
            if btn == "left":
                asyncio.create_task(self._notify_focus_soon())
        elif t == "wheel":
            x = int(msg.get("x", self.view_w // 2))
            y = int(msg.get("y", self.view_h // 2))
            dx = float(msg.get("dx", 0))
            dy = float(msg.get("dy", 0))
            await self.send_cdp("Input.dispatchMouseEvent", {
                "type": "mouseWheel", "x": x, "y": y, "deltaX": dx, "deltaY": dy
            })
        elif t == "text":
            val = str(msg.get("value", ""))
            if val:
                await self.send_cdp("Input.insertText", {"text": val})
            if msg.get("enter"):
                await self._send_special_key("Enter", "Enter", 13)
        elif t == "key":
            key = str(msg.get("key", ""))
            code = str(msg.get("code", key))
            vk = int(msg.get("vk", 0))
            mods = int(msg.get("modifiers", 0))
            await self._send_special_key(key, code, vk, mods)
            if key == "Tab":
                asyncio.create_task(self._notify_focus_soon())
        elif t == "resize":
            w = max(320, min(1920, int(msg.get("w", VIEW_W))))
            h = max(320, min(1440, int(msg.get("h", VIEW_H))))
            if abs(w - self.stage_w) >= 4 or abs(h - self.stage_h) >= 4:
                self.stage_w = w
                self.stage_h = h
                await self.apply_viewport_and_ua()
                if self.streaming:
                    await self._stop_screencast()
                    await self._start_screencast()
                await self._broadcast_json({
                    "type": "meta", "w": self.view_w, "h": self.view_h,
                    "quality": self.quality, "mobile": self.mobile,
                    "url": self.last_url, "app": self.app_id
                })
        elif t == "nav":
            act = msg.get("action")
            if act == "reload":
                await self.send_cdp("Page.reload")
            elif act == "back":
                await self._history_step(-1)
            elif act == "forward":
                await self._history_step(1)
            elif act == "home":
                await self.send_cdp("Page.navigate", {"url": self.app_cfg.get("url", "about:blank")})
            elif act == "goto":
                dest = _normalize_nav_input(str(msg.get("url", "")), search_tmpl)
                if dest:
                    await self.send_cdp("Page.navigate", {"url": dest})
            elif act == "ua":
                self.mobile = not self.mobile
                await self.apply_viewport_and_ua()
                if self.streaming:
                    await self._stop_screencast()
                    await self._start_screencast()
                await self.send_cdp("Page.reload", {"ignoreCache": True})
                await self._broadcast_json({
                    "type": "meta", "w": self.view_w, "h": self.view_h,
                    "quality": self.quality, "mobile": self.mobile,
                    "url": self.last_url, "app": self.app_id
                })
            elif act == "quality":
                q = int(msg.get("quality", 72))
                self.quality = max(35, min(92, q))
                if self.streaming:
                    await self._stop_screencast()
                    await self._start_screencast()
                await self._broadcast_json({
                    "type": "meta", "w": self.view_w, "h": self.view_h,
                    "quality": self.quality, "mobile": self.mobile,
                    "url": self.last_url, "app": self.app_id
                })

    async def _history_step(self, delta: int):
        res = await self.send_cdp("Page.getNavigationHistory", wait=True)
        if not res:
            return
        idx = res.get("currentIndex", 0) + delta
        entries = res.get("entries", [])
        if 0 <= idx < len(entries):
            await self.send_cdp("Page.navigateToHistoryEntry", {"entryId": entries[idx]["id"]})

    async def _notify_focus_soon(self):
        await asyncio.sleep(0.08)
        res = await self.send_cdp("Runtime.evaluate", {
            "expression": "(function(){var a=document.activeElement;if(!a)return '{}';var t=a.tagName||'';var f=(t==='INPUT'||t==='TEXTAREA'||!!a.isContentEditable);return JSON.stringify({focused:f,isPassword:(t==='INPUT'&&a.type==='password')});})()",
            "returnByValue": True,
        }, wait=True)
        val = (res or {}).get("result", {}).get("value")
        if not val:
            return
        try:
            info = json.loads(val)
        except Exception:
            return
        await self._broadcast_json({
            "type": "input_focus",
            "focused": bool(info.get("focused")),
            "isPassword": bool(info.get("isPassword")),
        })

    async def _send_special_key(self, key: str, code: str, vk: int, modifiers: int = 0):
        base = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": modifiers}
        if key == "Enter":
            base["text"] = "\r"
            base["unmodifiedText"] = "\r"
        await self.send_cdp("Input.dispatchKeyEvent", dict(type="rawKeyDown", **base))
        if key == "Enter":
            await self.send_cdp("Input.dispatchKeyEvent", dict(type="char", **base))
        await self.send_cdp("Input.dispatchKeyEvent", dict(type="keyUp", **base))


class CDPBrowserHub:
    """Coordinates multiple TabSessions on a single Chromium instance + idle reaper."""
    def __init__(self):
        self.http = None
        self.sessions = {}  # app_id -> TabSession
        self._reaper_task = None

    async def start(self):
        self.http = ClientSession()
        self._reaper_task = asyncio.create_task(self._reaper_loop())

    async def stop(self):
        if self._reaper_task:
            self._reaper_task.cancel()
        for sess in list(self.sessions.values()):
            if sess.cdp_ws and not sess.cdp_ws.closed:
                try:
                    await sess.cdp_ws.close()
                except Exception:
                    pass
        if self.http:
            await self.http.close()

    async def list_pages(self):
        try:
            async with self.http.get(f"{CDP_HTTP}/json/list", timeout=3) as resp:
                targets = await resp.json()
            return [t for t in targets if t.get("type") == "page"]
        except Exception:
            return []

    def get_session(self, app_cfg: dict) -> TabSession:
        aid = app_cfg["id"]
        sess = self.sessions.get(aid)
        if not sess:
            sess = TabSession(self, app_cfg)
            self.sessions[aid] = sess
        else:
            sess.app_cfg = app_cfg
        return sess

    async def _reaper_loop(self):
        while True:
            await asyncio.sleep(60)
            cfg = _load_apps_config()
            idle_sec = max(2, int(cfg.get("idle_tab_minutes", 15))) * 60
            now = time.time()
            for sess in list(self.sessions.values()):
                if sess.app_cfg.get("keep_alive"):
                    continue
                if sess.target_id and not sess.clients and (now - sess.last_used) > idle_sec:
                    await sess.close_tab()


hub = CDPBrowserHub()


# ---- Auth API ----
async def api_auth_status(request: web.Request):
    cfg = _load_auth()
    return web.json_response({"configured": bool(cfg), "authenticated": _is_authed(request)})


async def api_auth_setup(request: web.Request):
    if _load_auth():
        return web.json_response({"ok": False, "error": "Passcode already set"}, status=403)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid request"}, status=400)
    pin = str(body.get("pin", "")).strip()
    if len(pin) < 4:
        return web.json_response({"ok": False, "error": "Use at least 4 characters"}, status=400)
    salt = secrets.token_hex(16)
    secret = secrets.token_hex(32)
    cfg = {"salt": salt, "hash": _hash_pin(pin, salt), "secret": secret, "created": int(time.time())}
    _save_auth(cfg)
    tok = _make_token(secret)
    resp = web.json_response({"ok": True, "token": tok})
    resp.set_cookie(COOKIE_NAME, tok, max_age=365 * 86400, httponly=True, samesite="Lax", path="/")
    return resp


async def api_auth_login(request: web.Request):
    cfg = _load_auth()
    if not cfg:
        return web.json_response({"ok": False, "error": "No passcode configured yet"}, status=400)
    ip = request.remote or "unknown"
    if not _check_rate_limit(ip):
        return web.json_response({"ok": False, "error": "Too many tries — wait 1 minute"}, status=429)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid request"}, status=400)
    pin = str(body.get("pin", "")).strip()
    if not hmac.compare_digest(_hash_pin(pin, cfg["salt"]), cfg["hash"]):
        _record_fail(ip)
        return web.json_response({"ok": False, "error": "Wrong passcode"}, status=401)
    remember = body.get("remember", True)
    tok = _make_token(cfg["secret"], ttl_days=365 if remember else 1)
    resp = web.json_response({"ok": True, "token": tok})
    if remember:
        resp.set_cookie(COOKIE_NAME, tok, max_age=365 * 86400, httponly=True, samesite="Lax", path="/")
    else:
        resp.set_cookie(COOKIE_NAME, tok, httponly=True, samesite="Lax", path="/")
    return resp


async def api_auth_logout(request: web.Request):
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE_NAME, path="/")
    return resp


async def api_apps(request: web.Request):
    cfg = _load_apps_config()
    out = []
    for a in cfg.get("apps", []):
        sess = hub.sessions.get(a["id"])
        out.append({
            "id": a["id"],
            "name": a["name"],
            "color": a.get("color", "#5865F2"),
            "glyph": a.get("glyph", a["name"][:1]),
            "toolbar": bool(a.get("toolbar", False)),
            "keep_alive": bool(a.get("keep_alive", False)),
            "open": bool(sess and sess.target_id),
        })
    return web.json_response({"apps": out, "idle_tab_minutes": cfg.get("idle_tab_minutes", 15)})


async def api_close_tab(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False}, status=401)
    app_id = request.match_info.get("app_id", "")
    sess = hub.sessions.get(app_id)
    if sess and sess.target_id:
        await sess.close_tab()
    return web.json_response({"ok": True})


async def api_settings_get(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    cfg = _load_apps_config()
    apps = []
    for a in cfg.get("apps", []):
        sess = hub.sessions.get(a["id"])
        item = dict(a)
        item["open"] = bool(sess and sess.target_id)
        item["viewers"] = len(sess.clients) if sess else 0
        apps.append(item)
    used_mb, limit_mb = _read_cgroup_memory()
    pages = await hub.list_pages()
    return web.json_response({
        "ok": True,
        "idle_tab_minutes": int(cfg.get("idle_tab_minutes", 15)),
        "search_url": cfg.get("search_url", "https://duckduckgo.com/?q={q}"),
        "dark_mode": bool(_load_settings().get("dark_mode", True)),
        "invidious_url": str(_load_settings().get("invidious_url", "")),
        "invidious_insecure": bool(_load_settings().get("invidious_insecure", True)),
        "sponsorblock_yt": bool(_load_settings().get("sponsorblock_yt", True)),
        "apps": apps,
        "extensions": _list_extensions(),
        "system": {
            "ram_used_mb": used_mb,
            "ram_limit_mb": limit_mb,
            "chromium_pages": len(pages),
        },
    })


async def api_settings_save(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    cfg = _load_apps_config()
    if "idle_tab_minutes" in body:
        try:
            cfg["idle_tab_minutes"] = max(2, min(1440, int(body["idle_tab_minutes"])))
        except (TypeError, ValueError):
            pass
    if "search_url" in body:
        su = str(body["search_url"]).strip()
        if su.startswith("http://") or su.startswith("https://"):
            cfg["search_url"] = su
    if isinstance(body.get("apps"), list) and body["apps"]:
        cleaned = []
        seen = set()
        for a in body["apps"]:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name", "")).strip()[:32]
            url = str(a.get("url", "")).strip()
            if not name or not url:
                continue
            if not re.match(r"^https?://", url, re.I):
                url = "https://" + url
            aid = _slugify(str(a.get("id") or name))
            while aid in seen:
                aid = aid[:20] + "-" + secrets.token_hex(1)
            seen.add(aid)
            color = str(a.get("color", "#5865F2")).strip()
            if not re.match(r"^#[0-9a-fA-F]{6}$", color):
                color = "#5865F2"
            glyph = (str(a.get("glyph", "")).strip() or name[:1]).upper()[:1]
            cleaned.append({
                "id": aid,
                "name": name,
                "url": url,
                "color": color,
                "glyph": glyph,
                "toolbar": bool(a.get("toolbar", True)),
                "keep_alive": bool(a.get("keep_alive", False)),
            })
        if cleaned:
            cfg["apps"] = cleaned
            _icon_cache.clear()
    _save_apps_config(cfg)

    ext_changed = False
    if isinstance(body.get("extensions"), dict):
        s = _load_settings()
        old_ext = dict(s.get("extensions", {}))
        new_ext = {str(k): bool(v) for k, v in body["extensions"].items()}
        s["extensions"] = new_ext
        _save_settings(s)
        ext_changed = (old_ext != new_ext)

    if "dark_mode" in body:
        s = _load_settings()
        s["dark_mode"] = bool(body["dark_mode"])
        _save_settings(s)
        for sess in list(hub.sessions.values()):
            if sess.cdp_ws and not sess.cdp_ws.closed:
                await sess.apply_color_scheme()

    if any(k in body for k in ("invidious_url", "invidious_insecure", "sponsorblock_yt")):
        s = _load_settings()
        if "invidious_url" in body:
            u = str(body["invidious_url"] or "").strip().rstrip("/")
            if not u or u.startswith("http://") or u.startswith("https://"):
                s["invidious_url"] = u
        if "invidious_insecure" in body:
            s["invidious_insecure"] = bool(body["invidious_insecure"])
        if "sponsorblock_yt" in body:
            s["sponsorblock_yt"] = bool(body["sponsorblock_yt"])
        _save_settings(s)

    return web.json_response({"ok": True, "restart_needed": ext_changed})


async def api_extensions_install(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid request"}, status=400)
    src = str(body.get("source", "")).strip()
    if not src:
        return web.json_response({"ok": False, "error": "Enter a Chrome Web Store URL, Extension ID, or .zip URL"}, status=400)

    cws_match = re.search(r"(?:^|/)([a-p]{32})(?:[/?#]|$)", src)
    if cws_match and ("chromewebstore.google.com" in src or "chrome.google.com/webstore" in src or re.fullmatch(r"[a-p]{32}", src)):
        ext_id = cws_match.group(1)
        dl_url = (
            "https://clients2.google.com/service/update2/crx?response=redirect"
            "&prodversion=135.0.0.0&acceptformat=crx2,crx3&x=id%3D" + ext_id + "%26uc"
        )
    elif re.match(r"^https?://", src, re.I):
        dl_url = src
        fname = urllib.parse.urlparse(src).path.rsplit("/", 1)[-1]
        ext_id = _slugify(re.sub(r"\.(zip|crx)$", "", fname, flags=re.I))
    else:
        return web.json_response({"ok": False, "error": "Unrecognized URL or 32-letter Chrome Extension ID"}, status=400)

    try:
        async with hub.http.get(dl_url, timeout=45, headers={"User-Agent": "Mozilla/5.0"}) as resp:
            if resp.status != 200:
                return web.json_response({"ok": False, "error": f"Download failed (HTTP {resp.status})"}, status=400)
            raw = await resp.read()
            if len(raw) > 50 * 1024 * 1024:
                return web.json_response({"ok": False, "error": "Extension archive too large (>50 MB)"}, status=400)
    except Exception as e:
        return web.json_response({"ok": False, "error": f"Download error: {e}"}, status=400)

    dest = DATA_DIR / "extensions" / ext_id
    try:
        manifest = _extract_ext_archive(raw, dest)
    except Exception as e:
        shutil.rmtree(dest, ignore_errors=True)
        return web.json_response({"ok": False, "error": str(e)}, status=400)

    s = _load_settings()
    s.setdefault("extensions", {})[ext_id] = True
    _save_settings(s)
    return web.json_response({
        "ok": True,
        "id": ext_id,
        "name": str(manifest.get("name", ext_id)),
        "version": str(manifest.get("version", "")),
        "restart_needed": True,
    })


async def api_extensions_remove(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    ext_id = request.match_info.get("ext_id", "")
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", ext_id):
        return web.json_response({"ok": False, "error": "Invalid extension ID"}, status=400)
    target = (DATA_DIR / "extensions" / ext_id).resolve()
    base = (DATA_DIR / "extensions").resolve()
    if not str(target).startswith(str(base) + os.sep) or not target.is_dir():
        return web.json_response({"ok": False, "error": "Only user-installed extensions can be removed"}, status=400)
    shutil.rmtree(target, ignore_errors=True)
    s = _load_settings()
    s.get("extensions", {}).pop(ext_id, None)
    _save_settings(s)
    return web.json_response({"ok": True, "restart_needed": True})


async def api_chromium_restart(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    # Close cached CDP sockets and terminate Chromium; entrypoint.sh relaunches it with fresh flags
    for sess in list(hub.sessions.values()):
        sess.target_id = None
        sess.streaming = False
        sess.last_frame = None
        if sess.cdp_ws and not sess.cdp_ws.closed:
            try:
                await sess.cdp_ws.close()
            except Exception:
                pass
        sess.cdp_ws = None
    proc = await asyncio.create_subprocess_exec("pkill", "-TERM", "-f", "chromium")
    await proc.wait()
    return web.json_response({"ok": True})


async def api_tabs_close_idle(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    closed = 0
    for sess in list(hub.sessions.values()):
        if sess.target_id and not sess.clients:
            await sess.close_tab()
            closed += 1
    return web.json_response({"ok": True, "closed": closed})


async def api_auth_change(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    cfg = _load_auth()
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid request"}, status=400)
    cur = str(body.get("current", "")).strip()
    nxt = str(body.get("new_pin", "")).strip()
    if not cfg or not hmac.compare_digest(_hash_pin(cur, cfg["salt"]), cfg["hash"]):
        return web.json_response({"ok": False, "error": "Current passcode is wrong"}, status=401)
    if len(nxt) < 4:
        return web.json_response({"ok": False, "error": "New passcode needs 4+ characters"}, status=400)
    salt = secrets.token_hex(16)
    secret = secrets.token_hex(32)
    _save_auth({"salt": salt, "hash": _hash_pin(nxt, salt), "secret": secret, "created": int(time.time())})
    tok = _make_token(secret)
    resp = web.json_response({"ok": True, "token": tok})
    resp.set_cookie(COOKIE_NAME, tok, max_age=365 * 86400, httponly=True, samesite="Lax", path="/")
    return resp


async def settings_page_handler(request: web.Request):
    return web.FileResponse(WEB_DIR / "settings.html", headers={"Cache-Control": "no-cache"})


async def icon_handler(request: web.Request):
    app_id = request.match_info.get("app_id", "")
    app_cfg, _ = _get_app(app_id)
    if app_cfg:
        png = _render_icon_png(app_cfg.get("color", "#5865F2"), app_cfg.get("glyph", app_cfg["name"][:1]))
    else:
        png = _render_icon_png("#2563EB", "H")
    return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


async def hub_handler(request: web.Request):
    return web.FileResponse(WEB_DIR / "hub.html", headers={"Cache-Control": "no-cache"})


async def manifest_handler(request: web.Request):
    app_id = request.match_info.get("app_id", "")
    app_cfg, _ = _get_app(app_id)
    if not app_cfg:
        return web.json_response({"error": "Not found"}, status=404)
    return web.json_response({
        "name": app_cfg["name"],
        "short_name": app_cfg["name"],
        "start_url": f"/app/{app_cfg['id']}",
        "scope": "/",
        "display": "standalone",
        "background_color": "#1e1f22",
        "theme_color": app_cfg.get("color", "#1e1f22"),
        "icons": [{"src": f"/icon/{app_cfg['id']}.png", "sizes": "180x180", "type": "image/png"}],
    }, content_type="application/manifest+json")


async def app_page_handler(request: web.Request):
    app_id = request.match_info.get("app_id", "")
    app_cfg, _ = _get_app(app_id)
    if not app_cfg:
        raise web.HTTPFound("/")
    # If Invidious is configured, serve the native iOS 12 HTML5 YouTube PWA for /app/youtube
    if app_id == "youtube" and _load_settings().get("invidious_url") and request.query.get("mode") != "chromium":
        return web.FileResponse(
            WEB_DIR / "youtube.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
    html = (WEB_DIR / "index.html").read_text("utf-8")
    # Inject per-app PWA title, theme color, icon, and initial config cleanly
    html = html.replace("__APP_TITLE__", app_cfg["name"])
    html = html.replace("__APP_COLOR__", app_cfg.get("color", "#1e1f22"))
    html = html.replace("__APP_ICON__", f"/icon/{app_cfg['id']}.png")
    html = html.replace("__APP_ID__", app_cfg["id"])
    html = html.replace("__APP_TOOLBAR__", "1" if app_cfg.get("toolbar") else "0")
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


async def ws_handler(request: web.Request):
    if not _is_authed(request):
        return web.Response(status=401, text="Unauthorized")
    app_id = request.query.get("app", "discord")
    app_cfg, full_cfg = _get_app(app_id)
    if not app_cfg:
        return web.Response(status=404, text="Unknown app")
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    print(f"[ws] connect app={app_id} remote={request.remote}")
    sess = hub.get_session(app_cfg)
    ok = await sess.add_client(ws)
    if not ok:
        await ws.close()
        return ws
    search_tmpl = full_cfg.get("search_url", "https://duckduckgo.com/?q={q}")
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                    await sess.handle_input(data, search_tmpl)
                except Exception:
                    pass
            elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                break
    finally:
        print(f"[ws] disconnect app={app_id} remote={request.remote}")
        await sess.remove_client(ws)
    return ws


# ---- Native Invidious + SponsorBlock YouTube API ----
def _load_yt_state() -> dict:
    if YT_STATE_FILE.exists():
        try:
            d = json.loads(YT_STATE_FILE.read_text("utf-8"))
            if isinstance(d, dict):
                d.setdefault("subs", [])
                d.setdefault("watch_later", [])
                d.setdefault("history", [])
                return d
        except Exception:
            pass
    return {"subs": [], "watch_later": [], "history": []}


def _save_yt_state(d: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = YT_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2), "utf-8")
    tmp.replace(YT_STATE_FILE)


async def api_yt_state(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    return web.json_response({"ok": True, **_load_yt_state()})


async def api_yt_sub_toggle(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False}, status=400)
    cid = str(body.get("authorId", "")).strip()
    name = str(body.get("author", "")).strip()[:80]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", cid):
        return web.json_response({"ok": False, "error": "Invalid channel ID"}, status=400)
    st = _load_yt_state()
    subs = st["subs"]
    existing = [s for s in subs if s.get("id") == cid]
    if existing:
        st["subs"] = [s for s in subs if s.get("id") != cid]
        subscribed = False
    else:
        st["subs"].append({"id": cid, "name": name or cid})
        subscribed = True
    _save_yt_state(st)
    return web.json_response({"ok": True, "subscribed": subscribed, "subs": st["subs"]})


async def api_yt_watchlater_toggle(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False}, status=400)
    vid = str(body.get("id", "")).strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
        return web.json_response({"ok": False}, status=400)
    st = _load_yt_state()
    wl = st["watch_later"]
    if any(x.get("id") == vid for x in wl):
        st["watch_later"] = [x for x in wl if x.get("id") != vid]
        saved = False
    else:
        st["watch_later"].insert(0, {
            "id": vid,
            "title": str(body.get("title", ""))[:140],
            "author": str(body.get("author", ""))[:80],
            "authorId": str(body.get("authorId", "")),
            "length": int(body.get("length") or 0),
        })
        st["watch_later"] = st["watch_later"][:200]
        saved = True
    _save_yt_state(st)
    return web.json_response({"ok": True, "saved": saved, "watch_later": st["watch_later"]})


async def api_yt_history_add(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False}, status=400)
    vid = str(body.get("id", "")).strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
        return web.json_response({"ok": False}, status=400)
    st = _load_yt_state()
    hist = [x for x in st["history"] if x.get("id") != vid]
    hist.insert(0, {
        "id": vid,
        "title": str(body.get("title", ""))[:140],
        "author": str(body.get("author", ""))[:80],
        "authorId": str(body.get("authorId", "")),
        "length": int(body.get("length") or 0),
        "ts": int(time.time()),
    })
    st["history"] = hist[:100]
    _save_yt_state(st)
    return web.json_response({"ok": True})


async def api_yt_feed(request: web.Request):
    """Build a unified Subscriptions Home feed from up to 15 subscribed channels."""
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    base, ssl_opt, _ = _invidious_cfg()
    if not base:
        return web.json_response({"ok": False, "error": "Invidious URL not configured"}, status=400)
    subs = _load_yt_state().get("subs", [])
    if not subs:
        return web.json_response({"ok": True, "empty_subs": True, "videos": []})

    sem = asyncio.Semaphore(8)

    async def fetch_one(sub):
        async with sem:
            try:
                async with hub.http.get(f"{base}/api/v1/channels/{sub['id']}/videos", ssl=ssl_opt, timeout=10) as r:
                    if r.status != 200:
                        return []
                    data = await r.json()
                    vids = data.get("videos", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
                    out = []
                    for it in vids[:4]:
                        vid = it.get("videoId")
                        if not vid or it.get("liveNow") or it.get("isUpcoming"):
                            continue
                        out.append({
                            "id": vid,
                            "title": it.get("title", ""),
                            "author": it.get("author") or sub.get("name", ""),
                            "authorId": it.get("authorId") or sub["id"],
                            "length": int(it.get("lengthSeconds") or 0),
                            "views": int(it.get("viewCount") or 0),
                            "published": it.get("publishedText", ""),
                            "publishedTs": int(it.get("published") or 0),
                        })
                    return out
            except Exception:
                return []

    results = await asyncio.gather(*(fetch_one(s) for s in subs[:40]))
    merged = [v for batch in results for v in batch]
    merged.sort(key=lambda x: x.get("publishedTs", 0), reverse=True)
    return web.json_response({"ok": True, "empty_subs": False, "videos": merged[:60]})


async def api_yt_import_csv(request: web.Request):
    """Import YouTube subscriptions from CSV, JSON, OPML, or plain channel URLs/@handles."""
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid request"}, status=400)
    raw = str(body.get("csv", "")).strip()
    if not raw:
        return web.json_response({"ok": False, "error": "Nothing to import"}, status=400)
    st = _load_yt_state()
    existing_ids = {s["id"] for s in st["subs"]}
    added = 0

    def add_sub(cid: str, name: str):
        nonlocal added
        if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", cid) and cid not in existing_ids:
            st["subs"].append({"id": cid, "name": (name or cid).strip()[:80]})
            existing_ids.add(cid)
            added += 1

    # 1) Try JSON (Invidious / NewPipe / FreeTube export)
    parsed_json = None
    if raw.startswith("{") or raw.startswith("["):
        try:
            parsed_json = json.loads(raw)
        except Exception:
            parsed_json = None
    if parsed_json is not None:
        items = parsed_json.get("subscriptions", []) if isinstance(parsed_json, dict) else parsed_json
        for it in (items if isinstance(items, list) else []):
            if isinstance(it, str):
                add_sub(it, it)
            elif isinstance(it, dict):
                cid = str(it.get("id") or it.get("channel_id") or it.get("authorId") or "")
                if not cid and it.get("url"):
                    m = re.search(r"(UC[a-zA-Z0-9_-]{22})", str(it["url"]))
                    if m:
                        cid = m.group(1)
                add_sub(cid, str(it.get("name") or it.get("title") or it.get("author") or cid))
    else:
        # 2) OPML XML, Google Takeout CSV, or plain URLs / @handles (one per line)
        handles_to_resolve = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            # OPML XML outline
            om = re.search(r'title="([^"]+)".*?(UC[a-zA-Z0-9_-]{22})', line)
            if om:
                add_sub(om.group(2), om.group(1))
                continue
            # Direct UC... channel ID (CSV or URL)
            cm = re.search(r"(UC[a-zA-Z0-9_-]{22})", line)
            if cm:
                cid = cm.group(1)
                parts = [p.strip().strip('"') for p in line.split(",")]
                name = parts[2] if len(parts) >= 3 and parts[2] else (parts[1] if len(parts) >= 2 and not parts[1].startswith("http") else cid)
                add_sub(cid, name)
                continue
            # @handle or youtube.com/@handle (optional ",Channel Name")
            hm = re.search(r"(@[a-zA-Z0-9._-]{2,50})", line)
            if hm:
                handle = hm.group(1)
                parts = [p.strip().strip('"') for p in line.split(",")]
                label = parts[1] if len(parts) >= 2 and parts[1] else handle
                handles_to_resolve.append((handle, label))

        base, ssl_opt, _ = _invidious_cfg()
        if base and handles_to_resolve:
            sem = asyncio.Semaphore(10)

            async def resolve_handle(handle, label):
                async with sem:
                    try:
                        q = urllib.parse.quote_plus(handle)
                        async with hub.http.get(f"{base}/api/v1/search?q={q}&type=channel", ssl=ssl_opt, timeout=10) as r:
                            if r.status != 200:
                                return None
                            arr = await r.json()
                            if isinstance(arr, list) and arr:
                                cid = arr[0].get("authorId") or ""
                                nm = arr[0].get("author") or label
                                return (cid, nm)
                    except Exception:
                        return None
                    return None

            resolved = await asyncio.gather(*(resolve_handle(h, l) for h, l in handles_to_resolve[:500]))
            for item in resolved:
                if item:
                    add_sub(item[0], item[1])

    st["subs"].sort(key=lambda s: (s.get("name") or "").lower())
    _save_yt_state(st)
    return web.json_response({"ok": True, "added": added, "total": len(st["subs"])})


def _invidious_cfg():
    s = _load_settings()
    base = str(s.get("invidious_url") or "").strip().rstrip("/")
    ssl_opt = False if s.get("invidious_insecure", True) else None
    sb = bool(s.get("sponsorblock_yt", True))
    return base, ssl_opt, sb


async def api_yt_search(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    base, ssl_opt, _ = _invidious_cfg()
    if not base:
        return web.json_response({"ok": False, "error": "Invidious URL not configured"}, status=400)
    q = (request.query.get("q") or "").strip()
    if q:
        url = f"{base}/api/v1/search?q={urllib.parse.quote_plus(q)}&type=video"
    else:
        url = f"{base}/api/v1/trending"
    try:
        async with hub.http.get(url, ssl=ssl_opt, timeout=15) as r:
            if r.status != 200:
                return web.json_response({"ok": False, "error": f"Invidious HTTP {r.status}"}, status=502)
            items = await r.json()
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=502)
    out = []
    for it in (items if isinstance(items, list) else [])[:40]:
        vid = it.get("videoId")
        if not vid or it.get("liveNow") or it.get("isUpcoming"):
            continue
        out.append({
            "id": vid,
            "title": it.get("title", ""),
            "author": it.get("author", ""),
            "authorId": it.get("authorId", ""),
            "length": int(it.get("lengthSeconds") or 0),
            "views": int(it.get("viewCount") or 0),
            "published": it.get("publishedText", ""),
        })
        if len(out) >= 30:
            break
    return web.json_response({"ok": True, "videos": out})


async def api_yt_channel(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    base, ssl_opt, _ = _invidious_cfg()
    cid = request.match_info.get("author_id", "")
    if not base or not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}", cid):
        return web.json_response({"ok": False, "error": "Invalid channel"}, status=400)
    try:
        async with hub.http.get(f"{base}/api/v1/channels/{cid}/videos", ssl=ssl_opt, timeout=15) as r:
            data = await r.json()
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=502)
    vids = data.get("videos", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    out = []
    for it in vids[:30]:
        vid = it.get("videoId")
        if not vid:
            continue
        out.append({
            "id": vid,
            "title": it.get("title", ""),
            "author": it.get("author", ""),
            "authorId": it.get("authorId", cid),
            "length": int(it.get("lengthSeconds") or 0),
            "views": int(it.get("viewCount") or 0),
            "published": it.get("publishedText", ""),
        })
    return web.json_response({"ok": True, "videos": out})


async def _fetch_sponsorblock(video_id: str):
    cats = urllib.parse.quote('["sponsor","selfpromo","interaction","intro","outro"]')
    url = f"https://sponsor.ajay.app/api/skipSegments?videoID={video_id}&categories={cats}"
    try:
        async with hub.http.get(url, timeout=2.5) as r:
            if r.status != 200:
                return []
            arr = await r.json()
            return [
                {"start": float(x["segment"][0]), "end": float(x["segment"][1]), "cat": str(x.get("category", "sponsor"))}
                for x in arr if isinstance(x.get("segment"), list) and len(x["segment"]) == 2
            ]
    except Exception:
        return []


async def api_yt_video(request: web.Request):
    if not _is_authed(request):
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    base, ssl_opt, sb_on = _invidious_cfg()
    vid = request.match_info.get("video_id", "")
    if not base or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
        return web.json_response({"ok": False, "error": "Invalid video ID"}, status=400)

    sb_task = asyncio.create_task(_fetch_sponsorblock(vid)) if sb_on else None
    try:
        async with hub.http.get(f"{base}/api/v1/videos/{vid}?local=true", ssl=ssl_opt, timeout=20) as r:
            if r.status != 200:
                return web.json_response({"ok": False, "error": f"Invidious HTTP {r.status}"}, status=502)
            d = await r.json()
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=502)

    # Issue a signed token directly into stream/caption URLs so iOS AVPlayer (which drops cookies) plays cleanly
    auth_cfg = _load_auth()
    media_tok = _make_token(auth_cfg["secret"], ttl_days=1) if auth_cfg else ""
    tok_q = ("&token=" + urllib.parse.quote(media_tok, safe="")) if media_tok else ""

    streams = []
    # 1) Adaptive H.264 (avc1) + AAC (mp4a) via zero-transcode ffmpeg HLS remux (unlocks 720p/1080p & videos without formatStreams)
    adaptive = d.get("adaptiveFormats", []) or []
    best_audio = None
    for af in adaptive:
        t = (af.get("type") or "").lower()
        if "audio/mp4" in t and "mp4a" in t and af.get("url"):
            if not best_audio or int(af.get("bitrate") or 0) > int(best_audio.get("bitrate") or 0):
                best_audio = af
    if best_audio:
        a_rel = _to_rel_path(best_audio["url"])
        seen_q = set()
        h264_list = []
        for vf in adaptive:
            t = (vf.get("type") or "").lower()
            ql = str(vf.get("qualityLabel") or "")
            vurl = vf.get("url") or ""
            if "source=yt_live_broadcast" in vurl and "live=1" in vurl:
                continue
            if "video/mp4" in t and "avc1" in t and vurl and ql:
                # Prefer 1080p, 720p, 480p, 360p (cap at 1080p for iPad Air 1 A7 decoder)
                m = re.match(r"(\d+)", ql)
                height = int(m.group(1)) if m else 0
                if 360 <= height <= 1080 and ql not in seen_q:
                    seen_q.add(ql)
                    h264_list.append((height, ql, _to_rel_path(vf["url"]), str(vf.get("itag", ""))))
        # Sort 720p first (sweet spot for iPad Air 1), then 1080p, 480p, 360p
        h264_list.sort(key=lambda x: (0 if x[0] == 720 else (1 if x[0] == 1080 else (2 if x[0] == 480 else 3)), -x[0]))
        for height, ql, v_rel, itag in h264_list:
            job_id = _register_hls_job(vid, itag, v_rel, a_rel)
            streams.append({
                "label": ql + " HD",
                "itag": itag,
                "url": f"/api/yt/hls/{job_id}/index.m3u8?{tok_q.lstrip('&')}",
            })

    # 2) Legacy muxed formatStreams (instant MP4 fallback)
    for f in reversed(d.get("formatStreams", []) or []):
        u = f.get("url") or ""
        if not u:
            continue
        rel = _to_rel_path(u)
        streams.append({
            "label": (f.get("qualityLabel") or f.get("resolution") or "MP4"),
            "itag": str(f.get("itag", "")),
            "url": "/api/yt/stream?p=" + urllib.parse.quote(rel, safe="") + tok_q,
        })

    captions = []
    for c in d.get("captions", []) or []:
        cu = c.get("url") or ""
        if not cu.startswith("/api/v1/captions/"):
            continue
        lang = str(c.get("language_code") or c.get("languageCode") or "en")
        captions.append({
            "label": str(c.get("label") or lang),
            "lang": lang,
            "url": "/api/yt/caption?p=" + urllib.parse.quote(cu, safe="") + tok_q,
        })
    # Sort English captions to the front for quick toggling
    captions.sort(key=lambda x: (0 if x["lang"].lower().startswith("en") else 1, x["label"]))

    related = []
    for it in (d.get("recommendedVideos") or [])[:24]:
        rid = it.get("videoId")
        if not rid or it.get("liveNow") or it.get("isUpcoming"):
            continue
        related.append({
            "id": rid,
            "title": it.get("title", ""),
            "author": it.get("author", ""),
            "authorId": it.get("authorId", ""),
            "length": int(it.get("lengthSeconds") or 0),
            "views": int(it.get("viewCount") or 0),
        })
        if len(related) >= 16:
            break

    segments = await sb_task if sb_task else []
    return web.json_response({
        "ok": True,
        "id": vid,
        "title": d.get("title", ""),
        "author": d.get("author", ""),
        "authorId": d.get("authorId", ""),
        "views": int(d.get("viewCount") or 0),
        "published": d.get("publishedText", ""),
        "description": (d.get("description") or "")[:2000],
        "streams": streams,
        "captions": captions,
        "related": related,
        "segments": segments,
        "sponsorblock": sb_on,
    })


async def api_yt_thumb(request: web.Request):
    base, ssl_opt, _ = _invidious_cfg()
    vid = request.match_info.get("video_id", "")
    if not base or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
        return web.Response(status=404)
    try:
        async with hub.http.get(f"{base}/vi/{vid}/mqdefault.jpg", ssl=ssl_opt, timeout=10) as r:
            if r.status != 200:
                return web.Response(status=r.status)
            body = await r.read()
            return web.Response(body=body, content_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    except Exception:
        return web.Response(status=502)


def _to_rel_path(u: str) -> str:
    if u.startswith("/"):
        return u
    parsed = urllib.parse.urlparse(u)
    return parsed.path + (("?" + parsed.query) if parsed.query else "")


def _register_hls_job(vid: str, itag: str, v_rel: str, a_rel: str) -> str:
    job_id = hashlib.sha1(f"{vid}:{itag}".encode()).hexdigest()[:12]
    # Clean up old jobs (keep at most 3)
    now = time.time()
    for jid, info in list(_hls_jobs.items()):
        if jid != job_id and (now - info.get("ts", 0) > 1200 or len(_hls_jobs) > 4):
            proc = info.get("proc")
            if proc and proc.returncode is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            shutil.rmtree(info["dir"], ignore_errors=True)
            _hls_jobs.pop(jid, None)
    if job_id not in _hls_jobs:
        _hls_jobs[job_id] = {"dir": HLS_ROOT / job_id, "proc": None, "ts": now, "v_rel": v_rel, "a_rel": a_rel}
    else:
        _hls_jobs[job_id]["ts"] = now
        _hls_jobs[job_id]["v_rel"] = v_rel
        _hls_jobs[job_id]["a_rel"] = a_rel
    return job_id


async def _ensure_hls_started(job_id: str):
    info = _hls_jobs.get(job_id)
    if not info:
        return None
    info["ts"] = time.time()
    m3u8 = info["dir"] / "index.m3u8"
    if info["proc"] is None and not m3u8.exists():
        # Stop other active ffmpeg remuxes to keep CPU/RAM tiny
        for jid, other in list(_hls_jobs.items()):
            if jid != job_id and other.get("proc") and other["proc"].returncode is None:
                try:
                    other["proc"].terminate()
                except Exception:
                    pass
                other["proc"] = None
        shutil.rmtree(info["dir"], ignore_errors=True)
        info["dir"].mkdir(parents=True, exist_ok=True)
        base, _, _ = _invidious_cfg()
        v_url = base + info["v_rel"]
        a_url = base + info["a_rel"]
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-tls_verify", "0", "-i", v_url,
            "-tls_verify", "0", "-i", a_url,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "copy",
            "-f", "hls",
            "-hls_time", "4",
            "-hls_list_size", "0",
            "-hls_playlist_type", "event",
            "-hls_flags", "independent_segments",
            "-hls_segment_filename", str(info["dir"] / "seg_%05d.ts"),
            str(m3u8),
        ]
        info["proc"] = await asyncio.create_subprocess_exec(*cmd)
    # Wait up to 12s for first segment + playlist to appear
    for _ in range(60):
        if m3u8.exists() and (info["dir"] / "seg_00000.ts").exists():
            return info
        if info["proc"] and info["proc"].returncode is not None:
            return None
        await asyncio.sleep(0.2)
    return info if m3u8.exists() else None


async def api_yt_hls(request: web.Request):
    if not _is_authed(request):
        return web.Response(status=401)
    job_id = request.match_info.get("job_id", "")
    fname = request.match_info.get("fname", "")
    if not re.fullmatch(r"[a-f0-9]{12}", job_id) or not re.fullmatch(r"(index\.m3u8|seg_\d{5}\.ts)", fname):
        return web.Response(status=400)
    info = await _ensure_hls_started(job_id) if fname == "index.m3u8" else _hls_jobs.get(job_id)
    if not info:
        return web.Response(status=502, text="Remux failed")
    fpath = info["dir"] / fname
    if not fpath.is_file():
        return web.Response(status=404)
    if fname == "index.m3u8":
        tok = request.query.get("token", "")
        txt = fpath.read_text("utf-8")
        if tok:
            tok_q = "?token=" + urllib.parse.quote(tok, safe="")
            txt = re.sub(r"(seg_\d{5}\.ts)", r"\1" + tok_q, txt)
        return web.Response(
            text=txt,
            content_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
    return web.FileResponse(fpath, headers={"Content-Type": "video/mp2t", "Cache-Control": "public, max-age=3600"})


async def api_yt_caption(request: web.Request):
    if not _is_authed(request):
        return web.Response(status=401)
    base, ssl_opt, _ = _invidious_cfg()
    rel = request.query.get("p", "")
    if not base or not rel.startswith("/api/v1/captions/"):
        return web.Response(status=400, text="Invalid caption path")
    try:
        async with hub.http.get(base + rel, ssl=ssl_opt, timeout=10) as r:
            if r.status != 200:
                return web.Response(status=r.status)
            body = await r.read()
            return web.Response(
                body=body,
                content_type="text/vtt",
                charset="utf-8",
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except Exception:
        return web.Response(status=502)


async def api_yt_stream(request: web.Request):
    if not _is_authed(request):
        return web.Response(status=401)
    base, ssl_opt, _ = _invidious_cfg()
    rel = request.query.get("p", "")
    # Strict safety: only proxy Invidious /videoplayback or /latest_version paths
    if not base or not (rel.startswith("/videoplayback?") or rel.startswith("/latest_version?")):
        return web.Response(status=400, text="Invalid stream path")
    upstream_headers = {}
    if "Range" in request.headers:
        upstream_headers["Range"] = request.headers["Range"]
    method = "HEAD" if request.method == "HEAD" else "GET"
    try:
        async with hub.http.request(method, base + rel, headers=upstream_headers, ssl=ssl_opt, timeout=None) as r:
            resp_headers = {"Accept-Ranges": "bytes"}
            for h in ("Content-Type", "Content-Length", "Content-Range"):
                if h in r.headers:
                    resp_headers[h] = r.headers[h]
            resp = web.StreamResponse(status=r.status, headers=resp_headers)
            await resp.prepare(request)
            if method != "HEAD":
                async for chunk in r.content.iter_chunked(65536):
                    await resp.write(chunk)
            await resp.write_eof()
            return resp
    except (asyncio.CancelledError, ConnectionResetError):
        return web.Response(status=499)
    except Exception as e:
        print(f"[yt/stream] error: {e}")
        return web.Response(status=502)


async def on_startup(app):
    await hub.start()


async def on_cleanup(app):
    await hub.stop()


def create_app():
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", hub_handler)
    app.router.add_get("/settings", settings_page_handler)
    app.router.add_get("/app/{app_id}", app_page_handler)
    app.router.add_get("/manifest/{app_id}.webmanifest", manifest_handler)
    app.router.add_get("/icon/{app_id}.png", icon_handler)
    app.router.add_get("/api/auth/status", api_auth_status)
    app.router.add_post("/api/auth/setup", api_auth_setup)
    app.router.add_post("/api/auth/login", api_auth_login)
    app.router.add_post("/api/auth/logout", api_auth_logout)
    app.router.add_post("/api/auth/change", api_auth_change)
    app.router.add_get("/api/apps", api_apps)
    app.router.add_get("/api/settings", api_settings_get)
    app.router.add_post("/api/settings", api_settings_save)
    app.router.add_post("/api/extensions/install", api_extensions_install)
    app.router.add_post("/api/extensions/{ext_id}/remove", api_extensions_remove)
    app.router.add_post("/api/tabs/{app_id}/close", api_close_tab)
    app.router.add_post("/api/tabs/close-idle", api_tabs_close_idle)
    app.router.add_post("/api/chromium/restart", api_chromium_restart)
    app.router.add_get("/api/yt/search", api_yt_search)
    app.router.add_get("/api/yt/feed", api_yt_feed)
    app.router.add_get("/api/yt/state", api_yt_state)
    app.router.add_post("/api/yt/sub", api_yt_sub_toggle)
    app.router.add_post("/api/yt/watchlater", api_yt_watchlater_toggle)
    app.router.add_post("/api/yt/history", api_yt_history_add)
    app.router.add_post("/api/yt/import-csv", api_yt_import_csv)
    app.router.add_get("/api/yt/channel/{author_id}", api_yt_channel)
    app.router.add_get("/api/yt/video/{video_id}", api_yt_video)
    app.router.add_get("/api/yt/thumb/{video_id}", api_yt_thumb)
    app.router.add_get("/api/yt/caption", api_yt_caption)
    app.router.add_get("/api/yt/hls/{job_id}/{fname}", api_yt_hls)
    app.router.add_get("/api/yt/stream", api_yt_stream)
    app.router.add_get("/ws", ws_handler)
    app.router.add_static("/static", WEB_DIR)
    return app


if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=PORT, access_log=None)
