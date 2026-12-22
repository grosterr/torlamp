# Changelog

## v1.2

Transcoder for weak TVs, self-healing TorrServer, and a round of installer
fixes. To update, run the installer and choose **UPDATE**.

### Fixes
- **"Can't get HASH" on trackers without magnet links (e.g. Toloka)** — Jackett
  built its `.torrent` links from the address Lampa used for the parser, so with
  `127.0.0.1` / `localhost` TorrServer looked inside its own container. Links now
  use `http://jackett:9117` (Jackett's *Base URL override*), which TorrServer can
  always reach, with or without WARP and whatever the PC's IP is. A value you
  set in the Jackett UI is kept; `JACKETT_DOCKER_LINKS=0` in `.env` opts out.
- **WARP on Linux** — `install.sh` cut the final `=` off the generated private
  key, so the tunnel never came up. REPAIR also fixes a key already in `.env`.
- **WARP profile generation** — `wgcf` 2.2.22 → 2.2.31 (SHA256-pinned): the old
  one can't parse Cloudflare's current registration reply (int32 overflow).
- **`.env` tuning was ignored by `install.sh`** — connection limit, preload,
  disconnect timeout and peer port are now applied, as on Windows.
- **`TORRSERVER_PEER_PORT` works** — docker-compose publishes the port from
  `.env` instead of a hard-coded 42116. `0` (random) never worked in Docker and
  is replaced with 42116.
- **`install.ps1` stops when Docker fails** to build or start the stack instead
  of carrying on to "Done".
- **macOS** — the system bash 3.2 can't run the installer; it now switches to a
  Homebrew bash or says to `brew install bash`.
- **`install.ps1` keeps the chosen language** when it restarts itself after UPDATE.
- **Windows adapter list** — `10.x` home networks are recognised as LAN.
- The RAM cache cap is 2147483647 bytes (fits a signed 32-bit integer).

### Security
- FlareSolverr's port 8191 is published on localhost only.
- The installers warn when the Jackett panel has no admin password.
- Transcoder: `aiohttp` 3.10.11 → 3.14.5 (known vulnerabilities).

### Changes
- **Transcoder for weak TVs (optional)** — new `transcoder` service (compose
  profile `transcoder`, port `8091` or the next free one) that sits in front
  of TorrServer and converts 4K / HDR / HEVC to 1080p SDR H.264 + AAC HLS on
  the fly: NVDEC → `scale_cuda` → `tonemap_cuda` (HDR10 / HLG / Dolby Vision)
  → NVENC on an NVIDIA GPU (~5.5× real time on an RTX 3060), libx264 on the
  CPU otherwise. It implements the TorrServer GStreamer API that Lampa already
  uses (`/gst/echo`, `/gst/{hash}/probe`, `master.m3u8`, `heartbeat`,
  `remove`), so it is enabled per device with Lampa's own *Settings →
  TorrServer → Transcoding* toggle — phones and PCs keep the original stream.
  Seeking restarts ffmpeg at the right 6 s segment, audio tracks are switched
  from the player, ffmpeg is paused when far enough ahead and stopped when
  idle, segments live in a size-capped tmpfs. The installers ask for it,
  build the image, detect an NVIDIA GPU (adds `docker-compose.gpu.yml`) and
  record the address in `lampa_settings.txt`. Tunables in `.env`
  (`TRANSCODE_MAX_HEIGHT`, `TRANSCODE_MAX_BITRATE`, `TRANSCODE_VIDEO_QUALITY`,
  `TRANSCODE_AUDIO_CHANNELS`, `TRANSCODER_PORT`).
- **TorrServer self-healing** — TorrServer can hit a Go `concurrent map read
  and map write` fatal and hang instead of exiting, so the container stays
  "Up" with a dead port 8090 and `restart: unless-stopped` never fires. It now
  has a healthcheck on `/echo`, and a small `autoheal` service
  (`willfarrell/autoheal:1.2.0`, only acts on containers labelled
  `autoheal=true`) restarts it once it turns unhealthy — recovery in ~2 min
  instead of a manual `docker restart`.

## v1.1

Security & resource hardening plus a built-in update system — same stack,
safer defaults.

### Install / Update
- Fresh install: unzip the release bundle, double-click `install.bat`
  (Windows) or run `bash install.sh` (Linux / macOS / NAS / Raspberry Pi).
- From v1.0: re-download the bundle once and run the installer over your
  existing folder — data and settings are kept. From v1.1 on, the installer
  updates itself: it detects new releases and offers **UPDATE** in the menu.

### Changes
- **Update system** — the installer now knows its version (the `VERSION` file
  at the bundle root) and checks GitHub for a newer release when a server is
  already installed. If one exists, an **UPDATE** menu entry downloads it,
  replaces the stack files (data — `.env`, `jackett_config/`,
  `torrserver_data/`, `warp/` — is untouched), syncs the TorrServer image pin
  in `.env` with the shipped default, and relaunches the fresh installer as
  repair with a `docker compose pull`. Old installs without a `VERSION` file
  are treated as version 0, so they're offered the update too.
  Non-interactive: `ACTION=update`; opt out of the check with
  `TORLAMP_SKIP_UPDATE_CHECK=1`. Git checkouts are never overwritten (use
  `git pull`).
- **WARP profile generation fixed on ARM** — the installer now picks the right
  `wgcf` binary for the host architecture (amd64 / arm64 / armv7), so IP hiding
  works on Raspberry Pi and ARM NAS boxes instead of silently failing.
- **SHA256-verified downloads** — the pinned `wgcf` binary is checked against a
  known checksum before it runs.
- **FlareSolverr is now optional** (default: on) — it's the heaviest component
  (headless browser, ~0.5 GB RAM). The installer asks and records the choice as
  `ENABLE_FLARESOLVERR` in `.env`; disable it on low-RAM boxes and you only lose
  Cloudflare-protected trackers. Its container is also capped at 1 GB RAM.
- **Adaptive TorrServer cache** — with `TORRSERVER_CACHE_SIZE` left empty the
  cache is now a quarter of host RAM, clamped to 256 MiB – 2 GiB, so a
  Raspberry Pi no longer gets a fixed 2 GiB cache that OOMed the host. Set an
  explicit value in `.env` to override.
- **gluetun pinned to `v3`** — the WARP tunnel image no longer floats on
  `:latest`; all torrent traffic rides it, so no surprise breaking upgrades.
- **WARP works on 10.x / 172.16.x LANs** — the tunnel firewall now allows all
  three RFC1918 ranges, not just `192.168.0.0/16`.
- **TorrServer waits for the tunnel** — in the WARP variant it starts only after
  gluetun reports healthy (no more first seconds without network).
- **Secrets file permissions** — `install.sh` now chmods `.env` and
  `lampa_settings.txt` to owner-only (0600).
- **WARP IPv4 address parsing** — only the IPv4 part of the wgcf `Address` line
  is written to `WARP_ADDRESS_V4` (the IPv6 tail is dropped).

## v1.0

First stable **Torlamp** release. Everything from the v0.5.x betas — the Torlamp
rebrand, root-level installers, and the switch to Jackett's web UI for indexers —
consolidated and hardened. Same three-service stack and ports; still no backend.

### Changes
- **Rebranded to Torlamp** (Torrent + Lampa) across all docs and installers,
  with a localized tagline and a start-up banner. Service/container names and the
  `media-server/` folder are unchanged.
- **Root-level installer launchers** — `install.bat` / `install.sh` now sit at the
  top of the project (and this ZIP) and delegate to the real installer in
  `media-server/`. No more digging through folders.
- **Indexers via the Jackett web UI** — the installer now opens Jackett in your
  browser to add trackers there (100% captcha/login compatibility), instead of a
  CLI prompt that broke on changing tracker auth. The CLI add-indexer flow was removed.
- **`lampa_settings.txt`** — the installer saves the ready TorrServer/Jackett URLs
  and API key (plus Lampa setup steps) to this file so you always have them handy.
- **Network-adapter picker** — on a multi-IP machine the installer asks which
  LAN IP to advertise to Lampa.
- **Jackett reachability fix** — bind Jackett to all interfaces
  (`LocalBindAddress=*`, `AllowExternal`) so Docker port-mapping works from the host/TV.
- **WARP REPAIR fix** — regenerate the WARP key on REPAIR if it's missing, so the
  `warp` container (and TorrServer behind it) no longer crash-loops.
- **TorrServer preload default** — the installer now sets a **10%** preload buffer
  (fast playback start; buffer fills while watching). Tune via `TORRSERVER_PRELOAD`
  or the TorrServer panel at `:8090`.
- **Doc accuracy fixes** — `configure.ps1` / API-key note, firewall port `42116`,
  `JACKETT_APIKEY` clarified.
- **Installer robustness** — wait for Jackett to be ready again after its
  post-config restart; enforce LF line endings for shell scripts via `.gitattributes`.

### Install
- **Windows:** download this release, unzip, double-click `install.bat`.
- **Linux / macOS / NAS / Raspberry Pi:** `bash install.sh` from the unzipped folder.

## v0.5.0-beta

First public beta of **Torlamp** — a local media server for the **Lampa** app
(Smart TV / Android TV / PC). It is a Docker Compose stack, so the *same* files
run on Windows, Linux, macOS, NAS and Raspberry Pi (amd64 / arm64) — there are
no per-OS builds. Windows users double-click `install.bat` in the project root;
every other platform runs `bash install.sh` from the root.

### Highlights
- **Guided installer** — one step brings up the stack, generates `.env`,
  auto-reads the Jackett API key (no copy-paste), enables CORS + links
  FlareSolverr (fixes "parser not responding"), tunes TorrServer, and prints
  ready-to-paste Lampa URLs with your LAN IP.
- **Add search indexers on demand from the live Jackett** — no hardcoded
  tracker list. Public indexers add instantly; semi-private / private ones
  prompt for login/password and download any image captcha for you to solve;
  Google reCAPTCHA is deferred to the Jackett web UI.
- **REPAIR / DELETE / QUIT** when a server is already installed.
- **Localized installer & docs** — English / Українська / Русский.
- **Optional Cloudflare WARP** (opt-in) to hide your P2P IP, split into its own
  `docker-compose.warp.yml`; the WARP-free `docker-compose.yml` is the default.
- **Quality**: GitHub Actions CI runs shellcheck, PSScriptAnalyzer, Python unit
  tests, `docker compose config` validation, and a real end-to-end install test.

### Install
- **Windows:** download the release, unzip, double-click `install.bat` in the project root.
- **Linux / macOS / NAS / Raspberry Pi:** `bash install.sh` from the project root.
- New to Docker? See **GETTING-STARTED** ([UA](GETTING-STARTED.md) ·
  [RU](GETTING-STARTED.ru.md) · [EN](GETTING-STARTED.en.md)).

### Beta notes
- TorrServer is pinned to the stable `MatriX.141.10` (upstream crash bug
  YouROK/TorrServer#766); bump `TORRSERVER_VERSION` in `.env` once it's fixed.
- On Windows the indexer auto-add step uses Python if present; otherwise it
  points you to the Jackett web UI at `http://localhost:9117`.
