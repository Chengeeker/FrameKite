"""Video workspace for the existing Qt panel. Independent of game profiles and diagnostics."""
from dataclasses import replace
from functools import partial
import time

from PySide6.QtCore import Qt,QTimer,QPointF,QRectF
from PySide6.QtGui import QColor,QLinearGradient,QPainter,QPainterPath,QPen,QPixmap
from PySide6.QtWidgets import (QApplication,QWidget,QSizePolicy,QScrollArea,QFrame,QDialog,
                               QMenu,QAbstractButton)
from framekite.ui.panel import box,button,label,dark_bar,paint_label
from framekite.ui.qt_style import (Switch,Slider,SUB,TEXT,ACCENT,WARM,ERROR,VIDEO_SKY,VIDEO_HORIZON,
                      VIDEO_INK,VIDEO_MID,VIDEO_RIDGE,VIDEO_SUN)
from framekite.video.video_profiles import Video,VideoStore,SiteStore,GENERATION,SCALING,DEFAULT_VIDEO,AUTO_VIDEO,MAGPIE,TARGETS
from framekite.video.video_session import VideoSession
from framekite.video import browser_target
from framekite import windows_api as win

HOTKEY=0x51B
STOP="Ctrl + Alt + F10"
START="Ctrl + Alt + F9"
BROWSERS={"any":"自动识别浏览器",**{k:v[0] for k,v in browser_target.INSTALLS.items()}}
BANDS={"auto":"按网站自动","none":"整幅补帧","bottom":"保留下方字幕","both":"保留字幕与顶部弹幕"}
RECIPES={
    "auto":("自动",AUTO_VIDEO,"连接时按「网站规则」选择日常或弹幕。未识别时用日常。"),
    "daily":("日常",DEFAULT_VIDEO,"从 2 倍开始，保留底部字幕。全屏或独立小窗都能用。"),
    "text":("弹幕",Video(generator="rife",protection="both"),"只给中间区域补帧，保留顶部弹幕和底部字幕的字形。"),
    "film":("电影",Video(generator="quality",protection="bottom"),"优先保留运动轮廓和底部字幕。声音偏早时可试试日常。"),
    "live":("直播",Video(),"适合体育和 60 帧直播。请先全屏，弹幕有重影时可开启文字保护。"),
    "anime":("动画",Video(generate=False,scale=True,scaler="anime"),"用独立小窗播放，放大线稿并保留原帧率。想更顺滑可再开启补帧。"),
}


class Cinema(QAbstractButton):
    """Start or stop via the illustrated protection preview. No browser screenshot."""
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)
        self.setMinimumHeight(74)
        self.setMaximumHeight(210)
        self.bands="none"
        self.busy=False
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def state(self,active,enabled):
        self.busy=active
        self.setEnabled(enabled)
        self.setAccessibleName("停止视频增强" if active else "开始视频增强")
        self.setToolTip(self.accessibleName()+"  ·  画面示意，虚线外保留原画")
        self.update()

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            width=min(self.width()-4,(self.height()-4)*1.86)
            height=width/1.86
            p.translate((self.width()-width)/2,(self.height()-height)/2)
            p.scale(width/320,width/320)
            frame=QPainterPath()
            frame.addRoundedRect(QRectF(0,0,320,172),15,15)
            p.setClipPath(frame)
            sky=QLinearGradient(0,0,0,126)
            sky.setColorAt(0,QColor(VIDEO_SKY))
            sky.setColorAt(.83,QColor(VIDEO_HORIZON))
            sky.setColorAt(1,QColor(VIDEO_SUN))
            p.fillRect(QRectF(0,0,320,172),sky)
            p.setPen(Qt.NoPen)
            for x,y,r in ((36,43,1.2),(57,19,1.3),(177,27,.9),(124,36,.8),(288,43,1),(75,57,.7)):
                p.setBrush(QColor(TEXT))
                p.drawEllipse(QPointF(x,y),r,r)
            p.setBrush(QColor(VIDEO_SUN))
            p.drawEllipse(QPointF(236,64),25,25)
            def ridge(color,y,points):
                path=QPainterPath(QPointF(-1,y))
                for x,h in points:
                    path.lineTo(x,h)
                path.lineTo(322,173); path.lineTo(-1,173); path.closeSubpath()
                p.fillPath(path,QColor(color))
            ridge(VIDEO_RIDGE,92,[(51,65),(111,99),(171,69),(181,71),(196,63),(238,92),(287,66),(322,92)])
            ridge(VIDEO_MID,90,[(41,110),(78,84),(127,110),(169,96),(195,103),(271,78),(322,63)])
            water=QLinearGradient(0,106,0,172)
            water.setColorAt(0,QColor(VIDEO_HORIZON));water.setColorAt(1,QColor(VIDEO_MID))
            p.fillRect(QRectF(0,106,320,68),water)
            p.setPen(QPen(QColor(VIDEO_SUN),1.2))
            for x,y,w in ((218,108,34),(222,111,21),(233,115,14),(226,119,13),(228,125,18),(236,132,8)):
                p.drawLine(x,y,x+w,y)
            ridge(VIDEO_INK,78,[(25,85),(81,113),(115,122),(63,129),(130,149),(161,161),(264,132),(322,109)])
            p.setBrush(QColor(11,38,40,165))
            p.setPen(QPen(QColor(ACCENT if self.hasFocus() else TEXT),2.7 if self.hasFocus() else 1.3))
            p.drawEllipse(QPointF(160,85),23,23)
            p.setPen(Qt.NoPen)
            triangle=QPainterPath(QPointF(154,75))
            triangle.lineTo(171,85);triangle.lineTo(154,95);triangle.closeSubpath()
            if self.busy:
                p.fillRect(QRectF(152,77,16,16),QColor(TEXT))
            else:
                p.fillPath(triangle,QColor(TEXT if self.isEnabled() else SUB))
            if self.bands!="none":
                regions=[(138,34)]
                if self.bands=="both":
                    regions.append((0,38))
                for top,h in regions:
                    p.fillRect(QRectF(0,top,320,h),QColor(8,28,32,164))
                    p.setPen(QPen(QColor(ACCENT),1.3,Qt.DashLine))
                    p.drawLine(0,top if top else h,320,top if top else h)
                    p.setPen(QPen(QColor(TEXT),3.5,Qt.SolidLine,Qt.RoundCap))
                    for x,y,w in ([(112,154,55),(175,154,31)] if top else [(25,15,52),(169,23,35),(239,13,52)]):
                        p.drawLine(x,y,x+w,y)


class VideoNotice(QFrame):
    """Brief feedback on the selected screen without taking focus or intercepting keys."""
    def __init__(self,parent):
        super().__init__(parent,Qt.Tool|Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|
                         Qt.WindowTransparentForInput|Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setObjectName("videoNotice")
        body=box(self,margin=(16,10,16,11),gap=4)
        self.title=label("","status")
        self.message=label("","videoNote",True)
        body.addWidget(self.title)
        body.addWidget(self.message)
        self.timeout=QTimer(self,singleShot=True)
        self.timeout.timeout.connect(self.hide)
        self.source=None

    def display(self,hwnd,title,detail,warn=False):
        if not hwnd or win.user.GetForegroundWindow()!=hwnd:
            return
        try:
            origin,_=win.bounds(hwnd,None,True)
        except RuntimeError:
            return
        screen=next((s for s in QApplication.screens()
                     if s.geometry().topLeft().toTuple()==origin),self.parentWidget().screen())
        geo=screen.availableGeometry()
        paint_label(self.title,title,WARM if warn else ACCENT)
        self.message.setText(detail)
        self.setFixedWidth(min(380,geo.width()-24))
        self.setFixedHeight(max(68,self.layout().totalHeightForWidth(self.width())))
        self.move(geo.center().x()-self.width()//2,geo.top()+28)
        self.source=hwnd
        self.show()
        self.timeout.start(4400 if warn else 1900)

    def check(self):
        if self.isVisible() and win.user.GetForegroundWindow()!=self.source:
            self.hide()


def video_rates(data):
    if data.get("enhanceOnly") and data.get("enhancing") and data.get("shown"):
        return f'RTX 已生效  ·  每帧处理约 {data.get("enhanceMs",0):.1f} 毫秒'
    model={"rife-v4.6":"RIFE 4.6","rife-v4.25":"RIFE 4.25"}.get(data.get("model"),"RIFE")
    if not (data.get("generated") and data.get("shown") and data.get("source") and data.get("fps")):
        return ""
    extra="  ·  RTX 已生效" if data.get("enhancing") else "  ·  外置 RTX 未生效" if data.get("vsrUnavailable") else ""
    return f'{model}  ·  {data["source"]:.1f} → {data["fps"]:.1f} FPS'+extra


def menu_button(names, action):
    result=button("",kind="compact")
    menu=QMenu(result)
    for key,title in names.items():
        entry=menu.addAction(title)
        entry.setData(key)
        entry.setCheckable(True)
    menu.triggered.connect(lambda item:action(item.data()))
    result.setMenu(menu)
    return result


def menu_value(widget,value):
    for action in widget.menu().actions():
        action.setChecked(action.data()==value)
        if action.isChecked():
            widget.setText(action.text()+"    ▼")


def scroll_page():
    scroll=QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    page=QWidget()
    page.setObjectName("scrollBody")
    scroll.setWidget(page)
    return scroll,page


class VideoPane:
    def __init__(self,panel,path):
        self.panel=panel
        self.store=VideoStore(path)
        self.sites=SiteStore(self.store.path.with_name("video-sites.json"))
        self.site=None
        self.config=self.store.current
        self.session=None
        self.registered=False
        self.last={}
        self.target=None
        self.wait_end=0
        self.wait_label=None
        self.archive_error=""
        self.session_error=""
        self.notice=VideoNotice(panel)
        self.setup_left()
        self.setup_right()
        self.save_timer=QTimer(panel,singleShot=True,interval=250)
        self.save_timer.timeout.connect(self.persist)
        self.render()

    def setup_left(self):
        self.left=QWidget()
        body=box(self.left,margin=(25,10,25,0),gap=6)
        self.preview=Cinema()
        self.preview.clicked.connect(lambda checked=False:self.toggle())
        body.addStretch(1)
        body.addWidget(self.preview,6)
        body.addSpacing(4)
        self.recipe=label("","videoRate")
        self.recipe.setAlignment(Qt.AlignCenter)
        self.recipe_info=label("","videoNote",True)
        self.recipe_info.setAlignment(Qt.AlignCenter)
        body.addWidget(self.recipe)
        body.addWidget(self.recipe_info)
        self.previous=label("","hint",True)
        self.previous.setAlignment(Qt.AlignCenter)
        self.previous.hide()
        body.addWidget(self.previous)
        body.addStretch(1)
        self.status=label("","status")
        self.detail=label("","videoNote",True)
        self.detail.setMinimumHeight(41)
        self.detail.setAlignment(Qt.AlignLeft|Qt.AlignTop)
        body.addWidget(self.status)
        body.addWidget(self.detail)
        body.addSpacing(5)
        self.action=button("开始增强",self.toggle,"start")
        body.addWidget(self.action)
        self.keys=label("","hint",True)
        self.keys.setAlignment(Qt.AlignCenter)
        body.addWidget(self.keys)

    def setup_right(self):
        self.right=QWidget()
        self.right.setObjectName("right")
        top=box(self.right,margin=(0,18,0,10))
        head=box(horizontal=True,margin=(26,0,26,0),gap=6)
        head.addWidget(label("视频增强","videoTitle"),1)
        self.rules_button=button("网站规则",self.edit_sites,"compare")
        self.rules_button.setToolTip("修改或重置内置规则，也可以添加自己的域名")
        head.addWidget(self.rules_button)
        self.browser=menu_button(BROWSERS,lambda v:self.change(browser=v))
        self.browser.setAccessibleName("目标浏览器")
        head.addWidget(self.browser)
        top.addLayout(head)
        self.scroll,self.form=scroll_page()
        top.addWidget(self.scroll,1)
        layout=box(self.form,margin=(26,14,26,6),gap=7)
        row=box(horizontal=True,gap=7)
        self.recipes={}
        for key,(title,_,tip) in RECIPES.items():
            action=button(title,partial(self.preset,key),"recipe")
            action.setCheckable(True)
            action.setAccessibleName(title+"方案")
            action.setToolTip(tip)
            self.recipes[key]=action
            row.addWidget(action,1)
        layout.addLayout(row)
        self.context=label("","videoNote",True)
        layout.addWidget(self.context)
        layout.addSpacing(7)
        self.fg,self.fg_button,self.fg_note=self.effect(layout,"视频补帧",True)
        self.rate_group=QWidget()
        options=box(self.rate_group,horizontal=True,gap=8)
        self.rate_mode=menu_button({False:"固定倍数",True:"目标帧率"},lambda value:self.change(adaptive=value))
        self.rate_mode.setAccessibleName("补帧方式")
        self.fixed=menu_button({n:f"{n} 倍" for n in range(2,7)},lambda n:self.change(multiple=n))
        self.fixed.setAccessibleName("固定补帧倍数")
        self.target_rate=menu_button({n:f"{n} FPS" for n in TARGETS},lambda n:self.change(target=n))
        self.target_rate.setAccessibleName("期望视频输出帧率")
        options.addWidget(self.rate_mode,1)
        options.addWidget(self.fixed,1)
        options.addWidget(self.target_rate,1)
        layout.addWidget(self.rate_group)
        self.rate_note=label("","hint",True)
        layout.addWidget(self.rate_note)
        layout.addSpacing(8)
        self.sr,self.sr_button,self.sr_note=self.effect(layout,"画面超分",False)
        self.sharp_panel=QWidget()
        row=box(self.sharp_panel,horizontal=True,gap=10)
        self.sharp_value=label()
        self.sharp=Slider(0,"视频锐化强度")
        self.sharp.setMaximum(10)
        self.sharp.valueChanged.connect(lambda n:self.change(sharpness=n))
        row.addWidget(self.sharp_value)
        row.addWidget(self.sharp,1)
        row.addWidget(button("还原",lambda:self.change(sharpness=1),"compare"))
        layout.addWidget(self.sharp_panel)
        layout.addSpacing(7)
        self.guard_panel=QWidget()
        row=box(self.guard_panel,horizontal=True)
        row.addWidget(label("文字保护","status"),1)
        self.protect=menu_button(BANDS,lambda value:self.change(protection=value))
        self.protect.setAccessibleName("字幕和弹幕保护范围")
        row.addWidget(self.protect)
        layout.addWidget(self.guard_panel)
        self.guard_note=label("","hint",True)
        layout.addWidget(self.guard_note)
        self.example=QWidget()
        example_layout=box(self.example,margin=(0,7,0,1),gap=5)
        self.example_label=label("","hint",True)
        self.example_image=label()
        self.example_image.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        self.example_image.setAlignment(Qt.AlignCenter)
        example_layout.addWidget(self.example_label)
        example_layout.addWidget(self.example_image)
        self.example_key=None
        layout.addWidget(self.example)
        layout.addStretch(1)
        foot=box(horizontal=True,margin=(26,5,22,0),gap=5)
        self.saved=label("","hint",True)
        foot.addWidget(self.saved,1)
        self.compare_button=button("实测对比",self.compare,"compare")
        self.compare_button.setToolTip("查看字幕与弹幕、五种放大样张和播放延迟实测")
        foot.addWidget(self.compare_button)
        foot.addWidget(button("使用说明",self.help,"compare"))
        top.addLayout(foot)

    def effect(self,layout,title,fg):
        row=box(horizontal=True,gap=14)
        toggle=Switch(title)
        toggle.setAccessibleName(title)
        toggle.clicked.connect(lambda on:self.flip(fg,on))
        row.addWidget(toggle)
        row.addStretch(1)
        choice=button("",partial(self.choose,fg),"compact")
        choice.setMinimumWidth(156)
        row.addWidget(choice)
        layout.addLayout(row)
        hint=label("","videoNote",True)
        layout.addWidget(hint)
        return toggle,choice,hint

    def selected(self,visible,persist):
        if visible and not self.registered:
            self.registered=bool(win.user.RegisterHotKey(int(self.panel.winId()),HOTKEY,0x4003,0x78))
        if not visible:
            self.unregister()
            self.notice.hide()
        if persist:
            self.save_timer.start()
        if visible:
            self.render()
            if self.panel.isVisible():
                self.panel.mode_items[1].setFocus(Qt.OtherFocusReason)

    def handles(self,code):
        return code==HOTKEY and self.registered and self.panel.video_mode

    def unregister(self):
        if self.registered:
            win.user.UnregisterHotKey(int(self.panel.winId()),HOTKEY)
            self.registered=False

    def persist(self):
        self.save_timer.stop()
        try:
            self.store.save("video" if self.panel.video_mode else "game",self.config)
            self.archive_error=""
            paint_label(self.saved,self.sites.warning or "与原神分开保存  ·  仅处理播放窗口",WARM if self.sites.warning else SUB)
        except (OSError,ValueError,RuntimeError) as exc:
            self.archive_error=str(exc)
            paint_label(self.saved,self.archive_error,WARM)

    def preset(self,key):
        if self.session:
            return
        self.apply(replace(RECIPES[key][1],browser=self.config.browser))

    def edit_sites(self):
        if self.session:
            return
        from framekite.ui.qt_video_sites import SiteDialog
        self.sites=SiteStore(self.sites.path)
        dialog=SiteDialog(self.panel,self.sites,self.config.follow_site)
        dialog.exec()
        dialog.deleteLater()
        self.render()

    def change(self,**updates):
        if not self.session:
            self.apply(self.config.changed(**updates))

    def apply(self,config):
        if self.config!=config:
            self.config=config.validate()
            self.save_timer.start()
            self.last={}
            self.site=None
            self.session_error=""
        self.render()

    def flip(self,fg,on):
        cfg=self.config
        if self.session:
            self.render()
            return
        if not on:
            self.change(**({"generate":False} if fg else {"scale":False}))
            return
        after=self.proposal(fg,cfg.generator if fg else cfg.scaler)
        # A toggle may not silently replace the other effect or its text protection.
        if ((cfg.scale and not after.scale) or
                (cfg.generate and (not after.generate or after.generator!=cfg.generator)) or
                (cfg.bands!="none" and after.bands=="none")):
            (self.fg if fg else self.sr).setChecked(False)
            self.choose(fg)
            return
        self.apply(after)

    def proposal(self,fg,key):
        cfg=self.config
        if fg:
            return cfg.changed(generator=key,generate=True)
        if key=="vsr":
            return cfg.changed(generator=cfg.generator if cfg.rife or not cfg.generate else "rife",
                               scale=True,scaler=key)
        if key in MAGPIE:
            return cfg.changed(generate=False,scale=True,scaler=key)
        return cfg.changed(generator="ls" if cfg.generate else cfg.generator,scale=True,scaler=key)

    def consequence(self,after):
        cfg=self.config
        if cfg.scale and not after.scale:
            return "将同时关闭当前超分"
        if cfg.generate and not after.generate:
            return "将同时关闭补帧"
        if not cfg.generate and after.generate:
            return "将同时启用 "+GENERATION[after.generator].label
        if cfg.generate and after.generate and cfg.generator!=after.generator:
            return "将切换至 "+GENERATION[after.generator].label
        return ""

    def choose(self,fg):
        if self.session:
            return
        cfg=self.config
        dialog=QDialog(self.panel)
        dialog.setWindowTitle("选择补帧方案" if fg else "选择超分方案")
        dialog.setWindowModality(Qt.WindowModal)
        box_=box(dialog,margin=(0,17,0,12),gap=7)
        head=box(horizontal=True,margin=(22,0,22,0))
        head.addWidget(label("视频补帧" if fg else "画面超分","videoTitle"),1)
        head.addWidget(label("点选即可应用","hint"))
        box_.addLayout(head)
        scroll,page=scroll_page()
        box_.addWidget(scroll,1)
        body=box(page,margin=(12,4,12,4),gap=4)
        self.pick_buttons={}
        for key,opt in (GENERATION if fg else SCALING).items():
            current=(cfg.generate if fg else cfg.scale) and (cfg.generator if fg else cfg.scaler)==key
            after=self.proposal(fg,key)
            consequence=self.consequence(after)
            if fg and cfg.generate and cfg.generator!=key and after.scale==cfg.scale:
                consequence=""
            if fg and after.rife and (cfg.multiple>4 or cfg.adaptive):
                consequence=(consequence+"，" if consequence else "")+f"将使用固定 {after.multiple} 倍"
            if cfg.bands!="none" and after.enlarge and after.generate:
                consequence=(consequence+"，" if consequence else "")+"整窗放大时暂停文字保护"
            def choose_option(selected=after):
                self.apply(selected)
                dialog.accept()
            entry=button("",choose_option,"choice")
            entry.setCheckable(True)
            entry.setChecked(current)
            entry.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Preferred)
            details=box(entry,margin=(13,9,13,9),gap=4)
            title=box(horizontal=True,gap=8)
            title.addWidget(label(opt.label,"status"))
            title.addWidget(label(opt.use,"hint"),1)
            if current:
                title.addWidget(label("当前方案","caption"))
            details.addLayout(title)
            details.addWidget(label(opt.note,"videoNote",True))
            if consequence:
                details.addWidget(label(consequence,"warning",True))
            for child in entry.findChildren(QWidget):
                child.setAttribute(Qt.WA_TransparentForMouseEvents)
            entry.setAccessibleName(opt.label+"，"+opt.use)
            entry.setAccessibleDescription(opt.note+consequence)
            body.addWidget(entry)
            self.pick_buttons[key]=entry
        body.addStretch()
        actions=box(horizontal=True,margin=(22,0,22,0))
        actions.addWidget(label("只运行一套处理引擎，联动变化已标在选项下方。","hint",True),1)
        actions.addWidget(button("取消",dialog.reject,"compact"))
        box_.addLayout(actions)
        screen=self.panel.screen().availableGeometry()
        dialog.resize(min(560,screen.width()-40),min(374 if fg else 626,screen.height()-90))
        dark_bar(dialog)
        # A button with a wrapped subtitle must reserve the layout's height for its actual width.
        def fit():
            for item in self.pick_buttons.values():
                h=item.layout().totalHeightForWidth(max(340,scroll.viewport().width()-30))
                item.setMinimumHeight(max(item.layout().minimumSize().height(),h+6))
        QTimer.singleShot(0,dialog,fit)
        QTimer.singleShot(60,dialog,fit)
        dialog.exec()
        self.pick_buttons={}
        dialog.deleteLater()

    def compare(self):
        from framekite.ui.qt_video_compare import VideoCompare
        dialog=VideoCompare(self.panel,self.config.enlarge)
        dialog.exec()
        dialog.deleteLater()

    def help(self):
        dialog=QDialog(self.panel)
        dialog.setWindowTitle("浏览器视频增强")
        outer=box(dialog,margin=(0,10,0,12))
        scroll,page=scroll_page()
        body=box(page,margin=(22,10,22,12),gap=7)
        outer.addWidget(scroll,1)
        for title,content in (
            ("全屏补帧","先让播放器全屏。在这里点开始，15 秒内切回浏览器。也可让面板停留在视频页，播放时按 Ctrl + Alt + F9。按 Ctrl + Alt + F10 或切出窗口即可停用。"),
            ("按网站自动","只在连接时识别当前域名，未识别时用日常。点「网站规则」可给内置网站改选日常或弹幕，按站点或批量重置。你添加的域名单独保留。保存后下次连接生效。想保留当前倍数和超分，可单独把文字保护改成「按网站自动」。"),
            ("小窗超分","先把视频放进独立播放窗口。LS1、Anime4K M、NIS 和 Magpie 会把整个窗口放大至屏幕，也会放大网页工具栏。全屏播放想改善压缩画质，可试 RTX 视频增强。"),
            ("搭配方案","LSFG 4 可配 LS1、Anime4K M、NIS。以上选项需要本机的小黄鸭，请先从托盘退出它。CuNNy 和 FSRCNNX 仅用于单独超分，使用项目里的 Magpie。"),
            ("RIFE 与 RTX 视频增强","RIFE 保持窗口大小，按刷新率调整实际倍数。RTX 视频增强可以单独启用，需在 NVIDIA App → 系统 → 视频中打开超分辨率。程序比较测试像素确认生效，不改驱动设置。网页已经使用 RTX 超分时，建议只开一处。"),
            ("怎么选倍数","先试 2 倍。RIFE 会按屏幕刷新节奏对齐。例如 180 Hz 下，24 帧电影可能按 45 帧输出，60 帧直播可能按 180 帧调度。高负载时会调低运动分析分辨率，画面仍按原尺寸合成。面板显示估算输入和引擎输出，重复画面和网页动画也会影响数字。"),
            ("字幕与弹幕","保留下方 20% 的字幕区，也可以同时保护顶部 22%。RIFE 使用时间最接近的真实帧，LSFG 露出浏览器原画。保护区内运动会按原帧率显示，横移时可能看见分界。画面中间的弹幕仍可能变形。"),
            ("口型比声音慢","音频仍由浏览器播放。先关掉与补帧同时开的超分。如果口型还慢，可单独放大，或试全屏 LSFG 4 的 2 倍。影片中有弹幕时，记得保留顶部原画。"),
            ("隐私与停止","面板不录制视频或音频。切出窗口或标题、尺寸变化会停止。同一窗口内内容变化不一定能识别，查看私人页面前请停用。受保护视频可能黑屏，请停止增强。")
        ):
            body.addWidget(label(title,"status"))
            body.addWidget(label(content,"videoNote",True))
            body.addSpacing(7)
        close=button("知道了",dialog.accept,"compact")
        outer.addWidget(close,0,Qt.AlignCenter)
        dialog.resize(490,min(630,self.panel.screen().availableGeometry().height()-70))
        dark_bar(dialog)
        dialog.exec()
        dialog.deleteLater()

    def render_example(self):
        from framekite.ui.qt_video_compare import SAMPLES,selected_example
        sample=selected_example(replace(self.config,protection=self.site.protection)
                                if self.site and self.config.follow_site else self.config)
        if not sample or self.panel.height()<570:
            self.example.hide()
            return
        key,description=sample
        ratio=self.panel.devicePixelRatioF()
        width=max(1,round((self.right.width()-64)*ratio))
        if self.example_key!=(key,ratio,width):
            image=QPixmap(str(SAMPLES/(key+".png")))
            if image.isNull():
                self.example.hide()
                return
            if width<image.width():
                # Match the game viewer. Crop a margin, never smooth out fine glyphs.
                left=(image.width()-width)//2 if self.config.rife else 0
                image=image.copy(left,0,width,image.height())
            image.setDevicePixelRatio(ratio)
            self.example_image.setPixmap(image)
            self.example_image.setFixedHeight(round(image.deviceIndependentSize().height()))
            self.example_label.setText(description)
            self.example_image.setAccessibleName(description)
            self.example_key=key,ratio,width
        self.example.show()

    def render(self):
        c=self.config
        self.fg.setChecked(c.generate)
        self.sr.setChecked(c.scale)
        title=GENERATION[c.generator]
        scaler=SCALING[c.scaler]
        self.fg_button.setText((title.label if c.generate else "选择补帧方案")+"    ▼")
        self.sr_button.setText((scaler.label if c.scale else "选择超分方案")+"    ▼")
        self.fg_button.setAccessibleName("选择补帧方案，"+(title.label if c.generate else "已关闭"))
        self.sr_button.setAccessibleName("选择超分方案，"+(scaler.label if c.scale else "已关闭"))
        menu_value(self.browser,c.browser)
        menu_value(self.rate_mode,c.adaptive)
        menu_value(self.fixed,c.multiple)
        for e in self.fixed.menu().actions():
            e.setVisible(not c.rife or e.data()<=4)
        menu_value(self.target_rate,c.target)
        menu_value(self.protect,c.protection)
        self.rate_mode.setVisible(not c.rife)
        self.rate_group.setVisible(c.generate)
        self.fixed.setVisible(not c.adaptive)
        self.target_rate.setVisible(c.adaptive)
        self.rate_note.setVisible(c.generate)
        self.fg_note.setText(title.use+" · "+title.note if c.generate else "保持原始运动节奏，不生成中间帧。")
        self.sr_note.setText(scaler.use+" · "+scaler.note if c.scale else
                             "保持浏览器当前画质。点方案名可比较放大效果和适用内容。")
        self.rate_note.setText(c.rate_hint(round(self.panel.screen().refreshRate())))
        self.sharp_panel.setVisible(c.scale and c.scaler in ("ls1","nis"))
        self.sharp.blockSignals(True)
        self.sharp.setValue(c.sharpness)
        self.sharp.blockSignals(False)
        self.sharp_value.setText(f"锐化   {c.sharpness:2}")
        self.guard_panel.setVisible(c.generate and not c.enlarge)
        self.guard_note.setVisible(c.generate)
        self.guard_note.setText(
            "整窗放大会同时处理文字，可能增加口型延迟。弹幕多时可试「弹幕」预设。" if c.enlarge else
            "日常保留底部 20% 的字幕，弹幕还会保留顶部 22%。换站后重新连接即可。" if c.follow_site else
            "字幕也参与补帧。出现扭曲时，可保留底部或上下两块原画。" if c.bands=="none" else
            ("底部 20%" if c.bands=="bottom" else "顶部 22% 和底部 20%")+"按原始帧率显示，运动时可能看到分界。")
        match=None
        for key,(_,base,desc) in RECIPES.items():
            same=replace(c,browser="any")==base
            self.recipes[key].setChecked(same)
            if same:
                match=desc
        self.context.setText(match or "自定义组合 · 点方案名可查看适用内容、限制和切换影响。")
        self.preview.bands=self.site.protection if self.site and c.follow_site else c.bands
        self.preview.update()
        self.recipe.setText(title.label.removesuffix(" 优先")+"  ·  "+c.rate_text if c.generate and not c.adaptive else
                            c.rate_text if c.generate else scaler.label if c.scale else "保持原画")
        self.recipe_info.setText("  +  ".join(([title.label] if c.generate and c.adaptive else [])+
                                 ([scaler.label] if c.scale and c.generate else [])+
                                 ([BANDS[c.protection]] if c.bands!="none" else [])) or
                                 ("仅超分 · 保持窗口大小" if c.vsr else "仅超分 · 放大小窗" if c.scale else
                                  "仅补帧 · 保持原始画质" if c.generate else "尚未开启增强"))
        warning=self.archive_error or self.store.warning or self.sites.warning
        paint_label(self.saved,warning or "与原神分开保存  ·  仅处理播放窗口",WARM if warning else SUB)
        self.render_example()
        self.idle()

    def idle(self,reason=""):
        if self.session:
            return
        self.wait_end=0
        self.panel._button_style(self.action,"start")
        self.action.setText("开始增强")
        self.action.setEnabled(self.config.active)
        self.preview.state(False,self.config.active)
        last=video_rates(self.last)
        site=self.site.summary if self.site else ""
        self.previous.setVisible(bool(last or site))
        self.previous.setText(("上次  ·  "+site+("\n"+last if last else "")) if site else
                              "上次输出  ·  "+last if last else "")
        self.keys.setText((START+"  快捷启动") if self.registered else "快捷键被占用，请用按钮启动")
        self.form.setEnabled(True)
        self.browser.setEnabled(True)
        self.rules_button.setEnabled(True)
        if self.panel.video_mode and (missing := self.panel.missing_component()):
            self.action.setText({"video":"准备视频增强", "scale":"准备独立缩放", "ls":"选择小黄鸭程序"}[missing])
            self.set_status("首次设置", "准备当前效果需要的组件。无需启动游戏。")
        elif self.session_error:
            self.set_status("未完成增强",self.session_error,WARM)
        elif not self.config.active:
            self.set_status("增强已关闭","开启补帧或超分，再连接播放窗口。")
        else:
            cfg=self.config
            hint=("请先打开独立播放小窗。" if cfg.enlarge else
                  "先播放视频，可用全屏或小窗。" if cfg.video_core else
                  "先让网页视频全屏。")
            self.set_status(reason or "等待播放",hint+"点开始后，15 秒内切回浏览器。")

    def set_status(self,title,message,color=TEXT):
        paint_label(self.status,title,color)
        self.detail.setText(message)
        self.detail.setAccessibleName(message)

    def hotkey(self):
        if not self.registered or self.panel.closing or QApplication.activeModalWidget():
            return
        if self.session:
            self.stop()
            return
        browser=browser_target.foreground(only=self.config.browser)
        if not browser:
            self.set_status("未找到播放窗口","请在选择的浏览器中按快捷键。",WARM)
            return
        if not self.config.active:
            self.notice.display(browser.hwnd,"视频增强未开启","请在视频页打开补帧或超分。",True)
            return
        # Keep the exact selection even if verification takes time and a tab changes.
        self.toggle(browser)

    def toggle(self,requested=None):
        if self.session:
            self.stop()
            return
        if not self.config.active or self.panel.closing or self.panel.session or not self.panel.video_mode:
            return
        if missing := self.panel.missing_component():
            if requested is None:
                self.panel.show_components(missing)
            else:
                self.set_status("请先准备组件", "回到面板，点击左下角的「组件与路径」。", WARM)
            return
        if self.save_timer.isActive():
            self.persist()
        self.session_error=""
        self.last={}
        self.site=None
        self.target=requested.hwnd if requested else None
        self.wait_end=0
        if self.config.follow_site:
            self.sites=SiteStore(self.sites.path)
            self.session=VideoSession(self.config,requested,rules=self.sites.rules)
            self.preview.bands=self.config.bands
            self.render_example()
        else:
            self.session=VideoSession(self.config,requested)
        self.form.setEnabled(False)
        self.browser.setEnabled(False)
        self.rules_button.setEnabled(False)
        self.panel._mode_buttons()
        self.action.setText("取消连接")
        self.preview.state(True,True)
        self.previous.hide()
        self.keys.setText(STOP+"  停止")
        self.panel._button_style(self.action,"stop")
        self.set_status("正在准备","正在核对引擎，请切回播放视频的浏览器。")
        self.session.start()

    def stop(self):
        if self.session:
            self.session.cancel.set()
            self.wait_end=0
            self.action.setEnabled(False)
            self.preview.state(True,False)
            self.action.setText("正在停止…")
            self.set_status("正在停止","正在释放视频窗口。")

    def tick(self):
        self.notice.check()
        if not self.session:
            return
        while self.session and not self.session.events.empty():
            self.event(self.session.events.get_nowait())
        if self.session and self.wait_end:
            left=max(0,int(self.wait_end-time.monotonic()+.99))
            if self.wait_label!=left:
                self.wait_label=left
                self.set_status(f"等待切回浏览器  ·  {left} 秒","请切回要增强的视频。只连接这一次选中的窗口。",ACCENT)

    def event(self,data):
        kind=data["type"]
        if kind=="done":
            self.session_error=data["error"]
            if self.session_error and not self.panel.closing:
                self.notice.display(self.target,"视频增强未启动",data["error"],True)
            elif not self.panel.closing and self.target and self.session and self.session.cancel.is_set():
                self.notice.display(self.target,"视频增强已停止","已恢复浏览器原画。")
            else:
                self.notice.hide()
            self.session=None
            self.target=None
            self.panel._mode_buttons()
            self.idle(data["reason"])
        elif self.session and not self.session.cancel.is_set():
            if kind=="waiting":
                self.wait_label=None
                self.wait_end=time.monotonic()+15
            elif kind=="connecting":
                self.wait_end=0
                self.target=data["hwnd"]
                self.set_status("已锁定 "+data["name"],"正在等待视频输出，请保持播放。")
            elif kind=="active":
                self.action.setText("停止增强")
                actual={"rife-v4.6":"RIFE 4.6","rife-v4.25":"RIFE 4.25"}.get(data.get("model"),data["engine"])
                failed=data.get("vsr_failed",False)
                title="补帧已连接，外置 RTX 未生效" if failed else "视频增强已连接"
                self.site=self.session.site
                if self.site:
                    self.preview.bands=self.site.protection
                    self.preview.update()
                    self.render_example()
                    title=self.site.summary+(" · 外置 RTX 未生效" if failed else " · 已连接")
                self.set_status(self.site.summary if self.site else data["name"]+"  ·  增强中",video_rates(self.last) or actual+" 已连接。切出播放窗口会自动停止。",ACCENT)
                self.notice.display(self.target,title,actual+"    ·    "+STOP+" 停止",failed)
            elif kind=="rates":
                if video_rates(data):
                    self.last=data
                    self.detail.setText(video_rates(data))
            elif kind=="paused":
                self.set_status("播放已暂停","正在等待画面恢复。")

    def shutdown(self):
        self.notice.hide()
        self.unregister()
        if self.save_timer.isActive():
            self.persist()
        self.stop()
