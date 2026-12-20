"""Opt-in: isolated production panel, real 90 FPS D3D test window, LSFG 4 2x, round-trip replay."""
from datetime import datetime
import cmath
import io
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import time
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from framekite import LOCAL
from tests.checks.dxgi_pattern import FlipTarget, win, QApplication
from PySide6.QtCore import Signal
from framekite.ui import panel
from framekite.game.profiles import ProfileStore, LOSSLESS
from tests.checks.check_diagnostics import above_engine
from framekite.engines.alternative_session import preflight
from framekite.diagnostics import replay


class SyntheticDemo(FlipTarget):
    finished=Signal()
    def __init__(self,fps,parent):
        super().__init__(SimpleNamespace(size=(2560,1440),fps=fps,bordered=False,markers=False))
        self.setWindowTitle("LSFG 4 · 原生 90 FPS · 仅测试窗口 · Ctrl + Alt + F10 停止")

    def show(self):
        if self.grid:
            return
        self.setWindowTitle("请点一下图案开始 LSFG 4 回放验证  ·  Ctrl + Alt + F10 停止")
        self.showFullScreen()
        self.pump()
        self.raise_()
        self.activateWindow()
        self.windowHandle().requestActivate()
        end=time.monotonic()+9
        hwnd=int(self.winId())
        if win.user.GetForegroundWindow()!=hwnd:
            QApplication.alert(self,4500)
        while win.user.GetForegroundWindow()!=hwnd and time.monotonic()<end:
            self.pump()
            time.sleep(.005)
        if win.owner(hwnd)!=os.getpid() or win.user.GetForegroundWindow()!=hwnd:
            raise RuntimeError("图案没有取得前台焦点。")
        if win.window_geometry(hwnd,os.getpid())[:2]!=(2560,1440):
            raise RuntimeError(f"测试窗口尺寸不符 {win.window_geometry(hwnd,os.getpid())}")
        self.setWindowTitle("LSFG 4 · 原生 90 FPS · 回放验证 · Ctrl + Alt + F10 停止")
        self.begin(hwnd)
        self.set_pan(time.perf_counter()+1)

    def shutdown(self):
        self.stop_grid()
        self.close()


def motion_summary(positions,pts,pitch,mark):
    """Check the two fast passes programmed by dxgi_pattern.cpp, in decoded pixels."""
    if len(positions)!=len(pts) or len(pts)<2 or any(a>=b for a,b in zip(pts,pts[1:])):
        raise RuntimeError("回放网格时间戳不完整。")
    # Unwrap the periodic stripes. At 90 Hz normal motion is 0.022 periods per
    # frame, the rapid sections are about 0.207. Allow occasional missed frames.
    steps=[(b-a+pitch*.5)%pitch-pitch*.5 for a,b in zip(positions,positions[1:])]
    count=sum(abs(v)>.01*pitch for v in steps)
    if count<.90*len(steps):
        raise RuntimeError("回放网格停滞，帧摘要不同也不能证明发生运动。")
    out=dict(intervals=len(steps),moving=count)
    for side,before in (("before",True),("after",False)):
        fast=[(t,s) for t,s in zip(pts[1:],steps) if (t<=mark*1000)==before and s>.10*pitch]
        if len(fast)<20 or fast[-1][0]-fast[0][0]<450:
            raise RuntimeError("标记前后未同时录到快速横移。")
        out[side]=dict(start_ms=fast[0][0],end_ms=fast[-1][0],intervals=len(fast),
                       median_px_per_step=round(statistics.median(s for _,s in fast),3))
    return out


def inspect_grid_motion(data,meta,dpi):
    """Inspect only a small band of the saved 2K test. No live desktop input."""
    w=meta["width"]
    if (w,meta["height"])!=(960,540) or not 1<=dpi<=3:
        raise RuntimeError("网格运动核验需要 2K 图案的 540p 回放与对应显示缩放。")
    pitch=120*dpi*w/2560
    # One Fourier component measures stripe phase even through lossy encoding.
    # Use the strongest row to skip the moving horizontal lines.
    kernel=[cmath.exp(2j*math.pi*x/pitch) for x in range(round(int(w/pitch)*pitch))]
    result=subprocess.run([str(replay.verified_binary()),"-v","error","-nostdin",
        "-protocol_whitelist","pipe","-i","pipe:0","-map","0:v:0","-fps_mode","passthrough",
        "-vf","crop=960:32:0:140,format=gray","-f","rawvideo","pipe:1"],input=data,
        capture_output=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
    band=result.stdout
    stride=32*w
    if result.returncode or len(band)!=stride*len(meta["pts_ms"]):
        raise RuntimeError("回放网格解码不完整。")
    def stripe(i):
        return sum(a*b for a,b in zip(band[i:i+len(kernel)],kernel))/len(kernel)
    positions=[]
    for off in range(0,len(band),stride):
        z=max((stripe(off+y*w) for y in (1,15,30)),key=abs)
        if abs(z)<1:
            raise RuntimeError("回放网格对比度过低，无法确认运动，请检查测试图案和 DPI。")
        positions.append(cmath.phase(z)*pitch/(2*math.pi))
    return motion_summary(positions,meta["pts_ms"],pitch,meta["mark_sec"])


def inspect_replay(store,folder,*,dpi=None):
    records = [(store.read(p),p) for p in store.list_records()]
    report,path = next((r,p) for r,p in records if r["type"]=="mark")
    if not report["test"] or report["settings"]["fg_backend"]!=LOSSLESS:
        raise RuntimeError("诊断包不属于本次图案。")
    meta=report["video"]
    if meta["source"]!="LosslessScaling" or meta["partial"] or report["pictures"]:
        raise RuntimeError("视频来源或前后时长不符。")
    if not (4.70<=meta["mark_sec"]<=5.50 and 4.70<=meta["duration"]-meta["mark_sec"]<=5.50):
        raise RuntimeError("标记两侧不符合 5 秒缓存范围。")
    data=store.video(path)
    # CPU decode and checksum every frame from the saved package. Never read a screen.
    result=subprocess.run([str(replay.verified_binary()),"-v","error","-nostdin",
        "-protocol_whitelist","pipe","-i","pipe:0","-map","0:v:0",
        "-fps_mode","passthrough","-f","framemd5","pipe:1"],input=data,
        capture_output=True,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
    hashes=[row.rsplit(b",",1)[-1].strip() for row in result.stdout.splitlines()
            if row and not row.startswith(b"#")]
    if result.returncode or len(hashes)!=len(meta["pts_ms"]) or len(set(hashes))<80:
        raise RuntimeError("视频无法完整解码或没有足够变化。")
    events=[e for e in report["events"] if e["type"]=="rates" and e.get("base_low") and e.get("low")]
    result=dict(video={k:v for k,v in meta.items() if k!="pts_ms"},bytes=len(data),
                frames=len(hashes),distinct=len(set(hashes)),rates=events[-1])
    if dpi is not None:
        result["grid_motion"]=inspect_grid_motion(data,meta,dpi)
    if folder is not None:
        (folder/"result.json").write_text(json.dumps(result,indent=2),"utf8")
    print(result,flush=True)
    return result


def offline():
    """Verify the LS replay branch with an explicitly synthetic offline fixture."""
    from framekite.diagnostics.diagnostics_store import DiagnosticStore
    from framekite.ui.qt_diagnostics import save_mark
    from framekite.diagnostics.session_record import SessionRecord
    from framekite.game.profiles import validate
    cmd=replay.capture_command(1,640,360)
    cmd[cmd.index("-filter_complex")+1]="testsrc2=size=640x360:rate=60:duration=10.5[v]"
    assert not any("gfxcapture" in p for p in cmd)
    out=subprocess.run(cmd,capture_output=True,timeout=35,creationflags=subprocess.CREATE_NO_WINDOW)
    if out.returncode:
        raise RuntimeError(out.stderr[-400:])
    pipe=io.BytesIO(out.stdout)
    ring=replay.Ring(lossless=True)
    ring.init=replay._box(pipe,b"ftyp")+replay._box(pipe,b"moov")
    index=0
    while pipe.tell()<len(out.stdout):
        index+=1
        ring.add(index*.25,replay._box(pipe,b"mdat",replay._box(pipe,b"moof")))
    with TemporaryDirectory(dir=LOCAL) as temp:
        store=DiagnosticStore(Path(temp)/"diagnostics")
        log=SessionRecord(validate(dict(fg_backend=LOSSLESS,multiplier=2)),180,True)
        log.accept(dict(type="alternative_active",name="LSFG 4",width=640,height=360))
        log.accept(dict(type="rates",base=30.,base_low=30.,base_source="game",fps=60.,low=60.))
        log.mark(False)
        report,images=log.take("mark")
        save_mark(store,report,images,ring.snapshot(5.25))
        print("OFFLINE · synthetic data only",flush=True)
        inspect_replay(store,Path(temp))


def main():
    app=QApplication([])
    app.setQuitOnLastWindowClosed(False)
    panel.style_app(app)
    folder=LOCAL/datetime.now().strftime("ls-video-%Y%m%d-%H%M%S")
    folder.mkdir()
    print(folder,flush=True)
    store=ProfileStore(folder/"profiles.json")
    store.save(dict(store.current,fg_backend=LOSSLESS,multiplier=2))
    preflight(store.current,refresh=180)
    replay.verified_binary()
    replay.verified_binary("ffprobe")
    # Match check_ls_session: the grid must be the very first top-level native
    # window. Creating the hidden controller first can consume activation.
    window=SyntheticDemo(90,None)
    window.show()
    dpi=window.devicePixelRatioF()
    end=time.monotonic()+15.9
    p=panel.Panel(store)
    d=p.diagnostics
    marked=False
    above=False
    try:
        assert not d.pictures.isEnabled() and not d.replay.isChecked()
        d.replay.click()
        assert d.replay.isChecked()
        with patch.object(panel,"Demo",return_value=window):
            p.toggle(90)
        while time.monotonic()<end:
            app.processEvents()
            if not p.session or not p.demo:
                raise RuntimeError(p.detail.text() or "用户停止了测试。")
            p.demo.pump()
            if win.user.GetForegroundWindow()!=int(p.demo.winId()):
                raise RuntimeError("测试失焦。")
            if p.hud.isVisible() and p.overlay_ids and not above:
                above=above_engine(p)
            if d.capture and d.capture.error:
                raise RuntimeError(d.capture.error)
            if not marked and d.capture and d.capture.ready() and d.mark_button.isEnabled():
                print("ready",d.capture.status(),"hud",above,flush=True)
                d.mark_button.click()
                marked=bool(d.record.pending)
            elif marked and not d.record.pending:
                break
            time.sleep(.002)
        else:
            raise RuntimeError("未完成回放测试 "+d.buffer_status.text())
    finally:
        if p.session:
            p.stop()
        end=time.monotonic()+9
        while (p.session or d.saves) and time.monotonic()<end:
            app.processEvents()
            time.sleep(.005)
        p.close()
        app.processEvents()
        if window.grid:
            window.shutdown()
    if p.session or d.hotkey or d.capture:
        raise RuntimeError("会话清理异常。")
    inspect_replay(d.store,folder,dpi=dpi)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--foreground",action="store_true",help="Opt in to the 2K desktop test")
    mode.add_argument("--verify-grid",metavar="NAME",help="Recheck a saved ls-video-YYYYMMDD-HHMMSS test")
    parser.add_argument("--dpi",type=float,help="Scale of the saved grid, e.g. 1.25 for 125%%")
    args=parser.parse_args()
    if args.verify_grid:
        from framekite.diagnostics.diagnostics_store import DiagnosticStore
        if not re.fullmatch(r"ls-video-[0-9]{8}-[0-9]{6}",args.verify_grid) or not args.dpi:
            parser.error("请指定测试目录名和 --dpi 对应的缩放值。")
        archive=LOCAL/args.verify_grid/"diagnostics"
        if not archive.is_dir() or archive.resolve()!=archive:
            parser.error("未找到对应的独立测试记录。")
        inspect_replay(DiagnosticStore(archive),None,dpi=args.dpi)
    elif args.foreground:
        main()
    else:
        offline()
