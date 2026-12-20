"""Exercise the Qt controls offscreen with isolated data and no global hotkeys."""
from dataclasses import replace
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
os.environ["QT_QPA_PLATFORM"]="offscreen"

from framekite import LOCAL
from framekite.video.video_sites import BUILTINS, Match, classify
from framekite.ui import panel
from tests.checks.check_panel import pump
from framekite.ui import qt_video
from framekite import windows_api as win
from framekite.video.video_profiles import Video, VideoStore, GENERATION, SCALING
from PySide6.QtWidgets import QApplication, QDialog, QScrollArea, QLabel, QPushButton
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest


def pick(menu,value):
    action,=[a for a in menu.menu().actions() if a.data()==value]
    assert action.isVisible() and action.isEnabled()
    action.trigger()
    pump()
    assert action.isChecked() and action.text() in menu.text()


def dialog_action(v,button,key,options):
    checked=[]
    def choose():
        dialog=QApplication.activeModalWidget()
        try:
            assert isinstance(dialog,QDialog)
            scroll=dialog.findChild(QScrollArea)
            assert scroll.horizontalScrollBar().maximum()==0
            assert list(v.pick_buttons)==list(options)
            for name,detail in options.items():
                btn=v.pick_buttons[name]
                assert detail.label in btn.accessibleName() and detail.note in btn.accessibleDescription()
                if options is SCALING and name in ("anime","ls1","nis") and v.config.bands!="none":
                    assert "暂停文字保护" in btn.accessibleDescription()
                assert btn.height()>=btn.layout().minimumSize().height()
                for child in btn.findChildren(QLabel):
                    if not child.wordWrap():
                        assert child.width()+1>=child.fontMetrics().horizontalAdvance(child.text()),(name,child.text(),child.width())
            if key:
                chosen=v.pick_buttons[key]
                scroll.ensureWidgetVisible(chosen)
                assert chosen.isEnabled()
                QTest.mouseClick(chosen,Qt.LeftButton)
            checked.append(True)
        finally:
            if dialog:
                dialog.reject()
    before=v.config
    QTimer.singleShot(95,choose)
    button.click()
    pump()
    assert checked
    if key is None:
        assert v.config==before


def check_sizes(p):
    v=p.video
    for width,height in ((752,515),(946,620),(1280,768)):
        p.resize(width,height)
        for key in v.recipes:
            v.recipes[key].click()
            pump()
            assert v.recipes[key].isChecked()
            assert v.config==replace(qt_video.RECIPES[key][1],browser=v.config.browser,protection="auto")
            assert v.guards["auto"].isChecked()
            assert v.preview.bands==v.config.bands
            assert v.scroll.horizontalScrollBar().maximum()==0
            assert v.action.isVisible() and v.preview.height()>=74
            assert v.recipe.width()>=v.recipe.fontMetrics().horizontalAdvance(v.recipe.text()),(width,v.recipe.text(),v.recipe.width())
            for btn in [v.action,v.fg_button,v.sr_button,v.fixed,v.browser,v.rules_button,
                        *v.guards.values(),*v.recipes.values()]:
                if btn.isVisible():
                    assert btn.width()>=btn.fontMetrics().horizontalAdvance(btn.text()),(width,btn.text(),btn.width())
            assert v.form.width()<=v.scroll.viewport().width()
            assert all(b.isVisible() and b.accessibleDescription() for b in v.guards.values())
            assert v.guard_note.height()>=v.guard_note.heightForWidth(v.guard_note.width())-1
            assert v.example.isVisible()==(height>=570 and key in ("normal","anime"))
            if v.example.isVisible():
                assert not v.example_image.pixmap().isNull() and v.example_image.accessibleName()
                assert v.example_image.pixmap().deviceIndependentSize().width()<=v.example_image.width()+1
            assert v.rate_mode.isVisible()==(v.config.generate and not v.config.rife)
            assert v.sharp_panel.isVisible()==(v.config.scale and v.config.scaler in ("ls1","nis"))
            assert v.keys.geometry().bottom()<=v.left.height()
    p.resize(946,620)
    pump()


def check_sites(v):
    from framekite.ui.qt_video_sites import SiteDialog
    from framekite.video.video_profiles import SiteStore
    assert v.config.follow_site and v.guards["auto"].isChecked()
    assert not v.sites.path.exists()
    assert "B 站用弹幕" in v.guard_note.text() and "YouTube 用日常" in v.guard_note.text()
    def open_dialog(test):
        done=[]
        def exercise():
            d=QApplication.activeModalWidget()
            try:
                assert isinstance(d,SiteDialog)
                scroll=d.findChild(QScrollArea)
                assert scroll.horizontalScrollBar().maximum()==0
                test(d)
                done.append(True)
            finally:
                if d and d.isVisible():
                    d.reject()
        QTimer.singleShot(70,exercise)
        v.rules_button.click()
        pump()
        assert done
    def add(d):
        d.custom_tab.click()
        d.entry.setText("not a website")
        assert not d.add_button.isEnabled()
        d.save_button.click()
        assert d.isVisible()
        d.entry.setText("https://www.BILIBILI.com/video/1?secret=private")
        assert "弹幕" in d.info.text() and d.add_button.isEnabled()
        pick(d.choice,"bottom")
        d.add_button.click()
        assert not d.entry.text() and d.rows.count()==1
        assert d.draft=={"www.bilibili.com":"bottom"}
        pick(d.choice,"both")
        d.entry.setText("https://demo.localhost:443/watch?private=yes")
        assert "日常" in d.info.text()
        d.save_button.click()
    open_dialog(add)
    initial={"www.bilibili.com":"bottom","demo.localhost":"both"}
    assert v.sites.rules==initial and SiteStore(v.sites.path).rules==initial
    assert "B 站用日常" in v.guard_note.text()
    assert b"private" not in v.sites.path.read_bytes()
    def sizes(d):
        d.custom_tab.click()
        d.resize(540,542)
        pump()
        assert d.scroll.verticalScrollBar().maximum()==0
        assert d.rows.itemAt(1).widget().height()>=36
        d.draft={f"long-name-example-{i}.example.com":"both" for i in range(18)}
        d.refresh()
        d.resize(498,356)
        pump()
        assert d.scroll.horizontalScrollBar().maximum()==0
        bar=d.scroll.verticalScrollBar()
        assert bar.maximum()>450
        bar.setValue(bar.maximum())
        pump()
        last=d.rows.itemAt(17).widget()
        assert last.geometry().bottom()-bar.value()<d.scroll.viewport().height()
        assert last.height()>=36 and d.save_button.isVisible()
        d.cancel_button.click()
    open_dialog(sizes)
    def edit(d):
        d.custom_tab.click()
        item=d.rows.itemAt(0).widget()
        mode,=[btn for btn in item.findChildren(QPushButton) if btn.menu()]
        mode.menu().actions()[0].trigger()
        pump()
        assert d.draft["demo.localhost"]=="bottom"
        row=d.rows.itemAt(1).widget()
        remove,=[btn for btn in row.findChildren(QPushButton) if btn.text()=="移除"]
        remove.click()
        assert d.draft=={"demo.localhost":"bottom"}
    open_dialog(lambda d:(edit(d),d.cancel_button.click()))
    assert v.sites.rules==initial
    open_dialog(lambda d:(edit(d),d.save_button.click()))
    assert SiteStore(v.sites.path).rules=={"demo.localhost":"bottom"}
    def builtin_edits(d):
        assert d.pages.currentIndex()==0 and d.builtin_tab.isChecked()
        assert set(d.builtins)==set(BUILTINS) and not d.reset_all.isEnabled()
        assert d.library.horizontalScrollBar().maximum()==0
        for host,base in BUILTINS.items():
            row=d.builtins[host]
            assert row.buttons[base.protection].isChecked() and not row.reset.isEnabled()
            assert row.reset.accessibleName() and row.buttons["both"].accessibleName()
        d.search.setText("B站")
        pump()
        assert [h for h,row in d.builtins.items() if row.isVisible()]==["bilibili.com"]
        bili=d.builtins["bilibili.com"]
        QTest.mouseClick(bili.buttons["bottom"],Qt.LeftButton)
        assert bili.reset.isEnabled() and d.draft["bilibili.com"]=="bottom"
        assert "默认弹幕" in bili.description.text()
        d.search.setText("https://www.youtube.com/watch?test=1")
        pump()
        yt=d.builtins["youtube.com"]
        assert yt.isVisible() and not bili.isVisible()
        yt.buttons["both"].click()
        assert "默认日常" in yt.description.text()
        d.search.setText("YouTube")
        assert sum(row.isVisible() for row in d.builtins.values())==3
        d.edited_only.click()
        assert sum(row.isVisible() for row in d.builtins.values())==1
        before=d.draft.copy()
        d.reset_all.click()
        assert d.draft=={"demo.localhost":"bottom"} and d.empty.isVisible()
        assert d.reset_all.text()=="撤销重置"
        d.reset_all.click()
        assert d.draft==before and not d.empty.isVisible()
        d.search.clear()
        assert sum(row.isVisible() for row in d.builtins.values())==2
        assert not d.library.horizontalScrollBar().maximum()
        d.save_button.click()
    open_dialog(builtin_edits)
    changed={"demo.localhost":"bottom","bilibili.com":"bottom","youtube.com":"both"}
    assert SiteStore(v.sites.path).rules==changed
    assert "B 站用日常" in v.guard_note.text() and "YouTube 用弹幕" in v.guard_note.text()
    def individual(d):
        assert d.builtins["youtube.com"].buttons["both"].isChecked()
        d.builtins["youtube.com"].reset.click()
        assert d.builtins["youtube.com"].buttons["bottom"].isChecked()
        assert d.draft=={"demo.localhost":"bottom","bilibili.com":"bottom"}
        d.save_button.click()
    open_dialog(individual)
    assert classify("www.youtube.com",v.sites.rules).protection=="bottom"
    assert classify("www.bilibili.com",v.sites.rules).protection=="bottom"
    def builtin_via_form(d):
        d.custom_tab.click()
        d.entry.setText("https://youtube.com/watch?test=private")
        assert d.add_button.text()=="更新内置"
        d.add_button.click()
        assert d.builtins["youtube.com"].buttons["both"].isChecked()
        assert d.rows.count()==1 and d.builtin_tab.isChecked()
        d.reset_all.click()
        d.cancel_button.click()
    open_dialog(builtin_via_form)
    assert SiteStore(v.sites.path).rules=={"demo.localhost":"bottom","bilibili.com":"bottom"}
    open_dialog(lambda d:(d.reset_all.click(),d.save_button.click()))
    assert SiteStore(v.sites.path).rules=={"demo.localhost":"bottom"}
    assert classify("www.bilibili.com",v.sites.rules).protection=="both"
    assert v.config.follow_site and "B 站用弹幕" in v.guard_note.text()
    pick(v.fixed,3)
    assert v.config.follow_site and v.guards["auto"].isChecked()
    assert "自定义效果" in v.context.text() and "B 站用弹幕" in v.guard_note.text()
    with patch.object(qt_video.VideoSession,"start"):
        v.action.click()
        s=v.session
        assert s.rules==v.sites.rules and not v.rules_button.isEnabled()
        s.site=Match("both","哔哩哔哩")
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        v.tick()
        assert v.preview.bands=="both"
        assert v.example.isVisible()==(v.panel.height()>=570)
        if v.example.isVisible():
            assert v.example_key[0]=="video-37-guard"
        assert "弹幕" in v.status.text()
        s._emit("done",error="",reason="测试结束")
        v.tick()
        assert v.rules_button.isEnabled() and "弹幕" in v.previous.text()
        assert v.config.multiple==3 and v.config.follow_site
    before=v.config
    v.guards["bottom"].click()
    assert not v.config.follow_site and not v.previous.isVisible()
    assert v.config==replace(before,protection="bottom")
    v.guards["auto"].click()
    assert v.guards["auto"].isChecked() and v.config==before


def check_protection(v):
    # An older saved "both" preference is indistinguishable from a deliberate
    # choice. Keep it, even when LSFG, VSR or a new multiplier is selected.
    rules=v.sites.path.read_bytes()
    v.guards["both"].click()
    assert "所有网站" in v.guard_note.text() and "网站规则暂停" in v.guard_note.text()
    v.recipes["live"].click()
    assert v.config.generator=="ls" and v.guards["both"].isChecked()
    pick(v.fixed,6)
    ls=v.config
    v.guards["auto"].click()
    assert v.config==replace(ls,protection="auto") and v.config.follow_site
    pick(v.rate_mode,True)
    pick(v.target_rate,180)
    assert v.config.follow_site and v.guards["auto"].isChecked()
    v.recipes["normal"].click()
    pick(v.fixed,4)
    dialog_action(v,v.sr_button,"vsr",SCALING)
    tuned=v.config
    assert tuned.vsr and tuned.follow_site and v.guards["auto"].isChecked()
    for mode in ("none","both","bottom","auto"):
        v.guards[mode].click()
        assert [k for k,b in v.guards.items() if b.isChecked()]==[mode]
        assert v.config==replace(tuned,protection=mode)
        v.persist()
        assert VideoStore(v.store.path).current==v.config
    v.fg.click()
    assert not v.config.follow_site and v.guards["auto"].isChecked() and "暂停" in v.guard_note.text()
    v.fg.click()
    assert v.config==tuned and "B 站用弹幕" in v.guard_note.text()
    dialog_action(v,v.sr_button,"ls1",SCALING)
    assert v.config.enlarge and not v.config.follow_site and "整窗放大" in v.guard_note.text()
    assert v.guards["auto"].isChecked()
    v.sr.click()
    assert v.config.follow_site and v.config.multiple==4
    assert v.sites.path.read_bytes()==rules


def check_samples(v):
    from framekite.ui.qt_video_compare import VideoCompare, SCALE_ROWS, TEXT_ROWS
    state=v.config
    checked=[]
    def inspect():
        dialog=QApplication.activeModalWidget()
        try:
            assert isinstance(dialog,VideoCompare)
            assert dialog.pages.currentIndex()==int(state.enlarge)
            assert len(dialog.samples)==len(TEXT_ROWS)+len(SCALE_ROWS)
            for i in (0,1,2,0):
                dialog.tabs.button(i).click()
                pump()
                assert dialog.pages.currentIndex()==i
                scroll=dialog.pages.currentWidget()
                assert scroll.horizontalScrollBar().maximum()==0,(i,scroll.horizontalScrollBar().maximum(),dialog.size())
                visible=[s for s in dialog.samples if s.isVisible()]
                if i==2:
                    assert not visible
                    texts=[x.text() for x in scroll.findChildren(QLabel)]
                    assert all(key in texts for key in ("新增延迟","音画差","Anime4K M","弹幕","直播"))
                    for label in scroll.findChildren(QLabel):
                        assert label.wordWrap() or label.width()+1>=label.fontMetrics().horizontalAdvance(label.text())
                    continue
                assert len(visible)==len((TEXT_ROWS,SCALE_ROWS)[i])
                for label in visible:
                    pix=label.pixmap()
                    assert not pix.isNull() and label.accessibleName()
                    assert label.width()+1>=pix.deviceIndependentSize().width()
                    assert label.height()+1>=pix.deviceIndependentSize().height()
            checked.append(True)
        finally:
            if dialog:
                dialog.reject()
    QTimer.singleShot(90,inspect)
    v.compare_button.click()
    pump()
    assert checked and v.config==state and not v.session


def check(p,game_file,hotkey):
    v=p.video
    assert not p.video_mode and not v.registered
    assert p.windowTitle()=="FrameKite 帧鸢 · 原神"
    assert not v.store.path.exists()
    initial=game_file.read_bytes()
    settings=p.settings.copy()
    p.mode_items[1].click()
    pump()
    assert p.video_mode and v.registered and v.handles(qt_video.HOTKEY)
    assert p.windowTitle()=="FrameKite 帧鸢 · 浏览器视频"
    assert hotkey.call_args.args[-2:]==(0x4003,0x78)
    assert not any(s.isEnabled() for s in p.game_shortcuts)
    check_sites(v)
    check_protection(v)
    pick(v.browser,"edge")
    check_sizes(p)
    check_samples(v)
    v.recipes["normal"].click()
    v.guards["bottom"].click()
    assert v.example_key[0]=="video-89-guard"
    v.guards["none"].click()
    assert v.example_key[0]=="video-89-all"
    v.recipes["anime"].click()
    assert v.example_key[0]=="ls-6"
    check_samples(v)
    v.fg.click()
    assert v.config.generate and v.config.scale and v.config.generator=="ls"
    v.recipes["normal"].click()
    v.guards["bottom"].click()
    v.fg.click()
    dialog_action(v,v.sr_button,"anime",SCALING)
    dialog_action(v,v.fg,None,GENERATION)
    assert v.config.scale and not v.config.generate
    dialog_action(v,v.fg,"ls",GENERATION)
    assert v.config.generate and v.config.scale
    v.sr.click()
    assert v.config.bands=="bottom"
    dialog_action(v,v.sr,None,SCALING)
    assert v.config.bands=="bottom" and not v.config.scale
    v.recipes["live"].click()
    pick(v.fixed,6)
    pick(v.rate_mode,True)
    assert not v.fixed.isVisible() and v.target_rate.isVisible()
    pick(v.target_rate,180)
    assert v.config.adaptive and v.config.target==180
    dialog_action(v,v.fg_button,None,GENERATION)
    dialog_action(v,v.fg_button,"quality",GENERATION)
    assert v.config.rife and not v.config.adaptive and v.config.multiple==4
    assert [x.data() for x in v.fixed.menu().actions() if x.isVisible()]==[2,3,4]
    pick(v.fixed,3)
    v.guards["both"].click()
    dialog_action(v,v.sr_button,"vsr",SCALING)
    assert v.config.vsr and v.config.rife
    v.fg.click()
    assert not v.config.generate and v.config.vsr and v.action.isEnabled()
    v.sr.click()
    assert not v.config.active and not v.action.isEnabled() and not v.preview.isEnabled()
    dialog_action(v,v.sr_button,"anime",SCALING)
    assert not v.config.generate and v.config.scale
    dialog_action(v,v.fg_button,"ls",GENERATION)
    assert v.config.generate and v.config.scale and v.config.scaler=="anime"
    for sr in ("ls1","nis"):
        dialog_action(v,v.sr_button,sr,SCALING)
        v.sharp.setValue(8)
        assert v.config.sharpness==8 and v.sharp_panel.isVisible()
        reset,=[b for b in v.sharp_panel.findChildren(QPushButton) if b.text()=="还原"]
        reset.click()
        assert v.config.sharpness==1
    for option in ("cunny","fsrcnnx"):
        dialog_action(v,v.sr_button,option,SCALING)
        assert v.config.magpie and not v.config.generate
    dialog_action(v,v.fg,"rife",GENERATION)
    assert v.config.rife and not v.config.magpie
    dialog_action(v,v.sr,"ls1",SCALING)
    assert v.config.generator=="ls" and v.config.scale
    v.recipes["film"].click()
    assert v.config.browser=="edge"
    v.guards["both"].click()
    v.persist()
    assert v.store.path.name=="video.json"
    assert VideoStore(v.store.path).current==v.config
    assert VideoStore(v.store.path).mode=="video"
    assert game_file.read_bytes()==initial
    assert p.settings==settings
    p.mode_items[0].click()
    assert not p.video_mode and not v.registered
    assert p.windowTitle()=="FrameKite 帧鸢 · 原神"
    assert all(s.isEnabled() for s in p.game_shortcuts)
    v.persist()
    assert VideoStore(v.store.path).mode=="game"
    with patch.object(p,"session",object()):
        p.set_destination(True)
        assert not p.video_mode and not p.mode_items[1].isEnabled()
    p._mode_buttons()
    hotkey.return_value=False
    p.mode_items[1].click()
    pump()
    assert not v.registered and "占用" in v.keys.text()
    hotkey.return_value=True
    p.mode_items[0].click()
    p.mode_items[1].click()
    assert v.registered
    from tests.unit.test_video import browser as mock_browser
    selected=mock_browser()
    with patch.object(qt_video.browser_target,"foreground",return_value=selected),patch.object(qt_video.VideoSession,"start"):
        v.hotkey()
        assert v.target==selected.hwnd and v.session.requested==selected
        v.session._emit("done",error="",reason="测试结束")
        v.tick()
        assert v.session is None
    with patch.object(qt_video.VideoSession,"start") as start,patch.object(p,"toggle") as game:
        v.preview.click()
        start.assert_called_once()
        assert not p.mode_items[0].isEnabled() and not v.form.isEnabled()
        assert v.preview.busy and v.action.text()=="取消连接"
        p.set_destination(False)
        assert p.video_mode and v.session
        s=v.session
        s._emit("waiting")
        v.tick()
        assert "秒" in v.status.text()
        s._emit("connecting",name="Edge",hwnd=111)
        s._emit("active",name="Edge",engine="RIFE 4.6")
        s._emit("rates",model="rife-v4.6",source=29.98,fps=59.94,shown=50,generated=26)
        v.tick()
        assert "停止" in v.action.text() and "59.9" in v.detail.text()
        assert "固定弹幕" in v.status.text()
        p._primary()
        assert s.cancel.is_set() and not v.action.isEnabled()
        s._emit("done",reason="用户停止",error="")
        v.tick()
        assert v.session is None and p.mode_items[0].isEnabled()
        assert "59.9" in v.previous.text()
        v.action.click()
        v.session._emit("done",reason="失败",error="浏览器失焦")
        v.tick()
        assert v.session is None and "失焦" in v.detail.text()
        game.assert_not_called()
    assert game_file.read_bytes()==initial
    with patch.object(win.user,"GetForegroundWindow",return_value=776) as fg, \
            patch.object(win,"bounds",return_value=((0,0),(2560,1440))):
        v.notice.display(776,"启动失败","请先播放视频。",True)
        assert v.notice.isVisible()
        assert v.notice.windowFlags() & Qt.WindowDoesNotAcceptFocus
        assert v.notice.windowFlags() & Qt.WindowTransparentForInput
        target=replace(selected,hwnd=776)
        with patch.object(qt_video.browser_target, "foreground", side_effect=[None, target]):
            v.hotkey()
            assert v.session is None and "Edge" in v.notice.message.text()
        with patch.object(qt_video.browser_target, "foreground", return_value=target), \
                patch.object(p, "missing_component", return_value="video"):
            v.hotkey()
            assert v.session is None and "组件与路径" in v.notice.message.text()
        fg.return_value=333
        v.tick()
        assert not v.notice.isVisible()
    # Keep the panel hidden during playback. A separate non-activating window
    # remains visible. A first reading is only credible after a real active event.
    with patch.object(win.user,"GetForegroundWindow",return_value=776), \
            patch.object(win,"bounds",return_value=((0,0),(2560,1440))), \
            patch.object(qt_video.VideoSession,"start"):
        v.recipes["normal"].click()
        v.guards["auto"].click()
        assert v.hud_toggle.isChecked()
        v.action.click()
        s=v.session
        s._emit("connecting",name="Chrome",hwnd=776)
        s.site=Match("both","哔哩哔哩")
        s._emit("rates",source=30,fps=60,shown=42,generated=21,model="rife-v4.6")
        v.tick()
        assert not v.last and v.notice.isVisible() and "正在连接" in v.notice.title.text()
        assert v.notice.parentWidget() is None
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        v.tick()
        assert "60.0" in v.notice.message.text()
        assert "顶部 22% 的弹幕由浏览器直接显示" in v.notice.message.text()
        assert "底部 20% 保护字幕" in v.notice.message.text()
        s._emit("rates",source=30,fps=60,shown=50,generated=25,model="rife-v4.6")
        v.tick()
        assert v.last["generated"]==25
        intro=v.notice.until
        s._emit("rates",source=30,fps=58.5,shown=60,generated=30,model="rife-v4.6")
        v.tick()
        assert "58.5" in v.notice.message.text() and v.notice.until==intro
        v.notice.until=0
        v.tick()
        assert v.notice.small and v.notice.isVisible() and "58.5" in v.notice.title.text()
        assert "自动弹幕" in v.notice.title.text()
        s._emit("rates",source=30,fps=60,shown=42,generated=21,state="Bypass")
        v.tick()
        assert "未补帧" in v.notice.title.text() and "FPS" not in v.notice.title.text()
        s._emit("paused")
        s._emit("rates",state="Starting",source=30,fps=0,shown=60,generated=30)
        v.tick()
        assert v.notice.small and "准备模型" in v.notice.title.text()
        s._emit("rates",state="Interpolating",source=60,fps=159.1,shown=121,generated=67)
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        v.tick()
        assert v.notice.small and "159.1" in v.notice.title.text()
        # Changing size invalidates both the old rate and its cumulative counters.
        s._emit("resizing",name="Chrome",hwnd=776,mode="resize")
        v.tick()
        assert v.session is s and not v.connected and not v.progress.data and not v.last
        assert v.notice.small and "适配" in v.notice.title.text() and "FPS" not in v.notice.title.text()
        s._emit("rates",state="Starting",source=60,fps=150.0,shown=123,generated=70)
        s._emit("paused")
        s._emit("connecting",name="Chrome",hwnd=776)
        v.tick()
        assert "适配" in v.status.text() and "适配" in v.notice.title.text() and not v.last
        s._emit("rates",state="Interpolating",source=30,fps=59.4,shown=22,generated=10)
        v.tick()
        assert "FPS" not in v.notice.title.text() and not v.last
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        v.tick()
        assert v.session is s and v.notice.small and "59.4" in v.notice.title.text()
        assert v.preview.bands=="both" and v.last["generated"]==10
        s._emit("done",reason="网页标题变化，增强已停止",error="")
        v.tick()
        assert "标题变化" in v.notice.message.text() and "59.4" in v.previous.text()
        v.hud_toggle.click()
        assert not qt_video.HudPreference(v.hud_preference.path).enabled
        v.action.click()
        s=v.session
        s._emit("connecting",name="Chrome",hwnd=776)
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        v.tick()
        assert v.notice.isVisible()
        v.notice.until=0
        v.tick()
        assert not v.notice.isVisible()
        s._emit("done",reason="测试结束",error="")
        v.tick()
        # A user action can be required even with the persistent indicator off.
        v.action.click()
        s=v.session
        s._emit("waiting")
        s._emit("resizing",name="Chrome",hwnd=776,mode="window")
        v.tick()
        assert "小窗" in v.status.text() and "小窗" in v.notice.title.text() and not v.wait_end
        s._emit("resizing",name="Chrome",hwnd=776,mode="larger")
        v.tick()
        assert "窗口过小" in v.status.text() and "F10" in v.notice.message.text()
        assert v.action.isEnabled()
        # Same cancellation signal as the session's Ctrl + Alt + F10 handler.
        with patch.object(win,"stop_requested",return_value=True):
            assert s._stop()
        s._emit("active",name="Chrome",engine="RIFE 4.6")
        s._emit("done",reason="视频增强已停止",error="")
        v.tick()
        assert not v.session and not v.resize_mode and "已停止" in v.notice.title.text()
        v.hud_toggle.click()
        assert v.hud_toggle.isChecked()
        v.recipes["live"].click()
        assert "连接状态" in v.hud_note.text()
        v.action.click()
        s=v.session
        s._emit("connecting",name="Chrome",hwnd=776)
        s._emit("resizing",name="Chrome",hwnd=776,mode="fullscreen")
        v.tick()
        assert "等待全屏" in v.status.text() and "全屏" in v.notice.title.text() and not v.connected
        s._emit("active",name="Chrome",engine="LSFG 4")
        v.tick()
        assert not v.resize_mode
        v.notice.until=0
        v.tick()
        assert "已连接" in v.notice.title.text() and "FPS" not in v.notice.title.text()
        s._emit("paused")
        v.tick()
        assert "暂停" in v.notice.title.text()
        s._emit("active",name="Chrome",engine="LSFG 4")
        v.tick()
        assert "LSFG 4" in v.notice.title.text()
        s._emit("done",reason="测试结束",error="")
        v.tick()
        assert "上次连接" in v.previous.text() and "FPS" not in v.previous.text()
        v.recipes["normal"].click()
        v.guards["auto"].click()
        v.persist()
    v.notice.clear()
    return v.config


def main():
    app=QApplication([])
    for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","segoeuib.ttf","seguisb.ttf","seguisym.ttf"):
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
    panel.style_app(app)
    errors=[]
    def fail(kind,error,tb):
        sys.__excepthook__(kind,error,tb)
        errors.append(error)
    with TemporaryDirectory(dir=LOCAL) as folder, \
            patch.object(sys,"excepthook",fail),patch.object(panel.Panel,"_probe"), \
            patch.object(win.user,"RegisterHotKey",return_value=True) as reg, \
            patch.object(win.user,"UnregisterHotKey",return_value=True), \
            patch.object(panel.engine,"run",side_effect=AssertionError("game launched")):
        path=Path(folder)/"profiles.json"
        store=panel.ProfileStore(path)
        store.save(store.current)
        original=path.read_bytes()
        p=panel.Panel(store)
        p.show()
        pump()
        try:
            expected=check(p,path,reg)
        finally:
            p.close()
            pump()
        restored=panel.Panel(panel.ProfileStore(path))
        restored.show()
        pump()
        assert restored.video_mode and restored.video.config==expected
        assert restored.windowTitle()=="FrameKite 帧鸢 · 浏览器视频"
        assert not restored._game_probe_started
        assert path.read_bytes()==original
        with patch.object(qt_video.VideoSession,"start"):
            restored.video.action.click()
            running=restored.video.session
            restored.close()
            assert running.cancel.is_set() and restored.isVisible()
            running._emit("done",reason="stopped",error="")
            restored._poll()
            pump()
            assert not restored.isVisible() and not restored.video.registered
        # Opening an older manual preference must never opt into a host lookup.
        prefs=VideoStore(restored.video.store.path)
        prefs.save("video",qt_video.AUTO_VIDEO.changed(protection="both"))
        previous=prefs.path.read_bytes()
        fixed=panel.Panel(panel.ProfileStore(path))
        fixed.show()
        pump()
        try:
            assert fixed.video.guards["both"].isChecked() and fixed.video.recipes["normal"].isChecked()
            assert not fixed.video.config.follow_site and "网站规则暂停" in fixed.video.guard_note.text()
            assert "固定弹幕" in fixed.video.recipe_info.text()
        finally:
            fixed.close()
            pump()
        assert prefs.path.read_bytes()==previous and path.read_bytes()==original
        assert not errors,errors
    print("视频面板回归通过",app.devicePixelRatio())


if __name__=="__main__":
    main()
