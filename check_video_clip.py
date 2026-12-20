"""Original local A/V calibration clip. Run offline with --make and a requested source FPS."""
from pathlib import Path
import math
import os
import subprocess
import sys

import replay

ROOT=Path(__file__).resolve().parent
LAB=ROOT/".local/video-validation"
SECONDS=12
W,H=1280,720
PERIOD=48  # different frames travel in 16 px increments
SUB="字幕检查   风从山谷吹过，湖面映着微光。"
DAN="向前看  ·  这是滚动弹幕  123"


def clock_file(fps):
    return LAB/("clock-60-wide.mp4" if fps==60 else f"clock-{fps}.mp4")


def make(fps):
    if fps not in (24,25,30,60):
        raise ValueError("测试帧率不支持")
    os.environ["QT_QPA_PLATFORM"]="offscreen"
    sys.path.insert(0,str(ROOT/".local/qt"))
    from PySide6.QtGui import (QFont,QLinearGradient,QPainter,QImage,QPolygonF,QColor,
                               QPen,QGuiApplication,QFontDatabase)
    from PySide6.QtCore import Qt,QPointF,QRectF
    app=QGuiApplication.instance() or QGuiApplication([])
    for file in ("msyh.ttc","msyhbd.ttc","segoeui.ttf"):
        if QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+file)<0:
            raise RuntimeError("需要微软雅黑和 Segoe UI")
    LAB.mkdir(parents=True,exist_ok=True)
    path=clock_file(fps)
    if path.exists():
        raise FileExistsError(path)
    font=QFont("Microsoft YaHei UI")
    font.setPixelSize(23)
    font.setBold(True)
    # A -68 dBFS sinusoid gated for 65 ms. Play at the existing session volume.
    audio="aevalsrc=exprs=0.0004*sin(2*PI*997*t)*between(mod(t\\,1)\\,0.5\\,0.565):s=48000"
    cmd=[str(replay.verified_binary()),"-v","error","-nostdin","-n","-f","rawvideo","-pix_fmt","bgra",
         "-s",f"{W}x{H}","-r",str(fps),"-i","pipe:0","-f","lavfi","-i",audio,
         "-t",str(SECONDS),"-c:v","libx264","-threads","5","-preset","veryfast","-crf","13",
         "-pix_fmt","yuv420p","-c:a","aac","-b:a","160k","-ac","2","-movflags","+faststart",str(path)]
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)

    def poly(p,points,color):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(x,y) for x,y in points]))
    def hills(p,altitude,scale,offset,color):
        points=[(-5,H)]
        for i in range(-3,15):
            x=(i*139-offset%139)-14
            wave=i+math.floor(offset/139)
            y=altitude+math.sin(wave*1.74)*scale
            points.extend([(x,y),(x+25,y+6),(x+53,y-14),(x+98,y+18)])
        poly(p,points+[(W+10,H)],color)
    try:
        img=QImage(W,H,QImage.Format_RGB32)
        for f in range(fps*SECONDS):
            t=f/fps
            with QPainter(img) as p:
                p.setRenderHint(QPainter.Antialiasing)
                grad=QLinearGradient(0,0,0,500)
                dusk=int(t//4)%2
                grad.setColorAt(0,QColor("#182c47" if not dusk else "#332448"))
                grad.setColorAt(.89,QColor("#60c5c9" if not dusk else "#fb9866"))
                grad.setColorAt(1,QColor("#fbd89c"))
                p.fillRect(img.rect(),grad)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#ffe69e"))
                p.drawEllipse(QPointF(960-14*t,234+5*math.sin(t)),65,65)
                p.setBrush(QColor(221,254,244,168))
                for j in range(37):
                    p.drawEllipse(QPointF((j*71.13-12*t)%W,10+(j*72.2)%137),1.5,1.5)
                hills(p,344,53,55*t,"#367389")
                hills(p,416,54,129*t,"#224d62")
                p.fillRect(0,460,W,174,QColor("#378390" if not dusk else "#834f5d"))
                for j in range(82):
                    p.fillRect(int((j*373-180*t)%W),int(463+(j*29.5)%129),int(19+9*math.cos(j)),2,QColor(255,237,188,115))
                hills(p,602,25,t*210,"#183742")
                p.setFont(font)
                p.setPen(QColor("#e0f7f4"))
                p.drawText(40,49,f"浏览器视频实测    /    {fps} FPS")
                p.drawText(QRectF(790,18,451,42),Qt.AlignRight|Qt.AlignVCenter,"切出浏览器即可停止")
                # The binary time marker is well away from text areas.
                for j in range(10 if fps==60 else 9):
                    p.fillRect(40+j*26,214,19,22,QColor("#aef4d2" if (f//1>>j)&1 else "#244452"))
                # In-phase with audio at 0.500 s + n seconds.
                p.fillRect(42,315,84,84,QColor("#f9faf8" if .5<=t%1<.63 else "#0b2134"))
                # One pink disc moving right at known source-frame positions.
                x=256+16*(f%PERIOD)
                p.setBrush(QColor("#ff307f"));p.setPen(Qt.NoPen)
                p.drawEllipse(QPointF(x,360),39,39)
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(QPointF(x,360),9,9)
                p.setPen(QPen(QColor("#ff307f"),4))
                p.drawLine(x-28,360,x+28,360)
                p.setPen(QColor("#daf1f8"))
                p.drawText(QRectF(38,528,1204,40),Qt.AlignRight|Qt.AlignVCenter,
                           f"{int(t):02d}.{int(1000*t)%1000:03d} s    /    {f:04d}")
                p.fillRect(0,616,W,104,QColor("#142733"))
                p.fillRect(0,75,W,55,QColor("#172b42"))
                p.setPen(QColor("#fff"))
                p.drawText(QRectF(0,633,W,54),Qt.AlignCenter,SUB if (int(t)//3)%2==0 else "字幕检查   云层散开，远处的灯亮了。")
                # First half: comments encoded at the source rate. Second half: an HTML overlay.
                if t<6:
                    p.drawText(QRectF(970-154*t,78,490,49),Qt.AlignLeft|Qt.AlignVCenter,DAN)
            proc.stdin.write(img.constBits())
    finally:
        proc.stdin.close()
        result=proc.wait(timeout=20)
    if result:
        raise RuntimeError(f"ffmpeg {result}")
    print(path,path.stat().st_size)


def page(fps,token,*,live=True,markers=False,canvas=False):
    # Independent Chrome profile, no network, controls, additional pixels or external libraries.
    if not token.isalnum() or not clock_file(fps).is_file():
        raise ValueError("请先生成本地测试视频")
    path=LAB/f"video-{token}.html"
    contents="""<!doctype html><html lang="zh-Hans"><meta charset="utf-8">
<title>VideoLab TOKEN</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<style>
html,body{margin:0;overflow:hidden;background:#101b20;color:white;width:100%;height:100%;display:grid;place-items:center;cursor:none}
main{position:relative;width:min(100vw,177.7777778vh);aspect-ratio:16/9;overflow:hidden}
MARKERS
video{display:block;width:100%;height:100%;object-fit:contain}
#bullet{position:absolute;top:10.4166667%;height:7.6388889%;display:flex;align-items:center;font:700 min(1.796875vw,3.1944444vh) 'Microsoft YaHei UI';white-space:nowrap;pointer-events:none;will-change:transform}
</style><main><video autoplay loop playsinline disablepictureinpicture preload="auto" src="clock-FPS.mp4"></video>
<div id="bullet">DANMU</div></main>
<script>
const v=document.querySelector('video'),el=document.querySelector('#bullet');
if(CANVAS){
 const layer=document.createElement("canvas");
 layer.width=1280;layer.height=720;
 layer.style.cssText='position:absolute;inset:0;width:100%;height:100%';
 const draw=layer.getContext('2d',{alpha:false});
 v.style.visibility="hidden";v.after(layer);
 function copy(){draw.drawImage(v,0,0);v.requestVideoFrameCallback(copy)}
 v.requestVideoFrameCallback(copy)
}
let paint=t=>{el.style.display=t>=6?'flex':'none';if(t>=6)el.style.transform='translateX('+((970-154*(t-6))*v.clientWidth/1280)+'px)'};
if(LIVE){
 function move(){paint(v.currentTime);requestAnimationFrame(move)}move()
}else{
 function step(_,d){paint(d.mediaTime);v.requestVideoFrameCallback(step)}v.requestVideoFrameCallback(step)
}
let confirmed=false;
function started(_,meta){
 if (meta.presentedFrames>=6 && meta.mediaTime>0.08){
  confirmed=true;document.title='VideoLab TOKEN ready'
 }else v.requestVideoFrameCallback(started);
}
v.requestVideoFrameCallback(started);
function status(){if(!confirmed){
 document.title='VideoLab TOKEN waiting-'+v.readyState+'-'+document.visibilityState+'-'+Number(v.paused)
 if(v.paused&&!v.error)v.play().catch(()=>document.title='VideoLab TOKEN paused');
}}
v.play().catch(()=>document.title='VideoLab TOKEN paused');
v.addEventListener('error',()=>document.title='VideoLab TOKEN error');
setInterval(status,500);
</script></html>"""
    path.write_text(contents.replace("clock-FPS.mp4",clock_file(fps).name).replace("TOKEN",token).replace("DANMU",DAN)
                    .replace("CANVAS","true" if canvas else "false")
                    .replace("LIVE","true" if live else "false")
                    .replace("MARKERS",'main::after{content:"";position:absolute;inset:0;border:6px solid #18d886;pointer-events:none}'
                             if markers else ""),"utf-8")
    return path


if __name__=="__main__":
    import argparse
    args=argparse.ArgumentParser()
    args.add_argument("--make",type=int,required=True)
    make(args.parse_args().make)
