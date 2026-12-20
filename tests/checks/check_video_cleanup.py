"""One-shot failsafe for a synthetic player. It cannot select an existing browser."""
import ctypes as c
from ctypes import wintypes as w
import os
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from framekite.video.browser_target import image_path,locations
from framekite import windows_api as win


def close_on_failure(pid,hwnd,token,seconds):
    if (not token.isalnum() or len(token)!=10 or not 1<=seconds<=180 or pid<=0 or hwnd<=0
            or image_path(pid) not in locations() or win.owner(hwnd)!=pid):
        return
    def same_test():
        title=c.create_unicode_buffer(384)
        win.user.GetWindowTextW(hwnd,title,len(title))
        return win.owner(hwnd)==pid and ("VideoLab "+token+" ready") in title.value

    if not same_test():
        return
    handles=[win.kernel.OpenProcess(0x100000,False,p) for p in (pid,os.getppid())]
    try:
        if all(handles):
            win.kernel.WaitForMultipleObjects.argtypes=(w.DWORD,c.c_void_p,w.BOOL,w.DWORD)
            result=win.kernel.WaitForMultipleObjects(2,(w.HANDLE*2)(*handles),False,seconds*1000)
            if result in (1,258) and same_test():
                win.user.PostMessageW(w.HWND(hwnd),0x0010,0,0)
    finally:
        for handle in handles:
            if handle:
                win.kernel.CloseHandle(handle)


if __name__=="__main__" and len(sys.argv)==5:
    close_on_failure(int(sys.argv[1]),int(sys.argv[2]),sys.argv[3],int(sys.argv[4]))
