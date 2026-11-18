#!/usr/bin/env python3
"""Torlamp transcoder — a TorrServer front-end with on-the-fly GPU transcoding.

Sits in front of TorrServer (default :8091 -> torrserver:8090):

* every TorrServer request (API, web UI, /stream ...) is proxied unchanged,
  so a client pointed here behaves exactly like one pointed at TorrServer;
* it additionally implements the subset of TorrServer's GStreamer API that
  Lampa uses for its "Transcoding" toggle (Settings -> TorrServer):
      GET /gst/echo                              capability check
      GET /gst/{hash}/probe?index=N              tracks of the file
      GET /gst/{hash}/master.m3u8?index=N&audio=K
      GET /gst/{hash}/heartbeat                  stats for the player panel
      GET /gst/remove?hash=H                     stop + drop the torrent
  plus the HLS media playlist / segments it links to itself.

The HLS stream is a VOD playlist cut into fixed segments; ffmpeg (NVDEC ->
scale_cuda -> tonemap_cuda -> NVENC) produces them on demand and is restarted
at the right segment when the viewer seeks. Only the device on which the
Lampa toggle is switched on gets transcoded video — phones/PCs keep the
original stream.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import time
from dataclasses import dataclass, field

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web

import transcode_plan as plan

VERSION = "1.0"
log = logging.getLogger("torlamp-transcoder")

# --------------------------------------------------------------------------
# Configuration (environment)
# --------------------------------------------------------------------------


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


UPSTREAM = os.environ.get("TORRSERVER_URL", "http://torrserver:8090").rstrip("/")
PORT = _env_int("TRANSCODER_PORT", 8091)
WORK_DIR = os.environ.get("TRANSCODE_DIR", "/transcode")
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
AHEAD = _env_int("TRANSCODE_AHEAD_SEGMENTS", 12)      # pause ffmpeg beyond this
KEEP_BEHIND = _env_int("TRANSCODE_KEEP_SEGMENTS", 4)   # delete older segments
IDLE_STOP = _env_int("TRANSCODE_IDLE_STOP", 90)        # s without requests -> kill
SEGMENT_WAIT = _env_int("TRANSCODE_SEGMENT_WAIT", 90)  # s to wait for one segment
PROBE_TIMEOUT = _env_int("TRANSCODE_PROBE_TIMEOUT", 120)
MAX_JOBS = _env_int("TRANSCODE_MAX_JOBS", 3)

SETTINGS = plan.Settings(
    max_height=_env_int("TRANSCODE_MAX_HEIGHT", 1080),
    max_width=_env_int("TRANSCODE_MAX_WIDTH", 1920),
    hwaccel=(os.environ.get("TRANSCODE_HWACCEL", "auto") or "auto").lower(),
    video_cq=_env_int("TRANSCODE_VIDEO_QUALITY", 21),
    video_crf=_env_int("TRANSCODE_VIDEO_CRF", 20),
    max_bitrate_kbps=_env_int("TRANSCODE_MAX_BITRATE", 25000),
    audio_channels=_env_int("TRANSCODE_AUDIO_CHANNELS", 2),
    audio_bitrate_kbps=_env_int("TRANSCODE_AUDIO_BITRATE", 192),
    segment_seconds=_env_int("TRANSCODE_SEGMENT_SECONDS", 6),
)

HASH_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# Harmless decoder chatter, printed (some at "error" level) for every frame of
# Dolby Vision profile 7 sources: the enhancement layer is skipped on purpose.
FFMPEG_NOISE = re.compile(
    r"PPS changed between slices|undecodable NALU|Multiple Dolby Vision RPUs"
    r"|Last message repeated")
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length",
}

# --------------------------------------------------------------------------
# Hardware detection
# --------------------------------------------------------------------------


async def detect_hwaccel() -> str:
    """'nvenc' if an NVIDIA GPU with NVENC is usable in this container."""
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
           "-init_hw_device", "cuda=cu:0", "-filter_hw_device", "cu",
           "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-t", "0.2",
           "-vf", "format=nv12,hwupload_cuda", "-c:v", "h264_nvenc", "-f", "null", "-"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), 30)
        if proc.returncode == 0:
            return "nvenc"
        log.warning("NVENC unavailable, falling back to CPU (libx264): %s",
                    err.decode(errors="replace").strip()[-300:])
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("NVENC check failed (%s), using CPU", exc)
    return "cpu"


# --------------------------------------------------------------------------
# Probe cache
# --------------------------------------------------------------------------


def stream_url(hash_: str, index: int) -> str:
    return f"{UPSTREAM}/stream/video?link={hash_}&index={index}&play"


def auth_headers(request: web.Request) -> dict:
    value = request.headers.get("Authorization")
    return {"Authorization": value} if value else {}


def ffmpeg_headers(request_headers: dict) -> str:
    return "".join(f"{k}: {v}\r\n" for k, v in request_headers.items())


class ProbeCache:
    def __init__(self) -> None:
        self._data: dict[tuple[str, int], tuple[float, plan.MediaInfo]] = {}
        self._pending: dict[tuple[str, int], asyncio.Future] = {}

    async def get(self, hash_: str, index: int, headers: dict) -> plan.MediaInfo:
        key = (hash_.lower(), index)
        hit = self._data.get(key)
        if hit:
            return hit[1]
        if key in self._pending:
            return await asyncio.shield(self._pending[key])
        fut = asyncio.get_running_loop().create_future()
        self._pending[key] = fut
        try:
            info = await self._probe(hash_, index, headers)
            self._data[key] = (time.monotonic(), info)
            if len(self._data) > 200:
                oldest = min(self._data, key=lambda k: self._data[k][0])
                self._data.pop(oldest, None)
            fut.set_result(info)
            return info
        except Exception as exc:
            fut.set_exception(exc)
            fut.exception()  # mark retrieved
            raise
        finally:
            self._pending.pop(key, None)

    @staticmethod
    async def _probe(hash_: str, index: int, headers: dict) -> plan.MediaInfo:
        cmd = [FFPROBE, "-hide_banner", "-loglevel", "error", "-print_format", "json",
               "-show_format", "-show_streams", "-probesize", "20M",
               "-analyzeduration", "10M"]
        if headers:
            cmd += ["-headers", ffmpeg_headers(headers)]
        cmd.append(stream_url(hash_, index))
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), PROBE_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("ffprobe timed out (torrent has no seeds?)")
        if proc.returncode != 0:
            raise RuntimeError("ffprobe failed: " + err.decode(errors="replace").strip()[-300:])
        info = plan.parse_ffprobe(json.loads(out or b"{}"))
        if info.video is None:
            raise RuntimeError("no video stream in file")
        return info


PROBES = ProbeCache()

# --------------------------------------------------------------------------
# Transcode jobs
# --------------------------------------------------------------------------


@dataclass
class Job:
    hash: str
    index: int
    audio: int
    info: plan.MediaInfo
    headers: dict
    dir: str
    proc: asyncio.subprocess.Process | None = None
    start_segment: int = 0
    last_request: int = 0
    last_access: float = field(default_factory=time.monotonic)
    paused: bool = False
    stderr_tail: list[str] = field(default_factory=list)
    stopping: set[int] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.hash, self.index, self.audio)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def seg_path(self, n: int) -> str:
        return os.path.join(self.dir, f"seg_{n}.ts")

    def produced(self) -> int:
        """Highest finished segment of the current run, counted from where
        the player is (segments behind it may already be tidied away)."""
        return plan.produced_from(lambda n: os.path.exists(self.seg_path(n)),
                                  max(self.start_segment, self.last_request))

    # -- process control ---------------------------------------------------

    def _signal(self, sig: int) -> None:
        if self.running:
            try:
                self.proc.send_signal(sig)
            except ProcessLookupError:
                pass

    def pause(self) -> None:
        if not self.paused and self.running:
            self._signal(signal.SIGSTOP)
            self.paused = True

    def resume(self) -> None:
        if self.paused:
            self._signal(signal.SIGCONT)
            self.paused = False

    async def stop(self) -> None:
        if self.running:
            self.stopping.add(self.proc.pid)
            self.resume()
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        self.proc = None
        self.paused = False

    async def start(self, segment: int) -> None:
        await self.stop()
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir, exist_ok=True)
        self.start_segment = segment
        self.last_request = segment
        cmd = plan.ffmpeg_command(
            source_url=stream_url(self.hash, self.index), info=self.info,
            audio_index=self.audio, start_segment=segment, out_dir=self.dir,
            s=SETTINGS, headers=ffmpeg_headers(self.headers), ffmpeg=FFMPEG)
        log.info("ffmpeg start %s/%s audio=%s at segment %s (%s)",
                 self.hash[:8], self.index, self.audio, segment, SETTINGS.hwaccel)
        log.debug("cmd: %s", " ".join(cmd))
        self.stderr_tail = []
        self.proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        asyncio.create_task(self._drain(self.proc))

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        async for raw in proc.stderr:
            line = raw.decode(errors="replace").rstrip()
            if line and not FFMPEG_NOISE.search(line):
                self.stderr_tail = (self.stderr_tail + [line])[-20:]
                log.warning("ffmpeg %s/%s: %s", self.hash[:8], self.index, line)
        await proc.wait()
        if proc.pid in self.stopping:  # we stopped it (seek, idle, new track)
            self.stopping.discard(proc.pid)
        elif proc.returncode != 0:
            log.error("ffmpeg %s/%s exited with %s", self.hash[:8], self.index, proc.returncode)

    # -- housekeeping ------------------------------------------------------

    def tidy(self) -> None:
        """Throttle ffmpeg and delete segments the player has moved past."""
        produced = self.produced()
        if produced - self.last_request > AHEAD:
            self.pause()
        elif produced - self.last_request < AHEAD // 2:
            self.resume()
        try:
            names = os.listdir(self.dir)
        except FileNotFoundError:
            return
        for name in names:
            m = re.match(r"seg_(\d+)\.ts$", name)
            if m and int(m.group(1)) < self.last_request - KEEP_BEHIND:
                try:
                    os.remove(os.path.join(self.dir, name))
                except OSError:
                    pass

    # -- serving -----------------------------------------------------------

    async def segment(self, n: int) -> str:
        """Path of finished segment n, (re)starting ffmpeg when needed."""
        self.last_access = time.monotonic()
        async with self.lock:
            produced = self.produced()
            path = self.seg_path(n)
            in_window = self.start_segment <= n <= produced + 4
            if os.path.exists(path) and n >= self.start_segment:
                pass
            elif not self.running or not in_window:
                await self.start(n)
            self.last_request = n
            if self.produced() - n < AHEAD // 2:
                self.resume()
        deadline = time.monotonic() + SEGMENT_WAIT
        while time.monotonic() < deadline:
            if os.path.exists(path):
                self.tidy()
                return path
            if not self.running:
                # ffmpeg ended: either EOF before this segment or an error.
                if os.path.exists(path):
                    return path
                raise web.HTTPInternalServerError(
                    text="transcode failed: " + " | ".join(self.stderr_tail[-3:]))
            await asyncio.sleep(0.2)
            self.last_access = time.monotonic()
        raise web.HTTPGatewayTimeout(text="segment not ready (slow torrent?)")


class Jobs:
    def __init__(self) -> None:
        self.jobs: dict[tuple[str, int, int], Job] = {}
        self._lock = asyncio.Lock()

    async def get(self, hash_: str, index: int, audio: int, info: plan.MediaInfo,
                  headers: dict) -> Job:
        # Serialised: concurrent first requests must share one Job (and its
        # lock), not each create their own and race to start ffmpeg.
        async with self._lock:
            return await self._get(hash_, index, audio, info, headers)

    async def _get(self, hash_: str, index: int, audio: int, info: plan.MediaInfo,
                   headers: dict) -> Job:
        key = (hash_.lower(), index, audio)
        job = self.jobs.get(key)
        if job:
            job.headers = headers or job.headers
            return job
        # One file plays per screen: a new audio track / file of the same
        # torrent replaces the previous job; oldest jobs go beyond MAX_JOBS.
        for other in list(self.jobs.values()):
            if other.hash == key[0]:
                await self.drop(other)
        while len(self.jobs) >= MAX_JOBS:
            oldest = min(self.jobs.values(), key=lambda j: j.last_access)
            await self.drop(oldest)
        digest = hashlib.sha1(repr(key).encode()).hexdigest()[:12]
        job = Job(hash=key[0], index=index, audio=audio, info=info,
                  headers=headers, dir=os.path.join(WORK_DIR, digest))
        self.jobs[key] = job
        return job

    async def drop(self, job: Job) -> None:
        self.jobs.pop(job.key, None)
        await job.stop()
        shutil.rmtree(job.dir, ignore_errors=True)

    async def drop_hash(self, hash_: str) -> None:
        for job in [j for j in self.jobs.values() if j.hash == hash_.lower()]:
            await self.drop(job)

    def touch_hash(self, hash_: str) -> None:
        for job in self.jobs.values():
            if job.hash == hash_.lower():
                job.last_access = time.monotonic()

    async def reaper(self) -> None:
        # 1 s tick: NVENC makes a 6 s segment in ~1 s, so the throttle has to
        # look often or ffmpeg races far past the player on a cached torrent.
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            for job in list(self.jobs.values()):
                idle = now - job.last_access
                if idle > IDLE_STOP * 10:
                    log.info("dropping idle job %s/%s", job.hash[:8], job.index)
                    await self.drop(job)
                elif idle > IDLE_STOP and job.running:
                    log.info("stopping idle ffmpeg %s/%s", job.hash[:8], job.index)
                    await job.stop()
                else:
                    job.tidy()


JOBS = Jobs()

# --------------------------------------------------------------------------
# HTTP handlers
# --------------------------------------------------------------------------


def _hash(request: web.Request) -> str:
    value = request.match_info.get("hash") or request.query.get("hash", "")
    if not HASH_RE.match(value):
        raise web.HTTPBadRequest(text="bad torrent hash")
    return value.lower()


def _int(request: web.Request, name: str, default: int) -> int:
    try:
        return int(request.query.get(name, default))
    except ValueError:
        raise web.HTTPBadRequest(text=f"bad {name}")


def _cors(resp: web.StreamResponse) -> web.StreamResponse:
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


async def gst_preflight(request: web.Request) -> web.Response:
    """CORS preflight for /gst/* (Lampa's WebView sends one when the request
    carries headers such as TorrServer auth). TorrServer itself doesn't know
    these paths, so answering here keeps the capability check from failing."""
    resp = web.Response(status=204)
    resp.headers["Access-Control-Allow-Origin"] = request.headers.get("Origin", "*")
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = request.headers.get(
        "Access-Control-Request-Headers", "*")
    resp.headers["Access-Control-Allow-Credentials"] = "true"
    resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


async def _info(request: web.Request, hash_: str, index: int) -> plan.MediaInfo:
    try:
        return await PROBES.get(hash_, index, auth_headers(request))
    except Exception as exc:  # noqa: BLE001 — reported to the player
        log.error("probe %s/%s: %s", hash_[:8], index, exc)
        raise web.HTTPBadGateway(text=str(exc))


async def gst_echo(request: web.Request) -> web.Response:
    log.info("transcoding check (/gst/echo) from %s", request.remote)
    return _cors(web.json_response(
        {"gst": True, "server": "torlamp-transcoder", "version": VERSION,
         "hwaccel": SETTINGS.hwaccel}))


async def gst_probe(request: web.Request) -> web.Response:
    hash_ = _hash(request)
    info = await _info(request, hash_, _int(request, "index", 1))
    return _cors(web.json_response(plan.gst_probe(info)))


def _query(index: int, audio: int) -> str:
    return f"index={index}&audio={audio}"


async def gst_master(request: web.Request) -> web.Response:
    hash_ = _hash(request)
    index, audio = _int(request, "index", 1), _int(request, "audio", 0)
    if audio >= 1000:  # Lampa's "external audio file" tracks — not supported
        audio = 0
    info = await _info(request, hash_, index)
    log.info("play %s/%s audio=%s: %sx%s %s %s-bit%s -> %s", hash_[:8], index, audio,
             info.video.width, info.video.height, info.video.codec,
             info.video.bit_depth, " HDR" if info.video.is_hdr else "",
             "transcode" if plan.needs_gpu_work(info.video, SETTINGS) else "re-encode")
    job = await JOBS.get(hash_, index, audio, info, auth_headers(request))
    # Lampa fetches master.m3u8 from several places at once (player, info
    # panel, track list); the lock makes sure only one ffmpeg is warmed up.
    async with job.lock:
        if not job.running and not os.path.exists(job.seg_path(0)):
            await job.start(0)  # warm up: the first segment is needed right away
    body = plan.master_playlist(info, SETTINGS, f"media.m3u8?{_query(index, audio)}")
    return _cors(web.Response(text=body, content_type="application/vnd.apple.mpegurl"))


async def gst_media(request: web.Request) -> web.Response:
    hash_ = _hash(request)
    index, audio = _int(request, "index", 1), _int(request, "audio", 0)
    info = await _info(request, hash_, index)
    q = _query(index, audio)
    body = plan.media_playlist(info, SETTINGS, lambda n: f"seg/{n}.ts?{q}")
    return _cors(web.Response(text=body, content_type="application/vnd.apple.mpegurl"))


async def gst_segment(request: web.Request) -> web.StreamResponse:
    hash_ = _hash(request)
    index, audio = _int(request, "index", 1), _int(request, "audio", 0)
    try:
        n = int(request.match_info["n"])
    except ValueError:
        raise web.HTTPBadRequest(text="bad segment")
    info = await _info(request, hash_, index)
    if not 0 <= n < plan.segment_count(info.duration, SETTINGS):
        raise web.HTTPNotFound()
    job = await JOBS.get(hash_, index, audio, info, auth_headers(request))
    path = await job.segment(n)
    # Read into memory instead of FileResponse: sendfile() from tmpfs comes out
    # empty through Docker Desktop's port forwarding, and a segment is only a
    # few MB. Reading also makes us immune to the segment being tidied away.
    try:
        data = await asyncio.to_thread(_read, path)
    except FileNotFoundError:
        raise web.HTTPServiceUnavailable(text="segment expired, retry")
    return _cors(web.Response(body=data, content_type="video/mp2t",
                              headers={"Cache-Control": "no-cache"}))


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


async def _upstream_json(request: web.Request, path: str, payload: dict):
    session: ClientSession = request.app["client"]
    async with session.post(UPSTREAM + path, json=payload,
                            headers=auth_headers(request)) as resp:
        text = await resp.text()
        return resp.status, text


async def gst_heartbeat(request: web.Request) -> web.Response:
    hash_ = _hash(request)
    JOBS.touch_hash(hash_)
    status, text = await _upstream_json(request, "/cache", {"action": "get", "hash": hash_})
    return _cors(web.Response(status=status, text=text, content_type="application/json"))


async def gst_remove(request: web.Request) -> web.Response:
    hash_ = _hash(request)
    await JOBS.drop_hash(hash_)
    await _upstream_json(request, "/torrents", {"action": "drop", "hash": hash_})
    return _cors(web.Response(text="OK"))


async def health(_: web.Request) -> web.Response:
    return web.json_response({"ok": True, "version": VERSION, "hwaccel": SETTINGS.hwaccel,
                              "upstream": UPSTREAM, "jobs": len(JOBS.jobs)})


async def status(_: web.Request) -> web.Response:
    jobs = [{
        "hash": j.hash, "index": j.index, "audio": j.audio,
        "source": f"{j.info.video.width}x{j.info.video.height} {j.info.video.codec}"
                  f"{' HDR' if j.info.video.is_hdr else ''}",
        "running": j.running, "paused": j.paused, "start_segment": j.start_segment,
        "produced": j.produced(), "last_request": j.last_request,
        "idle_s": round(time.monotonic() - j.last_access, 1),
        "errors": j.stderr_tail[-3:],
    } for j in JOBS.jobs.values()]
    return web.json_response({"version": VERSION, "settings": SETTINGS.__dict__, "jobs": jobs})


async def proxy(request: web.Request) -> web.StreamResponse:
    """Pass any other request to TorrServer untouched (streamed both ways)."""
    session: ClientSession = request.app["client"]
    if request.path.startswith(("/stream", "/play")) and ("play" in request.query or "preload" in request.query):
        # Plain playback through this port means Lampa did NOT switch to
        # transcoding (toggle off / check not done yet) — worth seeing in logs.
        log.info("direct (not transcoded) %s %s from %s", request.path[:60],
                 request.query.get("link", "")[:8], request.remote)
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_HEADERS}
    headers["X-Forwarded-For"] = request.remote or ""
    body = await request.read() if request.can_read_body else None
    try:
        upstream = await session.request(
            request.method, UPSTREAM + request.rel_url.path_qs, headers=headers,
            data=body, allow_redirects=False, auto_decompress=False)
    except Exception as exc:  # noqa: BLE001
        raise web.HTTPBadGateway(text=f"TorrServer unreachable: {exc}")
    try:
        resp = web.StreamResponse(status=upstream.status, reason=upstream.reason)
        for k, v in upstream.headers.items():
            if k.lower() not in HOP_HEADERS:
                resp.headers.add(k, v)
        if upstream.headers.get("Content-Length") and not upstream.headers.get("Transfer-Encoding"):
            resp.content_length = int(upstream.headers["Content-Length"])
        await resp.prepare(request)
        async for chunk in upstream.content.iter_chunked(256 * 1024):
            await resp.write(chunk)
        await resp.write_eof()
        return resp
    except ConnectionError:
        # The player closed the connection (seek, stop, buffer full) — normal.
        return resp
    finally:
        upstream.release()


async def on_startup(app: web.Application) -> None:
    if SETTINGS.hwaccel not in ("nvenc", "cpu"):
        SETTINGS.hwaccel = await detect_hwaccel()
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    os.makedirs(WORK_DIR, exist_ok=True)
    app["client"] = ClientSession(
        timeout=ClientTimeout(total=None, sock_connect=10),
        connector=TCPConnector(limit=0), auto_decompress=False)
    app["reaper"] = asyncio.create_task(JOBS.reaper())
    log.info("torlamp-transcoder %s on :%s -> %s, hwaccel=%s, max %sp",
             VERSION, PORT, UPSTREAM, SETTINGS.hwaccel, SETTINGS.max_height)


async def on_cleanup(app: web.Application) -> None:
    app["reaper"].cancel()
    for job in list(JOBS.jobs.values()):
        await JOBS.drop(job)
    await app["client"].close()


def make_app() -> web.Application:
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_route("OPTIONS", "/gst/{tail:.*}", gst_preflight)
    app.router.add_get("/gst/echo", gst_echo)
    app.router.add_get("/gst/remove", gst_remove)
    app.router.add_get("/gst/{hash}/probe", gst_probe)
    app.router.add_get("/gst/{hash}/master.m3u8", gst_master)
    app.router.add_get("/gst/{hash}/media.m3u8", gst_media)
    app.router.add_get("/gst/{hash}/seg/{n}.ts", gst_segment)
    app.router.add_get("/gst/{hash}/heartbeat", gst_heartbeat)
    app.router.add_get("/transcoder/health", health)
    app.router.add_get("/transcoder/status", status)
    app.router.add_route("*", "/{tail:.*}", proxy)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(make_app(), port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    main()
