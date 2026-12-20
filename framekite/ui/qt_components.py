"""Component preparation is explicit, never part of startup or capture."""
import os
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame, QLineEdit, QProgressBar,
                               QScrollArea, QSizePolicy, QWidget)

from framekite import LOCAL, PORTABLE
from framekite import components as setup, install_paths
from framekite.game.profiles import driver_mode, lossless_mode, magpie_mode
from framekite.ui.panel import box, button, dark_bar, label, paint_label
from framekite.ui.qt_style import ACCENT, SUB, WARM
from framekite.version import VERSION


def installed(key):
    # A fast presence hint, never a substitute for the engine's full preflight.
    directory = LOCAL / setup.COMPONENTS[key].directory
    required = {
        "video": ("portable/{app}/InterpolatIt.Timing.dll", "host/pwsh.exe" if PORTABLE
                  else "directml/" + setup.CORE_NAME),
        "game": ("Engine/nvngx.dll", "Engine/libraries/nvngx_dlssg.dll"),
        "scale": ("portable/Magpie.exe", setup.FILES["magpie"]["file"]),
        "replay": ("bin/ffmpeg.exe", "bin/ffprobe.exe"),
    }
    return all((directory / part).is_file() for part in required[key])


def required_for(panel, *, demo=False):
    if panel.video_mode:
        cfg = panel.video.config
        if not cfg.active:
            return None
        key = "video" if cfg.video_core else "scale" if cfg.magpie else "ls"
    else:
        cfg = panel.settings
        if not cfg["fg_enabled"] and not cfg["scale_enabled"]:
            return None
        if not demo and not install_paths.GAME.is_file():
            return "path"
        if driver_mode(cfg):
            return None
        key = "scale" if magpie_mode(cfg) else "ls" if lossless_mode(cfg) else "game"
    if key == "ls":
        return None if (install_paths.LOSSLESS_DIR / "LosslessScaling.exe").is_file() else key
    return None if installed(key) else key


def line(layout):
    item = QFrame()
    item.setObjectName("divider")
    item.setFixedHeight(1)
    layout.addWidget(item)


class Confirm(QDialog):
    def __init__(self, parent, key):
        super().__init__(parent)
        component = setup.COMPONENTS[key]
        self.setWindowTitle("准备" + component.title)
        self.setMinimumWidth(486)
        body = box(self, gap=12, margin=(23, 21, 23, 18))
        body.addWidget(label(component.title, "section"))
        body.addWidget(label(component.purpose, "hint", True))
        line(body)
        for name in component.files:
            info = setup.FILES[name]
            row = box(horizontal=True, gap=12)
            item = label(info["file"])
            item.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row.addWidget(item)
            row.addStretch(1)
            row.addWidget(label(f'{info["size"]/1e6:.1f} MB', "hint"))
            link = button("复制链接", kind="compare")
            link.setToolTip(info["url"])
            link.setAccessibleName("复制 " + info["file"] + " 下载链接")
            link.clicked.connect(lambda checked=False, url=info["url"], btn=link: self.copy_link(btn, url))
            row.addWidget(link)
            body.addLayout(row)
        if key == "video":
            note = "安装包仅用于提取视频文件，不运行安装程序。解压工具只在临时目录中运行。"
        elif key == "game":
            note = "请阅读 MFG Super Motion 和 NVIDIA 的使用条款，确认用途符合限制后再继续。"
        else:
            note = "完成校验后保存在本程序的 .local 文件夹，保留上游原包中的许可。"
        body.addWidget(label(note, "hint", True))
        links = box(horizontal=True, gap=4)
        links.addWidget(label("查看来源", "hint"))
        for title, url in component.terms:
            links.addWidget(button(title, lambda u=url: QDesktopServices.openUrl(QUrl(u)), "compare"))
        links.addStretch(1)
        body.addLayout(links)
        hosts = sorted({urlsplit(setup.FILES[name]["url"]).hostname for name in component.files})
        body.addWidget(label("下载来源  ·  " + "、".join(hosts) + "\n也可以选择存有上面全部原文件的文件夹。", "hint", True))
        bottom = box(horizontal=True, gap=8)
        bottom.addWidget(button("取消", self.reject, "flat"))
        bottom.addStretch(1)
        bottom.addWidget(button("选本地文件夹", lambda: self.done(2), "compact"))
        bottom.addWidget(button(f"下载 {component.size/1e6:.1f} MB", self.accept, "start"))
        body.addLayout(bottom)
        dark_bar(self)

    def copy_link(self, item, url):
        QApplication.clipboard().setText(url)
        item.setText("已复制")
        QTimer.singleShot(1700, item, lambda: item.setText("复制链接"))


class ComponentsDialog(QDialog):
    def __init__(self, panel, focus=None):
        super().__init__(panel)
        self.setWindowTitle("组件与路径 · FrameKite")
        self.resize(604, min(540, max(430, panel.screen().availableGeometry().height()-75)))
        self.setMinimumSize(508, 411)
        self.busy = False
        self.messages = SimpleQueue()
        self.cancel = Event()
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.update_progress)
        self.original = install_paths.load_paths()
        self.locations = [self.original[0], self.original[1] / "LosslessScaling.exe"]
        self.lines = []
        self.actions = {}
        self.focus_key = focus
        body = box(self, gap=10, margin=(23, 19, 23, 16))
        title = box(horizontal=True)
        title.addWidget(label("组件与路径", "brand"))
        title.addStretch(1)
        title.addWidget(label(("便携版" if PORTABLE else "源码版") + "  ·  " + VERSION, "engine"))
        body.addLayout(title)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content.setObjectName("scrollBody")
        area.setWidget(self.content)
        body.addWidget(area, 1)
        form = box(self.content, gap=10, margin=(0, 2, 9, 3))
        focus_path = focus in ("path", "ls")
        if focus_path:
            self.path_rows(form)
            line(form)
        form.addWidget(label("按需准备  ·  只选你要用的效果", "status"))
        keys = list(setup.COMPONENTS)
        if focus in keys:
            keys.remove(focus)
            keys.insert(0, focus)
        for key in keys:
            component = setup.COMPONENTS[key]
            row = box(horizontal=True, gap=12)
            info = box(gap=3)
            name = label(component.title, "status")
            if focus == key:
                paint_label(name, component.title + "  ·  当前方案", ACCENT)
            info.addWidget(name)
            info.addWidget(label(component.purpose, "hint", True))
            row.addLayout(info, 1)
            action = button("", lambda k=key: self.choose(k), "compact")
            action.setMinimumWidth(113)
            self.actions[key] = action
            row.addWidget(action)
            form.addLayout(row)
        if not focus_path:
            line(form)
            self.path_rows(form)
        form.addStretch(1)
        line(body)
        self.bar = QProgressBar()
        self.bar.setStyleSheet("QProgressBar{border:0;background:#384442;border-radius:3px}"
                               "QProgressBar::chunk{background:#72ebbf;border-radius:3px}")
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.bar.hide()
        body.addWidget(self.bar)
        self.status = label("", "hint", True)
        self.status.setMinimumHeight(32)
        body.addWidget(self.status)
        bottom = box(horizontal=True, gap=8)
        self.open_button = button("打开数据目录", self.open_local, "compare")
        bottom.addWidget(self.open_button)
        bottom.addStretch(1)
        self.save = button("保存路径并重开面板", self.save_paths, "compact")
        self.save.hide()
        bottom.addWidget(self.save)
        self.exit = button("完成", self.reject, "compact")
        bottom.addWidget(self.exit)
        body.addLayout(bottom)
        self.refresh()
        dark_bar(self)

    def path_rows(self, form):
        form.addWidget(label("安装位置  ·  选用时再设置", "status"))
        for index, title in enumerate(("原神", "小黄鸭")):
            row = box(horizontal=True, gap=8)
            name = label(title)
            name.setMinimumWidth(48)
            row.addWidget(name)
            text = QLineEdit()
            text.setReadOnly(True)
            text.setAccessibleName(title + "安装路径")
            text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            self.lines.append(text)
            row.addWidget(text, 1)
            row.addWidget(button("选择程序", lambda i=index: self.select_path(i), "compact"))
            form.addLayout(row)

    def refresh(self):
        for name, action in self.actions.items():
            component = setup.COMPONENTS[name]
            exists = (LOCAL / component.directory).exists()
            present = installed(name)
            manual = name == "video" and not PORTABLE and not exists
            action.setText("已找到" if present else "检查目录" if exists else "查看说明" if manual
                           else f"准备 · {component.size/1e6:.0f} MB")
            action.setEnabled(not present)
            action.setToolTip("使用前将校验组件版本与文件。" if present else component.purpose)
        for index, file in enumerate(self.locations):
            item = self.lines[index]
            item.setText(str(file) if file.is_file() else "请选择 " + file.name)
            item.setToolTip(str(file))
            item.setCursorPosition(0)
        dirty = (self.locations[0], self.locations[1].parent) != self.original
        self.save.setVisible(dirty)
        self.exit.setText("放弃修改" if dirty else "完成")
        if dirty:
            text = "保存后仅重开帧鸢，不会启动游戏或小黄鸭。"
        elif self.focus_key in ("path", "ls"):
            text = "请选择游戏程序 YuanShen.exe。" if self.focus_key == "path" else "请选择 Steam 已安装的 LosslessScaling.exe。"
        else:
            text = "仅在确认下载时联网。已有文件会保留，开始使用前会再次核对版本。"
        paint_label(self.status, text, SUB)

    def open_local(self):
        try:
            setup.check_path(LOCAL)
            LOCAL.mkdir(exist_ok=True)
            os.startfile(LOCAL)
        except (OSError, ValueError) as error:
            paint_label(self.status, str(error), WARM)

    def select_path(self, index):
        name = ("YuanShen.exe", "LosslessScaling.exe")[index]
        file = self.locations[index]
        selected, _ = QFileDialog.getOpenFileName(
            self, "选择 " + name, str(file.parent) if file.parent.is_dir() else "",
            f"{name} ({name})")
        if not selected:
            return
        path = Path(selected)
        if path.name.lower() != name.lower() or not path.is_file():
            paint_label(self.status, "请选择 " + name, WARM)
            return
        self.locations[index] = path
        self.refresh()

    def save_paths(self):
        if self.busy or not self.parent().flush():
            return
        try:
            install_paths.save_paths(*self.locations, self.original)
        except (OSError, ValueError) as error:
            paint_label(self.status, str(error), WARM)
            return
        self.accept()

    def choose(self, key):
        if self.busy:
            return
        if (LOCAL / setup.COMPONENTS[key].directory).exists():
            paint_label(self.status, "已有目录缺少所需文件。已保留原文件，请在数据目录中核对或移走旧目录后再试。", WARM)
            return
        if key == "video" and not PORTABLE:
            paint_label(self.status, "源码版请按 docs/SETUP.md 准备视频库。便携版已包含编译好的适配器。", WARM)
            return
        answer = Confirm(self, key).exec()
        if not answer:
            return
        offline = None
        if answer == 2:
            path = QFileDialog.getExistingDirectory(self, "选择含有全部原包的文件夹")
            if not path:
                return
            offline = Path(path)
        self.start(key, offline)

    def start(self, key, offline):
        if self.busy:
            return
        self.busy = True
        self.cancel.clear()
        self.content.setEnabled(False)
        self.open_button.setEnabled(False)
        self.save.setEnabled(False)
        self.exit.setText("取消准备")
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.show()
        paint_label(self.status, "正在准备…", SUB)
        self.timer.start()
        Thread(target=self.work, args=(key, offline), daemon=False, name="FrameKite components").start()

    def work(self, key, offline):
        def report(message, done, total):
            self.messages.put((message, done, total))
        try:
            setup.install(key, report, self.cancel.is_set, offline=offline)
        except setup.Cancelled:
            report("已取消准备，未启用新文件。", -1, 0)
        except Exception as error:
            report("准备失败  ·  " + str(error)[:200], -1, 0)
        else:
            report(setup.COMPONENTS[key].title + "已准备好。返回面板即可使用。", -1, 1)

    def update_progress(self):
        latest = None
        try:
            while True:
                latest = self.messages.get_nowait()
        except Empty:
            pass
        if latest is None:
            return
        message, done, total = latest
        if done < 0:
            self.timer.stop()
            self.busy = False
            self.content.setEnabled(True)
            self.open_button.setEnabled(True)
            self.save.setEnabled(True)
            self.exit.setEnabled(True)
            self.bar.hide()
            self.refresh()
            paint_label(self.status, message, ACCENT if total else WARM)
        elif not self.cancel.is_set():
            self.bar.setValue(done * 1000 // total)
            size = f"  ·  {done/1e6:.1f} / {total/1e6:.1f} MB" if done < total else ""
            paint_label(self.status, message + size, SUB)

    def reject(self):
        if self.busy:
            self.cancel.set()
            self.exit.setEnabled(False)
            paint_label(self.status, "正在取消，等待当前网络或解压操作结束…", WARM)
            return
        super().reject()

    def closeEvent(self, event):
        if self.busy:
            self.reject()
            event.ignore()
            return
        super().closeEvent(event)
