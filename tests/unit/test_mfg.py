import contextlib
import io
import subprocess
import unittest
from unittest.mock import Mock, patch

from framekite.game import genshin_mfg as fg

SOURCE = "@source 0000ABCD 1920 1200 wgc window"
CADENCE = "13:01:02.305  [dlssg] cadence: source=60 real=60 generated={} seconds=1.0000 multiplier=3"


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.meter = fg.Meter(0xABCD)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_options(self):
        opt = fg.options(0xABCD, 3, True)
        self.assertEqual(opt["hwnd"], 0xABCD)
        for k, v in dict(source=0, link=0, spout=0, aml=0, window_mode=2, capture_api=1,
                         mfg=1, generator=0, dlssg_preset=0, log=0, multiplier=3,
                         screen_limit=0, sync=1, frame_limit=0, fit=0, adaptive=0).items():
            self.assertEqual(opt[k], v)
        for hwnd, multiplier in [(0, 3), (12, 1), (12, 7)]:
            with self.assertRaises(ValueError):
                fg.options(hwnd, multiplier, False)

    def test_reject_other_window_desktop_or_dxgi(self):
        for bad in ("ABCE 1920 1200 wgc window", "ABCD 1920 1200 wgc screen",
                    "ABCD 1920 1200 dxgi window", "ABCD 0 1200 wgc window",
                    "ABCD 1920 1200 dlss5 window", "ABCD 1920 1200 wgc scaled"):
            with self.assertRaises(RuntimeError):
                self.meter.accept("@source " + bad)

    def test_cli_modes_use_same_engine_settings_as_panel(self):
        self.enterContext(patch.object(fg, "preflight"))
        self.enterContext(patch.object(fg.win.user, "RegisterHotKey", return_value=True))
        self.enterContext(patch.object(fg.win.user, "UnregisterHotKey"))
        self.enterContext(patch.object(fg, "wait_for_game", return_value=(12, 1)))
        run = self.enterContext(patch.object(fg, "run"))
        for argv, expected in [
            ([], (6, 0, 0)),
            (["--multiplier", "3", "--screen-limit"], (3, 1, 0)),
            (["--adaptive"], (6, 0, 240)),
            (["--adaptive", "auto"], (6, 0, 1)),
            (["--adaptive", "275"], (6, 0, 275)),
            (["--multiplier", "3", "--guard"], (3, 0, 0)),
            (["--multiplier", "6", "--short-buffer", "--mesh-motion"], (6, 0, 0)),
            (["--adaptive", "240", "--guard"], (6, 0, 240)),
        ]:
            with self.subTest(argv=argv), patch.object(fg.sys, "argv", ["test", *argv]):
                fg.main()
                values = fg.effect_options(run.call_args.kwargs["settings"])
                self.assertEqual(values["guard"], int("--guard" in argv))
                self.assertEqual(values["smooth"], int("--short-buffer" in argv))
                self.assertEqual(values["msm_tri"], int("--mesh-motion" in argv))
                self.assertEqual((values["multiplier"], values["screen_limit"], values["adaptive"]), expected)

    def test_cli_rejects_ambiguous_targets_before_starting(self):
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        before = self.enterContext(patch.object(fg, "preflight"))
        for args in (["--adaptive", "29"], ["--adaptive", "1001"], ["--adaptive", "1"],
                     ["--adaptive", "--screen-limit"], ["--adaptive", "250", "--multiplier", "2"]):
            with patch.object(fg.sys, "argv", ["test", *args]), self.assertRaises(SystemExit):
                fg.main()
        before.assert_not_called()

    def test_retired_quality_argument_stops_before_preflight(self):
        before = self.enterContext(patch.object(fg, "preflight"))
        for args in (["--sr", "quality"], ["--sr=balanced"], ["--sr", "off"], ["--sr"]):
            errors = io.StringIO()
            with self.subTest(args=args), patch.object(fg.sys, "argv", ["test", *args]), \
                    contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as stopped:
                fg.main()
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("--sr", errors.getvalue())
        before.assert_not_called()

    def test_requested_multiplier_does_not_prove_generation(self):
        for line in ("@mfg 3", "@fps 60 180", SOURCE, CADENCE.format(120)):
            self.meter.accept(line)
        self.assertEqual(self.meter.samples, 0)
        self.meter.mapped = True
        self.meter.accept(CADENCE.format(0))
        self.assertEqual(self.meter.samples, 0)
        self.meter.accept(CADENCE.format(120))
        self.assertEqual(self.meter.samples, 1)
        self.assertEqual(self.meter.generated, 120)
        self.assertIn("120.0 FPS", self.meter.summary())

    def test_error_is_not_silent_fallback(self):
        for msg in ("@mfg unavailable CreateFeature", "@error busy", "@mfg off",
                    "[dlssg] BYO refused: invalid signature"):
            with self.assertRaises(RuntimeError):
                self.meter.accept(msg)

    def test_signed_runtime_event_not_confused_with_loading(self):
        self.meter.accept("[dlssg] selected adapter NVIDIA GeForce RTX 5070")
        self.assertFalse(self.meter.signed_sdk)
        self.meter.accept("12:00:01.040  " + fg.SIGNED_SDK)
        self.assertTrue(self.meter.signed_sdk)
        self.assertFalse(self.meter.mapped)

    def test_message_stops_controller_without_sending_keyboard_input(self):
        win = fg.win
        win.stop_requested()  # ensure the calling thread has a message queue
        tid = win.kernel.GetCurrentThreadId()
        self.assertTrue(win.user.PostThreadMessageW(tid, 0x312, 1, 0))
        self.assertTrue(win.stop_requested())
        self.assertFalse(win.stop_requested())

    def test_profile_conflict_prevents_launch(self):
        with patch.object(fg, "verify_files"), patch.object(fg.win, "check_profile",
                side_effect=RuntimeError("conflict")), patch.object(subprocess, "Popen") as spawn:
            with self.assertRaisesRegex(RuntimeError, "conflict"):
                fg.run((1, 2), 3, False)
            spawn.assert_not_called()

    def test_worker_stop(self):
        child = Mock()
        child.poll.return_value = None
        fg.stop_worker(child)
        child.stdin.write.assert_called_once_with("stop\n")
        child.terminate.assert_not_called()
        child.wait.side_effect = [subprocess.TimeoutExpired("worker", 6), 0]
        fg.stop_worker(child)
        child.terminate.assert_called_once()


class DesktopRetryTests(unittest.TestCase):
    """Repeated SetWindowPos makes the NVIDIA overlay and game title flicker."""

    def test_pending_is_retried_a_bounded_number_of_times(self):
        delays = [fg.desktop_next_delay("pending", n)
                  for n in range(fg.DESKTOP_RETRY_LIMIT + 3)]
        self.assertEqual(delays[:fg.DESKTOP_RETRY_LIMIT],
                         [.15] * fg.DESKTOP_RETRY_LIMIT)
        self.assertEqual(set(delays[fg.DESKTOP_RETRY_LIMIT:]), {None})

    def test_other_states_keep_the_normal_cadence(self):
        for state in (None, "above", "unverified", "blocked", "missing", "other_screen"):
            self.assertIsNone(fg.desktop_next_delay(state, 0))

    def test_stale_pending_after_unrelated_state_does_not_retry(self):
        self.assertIsNone(fg.desktop_next_delay("above", 999))

    def test_budget_stays_spent_after_a_rebind(self):
        """Switching window mode re-enters _run_once; the budget must persist."""
        budget = [fg.DESKTOP_RETRY_LIMIT]
        # A fresh pass would have reset this to 0 and retried again.
        self.assertIsNone(fg.desktop_next_delay("pending", budget[0]))
        # And an unspent budget still allows the short retry once.
        self.assertEqual(fg.desktop_next_delay("pending", 0), .15)


if __name__ == "__main__":
    unittest.main()
