"""Local, read-only sample viewer. Comparisons never start a capture or change a setting."""
from framekite import SAMPLES

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QStackedWidget, QButtonGroup, QGridLayout
from framekite.ui.panel import box,button,label,dark_bar
from framekite.ui.qt_video import scroll_page

TEXT_ROWS=(
    ("原片 · 前一帧","video-89-a"),
    ("原片 · 后一帧","video-89-b"),
    ("整幅补帧","video-89-all"),
    ("保留字幕","video-89-guard"),
    ("弹幕 · 整幅补帧","video-37-all"),
    ("弹幕 · 保留顶部","video-37-guard"),
)
SCALE_ROWS=(
    ("LS1","ls-1","日常画面均衡"),
    ("Anime4K M","ls-6","线条突出"),
    ("NIS","ls-3","文字边缘较锐"),
    ("CuNNy","magpie-1","小字较平滑"),
    ("FSRCNNX","magpie-2","突出细线"),
)


def selected_example(config):
    """Only offer a sample that actually corresponds to the user's current effect."""
    if config.enlarge and not config.generate:
        from framekite.video.video_profiles import SCALING
        title=SCALING[config.scaler].label
        for name,key,_ in SCALE_ROWS:
            if name==title:
                suffix="  ·  样张锐化 1" if config.scaler in ("ls1","nis") else ""
                return key,name+" 实测局部  ·  1080p 放大至 1440p"+suffix
    if config.rife and config.generator=="rife" and not config.scale:
        if config.bands=="both":
            return "video-37-guard","顶部弹幕的中间帧  ·  RIFE 4.6  2× 样张  ·  保留顶部原画"
        guard=config.bands!="none"
        return ("video-89-guard" if guard else "video-89-all",
                "字幕换句时的中间帧  ·  RIFE 4.6  2× 样张  ·  "+("保留下方字幕" if guard else "整幅补帧"))
    return None

# Static example readings like the image crops above. Full-interval changes/s,
# paired median added delay, median video - audio, paired P95 and sample count.
# 2026-12-20 Chrome runs 015548 / 015852, LSFG 013718 / 014104, canvas 014936.
PLAYBACK=(
    ("30 帧 · 全屏播放",(
        ("日常",58.00,50.00,20.17,62.51,16),
        ("电影",58.60,33.33,7.02,37.51,16),
        ("弹幕",58.16,41.66,13.04,56.95,16),
        ("直播",54.81,16.67,-9.50,68.89,13),
    )),
    ("60 帧 · 全屏播放",(
        ("日常",172.98,50.00,22.10,63.33,13),
        ("弹幕",174.51,27.78,-1.82,27.78,13),
        ("直播",109.73,22.22,-2.56,36.12,11),
        ("LSFG 3 倍",139.52,38.89,8.38,50.00,11),
    )),
    ("30 帧 · 小窗画布",(
        ("Anime4K M",29.78,5.56,-8.94,5.56,10),
        ("LS1",29.77,5.56,-13.43,5.56,10),
        ("外置 RTX",29.77,11.11,-6.86,11.11,10),
        ("RTX + RIFE",57.65,61.11,41.45,119.17,10),
    )),
)


def playback_page():
    scroll,page=scroll_page()
    body=box(page,margin=(18,3,18,6),gap=7)
    body.addWidget(label("Chrome 试播  ·  RTX 5070  ·  1440p / 180 Hz","status",True))
    body.addWidget(label("本机自制的 720p 短片。每秒变化按运动标记的有效移动计数，含卡顿。延迟单位为毫秒，均取中位数。","videoNote",True))
    body.addWidget(label("新增延迟是画面比原画晚多久。音画差为正表示画面比声音晚，负值表示画面更早。","hint",True))
    for group,rows in PLAYBACK:
        body.addSpacing(4)
        grid=QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0,3)
        grid.addWidget(label(group,"caption"),0,0)
        for c,head in enumerate(("每秒变化","新增延迟","音画差"),1):
            grid.setColumnStretch(c,2)
            grid.addWidget(label(head,"hint"),0,c,Qt.AlignRight)
        for r,(name,changes,delay,sync,p95,n) in enumerate(rows,1):
            grid.addWidget(label(name,"videoNote"),r,0)
            for c,value in enumerate((f"{changes:.1f}",f"{delay:.1f}",f"{sync:+.1f}"),1):
                item=label(value,"videoNote")
                item.setToolTip(f"{name} · {n} 次闪光配对，新增延迟的第 95 百分位约为 {p95:.1f} 毫秒。")
                item.setAccessibleName(group+" "+name+" "+("每秒变化","新增延迟","音画差")[c-1]+" "+value)
                grid.addWidget(item,r,c,Qt.AlignRight)
        body.addLayout(grid)
    body.addSpacing(4)
    body.addWidget(label("日常和弹幕为 RIFE 4.6 的两种文字保护，电影优先用 RIFE 4.25，直播用 LSFG 4。全屏默认选 2 倍，RIFE 按刷新率对齐。","hint",True))
    body.addWidget(label("2026 年 12 月 20 日独立短测，早于顶部弹幕改由浏览器直接显示。小窗前三项仅超分。未计耳机和显示器的物理延迟。","hint",True))
    body.addStretch(1)
    return scroll


class VideoCompare(QDialog):
    def __init__(self,panel,scaling=False):
        super().__init__(panel)
        self.setWindowTitle("视频增强 · 实测对比")
        self.setWindowModality(Qt.WindowModal)
        outer=box(self,margin=(0,16,0,12),gap=10)
        heading=box(horizontal=True,margin=(20,0,20,0),gap=8)
        area=panel.screen().availableGeometry()
        narrow=area.width()<560
        if not narrow:
            heading.addWidget(label("实测对比","videoTitle"),1)
        self.pages=QStackedWidget()
        self.tabs=QButtonGroup(self)
        for i,title in enumerate(("字幕与弹幕","放大效果","播放数据")):
            option=button(title,lambda n=i:self.pages.setCurrentIndex(n),"recipe")
            option.setCheckable(True)
            option.setMinimumWidth(86 if narrow else 98)
            option.setAccessibleName("查看"+title+"实测")
            self.tabs.addButton(option,i)
            heading.addWidget(option,1 if narrow else 0)
        outer.addLayout(heading)
        outer.addWidget(self.pages,1)
        ratio=panel.devicePixelRatioF()
        # Preserve one physical pixel per sample pixel. At high DPI double each
        # pixel on both axes, without smoothing away the artifacts being compared.
        zoom=2 if ratio>=1.7 and area.width()>=220+1200/ratio else 1
        image_width=round(600*zoom/ratio)
        desired=min(area.width()-32,image_width+212)
        compact=desired<image_width+168
        self.samples=[]
        for title,rows,description in (
            ("30 帧视频换字幕时，生成的中间帧会怎样？",TEXT_ROWS,
             "用 Edge 解码的自制视频对比字形。RIFE 保护下方字幕时取相邻原帧。顶部弹幕现由浏览器直接显示，滚动速度请在播放时观察。"),
            ("同一张 1080p 测试图放大到 1440p",SCALE_ROWS,
             "对比小字、圆弧和斜线边缘。LS1 和 NIS 使用锐化 1。以下是固定图案的局部，实际视频效果还取决于片源和运动。")):
            scroll,page=scroll_page()
            self.pages.addWidget(scroll)
            layout=box(page,margin=(20,3,20,4),gap=8)
            layout.addWidget(label(title,"status",True))
            layout.addWidget(label(description,"videoNote",True))
            for index,(name,key,*hint) in enumerate(rows):
                if index in (0,2,4) and not hint:
                    layout.addSpacing(3)
                row=box(horizontal=not compact,gap=5 if compact else 8)
                side=box(horizontal=compact,gap=6)
                side.addStretch(1)
                side.addWidget(label(name,"caption" if "保留" in name else "status"))
                if hint:
                    side.addWidget(label(hint[0],"hint"))
                side.addStretch(1)
                row.addLayout(side,1)
                pix=QPixmap(str(SAMPLES/(key+".png")))
                if pix.isNull():
                    image=label("样张缺失，请恢复 samples 目录。","warning")
                else:
                    if zoom==2:
                        pix=pix.scaled(pix.width()*2,pix.height()*2,Qt.IgnoreAspectRatio,Qt.FastTransformation)
                    pix.setDevicePixelRatio(ratio)
                    image=label()
                    image.setPixmap(pix)
                    image.setAccessibleName(name+"实测图像局部")
                self.samples.append(image)
                row.addWidget(image,0,Qt.AlignCenter)
                layout.addLayout(row)
            layout.addStretch(1)
        self.pages.addWidget(playback_page())
        foot=box(horizontal=True,margin=(20,0,20,0),gap=10)
        foot.addWidget(label("本机测试样例。切换对比不会更改设置。","hint",True),1)
        foot.addWidget(button("关闭",self.accept,"compact"))
        outer.addLayout(foot)
        self.tabs.button(int(scaling)).click()
        image_height=round(620*zoom/ratio)+164 if compact else round(398*zoom/ratio)+196
        if scaling and not compact:
            image_height=max(image_height,round(720*zoom/ratio)+238)
        self.resize(desired,min(area.height()-70,max(620,image_height)))
        dark_bar(self)
