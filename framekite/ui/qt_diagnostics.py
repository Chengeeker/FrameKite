"""Session-scoped diagnostics, opt-in output replay and individual frame samples."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton
import time
import subprocess
from framekite import windows_api as win
from framekite.diagnostics.diagnostics_store import DiagnosticStore
from framekite.ui.qt_record_list import RecordList
from framekite.ui.qt_style import Switch, ERROR
from framekite.diagnostics.replay import ReplayCapture, AFTER
from framekite.diagnostics.session_record import SessionRecord
from framekite.game.profiles import lossless_mode, magpie_mode

MARK_ID = 0x4721
KEYS = "Ctrl + Alt + F9"


def hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    label.setObjectName("hint")
    return label


def save_mark(store, report, images, clip):
    """Failure to produce video must never lose the performance trace."""
    video = None
    if clip:
        try:
            video, report["video"] = clip.encode()
        except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError, subprocess.SubprocessError):
            report["video_error"] = "视频封装或校验失败"
    if video is not None:
        try:
            store.save(report, images, video)
            return (f"已保存问题记录，含 {report['video']['duration']:.1f} 秒补帧回放。",
                    "部分回放" if report["video"]["partial"] else "回放已存")
        except (OSError,ValueError):
            report.pop("video")
            report["video_error"] = "回放写入失败"
    store.save(report, images)
    if "video_error" in report:
        return "已保存性能记录。" + report["video_error"] + "。", "无回放"
    return (f"已保存问题记录，含 {len(images)} 张快照。" if images else "已保存问题记录。", "已保存")


class Diagnostics(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.store = DiagnosticStore(panel.store.path.parent / "diagnostics")
        self.writer = ThreadPoolExecutor(max_workers=1,thread_name_prefix="diagnostic-save")
        self.record = None
        self.capture = self.video_mark = self.frozen = None
        self.announced = False
        self.hotkey = False
        self.saves = []
        self.records = None
        self.setWindowTitle("本地诊断记录")
        self.resize(704,654)
        self.setMinimumSize(610,460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22,18,22,18)
        layout.setSpacing(9)
        self.enabled = Switch("保留性能记录")
        self.enabled.setChecked(True)
        self.enabled.clicked.connect(self._enable)
        layout.addWidget(self.enabled)
        layout.addWidget(hint("结束时保存最近 5 分钟的性能和配置。标记问题会另存前 60 秒和后 5 秒的数据。"))
        self.replay = Switch("缓存补帧回放（仅本次）")
        self.replay.toggled.connect(self._replay)
        layout.addWidget(self.replay)
        self.quality = Switch("高清回放（720p，最高 120 FPS）")
        layout.addWidget(self.quality)
        self.replay_hint = hint("")
        self.quality.toggled.connect(self._replay_hint)
        self._replay_hint()
        layout.addWidget(self.replay_hint)
        self.buffer_status = hint("")
        self.buffer_status.hide()
        layout.addWidget(self.buffer_status)
        self.pictures = Switch("标记时附带单帧快照（仅本次）")
        self.pictures.clicked.connect(self._pictures)
        layout.addWidget(self.pictures)
        self.snapshot_hint = hint("额外采样一张生成帧和一张原始输出帧。只需视频时可保持关闭。")
        layout.addWidget(self.snapshot_hint)
        row = QHBoxLayout()
        self.message = hint("启动帧生成后可标记问题。")
        row.addWidget(self.message,1)
        self.mark_button = QPushButton(f"标记问题   {KEYS}")
        self.mark_button.setAutoDefault(False)
        self.mark_button.clicked.connect(self.mark)
        self.mark_button.setEnabled(False)
        row.addWidget(self.mark_button)
        layout.addLayout(row)
        self.body = layout
        self.space = hint("最多 20 条、共 200 MiB，超限自动清理最早的记录。")
        self.space.setToolTip(str(self.store.root))
        layout.addWidget(self.space)

    def set_effects(self,settings):
        external = lossless_mode(settings) or magpie_mode(settings)
        enabled = self.enabled.isChecked()
        video = enabled and (not external or bool(settings["fg_enabled"]))
        if external:
            self.pictures.setChecked(False)
        if not video:
            self.replay.setChecked(False)
        self.pictures.setEnabled(enabled and not external)
        self.replay.setEnabled(video)
        self.quality.setEnabled(video and not self.replay.isChecked())
        self.snapshot_hint.setText(
            "LSFG 4 能记录游戏和输出进程的提交帧率，不能区分单张原始帧和生成帧。" if external and settings["fg_enabled"] else
            "仅缩放时不采集补帧回放和快照。" if external else
            "额外采样一张生成帧和一张原始输出帧。只需视频时可保持关闭。")

    def open_list(self):
        if self.records is None:
            self.records = RecordList(self.store,self)
            self.body.insertWidget(self.body.count()-1,self.records,1)
        else:
            self.records.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def _pictures(self,on):
        if not on and self.record:
            self.record.cancel_pictures()
            if self.panel.session and self.panel.session.tools:
                self.panel.session.tools.requests.put(None)

    def _replay_hint(self):
        mode = "高清 720p，最高 120 FPS" if self.quality.isChecked() else "低负载 540p，最高 100 FPS"
        detail = "关闭缓存后可换画质。" if self.replay.isChecked() else ""
        self.replay_hint.setText(f"{mode}，标记前后各约 5 秒。仅录补帧窗口，无声音，可能含 UID 和聊天。{detail}")

    def _replay(self,on):
        self._replay_hint()
        self.quality.setEnabled(not on and self.enabled.isChecked())
        self.quality.setToolTip("请先关闭回放缓存再切换画质。" if on else "")
        self.buffer_status.setVisible(on)
        if on:
            self.buffer_status.setText("等待帧生成启动…")
        else:
            self._stop_capture()
            self.video_mark = self.frozen = None

    def _stop_capture(self):
        if self.capture:
            self.capture.close()
            self.writer.submit(self.capture.join)
            self.capture = None

    def _buffer(self):
        p = self.panel
        if not self.replay.isChecked() or not p.session or p.session.cancel.is_set():
            return
        lsfg = getattr(p.session,"lsfg",False) is True
        if lsfg:
            # The native client doesn't label individual frames. Only arm the verified
            # output layer after both process clocks show actual rate expansion.
            rates = p.rates or {}
            now = time.monotonic()
            generating = (rates.get("base") and rates.get("fps")
                          and rates["fps"]>rates["base"]*1.05
                          and now-rates.get("stamp",0)<.85 and now-rates.get("base_stamp",0)<.85)
        else:
            generating = p.stats and p.stats.get("generated") and p.stats.get("real")
        if (not self.capture and p.overlay_ids and p.hud_target and generating
                and p.hud_target[1]==p.overlay_ids[0]):
            self.capture = ReplayCapture(*p.hud_target,p.overlay_ids[1],
                                         quality=self.quality.isChecked(),lossless=lsfg)
            self.announced = False
        if self.capture and not self.announced and not self.record.pending:
            if self.capture.error or self.capture.ready():
                p.hud.marked("回放失败" if self.capture.error else "回放就绪")
                self.announced = True
        status = self.capture.status() if self.capture else "等待引擎提交生成帧…"
        if self.buffer_status.text() != status:
            self.buffer_status.setText(status)

    def _enable(self,on):
        self.set_effects(self.panel.settings)
        if not on:
            self.replay.setChecked(False)
            self.pictures.setChecked(False)
            self._pictures(False)
            self.record = None
            self._unregister()
            self.message.setText("已停止记录，本次尚未保存的数据已丢弃。")
        elif self.panel.session:
            self.start()
        else:
            self.message.setText("启动帧生成后可标记问题。")

    def _unregister(self):
        if self.hotkey:
            win.user.UnregisterHotKey(win.w.HWND(int(self.panel.winId())), MARK_ID)
            self.hotkey = False
        self.mark_button.setEnabled(False)

    def start(self):
        if not self.enabled.isChecked():
            return
        p = self.panel
        if not p.settings["fg_enabled"] or (p.session and (p.session.driver or p.session.restore)):
            self.message.setText("性能标记和回放需要开启外置帧生成。")
            return
        self.record = SessionRecord(p.settings,p.rate,p.demo is not None)
        if lossless_mode(p.settings):
            self.record.gpu = p.device.text()
        self.hotkey = bool(win.user.RegisterHotKey(win.w.HWND(int(p.winId())),MARK_ID,0x4003,0x78))
        self.mark_button.setText(f"标记问题   {KEYS}" if self.hotkey else "标记问题")
        self.message.setText("标记将保留前 60 秒和后 5 秒的记录。" if self.hotkey else
                             "标记快捷键已被占用，仍可点击按钮。")
        if not self.hotkey:
            p.note("诊断快捷键不可用，可在诊断记录中手动标记。")
        if p.overlay_ids:
            self.record.seen = True
            self.record.gpu = p.device.text()

    def mark(self):
        log, p = self.record,self.panel
        if not (log and p.session and not p.session.cancel.is_set() and log.seen):
            return
        if len(self.saves)>=3:
            self.message.setText("正在保存上一组记录，请稍候。")
            return
        pictures = bool(self.pictures.isChecked() and p.overlay_ids and p.session.tools)
        token = log.mark(pictures)
        if token is None:
            return
        if self.replay.isChecked():
            self.video_mark = token / 1e9
        if pictures:
            p.session.tools.requests.put((token, time.monotonic()+4.75))
        if p.overlay_ids:
            p._check_target()
        self.mark_button.setEnabled(False)
        self.message.setText("已标记，正在收集后续 5 秒的记录…")
        p.hud.marked()

    def accept_event(self, data):
        if self.record:
            self.record.accept(data)
            if data["type"] in ("resizing","alternative_paused"):
                # A new worker must never supply frames for a previous mark.
                if self.video_mark is not None:
                    if self.capture:
                        self.frozen = self.capture.snapshot(self.video_mark)
                    self.video_mark = None
                self._stop_capture()

    def _save(self,kind,error=""):
        report,images = self.record.take(kind,error)
        if kind=="mark":
            clip = self.frozen
            if self.video_mark is not None and self.capture:
                clip = self.capture.snapshot(self.video_mark)
            if not clip and self.replay.isChecked():
                report["video_error"] = "未取得可用的补帧视频"
            self.video_mark = self.frozen = None
            task = self.writer.submit(save_mark,self.store,report,images,clip)
        else:
            task = self.writer.submit(self.store.save,report,images)
        self.saves.append((task,kind,self.record.started))

    def tick(self):
        if self.record:
            self._buffer()
            mark = self.record.pending
            if mark and self.record.seconds()-mark["sec"] >= AFTER:
                # Give the encoder a short bounded time to flush the last GOP.
                if (self.video_mark is None or not self.capture or
                        self.capture.ring.through(self.video_mark+AFTER) or
                        time.monotonic() >= self.video_mark+AFTER+.65):
                    self._save("mark")
            self.mark_button.setEnabled(self.record.seen and not self.record.pending)
        while self.saves and self.saves[0][0].done():
            future,kind,started = self.saves.pop(0)
            notify = (kind=="mark" and self.record and self.record.started==started and
                      not self.record.pending)
            try:
                result = future.result()
            except (ValueError,OSError) as exc:
                self.message.setText(f"记录保存失败。{exc}")
                self.panel.note("诊断记录保存失败，请检查存储位置。",ERROR)
                if notify:
                    self.panel.hud.marked("保存失败")
            else:
                self.message.setText(result[0] if kind=="mark" else "已保存本次性能记录。")
                if notify:
                    self.panel.hud.marked(result[1])
                if self.records is not None and self.isVisible():
                    self.records.refresh()

    def finish(self,error=""):
        self._unregister()
        if self.record is not None:
            if self.record.pending:
                self._save("mark")
            if self.record.seen or error:
                self._save("error" if error else "session",error)
        self.record = None
        self.replay.setChecked(False)
        self.quality.setChecked(False)
        self.pictures.setChecked(False)
        self.mark_button.setText(f"标记问题   {KEYS}")

    def shutdown(self):
        self._unregister()
        self.replay.setChecked(False)
        self.close()
        self.writer.shutdown(wait=True)
        self.tick()
