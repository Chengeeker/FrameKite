"""Release checks run only while requested. All documents are bundled with the app."""
from functools import partial
from queue import Empty, SimpleQueue
from threading import Thread
from urllib.parse import quote

from framekite.advanced import ADVANCED_TAPS, Advanced
from framekite import PORTABLE, ROOT, updates
from framekite.ui.panel import APP_NAME, box, button, dark_bar, label
from framekite.ui.qt_style import ACCENT, mark
from framekite.version import BUILD, VERSION
from PySide6.QtCore import QByteArray, Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QDesktopServices, QTextBlockFormat, QTextCharFormat,
                           QTextCursor, QTextDocument)
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFrame, QLineEdit, QListWidget,
                               QListWidgetItem, QSizePolicy, QTextBrowser)


def version_text(version, build):
    return f"{version}（{build if build is not None else '构建号未提供'}）"


def centered(text, kind=""):
    item = label(text, kind)
    item.setAlignment(Qt.AlignCenter)
    return item


class About(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("关于应用")
        self.setMinimumWidth(342)
        layout = box(self, gap=9, margin=(26, 22, 26, 22))
        icon = centered("")
        image = mark(112)
        image.setDevicePixelRatio(2)
        icon.setPixmap(image)
        layout.addWidget(icon)
        layout.addWidget(centered(APP_NAME, "brand"))
        # A plain label stays quiet for normal use, but counting taps on the
        # version line is the conventional way to expose an advanced page.
        self.version = centered(version_text(VERSION, BUILD), "value")
        self.version.setCursor(Qt.PointingHandCursor)
        self.taps = 0
        self.version.mousePressEvent = self._tap
        layout.addWidget(self.version)
        layout.addWidget(centered("Windows x64  ·  " + ("便携版" if PORTABLE else "源码版"), "hint"))
        layout.addSpacing(6)
        layout.addWidget(centered("Chengeeker（个人开发者）"))
        layout.addWidget(centered("GPL-3.0-only", "hint"))
        layout.addSpacing(8)
        layout.addWidget(button("关闭", self.accept))
        dark_bar(self)

    def _tap(self, event):
        """Count presses on the version line; unlock the advanced page on the 7th."""
        from PySide6.QtCore import QEvent
        if event.type() != QEvent.MouseButtonPress or event.button() != Qt.LeftButton:
            return
        self.taps += 1
        if self.taps >= ADVANCED_TAPS:
            self.taps = 0
            self._unlock()
            self.accept()

    def _unlock(self):
        """Persist the unlock and open the advanced page on the parent panel."""
        try:
            Advanced().unlock()
        except (OSError, ValueError):
            return
        open_page = getattr(self.parent(), "open_advanced", None)
        if callable(open_page):
            open_page()


def _query(preview, inbox):
    # The background thread holds no Qt objects, even if the dialog is closed mid-request.
    try:
        result = updates.check(preview, VERSION, BUILD)
    except Exception:
        # Never leave the retry button disabled if the platform's network stack fails.
        result = updates.Result("检查失败")
    inbox.put(result)


class UpdateDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setAccessibleName("检查更新")
        self.setMinimumWidth(398)
        self.preview = updates.load_channel()
        self.started = False
        self.inbox = None
        self.timer = QTimer(self, interval=60)
        self.timer.timeout.connect(self._receive)
        body = box(self, gap=14, margin=(24, 22, 24, 22))
        body.addWidget(centered("检查更新", "brand"))
        body.addSpacing(2)
        for key, value in (("当前版本", version_text(VERSION, BUILD)), ("检查结果", "尚未检查")):
            row = box(horizontal=True, gap=14)
            self.caption = label(key)
            self.value = label(value, wrap=True)
            self.value.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
            row.addWidget(self.caption)
            row.addWidget(self.value, 1)
            body.addLayout(row)
        body.addSpacing(2)
        choices = QFrame()
        choices.setObjectName("channels")
        choices.setStyleSheet(
            "QFrame#channels {background:#252c30; border-radius:12px}"
            "QPushButton#mode:checked {background:#72ebbf; color:#07392b}"
            "QPushButton#mode:focus:!checked {border-color:#708683}")
        channel_row = box(choices, horizontal=True, gap=4, margin=(3, 3, 3, 3))
        self.channels = QButtonGroup(self)
        for preview, name in enumerate(("正式版", "预发行版")):
            choice = button(name, partial(self.select, bool(preview)), "mode")
            choice.setCheckable(True)
            self.channels.addButton(choice, preview)
            choice.setChecked(bool(preview) == self.preview)
            channel_row.addWidget(choice, 1)
        body.addWidget(choices)
        self.download = button("下载更新", self.open_release, "start")
        self.download.setStyleSheet("QPushButton#start { min-height:44px; font-size:15px }")
        self.download.hide()
        body.addWidget(self.download)
        foot = box(horizontal=True, gap=12)
        self.close_button = button("关闭", self.reject)
        self.manual = button("检查更新", self.check, "tab")
        self.manual.setStyleSheet(
            "QPushButton#tab:enabled {background:#255543; color:#93f8d2}"
            "QPushButton#tab:hover {background:#306952}")
        foot.addWidget(self.close_button, 1)
        foot.addWidget(self.manual, 1)
        body.addLayout(foot)
        self.url = ""
        dark_bar(self)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.started:
            self.started = True
            self.check()

    def done(self, result):
        self.timer.stop()
        self.inbox = None
        self.started = False
        super().done(result)

    def _status(self, text):
        self.url = ""
        self.download.hide()
        self.caption.setText("检查结果")
        self.value.setText(text)
        self.manual.setEnabled(self.inbox is None)
        self.adjustSize()

    def select(self, preview):
        if preview == self.preview:
            return
        # Dropping the inbox also discards stale replies after switching back.
        self.inbox = None
        self.timer.stop()
        try:
            updates.save_channel(preview)
        except OSError:
            self.channels.button(int(self.preview)).setChecked(True)
            self._status("无法保存通道")
            return
        self.preview = preview
        self._status("尚未检查")

    def check(self):
        if self.inbox is not None:
            return
        self.inbox = SimpleQueue()
        self._status("正在检查…")
        Thread(target=_query, args=(self.preview, self.inbox), name="release-check", daemon=True).start()
        self.timer.start()

    def _receive(self):
        if self.inbox is None:
            return
        try:
            result = self.inbox.get_nowait()
        except Empty:
            return
        self.inbox = None
        self.timer.stop()
        self._status(result.status)
        if result.url:
            self.caption.setText("最新版本")
            self.value.setText(version_text(result.version, result.build))
            self.url = result.url
            self.download.setText("下载更新" if result.direct else "查看发行页")
            self.download.show()
            self.adjustSize()

    def open_release(self):
        if self.url and not QDesktopServices.openUrl(QUrl(self.url)):
            self._status("无法打开浏览器")


def license_files():
    """Keep the shipped directory structure, including extensionless upstream notices."""
    yield "项目与第三方声明", "docs/THIRD_PARTY_NOTICES.md"
    yield "FrameKite · GPL-3.0-only", "LICENSE"
    if PORTABLE:
        yield "Python · 运行时", "app/runtime/LICENSE.txt"
        yield "Interpolate-it · 适配库", "app/video/LICENSE.txt"
    for path in sorted((ROOT / "docs/licenses").rglob("*")):
        name = path.name.lower()
        if name.startswith("licensewizard") or name == "licensepage.ini" or not path.is_file():
            continue
        if not (name.startswith(("license", "copying", "copyright", "notice")) or
                name in ("qt_attribution.json", "attribution.json", "credits.txt") or
                path.parent.name == "LICENSES" or path.parent == ROOT / "docs/licenses"):
            continue
        entry = path.relative_to(ROOT).as_posix()
        title = entry.removeprefix("docs/licenses/").removesuffix(".txt")
        yield title, entry


class TextView(QTextBrowser):
    """Show bundled text only. External sites require a deliberate link click."""
    def loadResource(self, kind, url):
        return QByteArray()

    def markdown(self, source):
        doc = self.document()
        options = QTextDocument.MarkdownFeature
        doc.setMarkdown(source, options.MarkdownDialectGitHub | options.MarkdownNoHTML)
        # The default Markdown importer uses compact paragraphs and blue-on-black links.
        link = QTextCharFormat()
        link.setForeground(QColor(ACCENT))
        link.setFontUnderline(True)
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        block = doc.begin()
        while block.isValid():
            fmt = block.blockFormat()
            heading = fmt.headingLevel()
            cursor.setPosition(block.position())
            in_table = cursor.currentTable() is not None
            fmt.setTopMargin(14 if heading and block.position() else 0)
            fmt.setBottomMargin(2 if in_table else 8)
            fmt.setLineHeight(116 if heading else 140, QTextBlockFormat.ProportionalHeight.value)
            cursor.setBlockFormat(fmt)
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                if fragment.charFormat().isAnchor():
                    cursor.setPosition(fragment.position())
                    cursor.setPosition(fragment.position()+fragment.length(), QTextCursor.KeepAnchor)
                    cursor.mergeCharFormat(link)
                fragments += 1
            block = block.next()
        cursor.endEditBlock()


class Reader(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title + " · " + APP_NAME)
        size = self.screen().availableGeometry()
        privacy = title == "隐私政策"
        self.resize(min(720 if privacy else 980, size.width()-48), min(680, size.height()-76))
        self.setMinimumSize(410 if privacy else 570, 330)
        body = box(self, gap=15, margin=(22, 18, 22, 18))
        columns = box(horizontal=True, gap=16)
        body.addLayout(columns, 1)
        self.text = TextView()
        self.text.setAccessibleName(title)
        self.text.setOpenLinks(False)
        self.text.setOpenExternalLinks(False)
        self.text.anchorClicked.connect(self._link)
        self.text.setStyleSheet("QTextBrowser {background:#20262a; border:0; border-radius:12px;"
                                "padding:12px; selection-background-color:#255543}")
        self.text.document().setDocumentMargin(6)
        self.list = None
        if not privacy:
            side = box(gap=10)
            self.search = QLineEdit()
            self.search.setPlaceholderText("搜索许可与组件")
            self.search.setAccessibleName("搜索许可与组件")
            side.addWidget(self.search)
            self.list = QListWidget()
            self.list.setAccessibleName("许可原文")
            self.list.setStyleSheet(
                "QListWidget {background:transparent; border:none; outline:0}"
                "QListWidget::item {padding:9px 7px; border-radius:8px}"
                "QListWidget::item:hover {background:#2b3137}"
                "QListWidget::item:selected {background:#255543; color:#93f8d2}")
            self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.list.setTextElideMode(Qt.ElideMiddle)
            for name, path in license_files():
                item = QListWidgetItem(name, self.list)
                item.setToolTip(path)
                item.setData(Qt.UserRole, path)
            side.addWidget(self.list)
            self.search.textChanged.connect(self.filter)
            self.list.currentItemChanged.connect(self._read_selection)
            columns.addLayout(side, 3)
        right = box(gap=10)
        self.name = label("", "hint", True)
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right.addWidget(self.name)
        right.addWidget(self.text, 1)
        columns.addLayout(right, 7)
        if privacy:
            self.name.hide()
            self.read("docs/PRIVACY.md")
        else:
            self.list.setCurrentRow(0)
        bottom = box(horizontal=True)
        bottom.addStretch(1)
        close = button("关闭", self.accept, "compact")
        close.setMinimumWidth(93)
        bottom.addWidget(close)
        body.addLayout(bottom)
        dark_bar(self)

    def _read_selection(self, item):
        if item:
            self.read(item.data(Qt.UserRole))

    def filter(self, text):
        found = None
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(text.casefold() not in (item.text()+" "+item.toolTip()).casefold())
            if not item.isHidden() and found is None:
                found = item
        self.list.setCurrentItem(found)
        if found is None:
            self.name.clear()
            self.text.setPlainText("未找到匹配的许可")

    def _link(self, url):
        if url.scheme() == "https" and url.host():
            QDesktopServices.openUrl(url)
        elif url.isRelative() and self.list is not None:
            path = (ROOT / "docs" / url.path()).resolve()
            if not path.is_relative_to(ROOT):
                return
            self.search.clear()
            if path == ROOT / "docs/licenses":
                self.list.setCurrentRow(1)
                self.search.setFocus()
                return
            entry = path.relative_to(ROOT).as_posix()
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.UserRole) == entry:
                    self.list.setCurrentRow(i)
                    return
            source = entry.removeprefix("app/")
            if source.startswith("framekite/") and source.endswith(".py"):
                QDesktopServices.openUrl(QUrl("https://github.com/Chengeeker/FrameKite/blob/main/"+quote(source)))

    def read(self, path):
        self.name.setText(path)
        file = ROOT / path
        try:
            if file.resolve() != file or not file.is_relative_to(ROOT) or file.stat().st_size > 2*1024*1024:
                raise OSError()
            text = file.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            self.text.setPlainText("无法读取本地文档，请检查程序文件是否完整。")
            return
        if path in ("docs/PRIVACY.md", "docs/THIRD_PARTY_NOTICES.md"):
            self.text.markdown(text)
        else:
            self.text.setPlainText(text)
        self.text.moveCursor(QTextCursor.Start)
