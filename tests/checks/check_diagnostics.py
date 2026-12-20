"""End-to-end diagnostics QA. Uses only a temporary store and the controller's silent demo."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from framekite import LOCAL
from framekite.ui.panel import QApplication, QDialog, Panel, ProfileStore, style_app, win, MARK_ID
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QLabel
from tests.checks.check_resize import visible_rect
from framekite.ui.qt_replay import ReplayPlayer


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms,loop.quit)
    loop.exec()


def wait(cond, timeout=10):
    end = time.monotonic()+timeout
    while not cond() and time.monotonic()<end:
        spin(32)
    assert cond(), "Timeout waiting for diagnostics or demo state"


def above_engine(panel):
    hud = int(panel.hud.winId())
    worker = panel.overlay_ids[1]
    order = []
    @win.c.WINFUNCTYPE(win.w.BOOL, win.w.HWND, win.w.LPARAM)
    def collect(hwnd, unused):
        if hwnd==hud:
            order.append("hud")
        elif win.owner(hwnd)==worker and win.user.IsWindowVisible(hwnd):
            order.append("engine")
        return True
    win.user.EnumWindows(collect,0)
    return "hud" in order and "engine" in order and order[0]=="hud"


def check():
    replay = "--replay" in sys.argv
    pictures = "--video-only" not in sys.argv
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    style_app(app)
    errors = []
    def on_error(kind,exc,tb):
        sys.__excepthook__(kind,exc,tb)
        errors.append(exc)
    def shot(widget, name):
        if "--preview" in sys.argv:
            assert widget.grab().save(str(LOCAL / (name+".png")))
    with TemporaryDirectory(dir=LOCAL) as temp,patch.object(sys,"excepthook",on_error):
        store = ProfileStore(Path(temp)/"profiles.json")
        store.save(dict(store.current, multiplier=3,nv_overlay=1))
        panel = Panel(store)
        panel.show()
        d = panel.diagnostics
        try:
            wait(lambda:"GeForce" in panel.device.text())
            panel.diag_button.click()
            records = d.records
            wait(lambda:not records.busy)
            assert records.table.rowCount()==0 and d.enabled.isChecked() and not d.pictures.isChecked()
            assert not d.replay.isChecked() and not d.capture
            assert not d.quality.isChecked() and "540p" in d.replay_hint.text()
            d.quality.click()
            assert "720p" in d.replay_hint.text()
            d.quality.click()
            if replay:
                d.replay.click()
                assert d.replay.isChecked() and not d.capture and not d.quality.isEnabled()
            if pictures:
                d.pictures.click()
            d.close()
            panel.toggle(60)
            print("waiting for demo",flush=True)
            wait(lambda:panel.rates and panel.rates["base_low"] and panel.rates["low"],14)
            assert panel.overlay_ids and panel.stats and panel.stats["generated"]>0
            print("HUD metrics",panel.rates,"hotkey registered",d.hotkey,flush=True)
            if "--foreground" in sys.argv:
                wait(lambda:panel.hud.isVisible(),13)
                wait(lambda:above_engine(panel),2)
                pos = visible_rect(int(panel.hud.winId()))
                area = visible_rect(int(panel.demo.winId()))
                print("foreground HUD / demo",pos,area,flush=True)
                assert area[0] <= pos[0] < pos[2] <= area[2] and area[1] <= pos[1] < pos[3] <= area[3]
                shot(panel.hud,"hud-live")
                panel.groups["counter_pos"].button(3).click()
                wait(lambda:visible_rect(int(panel.hud.winId()))[0]>pos[0],2)
                panel.switches["counter"].click()
                wait(lambda:not panel.hud.isVisible(),2)
                panel.switches["counter"].click()
                wait(lambda:panel.hud.isVisible() and above_engine(panel),2)
            if replay:
                wait(lambda:d.capture and (d.capture.ready() or d.capture.error),12)
                assert d.capture.ready(), d.capture.status()
                recorder = d.capture
                assert not list(d.store.list_records())
            else:
                assert not d.capture
            if "--hotkey" in sys.argv:
                # Drive this panel's own WM_HOTKEY handler without sending any
                # system input. RegisterHotKey above must actually have succeeded.
                assert d.hotkey
                msg = win.w.MSG()
                msg.message, msg.wParam = 0x0312, MARK_ID
                assert panel.nativeEvent(b"windows_generic_MSG",win.c.addressof(msg))[0]
                wait(lambda:d.record.pending,1)
            else:
                d.mark_button.click()
            assert d.record.pending
            wait(lambda:not d.record.pending and not d.saves,9)
            print(d.message.text(),flush=True)
            panel.stop()
            wait(lambda:panel.session is None and not d.saves,14)
            assert not d.hotkey and not panel.hud.isVisible() and not d.pictures.isChecked()
            assert not d.capture and not d.replay.isChecked()
            assert d.quality.isEnabled() and not d.quality.isChecked()
            if replay:
                assert recorder.process is None and not recorder.reader.is_alive() and not recorder.ring.size
            panel.diag_button.click()
            wait(lambda:not records.busy)
            assert records.table.rowCount()==2
            reports = {report["type"]:report for report in map(d.store.read,d.store.list_records())}
            assert not reports["session"]["pictures"] and "video" not in reports["session"]
            marked = reports["mark"]
            assert any(e["type"]=="rates" and e["base_low"] for e in marked["events"])
            assert any(e["type"]=="selection" for e in marked["events"])
            assert len(marked["frames"])>=100 and {e[2] for e in marked["frames"]}=={0,1}
            assert "frames" not in reports["session"]
            print("Captured",marked["pictures"],"events",len(marked["events"]),flush=True)
            assert {p["kind"] for p in marked["pictures"]}==({"real","generated"} if pictures else set())
            if replay:
                video = marked["video"]
                print("视频", {k:v for k,v in video.items() if k!="pts_ms"},flush=True)
                assert video["source"]=="SuperMotionOutput" and not video["partial"]
                assert 4.9 <= video["mark_sec"] <= 5.45 and 4.9 <= video["duration"]-video["mark_sec"] <= 5.45
                assert len(video["pts_ms"]) > 100
            else:
                assert "video" not in marked
            assert all(p["completed"]>=p["requested"]>=marked["marker_seconds"] for p in marked["pictures"])
            records.table.selectRow(1)
            shot(d,"diag-live")
            records.view_button.click()
            wait(lambda:not records.busy)
            view = records.findChild(QDialog,"recordPreview")
            assert view and view.isVisible()
            assert len([l for l in view.findChildren(QLabel) if l.pixmap() and not l.pixmap().isNull()])==(2 if pictures else 0)
            if replay:
                player = view.findChild(ReplayPlayer,"replayPlayer")
                wait(lambda:player.frame_count>3 or player.error)
                assert not player.error, player.error
                player.play_button.click()
                assert player.paused
                player.slow_button.click()
                assert player.speed == .25
                player.mark_button.click()
                wait(lambda:player.current_frame>=0 or player.error)
                assert not player.error and 0<=player.mark_sec-player.position<.15
                first = player.current_frame
                shot(view,"diag-replay")
                count = player.frame_count
                player.play_button.click()
                wait(lambda:player.frame_count >= count+10 or player.error)
                assert player.frame_count-count == player.current_frame-first and not player.error
                print("定位标记和 0.25× 逐帧慢放通过",flush=True)
                decoder = player.decoder
            else:
                shot(view,"diag-preview")
            view.close()
            if replay:
                wait(lambda:decoder.done)
            with patch.object(records,"_ask",return_value=False):
                records.delete_button.click()
                records.clear_button.click()
                assert len(d.store.list_records())==2
            with patch.object(records,"_ask",return_value=True):
                records.delete_button.click()
                wait(lambda:not records.busy)
                assert len(d.store.list_records())==1
                records.clear_button.click()
                wait(lambda:not records.busy)
                assert not d.store.list_records() and records.table.rowCount()==0
            assert not errors, errors
            print("记录、分帧预览、取消、单条删除、清空与资源回收通过。")
        finally:
            panel.close()
            wait(lambda:panel.session is None and not panel.isVisible(),15)
    assert not errors, errors


if __name__=="__main__":
    check()
