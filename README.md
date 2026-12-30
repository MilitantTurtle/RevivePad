# RevivePad

Bring modern web apps (**Discord, YouTube, eBay, Amazon, Reddit, general browsing**) back to older iPads and iPhones stuck on **iOS 12** — without jailbreak tweaks, third-party Discord tokens, or heavy cloud browsers.

RevivePad runs **one lightweight Dockerized Chromium instance** on your home server (or Raspberry Pi / mini PC / laptop) and streams individual tabs to Safari 12+ as full-screen Home Screen PWAs over WebSocket.

---

## Screenshots

### App Hub (Dark Mode)
Every configured site gets its own Home Screen icon, full-screen window, and dedicated Chromium tab.

![iPad Web Hub launcher](docs/hub.png)

### Streamed App View + iOS 12 Keyboard & Controls Dock
Touch-to-scroll, long-press right-click, auto-detected password/text inputs, and a top-mounted typing bar that never gets covered by the iPad keyboard.

![Streamed Discord view with iPad keyboard dock](docs/viewer.png)

### Built-in Web Control Panel (`/settings`)
Manage PWA sites, toggle or install Chromium extensions, monitor container RAM, close idle tabs, and toggle dark mode for websites — all from the browser.

![Web Hub Settings control panel](docs/settings.png)

---

## Why This Works on iOS 12 (1 GB RAM)

- **Fixes modern JS blank screens:** Sites like `discord.com/app` use ES2020+ syntax (`?.`, `??`, `??=`) that crashes iOS 12's WebKit parser. Chromium renders the real site server-side; the iPad only decodes lightweight JPEG frames via plain ES5 JavaScript.
- **No third-party client or token sharing:** Discord and other sites run in a real desktop Chromium browser with a persistent profile on your own server.
- **Light on server RAM:** One shared Chromium process serves all PWAs. Screencasting stops automatically when no device is connected (<1% idle CPU), and non-pinned tabs auto-close after `idle_tab_minutes` (default 15 min) while preserving cookies and logins.
- **Dark mode everywhere:** Both the Hub/Viewer/Settings UI and rendered websites default to dark mode (`prefers-color-scheme: dark`, toggleable in `/settings`).
- **Ad & sponsor blocking out of the box:** Official **uBlock Origin Lite (MV3)** and **SponsorBlock (MV3)** are fetched at build time, apply to every tab/app, and can be toggled in `/settings`. You can also install extra extensions from the Chrome Web Store in Browser mode or by URL/ID in `/settings`.
- **Optional Native YouTube (Invidious + SponsorBlock):** Point `/settings` at any self-hosted Invidious instance and `/app/youtube` automatically switches to a native iOS 12 HTML5 `<video>` player with hardware H.264 decoding, real iPad audio, zero Chromium RAM, and live SponsorBlock auto-skipping.
- **Passcode lock:** First visit prompts you to set a passcode (stored as PBKDF2-SHA256 + random salt in `data/auth.json`, never plaintext).

---

## Quick Start

```bash
git clone https://github.com/MilitantTurtle/RevivePad.git
cd RevivePad
docker compose up -d --build
```

1. Open `http://<your-server-ip>:8690` in Safari on your iPad (or on a PC browser first if you prefer typing logins with a physical keyboard).
2. Set your passcode on the first-run screen.
3. Tap any app tile (or open `/app/discord`, `/app/browser`, `/app/youtube`, `/app/ebay`, `/app/amazon`).
4. Add more PWA tabs anytime via **`+ Add PWA`** on the Hub, **`+ Pin`** in the viewer's top dock (saves the current page as a new PWA tab), or `/settings`.
5. To create a standalone Home Screen app for any site, open its `/app/<id>` page in Safari and tap **Share → Add to Home Screen**.

---

## iPad Touch & Keyboard Controls

| Gesture / Control | Action |
|---|---|
| **Tap** | Left click |
| **Double-tap** | Double click |
| **Long-press** | Right-click context menu |
| **One-finger drag** | Smooth scroll (works independently on sidebars & chat) |
| **Top-right `Controls` / `Tap to Type` pill** | Opens the top keyboard & URL bar (highlights automatically when you tap a text or password field) |
| **`Type` / `Send`** | Inserts text without Enter (`Type`) or with Enter (`Send`) |
| **`HQ` / `Fast`** | Switches JPEG stream quality |

---

## Configuration

Everything can be configured live at **`/settings`** (or via environment variables in [docker-compose.yml](docker-compose.yml)):

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8690` | HTTP/WebSocket port |
| `VIEW_WIDTH` | `1024` | Virtual browser width (1024×768 matches 4:3 iPads 1:1) |
| `VIEW_HEIGHT` | `768` | Virtual browser height |
| `MEM_LIMIT` | `1400m` | Hard Docker memory cap |
| `ENABLE_EXTENSIONS` | `1` | Set to `0` to disable loading unpacked extensions |

Custom app lists, passcode hash, settings, and Chrome profile are all stored in `./data/` (excluded by `.gitignore`). Default starter apps live in [apps.default.json](apps.default.json).

---

## Credits

- [uBlock Origin Lite](https://github.com/uBlockOrigin/uBOL-home) — downloaded from official GitHub releases at image build time (not bundled in this repository).
- [SponsorBlock](https://github.com/ajayyy/SponsorBlock) — downloaded from official GitHub releases at image build time (not bundled in this repository).

## License

Licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE).
