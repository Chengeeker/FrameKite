"""Off-screen safety and timing tests. No real capture processes are launched."""
from io import BytesIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from framekite.diagnostics import replay
from framekite.ui.qt_diagnostics import Diagnostics, save_mark


class VideoTests(unittest.TestCase):
    def test_lossless_requires_exact_pid_and_expected_class(self):
        def name(hwnd,buf,cap):
            buf.value="LosslessScaling"
            return len(buf.value)
        with patch.object(replay.win,"owner",return_value=40), \
             patch.object(replay.win.user,"GetClassNameW",side_effect=name):
            self.assertFalse(replay._output(10,40))
            self.assertFalse(replay._output(10,41,lossless=True))
            self.assertTrue(replay._output(10,40,lossless=True))

    def test_lossless_clip_keeps_its_capture_source(self):
        for enabled in (True,False):
            ring=replay.Ring(lossless=enabled)
            ring.init=b"header"
            ring.add(1.,b"payload")
            self.assertIs(ring.snapshot(1.).lossless,enabled)

    def test_lsfg_replay_needs_both_fresh_clocks_and_explicit_opt_in(self):
        d=Mock()
        d.capture=None
        p=d.panel
        p.session.lsfg=True
        p.session.cancel.is_set.return_value=False
        p.overlay_ids=(12,13)
        p.hud_target=(10,12)
        p.rates=dict(fps=180,base=90,stamp=1,base_stamp=1)
        with patch("framekite.ui.qt_diagnostics.ReplayCapture") as rec,patch("framekite.ui.qt_diagnostics.time.monotonic",return_value=5):
            d.replay.isChecked.return_value=True
            Diagnostics._buffer(d)
            rec.assert_not_called()
            p.rates.update(stamp=5,base_stamp=5,base=180)
            Diagnostics._buffer(d)
            rec.assert_not_called()
            p.rates["base"]=90
            d.replay.isChecked.return_value=False
            Diagnostics._buffer(d)
            rec.assert_not_called()
            d.replay.isChecked.return_value=True
            Diagnostics._buffer(d)
            rec.assert_called_once()
            self.assertTrue(rec.call_args.kwargs["lossless"])
            self.assertEqual(rec.call_args.args,(10,12,13))

    def test_single_window_gpu_path_only(self):
        with patch.object(replay,"verified_binary",return_value="ffmpeg"):
            args = replay.capture_command(123,960,540)
            with self.assertRaises(ValueError):
                replay.capture_command(0,1280,720)
        filters = args[args.index("-filter_complex")+1]
        self.assertIn("gfxcapture=hwnd=123:",filters)
        self.assertNotIn("monitor",filters)
        self.assertNotIn("hwdownload",filters)
        self.assertIn("-an",args)
        self.assertEqual(args[-1],"pipe:1")
        self.assertEqual(args[args.index("-c:v")+1],"h264_nvenc")
        self.assertEqual(args[args.index("-fps_mode")+1],"vfr")
        self.assertIn("max_framerate=100:",filters)
        self.assertEqual(args[args.index("-preset")+1],"p1")
        self.assertEqual(args[args.index("-multipass")+1],"disabled")
        self.assertEqual(args[args.index("-b:v")+1],"8M")

    def test_quality_mode_keeps_previous_resolution_rate_and_preset(self):
        with patch.object(replay,"verified_binary",return_value="ffmpeg"):
            args = replay.capture_command(123,1280,720, quality=True)
        filters = args[args.index("-filter_complex")+1]
        self.assertIn("max_framerate=120:width=1280:height=720:",filters)
        self.assertEqual(args[args.index("-preset")+1],"p2")
        self.assertEqual(args[args.index("-b:v")+1],"14M")
        ring = replay.Ring(quality=True)
        ring.init = b"header"
        ring.add(10,b"frame")
        self.assertTrue(ring.snapshot(10).quality)

    def test_even_aspect_fit(self):
        self.assertEqual(replay.dimensions(2160,1440),(810,540))
        self.assertEqual(replay.dimensions(2560,1440),(960,540))
        self.assertEqual(replay.dimensions(1922,1119),(928,540))
        self.assertEqual(replay.dimensions(640,360),(640,360))
        self.assertEqual(replay.dimensions(2160,1440,quality=True),(1080,720))
        self.assertEqual(replay.dimensions(2560,1440,quality=True),(1280,720))
        self.assertEqual(replay.dimensions(1922,1119,quality=True),(1236,720))

    def test_untrusted_binaries_fail_closed(self):
        with TemporaryDirectory() as temp, patch.object(replay, "_BIN", Path(temp)):
            path = Path(temp)/"ffmpeg.exe"
            with self.assertRaises(FileNotFoundError):
                replay.verified_binary()
            path.write_bytes(b"unexpected")
            with self.assertRaises(ValueError):
                replay.verified_binary()
            with self.assertRaises(ValueError):
                replay.verified_binary("../ffmpeg")

    def test_missing_tool_or_invalid_owner_never_launches_fallback(self):
        with patch.object(subprocess,"Popen") as popen:
            with patch.object(replay,"verified_binary",side_effect=FileNotFoundError()):
                rec = replay.ReplayCapture(100,101,102)
                rec.join()
                self.assertTrue(rec.error)
                self.assertFalse(rec.ready())
                rec.close()
            with patch.object(replay,"verified_binary",return_value="ffmpeg"), \
                    patch.object(replay,"output_window",return_value=None), \
                    patch.object(replay.win,"owner",return_value=999):
                rec = replay.ReplayCapture(100,101,102)
                rec.join()
                self.assertFalse(rec.reader.is_alive())
                rec.close()
            popen.assert_not_called()

    def test_box_rejects_wrong_type_truncation_and_absurd_sizes(self):
        for raw in [b"",b"1234moof",b"\0\0\0\x10mdatabc",b"\0\0\0\x0bmoofabc",b"\xff"*4+b"mdat"]:
            with self.assertRaises(ValueError):
                replay._box(BytesIO(raw),b"mdat")
        valid = b"\0\0\0\x0bmdatabc"
        self.assertEqual(replay._box(BytesIO(valid+b"next"),b"mdat"),valid)

    def test_fragment_keeps_header_and_payload_in_one_buffer(self):
        moof = b"\0\0\0\x0bmoofabc"
        mdat = b"\0\0\0\x0dmdat12345"
        pipe = BytesIO(moof+mdat+b"next")
        prefix = replay._box(pipe,b"moof")
        fragment = replay._box(pipe,b"mdat",prefix)
        self.assertEqual(fragment,moof+mdat)
        self.assertEqual(b"".join((b"init",fragment)),b"init"+moof+mdat)
        self.assertEqual(pipe.read(),b"next")

    def test_rolling_time_byte_cap_and_stale_mark(self):
        ring = replay.Ring()
        ring.init = b"header"
        for tick in range(1,81):
            ring.add(tick/4,b"xy")
        self.assertLessEqual(ring.span(20),11)
        self.assertTrue(ring.through(20))
        self.assertFalse(ring.through(20.25))
        self.assertIsNone(ring.snapshot(28))
        clip = ring.snapshot(14.9)
        self.assertEqual((clip.parts[0][0],clip.parts[-1][0]),(10,20))
        self.assertEqual(ring.span(22),0)
        with patch.object(replay,"MAX_BUFFER",3):
            ring.add(20.25,b"xy")
            self.assertEqual(ring.size,2)
        ring.clear()
        self.assertIsNone(ring.snapshot(20))
        self.assertEqual(len(clip.parts),41)

    def test_truncated_record_has_explicit_timing(self):
        clip = replay.Clip(b"header",[(11,b"frames")],10.75)
        probe = json.dumps({"streams":[{"duration":".5","width":1080,"height":720}],
                            "packets":[{"pts_time":t} for t in [0,.011,.027,.038]]})
        with TemporaryDirectory() as temp, patch.object(replay,"_ROOT",Path(temp)), \
                patch.object(replay,"verified_binary",side_effect=lambda name="ffmpeg":name), \
                patch.object(replay,"_run_tool") as tool:
            def run(args, data=None):
                if data is not None:
                    self.assertEqual(data,b"headerframes")
                    self.assertIn("copy",args)
                    self.assertEqual(args[args.index("-moov_size")+1],"65536")
                    self.assertNotIn("+faststart",args)
                    args[-1].write_bytes(b"MP4")
                else:
                    return probe
            tool.side_effect = run
            video, meta = clip.encode()
            self.assertEqual(list(Path(temp).iterdir()),[])
        self.assertEqual(video,b"MP4")
        self.assertEqual(meta["mark_sec"],.25)
        self.assertEqual(meta["pts_ms"],[0,11,27,38])
        self.assertEqual(meta["mode"],"performance")
        self.assertEqual(meta["max_fps"],100)
        self.assertTrue(meta["partial"])

    def test_performance_trace_survives_mux_or_capacity_error(self):
        for mux_error in (True,False):
            store,clip = Mock(),Mock()
            if mux_error:
                clip.encode.side_effect = subprocess.TimeoutExpired("ffmpeg",12)
            else:
                clip.encode.return_value = b"video",{"duration":10,"partial":False}
                store.save.side_effect = [ValueError(),None]
            report = {"type":"mark","frames":[[10,16,1]]}
            status, hud = save_mark(store,report,{},clip)
            self.assertIn("video_error",report)
            self.assertNotIn("video",report)
            self.assertEqual(hud,"无回放")
            store.save.assert_called_with(report,{})

    def test_mark_does_not_cross_a_worker_rebind(self):
        dialog = Mock()
        dialog.video_mark = 20
        dialog.frozen = None
        capture = dialog.capture
        Diagnostics.accept_event(dialog,{"type":"resizing"})
        capture.snapshot.assert_called_once_with(20)
        self.assertIsNone(dialog.video_mark)
        dialog.capture = Mock()
        Diagnostics.accept_event(dialog,{"type":"resizing"})
        dialog.capture.snapshot.assert_not_called()
        self.assertIs(dialog.frozen,capture.snapshot.return_value)
        Diagnostics._replay(dialog,False)
        self.assertIsNone(dialog.frozen)
        self.assertIsNone(dialog.video_mark)

    def test_never_arms_without_opt_in_and_generated_frames(self):
        dialog = Mock()
        dialog.capture = None
        dialog.panel.session.cancel.is_set.return_value = False
        dialog.panel.overlay_ids = (2,3)
        dialog.panel.hud_target = (1,2)
        dialog.panel.stats = dict(generated=10,real=5)
        with patch("framekite.ui.qt_diagnostics.ReplayCapture") as start:
            dialog.replay.isChecked.return_value = False
            Diagnostics._buffer(dialog)
            start.assert_not_called()
            dialog.replay.isChecked.return_value = True
            dialog.panel.stats["generated"] = 0
            Diagnostics._buffer(dialog)
            start.assert_not_called()
            dialog.panel.stats["generated"] = 4
            Diagnostics._buffer(dialog)
            Diagnostics._buffer(dialog)
            start.assert_called_once()
            self.assertEqual(start.call_args.args,(1,2,3))
