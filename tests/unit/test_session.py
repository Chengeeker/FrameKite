"""Exercise the worker synchronously with simulated windows, engine, driver and game."""
import os
import unittest
from unittest.mock import Mock, call, patch

from framekite.game import session
from framekite.game.profiles import DEFAULTS, DRIVER, EXTERNAL


TARGET = (0xABCD, 1234)
GPU = "NVIDIA GeForce RTX 5070, 621.47"


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.preferences = self.enterContext(patch("framekite.game.session.smooth_motion.Preference"))
        self.preference = self.preferences.return_value
        self.preference.data = {"pending": True}
        self.recover = self.enterContext(patch("framekite.game.session.smooth_motion.recover"))
        self.launch = self.enterContext(patch("framekite.game.game_launch.launch_game", return_value=TARGET[1]))
        self.client = Mock(pid=TARGET[1], returncode=0)
        self.client.poll.return_value = 0

        def start_driver(*, fullscreen, prepare):
            # The real launcher calls prepare inside its launch mutex, before Popen.
            prepare()
            return self.client

        self.launch_driver = self.enterContext(patch("framekite.game.game_launch.launch_driver_game", side_effect=start_driver))
        self.win = self.enterContext(patch.object(session, "win"))
        self.win.user.RegisterHotKey.return_value = True
        self.win.stop_requested.return_value = False
        self.win.foreground_game.return_value = TARGET
        self.engine = self.enterContext(patch.object(session, "engine"))
        self.engine.preflight.return_value = GPU
        self.engine.check_device.return_value = GPU
        self.engine.run.return_value.summary.return_value = "测试完成"
        self.clock = self.enterContext(patch.object(session, "time"))
        self.clock.monotonic.side_effect = range(0, 901, 60)
        self.set_job(DEFAULTS)

    def set_job(self, settings, **kwargs):
        self.job = session.Session(settings, **kwargs)
        self.job.cancel.wait = Mock(return_value=False)

    @staticmethod
    def shared_block(status=1):
        """A shared block that reports the stub found and wrote the limit."""
        shared = Mock()
        shared.status = status
        return shared

    def work(self, *expected, error="", summary=""):
        self.job._work()
        events = []
        while not self.job.events.empty():
            events.append(self.job.events.get_nowait())
        self.events = events
        self.assertEqual([e["type"] for e in events], [*expected, "done"])
        self.assertIn(error, events[-1]["error"])
        if not error:
            self.assertEqual(events[-1]["error"], "")
        self.assertEqual(events[-1]["summary"], summary)
        self.win.user.RegisterHotKey.assert_called_once_with(None, 1, 0x4003, 0x79)
        if self.win.user.RegisterHotKey.return_value:
            self.win.user.UnregisterHotKey.assert_called_once_with(None, 1)
        else:
            self.win.user.UnregisterHotKey.assert_not_called()
        if self.job.driver or self.job.restore:
            self.engine.preflight.assert_not_called()
            self.engine.run.assert_not_called()
            self.launch.assert_not_called()
            self.win.foreground_game.assert_not_called()
        else:
            self.launch_driver.assert_not_called()
        return events

    def test_scale_only_connects_without_launching_or_changing_driver(self):
        self.set_job(dict(DEFAULTS,scale_enabled=1,scale_mode=3,fg_enabled=0,multiplier=2))
        self.work("device","waiting","starting",summary="测试完成")
        self.preferences.assert_not_called()
        self.launch.assert_not_called()
        self.assertEqual(self.engine.run.call_args.kwargs["settings"],self.job.settings)

    def test_scaling_at_2x_stays_external(self):
        self.set_job(dict(DEFAULTS,scale_enabled=1,scale_mode=2,multiplier=2))
        self.work("device","waiting","starting",summary="测试完成")
        self.preferences.assert_not_called()
        self.engine.run.assert_called_once()

    def test_scaling_does_not_launch_fullscreen_or_mutate_driver(self):
        self.set_job(dict(DEFAULTS,scale_enabled=1),launch_size=(2560,1440),fullscreen=True)
        self.work(error="窗口模式")
        self.launch.assert_not_called()
        self.preferences.assert_not_called()

    def test_auto_fixed_2x_prepares_driver_before_tracking_game_and_restores_on_exit(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.client.poll.side_effect = [None, 0]
        events = self.work("device", "driver_preparing", "driver_started",
                           summary="原神已退出，驱动配置已还原。")
        self.engine.check_device.assert_called_once_with()
        self.engine.ensure_engine_available.assert_called_once_with()
        self.preferences.assert_called_once_with(True)
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.started(TARGET[1]), call.close()])
        self.launch_driver.assert_called_once()
        self.assertFalse(self.launch_driver.call_args.kwargs["fullscreen"])
        self.assertEqual(events[2], {"type": "driver_started", "pid": TARGET[1], "changed": True})
        self.job.cancel.wait.assert_called_once()

    def test_forced_driver_fullscreen_reports_unchanged_preference(self):
        self.set_job(dict(DEFAULTS, multiplier=2, fg_backend=DRIVER),
                     launch_size=(2560,1440), fullscreen=True)
        self.preference.data = None
        events = self.work("device", "driver_preparing", "driver_started",
                           summary="原神已退出，驱动配置已还原。")
        self.assertTrue(self.launch_driver.call_args.kwargs["fullscreen"])
        self.assertFalse(events[2]["changed"])
        self.preference.close.assert_called_once_with()

    def test_forced_driver_rejects_conflicting_legacy_profile_before_preparing(self):
        self.set_job(dict(DEFAULTS, multiplier=2, fg_backend=DRIVER, sr_mode=3))
        self.work(error="固定 2×")
        self.preferences.assert_not_called()
        self.launch_driver.assert_not_called()

    def test_demo_2x_uses_external_engine_without_changing_game_profile(self):
        demo = (TARGET[0], os.getpid())
        self.set_job(dict(DEFAULTS, multiplier=2), test_target=demo)
        self.work("device", "starting", summary="测试完成")
        self.assertEqual(self.engine.run.call_args.args[:2], (demo, 2))
        self.preferences.assert_not_called()

    def test_driver_2x_refuses_existing_foreign_target(self):
        self.set_job(dict(DEFAULTS, multiplier=2), test_target=(TARGET[0], os.getpid()+1))
        self.work("device", error="重新启动")
        self.launch_driver.assert_not_called()
        self.preference.prepare.assert_not_called()

    def test_driver_2x_refuses_busy_external_engine_before_changing_profile(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.engine.ensure_engine_available.side_effect = RuntimeError("已有外置引擎")
        self.work("device", error="已有外置引擎")
        self.launch_driver.assert_not_called()
        self.preference.prepare.assert_not_called()

    def test_driver_cancel_during_prepare_restores_without_starting(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.preference.prepare.side_effect = self.job.cancel.set
        self.work("device", "driver_preparing", error="取消")
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.close()])
        self.client.poll.assert_not_called()

    def test_driver_cancel_during_play_restores_preference_and_leaves_game_running(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.client.poll.side_effect = [None]
        self.job.cancel.wait.return_value = True
        self.work("device", "driver_preparing", "driver_started",
                  summary="驱动会话已停止。请重启游戏后再使用外置补帧。")
        self.preference.close.assert_called_once_with()
        self.client.terminate.assert_not_called()
        self.client.kill.assert_not_called()

    def test_driver_prepare_failure_attempts_rollback_without_starting(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.preference.prepare.side_effect = RuntimeError("读回失败")
        self.work("device", "driver_preparing", error="读回失败")
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.close()])
        self.client.poll.assert_not_called()

    def test_driver_exit_failure_and_restore_failure_are_both_reported(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.client.poll.return_value = self.client.returncode = 17
        self.preference.close.side_effect = RuntimeError("配置冲突")
        events = self.work("device", "driver_preparing", "driver_started", error="退出码 17")
        self.assertIn("配置冲突", events[-1]["error"])
        self.assertIn(session.smooth_motion.RECOVER, events[-1]["error"])

    def test_clean_game_exit_does_not_claim_success_if_restore_fails(self):
        self.set_job(dict(DEFAULTS, multiplier=2))
        self.preference.close.side_effect = RuntimeError("配置冲突")
        events = self.work("device", "driver_preparing", "driver_started",
                           error="驱动设置未恢复", summary="")
        self.assertIn(session.smooth_motion.RECOVER, events[-1]["error"])

    def test_restore_only_never_launches_or_prepares_a_new_preference(self):
        self.set_job(dict(DEFAULTS, multiplier=2), restore=True)
        self.recover.return_value = "已恢复"
        self.work(summary="已恢复")
        self.recover.assert_called_once_with()
        self.engine.check_device.assert_not_called()
        self.preferences.assert_not_called()
        self.launch_driver.assert_not_called()

    def test_external_2x_attaches_without_writing_game_profile(self):
        self.set_job(dict(DEFAULTS, multiplier=2, fg_backend=EXTERNAL))
        self.work("device", "waiting", "starting", summary="测试完成")
        self.assertEqual(self.engine.run.call_args.args[:2], (TARGET, 2))
        self.preferences.assert_not_called()

    def test_adaptive_with_inactive_fixed_2x_stays_external(self):
        self.set_job(dict(DEFAULTS, multiplier=2, adaptive=1))
        self.work("device", "waiting", "starting", summary="测试完成")
        self.assertEqual(self.engine.run.call_args.kwargs["settings"]["adaptive"], 1)
        self.preferences.assert_not_called()

    def test_switch_to_driver_during_external_launch_wait_aborts_and_restores(self):
        self.setup_fullscreen()
        self.job.cancel.wait.side_effect = lambda delay: self.job.changes.put(dict(DEFAULTS, multiplier=2))
        with patch("framekite.game.game_launch.matches_fullscreen", return_value=True):
            self.work("device", "waiting", error="驱动 2×")
        self.preferences.assert_called_once_with(False)
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.started(TARGET[1]), call.close()])
        self.engine.run.assert_not_called()

    def test_external_launch_cancel_after_preparation_restores_before_returning(self):
        self.setup_fullscreen()
        self.preference.prepare.side_effect = self.job.cancel.set
        self.work("device")
        self.preferences.assert_called_once_with(False)
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.close()])
        self.launch.assert_not_called()
        self.engine.run.assert_not_called()

    def test_external_launch_failure_restores_before_attempting_to_attach(self):
        self.setup_fullscreen()
        self.launch.side_effect = RuntimeError("游戏启动失败")
        self.work("device", error="游戏启动失败")
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.close()])
        self.win.foreground_game.assert_not_called()
        self.engine.run.assert_not_called()

    def test_hotkey_conflict_does_not_unregister_other_session(self):
        self.win.user.RegisterHotKey.return_value = False
        self.work(error="F10")
        self.engine.preflight.assert_not_called()
        self.engine.run.assert_not_called()

    def test_cancel_during_preflight_never_looks_for_window(self):
        def preflight():
            self.job.cancel.set()
            return GPU

        self.engine.preflight.side_effect = preflight
        self.work("device")
        self.win.foreground_game.assert_not_called()
        self.engine.run.assert_not_called()

    def test_cancel_while_waiting_prevents_launch(self):
        self.job.cancel.wait.side_effect = lambda delay: self.job.cancel.set()
        self.work("device", "waiting")
        self.win.foreground_game.assert_called_once_with(self.engine.GAME)
        self.engine.run.assert_not_called()

    def test_hotkey_while_waiting_finishes_cleanly(self):
        self.win.stop_requested.side_effect = [False, False, True]
        self.work("device", "waiting")
        self.engine.run.assert_not_called()

    def test_timeout_completes_without_real_sleep(self):
        self.clock.monotonic.side_effect = [0, 601]
        self.work("device", "waiting", error="10 分钟")
        self.engine.run.assert_not_called()

    def test_wait_raises_the_game_window_instead_of_only_polling(self):
        """Nothing else in the panel activates the game, so _wait must."""
        with patch.object(self.win, "game_windows",
                          return_value=[(TARGET[0], TARGET[1])]) as windows, \
             patch.object(self.win, "activate", return_value=True) as activate:
            self.job.cancel.wait.side_effect = lambda delay: self.job.cancel.set()
            self.work("device", "waiting")
        windows.assert_called_with(self.engine.GAME)
        activate.assert_called_with(TARGET[0], TARGET[1])
        self.engine.run.assert_not_called()

    def test_wait_ignores_windows_of_a_different_process(self):
        """When a launch pinned a pid, a stale client of another pid is skipped."""
        client = Mock(pid=TARGET[1])
        with patch("framekite.game.game_launch.launch_game_directly", return_value=client), \
             patch.object(self.win, "game_windows",
                          return_value=[(TARGET[0], TARGET[1] + 7)]), \
             patch.object(self.win, "activate", return_value=True) as activate:
            self.job.direct_launch = True
            self.job.cancel.wait.side_effect = lambda delay: self.job.cancel.set()
            self.work("device", "launching", "launched", "waiting")
        activate.assert_not_called()

    def test_latest_settings_on_stable_window_and_forwarded_events(self):
        latest = dict(DEFAULTS, multiplier=6, counter=0, sharpness=31)
        self.job.changes.put(dict(DEFAULTS, multiplier=2))
        self.win.foreground_game.side_effect = [(0xEF, 789), TARGET, TARGET]
        self.job.cancel.wait.side_effect = lambda delay: self.job.changes.put(latest.copy())

        def run(*args, **kwargs):
            kwargs["emit"]({"type": "verified"})
            return self.engine.run.return_value

        self.engine.run.side_effect = run
        events = self.work("device", "waiting", "starting", "verified", summary="测试完成")
        self.assertEqual(events[0]["gpu"], GPU)
        self.assertEqual(self.win.foreground_game.call_count, 3)
        self.assertTrue(self.job.changes.empty())
        self.engine.run.assert_called_once_with(
            TARGET, 6, 0, settings=latest, changes=self.job.changes,
            cancel=self.job.cancel, emit=self.job.events.put,
        )

    def test_legacy_external_2x_profile_keeps_original_window_and_backend(self):
        self.set_job(dict(DEFAULTS, multiplier=2, sr_mode=1))
        self.work("device", "waiting", "starting", summary="测试完成")
        self.assertFalse(self.job.driver)
        self.assertEqual(self.engine.run.call_args.args[:2], (TARGET,2))
        self.assertEqual(self.engine.run.call_args.kwargs["settings"], dict(DEFAULTS, multiplier=2, fg_backend=EXTERNAL))
        self.preferences.assert_not_called()
        self.launch.assert_not_called()

    def test_explicit_window_or_unmatched_fullscreen_never_starts_client(self):
        for multiplier in (2, 6):
            for size, fullscreen in (((1280,720),False), ((1707,960),True),
                                     ((2560,1440),False), ((2560,1440),1), (None,True)):
                with self.subTest(multiplier=multiplier, size=size, fullscreen=fullscreen):
                    self.set_job(dict(DEFAULTS, multiplier=multiplier), launch_size=size, fullscreen=fullscreen)
                    self.win.user.reset_mock()
                    self.work(error="全屏")
        self.launch.assert_not_called()
        self.launch_driver.assert_not_called()
        self.preferences.assert_not_called()
        self.engine.check_device.assert_not_called()
        self.engine.preflight.assert_not_called()

    def test_launch_refuses_different_client(self):
        self.setup_fullscreen()
        self.win.foreground_game.return_value = (123,100)
        self.work("device","waiting",error="进程")
        self.engine.run.assert_not_called()

    def test_launch_refuses_unknown_pid(self):
        self.setup_fullscreen()
        self.launch.return_value = None
        self.work("device",error="进程")
        self.win.foreground_game.assert_not_called()
        self.preference.started.assert_not_called()
        self.preference.close.assert_called_once_with()

    def setup_fullscreen(self):
        self.job.fullscreen = True
        self.job.launch_size = (2560,1440)
        return self.launch

    def test_fullscreen_uses_official_client_and_external_6x(self):
        launch = self.setup_fullscreen()
        with patch("framekite.game.game_launch.matches_fullscreen", return_value=True) as check:
            self.work("device","waiting","starting",summary="测试完成")
        launch.assert_called_once_with((2560,1440),fullscreen=True)
        check.assert_called_once_with(TARGET,(2560,1440))
        self.assertEqual(self.engine.run.call_args.kwargs["fullscreen"], (2560,1440))
        self.assertEqual(self.engine.run.call_args.args[:2], (TARGET,6))
        self.preferences.assert_called_once_with(False)
        self.assertEqual(self.preference.method_calls, [call.prepare(), call.started(TARGET[1]), call.close()])

    def test_fullscreen_rejects_bordered_window(self):
        self.setup_fullscreen()
        with patch("framekite.game.game_launch.matches_fullscreen", return_value=False):
            self.work("device","waiting",error="全屏")
        self.engine.run.assert_not_called()

    def test_fullscreen_ignores_previous_size_during_startup(self):
        self.setup_fullscreen()
        with patch("framekite.game.game_launch.matches_fullscreen", side_effect=[False, False, True]):
            self.work("device","waiting","starting",summary="测试完成")
        self.engine.run.assert_called_once()

    def test_cancel_while_fullscreen_stabilizes(self):
        self.setup_fullscreen()
        def transition(*args):
            self.job.cancel.set()
            return False
        with patch("framekite.game.game_launch.matches_fullscreen", side_effect=transition):
            self.work("device","waiting")
        self.engine.run.assert_not_called()

    def test_legacy_quality_in_profile_and_update_cannot_change_fullscreen(self):
        self.set_job(dict(DEFAULTS, sr_mode=3), launch_size=(2560,1440), fullscreen=True)
        self.job.changes.put(dict(DEFAULTS, sr_mode=2, multiplier=4))
        with patch("framekite.game.game_launch.matches_fullscreen", return_value=True):
            self.work("device","waiting","starting",summary="测试完成")
        self.launch.assert_called_once_with((2560,1440),fullscreen=True)
        options = self.engine.run.call_args.kwargs
        self.assertEqual(options["settings"], dict(DEFAULTS, multiplier=4))
        self.assertEqual(options["fullscreen"], (2560,1440))

    def test_disabled_frame_generation_cannot_start_client(self):
        self.set_job(dict(DEFAULTS, fg_enabled=0, sr_mode=1), launch_size=(2560,1440), fullscreen=True)
        self.work(error="帧生成已关闭")
        self.preferences.assert_not_called()
        self.launch.assert_not_called()
        self.engine.run.assert_not_called()

    def test_disabling_during_wait_prevents_attachment(self):
        self.job.changes.put(dict(DEFAULTS, fg_enabled=0))
        self.work("device","waiting")
        self.engine.run.assert_not_called()

    def test_demo_cannot_launch_game(self):
        self.set_job(DEFAULTS, test_target=(TARGET[0],os.getpid()), launch_size=(2560,1440), fullscreen=True)
        self.work(error="不支持")
        self.launch.assert_not_called()

    def test_preflight_failure_releases_hotkey(self):
        self.engine.preflight.side_effect = RuntimeError("引擎校验失败")
        self.work(error="引擎校验失败")
        self.engine.run.assert_not_called()

    def test_engine_failure_on_test_window_skips_game_lookup_and_finishes(self):
        self.job.test_target = TARGET
        self.engine.run.side_effect = BrokenPipeError()
        self.work("device", "starting", error="BrokenPipeError")
        self.win.foreground_game.assert_not_called()

    def test_external_direct_launch_starts_game_unlocks_fps_and_runs_engine(self):
        self.set_job(dict(DEFAULTS, multiplier=6), direct_launch=True, framecap=120)
        direct_client = Mock(pid=TARGET[1])
        shared = self.shared_block()
        with patch("framekite.game.game_launch.launch_game_directly", return_value=direct_client) as direct, \
             patch("framekite.frame_cap.inject", return_value=shared) as inject:
            self.work("device", "launching", "launched", "waiting", "framecap_applied",
                      "starting", summary="测试完成")
        direct.assert_called_once_with()
        inject.assert_called_once_with(TARGET[1], 120)
        shared.close.assert_called_once_with()
        self.engine.run.assert_called_once()

    def test_external_direct_launch_attaches_when_game_already_running(self):
        """Attaching to a running game must still apply the requested limit.

        Only the launch paths used to unlock, so with the game already open the
        limit silently did nothing and the game stayed on its own cap.
        """
        self.set_job(dict(DEFAULTS, multiplier=6), direct_launch=True, framecap=120)
        shared = self.shared_block()
        with patch("framekite.game.game_launch.launch_game_directly",
                   side_effect=session.game_launch.GameRunning("已在运行")), \
             patch("framekite.frame_cap.inject", return_value=shared) as inject:
            self.work("device", "launching", "waiting", "framecap_applied",
                      "starting", summary="测试完成")
        inject.assert_called_once_with(TARGET[1], 120)
        self.engine.run.assert_called_once()

    def test_fullscreen_launch_applies_framecap(self):
        self.set_job(dict(DEFAULTS, multiplier=6), launch_size=(2560, 1440),
        fullscreen=True, framecap=144)
        shared = self.shared_block()
        with patch("framekite.game.game_launch.matches_fullscreen", return_value=True), \
             patch("framekite.frame_cap.inject", return_value=shared) as inject:
            self.work("device", "waiting", "framecap_applied", "starting", summary="测试完成")
        inject.assert_called_once_with(TARGET[1], 144)
        shared.close.assert_called_once_with()
        self.engine.run.assert_called_once()

    def test_driver_launch_applies_framecap_while_running(self):
        self.set_job(dict(DEFAULTS, multiplier=2), framecap=120)
        self.client.poll.side_effect = [None, None, 0]
        shared = self.shared_block()
        with patch("framekite.frame_cap.inject", return_value=shared) as inject:
            self.work("device", "driver_preparing", "driver_started", "framecap_applied",
                      summary="原神已退出，驱动配置已还原。")
        inject.assert_called_once_with(TARGET[1], 120)
        shared.close.assert_called_once_with()

    def test_direct_launch_cancel_during_wait_does_not_retry_wait_or_unlock(self):
        self.set_job(dict(DEFAULTS, multiplier=6), direct_launch=True, framecap=120)
        direct_client = Mock(pid=TARGET[1])
        self.job.cancel.wait.side_effect = lambda delay: self.job.cancel.set()
        with patch("framekite.game.game_launch.launch_game_directly", return_value=direct_client), \
             patch("framekite.frame_cap.inject") as inject:
            self.work("device", "launching", "launched", "waiting")
        self.assertEqual(self.win.foreground_game.call_count, 1)
        inject.assert_not_called()
        self.engine.run.assert_not_called()

    def test_unlock_reports_the_stubs_real_failure(self):
        """Loading the DLL is not proof; the stub's own status decides."""
        self.set_job(dict(DEFAULTS, multiplier=6), direct_launch=True, framecap=120)
        direct_client = Mock(pid=TARGET[1])
        # 3 = pattern mismatch, the expected outcome on an unsupported build.
        shared = self.shared_block(status=3)
        with patch("framekite.game.game_launch.launch_game_directly", return_value=direct_client), \
             patch("framekite.frame_cap.inject", return_value=shared):
            self.work("device", "launching", "launched", "waiting", "framecap_failed",
                      "starting", summary="测试完成")
        failure = next(e for e in self.events if e["type"] == "framecap_failed")
        self.assertIn("特征码", failure["message"])
        # The rest of the session still runs.
        self.engine.run.assert_called_once()

    def test_unlock_still_runs_when_the_stub_stays_idle(self):
        """A stub that never reports must not be called a success."""
        self.set_job(dict(DEFAULTS, multiplier=6), direct_launch=True, framecap=120)
        direct_client = Mock(pid=TARGET[1])
        shared = self.shared_block(status=0)
        with patch("framekite.game.game_launch.launch_game_directly", return_value=direct_client), \
             patch("framekite.frame_cap.inject", return_value=shared), \
             patch.object(session.Session, "_await_cap_status", return_value=0):
            self.work("device", "launching", "launched", "waiting", "framecap_failed",
                      "starting", summary="测试完成")
        self.engine.run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
