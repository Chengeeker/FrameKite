"""Compare the official Magpie portable effects on the synthetic chart only."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import time

from framekite import LOCAL
from tests.checks.check_lossless import (QApplication, visible, active, pixels, crop, difference, pattern,
                             check_pixels, start_pattern, win)
from framekite.diagnostics.game_present import GamePresent
from framekite.diagnostics.live_metrics import FrameRates
from framekite.game.genshin_mfg import ensure_engine_available
from framekite.engines.magpie_runtime import CLASS, Worker, check, idle

DIR = LOCAL/"magpie-evaluation-013"
CASES = {
    "Lanczos": "Lanczos",
    "SGSR": "SGSR",
    "NIS": r"NIS\NIS",
    "Anime4K 3D AA": r"Anime4K\Anime4K_3D_AA_Upscale_US",
    "FSRCNNX": r"FSRCNNX\FSRCNNX",
    "k7 Anime": "k7_modernAnime_FHD_x2",
    "CuNNy": r"CuNNy2\CuNNy-fast-NVL",
    "ArtCNN": "Ani4Kv2_ArtCNN_C4F32_i2",
}


def sample(app,window,target,name):
    active(app,window,target)
    child = Worker(target,name,test_effects=CASES)
    proc = child.process
    clock=GamePresent(proc.pid)
    rates=FrameRates()
    start=time.monotonic()
    future=None
    seen=None
    output=None
    try:
        clock.start()
        with ThreadPoolExecutor(max_workers=1) as pool:
            while time.monotonic()-start<10:
                active(app,window,target)
                if proc.poll() is not None:
                    raise RuntimeError(f"Magpie 提前退出 {proc.returncode}")
                now=time.monotonic()
                rates.add_game(clock.drain(),start,now)
                if not seen:
                    choices=[x for x in visible(proc.pid) if x[1]==CLASS and x[2]==(2560,1440)]
                    if len(choices)==1 and child.output()==choices[0][0]:
                        output=choices[0]
                        print("Output",output[1:],flush=True)
                        seen=now
                elif now-seen>.75 and not future:
                    future=pool.submit(pixels,output[0],proc.pid)
                elif future and future.done() and now-seen>2.05:
                    frame=future.result()
                    check_pixels(frame,(1920,1080),(2560,1440))
                    tile=crop(frame)
                    result=difference(tile,pattern(4/3))
                    stream=rates._game_stream(now)
                    if stream:
                        submit,low=FrameRates.measure([t for t in stream if t>=seen+.3],now)
                        result.update(output=submit,low=low)
                    return tile,result
                time.sleep(.006)
        raise TimeoutError("未找到完整输出 "+repr(visible(proc.pid)))
    finally:
        clock.close()
        child.close()
        print("Magpie 退出", proc.returncode,flush=True)


def main(names):
    check()
    ensure_engine_available()
    idle()
    if not win.user.RegisterHotKey(None,1,0x4003,0x79):
        raise RuntimeError("请先结束其他会话。")
    app=QApplication([])
    out=DIR/datetime.now().strftime("run-%Y%m%d-%H%M%S")
    out.mkdir(exist_ok=False)
    print(out,flush=True)
    window=None
    data={}
    try:
        window,target=start_pattern(app)
        for i,name in enumerate(names,1):
            window.status=f"Magpie  {i}/{len(names)}    {name}"
            window.repaint()
            print(window.status,flush=True)
            tile,result=sample(app,window,target,name)
            print(result,flush=True)
            data[name]=result
            if not tile.save(str(out/f"{name}.png")):
                raise RuntimeError("样张写入失败")
            (out/"scores.json").write_text(json.dumps(data,indent=2),"utf8")
    finally:
        if window:
            window.close()
        app.processEvents()
        win.user.UnregisterHotKey(None,1)
    idle()


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("names",nargs="+",choices=CASES)
    main(parser.parse_args().names)
