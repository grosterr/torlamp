"""Unit tests for the transcoder's pure logic (media-server/transcoder/transcode_plan.py).

Run:  python3 -m unittest discover -s media-server/tests
No ffmpeg, GPU or aiohttp needed.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "transcoder")))

import transcode_plan as tp  # noqa: E402

UHD_HDR = {
    "format": {"format_name": "matroska,webm", "duration": "7265.120000", "size": "61234567890"},
    "streams": [
        {"codec_type": "video", "codec_name": "hevc", "profile": "Main 10", "level": 153,
         "width": 3840, "height": 2160, "pix_fmt": "yuv420p10le",
         "avg_frame_rate": "24000/1001", "color_transfer": "smpte2084",
         "color_primaries": "bt2020", "color_space": "bt2020nc", "field_order": "progressive"},
        {"codec_type": "audio", "codec_name": "truehd", "channels": 8, "sample_rate": "48000",
         "tags": {"language": "eng", "title": "Atmos"}},
        {"codec_type": "audio", "codec_name": "ac3", "channels": 6, "sample_rate": "48000",
         "tags": {"LANGUAGE": "ukr", "title": "Dub"}},
        {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "ukr"}},
        {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
    ],
}

DVD = {
    "format": {"format_name": "mpeg", "duration": "100.0"},
    "streams": [
        {"codec_type": "video", "codec_name": "mpeg2video", "width": 720, "height": 576,
         "pix_fmt": "yuv420p", "avg_frame_rate": "25/1", "field_order": "tt"},
        {"codec_type": "audio", "codec_name": "mp2", "channels": 2, "sample_rate": "48000"},
    ],
}


class ParseFfprobe(unittest.TestCase):
    def test_uhd_hdr(self):
        info = tp.parse_ffprobe(UHD_HDR)
        v = info.video
        self.assertEqual((v.codec, v.width, v.height, v.bit_depth), ("hevc", 3840, 2160, 10))
        self.assertTrue(v.is_hdr)
        self.assertFalse(v.interlaced)
        self.assertAlmostEqual(v.fps, 23.976, places=3)
        self.assertAlmostEqual(info.duration, 7265.12)
        self.assertEqual([a.language for a in info.audio], ["eng", "ukr"])
        self.assertEqual([a.index for a in info.audio], [0, 1])
        self.assertEqual(len(info.subtitles), 1)

    def test_cover_art_is_not_the_video(self):
        data = {"streams": [{"codec_type": "video", "codec_name": "png",
                             "disposition": {"attached_pic": 1}}]}
        self.assertIsNone(tp.parse_ffprobe(data).video)

    def test_dolby_vision_side_data(self):
        data = {"streams": [{"codec_type": "video", "codec_name": "hevc", "width": 3840,
                             "height": 2160, "pix_fmt": "yuv420p10le",
                             "side_data_list": [{"side_data_type": "DOVI configuration record",
                                                 "dv_profile": 5}]}]}
        v = tp.parse_ffprobe(data).video
        self.assertEqual(v.dovi_profile, 5)
        self.assertTrue(v.is_hdr)

    def test_interlaced(self):
        self.assertTrue(tp.parse_ffprobe(DVD).video.interlaced)


class GstProbe(unittest.TestCase):
    def test_shape_matches_lampa_parser(self):
        out = tp.gst_probe(tp.parse_ffprobe(UHD_HDR))
        self.assertEqual(out["Container"], "Matroska")
        self.assertEqual(out["DurationNS"], 7265120000000)
        self.assertEqual(out["FileSize"], 61234567890)
        video, a1, a2, sub = out["Tracks"]
        self.assertEqual(video["Type"], "video")
        self.assertEqual(video["CapsName"], "video/x-h265")
        self.assertIn("profile=(string)main-10", video["Codec"])
        self.assertEqual(video["VideoTransfer"], "smpte2084")
        self.assertEqual((video["Width"], video["Height"], video["BitDepth"]), (3840, 2160, 10))
        self.assertEqual(a1["CapsName"], "audio/x-true-hd")
        self.assertEqual((a2["Language"], a2["Channels"]), ("ukr", 6))
        self.assertEqual(sub["Type"], "subtitle")


class Geometry(unittest.TestCase):
    S = tp.Settings()

    def test_uhd_to_1080(self):
        self.assertEqual(tp.target_size(tp.VideoInfo(width=3840, height=2160), self.S), (1920, 1080))

    def test_scope_keeps_aspect(self):
        self.assertEqual(tp.target_size(tp.VideoInfo(width=3840, height=1608), self.S), (1920, 804))

    def test_never_upscales(self):
        self.assertEqual(tp.target_size(tp.VideoInfo(width=720, height=576), self.S), (720, 576))

    def test_needs_gpu_work(self):
        self.assertFalse(tp.needs_gpu_work(tp.VideoInfo(codec="h264", width=1920, height=1080), self.S))
        self.assertTrue(tp.needs_gpu_work(tp.VideoInfo(codec="hevc", width=1920, height=1080), self.S))
        self.assertTrue(tp.needs_gpu_work(tp.VideoInfo(codec="h264", width=3840, height=2160), self.S))


class FfmpegCommand(unittest.TestCase):
    def cmd(self, data, **kw):
        s = kw.pop("s", tp.Settings())
        return tp.ffmpeg_command(source_url="http://ts/stream", info=tp.parse_ffprobe(data),
                                 out_dir="/t/x", s=s, **kw)

    def arg(self, cmd, flag):
        return cmd[cmd.index(flag) + 1]

    def test_uhd_hdr_on_gpu(self):
        c = self.cmd(UHD_HDR, audio_index=1, start_segment=0)
        self.assertIn("-hwaccel", c)
        vf = self.arg(c, "-vf")
        self.assertIn("tonemap_cuda", vf)
        self.assertIn("scale_cuda=w=1920:h=1080:format=p010le", vf)
        self.assertTrue(vf.startswith("setparams="))
        self.assertEqual(self.arg(c, "-c:v"), "h264_nvenc")
        self.assertIn("0:a:1", c)
        self.assertNotIn("-ss", c)
        self.assertNotIn("-output_ts_offset", c)
        self.assertEqual(self.arg(c, "-start_number"), "0")

    def test_seek_restart_keeps_timeline(self):
        c = self.cmd(UHD_HDR, audio_index=0, start_segment=100)
        self.assertEqual(self.arg(c, "-ss"), "600.000")
        self.assertEqual(self.arg(c, "-output_ts_offset"), "600.000")
        self.assertEqual(self.arg(c, "-start_number"), "100")
        self.assertLess(c.index("-ss"), c.index("-i"))

    def test_bad_audio_index_falls_back_to_first(self):
        self.assertIn("0:a:0", self.cmd(UHD_HDR, audio_index=7, start_segment=0))

    def test_software_decode_for_non_nvdec_codec(self):
        data = {"format": {"duration": "10"}, "streams": [
            {"codec_type": "video", "codec_name": "mpeg4", "width": 640, "height": 360,
             "pix_fmt": "yuv420p"}]}
        c = self.cmd(data, audio_index=0, start_segment=0)
        self.assertNotIn("-hwaccel", c)
        self.assertIn("hwupload_cuda", self.arg(c, "-vf"))
        self.assertNotIn("-c:a", c)  # no audio track -> no audio encoder

    def test_interlaced_gets_deinterlaced(self):
        self.assertIn("yadif_cuda", self.arg(self.cmd(DVD, audio_index=0, start_segment=0), "-vf"))

    def test_cpu_fallback(self):
        c = self.cmd(UHD_HDR, audio_index=0, start_segment=0, s=tp.Settings(hwaccel="cpu"))
        self.assertEqual(self.arg(c, "-c:v"), "libx264")
        self.assertNotIn("-init_hw_device", c)
        self.assertIn("tonemap=hable", self.arg(c, "-vf"))

    def test_auth_headers_passed(self):
        c = self.cmd(UHD_HDR, audio_index=0, start_segment=0, headers="Authorization: Basic x\r\n")
        self.assertEqual(self.arg(c, "-headers"), "Authorization: Basic x\r\n")


class Produced(unittest.TestCase):
    def test_counts_from_player_position_after_cleanup(self):
        on_disk = {7, 8, 9, 10}  # 0..6 already tidied away
        self.assertEqual(tp.produced_from(on_disk.__contains__, 8), 10)

    def test_nothing_ready_yet(self):
        self.assertEqual(tp.produced_from(set().__contains__, 5), 4)


class Playlists(unittest.TestCase):
    S = tp.Settings()

    def test_media_playlist_lists_every_segment(self):
        info = tp.MediaInfo(duration=20.0, video=tp.VideoInfo(width=1920, height=1080))
        text = tp.media_playlist(info, self.S, lambda n: f"seg/{n}.ts")
        self.assertIn("#EXT-X-PLAYLIST-TYPE:VOD", text)
        self.assertEqual(text.count("#EXTINF:"), 4)
        self.assertIn("#EXTINF:2.000,\nseg/3.ts", text)
        self.assertTrue(text.rstrip().endswith("#EXT-X-ENDLIST"))

    def test_master_playlist(self):
        info = tp.parse_ffprobe(UHD_HDR)
        text = tp.master_playlist(info, self.S, "media.m3u8?index=1&audio=0")
        self.assertIn("RESOLUTION=1920x1080", text)
        self.assertIn('CODECS="avc1.640029,mp4a.40.2"', text)
        self.assertTrue(text.strip().endswith("media.m3u8?index=1&audio=0"))


if __name__ == "__main__":
    unittest.main()
