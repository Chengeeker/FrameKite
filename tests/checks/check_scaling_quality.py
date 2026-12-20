"""Foreground opt-in. Compare lossless pixels from our own 1080p pattern at 1440p.

No game, desktop screenshots, user settings, driver shortcuts or external files.
"""
from datetime import datetime
import argparse
import json
import math
import os
import statistics
import time

from framekite import LOCAL
from tests.checks.check_scaling import (QApplication, QImage, QColor, QPainter, Pattern, MARKERS,
                           SCALERS, run_case, engine, win)
from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QFont, QPainterPath, QPen, QPolygonF
from framekite.diagnostics.live_metrics import FrameRates


X, Y, W, H = 735, 315, 450, 108
BG = QColor("#182127")
PAPER = QColor("#eeeeea")


def font(px):
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(px)
    f.setHintingPreference(QFont.PreferNoHinting)
    return f


def pattern(scale=1):
    """Rasterize the same glyph paths and lines directly at the requested size."""
    frame = QImage(round(W*scale),round(H*scale),QImage.Format_RGB32)
    frame.fill(BG)
    with QPainter(frame) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale,scale)
        for x,y,size,line in ((12,28,17,"任务详情    追踪目标    旋转视角"),
                              (12,53,13,"探索进度  68%     距离 1,280 m"),
                              (12,86,20,"画面设置     120 FPS")):
            path = QPainterPath()
            path.addText(x,y,font(size),line)
            p.fillPath(path,PAPER)
        p.setPen(QPen(PAPER,1.05))
        p.drawEllipse(QRectF(289.5,13.5,74,74))
        p.drawEllipse(QRectF(304,28,45,45))
        p.drawPolyline(QPolygonF([QPointF(278,51),QPointF(327,9),QPointF(372,52),
                                  QPointF(325,94),QPointF(278,51)]))
        # A long isolated thin line with nonintegral gradient for edge displacement.
        p.setPen(QPen(PAPER,1.45))
        p.drawLine(QPointF(383,11),QPointF(431,97))
    return frame


class Sheet(Pattern):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("画面缩放与帧率  ·  无声图案")
        self.art = pattern()
        self.status = "正在准备"
        self.start = time.perf_counter()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.scale(1/self.devicePixelRatioF(),1/self.devicePixelRatioF())
            p.fillRect(0,0,1920,1080,QColor("#12191d"))
            p.drawImage(X,Y,self.art)
            p.setPen(PAPER)
            p.setFont(font(21))
            p.drawText(QRectF(0,248,1920,38),Qt.AlignCenter,self.status)
            p.setPen(QColor("#b1bfbe"))
            p.setFont(font(16))
            p.drawText(QRectF(0,672,1920,32),Qt.AlignCenter,
                       "无声图案测试    ·    切出窗口或按 Ctrl + Alt + F10 停止")
            t = time.perf_counter()-self.start
            p.fillRect(185+int(1500*(t/2.8 % 1)),785,38,32,QColor("#72ebbf"))
            for x,y,color in MARKERS:
                p.fillRect(round(1920*x)-13,round(1080*y)-13,26,26,QColor(*color))


def crop(image):
    if (image.width(),image.height()) != (2560,1440):
        raise RuntimeError("本对照需要 2560 × 1440 输出")
    return image.copy(X*4//3,Y*4//3,W*4//3,H*4//3)


def difference(image, reference):
    """Mean absolute luma error and edge-center variation, no JPEG or resizing."""
    def grey(q):
        pixels = q.convertToFormat(QImage.Format_Grayscale8)
        return [bytes(pixels.constScanLine(y))[:pixels.width()] for y in range(pixels.height())]
    a,b = grey(image),grey(reference)
    def mae(start,end):
        return round(statistics.fmean(abs(x-y) for ra,rb in zip(a,b)
                       for x,y in zip(ra[start:end],rb[start:end])),4)
    errors = []
    for y in range(21,122):
        start,end = 502,589
        def center(row):
            values = [max(0,x-row[start]) for x in row[start:end]]
            if not sum(values):
                raise ValueError("测试斜线缺失")
            return sum(i*v for i,v in enumerate(values))/sum(values)
        errors.append(center(a[y])-center(b[y]))
    return dict(text_mae=mae(0,359),icon_mae=mae(365,501),
                diagonal_rms_px=round(math.sqrt(statistics.fmean(e*e for e in errors)),5))


def render(folder,results):
    reference = pattern(4/3)
    report = {}
    rows = []
    for label,data in results.items():
        patch = crop(data["frame"])
        rows.append((label,patch))
        details = difference(patch,reference)
        if data.get("stack"):
            details["stack"] = data["stack"]
        details.update(overlay=data["desktop"],component=data["loaded"],selected=data["selected"])
        if data["rates"]:
            trace = data["trace"]
            fast = [s["fps"] for s in data["quick"] if s["fps"]]
            deltas = []
            for s in data["quick"]:
                t = s["stamp"]
                if trace[0]+.5 < t < trace[-1]:
                    recent = FrameRates.current([v for v in trace if v <= t])
                    if recent and s["fps"]:
                        deltas.append(abs(recent-s["fps"]))
            details.update(samples=len(fast),presents=len(trace),aligned=len(deltas),
                median_abs_fps_diff=round(statistics.median(deltas),3) if deltas else None)
        report[label] = details
        if data["variants"]:
            samples = {}
            for mode, image in data["variants"]:
                tile = crop(image)
                samples[mode] = tile
                if mode == 4:
                    if tile != patch:
                        raise RuntimeError("同进程切回文字平滑后像素不一致")
                    continue
                rows.append((SCALERS[mode][0],tile))
                report[SCALERS[mode][0]] = difference(tile,reference)
            if set(samples)!=set(SCALERS) or len({bytes(v.constBits()) for v in samples.values()})!=4:
                raise RuntimeError("四档输出不完整或没有实际切换")
            # Only these synthetic sample tiles are for the in-app comparison.
            for mode,tile in samples.items():
                if not tile.convertToFormat(QImage.Format_RGB32).save(str(folder/f"sample-{mode}.png")):
                    raise RuntimeError("试片未保存")
    rows.append(("原生 1440p 参考",reference))
    card = QImage(844,62+len(rows)*156,QImage.Format_RGB32)
    card.fill(QColor("#10161b"))
    with QPainter(card) as p:
        p.setPen(PAPER)
        p.setFont(font(18))
        p.drawText(22,35,"窗口缩放    1920 × 1080 → 2560 × 1440     ·     同一位置，原像素截取")
        for n,(label,image) in enumerate(rows):
            y = 54+n*156
            p.drawImage(223,y,image)
            p.setFont(font(17))
            p.setPen(QColor("#72ebbf") if "Catmull" in label else PAPER)
            p.drawText(22,y+77,label)
    if not card.save(str(folder/"comparison.png")):
        raise RuntimeError("对比图保存失败")
    (folder/"scores.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf8")
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-fg",action="store_true")
    parser.add_argument("--hot",action="store_true",help="Cycle all filters on one 4× worker and check the two HUD layers.")
    parser.add_argument("--mode",type=int,nargs="+",choices=SCALERS,default=[2,4,1,3])
    args = parser.parse_args()
    app = QApplication([])
    engine.ensure_engine_available()
    engine.verify_files()
    window = Sheet()
    results = {}
    folder = LOCAL/datetime.now().strftime("scaler-test-%Y%m%d-%H%M%S")
    folder.mkdir(exist_ok=False)
    print(folder,flush=True)
    try:
        window.show()
        window.raise_()
        window.activateWindow()
        hwnd = int(window.winId())
        deadline = time.monotonic()+42
        while win.user.GetForegroundWindow()!=hwnd and time.monotonic()<deadline and window.isVisible():
            app.processEvents()
            time.sleep(.01)
        app.processEvents()
        if win.user.GetForegroundWindow()!=hwnd:
            raise RuntimeError("无声窗口没有取得前台")
        geometry = win.window_geometry(hwnd,os.getpid())
        if not geometry or geometry[:2]!=(1920,1080) or win.bounds(hwnd,None,True)[1]!=(2560,1440):
            raise RuntimeError(f"需要 1080p → 1440p，当前为 {geometry}")
        modes = [(m,0,0) for m in args.mode]
        if args.with_fg:
            modes.extend(((4,1,0),(4,1,1)))
        if args.hot:
            modes = [(4,1,0)]
        for i,(mode,fg,nv) in enumerate(modes,1):
            if win.user.GetForegroundWindow()!=hwnd or not window.isVisible():
                break
            title = SCALERS[mode][0]+("  4×" if args.hot else "  2×" if fg else "")+(" + NV" if nv else "")
            window.status = f"{i} / {len(modes)}     {title}"
            window.repaint()
            app.processEvents()
            results[title] = run_case(app,window,mode,fg,inspect=True,nv_overlay=nv,
                                      cycle=(2,1,3,4) if args.hot else ())
    finally:
        window.close()
        app.processEvents()
        if results:
            render(folder,results)
    if len(results)!=len(modes):
        raise RuntimeError("未完成全部测试")
    engine.ensure_engine_available()


if __name__ == "__main__":
    main()
