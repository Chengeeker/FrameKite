"""Exercise the full external pipeline on a private moving test pattern, not the desktop."""
import argparse
import os
import tkinter as tk
import math
import sys

from framekite.game import genshin_mfg as fg


def smoke(multiplier):
    fg.preflight()
    win = fg.win
    win.user.SetProcessDPIAware()
    root = tk.Tk()
    root.title("DLSS-G · 单窗口运行测试")
    canvas = tk.Canvas(root, width=960, height=540, bg="#101827", highlightthickness=0)
    canvas.pack()
    for x in range(0, 961, 60):
        canvas.create_line(x, 0, x, 540, fill="#253249")
    for y in range(0, 541, 60):
        canvas.create_line(0, y, 960, y, fill="#253249")
    canvas.create_text(480, 116, text=f"DLSS-G     /     {multiplier}×", fill="#f1f5f9",
                       font=("Segoe UI", 26, "bold"))
    canvas.create_text(480, 432, text="单窗口测试将在 15 秒后自动结束", fill="#acbfd5",
                       font=("Microsoft YaHei UI", 13))
    ball = canvas.create_oval(0, 0, 64, 64, fill="#64ddbc", outline="")
    root.update()
    hwnd = win.user.GetAncestor(root.winfo_id(), 2)
    if not hwnd or win.owner(hwnd) != os.getpid():
        raise RuntimeError("未找到本测试窗口。")
    last = -1

    def tick(elapsed):
        nonlocal last
        current = int(elapsed * 60)
        if current != last:
            last = current
            x = 480 + 352 * math.sin(current * math.pi / 72)
            canvas.coords(ball, x - 32, 238, x + 32, 302)
            root.update()

    try:
        result = fg.run((hwnd, os.getpid()), multiplier, True, duration=15, tick=tick)
    finally:
        root.destroy()
    win.check_profile()
    if result.samples < 3:
        sys.exit("未取得至少三段有效生成帧数据，不能确认工作正常。")
    print("测试窗口捕获和 DLSS-G 输出通过，尚需单独验证原神。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--multiplier", type=int, choices=range(2, 7), default=fg.DEFAULTS["multiplier"])
    smoke(parser.parse_args().multiplier)
