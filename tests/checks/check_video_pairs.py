"""Muted browser decoder to local DirectML test. No desktop access or user profile.

The synthetic clip is served only to an isolated headless browser on loopback.
This test verifies the output pixels, not presentation or Windows audio timing.
"""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import secrets
import statistics
import struct
import subprocess
import sys
import tempfile
import threading

from framekite.video.browser_target import locations
from tests.checks.check_video_clip import LAB, DAN
from framekite.video import video_rife as runtime
sys.path.insert(0,str(runtime.ROOT/".local/qt"))
from PySide6.QtGui import QImage


HTML="""<!doctype html><meta charset=utf-8>
<title>Video decoder check</title>
<video src="./clip.mp4" autoplay muted playsinline></video>
<canvas width=1280 height=720></canvas>
<script>
const video=document.querySelector('video');
const target=document.querySelector('canvas');
const painter=target.getContext('2d',{willReadFrequently:true,alpha:false});
let jobs=[],remote=false;
async function done(info){
 if(remote)return;
 remote=true;
 await Promise.allSettled(jobs);
 await fetch('end',{method:'POST',body:info});
}
let lastId=-1;
const keep=new Set(IDS);
function read(_,m){
 const id=Math.round(m.mediaTime*30);
 if(keep.has(id)&&id!=lastId){
  painter.drawImage(video,0,0,1280,720);
  if(id>=180){
   painter.font='700 23px "Microsoft YaHei UI"';
   painter.textBaseline="middle";painter.fillStyle='#ffffff';
   painter.fillText('MSG',970-154*(m.mediaTime-6),102);
  }
  jobs.push(new Promise((resolve,reject)=>{
   target.toBlob(blob=>fetch('f-'+id,{method:'POST',body:blob})
     .then(resolve,reject),'image/png');
  }));
 }
 lastId=id;
 if(id>=STOP)done("ok");
 else video.requestVideoFrameCallback(read);
}
video.requestVideoFrameCallback(read);
video.play().catch(()=>done('play-failed'));
video.onerror=()=>done('decode-error');
video.onended=()=>done('end');
setTimeout(()=>done("deadline"),14500)
</script>
<img src="./gate" alt="">"""


@contextmanager
def decoder():
    secret=secrets.token_hex(16)
    prefix="/"+secret+"/"
    # The first three transitions include ordinary motion, caption changes and
    # the switch from encoded to canvas-composited scrolling text.
    indices=sorted(set(range(7,39))|set(range(84,97))|set(range(174,192))|
                   set(range(200,217))|set(range(264,278)))
    frames={}
    result=[]
    done=threading.Event()
    page=(HTML.replace("IDS",json.dumps(indices)).replace("MSG",DAN)
          .replace("STOP",str(max(indices)+2))).encode()
    media=(LAB/"clock-30.mp4").read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def respond(self,mime,body=b"",status=200):
            self.send_response(status)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; media-src 'self'; connect-src 'self'; img-src 'self'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                pass
        def do_GET(self):
            if self.path==prefix:
                self.respond("text/html; charset=utf-8",page)
            elif self.path==prefix+"clip.mp4":
                self.respond("video/mp4",media)
            elif self.path==prefix+"gate":
                done.wait(16)
                self.respond("text/plain",b"done")
            else:
                self.respond("text/plain",status=404)
        def do_POST(self):
            n=int(self.headers.get("Content-Length",0))
            if not 0<n<=4000000 or not self.path.startswith(prefix):
                self.respond("text/plain",status=403)
                return
            name=self.path[len(prefix):]
            if name=="end":
                result.append(self.rfile.read(n).decode()[:24])
                self.respond("text/plain")
                done.set()
            elif name.startswith("f-") and name[2:].isdigit() and int(name[2:]) in indices:
                data=self.rfile.read(n)
                if data.startswith(b"\x89PNG\r\n\x1a\n") and struct.unpack(">II",data[16:24])==(1280,720):
                    frames[int(name[2:])]=data
                self.respond("text/plain")
            else:
                self.respond("text/plain",status=404)
    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:"+str(server.server_port)+prefix,frames,result,done
        finally:
            done.set()
            server.shutdown()
            thread.join(2)


def browser_frames(browser):
    exe=next(path for path,key in locations().items() if key==browser)
    with decoder() as (address,frames,result,done), \
            tempfile.TemporaryDirectory(dir=LAB,prefix="muted-test-",ignore_cleanup_errors=True) as folder:
        args=[str(exe),"--user-data-dir="+folder,"--headless","--dump-dom","--no-first-run",
              "--disable-extensions","--disable-sync","--no-default-browser-check","--disable-background-mode",
              "--disable-background-networking","--disable-features=msEdgeFirstRunExperience,Translate",
              "--mute-audio","--timeout=18500",address]
        process=subprocess.Popen(args,creationflags=subprocess.CREATE_NO_WINDOW,
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
        try:
            done.wait(19)
            process.wait(5)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(3)
    print("decoder",browser,result,len(frames),flush=True)
    if not result or result[0] not in ("ok","end") or len(frames)<18:
        raise RuntimeError("浏览器静音解码样本不足")
    return frames


def decode(png):
    img=QImage.fromData(png,"PNG")
    if (img.width(),img.height())!=(1280,720):
        raise ValueError("invalid image")
    result=img.convertToFormat(QImage.Format_ARGB32)
    return bytes(result.constBits())


def measure(frames,model,enhance,example_dir=None,compact=False):
    args=[str(runtime.HOST),"-NoLogo","-NoProfile","-NonInteractive","-MTA","-File",
          str(runtime.HOST_SCRIPT),"-CheckPairs","-Model",model]
    if enhance:
        args.append("-Enhance")
    if compact:
        args.append("-CompactFlow")
    if example_dir is not None:
        args.append("-Examples")
    pairs=[j for j in sorted(frames) if j+1 in frames]
    if len(pairs)<6:
        raise ValueError("not enough contiguous pairs")
    with tempfile.TemporaryFile(dir=LAB) as output:
        proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=output,stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW,cwd=runtime.APP)
        def stream():
            try:
                proc.stdin.write(struct.pack("<i",len(pairs)))
                for index in pairs:
                    proc.stdin.write(struct.pack("<i",index))
                    for k in [index,index+1]:
                        proc.stdin.write(decode(frames[k]))
            except (BrokenPipeError,OSError):
                pass
            finally:
                proc.stdin.close()
        thread=threading.Thread(target=stream,daemon=True)
        thread.start()
        try:
            proc.wait(75)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(4)
            thread.join(4)
        output.seek(0)
        rows=[json.loads(line) for line in output if line.startswith(b'{')]
        err=proc.stderr.read()
        proc.stderr.close()
    if example_dir is not None:
        example_dir.mkdir(exist_ok=True,parents=True)
        for row in rows:
            if "pixels" not in row:
                continue
            index=row["index"]
            assert index in (89,179,37) and row["stage"] in ("a","b","all","guard")
            pixels=base64.b64decode(row["pixels"],validate=True)
            assert len(pixels)==1280*52*4
            img=QImage(pixels,1280,52,1280*4,QImage.Format_ARGB32)
            path=example_dir/f'video-{index}-{row["stage"]}.png'
            if not img.copy(490 if index==37 else 340,0,600,52).save(str(path)):
                raise OSError("写入测试行失败")
        rows=[r for r in rows if "pixels" not in r]
    if len(rows)!=9*len(pairs) or proc.returncode:
        raise RuntimeError((len(rows),rows[:1],err[:180]))
    def dist(vals):
        v=sorted(vals)
        return dict(n=len(v),med=round(statistics.median(v),3),p95=round(v[int(.95*(len(v)-1))],3),maximum=round(v[-1],3)) if v else {}
    summary=dict(model=model,driver=enhance,pairs=len(pairs),width=1280,height=720,
                 compact_flow=compact,video_component=runtime.CORE)
    summary["flow_ms"]=dist(r["cost"] for r in rows if r["mode"]==0)
    for mode in range(3):
        sample=[r for r in rows if r["mode"]==mode]
        if any(r["center"] or (mode and r["bottom"]) or (mode==2 and r["top"]) for r in sample):
            raise AssertionError("invalid protected areas")
        summary[str(mode)]=dict(bottom=sum(r["bottom"] for r in sample),top=sum(r["top"] for r in sample),
             center=sum(r["center"] for r in sample),
             motion=dist(r["delta"] for r in sample if r["linear"]),
             halfway=dist(r["delta"] for r in sample if r["linear"] and r["t"]==.5),
             subtitle=dist(r["subtitle"] for r in sample if r["subtitle"]>=0),
             encoded=dist(r["comment"] for r in sample if r["comment"]>=0 and r["index"]<179),
             overlay=dist(r["comment"] for r in sample if r["comment"]>=0 and r["index"]>=180))
    print(model,enhance,"pairs",len(pairs),"halfway",summary["0"]["halfway"],"protected",summary["2"]["top"],summary["2"]["bottom"],flush=True)
    return dict(summary=summary,rows=rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--browser",choices=["chrome","edge"],default="chrome")
    parser.add_argument("--test",action="store_true",required=True)
    parser.add_argument("--vsr",action="store_true")
    parser.add_argument("--compact",action="store_true")
    args=parser.parse_args()
    runtime.verify()
    samples=browser_frames(args.browser)
    out=LAB/("pairs-"+datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.mkdir()
    print(out,flush=True)
    cases=[("rife-v4.6",False,False),("rife-v4.25",False,False)]
    if args.compact:
        cases.append(("rife-v4.6",False,True))
    if args.vsr:
        cases.append(("rife-v4.6",True,False))
    for model,driver,compact in cases:
        report=measure(samples,model,driver,out if model=="rife-v4.6" and not driver and not compact else None,compact)
        report["browser"]=args.browser
        tag="-vsr" if driver else "-compact" if compact else ""
        (out/(model+tag+".json")).write_text(json.dumps(report,ensure_ascii=False),encoding="utf8")
