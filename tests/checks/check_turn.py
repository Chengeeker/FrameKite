"""Real DLSS-G with a synthetic speed signal and a private silent test window."""
import os
import queue
import time
from unittest.mock import patch

from tests.checks.check_resize import QApplication, DEFAULTS, Pattern, Session, LiveTools, win
from tests.checks.check_replay import _qpc
from framekite.game.profiles import SMART_BUFFER
from framekite.game import turn_guard


def check():
    app = QApplication([])
    window = Pattern()
    window.setWindowTitle("DLSS-G · 固定倍数验证")
    window.caption="正在准备固定倍数测试    ·    无声图案"
    window.show()
    window.raise_()
    window.activateWindow()
    app.processEvents()
    target = int(window.winId()),os.getpid()
    settings = dict(DEFAULTS, multiplier=6, guard=1, counter=0, adaptive=0,
                    queue=SMART_BUFFER, still=0, hud_ai=1, screen_limit=0)
    job = Session(settings,target)
    job.tools = LiveTools()
    assert job.demo and not job.driver
    frames,turns,reset,rates = [],[],[],[]
    moving = False
    deadline=time.monotonic()+45

    class Signal:
        hwnd=None
        def open(self):
            self.hwnd=True
        def read(self):
            return 42 if moving else 0
        def close(self):
            self.hwnd=None

    def pump(seconds, ready=None):
        end = time.monotonic()+seconds
        while time.monotonic()<end:
            app.processEvents()
            if time.monotonic()>deadline or not window.isVisible() or win.owner(target[0])!=target[1]:
                raise RuntimeError("无声测试窗口已关闭或超时")
            if job.thread.is_alive() and win.user.GetForegroundWindow()!=target[0]:
                raise RuntimeError("测试窗口已离开前台")
            if ready and ready():
                return True
            try:
                item = job.events.get(timeout=.003)
            except queue.Empty:
                continue
            kind = item["type"]
            if kind == "done":
                raise RuntimeError(item["error"] or "测试提前终止")
            if kind == "rates":
                frames.extend(item.get("frames",()))
                rates.append(item)
            if kind == "turn":
                print("移动提示",item,flush=True)
                turns.append((_qpc(),item["active"],item["multiplier"]))
            if kind=="guard":
                print("画面保护",item["protected"],"/",item["pairs"],flush=True)
            if kind == "rates_reset":
                reset.append(_qpc())
            if kind == "warning":
                print(item["message"])
        return False

    def sample(expected):
        window.caption=f"固定 {expected}×    ·    {'模拟快速转镜输入' if moving else '平稳输入'}    ·    无声图案"
        start=_qpc()
        pump(2.8)
        rows = [(t,g) for t,g,_ in frames if t>=start+.6]
        real=sum(not g for t,g in rows)
        if real < 20 or win.user.GetForegroundWindow()!=target[0]:
            raise RuntimeError("测试窗口不在前台或有效原始帧不足，无法核对倍数")
        observed=len(rows)/real
        print(f"{'快移' if moving else '平稳'} 目标 {expected}×  提交 {observed:.2f}×  原始 {real}  生成 {len(rows)-real}",flush=True)
        assert expected-.65 < observed < expected+.4,(expected,observed)

    # On the test worker only, replace the sensor with a deterministic
    # magnitude. The real scheduler, live control pipe and timing stay intact.
    with patch.object(turn_guard,"MouseSpeed",Signal):
        if win.user.GetForegroundWindow()!=target[0]:
            print("等待测试窗口前台",flush=True)
            assert pump(18,lambda:win.user.GetForegroundWindow()==target[0])
        print("测试窗口已就绪",flush=True)
        job.thread.start()
        try:
            assert pump(18,lambda:len(frames)>650)
            sample(6)
            resets = len(reset)
            begin = _qpc()
            moving = True
            sample(6)
            slow = _qpc()
            moving = False
            sample(6)
            assert [x[1:] for x in turns]==[(True,6),(False,6)],turns
            assert len(reset)==resets
            worst = max(b[0]-a[0] for a,b in zip(frames,frames[1:]) if a[0]>=begin-.15)
            print("移动和停稳检测 ms",round(1000*(turns[0][0]-begin)),round(1000*(turns[1][0]-slow)),
                  "最大提交间隔 ms",round(1000*worst,2))
            assert worst < .2
            initial=len(rates)
            job.changes.put(dict(settings,multiplier=4))
            assert pump(2,lambda:len(reset)>resets)
            pos=len(rates)
            sample(4)
            moving=True
            sample(4)
            moving=False
            pump(.8)
            assert [x[1:] for x in turns[-2:]]==[(True,4),(False,4)],turns
            assert len(reset)==resets+1
            after=rates[pos:]
            print("切档后 Low",[(r["low"],r["base_low"]) for r in after])
            assert pos>=initial and after and after[0]["low"] is None and after[0]["base_low"] is None
            assert all(r["low"] is None or r["low"]>4 for r in after)
            assert after[-1]["low"] and after[-1]["base_low"]
        finally:
            job.cancel.set()
            job.thread.join(12)
            window.close()
            assert not job.thread.is_alive()


if __name__=="__main__":
    check()
