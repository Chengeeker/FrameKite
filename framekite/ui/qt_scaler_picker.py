"""Built-in MagpieFX spatial scaling library dialog.

Groups the vendored in-process MagpieFX v4 shaders by quality/speed with
balanced card layout, clearly separated from external engines (LSFG and
experimental temporal upscalers).
"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QGridLayout, QScrollArea, QWidget

from framekite import magpiefx
from framekite.ui.panel import box, button, dark_bar, label
from framekite.ui.qt_style import ACCENT, SUB, TEXT, WARM

_GROUPS = (
    ("quality", "画质优先", "神经网络 2× 超分，适合二次元与锐利文字"),
    ("balanced", "均衡推荐", "空间锐化与抗振铃插值，适用任意比例"),
    ("fast", "轻量高速", "低 GPU 开销，边缘清晰或柔和过渡"),
)

_CARD_STYLE = """
QFrame#fxCard {
  background-color: #21272c;
  border: 1px solid #30393e;
  border-radius: 10px;
}
QFrame#fxCard[selected="true"] {
  background-color: #1d3c33;
  border: 1px solid #57a98a;
}
QLabel#fxBadge {
  color: #93f8d3;
  background-color: #25483d;
  border-radius: 5px;
  padding: 2px 7px;
  font-size: 11px;
  font-weight: 600;
}
QLabel#fxTitle {
  color: #eff4f3;
  font-size: 14px;
  font-weight: 700;
}
QLabel#fxStatusOk {
  color: #72ebbf;
  background-color: #1e3d33;
  border-radius: 6px;
  padding: 3px 9px;
  font-size: 11px;
  font-weight: 600;
}
QLabel#fxStatusWarn {
  color: #ffdc9a;
  background-color: #3a3122;
  border-radius: 6px;
  padding: 3px 9px;
  font-size: 11px;
  font-weight: 600;
}
"""


class ScalerPickerDialog(QDialog):
    """Clean, categorized browser for the built-in MagpieFX shaders."""

    def __init__(self, parent, *, selected_id=None, on_select=None):
        super().__init__(parent)
        self.setObjectName("scalerLibrary")
        self.setWindowTitle("内置空间缩放库")
        self.setWindowModality(Qt.WindowModal)
        self.setStyleSheet(_CARD_STYLE)
        self._selected_id = selected_id
        self._on_select = on_select

        root = box(self, gap=12, margin=(22, 18, 22, 18))

        # Header row: title + runtime badge + close button
        head = box(horizontal=True, gap=10)
        head.addWidget(label("内置空间缩放库", "section"))
        ready = magpiefx.available()
        badge = label("内置 · 免下载" if ready else "待编译运行时")
        badge.setObjectName("fxStatusOk" if ready else "fxStatusWarn")
        head.addWidget(badge)
        head.addStretch(1)
        head.addWidget(button("关闭", self.reject, "compact"))
        root.addLayout(head)

        intro = label(
            "以下 7 个 MagpieFX 空间缩放着色器已直接内置在 FrameKite 中，通过 D3D11 进程内运行，无需下载或启动外部 Magpie。",
            "hint", True,
        )
        root.addWidget(intro)

        # Scrollable categorized card grid
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        body_widget = QWidget()
        body_widget.setObjectName("scrollBody")
        body = box(body_widget, gap=14, margin=(0, 4, 4, 4))

        for group_key, title, subtitle in _GROUPS:
            specs = [e for e in magpiefx.EFFECTS if e.group == group_key]
            if not specs:
                continue
            section = box(gap=7)
            sec_head = box(horizontal=True, gap=8)
            sec_title = label(title)
            sec_title.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 700;")
            sec_head.addWidget(sec_title)
            sec_head.addWidget(label(subtitle, "hint"))
            sec_head.addStretch(1)
            section.addLayout(sec_head)

            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            grid.setVerticalSpacing(10)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for idx, spec in enumerate(specs):
                card = self._build_card(spec)
                grid.addWidget(card, idx // 2, idx % 2)
            section.addLayout(grid)
            body.addLayout(section)

        body.addStretch(1)
        scroll.setWidget(body_widget)
        root.addWidget(scroll, 1)

        # Footer divider separating external engines clearly
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        root.addWidget(divider)

        footer = box(gap=3)
        footer_text = label(
            "外置组件说明：LSFG 帧生成依赖本机已安装的 Lossless Scaling（小黄鸭）；实验性时序超分（DLSS SR / FSR 4 / XeSS SR）仍需外部 Magpie 便携版。",
            "hint", True,
        )
        footer_text.setStyleSheet(f"color: {SUB}; font-size: 11.5px;")
        footer.addWidget(footer_text)
        root.addLayout(footer)

        self.resize(620, 560)
        self.setMinimumSize(520, 440)
        dark_bar(self)

    def _build_card(self, spec: magpiefx.EffectSpec) -> QFrame:
        selected = spec.id == self._selected_id
        card = QFrame()
        card.setObjectName("fxCard")
        card.setProperty("selected", "true" if selected else "false")
        layout = box(card, gap=6, margin=(14, 12, 14, 12))

        top = box(horizontal=True, gap=8)
        title = label(spec.label)
        title.setObjectName("fxTitle")
        top.addWidget(title)
        pill = label(f"{spec.fixed_scale}×" if spec.fixed_scale else "任意比例")
        pill.setObjectName("fxBadge")
        top.addWidget(pill)
        top.addStretch(1)
        if selected:
            mark = label("当前")
            mark.setStyleSheet(f"color: {ACCENT}; font-size: 11px; font-weight: 700;")
            top.addWidget(mark)
        layout.addLayout(top)

        desc = label(spec.summary, "hint", True)
        layout.addWidget(desc)

        if self._on_select is not None:
            action = button("已选中" if selected else "选用此效果", lambda s=spec.id: self._pick(s), "compact")
            action.setEnabled(not selected)
            layout.addWidget(action, 0, Qt.AlignLeft)
        else:
            status_note = label("已内置着色器" if magpiefx.effect_path(spec.id).is_file() else "文件缺失", "hint")
            status_note.setStyleSheet(f"color: {ACCENT if magpiefx.effect_path(spec.id).is_file() else WARM}; font-size: 11px;")
            layout.addWidget(status_note)
        return card

    def _pick(self, effect_id: str) -> None:
        if self._on_select is not None:
            self._on_select(effect_id)
        self.accept()
