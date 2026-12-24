"""The advanced page: opt-in features that modify the running game process.

Two groups live here and both are off until the user turns them on:

* 帧率与画面 — the frame-rate helper and the camera/visual switches derived
  from FufuLauncher's UnlockerIsland plugin;
* 游戏内工具 — the remaining in-game feature pack, grouped the way the
  original plugin's configuration groups them.

Direct launch is intentionally *not* here: it is an ordinary shortcut and is
shown on the main panel.
"""
from functools import partial

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from framekite import game_tools
from framekite.advanced import FPS_MAX, FPS_MIN
from framekite.ui.panel import box, button, dark_bar, label, paint_label
from framekite.ui.qt_style import ACCENT, BACK, ERROR, SUB, Switch, TEXT, WARM

CONFIRM = (
    "这些功能会向原神进程写入内存或加载组件。\n\n"
    "《原神》用户协议不允许第三方程序修改游戏数据，使用后可能存在账号风险。\n"
    "游戏更新后组件也可能失效，需要等待适配。\n\n"
    "确认自己承担这些风险后再开启。"
)

COLORS = ("白", "红", "蓝", "黄", "紫", "青", "橙", "绿")


class Section(QWidget):
    """A titled card: heading, optional caption and a vertical body."""

    def __init__(self, title, caption=""):
        super().__init__()
        self.setObjectName("card")
        layout = box(self, gap=10, margin=(18, 14, 18, 16))
        head = label(title, "section")
        layout.addWidget(head)
        if caption:
            layout.addWidget(label(caption, "hint", True))
        self.body = box(gap=8)
        layout.addLayout(self.body)

    def add(self, widget):
        self.body.addWidget(widget)
        return widget


class Row(QWidget):
    """A switch with a short one-line hint underneath, like the main panel."""

    def __init__(self, switch, hint="", *, indent=0):
        super().__init__()
        layout = box(self, gap=2, margin=(indent, 2, 0, 2))
        layout.addWidget(switch)
        if hint:
            layout.addWidget(label(hint, "hint", True))
        self.switch = switch


class NumberField(QLineEdit):
    def __init__(self, value, width=76):
        super().__init__(str(value))
        self.setFixedWidth(width)
        self.setAlignment(Qt.AlignRight)
        self.setAccessibleName("数值")


class AdvancedDialog(QDialog):
    def __init__(self, parent, store):
        super().__init__(parent)
        self.store = store
        self.panel = parent
        self.setWindowTitle("高级功能")
        self.setMinimumSize(620, 560)
        self.resize(700, 700)
        self._widgets = {}
        self._build()
        self._sync()
        self._show_tab(0)

    # ------------------------------------------------------------------ build
    def _build(self):
        root = box(self, gap=10, margin=(0, 0, 0, 0))
        head = box(gap=6, margin=(24, 20, 24, 4))
        head.addWidget(label("高级功能", "brand"))
        head.addWidget(label("这些选项会修改游戏进程，默认关闭。请确认自己了解风险。", "hint", True))
        root.addLayout(head)

        tabs = box(horizontal=True, gap=8, margin=(24, 4, 24, 4))
        self.tab_buttons = {}
        for index, title in enumerate(("帧率与相机", "画面与隐私", "操作与便利")):
            item = button(title, partial(self._show_tab, index), "tab")
            item.setCheckable(True)
            tabs.addWidget(item)
            self.tab_buttons[index] = item
        root.addLayout(tabs)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollBody")
        self.pages = QVBoxLayout(content)
        self.pages.setContentsMargins(24, 4, 24, 4)
        self.pages.setSpacing(12)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        self.scroll = scroll
        self._tabs = []
        self._page(0, self._page_rates())
        self._page(1, self._page_visuals())
        self._page(2, self._page_convenience())

        foot = box(horizontal=True, gap=10, margin=(24, 6, 24, 16))
        self.status = label("", "hint", True)
        self.status.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        foot.addWidget(self.status, 1)
        self.close_button = button("关闭", self.accept, "compact")
        foot.addWidget(self.close_button)
        root.addLayout(foot)
        for field in (self.fov_value, self.camera_max, self.free_speed, self.free_sprint,
                      self.free_sens, self.render_scale, *self.offset_fields.values()):
            field.editingFinished.connect(self._number_changed)
        dark_bar(self)

    def _number_changed(self):
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._failed(exc)

    def _page(self, index, widgets):
        page = QWidget()
        layout = box(page, gap=12, margin=(0, 0, 0, 0))
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch(1)
        self.pages.addWidget(page)
        self._tabs.append(page)
        if index:
            page.hide()

    def _show_tab(self, index):
        for i, page in enumerate(self._tabs):
            page.setVisible(i == index)
            self.tab_buttons[i].setChecked(i == index)
        self.scroll.verticalScrollBar().setValue(0)

    # ------------------------------------------------------------- page rates
    def _page_rates(self):
        card = Section("帧率", "由 FrameKite 写入游戏内的帧率上限，独立于补帧和缩放。")
        card.add(Row(self._switch("vsync_override", "关闭垂直同步"),
                     "让游戏不再跟随显示器刷新率等待。高刷新率屏幕可减少画面撕裂以外的上限。"))
        switch = Switch("调整游戏帧率上限")
        switch.setChecked(self.store.framecap)
        switch.toggled.connect(self._fps_toggled)
        self.fps_switch = switch
        card.add(Row(switch, "开启后，游戏原生的 60 帧上限会替换为下面的数值。"))
        row = box(horizontal=True, gap=8)
        row.addSpacing(2)
        row.addWidget(label("目标帧率"))
        self.fps_limit = NumberField(self.store.fps_limit)
        self.fps_limit.setAccessibleName("目标帧率")
        row.addWidget(self.fps_limit)
        row.addWidget(label(f"FPS（{FPS_MIN}～{FPS_MAX}）", "hint"))
        row.addStretch(1)
        card.body.addLayout(row)
        self.fps_hint = label("", "hint", True)
        card.body.addWidget(self.fps_hint)
        self.fps_limit.editingFinished.connect(self._fps_limit_changed)
        self._fps_card = card

        camera = Section("视场角与镜头",
                         "调整游戏内相机。部分选项在过场、瞄准或对话时会自动暂停，避免影响判定。")
        fov = self._switch("fov_override", "解锁视场角")
        camera.add(Row(fov, "把游戏强制设置的视场角改成下面的数值。默认 45°。"))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("视场角"))
        self.fov_value = NumberField(int(self.store.tools["fov_value"]), 76)
        self.fov_value.setAccessibleName("视场角")
        row.addWidget(self.fov_value)
        row.addWidget(label("度（20～160）", "hint"))
        row.addStretch(1)
        camera.body.addLayout(row)
        camera.add(Row(self._switch("fov_limit_check", "瞄准时保持原视场角"),
                       "开镜或瞄准时游戏会压低视场角，保留这个行为，避免准星附近变形。"))
        for key, title, hint in (
                ("camera_smooth", "关闭镜头平滑", "去掉水平转镜的平滑延迟，镜头跟手更快。"),
                ("camera_blend", "关闭镜头混合", "去掉视角切换时的过渡混合，转镜更干脆。"),
                ("camera_collision", "关闭镜头碰撞", "镜头不再被墙体推开，近距离贴墙时不会突然拉近。")):
            camera.add(Row(self._switch(key, title), hint))
        camera.add(Row(self._switch("camera_distance", "解除相机最大距离"),
                       "允许镜头拉得更远。下方的上限只在开启后生效。"))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("最大距离"))
        self.camera_max = NumberField(int(self.store.tools["camera_max_distance"]), 76)
        row.addWidget(self.camera_max)
        row.addWidget(label("（6～100）", "hint"))
        row.addStretch(1)
        camera.body.addLayout(row)
        camera.add(Row(self._switch("camera_offset", "相机偏移"),
                       "按一下下方按键切换，把镜头向指定方向平移。只在普通大世界探索时生效。"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        self.offset_fields = {}
        for col, (key, name) in enumerate((("camera_offset_x", "左右 X"), ("camera_offset_y", "高度 Y"),
                                           ("camera_offset_z", "前后 Z"))):
            grid.addWidget(label(name, "hint"), 0, col)
            field = NumberField(self.store.tools[key], 72)
            field.setAccessibleName(name)
            grid.addWidget(field, 1, col)
            self.offset_fields[key] = field
        camera.body.addLayout(grid)
        camera.body.addWidget(label("范围 -5.0～5.0，正负方向以游戏内实际效果为准。", "hint", True))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("切换按键"))
        self.offset_key = self._key_combo(self.store.tools["camera_offset_key"])
        row.addWidget(self.offset_key)
        row.addStretch(1)
        camera.body.addLayout(row)

        free = Section("自由相机", "解锁后可用插入键开关自由飞行，删除键锁定当前视角。")
        free.add(Row(self._switch("free_cam", "启用自由相机"),
                     "开启后可在游戏内按 Insert 切换。会拦截移动按键，退出游戏后恢复。"))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("飞行速度"))
        self.free_speed = NumberField(self.store.tools["free_cam_speed"], 72)
        row.addWidget(self.free_speed)
        row.addWidget(label("冲刺倍率"))
        self.free_sprint = NumberField(self.store.tools["free_cam_sprint"], 64)
        row.addWidget(self.free_sprint)
        row.addWidget(label("鼠标灵敏度"))
        self.free_sens = NumberField(self.store.tools["free_cam_sensitivity"], 64)
        row.addWidget(self.free_sens)
        row.addStretch(1)
        free.body.addLayout(row)
        return [card, camera, free]

    # ----------------------------------------------------------- page visuals
    def _page_visuals(self):
        privacy = Section("界面与隐私", "隐藏本机画面上的部分元素。不会改变服务器记录，也不会对其他玩家隐藏。")
        for key, title, hint in (
                ("hide_uid", "隐藏右下角 UID", "只隐藏游戏画面里的 UID 水印，不影响账号本身。"),
                ("hide_main_ui", "隐藏主界面", "隐藏血量、小地图等主界面元素，拍照时有用。"),
                ("hide_quest_banner", "隐藏任务横幅", "任务更新时不再弹出横幅提示。"),
                ("hide_profile_uid", "隐藏个人主页 UID", "打开自己的个人主页时隐藏 UID。"),
                ("hide_profile_birthday", "隐藏个人主页生日", "打开自己的个人主页时隐藏生日。"),
                ("hide_damage_text", "隐藏伤害数字", "战斗中不再显示跳出的伤害数字。"),
                ("system_cursor", "使用系统鼠标指针", "把游戏内自定义指针换成 Windows 默认箭头。")):
            privacy.add(Row(self._switch(key, title), hint))

        scene = Section("画面效果", "调整游戏自身的渲染效果。与 FrameKite 的补帧、缩放互不影响。")
        scene.add(Row(self._switch("anti_censor", "关闭剧情服装遮挡"),
                      "国服剧情里角色服装被遮挡时显示原本造型。只改变本机显示，不修改服务器数据。"))
        scene.add(Row(self._switch("disable_fog", "关闭雾效"),
                      "去掉远处的雾气和体积雾，远景更清晰，但可能影响氛围。"))
        scene.add(Row(self._switch("disable_character_fade", "关闭角色渐隐"),
                      "镜头贴近角色时不再把角色淡出。"))
        scene.add(Row(self._switch("underwater_mask", "关闭水下遮罩"),
                      "去掉水下画面的蓝色滤镜和扭曲遮罩。"))
        scene.add(Row(self._switch("rainbow_damage", "伤害数字彩虹色"),
                      "把不同伤害类型的数字改成循环彩虹色，仅改变颜色显示。"))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("颜色模式"))
        self.rainbow_mode = QComboBox()
        self.rainbow_mode.addItems(("循环变色", "固定颜色"))
        self.rainbow_mode.setCurrentIndex(self.store.tools["rainbow_mode"])
        row.addWidget(self.rainbow_mode)
        self.rainbow_color = QComboBox()
        self.rainbow_color.addItems(COLORS)
        self.rainbow_color.setCurrentIndex(self.store.tools["rainbow_color"])
        row.addWidget(self.rainbow_color)
        row.addStretch(1)
        scene.body.addLayout(row)
        self._widgets["rainbow_mode"] = self.rainbow_mode
        self._widgets["rainbow_color"] = self.rainbow_color
        self.rainbow_mode.currentIndexChanged.connect(self._rainbow_changed)
        self.rainbow_color.currentIndexChanged.connect(self._rainbow_changed)

        scene.add(Row(self._switch("hide_grass", "隐藏草木"),
                      "只隐藏野外的花草，保留树木与建筑。"))
        scene.add(Row(self._switch("hide_grass_all", "隐藏所有草木（更彻底）"),
                      "隐藏任何名字里带 Grass 的物件，范围比上一项大。"))
        scene.add(Row(self._switch("low_render_scale", "降低渲染分辨率"),
                      "把游戏内部渲染分辨率调到下面的比例，再由游戏放大。能减轻显卡负担，画面会变软。"))
        row = box(horizontal=True, gap=8)
        row.addWidget(label("渲染比例"))
        self.render_scale = NumberField(self.store.tools["render_scale"], 72)
        row.addWidget(self.render_scale)
        row.addWidget(label("倍（0.01～3.00，1.00 为原始分辨率）", "hint"))
        row.addStretch(1)
        scene.body.addLayout(row)
        scene.add(Row(self._switch("paimon_follow", "派蒙跟随"),
                      "让派蒙重新跟随在角色身旁。需要游戏允许召唤派蒙的场景。"))
        return [privacy, scene]

    # -------------------------------------------------------- page convenience
    def _page_convenience(self):
        tools = Section("操作与效率", "来自芙芙启动器注入插件的快捷操作。默认关闭，按需打开。")
        tools.add(Row(self._switch("clock_speedup", "跳过合成时钟动画"),
                      "合成时点确定后直接跳过等待动画，不改变合成结果。"))
        tools.add(Row(self._switch("auto_cook", "自动烹饪"),
                      "在大世界按 F10 触发一次自动烹饪流程。"))
        tools.add(Row(self._switch("auto_expedition", "自动派遣"),
                      "在大世界按 F9 触发一次自动探索派遣流程。"))
        tools.add(Row(self._switch("redirect_craft", "合成按钮直接打开合成台"),
                      "把合成按钮重定向到合成页面，省去先和 NPC 对话。"))
        tools.add(Row(self._switch("remove_team_anim", "移除队伍切换动画"),
                      "切换队伍时不再等待过场动画，直接完成。"))
        tools.add(Row(self._switch("domain_map", "秘境中打开地图"),
                      "允许在秘境内部打开大地图，原本这里会禁止打开。"))
        tools.add(Row(self._switch("touch_screen", "触屏模式"),
                      "模拟手机触屏输入，适合触控屏或远程串流。鼠标键盘操作可能被改写。"))

        resin = Section("树脂选项过滤",
                        "自动领取或合成时，只保留你勾选的树脂种类，未勾选的不会出现在选择列表里。")
        for key, title in (("resin_000106", "原粹树脂"), ("resin_000201", "原粹树脂（备用条目）"),
                           ("resin_107009", "须臾树脂"), ("resin_107012", "脆弱树脂"),
                           ("resin_220007", "浓缩树脂")):
            resin.add(Row(self._switch(key, title), indent=0))

        title = Section("窗口标题", "把游戏窗口标题改成自定义文字，只影响本机窗口显示。")
        title.add(Row(self._switch("custom_title", "自定义窗口标题"), ""))
        self.custom_title = QLineEdit(self.store.tools["custom_title_text"])
        self.custom_title.setMaxLength(31)
        self.custom_title.setAccessibleName("窗口标题文字")
        self.custom_title.editingFinished.connect(self._title_changed)
        title.body.addWidget(self.custom_title)
        return [tools, resin, title]

    def _title_changed(self):
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._failed(exc)

    # -------------------------------------------------------------- factories
    def _switch(self, key, title, *, invert=False):
        """Register a Switch bound to `key`.

        `invert=True` means the stored value is the logical opposite of the
        switch being on (the three "keep vanilla behaviour" options).
        """
        stored = self.store.tools.get(key, game_tools.DEFAULTS[key])
        switch = Switch(title)
        switch.setChecked(not stored if invert else bool(stored))
        self._widgets[key] = (switch, invert)
        switch.toggled.connect(partial(self._toggled, key))
        return switch

    def _key_combo(self, value):
        combo = QComboBox()
        for vk, name in ((0x24, "Home"), (0x23, "End"), (0x7B, "F12"), (0x76, "F7")):
            combo.addItem(name, vk)
        index = combo.findData(value)
        combo.setCurrentIndex(index if index >= 0 else 0)
        self._offset_key_combo = combo
        combo.currentIndexChanged.connect(lambda _i=0: self._commit_current())
        return combo

    # ---------------------------------------------------------------- changes
    def _failed(self, exc):
        paint_label(self.status, str(exc), WARM)

    def _toggled(self, key, _checked=False):
        try:
            self._commit_current()
        except ValueError as exc:
            # A pending numeric field may be invalid. Persist the switch the
            # user just moved using the stored numbers, and keep the warning.
            try:
                self._commit_current(ignore_numbers=True)
            except (OSError, ValueError):
                pass
            self._failed(exc)
        except OSError as exc:
            self._failed(exc)

    def _combo_changed(self, key, _index=0):
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._failed(exc)

    def _rainbow_changed(self, _index=0):
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._failed(exc)

    def _fps_toggled(self, on):
        if on and not self.store.framecap:
            answer = QMessageBox.warning(self, "确认启用帧率上限", CONFIRM,
                                         QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                self._sync()
                return
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._sync()
            paint_label(self.status, str(exc), WARM)

    def _fps_limit_changed(self):
        try:
            self._commit_current()
        except (OSError, ValueError) as exc:
            self._failed(exc)

    def _fps_value(self):
        text = self.fps_limit.text().strip()
        if not text.isdigit() or not FPS_MIN <= int(text) <= FPS_MAX:
            raise ValueError(f"请输入 {FPS_MIN} 到 {FPS_MAX} 之间的整数。")
        return int(text)

    def _collect(self, *, ignore_numbers=False):
        values = dict(self.store.tools)
        for key, widget in self._widgets.items():
            if isinstance(widget, tuple):
                switch, invert = widget
                values[key] = (not switch.isChecked()) if invert else bool(switch.isChecked())
        def number(field, label):
            text = field.text().strip()
            try:
                return float(text)
            except ValueError:
                raise ValueError(f"{label} 需要填写数字。") from None
        if not ignore_numbers:
            for key, field in self.offset_fields.items():
                values[key] = number(field, {"camera_offset_x": "左右偏移", "camera_offset_y": "高度偏移",
                                             "camera_offset_z": "前后偏移"}[key])
            for key, field, label in (("camera_max_distance", self.camera_max, "最大距离"),
                                      ("free_cam_speed", self.free_speed, "飞行速度"),
                                      ("free_cam_sprint", self.free_sprint, "冲刺倍率"),
                                      ("free_cam_sensitivity", self.free_sens, "鼠标灵敏度"),
                                      ("render_scale", self.render_scale, "渲染比例")):
                values[key] = number(field, label)
            values["camera_offset_key"] = int(self.offset_key.currentData())
            values["fov_value"] = number(self.fov_value, "视场角")
        values["custom_title_text"] = self.custom_title.text().strip() or "原神"
        values["rainbow_mode"] = self.rainbow_mode.currentIndex()
        values["rainbow_color"] = self.rainbow_color.currentIndex()
        return game_tools.validate(values)

    def _commit_current(self, *, ignore_numbers=False):
        if not self.store.activated:
            return
        values = self._collect(ignore_numbers=ignore_numbers)
        # Frame limit is owned by FrameCap; the tools' own fps override stays off.
        values["fps_override"] = False
        want_fps = self.fps_switch.isChecked()
        if want_fps:
            limit = self._fps_value()
            self.store.set_framecap(True, limit)
        elif self.store.framecap:
            self.store.set_framecap(False)
        self.store.set_gametools(game_tools.enabled(values), values)
        self._sync()

    # ------------------------------------------------------------- refresh UI
    def _sync(self):
        tools = self.store.tools
        for key, widget in self._widgets.items():
            if isinstance(widget, tuple):
                switch, invert = widget
                stored = bool(tools.get(key, game_tools.DEFAULTS[key]))
                with QSignalBlocker(switch):
                    switch.setChecked((not stored) if invert else stored)
            elif isinstance(widget, QComboBox):
                value = tools.get(key, game_tools.DEFAULTS[key])
                index = widget.findData(value)
                with QSignalBlocker(widget):
                    widget.setCurrentIndex(index if index >= 0 else int(value))
        with QSignalBlocker(self.fps_switch):
            self.fps_switch.setChecked(self.store.framecap)
        for widget, text in ((self.fps_limit, str(self.store.fps_limit)),
                             (self.fov_value, f"{tools['fov_value']:g}"),
                             (self.camera_max, f"{tools['camera_max_distance']:g}"),
                             (self.offset_fields["camera_offset_x"], f"{tools['camera_offset_x']:g}"),
                             (self.offset_fields["camera_offset_y"], f"{tools['camera_offset_y']:g}"),
                             (self.offset_fields["camera_offset_z"], f"{tools['camera_offset_z']:g}"),
                             (self.free_speed, f"{tools['free_cam_speed']:g}"),
                             (self.free_sprint, f"{tools['free_cam_sprint']:g}"),
                             (self.free_sens, f"{tools['free_cam_sensitivity']:g}"),
                             (self.render_scale, f"{tools['render_scale']:g}"),
                             (self.custom_title, tools["custom_title_text"])):
            with QSignalBlocker(widget):
                widget.setText(text)
        with QSignalBlocker(self.rainbow_mode):
            self.rainbow_mode.setCurrentIndex(tools["rainbow_mode"])
        with QSignalBlocker(self.rainbow_color):
            self.rainbow_color.setCurrentIndex(tools["rainbow_color"])
        enabled = self.store.activated
        self._enable_all(self, enabled)
        self._refresh_status()

    def _enable_all(self, widget, enabled):
        # Toggle switches stay usable once unlocked; numeric editors follow
        # their switch so the dialog reads cleanly.
        for child in widget.findChildren(QWidget):
            if isinstance(child, Switch):
                child.setEnabled(enabled)
        self.fps_switch.setEnabled(enabled)
        self.fps_limit.setEnabled(enabled and self.fps_switch.isChecked())
        self.fov_value.setEnabled(enabled and self.store.tools["fov_override"])
        self.camera_max.setEnabled(enabled and self.store.tools["camera_distance"])
        self.render_scale.setEnabled(enabled and self.store.tools["low_render_scale"])
        for field in self.offset_fields.values():
            field.setEnabled(enabled and self.store.tools["camera_offset"])
        self.offset_key.setEnabled(enabled and self.store.tools["camera_offset"])
        self.custom_title.setEnabled(enabled and self.store.tools["custom_title"])
        self.free_speed.setEnabled(enabled and self.store.tools["free_cam"])
        self.free_sprint.setEnabled(enabled and self.store.tools["free_cam"])
        self.free_sens.setEnabled(enabled and self.store.tools["free_cam"])
        self.rainbow_color.setEnabled(enabled and self.store.tools["rainbow_mode"] == 1)

    def _refresh_status(self):
        if not self.store.activated:
            paint_label(self.status, "高级功能尚未启用。请先在「关于与支持 → 关于应用」连点版本号 7 次。", WARM)
            return
        if self.store.warning:
            paint_label(self.status, self.store.warning, WARM)
            return
        if self.store.framecap:
            paint_label(self.status, f"帧率上限已启用为 {self.store.fps_limit} FPS。启动游戏后会自动应用。", ACCENT)
        elif self.store.gametools and game_tools.enabled(self.store.tools):
            paint_label(self.status, "游戏内工具已开启，下次连接或启动游戏时载入。", ACCENT)
        else:
            paint_label(self.status, "已启用高级功能。开启任意一项后，会在下次连接游戏时载入。", SUB)
