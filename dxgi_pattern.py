"""Opt-in D3D11 test target. The game controller does not import this module."""
import ctypes as c
import hashlib
import os
from pathlib import Path
from threading import Thread
import time

from check_fullscreen import QApplication, Target, win
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QFont

GRID = Path(__file__).resolve().parent / ".local" / "dxgi-pattern" / "grid.dll"
GRID_HASH = "ef7b635b4af1bd9f4e02125eb6840b462443b8bc97bd88078a416079b2621cab"
Times = c.c_double * 2


def library():
    if GRID.resolve()!=GRID or hashlib.sha256(GRID.read_bytes()).hexdigest()!=GRID_HASH:
        raise OSError("图案组件校验失败")
    dll=c.CDLL(str(GRID),winmode=0x800)
    handle=c.c_void_p
    for name,ret,args in (
        ("NewGrid",handle,[handle,c.c_float]),
        ("RunGrid",c.c_int32,[handle]),
        ("SetGrid",None,[handle,c.c_int,c.c_double,c.c_int,c.c_char_p]),
        ("ReadGrid",c.c_uint,[handle,c.POINTER(Times),c.c_uint,c.c_uint]),
        ("StopGrid",None,[handle]),
        ("FreeGrid",None,[handle])):
        f=getattr(dll,name)
        f.argtypes=args
        f.restype=ret
    return dll


class FlipTarget(Target):
    # Let Qt present the waiting screen and own the short-lived test window.
    # Once foreground, only the dedicated DXGI render thread updates it.
    grid=None
    repeat_grid=False
    result=None
    pan_start=0.
    thread=None

    def begin(self,hwnd):
        if hwnd!=int(self.winId()) or win.owner(hwnd)!=os.getpid():
            raise RuntimeError("必须使用本进程的图案窗口")
        self.dll=library()
        self.setUpdatesEnabled(False)
        self.grid=self.dll.NewGrid(hwnd,self.devicePixelRatioF())
        if not self.grid:
            raise RuntimeError("无法创建 2560×1440 的前台图案")
        self.configure_title()
        self.thread=Thread(target=self.run_grid,name="Grid",daemon=True)
        self.thread.start()
        deadline=time.monotonic()+4
        while self.paints<3 and time.monotonic()<deadline:
            self.pump()
            time.sleep(.001)
        if self.paints<3:
            raise RuntimeError("等待原生图案首帧超时")

    def run_grid(self):
        self.result=self.dll.RunGrid(self.grid)

    def stop_grid(self):
        if self.grid:
            self.dll.StopGrid(self.grid)
            # DXGI may need the window thread to process messages on shutdown.
            if self.thread:
                while self.thread.is_alive():
                    QApplication.processEvents()
                    self.thread.join(.003)
            self.dll.FreeGrid(self.grid)
            self.grid=None

    def pump(self):
        if not self.grid:
            return super().pump()
        QApplication.processEvents()
        if self.result is not None:
            raise RuntimeError(f"原生图案停止，窗口失焦或绘制异常 0x{self.result & 0xffffffff:08X}")

    def setWindowTitle(self,title):
        super().setWindowTitle(title)
        if self.grid:
            self.configure_title()

    def configure_title(self):
        image=QImage(1664,64,QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        with QPainter(image) as p:
            p.setPen(Qt.white)
            font=QFont(self.font())
            font.setPixelSize(round(self.fontMetrics().height()*.8*self.devicePixelRatioF()))
            p.setFont(font)
            p.drawText(image.rect(),Qt.AlignCenter,self.windowTitle())
        self.dll.SetGrid(self.grid,self.fps,self.pan_start,self.repeat_grid,bytes(image.constBits()))

    def set_pan(self,start):
        self.pan_start=start
        self.dll.SetGrid(self.grid,self.fps,start,self.repeat_grid,None)

    @property
    def period(self):
        return 1/self.fps

    @period.setter
    def period(self,value):
        self.fps=round(1/value)
        if self.grid:
            self.dll.SetGrid(self.grid,self.fps,self.pan_start,self.repeat_grid,None)

    @property
    def paints(self):
        if not self.grid:
            return self.qt_count
        return self.dll.ReadGrid(self.grid,None,0,0)

    @paints.setter
    def paints(self,value):
        self.qt_count=value

    def timestamps(self):
        n=self.paints
        buf=(Times*n)()
        if self.dll.ReadGrid(self.grid,buf,0,n)!=n:
            raise RuntimeError("获取原生图案时间戳失败")
        return [tuple(pair) for pair in buf]
