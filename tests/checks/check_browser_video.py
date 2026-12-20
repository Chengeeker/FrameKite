"""Foreground opt-in with an isolated browser, local A/V clip, and the actual video session."""
import argparse
import ctypes as c
import json
import math
import os
from pathlib import Path
import secrets
import statistics as stats
import subprocess
import sys
import tempfile
import threading
import time
from tests.checks.check_video_display import playback_display,display_state
from collections import Counter
from datetime import datetime

from tests.checks.check_video_clip import LAB,page
from tests.checks import check_video_win as probe
from framekite.video.browser_target import foreground,locations,FocusGuard
from framekite.video.video_session import VideoSession,preflight
from framekite.video.video_profiles import Video,DEFAULT_VIDEO
from framekite.video import video_regions as regions
from framekite import windows_api as win

sys.path.insert(0,str(LAB/"analysis"))
import numpy as np

CASES={
    "original":None, "ls":Video(), "x3":Video(multiple=3),
    "adaptive":Video(adaptive=True,target=120), "text":Video(protection="both"),
    "rife":Video(generator="rife"), "rife_text":Video(generator="rife",protection="both"),
    "daily":DEFAULT_VIDEO,"film":Video(generator="quality",protection="bottom"),
    "quality":Video(generator="quality"),"vsr":Video(generator="rife",scale=True,scaler="vsr"),
    "vsr_only":Video(generate=False,scale=True,scaler="vsr"),
    "anime":Video(scale=True,scaler="anime"),"ls1":Video(scale=True,scaler="ls1"),
    "anime_only":Video(scale=True,scaler="anime",generate=False),
    "ls1_only":Video(scale=True,scaler="ls1",generate=False),
    "nis":Video(scale=True,scaler="nis"),"cunny":Video(scale=True,scaler="cunny",generate=False),
    "fsrcnnx":Video(scale=True,scaler="fsrcnnx",generate=False),
}

def strips(w,h):
    return [(0,round(h*.5)-2,w,5),(0,round(h*.105),w,round(h*.072)),
            (0,round(h*.88),w,round(h*.07)),(0,round(h*.316),w,1)]


def limits(stream):
    pix=np.frombuffer(stream,np.uint8).reshape(-1,4)
    ok=(pix[:,1]>180)&(pix[:,2]<70)&(pix[:,0]<170)&(pix[:,0]>80)
    points=np.flatnonzero(ok)
    if len(points)<5 or points[-1]-points[0]<len(pix)*.43:
        return
    return int(points[0]),int(points[-1])+1


def read_content(capture,source,stop):
    # Test-only colored outline determines video bounds independently of browser
    # decoration, letterboxing, Windows DPI scaling and the chosen upscaler.
    end=time.monotonic()+1.5
    while time.monotonic()<end and not stop.is_set() and source.still_selected():
        row=capture.next()
        if row:
            x,y=[limits(v) for v in row[1]]
            if x and y:
                width=x[1]-x[0]
                height=y[1]-y[0]
                if abs(width/height-16/9)<.035:
                    return x[0],y[0],width,height
        stop.wait(.006)
    raise RuntimeError("未能定位放大后的视频画面")


def track_pixels(width,data,normalize=False,wide=False):
    # Magenta disc, bright timing patch, text on a neutral strip, source frame id.
    row=np.frombuffer(data[0],np.uint8).reshape(5,width,4)[2]
    bright=float(row[round(.048*width):round(.083*width),1].mean())
    r=row[:,2]
    pos=np.where((r>175)&(row[:,1]<125)&(row[:,0]<190)&(row[:,0]>45))[0]
    x=round((float(pos.mean())+.5)*1280/width,3) if pos.size>width*.025 else None
    code=sum(1<<j for j in range(10 if wide else 9) if data[3][4*round(width*(49+j*26)/1280)+1]>153)
    masks=[]
    for span in data[1:3]:
        gray=np.frombuffer(span,dtype=np.uint8).reshape(-1,width,4)[:,:,1]
        if normalize:
            gray=gray[np.minimum(gray.shape[0]-1,((np.arange(52)+.5)*gray.shape[0]/52).astype(int))][:,
                      np.minimum(width-1,((np.arange(1280)+.5)*width/1280).astype(int))]
        cols=gray.shape[1]
        # Normalize the moving text by translation only. Do not compensate local warping.
        mask=gray>150
        if normalize:
            mask[:,:12]=False
            mask[:,-12:]=False
        xx=np.flatnonzero(mask.any(axis=0))
        if len(xx)<5 or xx[0]==0 or xx[-1]>=cols-1:
            masks.append(None)
            continue
        left=int(xx[0])
        sampled=mask[::2,left:left+int(cols*.48):2]
        size=(int(cols*.48)+1)//2
        if sampled.shape[1]<size:
            sampled=np.pad(sampled,((0,0),(0,size-sampled.shape[1])))
        bits=np.packbits(sampled,bitorder='little').tobytes()
        masks.append((int.from_bytes(bits,'little'),int(xx[-1]-xx[0]),left))
    return bright,x,int(code),masks


def describe(values):
    if not len(values):
        return {}
    return dict(n=len(values),med=round(float(np.median(values)),2),
                p05=round(float(np.percentile(values,5)),2),p95=round(float(np.percentile(values,95)),2))


def shape_metrics(masks,reference):
    valid=[a for a in masks if a is not None]
    if not valid or not reference:
        return {}
    pairs=[(a,a.bit_count()) for a in reference]
    diffs=[]
    for value,width,x in valid:
        n=value.bit_count()
        diffs.append(100*min((value^r).bit_count()/(n+size) for r,size in pairs))
    return dict(disagreement_pct=describe(diffs),width=describe([s[1] for s in valid]),
                over_20pct=sum(d>20 for d in diffs),missing=len(masks)-len(valid))


def templates(masks):
    # Both subtitle lines and both (encoded / browser-composited) scrolling labels.
    refs=[]
    for val,count in Counter(m[0] for m in masks if m is not None).most_common(120):
        if all((val^x).bit_count()>.075*(val.bit_count()+x.bit_count()) for x in refs):
            refs.append(val)
            if len(refs)>=16:
                break
    return refs


class Readback:
    def __init__(self,hwnd,pid,source,region=None,*,clock=False,fps=30):
        self.source=source
        self.region=region
        self.hwnd=hwnd
        self.pid=pid
        self.rows=[]
        self.error=""
        self.size=()
        self.content=None
        self.signal=None
        self.clock=clock
        self.wide=fps==60
        self.edges=[]
        self.stop=threading.Event()
        self.worker=threading.Thread(target=self._run,daemon=True,name="Test strips")
        self.worker.start()

    def _run(self):
        capture=None
        try:
            def spans(w,h):
                if self.clock:
                    x,y,w,h=self.content or (0,0,w,h)
                    return [(x+round(.048*w),y+round(.5*h),max(1,round(.032*w)),1)]
                if self.content:
                    l,t,width,height=self.content
                    return [(l+x,t+y,cw,ch) for x,y,cw,ch in strips(width,height)]
                if self.region and h==self.region[3]-self.region[1] and h!=self.source.geometry[1]:
                    top=self.region[1]
                    return [(x,max(0,min(h-height,y-top)),width,height)
                            for x,y,width,height in strips(w,self.source.geometry[1])]
                return strips(w,h)
            if self.source.fullscreen:
                capture=probe.Capture(self.hwnd,self.pid,spans)
            else:
                capture=probe.Capture(self.hwnd,self.pid,lambda w,h:[(0,h//2,w,1),(w//2,0,1,h)])
                self.content=read_content(capture,self.source,self.stop)
                capture.set_areas(spans)
                print("video bounds",self.content,flush=True)
            self.size=capture.w,capture.h
            while not self.stop.is_set():
                if not self.source.still_selected():
                    break
                data=capture.next()
                if not data:
                    self.stop.wait(.0018)
                    continue
                stamp,pixels=data
                arrival=time.monotonic()
                if self.clock:
                    self.rows.append((stamp,arrival,sum(pixels[0][1::4])/max(1,len(pixels[0])//4)))
                    continue
                width=self.content[2] if self.content else capture.w
                result=track_pixels(width,pixels,self.content is not None,self.wide)
                if not self.rows:
                    self.signal=(result[:3],tuple(np.frombuffer(pixels[0],np.uint8).reshape(-1,4).max(axis=0).tolist()))
                self.rows.append((stamp,arrival,*result))
        except Exception as exc:
            self.error=repr(exc)
        finally:
            if capture:
                capture.close()

    def close(self):
        self.stop.set()
        self.worker.join(4)
        if self.worker.is_alive():
            raise RuntimeError("读取结束超时")

    def report(self,audio,fps,refs=None):
        result={"size":self.size,"frames":len(self.rows),"error":self.error,"content":self.content}
        if len(self.rows)<10:
            return result, None
        ts=[r[0] for r in self.rows]
        duration=max(.01,ts[-1]-ts[0])
        flashes=[]
        for a,b in zip(self.rows,self.rows[1:]):
            if a[2]<138<=b[2] and (not flashes or b[0]-flashes[-1]>.45):
                flashes.append(b[0])
        sync=[]
        for f in flashes:
            if audio.events:
                gap=f-min(audio.events,key=lambda t:abs(f-t))
                if abs(gap)<.35:
                    sync.append(round(gap*1000,2))
        self.edges=flashes
        gaps=[(b-a)*1000 for a,b in zip(ts,ts[1:])]
        result.update(duration=round(duration,3),received_hz=round((len(ts)-1)/duration,2),
                      longest_gap_ms=round(max(gaps),2),over_100ms=sum(t>100 for t in gaps),
                      read_age_ms=describe([(row[1]-row[0])*1000 for row in self.rows]),
                      flashes=len(flashes),av_ms=describe(sync),samples_ms=sync)
        if self.clock:
            return result,None
        result["motion_full_hz"]=round(sum(a[3] is not None and b[3] is not None and
                abs(a[3]-b[3])>2 for a,b in zip(self.rows,self.rows[1:]))/duration,2)
        # Source centres: 256+16*k. In-betweens have a centre well off this lattice.
        for key,keep in [("all",lambda t:True),("in_video",lambda t:.3<t<5.7),("web",lambda t:6.3<t<11.7)]:
            sample=[r for r in self.rows if keep(r[4]/fps)]
            if len(sample)<2:
                continue
            positions=[r[3] for r in sample if r[3] is not None]
            inter=[x for x in positions if abs((x+8)%16-8)>3.]
            d=[(b[0]-a[0],abs(b[3]-a[3])) for a,b in zip(sample,sample[1:])
               if a[3] is not None and b[3] is not None and 0<b[0]-a[0]<.10]
            seconds=sum(v[0] for v in d)
            result[key]=dict(samples=len(sample),disc=len(positions),intermediate=len(inter),
                moved_hz=round(sum(v[1]>2 for v in d)/max(seconds,.01),2),
                delta=describe([v[1] for v in d]),seconds=round(seconds,2))
        rows=[[s[5][n] for s in self.rows] for n in (0,1)]
        if refs is None:
            # The high-rate HTML comment can outnumber the encoded one six to
            # one. Ensure both typefaces make it into the reference set.
            refs=[templates([m for m,r in zip(data,self.rows) if r[4]<6*fps])+
                  templates([m for m,r in zip(data,self.rows) if r[4]>=6*fps]) for data in rows]
        for k,data,ref in zip(("comments","subtitles"),rows,refs):
            if self.region and (k=="subtitles" or self.region[1]):
                continue
            result[k]=shape_metrics(data,ref)
            for key,keep in (("in_video",lambda t: .3<t<5.7),("web",lambda t:6.3<t<11.7)):
                if key in result:
                    result[key][k]=shape_metrics([m for m,r in zip(data,self.rows) if keep(r[4]/fps)],ref)
        return result,refs

class StopTest(Exception):
    pass


class BrowserChild:
    """Chrome can hand a fresh profile to a standard-integrity process and exit."""
    def __init__(self,proc,profile,token):
        self.proc,self.args,self.pid=proc,proc.args,proc.pid
        self.profile,self.token=Path(profile),token
        self.handle=None
        self.next_search=0.

    def locate(self):
        if self.handle or self.proc.poll() is None:
            return True
        if time.monotonic()<self.next_search:
            return False
        self.next_search=time.monotonic()+.55
        # Return only the ID matching both our one-time page and the new temporary
        # profile. No broad window selection, logging of command lines or module access.
        powershell=Path("C:/Program Files/PowerShell/7/pwsh.exe")
        name=Path(self.args[0]).name
        if name not in ("chrome.exe","msedge.exe"):
            raise ValueError("Unsupported browser")
        script=("$rows=Get-CimInstance Win32_Process -Filter \"Name='"+name+
                "'\" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($env:LAB_FOLDER) "
                "-and $_.CommandLine.Contains($env:LAB_PAGE) -and $_.CommandLine -notmatch '--type=' };"
                "$rows | Select-Object -ExpandProperty ProcessId")
        out=subprocess.run([str(powershell),"-NoProfile","-NonInteractive","-Command",script],
                           capture_output=True,timeout=6,creationflags=subprocess.CREATE_NO_WINDOW,
                           env=dict(os.environ,LAB_FOLDER=str(self.profile),LAB_PAGE="video-"+self.token+".html"))
        if not out.stdout.strip().isdigit():
            return False
        pid=int(out.stdout.strip())
        from framekite.video.browser_target import image_path
        if image_path(pid)!=Path(self.args[0]):
            return False
        handle=win.kernel.OpenProcess(0x100000|0x1000,False,pid)
        if not handle:
            return False
        self.handle=win.w.HANDLE(handle)
        self.pid=pid
        return True

    def poll(self):
        if not self.handle:
            return self.proc.poll()
        return None if win.kernel.WaitForSingleObject(self.handle,0)==258 else 0

    def wait(self,timeout):
        if not self.handle:
            return self.proc.wait(timeout)
        if win.kernel.WaitForSingleObject(self.handle,int(timeout*1000))!=0:
            raise subprocess.TimeoutExpired("isolated browser",timeout)

    def release(self):
        if self.handle:
            win.kernel.CloseHandle(self.handle)


def visible_browser(child,token,browser):
    name=c.create_unicode_buffer(640)
    active=foreground(only=browser)
    if not active or active.pid!=child.pid:
        return
    win.user.GetWindowTextW(active.hwnd,name,len(name))
    if "VideoLab "+token in name.value and active.still_selected():
        if "paused" in name.value or "error" in name.value:
            raise RuntimeError("本地测试视频未自动播放。")
        if "VideoLab "+token+" ready" in name.value:
            return active


def test_handle(child,token):
    if not child.handle or child.poll() is not None:
        return None
    matches=[]
    @c.WINFUNCTYPE(win.w.BOOL,win.w.HWND,win.w.LPARAM)
    def only_ours(hwnd,_):
        if win.owner(hwnd)==child.pid and win.user.IsWindowVisible(hwnd):
            caption=c.create_unicode_buffer(640)
            cls=c.create_unicode_buffer(150)
            win.user.GetWindowTextW(hwnd,caption,len(caption))
            win.user.GetClassNameW(hwnd,cls,len(cls))
            if "VideoLab "+token in caption.value and cls.value=="Chrome_WidgetWin_1":
                matches.append(hwnd)
        return True
    win.user.EnumWindows(only_ours,0)
    return matches[0] if len(matches)==1 else None


def last_input():
    value=(win.w.DWORD*2)(8,0)
    return value[1] if win.user.GetLastInputInfo(c.byref(value)) else None


def playback_stage(child,token):
    hwnd=test_handle(child,token)
    if not hwnd:
        return "no-test"
    data=c.create_unicode_buffer(256)
    win.user.GetWindowTextW(hwnd,data,len(data))
    prefix="VideoLab "+token+" "
    if data.value.startswith(prefix):
        marker=data.value[len(prefix):].split(" ")[0]
        if marker in ("ready","paused","error") or marker.startswith("waiting-"):
            return marker[:30]
    return "loading"


def launch(exe,profile,uri,small,visible=False,software=False,tab=False):
    args=[str(exe),"--user-data-dir="+str(profile),"--no-first-run","--no-default-browser-check",
          "--disable-background-networking","--disable-sync","--disable-extensions","--disable-background-mode",
          "--autoplay-policy=no-user-gesture-required","--disk-cache-size=1048576",
          "--disable-features=Translate,msEdgeFirstRunExperience"+(",CalculateNativeWinOcclusion" if visible else "")]
    if visible:
        args+=["--disable-backgrounding-occluded-windows","--disable-renderer-backgrounding"]
    if software:
        args+=["--disable-accelerated-video-decode"]
    if small:
        args+=["--window-size=1120,670","--window-position=88,62",uri if tab else "--app="+uri]
    else:
        args+=["--start-fullscreen",uri]
    return subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def close_child(child,token):
    # Close only windows from this exact process, which was created with a fresh user-data-dir.
    if not child.locate() or child.poll() is not None:
        return
    @c.WINFUNCTYPE(win.w.BOOL,win.w.HWND,win.w.LPARAM)
    def target(hwnd,_):
        if win.owner(hwnd)==child.pid:
            cls=c.create_unicode_buffer(256)
            win.user.GetClassNameW(hwnd,cls,len(cls))
            if cls.value=="Chrome_WidgetWin_1":
                win.user.PostMessageW(win.w.HWND(hwnd),0x10,0,0)
        return True
    win.user.EnumWindows(target,0)
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # Never enumerate or kill existing processes. The handle is the isolated test child.
        if not child.handle and child.poll() is None and any("--user-data-dir=" in str(a) and "video-test-" in str(a) for a in child.args):
            child.proc.terminate()
            child.wait(timeout=4)
        else:
            raise RuntimeError("独立测试浏览器未及时退出")


def run_case(name,source,child,seconds,fps,refs,deadline,audio):
    config=CASES[name]
    print("start",name,flush=True)
    output,session=None,None
    last,region={},None
    models=Counter()
    grids=Counter()
    active=None
    source_reader=None
    start=time.monotonic()
    try:
        if config:
            session=VideoSession(config,source)
            session.start()
            guard=FocusGuard(source)
            while time.monotonic()-start<22:
                if time.monotonic()>=deadline:
                    raise StopTest("已到预告时限")
                state=guard.state()
                if state=="pending":
                    time.sleep(.01)
                    continue
                if state!="active":
                    raise StopTest("失去前台窗口 "+state)
                while not session.events.empty():
                    data=session.events.get_nowait()
                    if data["type"]!="rates":
                        print("session",data,flush=True)
                    if data["type"]=="done":
                        if not data["error"]:
                            raise StopTest(data["reason"])
                        raise RuntimeError(data["error"]+" "+session.last_problem)
                    if data["type"]=="rates":
                        last=data
                    if data["type"]=="active":
                        active=data
                        break
                if active:
                    break
                time.sleep(.012)
            if not active:
                raise RuntimeError("未确认实际输出 "+str(last))
            hwnd,pid=active["output"],active["worker"]
            if active["region"]:
                region=regions.read_region(hwnd)
                if active["region"]!=region:
                    raise RuntimeError("输出区域回读不一致")
            print("ready",name,round(time.monotonic()-start,2),active.get("region"),flush=True)
        else:
            hwnd,pid=source.target
        if not source.still_selected():
            raise StopTest("图案失焦。")
        end=min(time.monotonic()+seconds,deadline)
        if end-time.monotonic()<2:
            raise StopTest("已到预告时限")
        geometry=dict(source=regions.bounds(source.hwnd),output=regions.bounds(hwnd))
        audio.reset()
        output=Readback(hwnd,pid,source,region,fps=fps)
        if config:
            source_reader=Readback(*source.target,source,clock=not region,fps=fps)
        baseline_start=time.monotonic()
        while time.monotonic()<end:
            if not source.still_selected() or child.poll() is not None:
                raise StopTest("已离开测试窗口")
            audio.poll()
            if time.monotonic()-baseline_start>3.25:
                if not audio.events:
                    raise StopTest("测试音轨无有效同步信号，提前结束")
                if not config and (len(output.rows)<12 or sum(r[3] is not None for r in output.rows)<6):
                    raise StopTest("测试视频的运动标记缺失 "+str(dict(received=len(output.rows),
                        signal=output.signal,content=output.content,size=output.size,power=display_state(),error=output.error)))
            if output.error:
                raise RuntimeError(output.error)
            if session:
                while not session.events.empty():
                    data=session.events.get_nowait()
                    if data["type"]=="rates":
                        last=data
                        if last.get("model"):
                            models.update([last["model"]])
                        if last.get("analyzedWidth"):
                            grids.update([str(last["analyzedWidth"])+"x"+str(last["analyzedHeight"])])
                    if data["type"]=="done":
                        if data["error"]:
                            raise RuntimeError(data["error"]+" "+session.last_problem)
                        raise StopTest(data["reason"])
            if region and regions.read_region(hwnd)!=region:
                raise RuntimeError("文字保护区域发生变化")
            time.sleep(.005)
        audio.poll()
    finally:
        if output:
            output.close()
        if source_reader:
            source_reader.close()
        if session:
            session.cancel.set()
            session.thread.join(10)
            if session.thread.is_alive():
                raise StopTest("视频会话没有及时释放")
    info,new_refs=output.report(audio,fps,refs)
    if source_reader:
        source_info,_=source_reader.report(audio,fps,refs)
        if region:
            info["region_readback"]=region
            info["uncovered_browser_bands"]=source_info
        else:
            info["source_clock"]=source_info
        matches=[]
        for f in output.edges:
            if source_reader.edges:
                gap=f-min(source_reader.edges,key=lambda t:abs(f-t))
                if abs(gap)<.30:
                    matches.append(round(gap*1000,2))
        info["paired_delay_ms"]=describe(matches)
        info["paired_samples_ms"]=matches
        print("paired delay",info["paired_delay_ms"],"motion incl gaps",info.get("motion_full_hz"),flush=True)
    rates=info.get("all",{})
    print(name,info["frames"],"received",info.get("received_hz"),"motion",rates.get("moved_hz"),
          "between",rates.get("intermediate"),"sync",info.get("av_ms"),"peak",audio.max_sample,flush=True)
    return dict(readback=info,engine=last,models=models,motion_grids=grids,geometry=geometry,audio=dict(peak=audio.max_sample,packets=audio.packets,
                timestamp_error=audio.bad,count=len(audio.events))),new_refs


def driver_probe(target,deadline):
    """Check the GPU against known pixels concurrently with only the synthetic clip."""
    from framekite.video import video_rife as v
    v.verify()
    args=[str(v.HOST),"-NoProfile","-NonInteractive","-MTA","-File",str(v.HOST_SCRIPT),"-ProbeEnhance"]
    with subprocess.Popen(args,cwd=v.APP,creationflags=subprocess.CREATE_NO_WINDOW,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        end=min(deadline,time.monotonic()+8)
        try:
            while proc.poll() is None:
                if not target.still_selected() or time.monotonic()>=end:
                    raise StopTest("测试窗口已切换或驱动探测超时")
                time.sleep(.03)
            data=[json.loads(line) for line in proc.stdout if line.startswith(b'{')]
            print("VSR on test image",[(r.get("width"),r.get("engaged"),r.get("changed")) for r in data],flush=True)
            return data
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=2)


def panel_smoke(source,deadline,*,expected_site=None,rules=None):
    """Post WM_HOTKEY only to our own Qt panel and its worker. No simulated keyboard input."""
    from unittest.mock import patch
    from framekite.ui import panel, qt_video
    from framekite.video.video_profiles import VideoStore,SiteStore,AUTO_VIDEO
    if time.monotonic()+9>deadline or not source.still_selected():
        raise StopTest("面板验证剩余时间不足或已失焦")
    app=panel.QApplication.instance() or panel.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    panel.style_app(app)
    with tempfile.TemporaryDirectory(dir=LAB,prefix="test-panel-") as folder:
        prefs=Path(folder)
        VideoStore(prefs/"video.json").save("video",AUTO_VIDEO if expected_site else DEFAULT_VIDEO)
        if rules:
            SiteStore(prefs/"video-sites.json").save(rules)
        ui=panel.Panel(panel.ProfileStore(prefs/"profiles.json"))
        v=ui.video
        result={"registered":v.registered,"game_probe":ui._game_probe_started}
        def locked(config,requested=None,**kwargs):
            if requested!=source or not source.still_selected():
                raise StopTest("面板必须连到本次测试窗口")
            return VideoSession(config,requested,**kwargs)
        def until(condition):
            while time.monotonic()<deadline:
                app.processEvents()
                if not source.still_selected():
                    raise StopTest("面板验证失去前台")
                if v.session_error:
                    raise StopTest("面板错误 "+v.session_error)
                if condition():
                    return
                time.sleep(.008)
            raise StopTest("面板验证超时")
        try:
            if not ui.video_mode or not v.registered or ui._game_probe_started:
                raise StopTest("未能注册视频快捷键或启动了游戏检测")
            handle=int(ui.winId())
            if win.owner(handle)!=os.getpid():
                raise StopTest("面板句柄无效")
            with patch.object(qt_video,"VideoSession",locked):
                if not win.user.PostMessageW(win.w.HWND(handle),0x0312,qt_video.HOTKEY,0x00780003):
                    raise StopTest("无法向测试面板提交启动消息")
                until(lambda:v.session and v.action.text()=="停止增强" and v.last.get("generated"))
            result.update(toast=v.notice.isVisible(),model=v.last.get("model"),generated=v.last["generated"],
                          actual=qt_video.video_rates(v.last),modes_locked=not ui.mode_items[0].isEnabled())
            if expected_site:
                if (v.site!=expected_site or v.session.config.bands!=expected_site.protection
                        or not v.notice.title.text().startswith(expected_site.summary)
                        or not v.config.follow_site or v.rules_button.isEnabled()):
                    raise StopTest("网站识别、提示或引擎保护区与预期不符")
                result.update(policy=v.site.summary,protection=v.session.config.bands)
            until(lambda: v.last.get("generated",0)>result["generated"]+18)
            stop=win.user.PostThreadMessageW
            stop.argtypes=(win.w.DWORD,win.w.UINT,win.w.WPARAM,win.w.LPARAM)
            worker=v.session.thread
            if not worker.is_alive() or not stop(worker.native_id,0x0312,41,0x00790003):
                raise StopTest("无法向面板工作线程提交停止消息")
            until(lambda: v.session is None)
            if expected_site and (expected_site.summary not in v.previous.text()
                                  or VideoStore(prefs/"video.json").current!=AUTO_VIDEO):
                raise StopTest("自动方案或本次网站提示没有正确保留")
            result.update(stopped=not worker.is_alive() and ui.mode_items[0].isEnabled(),
                          last_rate=v.previous.text(),stop_notice=v.notice.title.text(),
                          game_file=(prefs/"profiles.json").exists())
        finally:
            if v.session:
                v.session.cancel.set()
                v.session.thread.join(8)
                v.tick()
            ui.close()
            app.processEvents()
        result["released"]=not v.registered
        print("panel",result,flush=True)
        return result


def run(browser,fps,names,seconds,live,limit,keep=False,windowed=False,visible=False,software=False,tab=False,driver=False,canvas=False,panel_test=False,*,site_lab=None):
    if any(name not in CASES for name in names) or not 2<=seconds<=22 or not 10<=limit<=180:
        raise ValueError("测试集或时长错误。")
    exe=next(p for p,key in locations().items() if key==browser)
    small=windowed or any(CASES[n] and CASES[n].enlarge for n in names)
    if small and any(CASES[n] and not (CASES[n].enlarge or CASES[n].video_core) for n in names):
        raise ValueError("窗口和全屏测试需各自单独运行。")
    for n in names:
        if CASES[n]:
            preflight(CASES[n])
    destination=LAB/("run-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
    destination.mkdir()
    token=site_lab.token if site_lab else secrets.token_hex(5)
    uri=site_lab.uri if site_lab else page(fps,token,live=live,markers=small,canvas=canvas).as_uri()
    print("folder",destination,flush=True)
    from framekite.video.video_rife import CORE
    report=dict(browser=browser,source_fps=fps,show_live=live,small=small,video_component=CORE,
                no_occlusion=visible,software_decode=software,tab=tab,canvas=canvas,results={})
    refs=None
    win.user.SetProcessDpiAwarenessContext(win.w.HANDLE(-4))
    with tempfile.TemporaryDirectory(prefix="video-test-",dir=LAB,ignore_cleanup_errors=True) as folder,playback_display(keep):
        deadline=time.monotonic()+limit-3
        original=win.user.GetForegroundWindow()
        before=last_input()
        requested=False
        safety=None
        audio=None
        child=BrowserChild(launch(exe,folder,uri,small,visible,software,tab),folder,token)
        try:
            wait_focus=bool(site_lab and site_lab.wait_focus)
            end=time.monotonic()+(25 if wait_focus else 10)
            target=None
            activated=False
            while time.monotonic()<end:
                if not child.locate():
                    time.sleep(.1)
                    continue
                target=visible_browser(child,token,browser)
                if (not wait_focus and not target and not requested and before and last_input()==before
                        and (not site_lab or playback_stage(child,token)=="ready")):
                    hwnd=test_handle(child,token)
                    if hwnd and win.user.GetForegroundWindow()==original and win.owner(hwnd)==child.pid:
                        requested=True
                        activated=bool(win.user.SetForegroundWindow(win.w.HWND(hwnd)))
                if target and (target.fullscreen!=small):
                    time.sleep(.55)
                    if target.still_selected():
                        break
                    raise StopTest("已切换窗口，已取消验证")
                time.sleep(.10)
            else:
                raise StopTest("未识别独立前台窗口 "+str(dict(process=bool(child.handle),
                    ownWindow=bool(test_handle(child,token)),foreground=win.owner(win.user.GetForegroundWindow())==child.pid,
                    manualInput=before!=last_input(),playback=playback_stage(child,token),
                    requested=requested,activated=activated,original=win.user.GetForegroundWindow()==original,
                    power=display_state(),size=target.geometry if target else None)))
            report["input_geometry"]=list(target.geometry)
            safety=subprocess.Popen([sys.executable,"-B","-X","utf8",str(Path(__file__).with_name("check_video_cleanup.py")),
                str(target.pid),str(target.hwnd),token,str(max(1,int(deadline-time.monotonic())+2))],
                stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            report["display"]=display_state()
            print(target.name,target.geometry,"screen",report["display"],flush=True)
            if site_lab:
                report["sites"]=site_lab.check(target,child,deadline)
                (destination/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf8")
                return report
            if driver:
                report["vsr_test"]=driver_probe(target,deadline)
            audio=probe.Loopback(child)
            for name in names:
                if time.monotonic()>deadline-2:
                    raise StopTest("已到预告时限")
                if not target.still_selected():
                    raise StopTest("已切换窗口")
                try:
                    data,ref=run_case(name,target,child,seconds,fps,refs,deadline,audio)
                    if name=="original":
                        refs=ref
                except StopTest:
                    raise
                except Exception as exc:
                    import traceback
                    traceback.print_exc()
                    data={"error":str(exc)}
                report["results"][name]=data
                (destination/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf8")
                if "error" in data and name=="original":
                    raise RuntimeError("基准检测失败")
            if panel_test:
                # Release the native audio MTA before creating the Windows Qt application.
                audio.close()
                audio=None
                report["panel"]=panel_smoke(target,deadline)
                (destination/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf8")
        except StopTest as exc:
            print("stop",exc,flush=True)
            report["stop"]=str(exc)
            (destination/"results.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf8")
        finally:
            try:
                try:
                    if audio:
                        audio.close()
                finally:
                    close_child(child,token)
            finally:
                child.release()
                if safety:
                    safety.wait(timeout=6)
    return report


if __name__=="__main__":
    import faulthandler
    faulthandler.enable()
    parser=argparse.ArgumentParser()
    parser.add_argument("--foreground",action="store_true",required=True)
    parser.add_argument("--browser",choices=["chrome","edge"],default="chrome")
    parser.add_argument("--fps",type=int,choices=[24,25,30,60],default=30)
    parser.add_argument("--seconds",type=float,default=12.4)
    parser.add_argument("--limit",type=float,default=60)
    parser.add_argument("--keep-visible",action="store_true")
    parser.add_argument("--windowed",action="store_true")
    parser.add_argument("--no-occlusion",action="store_true")
    parser.add_argument("--software-decode",action="store_true")
    parser.add_argument("--tab",action="store_true")
    parser.add_argument("--probe-vsr",action="store_true")
    parser.add_argument("--compare-decode",action="store_true")
    parser.add_argument("--canvas",action="store_true")
    parser.add_argument("--panel-smoke",action="store_true")
    parser.add_argument("--locked",action="store_true")
    parser.add_argument("cases",nargs="+",choices=CASES)
    args=parser.parse_args()
    started=time.monotonic()
    before=last_input()
    first=run(args.browser,args.fps,args.cases,args.seconds,not args.locked,args.limit,args.keep_visible,args.windowed,
                args.no_occlusion,args.software_decode,args.tab,args.probe_vsr or args.compare_decode,args.canvas,args.panel_smoke)
    if args.compare_decode and not first.get("stop") and not args.software_decode and before==last_input():
        left=int(started+args.limit-time.monotonic())
        if left>=18:
            print("software decode control",left,flush=True)
            run(args.browser,args.fps,["original","vsr_only","vsr"],min(args.seconds,9.5),
                not args.locked,left,args.keep_visible,args.windowed,args.no_occlusion,True,args.tab,True)
