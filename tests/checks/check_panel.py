"""Exercise the actual panel against a temporary store. No capture or engine."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import time

from framekite import LOCAL
from framekite import windows_api as win

from framekite.ui.panel import (QApplication, QDialog, QLineEdit, QPushButton, QFileDialog, AUTO, DRIVER, EXTERNAL, LOSSLESS,
                   Panel, Session, engine, style_app, ProfileStore, DEFAULTS)
from framekite.engines import lossless_session as ls
from PySide6.QtCore import Qt, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QScrollArea
from PySide6.QtGui import QFontDatabase


def pump():
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    QApplication.processEvents()


def wait_for(test, seconds=2):
    end = time.monotonic()+seconds
    while not test() and time.monotonic() < end:
        QTest.qWait(15)
    assert test(), "timeout waiting for GUI state"


def check_hud(hud):
    # The game can move while the output remains on a monitor left of the primary.
    size = win.WindowGeometry(1920,1080,1922,1119,0)
    with patch.object(win,"user") as user, patch.object(win,"window_geometry",return_value=size), \
            patch.object(win,"bounds",return_value=((-2560,0),(2560,1440))) as bounds, \
            patch.object(hud,"isVisible",return_value=True):
        user.GetForegroundWindow.return_value = 41
        for scaled in (True,False):
            hud.position((41,12),3,True,(180,160,90,80),"present",scaled=scaled)
            dpr = hud.devicePixelRatioF()
            gap = round(14*dpr)
            right, bottom = (0,1440) if scaled else (1920,1080)
            assert user.SetWindowPos.call_args.args[2:4] == (
                right-round(hud.width()*dpr)-gap, bottom-round(hud.height()*dpr)-gap)
        bounds.assert_called_once_with(41,None,True)
    hud.rect_cache = None


def check(w, path):
    def click(group, value):
        target = w.groups[group].button(value)
        assert target.isVisible() and target.isEnabled(), (group,value)
        QTest.mouseClick(target, Qt.LeftButton)
        pump()

    def menu(button, text):
        # Exercise the real menu builder and command without moving the desktop cursor.
        menu = button.menu()
        menu.aboutToShow.emit()
        command = next(a for a in menu.actions() if text in a.text())
        assert command.isEnabled()
        command.trigger()
        pump()

    def submit(value):
        dialog = next(d for d in w.findChildren(QDialog) if d.isVisible())
        entry = dialog.findChild(QLineEdit)
        entry.setText(value)
        next(b for b in dialog.findChildren(QPushButton) if b.text()=="保存").click()
        pump()

    assert not path.exists()
    assert w.settings == DEFAULTS
    assert any("变速测试" in a.text() for a in w.test.menu().actions())
    assert w.pages.currentIndex() == 0 and "sr_mode" not in w.groups
    assert not hasattr(w, "bridge") and not hasattr(w, "_read_game_info")
    # Only the video workspace may expose SR. In particular, never restore the game bridge.
    for b in w.findChildren(QPushButton):
        assert not any(word in b.text() for word in ("桥接","DLAA","外置 DLSS 启动"))
        assert "超分" not in b.text() or (w.video.right.isAncestorOf(b) and not b.isVisible())
    assert not w.video_mode and not w.video.registered
    w.manage.menu().aboutToShow.emit()
    assert all("原神画质" not in action.text() for action in w.manage.menu().actions())
    # The advanced page is a stable entry after the About taps unlock it, and
    # must stay out of the menu until then.
    support = w.support_menu
    support.aboutToShow.emit()
    # The panel reads the real store, so force the locked state explicitly
    # rather than depending on what this machine happens to have unlocked.
    with patch.object(w,"_advanced",
                      return_value=SimpleNamespace(activated=False,direct_launch=False,
                                                   framecap=False,fps_limit=120)):
        support.aboutToShow.emit()
        assert all(a.text() != "高级功能" for a in support.actions() if a.isVisible())
    with patch.object(w,"_advanced",
                      return_value=SimpleNamespace(activated=True,direct_launch=False,
                                                   framecap=False,fps_limit=120)):
        support.aboutToShow.emit()
        advanced_entry = [a for a in support.actions() if a.text() == "高级功能"]
        assert len(advanced_entry) == 1 and advanced_entry[0].isVisible()
        assert support.actions()[-1].text() == "高级功能"
    assert w.switches["fg_enabled"].isChecked() and w.monitor.isVisible()
    assert w.launch.isVisible() == (w._screen_size() == (2560,1440))
    with patch.object(w,"_screen_size",return_value=(2560,1440)), patch.object(w,"toggle") as launch:
        w._features()
        assert w.launch.isVisible() and "2K 全屏" in w.launch.text()
        for multiplier in (3,6):
            click("multiplier",multiplier)
            w.launch.click()
            launch.assert_called_once_with(launch_size=(2560,1440), fullscreen=True)
            launch.reset_mock()
        w.session = Session(w.settings,launch_size=(2560,1440),fullscreen=True)
        w._features()
        assert not w.launch.isVisible()
        w.session = None
        w._idle()
        with patch.object(w,"_screen_size",return_value=(1920,1080)):
            w.launch.click()
            assert not w.launch.isVisible()
            launch.assert_not_called()
    w._features()
    original_size = w.size()
    for size in ((946,786),(752,515)):
        w.resize(*size)
        pump()
        viewport = w.pages.currentWidget().viewport()
        controls = w.groups["multiplier"].buttons()
        for control in controls+[w.switches["fg_enabled"],w.backend,w.scaler,w.switches["scale_enabled"]]:
            rect = control.rect().translated(control.mapTo(viewport,control.rect().topLeft()))
            assert viewport.rect().contains(rect), (size,control.text(),rect)
            assert control.fontMetrics().horizontalAdvance(control.text()) <= control.width()
    w.resize(original_size)
    w.switches["fg_enabled"].click()
    assert not w.test.isEnabled() and not w.monitor.isVisible() and not w.fg_controls.isEnabled()
    assert not w.launch.isVisible() and not w.action.isEnabled()
    with patch("framekite.ui.panel.Session") as start:
        w.toggle()
        start.assert_not_called()
    w.switches["scale_enabled"].click()
    pump()
    assert w.action.isEnabled() and w.test.isEnabled() and not w.launch.isVisible()
    assert "缩放" in w.action.text() and w.solo_mode.text()=="Lanczos"
    assert not w.groups["tabs"].button(2).isEnabled()
    for mode,name in enumerate(("CuNNy","FSRCNNX","NIS"),1):
        menu(w.scaler,name)
        assert w.settings["mp_mode"]==mode and w.solo_mode.text()==name
        assert w.solo_preview.isVisible() and not w.solo_sample.pixmap().isNull()
        assert w.flush() and ProfileStore(path).current==w.settings
        assert w.settings["scale_mode"]==1 and not w.sharpening.isVisible()
    # Experimental temporal upscalers reuse the same solo-only routing but have
    # no offline chart, so the panel must not show an unrelated sample.
    for mode,name in ((4,"DLSS SR"),(5,"FSR 4"),(6,"FSR 3"),(7,"FSR 2"),(8,"XeSS SR")):
        menu(w.scaler,name)
        assert w.settings["mp_mode"]==mode and w.solo_mode.text()==name
        assert "实验性" in w.scale_tuning_hint.text()
        assert not w.solo_preview.isVisible()
        assert w.flush() and ProfileStore(path).current==w.settings
    w.compare_button.click()
    pump()
    sheet = w.findChild(QDialog,"scalerPreview")
    assert sheet and sheet.isVisible()
    assert "暂无离线样张" in " ".join(x.text() for x in sheet.findChildren(QLabel))
    sheet.reject()
    pump()
    menu(w.scaler,"NIS")
    w.switches["fg_enabled"].click()
    pump()
    assert "Lanczos" in w.scaler.text() and w.settings["mp_mode"]==3
    assert not w.solo_preview.isVisible() and "mp_mode" not in engine.effect_options(w.settings)
    w.scaler.menu().aboutToShow.emit()
    assert not next(a for a in w.scaler.menu().actions() if "CuNNy" in a.text()).isEnabled()
    w.switches["fg_enabled"].click()
    pump()
    assert "NIS" in w.scaler.text()
    with patch.object(Session,"_work"), patch.object(w.diagnostics,"start") as diag:
        w.toggle()
        w.session.thread.join(timeout=1)
        assert w.session and not w.session.driver and not w.session.tools
        assert not w.scaler.isEnabled()
        diag.assert_not_called()
        w._handle(dict(type="alternative_active",name="NIS",hwnd=123,source_pid=12,
                       worker_pid=13,width=1920,height=1080,scaled_width=2560,scaled_height=1440))
        assert "NIS" in w.state.text() and "2560" in w.detail.text()
        w._handle(dict(type="alternative_paused"))
        assert not w.hud_target and "暂停" in w.state.text()
        w.stop()
        w._handle(dict(type="done",error="",summary=""))
    for mode, name in enumerate(["Lanczos","FSR 1.0","Anime4K"],1):
        menu(w.scaler,name)
        assert w.settings["scale_mode"]==mode and w.solo_mode.text()==name and "mp_mode" not in w.settings
        assert w.flush() and ProfileStore(path).current==w.settings
    click("tabs",1)
    assert w.sharpness_name.text()=="线条强度" and "30%" in w.values["sharpness"].text()
    assert w.scales["sharpness"].value()==30 and w.settings["sharpness"]==0
    assert w.scales["sharpness"].isVisible() and not w.scales["flow"].isVisible()
    assert w.compare_button.isVisible()
    w.compare_button.click()
    pump()
    sheet = w.findChild(QDialog,"scalerPreview")
    assert sheet and sheet.isVisible()
    scroll = sheet.findChild(QScrollArea)
    assert scroll.horizontalScrollBar().maximum()==0
    picks = {b.text():b for b in sheet.findChildren(QPushButton)}
    assert picks["Anime4K"].isChecked() and {"CuNNy","FSRCNNX","NIS"}<=picks.keys()
    picks["文字平滑"].click()
    pump()
    assert w.settings["scale_mode"]==4 and w.solo_mode.text()=="文字平滑"
    assert "Catmull-Rom" in w.scale_tuning_hint.text() and not w.scales["sharpness"].isVisible()
    assert w.flush() and ProfileStore(path).current==w.settings
    menu(w.picture_scaler,"FSR 1.0")
    assert "锯齿" in w.scale_hint.text() and w.scales["sharpness"].value()==0
    w.scales["sharpness"].setValue(42)
    menu(w.picture_scaler,"文字平滑")
    assert w.settings["sharpness"]==42 and engine.effect_options(w.settings)["sharpness"]==0
    menu(w.picture_scaler,"Lanczos")
    assert w.scales["sharpness"].value()==42 and engine.effect_options(w.settings)["sharpness"]==42
    assert w.tuning_reset["sharpness"].isVisible()
    w.tuning_reset["sharpness"].click()
    assert w.settings["sharpness"]==0 and w.scales["sharpness"].value()==0
    menu(w.picture_scaler,"Anime4K")
    w.scales["sharpness"].setValue(58)
    assert w.tuning_reset["sharpness"].isVisible()
    w.tuning_reset["sharpness"].click()
    assert not w.tuning_reset["sharpness"].isVisible() and w.settings["sharpness"]==0
    assert w.scales["sharpness"].value()==30 and engine.effect_options(w.settings)["sharpness"]==30
    assert w.flush()
    click("tabs",3)
    assert not w.display_fg.isVisible() and w.switches["nv_overlay"].isVisible()
    click("tabs",0)
    with patch.object(Session,"_work"), patch.object(w.diagnostics,"start") as diag:
        w.toggle()
        w.session.thread.join(timeout=1)
        assert w.session and not w.session.driver and not w.session.tools
        assert not w.switches["scale_enabled"].isEnabled() and w.scaler.isEnabled()
        diag.assert_not_called()
        w._handle(dict(type="scaling",width=1920,height=1080,scaled_width=2560,scaled_height=1440))
        assert "运行中" in w.state.text() and "2560" in w.detail.text()
        menu(w.scaler,"Lanczos")
        assert w.flush() and w.session.changes.get_nowait()["scale_mode"]==1
        w.stop()
        w._handle(dict(type="done",error="",summary=""))
    w.switches["fg_enabled"].click()
    click("multiplier",2)
    assert "缩放" in w.action.text() and not w.launch.isVisible()
    assert w.monitor.isVisible() and w.backend.isEnabled() and "外置" in w.backend.text()
    w.backend.menu().aboutToShow.emit()
    assert not next(a for a in w.backend.menu().actions() if "Smooth Motion" in a.text()).isEnabled()
    w.switches["scale_enabled"].click()
    assert "驱动" in w.action.text() and not w.scaler.isEnabled()
    click("multiplier",6)
    assert w.action.isEnabled() and w.test.isEnabled() and w.fg_controls.isEnabled()
    click("multiplier",2)
    assert w.settings["fg_backend"]==AUTO and "驱动" in w.action.text()
    assert w.monitor.isHidden() and not w.test.isEnabled() and w.no_fps.isVisible()
    assert not w.groups["tabs"].button(1).isEnabled()
    assert w.flush() and ProfileStore(path).current["fg_backend"]==AUTO
    click("multiplier",4)
    assert "驱动" not in w.action.text() and w.monitor.isVisible()
    menu(w.backend,"NVIDIA Smooth Motion")
    assert w.settings["fg_backend"]==DRIVER and w.settings["multiplier"]==2
    assert not w.groups["multiplier"].button(3).isEnabled()
    assert not w.groups["adaptive"].button(1).isEnabled()
    assert w.flush() and ProfileStore(path).current["fg_backend"]==DRIVER
    with patch("threading.Thread.start"), patch.object(w.diagnostics,"start") as capture:
        w.toggle()
        assert w.session.driver and w.session.tools is None
        capture.assert_not_called()
        w._handle(dict(type="driver_started",pid=7,changed=True))
        assert "开关" in w.state.text() and "未测量" in w.detail.text()
        assert not w.backend.isEnabled()
        w.stop()
        w._handle(dict(type="done",error="",summary=""))
    menu(w.backend,"外置 DLSS-G")
    assert w.settings["fg_backend"]==EXTERNAL and "驱动" not in w.action.text()
    # Test the new backend on an isolated preset. Returning must keep the original intact.
    original = w.store.active
    before = dict(w.settings)
    w.modify(w.store.create,"LS 验证",before)
    menu(w.backend,"LSFG 4")
    assert w.settings["fg_backend"]==LOSSLESS and not w.launch.isVisible() and w.test.isEnabled()
    assert "LSFG 4" in w.action.text() and w.action.isEnabled()
    assert w.diagnostics.replay.isEnabled() and not w.diagnostics.pictures.isEnabled()
    assert not w.groups["tabs"].button(2).isEnabled()
    assert not w.switches["nv_overlay"].isVisible()
    click("tabs",1)
    assert w.ls_fg.isVisible() and not w.picture_fg.isVisible()
    w.scales["ls_flow"].setValue(75)
    click("ls_queue",0)
    assert w.settings["ls_flow"]==75 and w.settings["ls_queue"]==0
    assert w.settings["flow"]==before["flow"] and w.settings["queue"]==before["queue"]
    click("tabs",0)
    w.switches["scale_enabled"].click()
    assert "LS1" in w.scaler.text()
    menu(w.scaler,"Anime4K M")
    assert ls.options(w.settings,180).subtype==1
    click("tabs",1)
    assert not w.ls_sharp.isVisible()
    menu(w.picture_scaler,"NIS")
    assert w.ls_sharp.isVisible()
    w.scales["ls_sharpness"].setValue(4)
    assert ls.options(w.settings,180).sharpness==4 and w.settings["sharpness"]==before["sharpness"]
    w.tuning_reset["ls_sharpness"].click()
    assert ls.options(w.settings,180).sharpness==1
    click("tabs",0)
    click("adaptive",1)
    click("goals",240)
    assert ls.options(w.settings,180).target==240
    click("adaptive",0)
    click("multiplier",2)
    assert w.flush() and ProfileStore(path).current==w.settings
    with patch.object(Session,"_work"),patch.object(w.diagnostics,"start") as diag:
        w.toggle()
        w.session.thread.join(timeout=1)
        assert w.session.lsfg and not w.session.driver and not w.session.tools
        diag.assert_called_once()
        assert not w.scaler.isEnabled() and not w.ls_fg.isEnabled() and not w.fg_controls.isEnabled()
        w._handle(dict(type="alternative_active",name="LSFG 4",hwnd=123,source_pid=12,
                       worker_pid=13,width=1920,height=1080,scaled_width=2560,scaled_height=1440))
        now=time.monotonic()
        w._handle(dict(type="rates",fps=179.,base=90.,base_low=82.,low=160.,base_source="game",
                       stamp=now,base_stamp=now,method="DXGI · 小黄鸭进程提交"))
        assert w._monitor()[0]==(179.,160.,90.,82.) and "小黄鸭" in w.clock_info.text()
        assert w.monitor.grab().width()>20
        w._handle(dict(type="alternative_paused"))
        assert not w.hud_target and not w.history and w._monitor()[0] is None
        w.stop()
        w._handle(dict(type="done",error="",summary=""))
    w.switches["fg_enabled"].click()
    assert ls.options(w.settings,180).fg==0 and "NIS" in w.solo_mode.text()
    menu(w.scaler,"CuNNy")
    assert w.settings["mp_mode"]==1 and "ls_scaler" not in w.settings
    w.modify(w.store.delete)
    w.modify(w.store.select,original)
    assert w.settings==before and w.diagnostics.pictures.isEnabled()
    click("tabs",1)
    before = dict(w.settings)
    w.scales["flow"].setValue(52)
    assert w.tuning_reset["flow"].isVisible() and w.settings["flow"]==52
    w.tuning_reset["flow"].click()
    assert not w.tuning_reset["flow"].isVisible() and w.settings==before
    click("tabs",0)
    assert w.groups["multiplier"].button(3).isEnabled() and w.test.isEnabled()
    w.switches["screen_limit"].click()
    click("adaptive",1)
    assert w.modes.currentIndex() == 1 and not w.switches["fixed_beat"].isEnabled()
    assert w.settings["target_fps"] == 240
    w.switches["match_refresh"].click()
    assert engine.effect_options(w.settings)["adaptive"] == 1
    click("goals",360)
    assert engine.effect_options(w.settings)["adaptive"] == 360
    click("goals",0)
    submit("1001")
    submit("211")
    assert engine.effect_options(w.settings)["adaptive"] == 211
    assert ProfileStore(path).current["target_fps"] == 211
    click("adaptive",0)
    assert w.switches["fixed_beat"].isEnabled()
    assert w.settings["multiplier"] == 2 and w.settings["screen_limit"] == 1
    assert not engine.effect_options(w.settings)["adaptive"]
    click("adaptive",1)
    assert w.settings["target_fps"] == 211
    w.new.click()
    pump()
    submit("默认配置")
    submit("流畅 6×")
    assert w.store.active == "流畅 6×"
    click("multiplier",6)
    w.switches["screen_limit"].click()
    w.scales["flow"].setValue(80)
    menu(w.manage,"复制当前配置")
    submit("副本")
    assert w.settings == dict(DEFAULTS,flow=80,multiplier=6,screen_limit=1)
    menu(w.manage,"重命名")
    submit("高画质")
    click("tabs",1)
    assert w.switches["guard"].isVisible()
    assert w.more_picture.isVisible() and w.picture_advanced.isHidden()
    assert not w.compare_button.isVisible() and not w.picture_scaler.isVisible()
    w.more_picture.click()
    pump()
    assert w.switches["still"].isVisible() and w.switches["msm_tri"].isVisible()
    w.more_picture.click()
    assert w.picture_advanced.isHidden()
    w.switches["guard"].click()
    assert engine.effect_options(w.settings)["guard"] == 1
    assert "turn_only" not in w.switches and "攻击" in w.guard_hint.text()
    assert w.flush() and ProfileStore(path).current["guard"]
    click("tabs",3)
    assert not w.check_target.isEnabled()
    w.switches["counter"].click()
    assert not any(b.isEnabled() for b in w.groups["counter_pos"].buttons())
    w.switches["counter"].click()
    assert all(b.isEnabled() for b in w.groups["counter_pos"].buttons())
    w.switches["nv_overlay"].click()
    click("counter_pos",3)
    assert w.settings["nv_overlay"] == 1
    assert "nv_overlay" not in engine.effect_options(w.settings)
    click("tabs",2)
    w.switches["fixed_beat"].click()
    assert not w.settings["fixed_beat"]
    click("queue",3)
    assert not w.switches["fixed_beat"].isEnabled() and w.switches["fixed_beat"].isChecked()
    assert engine.effect_options(w.settings)["smooth"]==1
    assert w.flush() and ProfileStore(path).current["queue"]==3
    assert w.pacing_choices.isHidden()
    click("queue",4)
    assert not w.switches["fixed_beat"].isEnabled() and w.switches["fixed_beat"].isChecked()
    assert "优先低延迟" in w.queue_hint.text() and engine.effect_options(w.settings)["smooth"]==0
    assert w.flush() and ProfileStore(path).current["queue"]==4
    assert w.pacing_choices.isVisible() and w.groups["first_pacing"].checkedId()==2
    assert "1.5 秒" in w.queue_hint.text()
    w.switches["guard"].click()
    assert not w.settings["guard"] and "快速移动" not in w.queue_hint.text()
    w.switches["guard"].click()
    assert w.settings["guard"] and "1.5 秒" in w.queue_hint.text()
    for inactive in (dict(adaptive=1),dict(multiplier=2)):
        with patch.dict(w.settings,**inactive):
            w._queue_hint()
            assert "快速移动" not in w.queue_hint.text()
    click("first_pacing",1)
    assert "1% Low" in w.queue_hint.text()
    assert w.flush() and ProfileStore(path).current["first_pacing"]==1
    click("first_pacing",0)
    assert w.flush() and not ProfileStore(path).current["first_pacing"]
    w.buffering = True
    w._queue_hint()
    assert "短缓冲已启用" in w.queue_hint.text()
    w.trace_missing = True
    w._queue_hint()
    assert "逐帧数据不可用" in w.queue_hint.text()
    w.trace_missing = False
    click("first_pacing",2)
    assert w.flush() and ProfileStore(path).current["first_pacing"]==2
    with (patch.object(w,"session",Session(w.settings)),
          patch.dict(w.settings,screen_limit=0,adaptive=0,multiplier=3,guard=1,turn_only=0)):
        w._guard_controls()
        assert "复查画面" in w.guard_hint.text()
        w._handle(dict(type="capture_control",relaxed=True,hint=90,reason="quiet"))
        assert "画面平稳" in w.guard_hint.text()
        w._handle(dict(type="capture_control",relaxed=False,hint=90,reason="motion"))
        assert "恢复画面保护" in w.guard_hint.text()
        w._handle(dict(type="motion_unavailable",code=-1))
        assert "保留大幅运动保护" in w.saved.text()
        w.settings["first_pacing"]=0
        w._guard_controls()
        assert "复查画面" not in w.guard_hint.text()
        w._handle(dict(type="capture_control",relaxed=True,hint=90,reason="quiet"))
        assert "画面平稳" not in w.guard_hint.text()
    w._guard_controls()
    from framekite.diagnostics.diagnostics_store import DiagnosticStore
    from framekite.diagnostics.session_record import SessionRecord
    from framekite.ui.qt_record_list import _preview
    record = SessionRecord(w.settings,180,True)
    record.accept(dict(type="stabilizer",active=True,reason="late_first"))
    record.accept(dict(type="stabilizer",active=False,reason="turn"))
    store = DiagnosticStore(path.parent/"diagnostics")
    clip = store.save(*record.take("session"))
    summary, detail = _preview(store,clip)[:2]
    assert "智能稳帧" in summary and "稳帧优先" in summary and "智能稳帧介入 1 次" in detail
    assert [e["reason"] for e in store.read(clip)["events"]] == ["late_first","turn"]
    click("tabs",1)
    w.switches["msm_tri"].click()
    assert w.settings["msm_tri"]==1
    click("tabs",2)
    click("queue",1)
    assert not w.buffering
    assert w.switches["fixed_beat"].isEnabled() and not w.switches["fixed_beat"].isChecked()
    w.switches["fixed_beat"].click()
    menu(w.selector,"流畅 6×")
    assert w.settings["queue"] == 0 and w.settings["guard"] == 0
    assert not w.settings["nv_overlay"] and w.settings["counter_pos"] == 0
    menu(w.selector,"高画质")
    assert w.settings["queue"] == 1 and w.settings["guard"] == 1
    assert w.settings["msm_tri"] == 1
    assert w.settings["nv_overlay"] and w.groups["counter_pos"].checkedId() == 3
    exported = str(path.parent/"sample.json")
    with patch.object(QFileDialog,"getSaveFileName",return_value=(exported,"")):
        menu(w.manage,"导出当前配置")
    with patch.object(QFileDialog,"getOpenFileName",return_value=(exported,"")):
        menu(w.manage,"导入配置")
    assert w.store.active == "高画质 (2)"
    assert w.store.current == w.store.profiles["高画质"]
    with patch.object(w,"_ask",return_value=False):
        menu(w.manage,"恢复默认")
        assert w.store.current["screen_limit"] == 1
    with patch.object(w,"_ask",return_value=True):
        menu(w.manage,"恢复默认")
        assert w.settings == DEFAULTS
        menu(w.manage,"删除当前")
    assert "高画质 (2)" not in ProfileStore(path).profiles
    other = ProfileStore(path)
    other.save({"multiplier":5})
    click("tabs",0)
    click("adaptive",0)
    click("multiplier",3)
    assert not w.flush()
    menu(w.manage,"重新读取")
    assert w.settings["multiplier"]==5
    click("tabs",1)
    slider = w.scales["sharpness"]
    slider.setSliderDown(True)
    for i in range(1,95):
        slider.setValue(i)
    QTest.qWait(320)
    assert ProfileStore(path).current["sharpness"]==0
    slider.setSliderDown(False)
    wait_for(lambda: not w.pending and w.store.current["sharpness"]==94)
    assert ProfileStore(path).current["sharpness"]==94
    click("tabs",0)
    active = w.store.active
    w.modify(w.store.create,"已关闭",dict(DEFAULTS,fg_enabled=0,sr_mode=3))
    assert not w.settings["fg_enabled"] and "sr_mode" not in w.settings
    menu(w.selector,active)
    menu(w.backend,"外置 DLSS-G")
    assert w.flush()
    # The second edit returns to the last saved value while the engine is
    # still on the old one. It must receive B exactly once.
    w.session = Session(w.settings)
    w.queued = w.settings.copy()
    try:
        w._features()
        assert not w.switches["fg_enabled"].isEnabled()
        w.selector.menu().aboutToShow.emit()
        disabled = next(a for a in w.selector.menu().actions() if "已关闭" in a.text())
        assert not disabled.isEnabled()
        w._handle(dict(type="source",width=2560,height=1440))
        w._handle(dict(type="stats",real=60,generated=300,input_fps=60,output_fps=360))
        assert "帧生成运行中" in w.state.text() and "2560" in w.detail.text()
        click("multiplier",2)
        w._autosave()
        click("multiplier",3)
        assert w._complete()
        assert w.session.changes.empty()
        click("multiplier",2)
        assert w.flush()
        assert w.session.changes.get_nowait() == w.settings
        assert w.session.changes.empty()
        w._handle(dict(type="source",width=1922,height=1119))
        w._handle(dict(type="verified",source_pid=120,worker_pid=456,overlay_loaded=True))
        w._handle(dict(type="desktop_overlay",state="above"))
        assert "上方" in w.desktop_info.text()
        w._handle(dict(type="generation_size",width=1536,height=864))
        assert "1536 × 864" in w.values["flow"].text()
        previous = w.overlay_ids
        assert "已加载" in w.overlay_info.text() and "456" in w.overlay_info.text()
        with patch.object(engine,"overlay_target",return_value="source") as probe:
            w.check_target.click()
            wait_for(w.check_target.isEnabled)
            probe.assert_called_once_with(120,456)
            assert "选择了原神" in w.selection.text()
        w._handle(dict(type="latency",avg_ms=22.2,p95_ms=27.8))
        w._handle(dict(type="pacing",pairs=100,late=2,dropped=0,skipped=1))
        assert "22.2" in w.timing.text() and not w.timing.isHidden()
        assert "100" in w.monitor.toolTip()
        w._handle(dict(type="resizing",reason="尺寸改变。"))
        assert "1536" not in w.values["flow"].text() and w.generation_size is None
        assert w.timing.isHidden() and not w.monitor.toolTip()
        assert not w.source_size and not w.stats and not w.history
        assert "重新匹配" in w.state.text()
        assert not w.check_target.isEnabled() and "456" not in w.overlay_info.text()
        w._handle(dict(type="source",width=2160,height=1440))
        w._handle(dict(type="verified",source_pid=120,worker_pid=789,overlay_loaded=False))
        w._handle(dict(type="selection",ids=previous,result="worker"))
        assert "未加载" in w.overlay_info.text() and "789" in w.overlay_info.text()
        assert "选择了外置引擎" not in w.selection.text()
        assert w.source_size == "2160 × 1440"
        w.switches["guard"].click()
        original = dict(type="stats",input_fps=60,output_fps=60,real=60,generated=0)
        w._handle(original)
        assert "仅提交原始帧" in w.state.text() and "可能" in w.detail.text()
        w._handle(dict(type="guard",protected=243,pairs=313))
        w._handle(original)
        assert "243" in w.guard_hint.text() and "最近触发" in w.detail.text()
        w._handle(dict(original,output_fps=120,generated=60))
        assert "帧生成运行中" in w.state.text()
        w._handle(dict(type="rates",fps=240,low=75,base=60,base_low=50))
        now = time.monotonic()
        w._handle(dict(type="rates",fps=240,low=75,base=60,base_low=50,
                       base_source="game",stamp=now-.1,base_stamp=now-.1,dxgi_fps=239))
        w._handle(dict(type="instant",fps=198,base=59,stamp=now,base_stamp=now))
        assert w._live_values(now+.05)[:2]==((198,75,59,50),"game")
        assert w._live_values(now+2)[0] is None
        assert "DXGI" in w.clock_info.text()
        assert w._monitor(now+.90)[0] is None and w.clock_info.isHidden()
        assert w.monitor._data[5][1] is None
        w._monitor(now+2)
        assert w.monitor._data[5] is None
        w._handle(dict(type="instant",fps=111,base=42,stamp=now-.25,base_stamp=now-.25))
        assert w._live_values(now+.05)[:2]==((240,75,60,50),"game")
        w._handle(dict(type="rates",fps=240,low=75,base=60,base_low=50,base_source="capture",stamp=now-.1))
        w._handle(dict(type="instant",fps=200,base=72,stamp=now,base_stamp=now))
        assert w._live_values(now+.05)[:2]==((200,75,72,None),"game")
        assert "游戏提交" in w.clock_info.text() and "DXGI" in w.clock_info.text()
        before=w.settings.copy()
        w._handle(dict(type="turn",active=True,multiplier=before["multiplier"]))
        w._handle(dict(original,output_fps=120,generated=60))
        assert "降倍" not in w.state.text() and w.rates["low"]==75
        w._handle(dict(type="turn",active=False,multiplier=before["multiplier"]))
        assert w.settings==before and w.rates["base_low"]==50
        w._handle(dict(type="rates",fps=None,low=None,base=None,base_low=None))
        assert w._live_values(now+.1)==((120,None,60,None),"capture","引擎每秒汇总")
        assert not w.instant and "每秒汇总" in w.clock_info.text()
        w._handle(dict(type="rates_reset"))
        assert not w.history and not w.rates and not w.instant and not w.stats and w.clock_info.isHidden()
        w._handle(dict(type="turn",active=True,multiplier=before["multiplier"]))
        w.switches["guard"].click()
        assert "243" not in w.guard_hint.text() and "降倍" not in w.guard_hint.text()
        assert w.flush()
        while not w.session.changes.empty():
            w.session.changes.get_nowait()
        w.modify(w.store.select,"已关闭")
        assert w.session.cancel.is_set() and w.session.changes.empty()
    finally:
        w.session = None
        w.modify(w.store.select,active)
    # A slow write must not stop Qt processing events during shutdown.
    real_save = w.store.save
    def slow_save(settings):
        time.sleep(.3)
        real_save(settings)
    with patch.object(w.store,"save",side_effect=slow_save):
        click("multiplier",4)
        w.close()
        assert w.pending and w.isVisible()
        QTest.qWait(40)
        assert not w.pending[0].done()
        wait_for(lambda: not w.isVisible())
    assert ProfileStore(path).current["multiplier"]==4


def main():
    app = QApplication([])
    if app.platformName()=="offscreen":
        for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","segoeuib.ttf","seguisb.ttf"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+filename)
    style_app(app)
    errors = []
    def on_error(kind,exc,tb):
        sys.__excepthook__(kind,exc,tb)
        errors.append(exc)
    from framekite import advanced as advanced_module
    with TemporaryDirectory(dir=LOCAL) as directory, \
         patch.object(engine,"preflight",return_value="Test GPU"), \
         patch.object(advanced_module,"ADVANCED_PATH",Path(directory)/"advanced.json"), \
         patch.object(sys,"excepthook",on_error), patch.object(engine,"run",side_effect=AssertionError("capture")):
        path = Path(directory)/"profiles.json"
        w = Panel(ProfileStore(path))
        w.show()
        pump()
        try:
            check_hud(w.hud)
            check(w,path)
        finally:
            if w.isVisible():
                w.close()
        reopened = Panel(ProfileStore(path))
        assert reopened.settings["multiplier"]==4 and reopened.settings["sharpness"]==94
        reopened.close()
        assert not errors, errors
    print("Qt 独立缩放、帧生成、浮窗定位、2K 全屏、配置管理、拖动保存、冲突保护和重开回归通过。")


if __name__ == "__main__":
    main()
