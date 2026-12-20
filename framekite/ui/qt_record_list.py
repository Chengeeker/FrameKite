"""Embedded, local diagnostic history. Disk reads and decoding stay off the UI thread."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import os
import zipfile

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHeaderView, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from framekite.ui.qt_replay import ReplayPlayer
from framekite.diagnostics.live_metrics import marked_pacing
from framekite.game.profiles import SHORT_BUFFER, SMART_BUFFER, SCALERS, turn_only, PACING_NAMES
from framekite.game.profiles import lossless_mode, LS_SCALERS
from framekite.ui.qt_style import ACCENT, BACK, BUTTON, ERROR, SUB


_IO = ThreadPoolExecutor(max_workers=1, thread_name_prefix="records")
_TYPES = {"mark": "手动标记", "session": "会话记录", "error": "异常记录"}


def _size(count):
    return f"{count/1048576:.1f} MiB" if count >= 1048576 else f"{max(1, round(count/1024))} KiB"


def _rows(store, remove):
    # Delete the confirmed snapshot only. A new record can arrive during the prompt.
    for path in remove:
        try:
            store.delete(path)
        except FileNotFoundError:
            pass
    rows = []
    for path in store.list_records():
        try:
            report = store.read(path)
            info = path.stat()
        except FileNotFoundError:
            continue
        try:
            created = datetime.fromisoformat(report["created"]).astimezone()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            created = datetime.fromtimestamp(info.st_mtime)
        kind = _TYPES.get(str(report.get("type")), "诊断记录")
        seconds = report.get("duration")
        duration = f"{seconds:.1f} 秒" if isinstance(seconds, (int, float)) else "—"
        pictures = report.get("pictures")
        count = len(pictures) if isinstance(pictures, list) else 0
        media = f"{count} 张图" if count else "—"
        if isinstance(report.get("video"), dict):
            media = "视频+图" if count else "视频"
        rows.append((path, info.st_size, (created.strftime("%Y-%m-%d %H:%M:%S"), kind,
                                          duration, media, _size(info.st_size))))
    return rows


def _preview(store, path):
    before = path.lstat()
    report = store.read(path)
    settings = report.get("settings")
    events = report.get("events")
    summary = [f"{len(events)} 条事件"] if isinstance(events, list) else []
    source = report.get("source")
    if isinstance(source, dict) and all(isinstance(source.get(k), int) for k in ("width", "height")):
        summary.append(f"{source['width']} × {source['height']}")
    lsfg = isinstance(settings,dict) and lossless_mode(settings)
    if isinstance(settings, dict):
        if lsfg:
            summary.append("LSFG 4")
            if settings.get("scale_enabled") and type(settings.get("ls_scaler")) is int:
                summary.append(LS_SCALERS.get(settings["ls_scaler"],"画面缩放"))
        elif settings.get("scale_enabled") and type(settings.get("scale_mode")) is int:
            summary.append(SCALERS.get(settings["scale_mode"],"画面缩放"))
        if settings.get("adaptive"):
            summary.append("自适应倍数")
        elif isinstance(settings.get("multiplier"), int):
            summary.append(f"固定 {settings['multiplier']}×")
        if lsfg:
            summary.append(f"队列 {settings.get('ls_queue',1)}")
        elif settings.get("queue")==SHORT_BUFFER:
            summary.append("短缓冲")
        elif settings.get("queue")==SMART_BUFFER:
            code = settings.get("first_pacing")
            summary.append("智能稳帧 · "+PACING_NAMES[code] if type(code) is int and code in PACING_NAMES
                           else "智能稳帧")
        if not lsfg and turn_only(settings):
            summary.append("旧版仅鼠标降倍")
        if not lsfg and settings.get("msm_tri"):
            summary.append("网格运动估计")
    detail = str(report.get("error") or "")[:180]
    if not detail and isinstance(events, list):
        for event in reversed(events):
            if lsfg and isinstance(event,dict) and event.get("type")=="rates":
                base,output = event.get("base"),event.get("fps")
                if all(type(v) in (int,float) for v in (base,output)):
                    detail = f"最近提交    游戏 {base:.1f} FPS    ·    LSFG 4 {output:.1f} FPS"
                    break
            if isinstance(event, dict) and event.get("type") == "stats":
                base, output = event.get("input_fps"), event.get("output_fps")
                if all(isinstance(v, (int, float)) for v in (base, output)):
                    detail = f"最近采样    捕获 {base:.1f} FPS    ·    提交 {output:.1f} FPS"
                    break
    if isinstance(events,list):
        bursts = sum(isinstance(e,dict) and e.get("type")=="stabilizer" and e.get("active") is True for e in events)
        if bursts:
            detail += f"\n本段记录中，智能稳帧介入 {bursts} 次。"
        parts = [e["pair_timing"] for e in events if isinstance(e,dict)
                 and isinstance(e.get("pair_timing"),dict)]
        parts = [p for p in parts if all(type(p.get(k)) is int and 0<=p[k]<=8192
                 for k in ("timed","late","enqueue_shift","long_source")) and
                 max(p["long_source"],p["enqueue_shift"])<=p["late"]<=p["timed"]]
        late = sum(p["late"] for p in parts)
        if late:
            detail += (f"\n首张迟到 {late} / {sum(p['timed'] for p in parts)} 对"
                       f"    ·    入队偏晚为主 {sum(p['enqueue_shift'] for p in parts)} 对"
                       f"    ·    伴随源帧变慢 {sum(p['long_source'] for p in parts)} 对")
        rates = next((e for e in reversed(events) if isinstance(e,dict) and e.get("type")=="rates"
                      and isinstance(e.get("low"),(float,int)) and isinstance(e.get("base_low"),(float,int))),None)
        if rates:
            origin = str(rates.get("base_source","present"))
            caption = {"game":"游戏","capture":"窗口捕获"}.get(origin, "外置实帧")
            detail += f"\n1% Low    补帧后 {rates['low']:.1f} FPS    ·    {caption} {rates['base_low']:.1f} FPS"
            if origin == "game" and isinstance(rates.get("capture_low"), (float,int)):
                detail += f"    ·    捕获 {rates['capture_low']:.1f} FPS"
            if rates.get("game_error") == 5:
                detail += "\n系统未授予游戏提交采样权限，当前使用外置链路统计。"
        selected = report.get("last_target")
        if selected in ("source","worker"):
            detail += "\nNVIDIA 最近统计目标    " + ("外置引擎" if selected=="worker" else "源窗口")
    pacing = marked_pacing(report)
    if pacing:
        detail += (f"\n标记前后各 5 秒内，最慢 1% 共 {pacing['count']} 个间隔，平均 {pacing['mean_ms']:.2f} ms。"
                   f"\n其中 {pacing['first']} 次等待首张生成帧，{pacing['real_only']} 次是两张原始帧之间未提交生成帧。")
        if pacing.get("timed"):
            detail += (f"\n可追溯的 {pacing['timed']} 次首张等待中，入队相对上张实帧平均 "
                       f"{pacing['arrival_ms']:+.2f} ms，入队到提交平均 {pacing['after_ms']:.2f} ms。")
    pictures = report.get("pictures")
    if report.get("video_error"):
        detail += "\n" + str(report["video_error"])[:96] + "，性能采样已保留。"
    if isinstance(report.get("video"), dict) and report["video"].get("partial"):
        detail += "\n回放仅包含已采集的部分画面，标记位置可能在片段边缘。"
    samples = {}
    if isinstance(pictures, list) and pictures:
        with path.open("rb") as stream:
            now = os.fstat(stream.fileno())
            if not os.path.samestat(before, now) or before.st_mtime_ns != now.st_mtime_ns:
                raise ValueError("诊断包已更换，请刷新。")
            with zipfile.ZipFile(stream) as archive:
                # One bounded sample per kind. Never extract to a filesystem path.
                for picture in pictures[:2]:
                    if not isinstance(picture, dict):
                        continue
                    kind, name = picture.get("kind"), picture.get("file")
                    if kind not in ("real", "generated") or kind in samples or not isinstance(name, str):
                        continue
                    if not name.endswith(".jpg"):
                        continue
                    try:
                        member = archive.getinfo(name)
                    except KeyError:
                        continue
                    if member.compress_type != zipfile.ZIP_STORED or member.file_size > 16 * 1024**2:
                        continue
                    data = archive.read(member)
                    if not data.startswith(b"\xff\xd8"):
                        continue
                    image = QImage.fromData(data)
                    if not image.isNull():
                        samples[kind] = image.scaled(640, 400, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    metadata = report.get("video")
    video = store.video(path) if isinstance(metadata, dict) else None
    return "   ·   ".join(summary), detail, samples, metadata, video


def _button(title, action):
    item = QPushButton(title)
    item.setAutoDefault(False)
    item.setCursor(Qt.PointingHandCursor)
    item.clicked.connect(lambda checked=False: action())
    return item


class RecordList(QWidget):
    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.rows = []
        self.busy = self._again = False
        self.timer = QTimer(self, interval=32)
        self.timer.timeout.connect(self._finish)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.table = table = QTableWidget(0, 5)
        table.setAccessibleName("本地诊断记录")
        table.setHorizontalHeaderLabels(["记录时间", "类型", "记录时长", "画面", "大小"])
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(35)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for index, width in enumerate((103, 97, 77, 105), 1):
            table.setColumnWidth(index, width)
        table.setStyleSheet(f"""
            QTableWidget {{ background: {BACK}; border: 1px solid #434e50; border-radius: 7px;
                            selection-background-color: #255543; selection-color: {ACCENT}; }}
            QTableWidget::item {{ padding-left: 8px; }}
            QHeaderView::section {{ background: {BUTTON}; color: {SUB}; border: none; padding: 7px 8px; }}
        """)
        layout.addWidget(table, 1)
        foot = QHBoxLayout()
        layout.addLayout(foot)
        self.status = QLabel()
        self.status.setObjectName("hint")
        self.status.setTextFormat(Qt.PlainText)
        foot.addWidget(self.status, 1)
        self.refresh_button = _button("刷新", self.refresh)
        self.view_button = _button("查看", self._view)
        self.delete_button = _button("删除", lambda: self._remove(False))
        self.clear_button = _button("清空", lambda: self._remove(True))
        for button in (self.refresh_button, self.view_button, self.delete_button, self.clear_button):
            foot.addWidget(button)
        table.itemSelectionChanged.connect(self._controls)
        table.itemActivated.connect(lambda item: self._view())
        self.refresh()

    def sizeHint(self):
        return QSize(620, 300)

    def _controls(self):
        selected = not self.busy and bool(self.table.selectedItems())
        self.view_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)
        self.clear_button.setEnabled(bool(self.rows) and not self.busy)
        self.refresh_button.setEnabled(not self.busy)

    def refresh(self):
        if self.busy:
            self._again = True
        else:
            self._start(_rows, ())

    def _start(self, operation, target):
        self.busy = True
        self.operation = operation
        self.table.setEnabled(False)
        self._controls()
        self.status.setText("正在处理记录…")
        self.future = _IO.submit(operation, self.store, target)
        self.timer.start()

    def _finish(self):
        if not self.future.done():
            return
        self.timer.stop()
        self.busy = False
        self.table.setEnabled(True)
        try:
            result = self.future.result()
            if self.operation is _preview:
                if self.isVisible():
                    self._show_preview(*result)
            else:
                selected = self.table.currentRow()
                previous = self.rows[selected][0] if selected >= 0 else None
                self.rows = result
                self.table.setRowCount(len(result))
                for row, (path, _, values) in enumerate(result):
                    if path == previous:
                        selected = row
                    for col, value in enumerate(values):
                        self.table.setItem(row, col, QTableWidgetItem(value))
                if result:
                    self.table.selectRow(max(0, min(selected, len(result)-1)))
            total = sum(row[1] for row in self.rows)
            self.status.setText(f"{len(self.rows)} 条   ·   {_size(total)}" if total else "暂无诊断记录")
            self.status.setStyleSheet("")
            self.status.setToolTip("")
        except (OSError, ValueError, OverflowError, zipfile.BadZipFile) as exc:
            self.status.setText("操作失败，请刷新")
            self.status.setStyleSheet(f"color: {ERROR}")
            self.status.setToolTip(str(exc))
        self.future = None
        self._controls()
        if self._again:
            self._again = False
            self.refresh()

    def _ask(self, title, text):
        dialog = QMessageBox(QMessageBox.Question, title, text, parent=self)
        dialog.setTextFormat(Qt.PlainText)
        delete = dialog.addButton("永久删除", QMessageBox.DestructiveRole)
        cancel = dialog.addButton("取消", QMessageBox.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        accepted = dialog.clickedButton() == delete
        dialog.deleteLater()
        return accepted

    def _remove(self, clear):
        if self.busy or not self.rows or (not clear and self.table.currentRow() < 0):
            return
        if clear:
            targets = tuple(row[0] for row in self.rows)
            title, what = "清空记录", f"列表中的全部 {len(targets)} 条诊断记录"
        else:
            path, _, values = self.rows[self.table.currentRow()]
            targets = (path,)
            title, what = "删除记录", f"{values[0]} 的{values[1]}"
        # A save can request a refresh from inside the confirmation's event loop.
        self.busy = True
        confirmed = self._ask(title, f"永久删除{what}？\n记录中保存的视频和图片也会删除，操作无法撤销。")
        self.busy = False
        if confirmed:
            self._start(_rows, targets)
        elif self._again:
            self._again = False
            self.refresh()

    def _view(self):
        if not self.busy and self.table.currentRow() >= 0:
            path, _, self._values = self.rows[self.table.currentRow()]
            self._start(_preview, path)

    def _show_preview(self, summary, detail, samples, metadata, video):
        dialog = QDialog(self)
        dialog.setObjectName("recordPreview")
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle("诊断记录")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        stamp, kind, duration, media, size = self._values
        layout.addWidget(QLabel(f"{stamp}    ·    {kind}    ·    记录时长 {duration}"))
        details = QLabel("   ·   ".join(filter(None, (summary, media if media != "—" else "", size))))
        details.setObjectName("hint")
        layout.addWidget(details)
        if detail:
            text = QLabel()
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            text.setText(detail)
            layout.addWidget(text)
        if isinstance(metadata, dict):
            player = ReplayPlayer(metadata, video, dialog)
            dialog.finished.connect(player.shutdown)
            if samples:
                tabs = QTabWidget()
                tabs.addTab(player, "视频回放")
                tabs.addTab(self._pictures(samples), "单帧样本")
                tabs.currentChanged.connect(player.pause_when_hidden)
                layout.addWidget(tabs, 1)
            else:
                layout.addWidget(player, 1)
        elif samples:
            layout.addWidget(self._pictures(samples))
        else:
            layout.addWidget(QLabel("暂无可预览的画面"))
        layout.addWidget(_button("关闭", dialog.accept), 0, Qt.AlignRight)
        dialog.open()

    def _pictures(self, samples):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        if len(samples)==2:
            hint = QLabel("两张图在标记后先后采样，画面时刻不同。")
            hint.setObjectName("hint")
            layout.addWidget(hint)
        images = QHBoxLayout()
        layout.addLayout(images)
        for category, title in (("real", "原始帧示例"), ("generated", "生成帧示例")):
            if category in samples:
                column = QVBoxLayout()
                column.addWidget(QLabel(title))
                preview = QLabel()
                image = samples[category]
                width = 320 if len(samples) == 2 else 520
                preview.setPixmap(QPixmap.fromImage(image.scaled(width, 320, Qt.KeepAspectRatio,
                                                                 Qt.SmoothTransformation)))
                column.addWidget(preview)
                images.addLayout(column)
        return page
