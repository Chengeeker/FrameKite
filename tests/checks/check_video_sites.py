"""Opt-in test using two loopback sites, a muted local clip and an isolated browser."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets
import threading
import time
from unittest.mock import patch

from framekite.video import browser_address
from tests.checks.check_browser_video import StopTest, run, visible_browser, panel_smoke
from tests.checks.check_video_clip import clock_file
from framekite.video.video_profiles import AUTO_VIDEO
from framekite.video.video_session import preflight
from framekite.video.video_sites import Match, classify


class Lab:
    hosts=("live.danmu.localhost","daily.localhost")
    rules={"danmu.localhost":"both"}

    def __init__(self,probe,wait_focus=False):
        self.probe=probe
        self.wait_focus=wait_focus
        self.token=secrets.token_hex(5)
        self.index=0
        self.requested=set()
        self.clip=clock_file(30).read_bytes()
        self.path=f"/video-{self.token}.html"
        lab=self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                if self.headers.get("Host") not in lab.origins:
                    self.send_error(404)
                    return
                idx=lab.origins.index(self.headers["Host"])
                if self.path.split("?")[0]==lab.path:
                    lab.requested.add((idx,"html"))
                    data,kind=lab.page(idx),"text/html; charset=utf-8"
                elif self.path=="/"+lab.token+".mp4":
                    lab.requested.add((idx,"clip"))
                    data,kind=lab.clip,"video/mp4"
                elif self.path=="/"+lab.token:
                    data,kind=(lab.url(lab.index) if idx!=lab.index else "").encode(),"text/plain"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type",kind)
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (ConnectionError,TimeoutError):
                    pass

        self.http=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.origins=[host+":"+str(self.http.server_port) for host in self.hosts]
        self.uri=self.url(0)

    def url(self,i):
        return "http://"+self.origins[i]+self.path+"?ref=www.bilibili.com"

    def page(self,i):
        return f"""<!doctype html><meta charset=utf-8>
<title>VideoLab {self.token} loading</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<style>body{{margin:0;background:#0e2025;overflow:hidden;cursor:none}}
video{{width:100vw;height:100vh;object-fit:contain}}
p{{position:fixed;left:3vw;top:4vh;color:white;font:600 2vw 'Microsoft YaHei UI';text-shadow:0 1px 4px black}}
</style>
<video muted autoplay loop playsinline src="/{self.token}.mp4"></video>
<p>本地无声测试　{i+1} / 2</p>
<script>
const v=document.querySelector('video');
v.muted=true;
function started(t,m){{
  if (m.presentedFrames>=6 && m.mediaTime>0.08) document.title='VideoLab {self.token} ready {i}';
  else v.requestVideoFrameCallback(started);
}}
v.requestVideoFrameCallback(started);
v.onerror=()=>document.title='VideoLab {self.token} error';
setInterval(async()=>{{
  const next=await (await fetch('/{self.token}')).text();
  if(next) location.replace(next);
}},250);
</script>""".encode()

    def check(self,source,child,deadline):
        results=[]
        for i,host in enumerate(self.hosts):
            if i:
                old=source
                self.index=i
                until=min(deadline,time.monotonic()+5)
                while time.monotonic()<until:
                    if old.focus_state() not in ("active","changed"):
                        raise StopTest("已切换窗口")
                    current=visible_browser(child,self.token,source.key)
                    if current and current.target==old.target and current.caption!=old.caption:
                        source=current
                        break
                    time.sleep(.08)
                else:
                    raise StopTest("本机测试页未能切换")
            if not source.still_selected():
                raise StopTest("测试窗口已失焦")
            expect=Match("both","网站规则",True) if not i else Match("bottom","其他网站")
            if classify(host,self.rules)!=expect:
                raise StopTest("本机域名分类错误")
            observed=[]
            read=browser_address.selected_host
            def measure(target):
                if target!=source or not source.still_selected():
                    raise StopTest("测试窗口变化")
                start=time.monotonic()
                found=read(target)
                elapsed=round(1000*(time.monotonic()-start),1)
                observed.append((found==host,elapsed))
                print("site",i+1,"match",found==host,"ms",elapsed,flush=True)
                return found
            if self.probe:
                measure(source)
                panel={}
            else:
                with patch.object(browser_address,"selected_host",measure):
                    panel=panel_smoke(source,deadline,expected_site=expect,rules=self.rules)
            if len(observed)!=1 or not observed[0][0]:
                raise StopTest("未能从本机窗口读取对应网页域名")
            if panel and not (panel["stopped"] and panel["released"] and not panel["game_file"]):
                raise StopTest("面板会话未正确释放")
            results.append(dict(ms=observed[0][1],expected=expect.protection,panel=panel))
        return results


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--foreground",action="store_true",required=True)
    parser.add_argument("--keep-visible",action="store_true")
    parser.add_argument("--browser",choices=["chrome","edge"],default="chrome")
    parser.add_argument("--windowed",action="store_true")
    parser.add_argument("--probe-only",action="store_true")
    parser.add_argument("--wait-focus",action="store_true")
    args=parser.parse_args()
    if not args.probe_only:
        preflight(AUTO_VIDEO)
    lab=Lab(args.probe_only,args.wait_focus)
    if args.wait_focus:
        print("VideoLab",lab.token,flush=True)
    with lab.http:
        thread=threading.Thread(target=lab.http.serve_forever,daemon=True)
        thread.start()
        try:
            limit=(18 if args.probe_only else 42)+(15 if args.wait_focus else 0)
            report=run(args.browser,30,[],2,False,limit,
                       args.keep_visible,args.windowed,visible=True,tab=True,site_lab=lab)
            if len(report.get("sites",[]))!=2:
                print("served",sorted(lab.requested))
                raise SystemExit(1)
        finally:
            lab.http.shutdown()
            thread.join(2)
