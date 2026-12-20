"""Browser-mode tests. No desktop capture, window activation, game or real configuration."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from framekite import LOCAL
from framekite.video import browser_target as bt
from framekite.engines import lossless_core as core
from framekite.video import video_profiles as prefs
from framekite.video.video_profiles import Video, VideoStore
from framekite.video import video_rife
from framekite.video import video_regions as regions
from framekite.video import video_session as vs


def browser(full=True):
    geom=(2560,1440,2560,1440,0) if full else (1100,640,1104,648,123)
    return bt.Browser(987,654,"chrome",Path("X:/Browser/chrome.exe"),geom,(2560,1440),456)


class VideoSettings(unittest.TestCase):
    def test_recipes(self):
        cfg=Video()
        self.assertEqual(cfg.rate_text,"2×")
        self.assertEqual(cfg.changed(adaptive=True).rate_text,"目标 120 FPS")
        self.assertEqual(cfg.changed(generate=False).rate_text,"原帧率")
        self.assertEqual(cfg.changed(multiple=6,adaptive=True,generator="quality"),
                         Video(generator="quality",multiple=4))
        self.assertFalse(cfg.changed(generate=False).active)
        self.assertEqual(cfg.changed(scale=True,protection="both").bands,"none")
        self.assertEqual(cfg.changed(generator="rife",scaler="vsr",scale=True,protection="both").bands,"both")

    def test_exclusive_outputs(self):
        for key in prefs.MAGPIE:
            c=Video().changed(scaler=key,scale=True)
            self.assertTrue(c.magpie)
            self.assertFalse(c.generate)
            self.assertFalse(c.changed(generate=True).scale)
            with self.assertRaises(ValueError):
                c.lossless_options()
        self.assertFalse(Video(scale=True).changed(generator="rife").scale)
        self.assertTrue(Video(generator="rife",scaler="vsr",scale=True).changed(generate=False).vsr)
        self.assertFalse(Video(generator="rife",scaler="vsr",scale=True).changed(generator="ls").scale)

    def test_refresh_estimates(self):
        v=Video(generator="rife")
        self.assertIn("24→45",v.rate_hint(180))
        self.assertIn("30→60",v.rate_hint(180))
        self.assertIn("30→90",v.changed(multiple=3).rate_hint(180))
        self.assertIn("60→120",v.rate_hint(120))
        self.assertNotIn("→",v.rate_hint(0))

    def test_combinations(self):
        for fg in prefs.GENERATION:
            for sr in prefs.SCALING:
                c=Video(generator=fg,scaler=sr,scale=True)
                compatible=(fg=="ls" and sr in prefs.LS_FILTERS) or (fg!="ls" and sr=="vsr")
                if compatible:
                    self.assertEqual(c.validate(),c)
                else:
                    with self.assertRaises(ValueError):
                        c.validate()

    def test_strict(self):
        for bad in [dict(multiple=False),dict(generate=1),dict(scale=0),dict(adaptive=None),dict(target=99),
                    dict(multiple=7),dict(sharpness=-1),dict(generator="cpu"),dict(browser="all"),
                    dict(scaler="fsr"),dict(protection="full"),dict(generator="rife",multiple=6),
                    dict(generator="quality",adaptive=True),dict(scaler="vsr",scale=True,generate=True)]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                Video(**bad).validate()
        with self.assertRaises(ValueError):
            vs.preflight(Video(generate=False))

    def test_options(self):
        for key,n in [("anime",6),("ls1",1),("nis",3)]:
            opt=Video(scaler=key,scale=True,multiple=5,adaptive=True,target=180,sharpness=9).lossless_options()
            self.assertEqual(opt.scaler,n)
            self.assertEqual(opt.subtype,int(key=="anime"))
            self.assertEqual(opt.sharpness,0 if key=="anime" else 9)
            self.assertEqual(opt.args()[8:13],(core.LSFG4,0,1,5.,180.))
            self.assertEqual(opt.args()[22],core.WGC)
            self.assertEqual(Video(generate=False,scale=True,scaler=key).lossless_options().args()[8],0)
        self.assertEqual(Video().lossless_options().args()[2],0)
        with self.assertRaises(ValueError):
            Video(generator="quality").lossless_options()

    def test_rife_arguments(self):
        single=Video(generate=False,scale=True,scaler="vsr",multiple=6)
        self.assertTrue(single.validate().video_core)
        self.assertIn("-EnhanceOnly",video_rife.command(browser(),single))
        with self.assertRaises(ValueError):
            single.lossless_options()
        for gen,model in (("rife","rife-v4.6"),("quality","rife-v4.25")):
            cmd=video_rife.command(browser(),Video(generator=gen,scale=True,scaler="vsr",multiple=4))
            self.assertTrue(Path(cmd[cmd.index("-File")+1]).is_file())
            self.assertEqual(cmd[-5:],["-Factor","4","-Model",model,"-Enhance"])
            self.assertEqual(cmd[cmd.index("-WindowId")+1],"987")
            self.assertEqual(cmd[cmd.index("-OwnerId")+1],"654")
            self.assertNotIn("-Command",cmd)
        with self.assertRaises(ValueError):
            video_rife.command(browser(),Video())

    def test_private_store_and_collision(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as root:
            file=Path(root)/"video.json"
            sibling=Path(root)/"profiles.json"
            sibling.write_bytes(b"unrelated")
            store=VideoStore(file)
            self.assertEqual(store.mode,"game")
            self.assertEqual(store.current,Video(generator="rife",protection="auto"))
            self.assertFalse(file.exists())
            c=Video(generator="quality",multiple=3,browser="edge",protection="bottom")
            store.save("video",c)
            stored=VideoStore(file)
            self.assertEqual((stored.mode,stored.current),("video",c))
            self.assertEqual(json.loads(file.read_bytes())["video"],asdict(c))
            self.assertNotIn(b"hwnd",file.read_bytes())
            stored.save("game",c)
            with self.assertRaises(ValueError):
                store.save("video",Video())
            self.assertEqual(VideoStore(file).mode,"game")
            self.assertEqual(sibling.read_bytes(),b"unrelated")

    def test_refuse_invalid_file(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as root:
            path=Path(root)/"v.json"
            for raw in (b"{}",b"[]",b'{',b"x"*2200000,b'{"mode":"game","mode":"video"}'):
                path.write_bytes(raw)
                s=VideoStore(path)
                self.assertTrue(s.warning)
                with self.assertRaises(ValueError):
                    s.save("video",Video())
                self.assertEqual(path.read_bytes(),raw)

    def test_incomplete_or_foreign_configuration(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as root:
            file=Path(root)/"settings.json"
            VideoStore(file).save("video",Video())
            doc=json.loads(file.read_bytes())
            for val in (dict(doc,mode="exe"),dict(doc,video={}),dict(doc,other=1),
                        dict(doc,video=dict(doc["video"],target=1)),dict(doc,video=None)):
                file.write_text(json.dumps(val))
                s=VideoStore(file)
                self.assertTrue(s.warning)
                self.assertEqual(s.mode,"game")

    def test_path_alias_refused(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as root:
            game=Path(root)/"p.json"
            video=Path(root)/"v.json"
            VideoStore(game).save("video",Video())
            video.hardlink_to(game)
            before=game.read_bytes()
            s=VideoStore(video)
            self.assertTrue(s.warning)
            with self.assertRaises(ValueError):
                s.save("game",Video())
            self.assertEqual(game.read_bytes(),before)


class BrowserWindow(unittest.TestCase):
    def test_rejects_unselected(self):
        candidate=browser()
        with patch.object(bt,"user") as u,patch.object(bt.win,"owner",return_value=654), \
                patch.object(bt,"caption_key",return_value=456) as cap:
            u.IsWindowVisible.return_value=True
            u.IsIconic.return_value=False
            u.GetForegroundWindow.return_value=987
            self.assertTrue(candidate.still_selected())
            cap.return_value=789
            self.assertEqual(candidate.focus_state(),"changed")
            cap.return_value=456
            u.IsIconic.return_value=True
            self.assertFalse(candidate.still_selected())
            u.IsIconic.return_value=False
            u.GetForegroundWindow.return_value=12
            self.assertEqual(candidate.focus_state(),"other")
            u.GetForegroundWindow.return_value=None
            self.assertEqual(candidate.focus_state(),"handoff")

    def test_focus_guard(self):
        source=Mock()
        source.focus_state.side_effect=["handoff","active","handoff","handoff","changed","other"]
        with patch.object(bt.time,"monotonic",side_effect=[0.,.01,.06,.07,.31,.32,5.0]):
            guard=bt.FocusGuard(source,123)
            self.assertEqual([guard.state() for _ in range(6)],
                             ["pending","active","pending","handoff","changed","other"])

    def test_selector_never_retargets(self):
        with patch.object(bt,"locations",return_value={Path("x"):"chrome"}), \
                patch.object(bt,"foreground",return_value=browser()):
            with self.assertRaises(RuntimeError):
                bt.wait_selected(lambda:False,requested=(111,654))
            with self.assertRaises(RuntimeError):
                bt.wait_selected(lambda:False,only="edge")
            self.assertIsNone(bt.wait_selected(lambda:True))
            with patch.object(bt.time,"sleep"),patch.object(bt.time,"monotonic",side_effect=[0,0,0,.6,.7]):
                self.assertEqual(bt.wait_selected(lambda:False),browser())

    def test_shortcut_preflight_rejects_same_window_new_tab(self):
        original=browser()
        with patch.object(bt,"locations",return_value={original.path:"chrome"}), \
                patch.object(bt,"foreground",return_value=replace(original,caption=999)):
            with self.assertRaisesRegex(RuntimeError,"页面已变化"):
                bt.wait_selected(lambda:False,requested=original)
        with patch.object(bt,"locations",return_value={original.path:"chrome"}), \
                patch.object(bt,"foreground",return_value=original),patch.object(bt.time,"sleep"), \
                patch.object(bt.time,"monotonic",side_effect=[0,0,0,.16,.18]):
            self.assertEqual(bt.wait_selected(lambda:False,requested=original),original)

    def test_geometry(self):
        with patch.object(bt.Browser,"still_selected",return_value=True):
            vs.prepare_window(Video(),browser())
            vs.prepare_window(Video(scale=True),browser(False))
            vs.prepare_window(Video(generator="rife"),browser(False))
            vs.prepare_window(Video(protection="bottom",generator="quality"),browser(False))
            for cfg,full in [(Video(scale=True),True),(Video(),False),
                             (Video(protection="bottom"),False)]:
                with self.assertRaises(RuntimeError):
                    vs.prepare_window(cfg,browser(full))
        with patch.object(bt.Browser,"still_selected",return_value=False),self.assertRaises(RuntimeError):
            vs.prepare_window(Video(),browser())

    def test_region_mapping(self):
        b=(-2560,60,0,1500)
        self.assertEqual(regions.protected_area(b,b,"both"),(0,317,2560,1152))
        self.assertEqual(regions.protected_area(b,b,"bottom"),(0,0,2560,1152))
        for right,mode in [((0,0,2560,1440),"bottom"),(b,"none"),((-2560,60,-160,1500),"both")]:
            with self.assertRaises(ValueError if mode=="none" else RuntimeError):
                regions.protected_area(b,right,mode)

    def test_region_cannot_touch_source(self):
        for hwnd,pid in ((987,655),(998,654)):
            with patch.object(regions.win.user,"SetWindowRgn") as change, self.assertRaises(RuntimeError):
                regions.apply(browser(),hwnd,pid,False,"both")
            change.assert_not_called()
        with patch.object(bt.Browser,"still_selected",return_value=True), \
                patch.object(regions,"is_output",return_value=False), \
                patch.object(regions.win.user,"SetWindowRgn") as change, self.assertRaises(RuntimeError):
            regions.apply(browser(),443,777,True,"bottom")
        change.assert_not_called()

    def test_foreign_region_not_replaced(self):
        dim=(0,0,2560,1440)
        with patch.object(bt.Browser,"still_selected",return_value=True), \
                patch.object(regions,"is_output",return_value=True),patch.object(regions,"bounds",return_value=dim), \
                patch.object(regions,"read_region",return_value=(0,0,123,456)), \
                patch.object(regions.win.user,"SetWindowRgn") as change,self.assertRaises(RuntimeError):
            regions.apply(browser(),443,777,True,"bottom")
        change.assert_not_called()


class Session(unittest.TestCase):
    def test_no_game_worker(self):
        with patch.object(vs.ls,"start") as ls,patch.object(vs.mp,"Worker") as mp,patch.object(video_rife,"Worker") as rife:
            vs.open_worker(Video(),browser())
            ls.assert_called_once_with(browser().target,Video().lossless_options(),video=True)
            vs.open_worker(Video(generator="quality"),browser())
            rife.assert_called_once()
            vs.open_worker(Video(generate=False,scale=True,scaler="cunny"),browser(False))
            mp.assert_called_once_with(browser().target,"CuNNy",video=True)

    def test_conflict_prevents_launch(self):
        with patch.object(vs.win.user,"RegisterHotKey",return_value=False), \
                patch.object(vs.win.user,"UnregisterHotKey") as unregister,patch.object(vs,"open_worker") as launch:
            s=vs.VideoSession(Video())
            s._work()
            result=s.events.get_nowait()
            self.assertEqual(result["type"],"done")
            self.assertIn("F10",result["error"])
            launch.assert_not_called()
            unregister.assert_not_called()

    def test_cancellation_releases_hotkey(self):
        with patch.object(vs.win.user,"RegisterHotKey",return_value=True), \
                patch.object(vs.win.user,"UnregisterHotKey") as unregister,patch.object(vs,"preflight"), \
                patch.object(vs,"open_worker") as launch,patch.object(vs.win,"stop_requested",return_value=True):
            s=vs.VideoSession(Video())
            s._work()
            self.assertEqual(s.events.get_nowait()["error"],"")
            unregister.assert_called_once()
            launch.assert_not_called()

    def test_change_ends_watch(self):
        with patch.object(bt.Browser,"focus_state",return_value="changed"),patch.object(vs.win,"stop_requested",return_value=False):
            result=vs.VideoSession(Video())._watch(browser(),Mock(pid=55))
            self.assertIn("标题",result)

    def test_report_inactive_video_enhancement(self):
        worker=Mock(pid=55)
        worker.drain.return_value=[dict(type="rates",enhancing=False,vsrUnavailable=True)]
        with patch.object(bt.Browser,"focus_state",return_value="active"),patch.object(vs.win,"stop_requested",return_value=False), \
                self.assertRaisesRegex(RuntimeError,"未生效"):
            vs.VideoSession(Video(generate=False,scaler="vsr",scale=True))._watch(browser(),worker)

    def test_driver_declined_stays_on_rife_and_reports(self):
        w=Mock(pid=88)
        w.drain.return_value=[dict(type="rates",generated=20,shown=37,enhancing=False,vsrUnavailable=True,model="rife-v4.6")]
        w.process.poll.return_value=None
        s=vs.VideoSession(Video(generator="rife",scale=True,scaler="vsr"))
        with patch.object(bt.Browser,"focus_state",return_value="active"),patch.object(vs.win,"stop_requested",side_effect=[False,True]), \
                patch.object(vs.win,"window_geometry",return_value=browser().geometry),patch.object(regions,"aligned",return_value=True), \
                patch.object(regions,"find_output",return_value=423):
            s._watch(browser(),w)
        self.assertEqual(s.events.get_nowait()["type"],"rates")
        active=s.events.get_nowait()
        self.assertEqual(active["type"],"active")
        self.assertTrue(active["vsr_failed"])

    def test_no_fake_active_if_generated_zero(self):
        for generated in [0,9]:
            w=Mock(pid=88)
            w.drain.return_value=[dict(type="rates",generated=generated,shown=37)]
            w.process.poll.return_value=None
            s=vs.VideoSession(Video(generator="rife"))
            with patch.object(bt.Browser,"focus_state",return_value="active"),patch.object(vs.win,"stop_requested",side_effect=[False,True]), \
                    patch.object(vs.win,"window_geometry",return_value=browser().geometry),patch.object(regions,"aligned",return_value=True), \
                    patch.object(regions,"find_output",return_value=423):
                s._watch(browser(),w)
            self.assertEqual(s.events.get_nowait()["type"],"rates")
            self.assertEqual(s.events.empty(),generated==0)


if __name__=="__main__":
    unittest.main()
