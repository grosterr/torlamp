"""Pure logic of the Torlamp transcoder: no I/O, no aiohttp.

Turns an ffprobe result into
  * the probe JSON Lampa expects from TorrServer's GStreamer API
    (GET /gst/{hash}/probe), see lampa-source playback_info.js parseGst();
  * a decision (does this file need the GPU at all?);
  * the ffmpeg command line for one HLS run starting at a given segment;
  * the HLS master / media playlists.

Kept separate from the HTTP server so it can be unit-tested without ffmpeg,
a GPU or aiohttp (see media-server/tests/test_transcode_plan.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

# Codecs the RTX-class NVDEC block decodes in hardware. Anything else is
# decoded on the CPU and uploaded to the GPU for scaling / encoding.
NVDEC_CODECS = {"h264", "hevc", "vp9", "av1", "mpeg2video", "vc1", "mpeg1video"}

HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}


@dataclass
class Settings:
    """Transcoder knobs, filled from environment variables by the server."""
    max_height: int = 1080
    max_width: int = 1920
    hwaccel: str = "nvenc"          # "nvenc" (NVIDIA GPU) or "cpu" (libx264)
    video_cq: int = 21              # NVENC constant-quality (lower = better)
    video_crf: int = 20             # libx264 CRF for the CPU fallback
    max_bitrate_kbps: int = 25000   # VBV cap: keeps Wi-Fi players happy
    audio_channels: int = 2         # 2 = stereo downmix, 6 = keep 5.1
    audio_bitrate_kbps: int = 192
    segment_seconds: int = 6
    nvenc_preset: str = "p4"
    x264_preset: str = "veryfast"
    tonemap: str = "bt2390"         # tonemap_cuda curve; CPU path uses hable


# --------------------------------------------------------------------------
# ffprobe -> media description
# --------------------------------------------------------------------------

@dataclass
class VideoInfo:
    codec: str = ""
    width: int = 0
    height: int = 0
    pix_fmt: str = ""
    bit_depth: int = 8
    fps: float = 0.0
    fps_num: int = 0
    fps_den: int = 1
    color_transfer: str = ""
    color_primaries: str = ""
    color_space: str = ""
    interlaced: bool = False
    dovi_profile: int = 0           # 0 = no Dolby Vision
    profile: str = ""
    level: int = 0

    @property
    def is_hdr(self) -> bool:
        return self.color_transfer in HDR_TRANSFERS or self.dovi_profile > 0


@dataclass
class AudioInfo:
    index: int                      # position among audio streams (0-based)
    codec: str = ""
    channels: int = 0
    sample_rate: int = 0
    language: str = ""
    title: str = ""
    profile: str = ""


@dataclass
class SubtitleInfo:
    codec: str = ""
    language: str = ""
    title: str = ""


@dataclass
class MediaInfo:
    duration: float = 0.0
    size: int = 0
    container: str = ""
    video: VideoInfo | None = None
    audio: list[AudioInfo] = field(default_factory=list)
    subtitles: list[SubtitleInfo] = field(default_factory=list)


def _ratio(value: str) -> tuple[int, int]:
    try:
        num, den = str(value or "0/1").split("/")
        return int(num), int(den) or 1
    except (ValueError, TypeError):
        return 0, 1


def _bit_depth(stream: dict) -> int:
    raw = stream.get("bits_per_raw_sample")
    if raw and str(raw).isdigit():
        return int(raw)
    pix = str(stream.get("pix_fmt") or "")
    for depth in (12, 10):
        if f"{depth}le" in pix or f"{depth}be" in pix or pix.startswith(f"p{depth}"):
            return depth
    return 8


def _tags(stream: dict) -> dict:
    return {str(k).lower(): v for k, v in (stream.get("tags") or {}).items()}


def parse_ffprobe(data: dict) -> MediaInfo:
    """ffprobe -show_format -show_streams JSON -> MediaInfo."""
    fmt = data.get("format") or {}
    info = MediaInfo(
        duration=float(fmt.get("duration") or 0) or 0.0,
        size=int(fmt.get("size") or 0) if str(fmt.get("size") or "").isdigit() else 0,
        container=str(fmt.get("format_name") or ""),
    )
    for st in data.get("streams") or []:
        kind = st.get("codec_type")
        disposition = st.get("disposition") or {}
        tags = _tags(st)
        if kind == "video" and info.video is None and not disposition.get("attached_pic"):
            num, den = _ratio(st.get("avg_frame_rate") or st.get("r_frame_rate"))
            if not num:
                num, den = _ratio(st.get("r_frame_rate"))
            dovi = 0
            for sd in st.get("side_data_list") or []:
                if "dovi" in str(sd.get("side_data_type", "")).lower():
                    dovi = int(sd.get("dv_profile") or 0) or 5
            field_order = str(st.get("field_order") or "progressive")
            info.video = VideoInfo(
                codec=str(st.get("codec_name") or ""),
                width=int(st.get("width") or 0),
                height=int(st.get("height") or 0),
                pix_fmt=str(st.get("pix_fmt") or ""),
                bit_depth=_bit_depth(st),
                fps=(num / den) if num and den else 0.0,
                fps_num=num, fps_den=den,
                color_transfer=str(st.get("color_transfer") or ""),
                color_primaries=str(st.get("color_primaries") or ""),
                color_space=str(st.get("color_space") or ""),
                interlaced=field_order not in ("progressive", "unknown", ""),
                dovi_profile=dovi,
                profile=str(st.get("profile") or ""),
                level=int(st.get("level") or 0) if str(st.get("level") or "").lstrip("-").isdigit() else 0,
            )
            if not info.duration:
                info.duration = float(st.get("duration") or 0) or 0.0
        elif kind == "audio":
            info.audio.append(AudioInfo(
                index=len(info.audio),
                codec=str(st.get("codec_name") or ""),
                channels=int(st.get("channels") or 0),
                sample_rate=int(st.get("sample_rate") or 0) if str(st.get("sample_rate") or "").isdigit() else 0,
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
                profile=str(st.get("profile") or ""),
            ))
        elif kind == "subtitle":
            info.subtitles.append(SubtitleInfo(
                codec=str(st.get("codec_name") or ""),
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
            ))
    return info


# --------------------------------------------------------------------------
# Probe JSON in the shape of TorrServer's GStreamer API
# --------------------------------------------------------------------------

_GST_VIDEO_CAPS = {
    "h264": "video/x-h264", "hevc": "video/x-h265", "vp9": "video/x-vp9",
    "vp8": "video/x-vp8", "av1": "video/x-av1", "mpeg2video": "video/mpeg",
    "mpeg1video": "video/mpeg", "mpeg4": "video/mpeg", "vc1": "video/x-wmv",
}
_GST_AUDIO_CAPS = {
    "ac3": "audio/x-ac3", "eac3": "audio/x-eac3", "dts": "audio/x-dts",
    "truehd": "audio/x-true-hd", "flac": "audio/x-flac", "opus": "audio/x-opus",
    "vorbis": "audio/x-vorbis", "aac": "audio/mpeg", "mp3": "audio/mpeg",
    "mp2": "audio/mpeg", "pcm_s16le": "audio/x-raw", "pcm_s24le": "audio/x-raw",
}
_GST_CONTAINERS = {
    "matroska": "Matroska", "mov": "Quicktime", "mpegts": "MPEG-2 Transport Stream",
    "avi": "AVI", "mpeg": "MPEG-2 System Stream", "flv": "Flash",
}


def _gst_profile(name: str) -> str:
    return name.lower().replace(" ", "-")


def gst_probe(info: MediaInfo) -> dict:
    """MediaInfo -> JSON shaped like TorrServer's /gst/{hash}/probe answer."""
    tracks: list[dict] = []
    v = info.video
    if v:
        caps = _GST_VIDEO_CAPS.get(v.codec, f"video/x-{v.codec}")
        codec = caps
        if v.profile:
            codec += f", profile=(string){_gst_profile(v.profile)}"
        if v.level > 0:
            lvl = v.level / 30 if v.codec == "hevc" else v.level / 10
            codec += f", level=(string){lvl:g}"
        tracks.append({
            "Type": "video", "CapsName": caps, "Codec": codec,
            "Width": v.width, "Height": v.height,
            "FrameRateNum": v.fps_num, "FrameRateDen": v.fps_den,
            "BitDepth": v.bit_depth, "VideoTransfer": v.color_transfer,
            "IsDolbyVision": v.dovi_profile > 0,
            "DolbyVisionProfile": v.dovi_profile,
            "Language": "", "Title": "",
        })
    for a in info.audio:
        caps = _GST_AUDIO_CAPS.get(a.codec, f"audio/x-{a.codec}")
        codec = caps
        if a.codec == "aac":
            codec += ", mpegversion=(int)4"
        elif a.codec in ("mp3", "mp2"):
            codec += ", mpegversion=(int)1"
        tracks.append({
            "Type": "audio", "CapsName": caps, "Codec": codec,
            "Channels": a.channels, "Rate": a.sample_rate,
            "Language": a.language, "Title": a.title,
        })
    for s in info.subtitles:
        tracks.append({
            "Type": "subtitle", "CapsName": f"text/x-{s.codec}", "Codec": s.codec,
            "Language": s.language, "Title": s.title,
        })
    container = info.container.split(",")[0]
    return {
        "Container": _GST_CONTAINERS.get(container, container),
        "DurationNS": int(info.duration * 1e9),
        "FileSize": info.size,
        "Tracks": tracks,
    }


# --------------------------------------------------------------------------
# Output geometry and decision
# --------------------------------------------------------------------------

def _even(x: float) -> int:
    return max(2, int(round(x / 2.0)) * 2)


def target_size(v: VideoInfo, s: Settings) -> tuple[int, int]:
    """Scale down (never up) to fit max_width x max_height, keeping the
    storage aspect; the sample aspect ratio is carried through unchanged."""
    if not v.width or not v.height:
        return s.max_width, s.max_height
    factor = min(1.0, s.max_width / v.width, s.max_height / v.height)
    return _even(v.width * factor), _even(v.height * factor)


def needs_gpu_work(v: VideoInfo | None, s: Settings) -> bool:
    """True when the source is beyond what a 1080p SDR H.264 player handles.
    (The HLS pipeline always re-encodes, this only feeds logs / status.)"""
    if v is None:
        return False
    return (v.height > s.max_height or v.width > s.max_width or v.is_hdr
            or v.codec != "h264" or v.bit_depth > 8 or v.interlaced)


# --------------------------------------------------------------------------
# ffmpeg command
# --------------------------------------------------------------------------

def _gpu_filters(v: VideoInfo, s: Settings, hw_decode: bool) -> str:
    w, h = target_size(v, s)
    chain: list[str] = []
    if not hw_decode:
        # CPU decode -> upload. 10-bit sources stay 10-bit for the tonemapper.
        chain.append("format=p010le" if v.bit_depth > 8 else "format=nv12")
        chain.append("hwupload_cuda")
    if v.interlaced:
        chain.append("yadif_cuda=mode=send_frame:parity=auto:deint=interlaced")
    if v.is_hdr:
        if v.dovi_profile == 0:
            # tonemap_cuda refuses frames with no/unknown transfer tag; force
            # the values ffprobe found (or plain HDR10 defaults).
            chain.append("setparams=color_primaries={p}:color_trc={t}:colorspace={c}".format(
                p=v.color_primaries if v.color_primaries.startswith("bt2020") else "bt2020",
                t=v.color_transfer or "smpte2084",
                c=v.color_space if v.color_space.startswith("bt2020") else "bt2020nc",
            ))
        chain.append(f"scale_cuda=w={w}:h={h}:format=p010le")
        chain.append(
            f"tonemap_cuda=format=nv12:p=bt709:t=bt709:m=bt709:"
            f"tonemap={s.tonemap}:peak=100:desat=0")
    else:
        chain.append(f"scale_cuda=w={w}:h={h}:format=nv12")
    return ",".join(chain)


def _cpu_filters(v: VideoInfo, s: Settings) -> str:
    w, h = target_size(v, s)
    chain: list[str] = []
    if v.interlaced:
        chain.append("yadif=mode=send_frame")
    if v.is_hdr:
        chain += [
            "zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709",
            "tonemap=hable:desat=0", "zscale=t=bt709:m=bt709:r=tv",
        ]
    chain += [f"scale={w}:{h}:flags=lanczos", "format=yuv420p"]
    return ",".join(chain)


def ffmpeg_command(
    *, source_url: str, info: MediaInfo, audio_index: int, start_segment: int,
    out_dir: str, s: Settings, headers: str = "", ffmpeg: str = "ffmpeg",
) -> list[str]:
    """ffmpeg argv producing seg_<n>.ts files (n from start_segment) whose
    boundaries sit exactly on multiples of segment_seconds of the source
    timeline, so a VOD playlist can be served before they exist."""
    v = info.video or VideoInfo()
    seg = s.segment_seconds
    start = start_segment * seg
    gpu = s.hwaccel == "nvenc"
    hw_decode = gpu and v.codec in NVDEC_CODECS

    # "error", not "warning": Dolby Vision profile 7 sources print a
    # harmless "Skipping invalid undecodable NALU" for every enhancement-
    # layer frame, which would flood the log.
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
           "-fflags", "+genpts"]
    if headers:
        cmd += ["-headers", headers]
    # Reconnect if TorrServer drops the HTTP read (torrent stalls etc.).
    cmd += ["-reconnect", "1", "-reconnect_on_network_error", "1",
            "-reconnect_delay_max", "10", "-rw_timeout", "120000000"]
    if gpu:
        cmd += ["-init_hw_device", "cuda=cu:0", "-filter_hw_device", "cu"]
        if hw_decode:
            cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", source_url]

    audio_map = []
    if info.audio:
        idx = audio_index if 0 <= audio_index < len(info.audio) else 0
        audio_map = ["-map", f"0:a:{idx}"]
    cmd += ["-map", "0:v:0", *audio_map, "-sn", "-dn",
            "-map_metadata", "-1", "-map_chapters", "-1"]

    maxrate = f"{s.max_bitrate_kbps}k"
    bufsize = f"{s.max_bitrate_kbps * 2}k"
    if gpu:
        cmd += ["-vf", _gpu_filters(v, s, hw_decode),
                "-c:v", "h264_nvenc", "-preset", s.nvenc_preset, "-tune", "hq",
                "-profile:v", "high", "-rc", "vbr", "-cq", str(s.video_cq),
                "-b:v", "0", "-maxrate", maxrate, "-bufsize", bufsize,
                "-bf", "3", "-spatial-aq", "1", "-forced-idr", "1"]
    else:
        cmd += ["-vf", _cpu_filters(v, s),
                "-c:v", "libx264", "-preset", s.x264_preset, "-crf", str(s.video_crf),
                "-maxrate", maxrate, "-bufsize", bufsize, "-profile:v", "high",
                "-sc_threshold", "0"]
    cmd += ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-force_key_frames", f"expr:gte(t,n_forced*{seg})"]

    if audio_map:
        cmd += ["-c:a", "aac", "-ac", str(s.audio_channels),
                "-b:a", f"{s.audio_bitrate_kbps * max(1, s.audio_channels) // 2}k",
                "-af", "aresample=async=1:first_pts=0"]
    if start > 0:
        # Keep timestamps on the source timeline so a seek-restart continues
        # the same VOD playlist without a discontinuity.
        cmd += ["-output_ts_offset", f"{start:.3f}"]
    cmd += ["-max_muxing_queue_size", "4096",
            "-f", "hls", "-hls_time", str(seg), "-hls_list_size", "0",
            "-hls_segment_type", "mpegts", "-start_number", str(start_segment),
            "-hls_flags", "temp_file+independent_segments",
            "-hls_segment_filename", f"{out_dir}/seg_%d.ts",
            f"{out_dir}/ffmpeg.m3u8"]
    return cmd


# --------------------------------------------------------------------------
# Playlists
# --------------------------------------------------------------------------

def produced_from(exists, first: int) -> int:
    """Last n >= first such that segments first..n all exist (first-1: none).
    Counting from the player's position matters: segments behind it are
    deleted, so counting from the start of the run would report nothing."""
    n = first
    while exists(n):
        n += 1
    return n - 1


def segment_count(duration: float, s: Settings) -> int:
    return max(1, math.ceil(max(0.0, duration) / s.segment_seconds))


def master_playlist(info: MediaInfo, s: Settings, media_url: str) -> str:
    v = info.video or VideoInfo()
    w, h = target_size(v, s) if v.width else (s.max_width, s.max_height)
    bandwidth = (s.max_bitrate_kbps + s.audio_bitrate_kbps * 3) * 1000
    codecs = "avc1.640029" + (",mp4a.40.2" if info.audio else "")
    fps = f",FRAME-RATE={v.fps:.3f}" if v.fps else ""
    return (
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-INDEPENDENT-SEGMENTS\n"
        f"#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},RESOLUTION={w}x{h},"
        f"CODECS=\"{codecs}\"{fps}\n{media_url}\n"
    )


def media_playlist(info: MediaInfo, s: Settings, segment_url) -> str:
    """VOD playlist with every segment listed up front (seekable at once).
    segment_url: callable(n) -> URL of segment n."""
    seg = s.segment_seconds
    n = segment_count(info.duration, s)
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{seg}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
             "#EXT-X-INDEPENDENT-SEGMENTS"]
    for i in range(n):
        length = min(seg, info.duration - i * seg) if info.duration else seg
        lines.append(f"#EXTINF:{max(length, 0.1):.3f},")
        lines.append(segment_url(i))
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"
