"""Compare paired DXGI clocks with two hidden D3D11 windows. No game or desktop capture."""
import multiprocessing as mp
from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import os
import statistics
import sys
import time

sys.dont_write_bytecode = True

from framekite.diagnostics.game_present import GamePresent


class SwapDesc(c.Structure):
    # DXGI_MODE_DESC and DXGI_SAMPLE_DESC contain only consecutive 32-bit fields.
    _fields_ = [(key, w.UINT) for key in (
        "width", "height", "numerator", "denominator", "format", "scanline",
        "scaling", "sample_count", "quality", "usage", "buffer_count"
    )] + [("window", w.HWND), ("windowed", w.BOOL), ("effect", w.UINT), ("flags", w.UINT)]


def method(obj, index, result, *args):
    vtable = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    return c.WINFUNCTYPE(result, c.c_void_p, *args)(vtable[index])


@contextmanager
def hidden_swapchain():
    user = c.WinDLL("user32", use_last_error=True)
    create = user.CreateWindowExW
    create.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                       c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
    create.restype = w.HWND
    user.DestroyWindow.argtypes = (w.HWND,)
    make = c.WinDLL("d3d11").D3D11CreateDeviceAndSwapChain
    out = c.POINTER(c.c_void_p)
    make.argtypes = (c.c_void_p, w.UINT, w.HMODULE, w.UINT, c.POINTER(w.UINT),
                     w.UINT, w.UINT, c.POINTER(SwapDesc), out, out, c.POINTER(w.UINT), out)
    make.restype = c.c_long
    # No WS_VISIBLE, no activation and no taskbar entry.
    hwnd = create(0x08000080, "STATIC", "DXGI timing test", 0x80000000,
                  0, 0, 128, 72, None, None, None, None)
    if not hwnd:
        raise c.WinError(c.get_last_error())
    try:
        for driver, label in ((5, "WARP"), (1, "hardware")):
            chain, device, context = c.c_void_p(), c.c_void_p(), c.c_void_p()
            try:
                desc = SwapDesc(128, 72, 0, 1, 28, 0, 0, 1, 0, 0x20, 1, hwnd, 1, 0, 0)
                hr = make(None, driver, None, 0, None, 0, 7, c.byref(desc),
                          c.byref(chain), c.byref(device), None, c.byref(context))
                if hr < 0:
                    print(f"{label} creation failed 0x{hr & 0xffffffff:08x}")
                    continue
                print(f"driver={label}", flush=True)
                yield chain
                return
            finally:
                for obj in (context, chain, device):
                    if obj:
                        method(obj, 2, w.ULONG)(obj)  # IUnknown::Release
        raise RuntimeError("D3D11CreateDeviceAndSwapChain failed on both drivers")
    finally:
        user.DestroyWindow(hwnd)


def workload(pipe, ratio):
    with hidden_swapchain() as chain:
        present = method(chain, 8, c.c_long, w.UINT, w.UINT)
        pipe.send(os.getpid())
        start = pipe.recv()
        times = []
        for part, hz in enumerate((90, 30, 120)):
            for i in range(2*hz*ratio):
                deadline = start + 2*part + i/(hz*ratio)
                time.sleep(max(0,deadline-time.perf_counter()))
                if i % 40 == 0:
                    present(chain,0,1)  # TEST should not be counted.
                times.append(time.perf_counter())
                if present(chain,0,0) != 0:
                    raise RuntimeError("Hidden Present failed")
        pipe.send(times)
        pipe.recv()   # Keep both PIDs valid until the consumer is closed.


def check(name, times, rows, delays):
    stamps = [t for t,_ in rows]
    if len(rows) != len(times) or len({key for _,key in rows}) != 1:
        raise RuntimeError(f"{name}: {len(rows)}/{len(times)} events")
    errors = [abs(t-u)*1000 for t,u in zip(stamps,times)]
    def summary(values):
        return [round(val,4) for val in (statistics.median(values),
                        sorted(values)[int(len(values)*.95)],max(values))]
    print(name, len(rows), "median/p95/max offset ms",summary(errors),
          "delivery ms",summary([1000*x for x in delays]))
    if statistics.median(errors) > 1:
        raise RuntimeError("Unexpected time offset")


def previous_fps(points):
    """The previous one-second estimator, evaluated on exactly the same events."""
    if len(points) < 2:
        return None
    first = len(points)-2
    while first > 0 and points[first] > points[-1]-1:
        first -= 1
    elapsed = points[-1]-points[first]
    return round((len(points)-1-first)/elapsed, 2) if elapsed >= .45 else None


def response(samples, start, column, target):
    # Require three consecutive readings in the 5% band, reporting the first.
    rows = [(row[0]-start,row[column]) for row in samples if start <= row[0] < start+2]
    for i in range(len(rows)-2):
        if all(v is not None and abs(v-target) <= .05*target for _,v in rows[i:i+3]):
            return rows[i][0]
    raise RuntimeError(f"Did not settle at {target} FPS: {rows}")


def main():
    from framekite.diagnostics.live_metrics import FrameRates, FAST_PERIOD
    children = []
    pipes = []
    clock = None
    try:
        for ratio in (1,3):
            parent,child = mp.Pipe()
            p = mp.Process(target=workload,args=(child,ratio),daemon=True)
            p.start()
            child.close()
            pipes.append(parent)
            children.append(p)
        if not all(p.poll(10) for p in pipes):
            raise TimeoutError("Worker did not start")
        ids = [p.recv() for p in pipes]
        if ids != [p.pid for p in children]:
            raise RuntimeError("Unexpected test PIDs")
        clock = GamePresent(*ids)
        clock.start()
        start = time.perf_counter()+.15
        for p in pipes:
            p.send(start)
        events, delays = [[],[]], [[],[]]
        samples = []
        next_read = start
        while time.perf_counter() < start+7.2:
            for i, batch in enumerate((clock.drain(),clock.drain_output())):
                now = time.perf_counter()
                events[i].extend(batch)
                delays[i].extend(now-t for t,_ in batch)
            if now >= next_read:
                points = [[t for t,_ in r] for r in events]
                samples.append((now-start, *(FrameRates.current(r) for r in points),
                                *(previous_fps(r) for r in points)))
                next_read += FAST_PERIOD
            time.sleep(.003)
        if not all(p.poll(3) for p in pipes):
            raise TimeoutError("Worker did not finish")
        for i,p in enumerate(pipes):
            times = p.recv()
            check(("game","output")[i],times,events[i],delays[i])
            for phase,hz in enumerate((90,30,120)):
                target = hz*(1+2*i)
                stable = [row[i+1] for row in samples if 2*phase+.9 <= row[0] < 2*phase+1.95 and row[i+1]]
                if not stable or abs(statistics.median(stable)-target) > target*.035:
                    raise RuntimeError(f"Unstable rate {stable}")
                current = response(samples,2*phase,i+1,target)
                previous = response(samples,2*phase,i+3,target)
                print(f"{target} FPS  median={statistics.median(stable):.2f}, "
                      f"settled within 5%: previous={previous:.3f}s current={current:.3f}s")
    finally:
        if clock:
            clock.close()
        for p in pipes:
            try:
                p.send(None)
            except (OSError,EOFError):
                pass
            p.close()
        for child in children:
            child.join(timeout=2)
            if child.is_alive():
                child.terminate()
                child.join(timeout=2)


if __name__ == "__main__":
    main()
