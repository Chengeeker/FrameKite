"""The advanced dialog, reachable only after enabling it from About.

It groups the two options that touch the game process. Both stay off until the
user turns them on here, and the first enable asks for explicit confirmation
because modifying the game is against the official terms of service.
"""
from framekite.advanced import FPS_MAX, FPS_MIN
from framekite.ui.panel import box, button, dark_bar, label, paint_label
from framekite.ui.qt_style import SUB, Switch
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QMessageBox

CONFIRM = (
    "调整帧率上限会向原神进程写入内存并加载一个组件。\n\n"
    "《原神》用户协议不允许第三方程序修改游戏数据，使用后可能存在账号风险。\n"
    "游戏更新后组件也可能失效，需要等待适配。\n\n"
    "确认自己承担这些风险后再开启。"
)


class AdvancedDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self.panel = parent
        self.setWindowTitle("高级功能")
        self.setMinimumWidth(430)

        body = box(self, gap=12, margin=(24, 22, 24, 22))
        body.addWidget(label("高级功能", "brand"))
        body.addWidget(label(
            "这些选项会修改游戏进程，默认关闭。原神用户协议不允许第三方程序修改游戏数据，"
            "请确认自己了解风险。", "hint", True))
        body.addSpacing(4)

        self.fps_switch = Switch("高级帧率")
        self.fps_switch.setChecked(store.framecap)
        self.fps_switch.toggled.connect(self._fps_toggled)
        body.addWidget(self.fps_switch)

        row = box(horizontal=True, gap=10)
        row.addWidget(label("帧率上限"))
        self.limit = QLineEdit(str(store.fps_limit))
        self.limit.setFixedWidth(76)
        self.limit.setAlignment(Qt.AlignRight)
        self.limit.editingFinished.connect(self._limit_changed)
        row.addWidget(self.limit)
        row.addWidget(label(f"FPS（{FPS_MIN}～{FPS_MAX}）", "hint"))
        row.addStretch(1)
        body.addLayout(row)

        self.fps_note = label("", "hint", True)
        body.addWidget(self.fps_note)

        body.addSpacing(6)
        self.launch_switch = Switch("未运行游戏时直接启动原神")
        self.launch_switch.setChecked(store.direct_launch)
        self.launch_switch.toggled.connect(self._launch_toggled)
        body.addWidget(self.launch_switch)
        body.addWidget(label(
            "跳过米哈游启动器，直接打开游戏客户端。不会检查游戏更新，"
            "需要更新时请照常使用官方启动器。", "hint", True))

        body.addSpacing(8)
        self.status = label("", "hint", True)
        body.addWidget(self.status)
        body.addWidget(button("关闭", self.accept))
        dark_bar(self)
        self._refresh()

    def _refresh(self):
        enabled = self.store.activated
        self.fps_switch.setEnabled(enabled)
        self.limit.setEnabled(enabled and self.store.framecap)
        self.status.setText(self.store.warning or (
            "已启用。启动游戏后会自动应用。" if self.store.framecap else
            "默认关闭，不影响原有的补帧和缩放。"))
        paint_label(self.fps_note,
                    f"游戏内原生的 60 帧上限会被替换为 {self.store.fps_limit} FPS。"
                    "数值越高，显卡负载越大。" if self.store.framecap else
                    "开启后，由 FrameKite 启动的游戏会应用这个上限。",
                    SUB)

    def _fps_toggled(self, on):
        if not on:
            self.store.set_framecap(False)
            self._refresh()
            return
        answer = QMessageBox.warning(
            self, "确认启用高级帧率", CONFIRM,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            self.fps_switch.blockSignals(True)
            self.fps_switch.setChecked(False)
            self.fps_switch.blockSignals(False)
            return
        self.store.set_framecap(True)
        self._refresh()

    def _launch_toggled(self, on):
        self.store.set_direct_launch(bool(on))
        self._refresh()

    def _limit_changed(self):
        text = self.limit.text().strip()
        if not text.isdigit() or not FPS_MIN <= int(text) <= FPS_MAX:
            self.limit.setText(str(self.store.fps_limit))
            self.status.setText(f"请输入 {FPS_MIN} 到 {FPS_MAX} 之间的整数。")
            return
        self.store.set_framecap(self.store.framecap, int(text))
        self._refresh()
