"""Window and event handling for the out-of-process DLSS-G controller."""
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from framekite import MANIFEST, PORTABLE, ROOT, SAMPLES
from framekite.version import BUILD, VERSION
from framekite.ui import QT

from PySide6.QtCore import Qt, QTimer, QSignalBlocker, Slot
from PySide6.QtGui import QShortcut, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QHBoxLayout, QVBoxLayout,
    QPushButton, QSizePolicy, QScrollArea, QFrame, QStackedWidget, QMenu, QDialog,
    QLineEdit, QFileDialog, QMessageBox, QButtonGroup)

from framekite.ui.qt_style import style_app, mark, Switch, Slider, TEXT, SUB, ACCENT, WARM, ERROR
from framekite.ui.qt_monitor import Monitor, Demo
from framekite.game import genshin_mfg as engine
from framekite.game.profiles import DEFAULTS, SHORT_BUFFER, SMART_BUFFER, ProfileStore, driver_mode, AUTO, DRIVER, EXTERNAL
from framekite.game.profiles import SCALERS, LANCZOS, FSR1, ANIME4K, TEXT_SMOOTH
from framekite.game.profiles import LOSSLESS, MAGPIE_SCALERS, EXTRA_DEFAULTS, magpie_mode, lossless_mode, alternative
from framekite.engines import lossless_session as ls
from framekite.game.profiles import PACING_NAMES, STEADY_PACING, RESPONSIVE_PACING
from framekite.game.session import Session
from framekite.game.game_launch import QHD
from framekite.diagnostics.live_metrics import LiveTools
from framekite.ui.qt_fps import FrameHud
from framekite.ui.qt_diagnostics import Diagnostics, MARK_ID
from framekite import windows_api as win

APP_NAME = "FrameKite 帧鸢"
TITLE = f"{APP_NAME} · 原神"
PRESETS = (120, 180, 240, 360)
# Entries that stay in the support menu. The advanced page is appended
# separately because it only appears after the About version taps.
SUPPORT_ITEMS = ("检查更新", "开放源代码许可", "隐私政策", "关于应用")


def box(owner=None, *, horizontal=False, gap=0, margin=(0, 0, 0, 0)):
    layout = (QHBoxLayout if horizontal else QVBoxLayout)(owner)
    layout.setContentsMargins(*margin)
    layout.setSpacing(gap)
    return layout


def label(text="", kind="", wrap=False):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(wrap)
    item.setObjectName(kind)
    return item


def button(text, action=None, kind=""):
    item = QPushButton(text)
    item.setCursor(Qt.PointingHandCursor)
    item.setObjectName(kind)
    item.setAutoDefault(False)
    if action:
        item.clicked.connect(lambda checked=False: action())
    return item


def paint_label(widget, text, color):
    if widget.text() != text:
        widget.setText(text)
    if widget.property("tint") != color:
        widget.setProperty("tint", color)
        widget.setStyleSheet(f"color:{color}")


def dark_bar(widget):
    # Qt handles DPI and the client area. Make the Win11 caption match.
    ct.windll.dwmapi.DwmSetWindowAttribute(ct.c_void_p(int(widget.winId())), 20,
                                           ct.byref(ct.c_int(1)), 4)


class Panel(QWidget):
    def __init__(self, store=None):
        super().__init__()
        self.store = store or ProfileStore()
        self.settings = self.store.current
        self.session = self.demo = self.stats = None
        self.closing = False
        self.restart = False
        self.history = []
        self.buffering = False
        self.trace_missing = False
        self.last_stats = 0.
        self.last_latency = 0.
        self.rates = self.instant = None
        self.last_rates = 0.
        self.source_size = ""
        self.generation_size = None
        self.hud = FrameHud()
        self.diagnostics = Diagnostics(self)
        self.events = queue.SimpleQueue()
        self.rate = round(self.screen().refreshRate())
        self.pending = None
        self.queued = None
        self.writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="profile")
        self.debounce = QTimer(self, singleShot=True, interval=240)
        self.debounce.timeout.connect(self._autosave)
        self.groups, self.switches, self.scales, self.values = {}, {}, {}, {}
        self.video_mode = False
        self._game_probe_started = False
        self.game_shortcuts = []
        self.setWindowTitle(TITLE)
        self.resize(946, min(620, self.screen().availableGeometry().height()-64))
        self.setMinimumSize(752, 515)
        layout = box(self, horizontal=True)
        layout.addWidget(self._sidebar(), 36)
        self.destinations = QStackedWidget()
        self.destinations.addWidget(self._settings_page())
        layout.addWidget(self.destinations,64)
        from framekite.ui.qt_video import VideoPane
        self.video = VideoPane(self, self.store.path.with_name("video.json"))
        self.destinations.addWidget(self.video.right)
        self.sidepages.addWidget(self.video.left)
        self._load()
        self._idle()
        for key, action in (("Ctrl+N", partial(self.input_dialog,"new")),
                            ("Ctrl+D", partial(self.input_dialog,"copy")),
                            ("F2", partial(self.input_dialog,"rename")),
                            ("Ctrl+Return",self.toggle)):
            if key=="Ctrl+Return":
                QShortcut(QKeySequence(key), self, activated=self._primary)
            else:
                self.game_shortcuts.append(QShortcut(QKeySequence(key), self, activated=action))
        self.poll = QTimer(self, interval=65)
        self.poll.timeout.connect(self._poll)
        self.poll.start()
        dark_bar(self)
        self.set_destination(self.video.store.mode=="video",persist=False)

    def _primary(self):
        if self.video_mode:
            self.video.toggle()
        else:
            self.toggle()

    def set_destination(self,video,persist=True):
        if self.closing or self.session or self.video.session:
            self._mode_buttons()
            return
        self.video_mode=bool(video)
        self.destinations.setCurrentIndex(int(self.video_mode))
        self.sidepages.setCurrentIndex(int(self.video_mode))
        self.setWindowTitle(f"{APP_NAME} · 浏览器视频" if self.video_mode else TITLE)
        self._mode_buttons()
        for shortcut in self.game_shortcuts:
            shortcut.setEnabled(not self.video_mode)
        self.video.selected(self.video_mode,persist)
        # Returning directly to the video workspace needs no game or driver profile probe.
        if not self.video_mode and not self._game_probe_started:
            self._game_probe_started=True
            threading.Thread(target=self._probe, daemon=True).start()

    def _mode_buttons(self):
        self.component_button.setEnabled(not (self.session or self.video.session))
        for i,item in enumerate(self.mode_items):
            current = bool(i)==self.video_mode
            item.setChecked(current)
            locked = bool(self.session or self.video.session)
            item.setEnabled(current or not locked)
            item.setToolTip("请先停止当前增强，再切换模式。" if locked and not current else "")

    def show_components(self, focus=None):
        if self.closing or self.session or self.video.session or QApplication.activeModalWidget():
            return
        from framekite.ui.qt_components import ComponentsDialog
        dialog = ComponentsDialog(self, focus)
        restart = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        if restart:
            self.restart = True
            self.close()
        elif PORTABLE and self.video_mode:
            self.video.idle()
        elif PORTABLE:
            self._features()
            threading.Thread(target=self._probe, daemon=True).start()

    def missing_component(self, demo=False):
        if not PORTABLE:
            return None
        from framekite.ui.qt_components import required_for
        return required_for(self, demo=demo)

    def _probe(self):
        try:
            inspect = engine.check_device if alternative(self.settings) else engine.preflight
            self.events.put({"type": "probe", "gpu": inspect()})
        except Exception as exc:
            self.events.put({"type": "probe", "error": str(exc)})

    def _switch(self, key, title):
        item = Switch(title)
        item.clicked.connect(lambda on: self.change(key, int(on)))
        self.switches[key] = item
        return item

    def _group(self, key, options, action=None, tabs=False):
        group = QButtonGroup(self)
        row = box(horizontal=True, gap=5 if tabs else 7)
        kind = "nav" if key=="tabs" else "tab" if tabs else "segment"
        for value, text in options:
            item = button(text, kind=kind)
            item.setCheckable(True)
            if not tabs:
                item.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            group.addButton(item, value)
            row.addWidget(item, 0 if tabs else 1)
        group.idClicked.connect(action or partial(self.change, key))
        self.groups[key] = group
        return row

    def _sidebar(self):
        left = QWidget()
        left.setObjectName("left")
        left.setMinimumWidth(273)
        left.setMaximumWidth(420)
        nav = box(left, margin=(0,17,0,8))
        head = box(horizontal=True, gap=6, margin=(20,0,20,0))
        icon = label()
        image = mark(80)
        image.setDevicePixelRatio(2)
        icon.setPixmap(image)
        head.addWidget(icon)
        self.mode_items=[]
        self.destination_group=QButtonGroup(self)
        for i,title in enumerate(("原神","视频增强")):
            mode=button(title,partial(self.set_destination,bool(i)),"mode")
            mode.setCheckable(True)
            mode.setAccessibleName(f"切换到{title}")
            self.destination_group.addButton(mode,i)
            self.mode_items.append(mode)
            head.addWidget(mode,1)
        nav.addLayout(head)
        self.sidepages=QStackedWidget()
        nav.addWidget(self.sidepages,1)
        tools = box(horizontal=True, gap=6, margin=(17,1,27,0))
        self.component_button = button("组件与路径", self.show_components, "compare")
        tools.addWidget(self.component_button)
        tools.addStretch(1)
        self.support = button("关于与支持", kind="compare")
        self.support.setToolTip(f"{APP_NAME} {VERSION}（{BUILD}）")
        menu = QMenu(self.support)
        for title in SUPPORT_ITEMS:
            menu.addAction(title, partial(self.show_support, title))
        self.support_menu = menu
        # The advanced page is a stable entry once unlocked: rebuilding on each
        # open means the item appears immediately after the version taps, with
        # no need to restart the panel.
        self.advanced_action = menu.addAction("高级功能", self.open_advanced)
        self.advanced_action.setVisible(False)
        menu.aboutToShow.connect(self._sync_support_menu)
        self.support.setMenu(menu)
        tools.addWidget(self.support)
        nav.addLayout(tools)
        game=QWidget()
        self.sidepages.addWidget(game)
        layout=box(game)
        self.device = label("正在检查显卡…", "hint")
        self.device.setContentsMargins(27,10,27,0)
        self.device.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.device)
        self.monitor = Monitor()
        layout.addWidget(self.monitor,1)
        self.no_fps = QWidget()
        solo = box(self.no_fps, gap=10, margin=(27,0,27,0))
        solo.addStretch(1)
        self.solo_title = label("帧生成已关闭", "hint")
        solo.addWidget(self.solo_title)
        self.solo_mode = label("", "solo")
        solo.addWidget(self.solo_mode)
        self.solo_hint = label("", "hint", True)
        solo.addWidget(self.solo_hint)
        solo.addStretch(1)
        layout.addWidget(self.no_fps,1)
        foot = box(gap=9, margin=(27,6,27,0))
        self.timing = label("", "hint")
        self.timing.setToolTip("从捕获的原始帧时间戳到显示刷新的估计耗时，不含鼠标、游戏逻辑和渲染延迟。")
        self.timing.setVisible(False)
        foot.addWidget(self.timing)
        self.state = label("", "status")
        self.detail = label("", "hint", True)
        self.detail.setMinimumHeight(38)
        self.detail.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.action = button("开始帧生成", self.toggle, "start")
        self.launch = button("", self._launch_window)
        foot.addWidget(self.state)
        foot.addWidget(self.detail)
        foot.addWidget(self.action)
        foot.addWidget(self.launch)
        self.hotkey = label("", "hint")
        self.hotkey.setAlignment(Qt.AlignCenter)
        foot.addWidget(self.hotkey)
        layout.addLayout(foot)
        # A direct-launch shortcut is an ordinary convenience, not an advanced
        # tweak: it is always visible and needs no unlock.
        quick = box(margin=(27,4,27,0))
        self.direct_launch_switch = Switch("没有启动器时直接启动原神")
        self.direct_launch_switch.setToolTip(
            "跳过米哈游启动器，直接打开已填写的游戏客户端。不会检查更新。")
        self.direct_launch_switch.toggled.connect(self._direct_launch_toggled)
        quick.addWidget(self.direct_launch_switch)
        layout.addLayout(quick)
        return left

    def show_support(self, title):
        if self.closing or QApplication.activeModalWidget():
            return
        from framekite.ui.qt_app_info import About, Reader, UpdateDialog
        if title == "检查更新":
            dialog = UpdateDialog(self)
        elif title == "关于应用":
            dialog = About(self)
        else:
            dialog = Reader(self, title)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def open_advanced(self):
        """Open the advanced page after the About dialog unlocked it."""
        from framekite.advanced import Advanced
        from framekite.ui.qt_advanced import AdvancedDialog
        dialog = AdvancedDialog(self, Advanced())
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def _advanced(self):
        """Read the advanced settings, falling back to locked defaults."""
        from framekite.advanced import Advanced
        return Advanced()

    def _direct_launch_toggled(self, on):
        try:
            self._advanced().set_direct_launch(bool(on))
        except OSError as exc:
            self.note(f"直接启动设置未保存：{exc}", WARM)

    def _sync_direct_launch(self):
        """Reflect the saved direct-launch choice without re-saving it."""
        if not hasattr(self, "direct_launch_switch"):
            return
        with QSignalBlocker(self.direct_launch_switch):
            self.direct_launch_switch.setChecked(self._advanced().direct_launch)

    def _sync_support_menu(self):
        """Show the advanced entry only once the About taps have unlocked it."""
        if self.advanced_action is not None:
            self.advanced_action.setVisible(self._advanced().activated)

    def _settings_page(self):
        panel = QWidget()
        panel.setObjectName("right")
        layout = box(panel, margin=(0,16,0,12))
        top = box(horizontal=True, gap=8, margin=(26,0,26,0))
        self.selector = button("")
        self.selector.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.selector.setMinimumWidth(120)
        self.selector.setMenu(QMenu(self.selector))
        self.selector.menu().aboutToShow.connect(self._profile_menu)
        top.addWidget(self.selector,1)
        self.new = button("＋ 新建", partial(self.input_dialog,"new"), "flat")
        top.addWidget(self.new)
        self.manage = button("管理配置  ▼")
        self.manage.setMenu(QMenu(self.manage))
        self.manage.menu().aboutToShow.connect(self._manage_menu)
        top.addWidget(self.manage)
        layout.addLayout(top)
        layout.addSpacing(9)
        self.pages = QStackedWidget()
        tabs = self._group("tabs", [(0,"图形设置"),(1,"画面调节"),(2,"延迟与帧节奏"),(3,"帧率显示")],
                           self.pages.setCurrentIndex, True)
        tabs.setContentsMargins(26,0,26,0)
        tabs.addStretch(1)
        self.groups["tabs"].button(0).setChecked(True)
        layout.addLayout(tabs)
        layout.addWidget(self.pages,1)
        self._graphics()
        self._picture()
        self._pace()
        self._display()
        bottom = box(horizontal=True, gap=14, margin=(26,10,26,0))
        self.saved = label("", "hint", True)
        bottom.addWidget(self.saved,1)
        self.diag_button = button("诊断记录",self._diagnostics)
        bottom.addWidget(self.diag_button)
        self.test = button("无声测试  ▼")
        menu = QMenu(self.test)
        menu.addAction("变速测试   60 → 30 → 60 FPS", partial(self.toggle,0))
        menu.addSeparator()
        for n in (60,45,30,24):
            menu.addAction(f"模拟 {n} FPS 输入", partial(self.toggle,n))
        self.test.setMenu(menu)
        bottom.addWidget(self.test)
        layout.addLayout(bottom)
        return panel

    def _page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget()
        page.setObjectName("scrollBody")
        content = box(page, margin=(26,20,26,6))
        scroll.setWidget(page)
        self.pages.addWidget(scroll)
        return content

    def _graphics(self):
        body = self._page()
        body.setContentsMargins(26,14,26,3)
        row = box(horizontal=True, gap=10)
        heading = label("画面缩放","section")
        heading.ensurePolished()
        row.addWidget(heading)
        self.scaler = button("")
        self.scaler.setMenu(QMenu(self.scaler))
        self.scaler.menu().aboutToShow.connect(self._scaler_menu)
        row.addWidget(self.scaler)
        row.addStretch(1)
        row.addWidget(self._switch("scale_enabled","开启缩放"))
        body.addLayout(row)
        body.addSpacing(6)
        self.scale_hint = label("", "hint", True)
        body.addWidget(self.scale_hint)
        body.addSpacing(14)
        row = box(horizontal=True, gap=10)
        title = label("帧生成","section")
        title.setMinimumWidth(heading.sizeHint().width())
        row.addWidget(title)
        self.backend = button("")
        self.backend.setMenu(QMenu(self.backend))
        self.backend.menu().aboutToShow.connect(self._backend_menu)
        row.addWidget(self.backend)
        row.addStretch(1)
        row.addWidget(self._switch("fg_enabled","开启帧生成"))
        body.addLayout(row)
        body.addSpacing(8)
        self.backend_hint = label("", "hint", True)
        body.addWidget(self.backend_hint)
        body.addSpacing(12)
        self.fg_controls = QWidget()
        fg = box(self.fg_controls)
        mode = self._group("adaptive", [(0,"固定倍数"),(1,"自适应")], tabs=True)
        mode.addStretch(1)
        self.explain = label("", "hint")
        mode.addWidget(self.explain)
        fg.addLayout(mode)
        fg.addSpacing(8)
        self.modes = QStackedWidget()
        self.modes.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for adaptive in (False,True):
            page = QWidget()
            controls = box(page, gap=9)
            if adaptive:
                options = [(n,str(n)) for n in PRESETS]+[(0,"自定义")]
                controls.addLayout(self._group("goals", options, self._target))
                controls.addWidget(self._switch("match_refresh","跟随显示器刷新率"))
            else:
                controls.addLayout(self._group("multiplier", [(i,f"{i}×") for i in range(2,7)]))
                controls.addWidget(self._switch("screen_limit","按显示器刷新率限帧"))
            self.modes.addWidget(page)
        fg.addWidget(self.modes)
        self.limit_text = label("", "hint", True)
        fg.addWidget(self.limit_text)
        body.addWidget(self.fg_controls)
        self.solo_preview = QWidget()
        preview = box(self.solo_preview, gap=8)
        heading = box(horizontal=True,gap=8)
        heading.addWidget(label("1080p → 1440p  ·  实测局部","hint"),1)
        self.solo_compare = button("对比缩放效果",self._compare_scalers,"compare")
        heading.addWidget(self.solo_compare)
        preview.addLayout(heading)
        self.solo_sample = label()
        self.solo_sample.setAlignment(Qt.AlignCenter)
        self.solo_sample.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        preview.addWidget(self.solo_sample)
        self.solo_description = label("","hint",True)
        preview.addWidget(self.solo_description)
        body.addWidget(self.solo_preview)
        body.addStretch(1)

    def _picture(self):
        self.tuning_reset = {}

        def slider_row(layout, key, title, minimum):
            row = box(horizontal=True,gap=8)
            name = label(title)
            row.addWidget(name,1)
            reset = button("还原",partial(self._restore_tuning,key),"tune")
            policy = reset.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            reset.setSizePolicy(policy)
            self.tuning_reset[key] = reset
            row.addWidget(reset)
            self.values[key] = label("","value")
            row.addWidget(self.values[key])
            layout.addLayout(row)
            slider = Slider(minimum,title)
            slider.valueChanged.connect(partial(self.change,key))
            slider.sliderReleased.connect(self.debounce.start)
            self.scales[key] = slider
            layout.addWidget(slider)
            return name

        page = self._page()
        page.setContentsMargins(26,10,26,8)
        heading = box(horizontal=True,gap=8)
        self.picture_title = label("窗口画面","section")
        heading.addWidget(self.picture_title,1)
        self.compare_button = button("效果对比",self._compare_scalers,"compare")
        self.compare_button.setToolTip("对比实测的文字和图标样张，无需启动游戏。")
        heading.addWidget(self.compare_button)
        self.builtin_scalers = button("内置库",self.open_scaler_library,"compare")
        self.builtin_scalers.setToolTip("浏览已内置在 FrameKite 中的 MagpieFX 空间缩放着色器（免下载）。")
        heading.addWidget(self.builtin_scalers)
        self.picture_scaler = button("",kind="compact")
        self.picture_scaler.setMenu(QMenu(self.picture_scaler))
        self.picture_scaler.menu().aboutToShow.connect(partial(self._scaler_menu,self.picture_scaler))
        heading.addWidget(self.picture_scaler)
        page.addLayout(heading)
        page.addSpacing(6)
        self.sharpening = QWidget()
        self.sharpness_name = slider_row(box(self.sharpening),"sharpness","画面锐化",0)
        page.addWidget(self.sharpening)
        self.scale_tuning_hint = label("","hint",True)
        page.addWidget(self.scale_tuning_hint)
        page.addSpacing(15)
        self.picture_fg = QWidget()
        page.addWidget(self.picture_fg)
        self.scale_only_help = label("仅缩放时不会补帧。若文字仍然模糊，可关闭缩放，在游戏里选择屏幕原生分辨率。","hint",True)
        page.addWidget(self.scale_only_help)
        self.ls_picture = QWidget()
        page.addWidget(self.ls_picture)
        controls = box(self.ls_picture,gap=5)
        self.ls_sharp = QWidget()
        slider_row(box(self.ls_sharp),"ls_sharpness","小黄鸭锐化",0)
        self.scales["ls_sharpness"].setMaximum(10)
        controls.addWidget(self.ls_sharp)
        self.ls_fg = QWidget()
        ls_block = box(self.ls_fg,gap=6)
        slider_row(ls_block,"ls_flow","LSFG 4 运动估计分辨率",25)
        ls_block.addWidget(label("默认 100%。显卡负载高时可调低，快速运动中的边缘可能变糊。","hint",True))
        ls_block.addSpacing(6)
        ls_block.addWidget(label("捕获队列"))
        ls_block.addLayout(self._group("ls_queue",[(0,"0 · 低延迟"),(1,"1 · 默认"),(2,"2 · 缓冲")]))
        ls_block.addWidget(label("队列越短，等待越少。画面节奏不稳时先试 1。小黄鸭独立调度，不使用 DLSS-G 画面保护。","hint",True))
        controls.addWidget(self.ls_fg)
        controls.addStretch(1)
        page.addStretch(1)
        layout = box(self.picture_fg)
        layout.addWidget(label("补帧画质","section"))
        layout.addSpacing(7)
        slider_row(layout,"flow","补帧计算精度",10)
        self.flow_hint = label("","hint",True)
        layout.addWidget(self.flow_hint)
        layout.addSpacing(6)
        layout.addWidget(self._switch("hud_ai","保护文字和图标"))
        layout.addWidget(label("减少补帧时的界面重影。若角色动作断续，可尝试关闭。","hint",True))
        layout.addSpacing(6)
        layout.addWidget(self._switch("guard","大幅运动保护"))
        self.guard_hint = label("","hint",True)
        layout.addWidget(self.guard_hint)
        layout.addSpacing(10)
        self.more_picture = button("",kind="detail")
        self.more_picture.setCheckable(True)
        self.more_picture.toggled.connect(self._advanced_picture)
        layout.addWidget(self.more_picture)
        self.picture_advanced = QWidget()
        layout.addWidget(self.picture_advanced)
        advanced = box(self.picture_advanced,margin=(0,4,0,0))
        advanced.addWidget(self._switch("still","保持静止区域清晰"))
        advanced.addWidget(label("尽量保留不动的像素，减少静止背景闪烁。","hint",True))
        advanced.addSpacing(6)
        advanced.addWidget(self._switch("msm_tri","网格运动估计（实验）"))
        advanced.addWidget(label("局部动作不连贯时可试用。可能增加显卡负载或边缘变形。","hint",True))

    def _advanced_picture(self, clicked=False):
        opened = self.more_picture.isChecked()
        self.picture_advanced.setVisible(opened)
        still = "开" if self.settings["still"] else "关"
        mesh = "开" if self.settings["msm_tri"] else "关"
        self.more_picture.setText("收起更多选项   ▲" if opened else
                                  f"更多选项    静止保护 {still}  ·  网格估计 {mesh}   ▼")
        self.more_picture.setAccessibleName("收起补帧高级选项" if opened else "展开补帧高级选项")
        if clicked and opened and self.more_picture.isVisible():
            area = self.pages.widget(1)
            QTimer.singleShot(0,lambda: area.ensureWidgetVisible(self.picture_advanced,0,8))

    def _pace(self):
        layout = self._page()
        layout.addWidget(label("帧队列"))
        layout.addSpacing(9)
        layout.addLayout(self._group("queue", [(0,"低延迟"),(SMART_BUFFER,"智能稳帧"),
                                                (SHORT_BUFFER,"短缓冲"),(1,"平衡"),(2,"更流畅")]))
        self.pacing_choices = QWidget()
        controls = box(self.pacing_choices,horizontal=True,gap=12,margin=(0,10,0,0))
        controls.addWidget(label("首帧策略"))
        controls.addLayout(self._group("first_pacing",PACING_NAMES.items(),tabs=True),1)
        self.groups["first_pacing"].button(RESPONSIVE_PACING).setToolTip(
            "实验选项，缩短高帧率输入时的额外等待，1% Low 可能降低。")
        self.groups["first_pacing"].button(STEADY_PACING).setToolTip(
            "固定 3–6× 且不限刷新率时，按首张补帧的交接时间调节缓冲。开启大幅运动保护后，可复查平稳画面的跳帧。")
        layout.addWidget(self.pacing_choices)
        layout.addSpacing(7)
        self.queue_hint = label("", "hint",True)
        layout.addWidget(self.queue_hint)
        layout.addSpacing(10)
        layout.addWidget(self._switch("low_latency","低延迟模式"))
        layout.addWidget(label("优先减少等待时间。切换时画面可能短暂停顿。","hint",True))
        layout.addSpacing(9)
        layout.addWidget(self._switch("fixed_beat","均匀帧节奏"))
        self.beat_hint = label("", "hint", True)
        layout.addWidget(self.beat_hint)
        layout.addStretch(1)

    def _display(self):
        layout = self._page()
        layout.setContentsMargins(26,12,26,6)
        layout.setSpacing(4)
        self.display_fg = QWidget()
        local = box(self.display_fg,gap=6)
        local.addWidget(self._switch("counter", "显示本程序的帧率浮窗"))
        local.addLayout(self._group("counter_pos", list(enumerate(["左上","右上","左下","右下"]))))
        local.addWidget(label("上排含补帧，下排优先显示游戏提交，取不到时标为「捕获」或「实帧」。"
                              "FPS 统计近 0.4 秒的提交，1% Low 反映近 30 秒最慢的 1% 帧间隔。","hint",True))
        self.clock_info = label("","hint",True)
        self.clock_info.hide()
        local.addWidget(self.clock_info)
        layout.addWidget(self.display_fg)
        layout.addSpacing(10)
        row = box(horizontal=True, gap=8)
        row.addWidget(label("NVIDIA 统计浮窗","section"),1)
        self.check_target = button("检查统计目标", self._check_target, "compact")
        self.check_target.setToolTip("仅读取 NVIDIA Overlay 本地日志中最近一次选择的进程。不会改变 NVIDIA 设置。")
        row.addWidget(self.check_target)
        layout.addLayout(row)
        self.desktop_info = label("", "hint", True)
        layout.addWidget(self.desktop_info)
        self.selection = label("", "hint", True)
        layout.addWidget(self.selection)
        layout.addSpacing(5)
        layout.addWidget(self._switch("nv_overlay","允许 NVIDIA 组件加载到外置引擎"))
        self.overlay_info = label("", "hint", True)
        layout.addWidget(self.overlay_info)
        self.overlay_help = label("桌面浮窗仍不显示时可试开。切换会重启外置引擎，NVIDIA 可能仍统计原神。","hint",True)
        layout.addWidget(self.overlay_help)
        layout.addStretch(1)

    def _check_target(self):
        ids = self.overlay_ids
        if not ids:
            return
        self.check_target.setEnabled(False)
        self.selection.setText("正在检查 NVIDIA 最近选择的统计目标…")
        def inspect():
            result = engine.overlay_target(*ids)
            self.events.put({"type":"selection", "ids":ids, "result":result})
        threading.Thread(target=inspect, daemon=True).start()

    def _show_overlay(self, loaded):
        state = {True:"启动时已加载 NVIDIA 组件", False:"启动时未加载 NVIDIA 组件",
                 None:"启动时加载状态未知"}[loaded]
        self.overlay_info.setText(f"外置引擎 PID  {self.overlay_ids[1]}   ·   {state}")
        self.overlay_info.show()

    def _select(self, key, value):
        group = self.groups[key]
        if value is None:
            group.setExclusive(False)
            if group.checkedButton():
                group.checkedButton().setChecked(False)
            group.setExclusive(True)
        else:
            group.button(value).setChecked(True)

    def _load(self):
        if self.settings["flow"] != self.store.current["flow"]:
            self.generation_size = None
        self.settings = self.store.current
        for key in ("queue","first_pacing","multiplier","adaptive","counter_pos"):
            self._select(key,self.settings[key])
        self._select("ls_queue",self.settings.get("ls_queue",EXTRA_DEFAULTS["ls_queue"]))
        for key, switch in self.switches.items():
            switch.setChecked(bool(self.settings[key]))
        for key, slider in self.scales.items():
            with QSignalBlocker(slider):
                slider.setValue(self.settings.get(key,EXTRA_DEFAULTS.get(key)))
            self._slider_text(key)
        self._caption()
        self._mode()
        self._sync_direct_launch()
        self._features()
        self._reset_guard()
        self.note(self.store.warning or "更改将自动保存", ERROR if self.store.warning else SUB)

    def _caption(self):
        text = self.selector.fontMetrics().elidedText(self.store.active, Qt.ElideRight,
                                                      max(70,self.selector.width()-60))
        caption = text.replace("&","&&")+"    ▼"
        if self.selector.text() != caption:
            self.selector.setText(caption)
        if self.selector.toolTip() != self.store.active:
            self.selector.setToolTip(self.store.active)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.video_mode and hasattr(self,"video"):
            self.video.render_example()
        if event.oldSize().width() != event.size().width():
            self._caption()
            if hasattr(self,"solo_preview") and self.settings["scale_enabled"] and not self.settings["fg_enabled"]:
                self._solo_sample()
        if hasattr(self,"backend_hint"):
            self._backend_controls()

    def _restore_tuning(self, key):
        if key == "sharpness":
            # The legacy zero means the 30% default in Anime4K only.
            self.change(key,0)
            self._scale_controls()
        else:
            self.scales[key].setValue(DEFAULTS.get(key,EXTRA_DEFAULTS.get(key)))

    def _slider_text(self, key):
        n = self.settings.get(key,EXTRA_DEFAULTS.get(key))
        value = f"{n}%" if n else "关闭"
        if key=="ls_sharpness":
            value = f"{n} / 10"
        if key=="flow":
            value = f"{n}% · 全尺寸" if n >= 95 else f"{n}%"
            if self.generation_size:
                w,h = self.generation_size
                value = f"{n}% · {w} × {h}"
            self.flow_hint.setText("只影响补出的帧。调低可减轻显卡负担，移动时细节可能变糊。")
            self.scales[key].setToolTip("95% 及以上按输入尺寸计算。低档通常至少保留 504 行。连接后显示引擎最近报告的尺寸。")
        anime = key=="sharpness" and self.settings["scale_enabled"] and self.settings["scale_mode"]==ANIME4K
        if anime and not n:
            value = "自动 30%"
        reset = self.tuning_reset[key]
        reset.setVisible(n!=DEFAULTS.get(key,EXTRA_DEFAULTS.get(key)))
        target = "将补帧计算精度还原为 100%" if key=="flow" else "还原为默认线条强度 30%" if anime else "关闭画面锐化"
        if key=="ls_sharpness":
            target = "将小黄鸭锐化还原为 1"
        elif key=="ls_flow":
            target = "将运动估计分辨率还原为 100%"
        reset.setToolTip(target)
        reset.setAccessibleName(target)
        self.values[key].setText(value)
        self.scales[key].setAccessibleDescription(value)

    def _queue_hint(self):
        mode = self.settings["queue"]
        if mode == SMART_BUFFER:
            motion = engine.TurnGuard.eligible(self.settings)
            if self.trace_missing:
                text = "逐帧数据不可用，智能稳帧暂时使用低延迟。"
            elif self.settings["first_pacing"]==RESPONSIVE_PACING:
                text = ("正在调节首帧等待。响应优先可能降低 1% Low。" if self.buffering else
                        "实验选项。高帧率下缩短缓冲时间，可能降低 1% Low。")
            elif self.settings["first_pacing"]==STEADY_PACING:
                text = ("正在按首张补帧的交接时间调节缓冲。" if self.buffering else
                        "优先低延迟。首张补帧频繁接近或超过时限时调整缓冲。")
                if motion:
                    text += "检测到快速移动时释放缓冲。" if self.buffering else "快速移动结束 1.5 秒后再判断。"
            elif self.buffering:
                text = "短缓冲已启用。首张生成帧反复迟到，输入节奏稳定后自动恢复低延迟。"
            else:
                text = "优先低延迟。首张生成帧反复迟到时临时启用短缓冲。"
                if motion:
                    text += "检测到快速移动时释放缓冲。"
        elif mode == SHORT_BUFFER:
            text = "短缓冲为迟到的生成帧预留约 6 毫秒，实际显示延迟可能增加更多。"
        else:
            text = "低延迟优先响应。帧间隔忽长忽短时可试智能稳帧。"
        self.queue_hint.setText(text)

    def _scaler_selection(self):
        s = self.settings
        if magpie_mode(s):
            return "mp_mode",s["mp_mode"],MAGPIE_SCALERS[s["mp_mode"]]
        if lossless_mode(s) and s["scale_enabled"]:
            return "ls_scaler",s.get("ls_scaler",0),ls.SCALERS.get(s.get("ls_scaler"),"小黄鸭")
        return "scale_mode",s["scale_mode"],SCALERS[s["scale_mode"]]

    def _solo_sample(self):
        s = self.settings
        self.solo_preview.hide()
        if s["fg_enabled"] or not s["scale_enabled"]:
            return
        selected = self._scaler_selection()[:2]
        for key,mode,caption,_,hint,filename,_ in self._scaler_choices():
            if (key,mode)!=selected or filename is None:
                continue
            image = QPixmap(str(SAMPLES/f"{filename}.png"))
            if image.isNull():
                return
            # Never resample a quality comparison. Crop the right margin at narrow widths.
            ratio = self.devicePixelRatioF()
            width = max(1,round((self.pages.width()-66)*ratio))
            if width<image.width():
                image = image.copy(0,0,width,image.height())
            image.setDevicePixelRatio(ratio)
            self.solo_sample.setPixmap(image)
            self.solo_sample.setAccessibleName(caption+" 实测文字与图标")
            self.solo_description.setText(caption+"  ·  "+hint)
            self.solo_compare.setEnabled(self.scaler.isEnabled())
            self.solo_preview.show()
            break

    def _scaler_choices(self):
        s = self.settings
        if not (s["fg_enabled"] and lossless_mode(s)):
            for value,hint,strength in (
                    (LANCZOS,"场景和文字均衡","均衡 · 锐化 0%"),
                    (TEXT_SMOOTH,"文字柔和，远景略软","柔和 · 不锐化"),
                    (ANIME4K,"强化线稿，纹理可能变平","线条强度 30%"),
                    (FSR1,"旧版，小字易有锯齿","旧版 · 锐化 0%")):
                yield ("scale_mode",value,SCALERS[value],hint,strength,f"sample-{value}",True)
            for value,hint,strength in (
                    (1,"小字、图标更平滑","神经网络 · 细字"),
                    (2,"突出细节，也会放大噪点","神经网络 · 轮廓"),
                    (3,"开销低，边缘略锐","NVIDIA · 锐化 10%"),
                    (4,"实验性 · 从捕获帧重建细节","时序 · DLSS SR"),
                    (5,"实验性 · 从连续帧重建细节","时序 · FSR 4"),
                    (6,"实验性 · 从连续帧重建","时序 · FSR 3"),
                    (7,"实验性 · 轻量时序重建","时序 · FSR 2"),
                    (8,"实验性 · 从捕获帧重建细节","时序 · XeSS SR")):
                sample = f"magpie-{value}" if value<=3 else None
                yield ("mp_mode",value,MAGPIE_SCALERS[value],hint,strength,sample,
                       not s["fg_enabled"] and not self.session)
        if not s["fg_enabled"] or lossless_mode(s):
            for value in ls.SCALERS:
                # NIS already has a portable solo implementation. Avoid duplicate names.
                if value==3 and not s["fg_enabled"] and s.get("ls_scaler")!=3:
                    continue
                description = {1:"场景和文字均衡",6:"柔化动漫线条，纹理可能变平",3:"开销低，注意文字白边"}[value]
                strength = "小黄鸭 · M" if value==6 else "小黄鸭 · 锐化 1"
                caption = "NIS · LS" if value==3 and not s["fg_enabled"] else ls.SCALERS[value]
                yield ("ls_scaler",value,caption,description,strength,f"ls-{value}",not self.session)

    def _compare_scalers(self):
        """Show recorded, pixel-for-pixel output from the built-in synthetic test."""
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.setWindowTitle("缩放效果对比")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setObjectName("scalerPreview")
        panel = box(dialog,margin=(16,14,16,16),gap=8)
        row = box(horizontal=True,gap=12)
        row.addWidget(label("1080p 窗口放大到 1440p","section"),1)
        row.addWidget(button("关闭",dialog.reject,"compact"))
        panel.addLayout(row)
        sample_hint = ("以下是同一张测试图的实际输出，点击名称切换。Magpie 仅限单独缩放。"
                       if self.settings["fg_enabled"] and not lossless_mode(self.settings)
                       else "以下是同一张测试图的实际输出。点击名称切换，保留原来的锐化设置。")
        if self._scaler_selection()[0]=="mp_mode" and self._scaler_selection()[1]>=4:
            sample_hint += " 当前选中的实验性时序算法需要真实运动画面，暂无离线样张；这里只展示空间缩放样张。"
        panel.addWidget(label(sample_hint,"hint",True))
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollBody")
        body = box(content,gap=10)
        scroll.setWidget(content)
        panel.addWidget(scroll,1)
        ratio = self.devicePixelRatioF()
        available = self.screen().availableGeometry()
        width = min(available.width()-24,208+round(600/ratio))
        compact = width < 188+round(600/ratio)

        def choose(key,mode):
            if self.settings["scale_enabled"] and self.scaler.isEnabled():
                self.change(key,mode)
            dialog.accept()

        selected = self._scaler_selection()[:2]
        choices = list(self._scaler_choices())
        choices.sort(key=lambda item:item[0]!=selected[0])
        for key,mode,caption,_,hint,filename,enabled in choices:
            # The offline chart only contains recordings of the three spatial
            # networks. Experimental temporal upscalers need live motion
            # vectors, so never present an unrelated or missing sample as theirs.
            if filename is None:
                continue
            row = box(horizontal=not compact,gap=6 if compact else 12)
            item = box(horizontal=compact,gap=8 if compact else 5)
            if not compact:
                item.addStretch(1)
            current = (key,mode)==selected
            choice = button(caption,partial(choose,key,mode),"tab")
            choice.setEnabled(enabled)
            choice.setMinimumWidth(122)
            choice.setAccessibleName(("当前算法，" if current else "切换至") + caption)
            choice.setCheckable(True)
            choice.setChecked(current)
            item.addWidget(choice)
            description = label(("已选 · " if current else "")+hint,"hint")
            description.setAlignment(Qt.AlignCenter)
            item.addWidget(description)
            item.addStretch(1)
            row.addLayout(item)
            sample = QPixmap(str(SAMPLES/f"{filename}.png"))
            if sample.isNull():
                self.note("对比样张不完整，仍可从下拉菜单切换缩放算法。",WARM)
                dialog.deleteLater()
                return
            sample.setDevicePixelRatio(ratio)
            image = label()
            image.setAccessibleName(caption+" 文字与图标样张")
            image.setPixmap(sample)
            row.addWidget(image,0,Qt.AlignCenter)
            if not compact:
                row.addStretch(1)
            body.addLayout(row)
        body.addStretch(1)
        dialog.setMinimumWidth(width)
        desired_height = 138+round(576/ratio)+(190 if compact else 0)
        dialog.resize(width,min(available.height()-64,desired_height))
        dark_bar(dialog)
        dialog.open()

    def open_scaler_library(self):
        """Open the categorized browser for built-in in-process MagpieFX shaders."""
        from framekite.ui.qt_scaler_picker import ScalerPickerDialog
        id_to_mode = {"cunny_fast": 1, "fsrcnnx": 2, "nis": 3}
        mode_to_id = {v: k for k, v in id_to_mode.items()}
        current = mode_to_id.get(self.settings.get("mp_mode")) if self.settings.get("scale_enabled") else None

        def select(effect_id):
            mode = id_to_mode.get(effect_id)
            if mode is None:
                self.note("该着色器已内置，暂未绑定到快捷预设。", ACCENT)
                return
            if not self.settings.get("fg_enabled") and not self.session:
                if not self.settings.get("scale_enabled"):
                    self.change("scale_enabled", 1)
                self.change("mp_mode", mode)
            else:
                self.note("先关闭帧生成并停止当前会话，再切换内置 MagpieFX 空间缩放。", WARM)

        dialog = ScalerPickerDialog(self, selected_id=current, on_select=select)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()

    def _scaler_menu(self, owner=None):
        menu = (owner or self.scaler).menu()
        menu.clear()
        current = self._scaler_selection()[:2]
        last = None
        for key,value,name,description,_,_,enabled in self._scaler_choices():
            if key!=last:
                if key=="scale_mode":
                    menu.addAction("内置引擎  ·  通用缩放").setEnabled(False)
                elif key=="mp_mode":
                    menu.addSeparator()
                    hint = "先关闭帧生成" if self.settings["fg_enabled"] else "内置免下载 · 仅缩放"
                    menu.addAction(f"MagpieFX  ·  {hint}").setEnabled(False)
                if key=="ls_scaler" and last is not None:
                    menu.addSeparator()
                    menu.addAction("小黄鸭  ·  需本地安装，可配合 LSFG 4").setEnabled(False)
                last = key
            elif key=="mp_mode" and value==4:
                menu.addSeparator()
                menu.addAction("Magpie 实验性  ·  捕获帧时序重建").setEnabled(False)
            item = menu.addAction(f"{name}  ·  {description}")
            item.setEnabled(enabled)
            item.setCheckable(True)
            item.setChecked((key,value)==current)
            item.triggered.connect(lambda checked=False, k=key, v=value: self.change(k,v))

    def _scale_controls(self):
        s = self.settings
        active = bool(s["scale_enabled"])
        pinned = s["fg_enabled"] and s["fg_backend"]==DRIVER
        toggle = self.switches["scale_enabled"]
        toggle.setText("已开启" if active else "已关闭")
        toggle.setAccessibleName("启用画面缩放")
        toggle.setEnabled(not self.session and not pinned)
        toggle.setToolTip("请先停止本次会话。" if self.session else
                          "请先关闭帧生成或改选外置后端。" if pinned else "")
        _,_,name = self._scaler_selection()
        other = alternative(s)
        mp = magpie_mode(s)
        self.scaler.setText(name+"  ▼")
        self.scaler.setAccessibleName("画面缩放算法，"+name)
        self.scaler.setEnabled(active and not (self.session and (self.session.driver or self.session.restore or other)))
        text = active and not other and s["scale_mode"]==TEXT_SMOOTH
        fsr = active and not other and s["scale_mode"]==FSR1
        self.scale_hint.setText("请先关闭帧生成或改选外置后端，再开启缩放。" if pinned else
                                "等比放大到全屏。小字出现锯齿时，建议改用「文字平滑」。" if fsr else
                                "等比放大到全屏，平滑文字和图标边缘，关闭额外锐化。" if text else
                                "将游戏窗口等比放大到全屏，包括文字和图标。可在「画面调节」微调。" if active else
                                "保留游戏原尺寸。开启可将小窗口等比放大至全屏。")
        self.scaler.setToolTip("保留窗口分辨率。引擎会临时移动窗口以对齐鼠标，正常停止后恢复位置。")
        if mp:
            self.scale_hint.setText("Magpie 单独放大窗口。重新开启帧生成会切回相应引擎的缩放算法。")
            self.scaler.setToolTip("使用项目内的 Magpie 便携版。停止后可切换算法。")
        elif lossless_mode(s):
            self.scale_hint.setText("由小黄鸭将游戏窗口放大至全屏。停止后可更换算法。" if active else
                                    "保持原画面像素，建议使用无边框全屏。窗口较小时周围可能留黑边。")
            self.scaler.setToolTip("小黄鸭 3.3 仅捕获指定的游戏窗口。")
        anime = active and not other and s["scale_mode"]==ANIME4K
        title = "线条强度" if anime else "画面锐化"
        self.picture_title.setText("窗口缩放" if active else "原始画面")
        self.compare_button.setVisible(active)
        self.compare_button.setEnabled(self.scaler.isEnabled())
        self.picture_scaler.setVisible(active)
        self.picture_scaler.setText(name+"  ▼")
        self.picture_scaler.setAccessibleName("更换画面缩放算法，"+name)
        self.picture_scaler.setEnabled(self.scaler.isEnabled())
        self._solo_sample()
        self.sharpening.setVisible(not text and not other)
        self.sharpness_name.setText(title)
        slider = self.scales["sharpness"]
        slider.setAccessibleName(title)
        with QSignalBlocker(slider):
            slider.setMinimum(1 if anime else 0)
            slider.setValue(30 if anime and not s["sharpness"] else s["sharpness"])
        self._slider_text("sharpness")
        self.scale_tuning_hint.setText(
            "Catmull-Rom 平滑细字和图标，不额外锐化。切换算法后恢复原来的强度。" if text else
            "小字有锯齿时，改用右上方的「文字平滑」。锐化过高会加重白边。" if fsr else
            "增强人物和场景轮廓，默认 30%。线条过粗或闪烁时调低。" if anime else
            "场景和文字一起放大。画面偏糊时稍加锐化，文字有白边时调低。" if active else
            "保持游戏分辨率，只增强边缘。文字有白边时调低或关闭。")
        if mp:
            temporal = {
                4:"DLSS SR · 实验性：从已捕获的画面估算运动并重建细节，不读取游戏的原生深度。快速镜头可能有拖影或边缘抖动，显卡不支持时会启动失败。",
                5:"FSR 4 · 实验性：从连续捕获帧重建细节，不读取游戏的原生深度。快速镜头可能有拖影，显卡或后端不支持时会启动失败。",
                6:"FSR 3 · 实验性：用连续捕获帧估算运动并重建细节。画面快速变化时可能出现拖影，显卡或后端不支持时会启动失败。",
                7:"FSR 2 · 实验性：用连续捕获帧估算运动并重建细节。相较 FSR 3/4 负担可能较轻，但快速运动仍可能有拖影。",
                8:"XeSS SR · 实验性：从已捕获的画面估算运动并重建细节，不读取游戏的原生深度。快速镜头可能有拖影，显卡或后端不支持时会启动失败。",
            }
            self.scale_tuning_hint.setText(temporal.get(s["mp_mode"],{
                1:"CuNNy · 适合小字、图标和动漫线条。先用神经网络放大 2 倍，再匹配屏幕尺寸。",
                2:"FSRCNNX · 轮廓更清晰，部分细线可能偏硬。文字有白边时试试 CuNNy。",
                3:"NIS · NVIDIA 的空间缩放，使用 10% 锐化。无需载入 DLSS。",
            }.get(s["mp_mode"],"")))
        self.ls_picture.setVisible(lossless_mode(s))
        self.ls_picture.setEnabled(not self.session)
        self.ls_fg.setVisible(bool(s["fg_enabled"]))
        self.ls_sharp.setVisible(active and s.get("ls_scaler") in (1,3))
        if lossless_mode(s):
            self.scale_tuning_hint.setText("仅影响补帧的计算，不改变原始渲染分辨率。" if not active else
                "Anime4K M · 在 1080p 放大到 1440p 的样张中，小字和图标轮廓更清楚。" if s.get("ls_scaler")==6 else
                "小黄鸭放大整个窗口。建议从锐化 1 开始，文字出现白边时降至 0。")
        self.picture_fg.setVisible(bool(s["fg_enabled"]) and not other)
        self.switches["nv_overlay"].setVisible(not other)
        self.overlay_help.setVisible(not other)
        self.scale_only_help.setVisible(not s["fg_enabled"])
        self.display_fg.setVisible(bool(s["fg_enabled"]))
        self._counter_positions()
        self._advanced_picture()

    def _counter_positions(self):
        for item in self.groups["counter_pos"].buttons():
            item.setEnabled(bool(self.settings["counter"]))

    def _backend_menu(self):
        menu = self.backend.menu()
        menu.clear()
        scale = self.settings["scale_enabled"]
        for value, title in ((AUTO,"自动选择  ·  缩放时使用外置" if scale else "自动选择  ·  固定 2× 用驱动"),
                             (DRIVER,"NVIDIA Smooth Motion  ·  请先关闭缩放" if scale else "NVIDIA Smooth Motion  ·  固定 2×"),
                             (EXTERNAL,"外置 DLSS-G  ·  2–6× 与自适应"),
                             (LOSSLESS,"小黄鸭 LSFG 4  ·  2–6× 与自适应")):
            entry = menu.addAction(title)
            entry.setEnabled(not (scale and value==DRIVER))
            entry.setCheckable(True)
            entry.setChecked(self.settings["fg_backend"] == value)
            entry.triggered.connect(lambda checked=False, v=value: self.change("fg_backend", v))

    def _backend_controls(self):
        s = self.settings
        driver = driver_mode(s)
        pinned = s["fg_backend"] == DRIVER and s["fg_enabled"]
        lsfg = s["fg_enabled"] and lossless_mode(s)
        name = "驱动 2×" if driver else "小黄鸭 LSFG 4" if lsfg else "外置 DLSS-G"
        if not s["fg_enabled"]:
            name = {AUTO:"自动选择",DRIVER:"驱动 2×",EXTERNAL:"外置 DLSS-G",LOSSLESS:"小黄鸭 LSFG 4"}[s["fg_backend"]]
        elif s["fg_backend"] == AUTO:
            name = "自动 · " + ("外置" if not driver and self.width() < 850 else name)
        self.backend.setText(name+"  ▼")
        self.backend.setAccessibleName("帧生成后端，"+name)
        self.backend.setEnabled(bool(s["fg_enabled"]) and not self.session)
        self.backend.setToolTip("停止当前会话后可切换后端。" if self.session else
                                "选择自动、NVIDIA 驱动平滑动作、外置 DLSS-G 或小黄鸭。")
        if not s["fg_enabled"]:
            msg = "只缩放画面，保留现有驱动设置。" if s["scale_enabled"] else "可单独启用画面缩放或帧生成。"
        elif lsfg:
            msg = ("停止后可更换倍率、算法和捕获队列。帧率浮窗可以随时开关。" if self.session else
                   "使用已安装的小黄鸭 3.3。请先退出托盘客户端，关闭原神的驱动平滑动作。")
            if s["adaptive"]:
                self.explain.setText("跟随屏幕" if s["match_refresh"] else f"目标 {s['target_fps']} FPS")
                self.limit_text.setText("小黄鸭自适应模式会根据输入帧率调整生成数量。")
        elif driver:
            msg = "退出游戏或停止后恢复驱动设置，切换后端需重启原神。"
            self.explain.setText("NVIDIA Smooth Motion")
            self.limit_text.setText("驱动在两张原始帧之间生成一帧。")
        elif s["scale_enabled"]:
            msg = "联用时使用外置 DLSS-G。请先关闭原神的驱动平滑动作。"
        elif s["fg_backend"] == AUTO:
            msg = "固定 2× 用 NVIDIA 驱动，3–6× 和自适应用外置 DLSS-G。"
        else:
            msg = "所有倍数均使用外置 DLSS-G，支持大幅运动保护和帧率统计。"
        self.limit_text.setVisible(bool(s["fg_enabled"]))
        self.backend_hint.setText(msg)
        self.backend_hint.setToolTip(self.limit_text.text())
        self.switches["screen_limit"].setEnabled(not driver)
        self.switches["screen_limit"].setVisible(not driver)
        self.switches["screen_limit"].setText("开启垂直同步，按刷新率限帧" if lsfg else "按显示器刷新率限帧")
        for key in ("multiplier","adaptive"):
            for item in self.groups[key].buttons():
                item.setEnabled(not pinned and not (self.session and self.session.driver))
        for i in (1,2,3):
            tab = self.groups["tabs"].button(i)
            enabled = not driver and bool(s["fg_enabled"] or (i in (1,3) and s["scale_enabled"]))
            if alternative(s):
                enabled = i==3 or i==1
            tab.setEnabled(enabled)
            tab.setToolTip("" if enabled else "此页需要开启相应的外置功能。")
        if not self.groups["tabs"].button(self.pages.currentIndex()).isEnabled():
            self.pages.setCurrentIndex(0)
            self._select("tabs",0)

    def _mode(self):
        s = self.settings
        self.modes.setCurrentIndex(s["adaptive"])
        short = s["queue"] in (SHORT_BUFFER, SMART_BUFFER)
        self.pacing_choices.setVisible(s["queue"] == SMART_BUFFER)
        self._guard_controls()
        if s["queue"] != SMART_BUFFER:
            self.buffering = False
        self._queue_hint()
        self.switches["fixed_beat"].setChecked(short or bool(s["fixed_beat"]))
        self.switches["fixed_beat"].setEnabled(not s["adaptive"] and not short)
        if s["adaptive"]:
            self.beat_hint.setText("自适应由引擎调度，此开关仅用于固定倍数。")
            target, follow = s["target_fps"], s["match_refresh"]
            self._select("goals", None if follow else (target if target in PRESETS else 0))
            self.groups["goals"].button(0).setText("自定义" if target in PRESETS else f"{target}…")
            self.switches["match_refresh"].setChecked(bool(follow))
            hint = "跟随屏幕" if follow else f"目标 {target} FPS"
            self.explain.setText(f"{hint}  ·  最高 6×")
            if follow:
                msg = f"外置自适应目标约 {round(self.rate*.97)} FPS。选择上方帧率可改用固定目标。"
            else:
                msg = "外置引擎按输入帧率调整补帧数量，最多为每帧补 5 帧。"
        else:
            self.beat_hint.setText("当前档位已启用均匀节奏，切回其他队列可单独调整。" if short else
                                   "根据输入节奏安排生成帧，减少帧间隔波动。")
            self.explain.setText(f"每个原始帧最多补 {s['multiplier']-1} 帧")
            if s["screen_limit"]:
                msg = f"按 {self.rate} Hz 限制输出，实际倍数可能降低。"
            else:
                msg = f"允许提交超过 {self.rate} FPS，屏幕仍为 {self.rate} Hz。"
        self.limit_text.setText(msg)
        self._backend_controls()
        self._monitor()

    def _monitor(self, now=None):
        now = time.monotonic() if now is None else now
        values, source, method = self._live_values(now)
        # Keep the chart's one-second buckets, but never substitute an old
        # bucket for an expired live reading in the large FPS readout.
        stats = None
        if lossless_mode(self.settings) and values and values[0] is not None:
            stats = dict(input_fps=values[2],output_fps=values[0],real=None,generated=None)
        elif self.stats and now-self.last_stats < 1.5:
            stats = dict(self.stats,output_fps=values[0] if values else None)
        self.monitor.set_data(self.settings, self.rate, bool(self.session), stats, self.history)
        if values and values[0] is not None:
            origin = {"game":"游戏提交","capture":"窗口捕获","present":"外置实帧"}[source]
            text = f"上排 · {method}     下排 · {origin}" if values[2] is not None else f"上排 · {method}"
            if self.clock_info.text() != text:
                self.clock_info.setText(text)
            self.clock_info.show()
        else:
            self.clock_info.hide()
        return values, source

    def _screen_size(self):
        screen = self.screen()
        dpr = screen.devicePixelRatio()
        return round(screen.size().width()*dpr), round(screen.size().height()*dpr)

    def _launch_window(self):
        if self.session or self.settings["scale_enabled"] or not self.settings["fg_enabled"]:
            return
        if self._screen_size() != QHD:
            self._features()
            return
        self.toggle(launch_size=QHD, fullscreen=True)

    def _features(self):
        fg = bool(self.settings["fg_enabled"])
        scale = bool(self.settings["scale_enabled"])
        driver = driver_mode(self.settings)
        self._scale_controls()
        self._backend_controls()
        other = alternative(self.settings)
        self.diagnostics.set_effects(self.settings)
        can_launch = fg and not other and not scale and self._screen_size() == QHD
        self.launch.setVisible(can_launch and not self.session)
        self.launch.setText("以 2K 全屏启动原神")
        self.launch.setToolTip("以 2560×1440 无边框全屏启动官方客户端，保留游戏的画质设置。")
        self.fg_controls.setEnabled(fg and not (other and self.session))
        self.fg_controls.setVisible(fg)
        self.explain.setVisible(fg)
        switch = self.switches["fg_enabled"]
        switch.setText("已开启" if fg else "已关闭")
        switch.setAccessibleName("启用帧生成")
        switch.setEnabled(not self.session)
        switch.setToolTip("停止后可切换帧生成开关。" if self.session else "")
        self.monitor.setVisible(fg and not driver)
        self.no_fps.setVisible(not fg or driver)
        self.solo_title.setText("NVIDIA Smooth Motion" if driver else "帧生成已关闭")
        self.test.setEnabled((fg or scale) and not driver and not self.session)
        self.test.setToolTip("无声测试使用外置引擎，无法验证驱动补帧。" if driver else "")
        self.hotkey.setText("恢复驱动设置   Ctrl + Alt + F10" if driver else
                            "停止快捷键   Ctrl + Alt + F10" if fg or scale else "")
        if driver:
            self.solo_mode.setText("驱动 2×")
            self.solo_hint.setText("本模式由驱动直接补帧。面板浮窗、大幅运动保护和回放不可用。")
            self.launch.setText("驱动 2× · 以 2K 全屏启动")
            self.launch.setToolTip("临时开启原神的平滑动作，按 2560×1440 无边框全屏启动。")
        elif scale and not fg:
            self.solo_title.setText("Magpie  ·  仅缩放" if magpie_mode(self.settings) else
                                    "小黄鸭  ·  仅缩放" if other else "仅画面缩放")
            self.solo_mode.setText(self._scaler_selection()[-1])
            self.solo_hint.setText("将小窗口放大到全屏。打开「画面调节」可对比实测文字和图标。" if other else
                                  "保留窗口的渲染尺寸。菜单中窗口会随指针移动，正常停止时恢复位置。")
        elif not fg:
            self.solo_mode.setText("原始画面")
            self.solo_hint.setText("画面缩放和帧生成可以独立运行，也可以一起开启。")
        if self.session:
            return
        if PORTABLE and not self.video_mode and (missing := self.missing_component()):
            self.launch.hide()
            task = {"path":"选择原神程序", "ls":"选择小黄鸭程序", "game":"准备外置 DLSS-G", "scale":"准备独立缩放"}[missing]
            self._action(task, "start")
            self.status("首次设置", "先设置当前效果需要的组件和路径。")
            return
        if driver:
            self._action("启用驱动 2× 并启动原神", "start")
            self.status("驱动补帧待启动","请先退出原神。启动时临时开启平滑动作，保留原有窗口设置。")
        elif scale:
            self._action("连接原神并缩放" if not fg else "连接原神 · 缩放与补帧", "start")
            self.status("等待连接","请以窗口模式打开原神，再连接。")
        elif not fg:
            self._action("开始帧生成", "start")
            self.action.setEnabled(False)
            self.status("功能已关闭", "请开启画面缩放或帧生成。", WARM)
        elif lossless_mode(self.settings):
            self._action("连接原神 · LSFG 4", "start")
            self.status("等待连接","先退出小黄鸭托盘客户端，再切回运行中的原神。")
        elif can_launch:
            self._action("连接已运行的原神", "start")
            self.status("帧生成待启动", "连接现有画面，或在下方启动原神。\n全屏启动将使用 2560×1440。")
        else:
            self._action("开始帧生成", "start")
            self.status("待启动", "开启后，用官方启动器打开原神。\n已在运行时，切回游戏即可。")

    def _target(self, fps):
        if not fps:
            self._mode()
            self.input_dialog("fps")
            return
        self.settings.update(target_fps=fps,match_refresh=0)
        self._mode()
        self._schedule()

    def change(self, key, value):
        if key in ("fg_enabled","scale_enabled") and self.session:
            self.switches[key].setChecked(bool(self.settings[key]))
            return
        following = dict(self.settings)
        if key in ("scale_mode","mp_mode","ls_scaler"):
            if self.session and (key!="scale_mode" or alternative(following)):
                self.note("请先停止独立缩放，再切换引擎。",WARM)
                return
            if following["fg_enabled"] and (key=="mp_mode" or (key=="ls_scaler")!=lossless_mode(following)):
                self.note("此算法与当前帧生成不兼容。",WARM)
                return
            following.pop("mp_mode",None)
            following.pop("ls_scaler",None)
        following[key] = value
        if following==self.settings:
            return
        if following["fg_enabled"] and following["scale_enabled"] and following["fg_backend"]==LOSSLESS:
            if following.get("ls_scaler") not in ls.SCALERS:
                following.pop("mp_mode",None)
                following["ls_scaler"]=1
        if following["fg_enabled"] and following["scale_enabled"] and following["fg_backend"]==DRIVER:
            if key=="fg_enabled":
                # Re-enabling FG from scaling-only must never launch a second client.
                following["fg_backend"] = EXTERNAL
            else:
                if key=="scale_enabled":
                    self.switches[key].setChecked(False)
                return
        if key in ("fg_enabled","fg_backend") and following["fg_enabled"] and following["fg_backend"] == DRIVER:
            following.update(multiplier=2, adaptive=0)
        if self.session and (key=="fg_backend" or self.session.driver or driver_mode(following)):
            if key in self.groups:
                self._select(key,self.settings[key])
            self.note("跨后端切换需先停止并重启游戏。若需热切 2×，启动前请选择外置 DLSS-G。",WARM)
            return
        # Replacing the dict also removes an inactive optional scaler ID.
        self.settings = following
        if key in ("fg_enabled","fg_backend","adaptive","multiplier","scale_enabled","scale_mode","mp_mode","ls_scaler"):
            for name in ("adaptive","multiplier"):
                self._select(name,self.settings[name])
            self._mode()
            self._features()
        elif key in self.scales:
            if key=="flow":
                self.generation_size = None
            self._slider_text(key)
        elif key=="guard":
            self._reset_guard()
            self._queue_hint()
        elif key in ("still","msm_tri"):
            self._advanced_picture()
        elif key=="counter":
            self._counter_positions()
        elif key in ("screen_limit", "match_refresh", "queue", "first_pacing"):
            if key == "first_pacing":
                self.buffering = False
            self._mode()
        self._schedule()

    def note(self, message, color=SUB):
        paint_label(self.saved, message, color)

    def _schedule(self):
        self.debounce.start()
        self.note("正在保存…")

    def _autosave(self):
        if any(s.isSliderDown() for s in self.scales.values()):
            return  # sliderReleased restarts the timer.
        if self.pending:
            self.debounce.start()
            return
        if self.settings == self.store.current:
            self._sync_saved()
            self.note(self.store.warning or "更改将自动保存")
            return
        self._save_snapshot()

    def _save_snapshot(self):
        data = self.settings.copy()
        self.pending = self.writer.submit(self.store.save, data), data

    def _complete(self):
        if not self.pending:
            return True
        future, data = self.pending
        self.pending = None
        try:
            future.result()
        except (ValueError, OSError) as exc:
            self.debounce.stop()
            self._load()
            self._sync_saved()
            self.note("未保存，已恢复原值。" + str(exc), ERROR)
            return False
        if data == self.settings:
            self._apply("已自动保存")
        return True

    def flush(self):
        self.debounce.stop()
        if not self._complete():
            return False
        if self.settings != self.store.current:
            self._save_snapshot()
            return self._complete()
        self._sync_saved()
        return True

    def _sync_saved(self):
        # Disk and engine may have different revisions after rapid A → B → C → B edits.
        data = self.store.current
        if self.session and not self.session.cancel.is_set() and data != self.queued:
            if self.session.restore:
                return
            if self.session.driver or driver_mode(data):
                self.stop()
                return
            if alternative(data) or alternative(self.queued):
                if any(data.get(k)!=self.queued.get(k) for k in data.keys()|self.queued.keys()
                       if k not in ("counter","counter_pos")):
                    self.stop()
                else:
                    self.queued = data
                return
            if any(data[key] != self.queued[key] for key in ("scale_enabled","fg_enabled")):
                # Switching pipeline via profile must release the previous worker first.
                self.stop()
                return
            self.session.changes.put(data)
            self.queued = data

    def _apply(self, message):
        self._sync_saved()
        self.note(message, ACCENT)

    def modify(self, callback, *args, note="已切换配置"):
        if not self.flush():
            return
        try:
            callback(*args)
        except (ValueError,OSError) as exc:
            self.note(str(exc),ERROR)
            return
        self._load()
        self._apply(note)

    def _profile_menu(self):
        menu = self.selector.menu()
        menu.clear()
        for name in self.store.profiles:
            item = menu.addAction(name.replace("&","&&"), partial(self.modify,self.store.select,name))
            item.setCheckable(True)
            item.setChecked(name == self.store.active)
            data = self.store.profiles[name]
            if self.session and (self.session.driver or self.session.restore or driver_mode(data) or
                    alternative(data) or alternative(self.queued) or
                    any(data[k] != self.queued[k] for k in ("scale_enabled","fg_enabled"))):
                item.setEnabled(False)
                item.setText(item.text()+"  ·  需先停止")

    def _manage_menu(self):
        menu = self.manage.menu()
        menu.clear()
        menu.addAction("复制当前配置…\tCtrl+D", partial(self.input_dialog,"copy"))
        menu.addAction("重命名…\tF2", partial(self.input_dialog,"rename"))
        menu.addSeparator()
        menu.addAction("导入配置…", self.import_profile)
        menu.addAction("导出当前配置…", self.export_profile)
        menu.addAction("重新读取配置", self.reload_profiles)
        menu.addAction("恢复驱动设置", self._restore_driver).setEnabled(not self.session)
        if self.store.can_recover:
            menu.addAction("备份并重建配置库…", self.recover_profiles)
        menu.addSeparator()
        menu.addAction("恢复默认参数…", self.reset)
        menu.addAction("删除当前配置…", self.remove).setEnabled(len(self.store.profiles)>1)

    def _ask(self, title, prompt):
        dialog = QMessageBox(QMessageBox.Question, title, prompt, parent=self)
        dialog.setTextFormat(Qt.PlainText)
        ok = dialog.addButton("确定", QMessageBox.AcceptRole)
        cancel = dialog.addButton("取消", QMessageBox.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        result = dialog.clickedButton() == ok
        dialog.deleteLater()
        return result

    def reload_profiles(self):
        if not self.flush():
            return
        updated = ProfileStore(self.store.path)
        if updated.warning:
            self.note(updated.warning,ERROR)
            return
        self.store = updated
        self._load()
        self._apply("已从磁盘重新读取")

    def recover_profiles(self):
        if not self._ask("重建配置库","将原文件完整备份到 .local 文件夹，再用默认配置重建。确定继续？"):
            return
        try:
            backup = self.store.recover()
        except (ValueError,OSError) as exc:
            self.note(str(exc),ERROR)
            return
        self._load()
        self._apply(f"已重建，原文件保存在 .local/{backup.name}")

    def input_dialog(self, mode):
        if not self.flush():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle({"new":"新建配置","copy":"复制当前配置","rename":"重命名配置",
                               "fps":"自定义目标帧率"}[mode])
        dialog.setFixedWidth(400)
        layout = box(dialog,gap=12,margin=(24,22,24,22))
        layout.addWidget(label("目标帧率（FPS）" if mode=="fps" else "配置名称","value"))
        initial = {"new":"", "copy":self.store.active[:28]+" 副本",
                   "rename":self.store.active, "fps":str(self.settings["target_fps"])}
        entry = QLineEdit(initial[mode])
        entry.selectAll()
        layout.addWidget(entry)
        hint = "新配置从默认参数开始。" if mode=="new" else "名称最多 32 个字符。"
        if mode=="fps":
            hint = "输入 30 至 1000 的整数。实际输出受基础帧率、6× 上限和显卡负载影响。"
        info = label(hint,"hint",True)
        layout.addWidget(info)
        def submit():
            try:
                value = entry.text().strip()
                if mode=="fps":
                    if not value.isdecimal() or len(value)>4 or not 30 <= int(value) <= 1000:
                        raise ValueError("请输入 30 至 1000 之间的整数。")
                    self.store.save(dict(self.settings,target_fps=int(value),match_refresh=0))
                elif mode=="rename":
                    self.store.rename(value)
                else:
                    self.store.create(value, DEFAULTS if mode=="new" else self.store.current)
            except (OSError,ValueError) as exc:
                paint_label(info,str(exc),ERROR)
                entry.setFocus()
                return
            self._load()
            self._apply("已保存目标帧率" if mode=="fps" else "已保存配置")
            dialog.accept()
        row = box(horizontal=True,gap=8)
        row.addStretch(1)
        row.addWidget(button("取消",dialog.reject,"flat"))
        save = button("保存",submit)
        save.setDefault(True)
        row.addWidget(save)
        layout.addLayout(row)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dark_bar(dialog)
        dialog.open()
        entry.setFocus()

    def reset(self):
        if self._ask("恢复默认参数",f"将“{self.store.active}”的所有参数恢复为默认值？"):
            self.modify(self.store.save,DEFAULTS,note="已恢复默认参数")

    def remove(self):
        if self._ask("删除配置",f"确定删除“{self.store.active}”？此操作无法撤销。"):
            self.modify(self.store.delete,note="配置已删除")

    def import_profile(self):
        path,_ = QFileDialog.getOpenFileName(self,"导入配置","","配置文件 (*.json)",
                                              options=self._file_options())
        if path:
            self.modify(self.store.import_file,path,note="已导入并切换配置")

    def export_profile(self):
        if not self.flush():
            return
        path,_ = QFileDialog.getSaveFileName(self,"导出当前配置",self.store.active+".json","配置文件 (*.json)",
                                              options=self._file_options())
        if not path:
            return
        try:
            dest = Path(path).resolve()
            if dest.suffix.lower() != ".json" or any(dest.is_relative_to(p.resolve()) for p in
                    (engine.GAME.parent, engine.LOCAL/"portable",QT)) or dest==MANIFEST:
                raise ValueError("请在游戏和引擎目录以外另选 JSON 文件。")
            self.store.export_file(path)
            self.note("已导出配置",ACCENT)
        except (ValueError,OSError) as exc:
            self.note(str(exc),ERROR)

    def _file_options(self):
        # A native modal dialog on Windows suspends Qt's timer callbacks.
        return QFileDialog.DontUseNativeDialog if self.session else QFileDialog.Option(0)

    def status(self, name, note, color=TEXT):
        paint_label(self.state,"●  "+name,color)
        if self.detail.text() != note:
            self.detail.setText(note)

    @staticmethod
    def _button_style(item, kind):
        if item.objectName()!=kind:
            item.setObjectName(kind)
            item.style().unpolish(item)
            item.style().polish(item)
            item.updateGeometry()

    def _action(self, text, kind):
        self._button_style(self.action, kind)
        self.action.setText(text)
        self.action.setEnabled(True)

    def _idle(self, summary=""):
        self.test.setText("无声测试  ▼")
        self._clear_capture()
        self._scale_skipped = False
        self._features()
        if summary:
            self.status("待启动",summary)

    def _clear_capture(self):
        self.buffering = False
        self.trace_missing = False
        self._queue_hint()
        self.hud.hide()
        self.hud_target = self.rates = self.instant = None
        self.last_rates = 0.
        self.overlay_ids = None
        self.check_target.setEnabled(False)
        self.overlay_info.clear()
        self.overlay_info.hide()
        self.desktop_info.setText("自动为 NVIDIA 桌面浮窗让出位置。Alt + R 开关统计，Alt + Z 调整指标。")
        self.selection.setText("连接后可检查 NVIDIA 在统计原神还是外置引擎。")
        self.clock_info.hide()
        self.stats = None
        self.history.clear()
        self.source_size = ""
        self.generation_size = None
        self._slider_text("flow")
        self.timing.hide()
        self.monitor.setToolTip("")
        self._reset_guard()
        self._monitor()

    def _reset_guard(self):
        self.last_guard = None
        self._guard_controls()

    def _guard_controls(self):
        s = self.settings
        text = "转镜或特效让整幅画面剧变时，可跳过部分补帧，所选倍数不变。角色原地攻击通常不会触发。"
        if s["guard"] and engine.capture_pacing.enabled(s):
            text += "高帧率时会复查画面，减少误跳。"
        self.guard_hint.setText(text)

    def _diagnostics(self):
        self.diagnostics.open_list()
        dark_bar(self.diagnostics)

    def nativeEvent(self, event_type, message):
        if bytes(event_type) in (b"windows_generic_MSG",b"windows_dispatcher_MSG"):
            msg = win.w.MSG.from_address(int(message))
            if msg.message==0x0312 and hasattr(self,"video") and self.video.handles(msg.wParam):
                QTimer.singleShot(0,self.video.hotkey)
                return True,0
            if msg.message == 0x0312 and msg.wParam == MARK_ID:
                QTimer.singleShot(0,self.diagnostics.mark)
                return True,0
        return super().nativeEvent(event_type,message)

    def _live_values(self, now):
        # Use the newest *event* for each row, even when the two batches
        # arrive out of order. Never mix intervals or reuse a stale Low.
        rates = self.rates or {}
        stamp = rates.get("stamp", self.last_rates)
        base_stamp = rates.get("base_stamp", stamp)
        fps,low,base,base_low = (rates.get(k) for k in ("fps","low","base","base_low"))
        source = rates.get("base_source","present")
        method = rates.get("method") or ("DXGI 与外置记录已核对" if rates.get("dxgi_fps") is not None else "外置逐帧记录")
        if now-stamp > .85:
            fps = low = None
        if now-base_stamp > .85:
            base = base_low = None
        instant = self.instant
        if instant and 0 <= now-instant["stamp"] <= .45 and instant["stamp"] >= stamp:
            fps = instant["fps"]
            method = "DXGI 与外置记录已核对"
        if (instant and instant.get("base") is not None and 0 <= now-instant["base_stamp"] <= .45
                and (source != "game" or instant["base_stamp"] >= base_stamp)):
            if source != "game":
                base_low = None
            base, source = instant["base"], "game"
        if fps is None and self.stats and now-self.last_stats < 1.5 and (not rates or self.trace_missing):
            fps = self.stats["output_fps"]
            low,method = None,"引擎每秒汇总"
            if base is None:
                base,base_low,source = self.stats["input_fps"],None,"capture"
        if fps is None and base is None:
            return None,source,method
        return (fps,low,base,base_low),source,method

    def _update_hud(self):
        if self.session and (self.session.driver or self.session.restore):
            self.hud.hide()
            return
        if self.session and self.session.tools:
            self.session.tools.metrics_enabled = bool(self.settings["counter"] or self.diagnostics.record)
        if not self.session:
            self.hud.hide()
            return
        values, source = self._monitor()
        self.hud.position(self.hud_target,self.settings["counter_pos"],
                          self.settings["counter"] and not self.session.cancel.is_set(), values, source,
                          scaled=bool(self.settings["scale_enabled"]),
                          worker_pid=self.overlay_ids[1] if self.overlay_ids else None)

    def _restore_driver(self):
        if self.session or self.closing or not self.flush():
            return
        self.session = Session(self.store.current,restore=True)
        self.queued = self.store.current
        self._features()
        self._action("正在恢复…","stop")
        self.action.setEnabled(False)
        self.status("核对驱动备份","只恢复本工具改动的原神平滑动作选项。",WARM)
        self.session.thread.start()

    def toggle(self, test_fps=None, *, launch_size=None, fullscreen=False):
        if self.closing or self.video_mode or self.video.session:
            return
        if self.session:
            self.stop()
            return
        if not self.flush():
            return
        if test_fps is not None and driver_mode(self.settings):
            self.note("无声测试只支持外置 DLSS-G。",WARM)
            return
        if not (self.settings["fg_enabled"] or self.settings["scale_enabled"]):
            self._features()
            return
        if missing := self.missing_component(demo=test_fps is not None):
            self.show_components(missing)
            return
        self._idle()
        target = None
        if test_fps is not None:
            self.demo = Demo(test_fps,self)
            if alternative(self.settings):
                self.demo.setWindowTitle(("Magpie" if magpie_mode(self.settings) else "小黄鸭")+" · 无声测试")
            self.demo.finished.connect(self.stop, Qt.QueuedConnection)
            dark_bar(self.demo)
            self.demo.show()
            if alternative(self.settings):
                self.demo.raise_()
                self.demo.activateWindow()
            hwnd = int(self.demo.winId())
            if not hwnd or win.owner(hwnd) != os.getpid():
                self._close_demo()
                self.status("无法测试","无法确认测试窗口。",ERROR)
                return
            target = hwnd,os.getpid()
            self.test.setText("测试中")
        self.test.setEnabled(False)
        self.status("检查环境","正在校验引擎文件和驱动配置…",ACCENT)
        self._action("取消","stop")
        settings = self.store.current
        advanced = self._advanced()
        from framekite import game_tools
        tools = (game_tools.pack(advanced.tools)
                 if advanced.activated and advanced.gametools else None)
        self.session = Session(
            settings,target,launch_size=launch_size,fullscreen=fullscreen,
            direct_launch=advanced.direct_launch,
            framecap=advanced.fps_limit if advanced.framecap else None,
            gametools=tools)
        self.session.refresh = self.rate
        self._features()
        if not self.session.driver and settings["fg_enabled"]:
            if not self.session.lsfg:
                self.session.tools = LiveTools()
            self.diagnostics.start()
        elif self.session.driver:
            self.status("检查驱动设置","正在核对原神配置与 DX11 支持…",ACCENT)
        self.queued = settings
        self._monitor()
        self.session.thread.start()

    def _close_demo(self):
        if self.demo is not None:
            self.demo.shutdown()
            self.demo = None

    @Slot()
    def stop(self):
        if self.session:
            self.session.cancel.set()
            self.action.setEnabled(False)
            self.action.setText("正在停止…")
            self.status("正在停止","正在恢复驱动设置，游戏将保持运行。" if self.session.driver
                        else "正在结束本次会话…")
            self._close_demo()

    def _handle(self, data):
        kind = data["type"]
        if kind=="selection" and data.get("ids") is not self.overlay_ids:
            return
        if kind=="verified" and data.get("hwnd"):
            self.hud_target = data["hwnd"], data["source_pid"]
            area = win.window_geometry(*self.hud_target)
            data["geometry"] = area._asdict() if area else None
        if not self.session or not (self.session.driver or self.session.restore or magpie_mode(self.session.settings)):
            self.diagnostics.accept_event(data)
        if kind in ("probe","device"):
            if "error" in data:
                if (PORTABLE and kind=="probe" and not self.session and not self.video_mode
                        and self.missing_component()):
                    self.device.setText("按需准备游戏组件")
                    self._features()
                    return
                self.device.setText("环境检查未通过")
                if not self.session:
                    self.status("检查失败",data["error"],ERROR)
            else:
                gpu = data["gpu"].split(",")[0].removeprefix("NVIDIA ")
                self.device.setText(f"{gpu}   /   {self.rate} Hz")
            return
        if kind == "done":
            if self.session and not (self.session.driver or self.session.restore or magpie_mode(self.session.settings)):
                self.diagnostics.finish(data["error"])
            self.session = None
            self._close_demo()
            self._idle(data["summary"])
            if data["error"]:
                self.status("启动或运行失败",data["error"],ERROR)
            return
        if not self.session or self.session.cancel.is_set():
            return
        if kind == "driver_preparing":
            self.status("正在配置驱动","正在核对原神的平滑动作设置，写入后会重新读取。",WARM)
        elif kind == "driver_started":
            self.action.setText("停止管理并恢复设置" if data["changed"] else "结束驱动会话")
            self.status("已确认驱动开关开启","已启动原神。实际补帧率未测量，停止后游戏仍会运行。",ACCENT)
        elif kind == "waiting":
            self.action.setText("取消等待")
            self.status("等待原神","请切回原神小窗口，等待上限为 10 分钟。" if self.settings["scale_enabled"] else
                        "请将原神还原到前台，使用窗口或无边框模式。等待上限为 10 分钟。",WARM)
        elif kind == "starting":
            self.action.setText("停止测试" if self.demo else "停止运行")
            self.status("正在连接","正在核对独立引擎的输出窗口…" if alternative(self.settings) else
                        "正在核对窗口和 NVIDIA 运行库…" if self.settings["fg_enabled"] else
                        "正在核对窗口与缩放输出尺寸…",WARM)
        elif kind == "alternative_active":
            self.history.clear()
            self.hud_target = data["hwnd"],data["source_pid"]
            self.overlay_ids = data["source_pid"],data["worker_pid"]
            self.check_target.setEnabled(True)
            self.selection.setText("可检查 NVIDIA 选择的是原神还是独立输出进程。")
            self.source_size = (f"{data['width']}×{data['height']} → "
                                f"{data['scaled_width']}×{data['scaled_height']}")
            self.status(data["name"]+" 运行中",self.source_size,ACCENT)
        elif kind == "alternative_paused":
            self._clear_capture()
            self.status("已暂停","切回原窗口后继续。",WARM)
        elif kind == "waiting_foreground":
            self.status("等待原神","请把原神切到最前面，连接会自动继续。",WARM)
        elif kind == "launching":
            self.status("正在启动原神","跳过启动器，直接打开游戏客户端。",ACCENT)
        elif kind == "launched":
            self.status("已启动原神","等待游戏窗口，登录后会自动继续。",ACCENT)
        elif kind == "framecap_applied":
            self.note(f"帧率上限已启用为 {data['fps']} FPS。",ACCENT)
        elif kind == "framecap_failed":
            self.note("帧率上限未生效：" + str(data.get("message", "")),WARM)
        elif kind == "gametools_applied":
            self.note("游戏内工具已载入，下次启动游戏后生效。",ACCENT)
        elif kind == "gametools_failed":
            self.note("游戏内工具未生效：" + str(data.get("message", "")),WARM)
        elif kind == "fg_skipped":
            # Driver interpolation was already on, so only scaling runs.
            self.note(str(data.get("reason", "")), WARM)
        elif kind == "scale_skipped":
            # Scaling could not enlarge a window already at monitor size. The
            # session continues with frame generation only.
            self._scale_skipped = True
            self.note("窗口已达到屏幕尺寸，本次只补帧，未做缩放。缩小游戏窗口可恢复缩放。",WARM)
        elif kind == "scale_restored":
            # The window shrank again, so scaling was restarted without a relaunch.
            self._scale_skipped = False
            self.note("窗口已缩小，正在恢复画面缩放。",ACCENT)
        elif kind == "resizing":
            self._clear_capture()
            title = "正在重启外置引擎" if data.get("requested") else "正在重新匹配窗口"
            self.status(title,data["reason"]+" 正在重新建立捕获和输出层。",WARM)
        elif kind == "source":
            self.source_size = f"{data['width']} × {data['height']}"
        elif kind == "generation_size":
            self.generation_size = (data["width"],data["height"])
            self._slider_text("flow")
        elif kind in ("scaling","verified"):
            if data.get("scaled_width"):
                source = data["width"], data["height"]
                scaled = data["scaled_width"], data["scaled_height"]
                self.source_size = f"{source[0]}×{source[1]} → {scaled[0]}×{scaled[1]}"
                if source == scaled:
                    self.source_size = f"{source[0]}×{source[1]} · 原尺寸"
            if data.get("worker_pid"):
                self.overlay_ids = (data["source_pid"], data["worker_pid"])
                self._show_overlay(data.get("overlay_loaded"))
                self.check_target.setEnabled(True)
            if kind == "scaling":
                self.status("画面缩放运行中",self.source_size,ACCENT)
                return
            self.timing.hide()
            self.monitor.setToolTip("")
            self.status("运行库已验证","正在等待第一组生成帧数据…",ACCENT)
        elif kind == "overlay" and self.overlay_ids:
            self._show_overlay(data["loaded"])
        elif kind=="desktop_overlay" and self.overlay_ids:
            self.desktop_info.setText({
                "above":"上次核对时 NVIDIA 桌面浮窗位于输出层上方。Alt + R 开关统计，Alt + Z 调整指标。",
                "pending":"正在调整外置输出层的位置…",
                "unverified":"暂时无法核对浮窗层级。请保持游戏前台，关闭挡住游戏的置顶窗口。",
                "blocked":"未能调整外置输出层。可试用下方的组件兼容开关。",
                "missing":"未检测到 NVIDIA 桌面浮窗。请在 NVIDIA App 启用叠加层，再按 Alt + R。",
                "other_screen":"NVIDIA 桌面浮窗和游戏位于不同显示器。"
            }[data["state"]])
        elif kind == "selection" and data["ids"] is self.overlay_ids:
            self.check_target.setEnabled(True)
            source = "测试窗口" if self.demo else "原神"
            self.selection.setText({
                "source":f"NVIDIA 最近选择了{source}，统计不包含外置引擎的生成帧。",
                "worker":"NVIDIA 最近选择了外置引擎，可在 Alt+Z 中核对实际读数。",
                "none":"NVIDIA 最近未指定统计进程，暂时无法确认帧率来源。",
                "other":"NVIDIA 最近选择了其他进程。请切回游戏后再检查。",
                "unknown":"未找到可用的 NVIDIA 统计记录。可查看外置计数器。"
            }[data["result"]])
        elif kind == "rates_reset":
            self.rates = self.instant = self.stats = None
            self.history.clear()
            self.clock_info.hide()
            self.last_rates = 0.
            self.buffering = False
            self._queue_hint()
            self._monitor()
        elif kind == "instant":
            self.instant = data
            self._monitor()
        elif kind == "rates":
            self.rates = {k:v for k,v in data.items() if k!="frames"}
            self.last_rates = time.monotonic()
            if (lossless_mode(self.settings) and data.get("fps") is not None
                    and data.get("base") is not None and
                    (not self.history or self.last_rates-self.history[-1].get("time",0)>=1)):
                self.history.append(dict(time=self.last_rates,input_fps=data["base"],output_fps=data["fps"]))
                del self.history[:-30]
            if "frames" not in data and data.get("fps") is None and data.get("base") is None:
                # Explicit metric shutdown. The once-a-second summary is still valid.
                self.rates = self.instant = None
            self._monitor()
        elif kind == "unavailable":
            if data["feature"] == "trace":
                self.trace_missing = True
                self._queue_hint()
            self.note("未取得请求的画面，将保留性能数据。" if data["feature"]=="proof" else
                      "逐帧数据不可用，1% Low 暂无读数。",WARM)
        elif kind == "latency":
            self.last_latency = time.monotonic()
            self.timing.setText(f"捕获至显示  {data['avg_ms']:.1f} ms    P95  {data['p95_ms']:.1f} ms")
            self.timing.show()
        elif kind == "stabilizer" and self.settings["queue"] == SMART_BUFFER:
            self.buffering = data["active"]
            self._queue_hint()
        elif kind=="motion_unavailable" and self.settings["guard"]:
            self.note("画面复查不可用，已保留大幅运动保护。",WARM)
        elif kind=="capture_control" and self.settings["guard"]:
            if engine.capture_pacing.enabled(self.settings):
                if data["relaxed"]:
                    self.guard_hint.setText("画面平稳，减少跳帧。检测到快速移动或监测中断时恢复画面保护。")
                elif data["reason"] in ("motion","mouse","turn"):
                    self.guard_hint.setText("检测到画面或鼠标移动，已恢复画面保护。")
                else:
                    self._guard_controls()
        elif kind == "guard" and self.settings["guard"]:
            self.last_guard = time.monotonic()
            self.guard_hint.setText(f"最近一次保护报告中，{data['pairs']} 对画面有 {data['protected']} 对跳过了补帧。")
        elif kind == "pacing":
            self.monitor.setToolTip(f"最近 {data['pairs']} 对画面中，{data['late']} 对迟到，"
                                    f"{data['dropped']} 对丢弃。跳过 {data['skipped']} 帧。")
        elif kind == "stats":
            self.last_stats = time.monotonic()
            self.stats = data
            self.history = (self.history+[data])[-30:]
            if data["generated"] and data["real"]:
                self.status("无声测试中" if self.demo else "帧生成运行中",
                            f"{self.source_size}  ·  已验证 DLSS-G 运行库",ACCENT)
            elif not data["real"]:
                self.status("等待画面","捕获已暂停，请还原目标窗口。",WARM)
            elif self.settings["guard"] and self.last_guard is not None and time.monotonic()-self.last_guard < 5:
                self.status("仅提交原始帧","最近触发过大幅运动保护，部分画面跳过了补帧。",WARM)
            elif self.settings["adaptive"]:
                self.status("自适应运行中","当前采样仅有原始帧，暂未提交生成帧。",WARM)
            elif self.settings["guard"]:
                self.status("仅提交原始帧","大幅运动保护或帧率限制都可能暂停补帧。",WARM)
            else:
                self.status("未检测到补帧","请检查刷新率限制和基础帧率。",WARM)
            self._monitor()
        elif kind=="warning":
            self.note(data["message"],WARM)
        elif kind=="sent":
            if data["settings"]==self.settings:
                self.timing.hide()
                self.monitor.setToolTip("")
                self.note("设置已保存并发送至引擎",ACCENT)

    def _poll(self):
        self.video.tick()
        if getattr(self,"_mode_lock",None)!=bool(self.session or self.video.session):
            self._mode_lock=bool(self.session or self.video.session)
            self._mode_buttons()
        if self.pending and self.pending[0].done():
            if not self._complete() and self.closing:
                self.closing = False
                self.setEnabled(True)
                if self._ask("配置未保存","仍要退出控制面板吗？"):
                    self.close()
                return
        for pipe in [self.events]+([self.session.events] if self.session else []):
            while not pipe.empty():
                self._handle(pipe.get_nowait())
        self.diagnostics.tick()
        self._update_hud()
        if (self.stats and time.monotonic()-self.last_stats>4 and self.session
                and not self.session.cancel.is_set()):
            self.stats = None
            self.history.clear()
            self.timing.hide()
            self.monitor.setToolTip("")
            self.status("等待画面","暂无新采样，请检查目标窗口。",WARM)
            self._monitor()
        if self.timing.isVisible() and time.monotonic()-self.last_latency>6:
            self.timing.hide()
        if self.closing and not self.session and not self.pending and not self.video.session:
            self.close()

    def closeEvent(self, event):
        if not self.closing:
            self.closing = True
            self.debounce.stop()
            self.video.shutdown()
            self.stop()
        if not self.pending and self.settings != self.store.current:
            self._save_snapshot()
        if self.session or self.pending or self.video.session:
            event.ignore()
            self.setEnabled(False)
            return
        self.poll.stop()
        self.hud.close()
        self.diagnostics.shutdown()
        self.writer.shutdown(wait=True)
        event.accept()


def main():
    ct.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FrameKite.Panel")
    app = QApplication(sys.argv[:1])
    style_app(app)
    window = Panel()
    window.show()
    app.exec()
    if window.restart:
        args = [str(ROOT / "FrameKite.exe")] if PORTABLE else [
            sys.executable, "-I", "-B", str(ROOT / "FrameKite.pyw")]
        subprocess.Popen(args, cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)


if __name__=="__main__":
    main()
