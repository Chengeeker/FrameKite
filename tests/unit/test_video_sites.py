"""No foreground windows, live URL reads, hotkeys or engine processes in this suite."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from framekite import LOCAL
from framekite.video import browser_address as address
from framekite.video import browser_target
from tests.unit.test_video import browser
from framekite.video.video_profiles import AUTO_VIDEO, DEFAULT_VIDEO, SiteStore, Video, VideoStore
from framekite.video import video_session as session
from framekite.video.video_sites import (BUILTINS, DAILY, DANMAKU, MAX_RULES, Match, checked_rules, classify,
                         edit_builtin, reset_builtins, hostname, rule_host)


class WebsitePolicy(unittest.TestCase):
    def test_site_examples_and_all_builtin_roots(self):
        self.assertEqual(classify(hostname("https://www.bilibili.com/video/1")),
                         Match("both","哔哩哔哩"))
        self.assertEqual(classify(hostname("https://m.youtube.com/watch?v=test")),
                         Match("bottom","YouTube"))
        self.assertFalse(set(DANMAKU)&set(DAILY))
        for mode,sites in (("bottom",DAILY),("both",DANMAKU)):
            for host,name in sites.items():
                with self.subTest(host=host):
                    self.assertEqual(classify(host),Match(mode,name))
                    sub=hostname(f"HTTPS://Live.{host.upper()}.:8443/anything?to=other.org")
                    self.assertEqual(classify(sub),Match(mode,name))

    def test_boundaries(self):
        for other in ("notbilibili.com","bilibili.com.fake.org","qq.com","news.qq.com",
                      "gamer.com.tw","www.sohu.com","example.com/bilibili.com",
                      "elsewhere.test/?next=https://bilibili.com","www.example.org/#v.qq.com"):
            with self.subTest(other=other):
                self.assertEqual(classify(hostname("https://"+other)),Match("bottom","其他网站"))

    def test_invalid_or_non_web(self):
        for value in ("",None,1,"https://","file:///bilibili.com","chrome://bilibili.com",
                      "view-source:https://bilibili.com","data:,bilibili.com","https://-bad.test",
                      "https://bad..example","https://test.com:80000","https://[bad",
                      "https://name:pass@bilibili.com","https://user@evil.com","https://bad.test\\@bilibili.com",
                      "https://bad.test\nbilibili.com","https://user name.jp","https://a.b:bad/"):
            with self.subTest(value=value):
                self.assertFalse(hostname(value))
                self.assertFalse(rule_host(value))
        self.assertFalse(hostname("bilibili.com"))
        self.assertEqual(classify(""),Match("bottom","未识别网站"))

    def test_rules_keep_only_host(self):
        self.assertEqual(rule_host("  Live.Bilibili.COM:444/watch?p=hello#data  "),"live.bilibili.com")
        self.assertEqual(rule_host("https://例子.测试/播放"),"xn--fsqu00a.xn--0zwm56d")
        for addr in ("http://127.0.0.1:1234/","https://[::1]/","http://localhost:123/"):
            host=hostname(addr)
            self.assertTrue(host)
            self.assertEqual(rule_host(host),host)
            self.assertEqual(classify(host,{host:"both"}).protection,"both")
        self.assertEqual(classify("192.168.0.1",{"0.1":"both"}).protection,"bottom")

    def test_explicit_and_longest_rule_win(self):
        rules={"bilibili.com":"bottom","live.bilibili.com":"both","youtube.com":"both"}
        self.assertEqual(classify("www.bilibili.com",rules),Match("bottom","哔哩哔哩",True))
        self.assertEqual(classify("a.live.bilibili.com",rules),Match("both","哔哩哔哩",True))
        self.assertEqual(classify("player.youtube.com",rules),Match("both","YouTube",True))
        self.assertEqual(classify("notyoutube.com",rules),Match("bottom","其他网站"))
        self.assertEqual(classify("private.lab",{"private.lab":"both"}).summary,"网站规则 · 弹幕（自定）")
        self.assertNotIn("private.lab",repr(classify("private.lab")))

    def test_every_builtin_can_change_and_return_to_the_factory_setting(self):
        rules={"live.bilibili.com":"both","custom.example":"bottom"}
        for host,base in BUILTINS.items():
            other="bottom" if base.protection=="both" else "both"
            edited=edit_builtin(rules,host,other)
            self.assertEqual(classify("www."+host,edited),Match(other,base.site,True))
            self.assertEqual(classify(host,rules),base)
            self.assertEqual(edit_builtin(edited,host),rules)
            self.assertEqual(edit_builtin(edited,host,base.protection),rules)
            self.assertEqual(classify("live.bilibili.com",edited).protection,"both")
        self.assertEqual(len(rules),2)

    def test_overrides_do_not_consume_custom_slots(self):
        custom={f"s{i}.example":"both" for i in range(MAX_RULES)}
        draft=custom.copy()
        for host,base in BUILTINS.items():
            draft=edit_builtin(draft,host,"bottom" if base.protection=="both" else "both")
        self.assertEqual(checked_rules(draft),draft)
        self.assertEqual(reset_builtins(draft),custom)
        self.assertEqual(len(draft),MAX_RULES+len(BUILTINS))
        with self.assertRaises(ValueError):
            checked_rules(dict(draft,**{"extra.org":"both"}))

    def test_explicit_parent_and_alias_rules_survive_individual_reset(self):
        custom={"qq.com":"bottom","player.v.qq.com":"bottom","youtu.be":"both"}
        draft=edit_builtin(custom,"v.qq.com","both")
        self.assertEqual(classify("v.qq.com",draft).protection,"both")
        self.assertEqual(classify("player.v.qq.com",draft).protection,"bottom")
        self.assertEqual(edit_builtin(draft,"v.qq.com"),custom)
        self.assertEqual(classify("v.qq.com",custom),Match("bottom","腾讯视频",True))
        self.assertEqual(classify("youtube.com",custom),Match("bottom","YouTube"))
        self.assertEqual(reset_builtins(custom),{"qq.com":"bottom","player.v.qq.com":"bottom"})
        for host,mode in (("example.org",None),("youtube.com","auto")):
            with self.assertRaises(ValueError):
                edit_builtin(custom,host,mode)

    def test_reject_invalid_saved_rules(self):
        for value in ([],None,{"":"bottom"},{"*.test.org":"both"},{"youtube.com/film":"bottom"},
                      {"example.org":[]},{"example.org":"auto"},{"UPPER.net":"both"},
                      {f"a{i}.com":"both" for i in range(MAX_RULES+1)}):
            with self.assertRaises(ValueError):
                checked_rules(value)


class RuleFiles(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=LOCAL)
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"video-sites.json"

    def test_explicit_rules_only_and_conflict(self):
        prefs=SiteStore(self.path)
        other=SiteStore(self.path)
        prefs.save({})
        self.assertFalse(self.path.exists())
        prefs.save({rule_host("https://www.demo.org/watch?session=secret"):"both"})
        self.assertEqual(json.loads(self.path.read_bytes())["rules"],{"www.demo.org":"both"})
        self.assertNotIn(b"secret",self.path.read_bytes())
        restored=SiteStore(self.path)
        self.assertEqual(restored.rules,prefs.rules)
        with self.assertRaises(ValueError):
            other.save({"example.org":"bottom"})
        restored.save({})
        self.assertEqual(SiteStore(self.path).rules,{})

    def test_existing_file_round_trip_and_bulk_reset(self):
        sites=SiteStore(self.path)
        existing={"youtube.com":"both","live.bilibili.com":"bottom","demo.localhost":"both"}
        sites.save(existing)
        fresh=SiteStore(self.path)
        fresh.save(edit_builtin(fresh.rules,"bilibili.com","bottom"))
        reopened=SiteStore(self.path)
        self.assertEqual(reopened.rules,dict(existing,**{"bilibili.com":"bottom"}))
        reopened.save(reset_builtins(reopened.rules))
        self.assertEqual(SiteStore(self.path).rules,{"live.bilibili.com":"bottom","demo.localhost":"both"})
        self.assertEqual(classify("www.youtube.com",reopened.rules),Match("bottom","YouTube"))
        self.assertEqual(classify("live.bilibili.com",reopened.rules),Match("bottom","哔哩哔哩",True))

    def test_bad_rules_and_links_are_never_replaced(self):
        self.path.write_bytes(b'{"version":1,"rules":{"x.test":"both","x.test":"bottom"}}')
        before=self.path.read_bytes()
        second=self.path.with_name("other.json")
        for path in (self.path,second):
            if path==second:
                second.hardlink_to(self.path)
            s=SiteStore(path)
            self.assertTrue(s.warning)
            self.assertFalse(s.rules)
            with self.assertRaises(ValueError):
                s.save({"other.test":"bottom"})
            self.assertEqual(path.read_bytes(),before)

    def test_new_and_existing_preferences(self):
        prefs=VideoStore(self.path.with_name("video.json"))
        self.assertEqual(prefs.mode,"game")
        self.assertEqual(prefs.current,AUTO_VIDEO)
        for c in (DEFAULT_VIDEO,DEFAULT_VIDEO.changed(protection="both"),
                  AUTO_VIDEO.changed(multiple=4,browser="edge",scaler="vsr",scale=True)):
            prefs.save("video",c)
            self.assertEqual(VideoStore(prefs.path).current,c)
        self.assertFalse(self.path.exists())


class DocumentSelection(unittest.TestCase):
    def probe(self, elements, values, key="chrome", current=lambda: True):
        first = Mock(side_effect=elements)
        read = Mock(side_effect=values)
        with patch.object(address.time, "sleep"):
            result = address._document_or_bar(current,key,first,read)
        return result, first, read

    def test_empty_document_at_start_gets_one_retry(self):
        for first in (None, OSError("stale document")):
            value, query, read = self.probe([1,2], [first,"www.bilibili.com"])
            self.assertEqual(value, "www.bilibili.com")
            self.assertEqual(query.call_count,2)
            read.assert_called_with(2,False)

    def test_only_native_address_bar_can_resolve_an_empty_document(self):
        value, query, read = self.probe([1,2,3],[None,None,"live.bilibili.com"])
        self.assertEqual(value, "live.bilibili.com")
        query.assert_called_with(30012, "OmniboxViewViews")
        read.assert_called_with(3,True)
        value, query, _ = self.probe([1,2],[None,None],"firefox")
        self.assertEqual((value,query.call_count),("",2))

    def test_never_fallback_on_rejected_scheme_or_change_of_focus(self):
        value, query, _ = self.probe([1],[""])
        self.assertEqual((value,query.call_count),("",1))
        for sequence in ([None],["bilibili.com"]):
            value, query, _ = self.probe([1],sequence,current=Mock(side_effect=[True,False]))
            self.assertEqual((value,query.call_count),("",1))


class SiteSession(unittest.TestCase):
    def exercise(self,cfg,host="",rules=None,states=("active","active"),cancel=False,full=True):
        source=browser(full)
        current=session.VideoSession(cfg,source,rules=rules)
        def read(actual):
            self.assertEqual(actual,source)
            if cancel:
                current.cancel.set()
            return host
        with (patch.object(session.win.user,"RegisterHotKey",return_value=True),
              patch.object(session.win.user,"UnregisterHotKey") as release,
              patch.object(session.win,"stop_requested",return_value=False),
              patch.object(session,"preflight"),patch.object(session,"open_worker") as launch,
              patch.object(browser_target,"wait_selected",return_value=source),
              patch.object(browser_target.Browser,"focus_state",side_effect=states),
              patch.object(address,"selected_host",side_effect=read) as query,
              patch.object(current,"_watch",return_value="done")):
            current._work()
            release.assert_called_once()
            self.assertFalse(current.last_problem,current.last_problem)
            events=[]
            while not current.events.empty():
                events.append(current.events.get_nowait())
        self.assertEqual(events[-1]["type"],"done")
        if host:
            self.assertNotIn(host,repr(events))
        return current,query,launch,events[-1]

    def test_auto_is_one_shot_and_preserves_tuning(self):
        cfg=AUTO_VIDEO.changed(generator="quality",multiple=3,browser="chrome",scale=True,scaler="vsr")
        for host,bands in (("live.bilibili.com","both"),("youtube.com","bottom"),
                           ("unknown.test","bottom"),("","bottom")):
            current,query,launch,done=self.exercise(cfg,host)
            query.assert_called_once()
            launch.assert_called_once_with(replace(cfg,protection=bands),browser())
            self.assertEqual(current.site.protection,bands)
            self.assertTrue(cfg.follow_site)
            self.assertFalse(done["error"])

    def test_reopen_keeps_auto_separate_from_each_sessions_resolved_protection(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as folder:
            path=Path(folder)/"video.json"
            for saved in (AUTO_VIDEO.changed(multiple=4,scale=True,scaler="vsr"),
                          AUTO_VIDEO.changed(generator="ls",multiple=6,adaptive=True,target=180)):
                VideoStore(path).save("video",saved)
                before=path.read_bytes()
                for host,band in (("www.bilibili.com","both"),("www.youtube.com","bottom")):
                    cfg=VideoStore(path).current
                    self.assertEqual(cfg,saved)
                    current,query,launch,done=self.exercise(cfg,host)
                    self.assertFalse(done["error"])
                    query.assert_called_once()
                    launch.assert_called_once_with(replace(saved,protection=band),browser())
                    self.assertEqual(current.config.bands,band)
                    self.assertTrue(cfg.follow_site)
                    self.assertEqual(path.read_bytes(),before)

    def test_manual_choice_survives_tuning_enlargement_and_restart(self):
        with tempfile.TemporaryDirectory(dir=LOCAL) as folder:
            path=Path(folder)/"video.json"
            for mode in ("both","bottom","none"):
                manual=DEFAULT_VIDEO.changed(protection=mode)
                VideoStore(path).save("video",manual)
                cfg=VideoStore(path).current.changed(multiple=3,scale=True,scaler="vsr")
                enlarged=cfg.changed(generator="ls",scaler="anime",scale=True)
                self.assertEqual(enlarged.bands,"none")
                self.assertEqual(enlarged.protection,mode)
                restored=enlarged.changed(scale=False)
                VideoStore(path).save("video",restored)
                current,query,launch,done=self.exercise(VideoStore(path).current,"www.bilibili.com")
                query.assert_not_called()
                self.assertFalse(done["error"])
                self.assertIsNone(current.site)
                self.assertEqual(current.config.bands,mode)
                launch.assert_called_once_with(restored,browser())

    def test_saved_builtin_changes_and_resets_reach_the_next_session(self):
        cfg=AUTO_VIDEO.changed(generator="quality",multiple=3,scale=True,scaler="vsr")
        with tempfile.TemporaryDirectory(dir=LOCAL) as folder:
            path=Path(folder)/"video-sites.json"
            store=SiteStore(path)
            store.save({"live.bilibili.com":"bottom"})
            for mode,expected in (("both","both"),(None,"bottom")):
                store.save(edit_builtin(store.rules,"youtube.com",mode))
                rules=SiteStore(path).rules
                for host,bands in (("www.youtube.com",expected),("live.bilibili.com","bottom"),
                                   ("www.bilibili.com","both")):
                    current,query,launch,_=self.exercise(cfg,host,rules)
                    query.assert_called_once()
                    launch.assert_called_once_with(replace(cfg,protection=bands),browser())
                    self.assertEqual(current.site.protection,bands)

    def test_native_worker_does_not_get_auto(self):
        cfg=Video(protection="auto")
        current,_,launch,_=self.exercise(cfg,"movie.example",{"movie.example":"both"})
        self.assertEqual(current.config.bands,"both")
        self.assertEqual(launch.call_args.args[0].protection,"both")
        self.assertEqual(cfg.bands,"bottom")

    def test_pinned_presets_and_scaling_never_probe(self):
        for cfg,full in ((DEFAULT_VIDEO,True),(Video(protection="both"),True),
                         (Video(),True),(Video(generate=False,scale=True,scaler="vsr",protection="auto"),True),
                         (Video(scale=True,protection="auto"),False)):
            current,query,launch,done=self.exercise(cfg,full=full)
            query.assert_not_called()
            launch.assert_called_once_with(cfg,browser(full))
            self.assertIsNone(current.site)
            self.assertFalse(done["error"])

    def test_stop_or_switch_during_query(self):
        for state in ("changed","other","hidden"):
            current,_,launch,done=self.exercise(AUTO_VIDEO,"bilibili.com",states=("active",state))
            launch.assert_not_called()
            self.assertIsNone(current.site)
            self.assertTrue(done["error"])
        current,_,launch,done=self.exercise(AUTO_VIDEO,"bilibili.com",cancel=True)
        launch.assert_not_called()
        self.assertFalse(done["error"])

    def test_helper_budget_no_raw_url_or_retarget(self):
        src=browser()
        with (patch.object(browser_target.Browser,"still_selected",return_value=True) as focus,
              patch.object(address.subprocess,"run") as probe):
            probe.return_value=Mock(returncode=0,stdout=b"bilibili.com")
            self.assertEqual(address.selected_host(src),"bilibili.com")
            self.assertNotIn("bilibili",repr(probe.call_args))
            self.assertLess(probe.call_args.kwargs["timeout"],2)
            self.assertNotIn("shell",probe.call_args.kwargs)
            focus.side_effect=[True,False]
            self.assertEqual(address.selected_host(src),"")
            focus.side_effect=None
            for data in (b"https://bilibili.com/video?token=value",b"mixed.com\n",b"a"*300,b"\xff"):
                probe.return_value.stdout=data
                self.assertEqual(address.selected_host(src),"")
            for exc in (OSError(),subprocess.TimeoutExpired("probe",1.35)):
                probe.side_effect=exc
                self.assertEqual(address.selected_host(src),"")
            focus.return_value=False
            probe.reset_mock()
            self.assertEqual(address.selected_host(src),"")
            probe.assert_not_called()


if __name__=="__main__":
    unittest.main()
