import ctypes as c
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from framekite.engines import alternative_session as alt
from framekite.game import genshin_mfg as engine
from framekite.engines import lossless_core as core
from framekite.engines import lossless_session as ls
from framekite.engines import magpie_runtime as mp
from framekite.game.profiles import (AUTO, DEFAULTS, EXTERNAL, DRIVER, EXTRA_DEFAULTS, LOSSLESS, MAGPIE_SCALERS,
                      ProfileStore, alternative, driver_mode, magpie_mode, lossless_mode, validate)
from framekite.game.session import Session


class Routing(unittest.TestCase):
    def test_driver_and_external_unchanged(self):
        for backend in (DRIVER,AUTO,EXTERNAL,LOSSLESS):
            s = validate(dict(fg_backend=backend,multiplier=2))
            self.assertEqual(driver_mode(s),backend in (DRIVER,AUTO))
            self.assertEqual(lossless_mode(s),backend==LOSSLESS)
            self.assertFalse(magpie_mode(s))

    def test_solo_follows_fg_without_stacking(self):
        for mode in MAGPIE_SCALERS:
            s = validate(dict(scale_enabled=1,fg_enabled=0,mp_mode=mode))
            self.assertTrue(magpie_mode(s))
            self.assertFalse(driver_mode(s))
            with self.assertRaises(ValueError):
                engine.effect_options(s)
            simultaneous = dict(s,fg_enabled=1)
            self.assertFalse(alternative(simultaneous))
            self.assertEqual(engine.effect_options(simultaneous),engine.effect_options(dict(scale_enabled=1)))
            self.assertTrue(magpie_mode(dict(simultaneous,fg_enabled=0)))

    def test_lossless_fields_never_reach_sm(self):
        s = validate(dict(ls_flow=72,ls_scaler=1,ls_sharpness=3,ls_queue=2))
        self.assertEqual(engine.effect_options(s),engine.effect_options(DEFAULTS))
        self.assertFalse(EXTRA_DEFAULTS.keys() & engine.effect_options(s).keys())
        with self.assertRaises(ValueError):
            engine.effect_options(dict(s,fg_backend=LOSSLESS,multiplier=2))

    def test_separate_profiles_roundtrip_and_downgrade(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ProfileStore(root/"local.json")
            store.save(DEFAULTS)
            before = store.path.read_bytes()
            store.create("细字",dict(mp_mode=1,scale_enabled=1,fg_enabled=0))
            store.export_file(root/"share.json")
            store.import_file(root/"share.json")
            self.assertEqual(ProfileStore(store.path).current,store.current)
            self.assertEqual(store.current["mp_mode"],1)
            self.assertFalse(EXTRA_DEFAULTS.keys() & store.profiles["默认配置"].keys())
            store.delete()
            store.select("细字")
            store.delete()
            self.assertEqual(store.path.read_bytes(),before)

    def test_optional_invalid_data(self):
        for kwargs in (dict(mp_mode=True),dict(mp_mode=9),dict(mp_mode=-1),dict(ls_flow=15),dict(ls_queue=3),
                       dict(ls_scaler=7),dict(ls_scaler=2),dict(mp_mode=1,ls_scaler=1),dict(ls_sharpness=11),
                       dict(ls_path="x"),dict(mp_mode=1.5)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                validate(kwargs)

    def test_session_uses_separate_preflight_without_launching_game(self):
        target=(811,os.getpid())
        for s in (dict(mp_mode=2,scale_enabled=1,fg_enabled=0),dict(fg_backend=LOSSLESS,multiplier=2)):
            session = Session(validate(s),target)
            with patch("framekite.game.session.win.user.RegisterHotKey",return_value=True), \
                 patch("framekite.game.session.win.user.UnregisterHotKey"),patch("framekite.game.session.win.stop_requested",return_value=False), \
                 patch.object(alt,"preflight") as check,patch.object(alt,"run",return_value="结束") as run, \
                 patch.object(engine,"preflight") as native,patch.object(engine,"run") as fg, \
                 patch("framekite.game.session.game_launch.launch_game") as game,patch("framekite.game.session.smooth_motion.Preference") as driver:
                session._work()
                check.assert_called_once_with(session.settings,refresh=session.refresh)
                run.assert_called_once_with(session,target)
                for call in (native,fg,game,driver):
                    call.assert_not_called()
                session.events.get_nowait()
                self.assertEqual(session.events.get_nowait(),dict(type="done",error="",summary="结束"))

    def test_driver_check_before_fg_but_not_just_scaling(self):
        session = Session(validate({"fg_backend":LOSSLESS}))
        with patch.object(alt.smooth_motion,"check_external",side_effect=RuntimeError("驱动运行中")) as driver, \
             patch.object(ls,"start") as run, self.assertRaisesRegex(RuntimeError,"驱动运行中"):
            alt._lossless(session,(11,42))
        driver.assert_called_once_with(42)
        run.assert_not_called()


class MagpieSafety(unittest.TestCase):
    def test_pinned_effects_match_their_own_models(self):
        for name in MAGPIE_SCALERS.values():
            settings = mp.configuration(name,engine.GAME,"UnityWndClass")
            self.assertFalse(settings["autoCheckForUpdates"] or settings["alwaysRunAsAdmin"])
            self.assertFalse(any(settings["shortcuts"].values()))
            self.assertEqual(settings["adminStartupDefaultsVersion"],1)
            self.assertEqual(settings["adminAutoStartDefaultsVersion"],1)
            self.assertEqual(set(settings["shortcuts"]),set(mp.SHORTCUTS))
            default,profile = settings["profiles"]
            self.assertNotIn("autoScale",default)
            self.assertEqual(profile["pathRule"],str(engine.GAME))
            self.assertEqual(profile["classNameRule"],"UnityWndClass")
            self.assertEqual(profile["captureMethod"],0)
            self.assertEqual(profile["autoScale"],1)
            self.assertFalse(profile["adjustCursorSpeed"])
            effects = settings["scalingModes"][0]["effects"]
            self.assertEqual(effects[0]["name"],mp.EFFECTS[name])
            self.assertEqual(effects[-1]["scalingType"],1)
            if name=="NIS":
                self.assertEqual(effects[0]["parameters"]["sharpness"],.1)
            elif name in mp.TEMPORAL:
                self.assertEqual(len(effects),1)
                self.assertEqual(effects[0]["scalingType"],1)
                self.assertEqual(effects[0]["parameters"]["opticalFlowMethod"],0)
                self.assertEqual(effects[0]["parameters"]["amdOpticalFlowMode"],1)
                self.assertEqual(effects[0]["parameters"]["nvidiaOpticalFlowQuality"],2)
                self.assertEqual(effects[0]["parameters"].get("renderPreset"),11 if name=="DLSS SR" else None)
            else:
                self.assertEqual(effects[-1]["name"],"Lanczos")

    def test_experimental_v4e_keeps_new_defaults_and_neutralizes_on_close(self):
        with TemporaryDirectory() as tmp:
            # write_config rejects non-canonical paths, exactly as before.
            root = Path(tmp).resolve()
            legacy,v4e = root/"config.json",root/"v4e"/"config.json"
            with patch.object(mp,"CONFIG",legacy),patch.object(mp,"CONFIG_V4E",v4e):
                active = mp.configuration("DLSS SR",engine.GAME,"UnityWndClass")
                mp.write_config(active)
                self.assertEqual(json.loads(legacy.read_text("utf-8")),active)
                self.assertFalse(v4e.exists())
                # First launch migrates legacy input to a complete v4e document
                # with settings our minimal controller config does not know.
                v4e.parent.mkdir(parents=True)
                migrated = dict(active,language="zh-CN",experimentalFuture={"keep":True},
                                shortcuts={**active["shortcuts"],"future":4321})
                migrated["profiles"] = [dict(p,frameRefresh={"pacing":0}) for p in active["profiles"]]
                v4e.write_text(json.dumps(migrated),encoding="utf-8")
                mp.write_config(active)
                saved = json.loads(v4e.read_text("utf-8"))
                self.assertEqual(saved["language"],"zh-CN")
                self.assertEqual(saved["experimentalFuture"],{"keep":True})
                self.assertEqual(saved["scalingModes"],active["scalingModes"])
                self.assertFalse(saved["alwaysRunAsAdmin"] or saved["autoCheckForUpdates"])
                self.assertEqual(saved["adminStartupDefaultsVersion"],1)
                self.assertTrue(all(code==0 for code in saved["shortcuts"].values()))
                self.assertEqual(saved["shortcuts"]["future"],0)
                self.assertEqual(len(saved["profiles"]),2)
                self.assertTrue(all(p["frameRefresh"]=={"pacing":0} for p in saved["profiles"]))
                closed = mp.configuration("Lanczos",demo=True)
                mp.write_config(closed)
                saved = json.loads(v4e.read_text("utf-8"))
                self.assertEqual([p.get("autoScale") for p in saved["profiles"]],[None])
                self.assertEqual(saved["scalingModes"][0]["name"],"Lanczos")
                self.assertEqual(saved["language"],"zh-CN")

    def test_close_neutralizes_only_owned_configuration(self):
        worker = object.__new__(mp.Worker)
        worker.process,worker.job = Mock(),None
        with patch.object(mp,"stop") as stop,patch.object(mp,"write_config") as save:
            worker.close()
        stop.assert_called_once_with(worker.process)
        self.assertTrue(all(not p.get("autoScale") for p in save.call_args.args[0]["profiles"]))

    def test_untrusted_or_mismatched_source_rejected(self):
        with patch.object(mp.win.user,"FindWindowW",return_value=11), \
             patch.object(mp.win,"owner",return_value=222),patch.object(mp.win.user,"GetPropW",return_value=41):
            self.assertIsNone(mp.output_window(333,41))
            with self.assertRaisesRegex(RuntimeError,"不符"):
                mp.output_window(222,44)
            with patch.object(mp.win,"window_geometry",return_value=(1,2)):
                self.assertEqual(mp.output_window(222,41),11)

    def test_already_running_client_never_replaced(self):
        with patch.object(mp.win.kernel,"OpenMutexW",return_value=777), \
             patch.object(mp.win.kernel,"CloseHandle") as release, \
             patch.object(mp,"write_config") as config,patch.object(mp,"check"), \
             patch.object(mp.subprocess,"Popen") as start,self.assertRaises(RuntimeError):
            mp.Worker((2,os.getpid()),"CuNNy")
        config.assert_not_called()
        start.assert_not_called()
        release.assert_called_once_with(777)

    def test_no_arbitrary_program_or_chain_from_test(self):
        fake = {"custom":"arbitrary"}
        with patch.object(mp,"check") as check, self.assertRaises(ValueError):
            mp.Worker((9,os.getpid()+1),"custom",test_effects=fake)
        check.assert_not_called()

    def test_focus_loss_before_capture(self):
        session=Session(validate(dict(scale_enabled=1,fg_enabled=0,mp_mode=3)))
        original=alt._check_window
        with patch.object(alt.win,"foreground_game",return_value=None), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt,"_check_window",
                          side_effect=lambda s,t: original(s,t,timeout=.2)), \
             patch.object(mp,"Worker") as run,self.assertRaises(RuntimeError):
            alt.run(session,(10,42))
        run.assert_not_called()

    def test_panel_in_front_waits_instead_of_failing(self):
        """Clicking Run leaves our own panel in front; that is not a mismatch."""
        session=Session(validate(dict(scale_enabled=1,fg_enabled=0,mp_mode=3)))
        geom=alt.win.WindowGeometry(1920,1080,1920,1080,0)
        target=(10,42)
        seen={"n":0}

        def foreground(_exe):
            # The game comes back to the foreground after a few polls.
            seen["n"]+=1
            return target if seen["n"]>=3 else None

        original=alt._check_window
        with patch.object(alt.win,"foreground_game",side_effect=foreground), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=geom), \
             patch.object(alt.win.user,"GetForegroundWindow",return_value=999), \
             patch.object(alt,"_check_window",
                          side_effect=lambda s,t: original(s,t,timeout=1.0)), \
             patch.object(mp,"Worker") as run, \
             self.assertRaises(RuntimeError):
            alt.run(session,target)
        # It waited for the switch rather than raising the covered-window error.
        self.assertGreaterEqual(seen["n"],3)
        run.assert_not_called()

    def test_closed_game_reports_immediately(self):
        """A window that is gone is a real problem, not a pending switch."""
        session=Session(validate(dict(scale_enabled=1,fg_enabled=0,mp_mode=3)))
        with patch.object(alt.win,"foreground_game",return_value=None), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=None), \
             patch.object(alt.win,"owner",return_value=999), \
             patch.object(mp,"Worker") as run, \
             self.assertRaisesRegex(RuntimeError,"已关闭或更换"):
            alt.run(session,(10,42))
        run.assert_not_called()


class WindowFullscreenDemotion(unittest.TestCase):
    """Scaling must never take frame generation down with it."""

    @staticmethod
    def geometry(width,height):
        return alt.win.WindowGeometry(width,height,width,height,0)

    def test_fullscreen_window_skips_scaling_but_keeps_generating(self):
        session=Session(validate(dict(scale_enabled=1,fg_backend=LOSSLESS,multiplier=2)))
        with patch.object(alt,"_check_window",return_value=True), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=self.geometry(2560,1440)), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))), \
             patch.object(alt,"_lossless",return_value="ok") as lossless:
            self.assertEqual(alt.run(session,(10,42)),"ok")
        lossless.assert_called_once()
        self.assertFalse(session.settings["scale_enabled"])
        self.assertTrue(session.settings["fg_enabled"])
        kinds=[session.events.get_nowait()["type"] for _ in range(session.events.qsize())]
        self.assertIn("scale_skipped",kinds)

    def test_scaling_only_reports_the_real_reason(self):
        session=Session(validate(dict(scale_enabled=1,fg_enabled=0,mp_mode=3)))
        with patch.object(alt,"_check_window",return_value=True), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=self.geometry(2560,1440)), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))), \
             patch.object(mp,"Worker") as run,self.assertRaisesRegex(RuntimeError,"缩放没有放大空间"):
            alt.run(session,(10,42))
        run.assert_not_called()

    def test_smaller_window_keeps_scaling(self):
        session=Session(validate(dict(scale_enabled=1,fg_backend=LOSSLESS,multiplier=2)))
        with patch.object(alt,"_check_window",return_value=True), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=self.geometry(1920,1080)), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))), \
             patch.object(alt,"_lossless",return_value="ok"):
            self.assertEqual(alt.run(session,(10,42)),"ok")
        self.assertTrue(session.settings["scale_enabled"])
        self.assertEqual(session.events.qsize(),0)

    def test_shrinking_the_window_restores_scaling_in_the_same_session(self):
        session=Session(validate(dict(scale_enabled=1,fg_backend=LOSSLESS,multiplier=2)))
        state={"full":True}
        calls=[]

        def geometry(*_):
            return self.geometry(*( (2560,1440) if state["full"] else (1920,1080) ))

        def lossless(s,target):
            calls.append(dict(s.settings))
            if len(calls)==1:
                # The user shrinks the game to 1080p while the session runs.
                state["full"]=False
                raise alt._ScaleNow()
            return "scaled ok"

        with patch.object(alt,"_check_window",return_value=True), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",side_effect=geometry), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))), \
             patch.object(alt,"_lossless",side_effect=lossless):
            self.assertEqual(alt.run(session,(10,42)),"scaled ok")
        self.assertEqual(len(calls),2)
        self.assertFalse(calls[0]["scale_enabled"])
        self.assertTrue(calls[1]["scale_enabled"])
        kinds=[session.events.get_nowait()["type"] for _ in range(session.events.qsize())]
        self.assertIn("scale_skipped",kinds)
        self.assertIn("scale_restored",kinds)

    def test_demoted_session_is_never_restarted_for_the_same_window(self):
        """A demoted session must not read its own demotion as 'room again'.

        The old check returned True whenever scaling was already off, so the
        engine restarted forever: every restart saw scaler=0, asked whether the
        window had room, was told yes because scaling was off, and restarted.
        """
        session=Session(validate(dict(scale_enabled=1,fg_backend=LOSSLESS,multiplier=2)))
        full=self.geometry(2560,1440)
        calls=[]

        def lossless(s,target):
            calls.append(dict(s.settings))
            if len(calls)>5:
                raise AssertionError("restart loop: _lossless called again")
            return "ran once"

        with patch.object(alt,"_check_window",return_value=True), \
             patch.object(alt.win,"stop_requested",return_value=False), \
             patch.object(alt.win,"window_geometry",return_value=full), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))), \
             patch.object(alt,"_lossless",side_effect=lossless):
            self.assertEqual(alt.run(session,(10,42)),"ran once")
        self.assertEqual(len(calls),1)
        self.assertFalse(calls[0]["scale_enabled"])

    def test_scaling_fits_answers_about_the_window_not_the_request(self):
        """Turning the request off must not change the measured answer."""
        session=Session(validate(dict(scale_enabled=1,fg_backend=LOSSLESS,multiplier=2)))
        target=(10,42)
        with patch.object(alt.win,"window_geometry",return_value=self.geometry(2560,1440)), \
             patch.object(alt.win,"bounds",return_value=((0,0),(2560,1440))):
            self.assertFalse(alt.scaling_fits(session,target))
            session.settings=dict(session.settings,scale_enabled=0)
            self.assertFalse(alt.scaling_fits(session,target))
            with patch.object(alt.win,"window_geometry",return_value=self.geometry(1920,1080)):
                self.assertTrue(alt.scaling_fits(session,target))

    def test_untrusted_download_fails_closed(self):
        with TemporaryDirectory() as tmp,patch.object(mp,"DIR",Path(tmp)):
            (Path(tmp)/mp.ARCHIVE).write_bytes(b"not Magpie")
            with self.assertRaisesRegex(RuntimeError,"校验失败"):
                mp.check()
            # A correct archive qualifies by hash, so drift is caught by contents.
            self.assertEqual(mp.SHA,"a043ab5af2629f0f87e7dcf69492789b2af63a4f4881b70f1ea5ad634e6a306c")


class LosslessControls(unittest.TestCase):
    def test_combined_options_use_tested_subtypes(self):
        for mode,name in ls.SCALERS.items():
            s=validate(dict(fg_backend=LOSSLESS,scale_enabled=1,ls_scaler=mode))
            args=ls.options(s,180).args()
            self.assertEqual(args[2],mode)
            self.assertEqual(args[3],int(name=="Anime4K M"))
            self.assertEqual(args[6],1)
            self.assertEqual(args[8],1)
            self.assertEqual(ls.options(dict(s,fg_enabled=0),180).args()[8],0)
        self.assertEqual(validate(dict(fg_backend=LOSSLESS,scale_enabled=1))["ls_scaler"],1)

    def test_exclusive_scalers(self):
        with self.assertRaises(ValueError):
            validate(dict(fg_backend=LOSSLESS,scale_enabled=1,mp_mode=1))

    def test_abi_has_wgc_and_lsfg4_in_the_correct_positions(self):
        args=core.Options().args()
        self.assertEqual(len(args),33)
        self.assertEqual(len(args),len(core.ARG_TYPES))
        self.assertEqual(args[8],1)
        self.assertEqual(args[22],0)
        self.assertEqual(args[23],1)
        self.assertEqual(args[2],0)
        self.assertFalse(args[24])
        self.assertEqual(c.sizeof(core.ARG_TYPES[14]),1)

    def test_range_validation(self):
        for kwargs in ({"fg":0},{"adaptive":2},{"scaler":7},{"multiplier":7},{"flow":24},
                       {"flow":True},{"scaler":3,"subtype":2},{"sync":4},{"sharpness":11}):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                core.Options(**kwargs).args()

    def test_isolated_configuration(self):
        v=validate(dict(fg_backend=LOSSLESS,fg_enabled=1,adaptive=1,match_refresh=1,
                        screen_limit=1,ls_queue=2,ls_flow=70,flow=53,queue=4))
        opts=ls.options(v,179.9)
        self.assertEqual((opts.adaptive,opts.target,opts.queue,opts.flow,opts.sync),(1,180,2,70,0))
        self.assertEqual(ls.options(dict(v,adaptive=0),180).sync,2)
        self.assertEqual(ls.options(dict(v,adaptive=0,screen_limit=0),180).sync,0)
        self.assertEqual(ls.options(dict(v,match_refresh=0,target_fps=300),180).target,300)

    def test_running_tray_client_prevents_probe_and_activation(self):
        with patch.object(core,"verify"),patch.object(core,"client_running",return_value=True), \
             patch.object(core,"bind") as bind,patch.object(ls,"Worker") as create:
            with self.assertRaisesRegex(RuntimeError,"托盘"):
                core.run(None)
            with self.assertRaisesRegex(RuntimeError,"托盘"):
                ls.start((1,os.getpid()),core.Options())
            bind.assert_not_called()
            create.assert_not_called()

    def test_no_unverified_launch(self):
        s=validate(dict(fg_backend=LOSSLESS))
        with patch.object(engine,"ensure_engine_available"), \
             patch.object(core,"verify",side_effect=RuntimeError("安装包已变更")), \
             patch.object(ls,"Worker") as create:
            with self.assertRaisesRegex(RuntimeError,"已变更"):
                alt.preflight(s,refresh=180)
            create.assert_not_called()
        with self.assertRaises(ValueError):
            ls.options(dict(s,scale_enabled=1,ls_scaler=5),180)

    def test_no_multiplier_or_low_estimates_in_telemetry(self):
        with patch.object(alt,"GamePresent") as clock:
            stream=clock.return_value
            metrics=alt.PresentRates(1,2)
            metrics.start=0.
            stream.drain.return_value=[(1+i/60,44) for i in range(181)]
            stream.drain_output.return_value=[]
            sample=metrics.read(4.)
            self.assertEqual((sample["base"],sample["base_low"]),(60.,60.))
            self.assertEqual((sample["fps"],sample["low"]),(None,None))
            stream.drain.return_value=[]
            stream.drain_output.return_value=[(3.5+i/120,12) for i in range(61)]
            sample=metrics.read(4.)
            self.assertEqual((sample["fps"],sample["low"]),(120.,None))
            metrics.reset()
            stream.drain_output.return_value=[]
            self.assertIsNone(metrics.read(5.)["fps"])
            metrics.close()
            stream.close.assert_called_once()


class SavedGridReplay(unittest.TestCase):
    @staticmethod
    def measure(step):
        from tests.checks.check_ls_replay import motion_summary
        positions=[0]
        for i in range(1000):
            positions.append((positions[-1]+step(i))%50)
        return motion_summary(positions,list(range(0,10001,10)),50,5.)

    def test_both_fast_passes_survive_stripe_wrap(self):
        result=self.measure(lambda i:10 if 200<=i<290 or 800<=i<890 else 1)
        self.assertEqual(result["moving"],1000)
        self.assertEqual(result["before"]["intervals"],90)
        self.assertEqual(result["after"]["median_px_per_step"],10)

    def test_static_or_missing_second_pan_is_not_motion_evidence(self):
        with self.assertRaisesRegex(RuntimeError,"停滞"):
            self.measure(lambda i:.02)
        with self.assertRaisesRegex(RuntimeError,"横移"):
            self.measure(lambda i:10 if 200<=i<290 else 1)


if __name__=="__main__":
    unittest.main()
