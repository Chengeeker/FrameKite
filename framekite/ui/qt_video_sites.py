"""Editable built-in policies and independently saved custom domains."""
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFrame, QLineEdit, QWidget,
                               QSizePolicy, QLayout, QStackedWidget)

from framekite.ui.panel import box, button, label, paint_label, dark_bar
from framekite.ui.qt_style import ACCENT, WARM, SUB
from framekite.ui.qt_video import menu_button, menu_value, scroll_page
from framekite.video.video_sites import (BUILTINS, MODES, checked_rules, rule_host, classify,
                         edit_builtin, reset_builtins)


# Two common sites first. Each alias is a real independent rule, including
# preferences that were explicitly saved using the older exceptions editor.
FIRST=("bilibili.com","youtube.com","v.qq.com","iqiyi.com","youku.com")
DISPLAY={"youtu.be":"YouTube 短链接","youtube-nocookie.com":"YouTube 隐私增强"}
ALIASES={"bilibili.com":"b站 b站视频", "youtube.com":"油管", "acfun.cn":"a站",
         "v.qq.com":"腾讯", "ani.gamer.com.tw":"巴哈姆特", "nicovideo.jp":"n站"}
STYLE="""
QFrame#sitePair { background:#272f34; border-radius:9px; }
QPushButton#siteMode { border-radius:7px; min-height:30px; padding:0 11px;
                       background:transparent; color:#c3cfcb; }
QPushButton#siteMode:hover { background:#354046; }
QPushButton#siteMode:checked { background:#285648; color:#9bf6d6; font-weight:600; }
QPushButton#siteMode:focus { border:1px solid #82eacb; }
QPushButton#siteMode:disabled { color:#899995; }
QPushButton#siteReset { min-height:32px; padding:0 6px; color:#83edc6; background:transparent; }
QPushButton#siteReset:hover, QPushButton#siteReset:focus { background:#2e3c3c; }
QPushButton#siteReset:disabled { background:transparent; color:#95a3a2; }
QPushButton#saveSites { min-height:36px; color:#07392b; font-weight:600; background:#72ebbf; }
QPushButton#saveSites:hover { background:#94f6d3; }
QPushButton#saveSites:focus { border:1px solid white; }
QPushButton#saveSites:disabled { background:#3c504b; color:#b1bfbe; }
"""


class BuiltinRow(QWidget):
    def __init__(self,host,edit):
        super().__init__()
        self.host=host
        base=BUILTINS[host]
        name=DISPLAY.get(host,base.site)
        self.key=" ".join((name,host,ALIASES.get(host,""))).casefold()
        row=box(self,horizontal=True,gap=10,margin=(0,6,0,6))
        title=box(gap=2)
        title.addWidget(label(name,"status"))
        self.description=label(host,"hint")
        self.description.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        title.addWidget(self.description)
        row.addLayout(title,1)
        frame=QFrame()
        frame.setObjectName("sitePair")
        pair=box(frame,horizontal=True,margin=(3,3,3,3),gap=1)
        self.group=QButtonGroup(self)
        self.buttons={}
        for mode,text in MODES.items():
            option=button(text,partial(edit,host,mode),"siteMode")
            option.setCheckable(True)
            option.setAccessibleName(f"{name}，{host}，{text}")
            option.setToolTip("保护下方字幕" if mode=="bottom" else "同时保护上方弹幕与下方字幕")
            self.group.addButton(option)
            self.buttons[mode]=option
            pair.addWidget(option)
        row.addWidget(frame)
        self.reset=button("重置",partial(edit,host,None),"siteReset")
        self.reset.setAccessibleName("重置 "+name+" 的内置规则")
        row.addWidget(self.reset)

    def update_rule(self,rules,read_only):
        changed=self.host in rules
        match=classify(self.host,rules)
        self.buttons[match.protection].setChecked(True)
        self.reset.setEnabled(changed and not read_only)
        inherited=classify(self.host,edit_builtin(rules,self.host))
        origin="上级规则" if inherited.custom else "内置规则"
        self.reset.setToolTip(f"重置后按{origin}使用「{MODES[inherited.protection]}」，保留单独添加的域名")
        self.reset.setText("重置" if changed else "继承" if match.custom else "默认")
        details=[self.host]
        if changed:
            details.append("默认"+MODES[BUILTINS[self.host].protection])
        elif match.custom:
            details.append("继承上级规则")
        if any(h.endswith("."+self.host) and h not in BUILTINS for h in rules):
            details.append("有子域规则")
        note="  ·  ".join(details)
        self.description.setToolTip(note)
        paint_label(self.description,note,ACCENT if changed else SUB)


class SiteDialog(QDialog):
    def __init__(self,parent,store,enabled):
        super().__init__(parent)
        self.setWindowTitle("网站规则")
        self.setStyleSheet(STYLE)
        self.store=store
        self.draft=dict(store.rules)
        self.undo=None
        outer=box(self,margin=(22,17,22,16),gap=8)
        outer.addWidget(label("网站规则","videoTitle"))
        outer.addWidget(label(
            "日常保护下方字幕，弹幕还保护顶部。未识别时用日常。规则只改变文字保护。"
            if enabled else "网站规则已暂停。请在「文字保护」选「按网站自动」，开启补帧并关闭整窗放大。",
            "videoNote",True))
        tabs=box(horizontal=True,gap=8)
        self.pages=QStackedWidget()
        self.builtin_tab=button(f"内置规则  {len(BUILTINS)}",lambda:self.page(0),"nav")
        self.custom_tab=button("",lambda:self.page(1),"nav")
        for tab in (self.builtin_tab,self.custom_tab):
            tab.setCheckable(True)
            tabs.addWidget(tab)
        tabs.addStretch(1)
        outer.addLayout(tabs)
        self._builtins()
        self._custom()
        outer.addWidget(self.pages,1)
        footer=box(horizontal=True,gap=8)
        self.state=label("","hint",True)
        footer.addWidget(self.state,1)
        self.cancel_button=button("取消",self.reject,"compare")
        self.save_button=button("保存",self.save,"saveSites")
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.save_button)
        outer.addLayout(footer)
        if store.warning:
            for field in (self.choice,self.entry,self.save_button,*self.builtins.values()):
                field.setEnabled(False)
        self.refresh()
        self.page(0)
        self.resize(592,min(630,parent.screen().availableGeometry().height()-64))
        dark_bar(self)

    def _builtins(self):
        page=QWidget()
        layout=box(page,gap=8)
        tools=box(horizontal=True,gap=7)
        self.search=QLineEdit()
        self.search.setMaxLength(256)
        self.search.setAccessibleName("搜索内置规则")
        self.search.setPlaceholderText("搜索网站或域名")
        self.search.setClearButtonEnabled(True)
        tools.addWidget(self.search,1)
        self.edited_only=button("",self.filter_rows,"recipe")
        self.edited_only.setCheckable(True)
        self.edited_only.setAccessibleName("只看修改过的内置规则")
        self.edited_only.setToolTip("再点一次显示全部内置规则")
        tools.addWidget(self.edited_only)
        self.reset_all=button("全部重置",self.restore,"siteReset")
        tools.addWidget(self.reset_all)
        layout.addLayout(tools)
        self.library,body=scroll_page()
        rows=box(body,margin=(2,0,6,0),gap=2)
        rows.setSizeConstraint(QLayout.SetMinAndMaxSize)
        self.builtins={}
        for host in dict.fromkeys((*FIRST,*BUILTINS)):
            rule=BuiltinRow(host,self.change_builtin)
            self.builtins[host]=rule
            rows.addWidget(rule)
        self.empty=label("","videoNote",True)
        self.empty.setAlignment(Qt.AlignCenter)
        rows.addWidget(self.empty)
        rows.addStretch(1)
        layout.addWidget(self.library,1)
        layout.addWidget(label("全部重置会恢复所有内置规则，包括当前未显示的项。自定义域名会保留。","hint",True))
        self.pages.addWidget(page)
        self.search.textChanged.connect(self.filter_rows)

    def _custom(self):
        page=QWidget()
        layout=box(page,gap=7)
        line=box(horizontal=True,gap=7)
        self.entry=QLineEdit()
        self.entry.setMaxLength(4096)
        self.entry.setAccessibleName("网站域名或网址")
        self.entry.setPlaceholderText("输入域名或粘贴网址")
        self.entry.setClearButtonEnabled(True)
        self.entry.returnPressed.connect(self.add)
        self.choice=menu_button(MODES,self.select)
        self.choice.setAccessibleName("此网站使用的方案")
        self.select("both")
        self.add_button=button("添加",self.add,"compact")
        line.addWidget(self.entry,1)
        line.addWidget(self.choice)
        line.addWidget(self.add_button)
        layout.addLayout(line)
        self.info=label("","hint",True)
        layout.addWidget(self.info)
        self.scroll,body=scroll_page()
        self.rows=box(body,margin=(0,3,8,3),gap=4)
        self.rows.setAlignment(Qt.AlignTop)
        self.rows.setSizeConstraint(QLayout.SetMinAndMaxSize)
        layout.addWidget(self.scroll,1)
        self.intro=label("想让 B 站直播和主站用不同的方案？添加 live.bilibili.com 就能单独设置直播页。","videoNote",True)
        layout.addWidget(self.intro)
        layout.addWidget(label("规则包含子域名，匹配多条时用最具体的一条。移除后恢复原有匹配。","hint",True))
        self.pages.addWidget(page)
        self.entry.textChanged.connect(self.validate_input)

    def page(self,index):
        self.pages.setCurrentIndex(index)
        self.builtin_tab.setChecked(index==0)
        self.custom_tab.setChecked(index==1)
        (self.search if index==0 else self.entry).setFocus()

    def filter_rows(self,*_,scroll_top=True):
        query=self.search.text().strip().casefold()
        host_query=rule_host(query)
        only=self.edited_only.isChecked()
        count=0
        for host,row in self.builtins.items():
            matches=(query in row.key or host_query==host or host_query.endswith("."+host))
            show=(not only or host in self.draft) and matches
            row.setVisible(show)
            count+=show
        self.empty.setVisible(not count)
        self.empty.setText("没有符合条件的内置规则" if query else "暂时没有修改过的内置规则")
        if scroll_top:
            self.library.verticalScrollBar().setValue(0)

    def change_builtin(self,host,mode):
        if self.store.warning:
            return
        self.draft=edit_builtin(self.draft,host,mode)
        self.undo=None
        self.update_state()

    def restore(self):
        if self.store.warning:
            return
        if self.undo is not None:
            self.draft.update(self.undo)
            self.undo=None
        else:
            self.undo={host:mode for host,mode in self.draft.items() if host in BUILTINS}
            self.draft=reset_builtins(self.draft)
        self.update_state()

    def select(self,mode):
        self.mode=mode
        menu_value(self.choice,mode)

    def validate_input(self):
        raw=self.entry.text().strip()
        host=rule_host(raw)
        self.add_button.setEnabled(bool(host) and not self.store.warning)
        self.add_button.setText("更新内置" if host in BUILTINS else "更新" if host in self.draft else "添加")
        if raw and not host:
            paint_label(self.info,"请输入有效域名，例如 example.com。",WARM)
        elif host:
            match=classify(host,self.draft)
            note=(f"内置规则 · {match.site}" if host in BUILTINS else "只保存域名")
            paint_label(self.info,"当前匹配「"+MODES[match.protection]+"」 · "+note,SUB)
        else:
            paint_label(self.info,"只保存域名，不保留网址路径和参数。",SUB)

    def add(self):
        host=rule_host(self.entry.text())
        if not host or self.store.warning:
            self.entry.setFocus()
            return False
        if host in BUILTINS:
            self.entry.clear()
            self.edited_only.setChecked(False)
            self.search.setText(host)
            self.change_builtin(host,self.mode)
            self.filter_rows()
            self.page(0)
            self.search.selectAll()
            return True
        try:
            self.draft=checked_rules({host:self.mode,**{k:v for k,v in self.draft.items() if k!=host}})
        except ValueError as exc:
            paint_label(self.info,str(exc),WARM)
            return False
        self.entry.clear()
        self.refresh()
        self.scroll.verticalScrollBar().setValue(0)
        self.entry.setFocus()
        return True

    def change(self,host,mode):
        self.draft[host]=mode
        self.refresh()

    def remove(self,host):
        self.draft.pop(host,None)
        self.refresh()

    def refresh(self):
        while self.rows.count():
            row=self.rows.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        for host,mode in self.draft.items():
            if host in BUILTINS:
                continue
            row=QWidget()
            row.setMinimumHeight(36)
            line=box(row,horizontal=True,gap=7)
            text=label()
            text.setText(text.fontMetrics().elidedText(host,Qt.ElideMiddle,240))
            text.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
            text.setAccessibleName(host)
            text.setToolTip(host)
            line.addWidget(text,1)
            switch=menu_button(MODES,partial(self.change,host))
            menu_value(switch,mode)
            switch.setAccessibleName(host+" 的方案")
            line.addWidget(switch)
            clear=button("移除",partial(self.remove,host),"compare")
            clear.setAccessibleName("移除 "+host+" 的规则")
            line.addWidget(clear)
            self.rows.addWidget(row)
        self.custom_tab.setText(f"自定义  {self.rows.count()}")
        self.intro.setVisible(not self.rows.count())
        self.update_state()

    def update_state(self):
        count=len(self.draft.keys() & BUILTINS.keys())
        self.edited_only.setText(f"已修改  {count}")
        self.reset_all.setEnabled(bool(count or self.undo) and not self.store.warning)
        self.reset_all.setText("撤销重置" if self.undo else "全部重置")
        self.reset_all.setToolTip("撤销这次批量重置" if self.undo else "包括搜索范围外的内置规则，不影响自定义域名")
        for row in self.builtins.values():
            row.update_rule(self.draft,self.store.warning)
        if self.edited_only.isChecked():
            self.filter_rows(scroll_top=False)
        self.validate_input()
        changed=self.draft!=self.store.rules
        if self.store.warning:
            paint_label(self.state,self.store.warning,WARM)
        else:
            paint_label(self.state,"有更改待保存" if changed else "保存后下次连接生效",ACCENT if changed else SUB)

    def save(self):
        if self.entry.text().strip():
            if self.pages.currentIndex()!=1:
                self.page(1)
                paint_label(self.info,"还有未添加的网址，请先添加或清空。",WARM)
                return
            if not self.add():
                return
        try:
            self.store.save(self.draft)
        except (ValueError,RuntimeError,OSError) as exc:
            paint_label(self.state,str(exc),WARM)
            return
        self.accept()
