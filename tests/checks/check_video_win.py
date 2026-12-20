"""Windows timing probes for check_browser_video. Only for the isolated test child tree.

WGC timestamps and process-loopback packet positions use the same 100 ns QPC units.
No microphone, desktop capture, or system-wide audio fallback.
"""
import ctypes as c
import functools
import threading
import time
import uuid
from ctypes import wintypes as w

from framekite import windows_api as win

p,i,u,q=c.c_void_p,c.c_int32,c.c_uint32,c.c_int64
R=c.byref
comb=c.WinDLL("combase")
d3d=c.WinDLL("d3d11")
mm=c.WinDLL("mmdevapi")
GUID=c.c_ubyte*16


def iid(value):
    return GUID.from_buffer_copy(uuid.UUID(value).bytes_le)


def check(hr,what):
    if hr<0:
        raise OSError(f"{what} · 0x{hr&0xffffffff:08x}")
    return hr


@functools.lru_cache(maxsize=256)
def _fn(address,result,types):
    return c.WINFUNCTYPE(result,p,*types)(address)


def call(obj,index,types=(),*args,result=i):
    if not obj:
        raise RuntimeError("COM object unavailable")
    address=c.cast(obj,c.POINTER(c.POINTER(p))).contents[index]
    return _fn(address,result,types)(obj,*args)


def query(obj,name):
    out=p()
    check(call(obj,0,(p,p),R(iid(name)),R(out)),"QueryInterface "+name)
    return out


def release(*items):
    for item in items:
        if item:
            call(item,2,result=u)


def close(*items):
    for item in items:
        if item:
            closable=query(item,"30d5a829-7fa4-4026-83bb-d75bae4ea99e")
            call(closable,6)
            release(closable,item)


def factory(name,interface):
    name="Windows.Graphics.Capture."+name
    h,out=p(),p()
    check(comb.WindowsCreateString(name,len(name),R(h)),"HSTRING")
    try:
        check(comb.RoGetActivationFactory(h,R(iid(interface)),R(out)),name)
    finally:
        comb.WindowsDeleteString(h)
    return out


class Pair(c.Structure):
    _fields_=[("w",i),("h",i)]


class Box(c.Structure):
    _fields_=[(name,u) for name in ("left","top","front","right","bottom","back")]


class Mapped(c.Structure):
    _fields_=[("ptr",p),("stride",u),("pitch",u)]


class Capture:
    """Copy requested thin strips only. The caller must identify its own unique test source."""
    def __init__(self,hwnd,pid,create_areas):
        if not hwnd or not pid or win.owner(hwnd)!=pid:
            raise RuntimeError("测试窗口已更换")
        self.hwnd,self.pid=hwnd,pid
        self.device,self.context,self.surface=p(),p(),p()
        self.item,self.pool,self.session=p(),p(),p()
        check(comb.RoInitialize(1),"RoInitialize")
        try:
            self.start(create_areas)
        except BaseException:
            self.close()
            raise

    def start(self,create_areas):
        self.size=Pair()
        interop=factory("GraphicsCaptureItem","3628e81b-3cac-4c60-b7f4-23ce0e0c3356")
        try:
            check(call(interop,3,(p,p,p),self.hwnd,
                       R(iid("79c3f95b-31f7-4ec2-a464-632ef5d30760")),R(self.item)),"CreateForWindow")
        finally:
            release(interop)
        check(call(self.item,7,(p,),R(self.size)),"item size")
        self.w,self.h=self.size.w,self.size.h
        if not (160<=self.w<=8192 and 90<=self.h<=8192):
            raise ValueError("测试捕获尺寸无效")
        check(d3d.D3D11CreateDevice(None,1,None,32,None,0,7,R(self.device),None,R(self.context)),"D3D11")
        # WGC's free-threaded producer and our strip copies share a D3D device.
        mt=query(self.context,"9b7e4e00-342c-4106-a19f-4f2704f689f0")
        try:
            call(mt,5,(i,),1)
            if not call(mt,6):
                raise RuntimeError("未能设置捕获线程保护")
        finally:
            release(mt)
        dx=query(self.device,"54ec77fa-1377-44e6-8c32-88fd5f44c84c")
        wrapper=p()
        check(d3d.CreateDirect3D11DeviceFromDXGIDevice(dx,R(wrapper)),"D3D interop")
        dev=query(wrapper,"a37624ab-8d5f-4650-9d3e-9eae3d9bc670")
        statics=factory("Direct3D11CaptureFramePool","589b103f-6bbc-5df5-a991-02e28b3b66d5")
        try:
            check(call(statics,6,(p,i,i,Pair,p),dev,87,3,self.size,R(self.pool)),"CreateFreeThreaded")
        finally:
            release(statics,dev,wrapper,dx)
        check(call(self.pool,10,(p,p),self.item,R(self.session)),"CreateCaptureSession")
        cursor=query(self.session,"2c39ae40-7d2e-5044-804e-8b6799d4cf9e")
        call(cursor,7,(c.c_ubyte,),0)
        release(cursor)
        interval=query(self.session,"67c0ea62-1f85-5061-925a-239be0ac09cb")
        call(interval,7,(q,),10000)
        release(interval)
        self.set_areas(create_areas)
        check(call(self.session,6),"StartCapture")

    def set_areas(self,create_areas):
        if self.surface:
            release(self.surface)
            self.surface=p()
        self.areas=[]
        n=0
        for left,top,width,height in create_areas(self.w,self.h):
            if min(width,height)<=0 or min(left,top)<0 or left+width>self.w or top+height>self.h:
                raise ValueError("测试区域超出窗口")
            self.areas.append((n,width,height,Box(left,top,0,left+width,top+height,1)))
            n+=height
        # D3D11_USAGE_STAGING, BGRA8, CPU_READ. Only rows needed for verification.
        desc=(u*11)(max(a[1] for a in self.areas),n,1,1,87,1,0,3,0,0x20000,0)
        check(call(self.device,5,(p,p,p),R(desc),None,R(self.surface)),"staging texture")

    def next(self):
        frame=p()
        check(call(self.pool,7,(p,),R(frame)),"TryGetNextFrame")
        if not frame:
            return
        ts,sz,surface,access,tex=q(),Pair(),p(),p(),p()
        try:
            check(call(frame,7,(p,),R(ts)),"SystemRelativeTime")
            check(call(frame,8,(p,),R(sz)),"ContentSize")
            if (sz.w,sz.h)!=(self.w,self.h) or win.owner(self.hwnd)!=self.pid:
                raise RuntimeError("测试窗口尺寸或 PID 已改变")
            check(call(frame,6,(p,),R(surface)),"Surface")
            access=query(surface,"a9b3d012-3df2-4ee3-b8d1-8695f457d3c1")
            check(call(access,3,(p,p),R(iid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")),R(tex)),"texture")
            for y,_,_,src in self.areas:
                call(self.context,46,(p,u,u,u,u,p,u,p),self.surface,0,0,y,0,tex,0,R(src),result=None)
            rows=Mapped()
            check(call(self.context,14,(p,u,i,u,p),self.surface,0,1,0,R(rows)),"map")
            try:
                strips=[b"".join(c.string_at(rows.ptr+(n+dy)*rows.stride,width*4)
                                 for dy in range(height)) for n,width,height,_ in self.areas]
            finally:
                call(self.context,15,(p,u),self.surface,0,result=None)
            return ts.value/1e7,strips
        finally:
            release(tex,access,surface)
            close(frame)

    def close(self):
        close(self.session,self.pool)
        release(self.item,self.surface,self.context,self.device)
        comb.RoUninitialize()

class Format(c.Structure):
    _pack_=1
    _fields_=[("tag",w.WORD),("channels",w.WORD),("rate",u),("bytes",u),
              ("align",w.WORD),("bits",w.WORD),("extra",w.WORD)]


class Variant(c.Structure):
    _fields_=[("tag",w.WORD),("reserve",w.WORD*3),("length",u),("data",p)]


# Completion and the last native Release can be on different system threads.
# Pin the tiny callback table to this bounded diagnostic process, even on timeout.
# COM/audio handles themselves are always released at end of the browser batch.
_pending=set()


class Loopback:
    """Collect pulse locations only from the child process and its browser audio service."""
    RATE=48000
    def __init__(self,child):
        if child.poll() is not None or not child.pid or not any(
                "--user-data-dir=" in str(arg) and "video-test-" in str(arg) for arg in child.args):
            raise ValueError("只允许独立浏览器测试配置")
        self.client,self.grab,self.op=p(),p(),p()
        self.events=[]
        self.bad=0
        self.origin=0.
        self.packets=0
        self.max_sample=0
        self.started=False
        self.done=threading.Event()
        self.refs=1
        check(comb.RoInitialize(1),"RoInitialize")
        try:
            self._activate(child.pid)
        except BaseException:
            self.close()
            raise

    def _activate(self,pid):
        interfaces=[bytes(iid(value)) for value in ("00000000-0000-0000-c000-000000000046",
                    "41d949ab-9862-444a-80f6-c261334da5eb","94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")]

        @c.WINFUNCTYPE(u,p)
        def inc(this):
            self.refs+=1
            return self.refs

        @c.WINFUNCTYPE(u,p)
        def dec(this):
            self.refs-=1
            return self.refs

        @c.WINFUNCTYPE(i,p,p,c.POINTER(p))
        def qi(this,what,out):
            if c.string_at(what,16) in interfaces:
                self.refs+=1
                out[0]=this
                return 0
            out[0]=None
            return -2147467262

        @c.WINFUNCTYPE(i,p,p)
        def complete(this,operation):
            self.done.set()
            return 0

        self.calls=qi,inc,dec,complete
        self.vtbl=(p*4)(*(c.cast(fn,p) for fn in self.calls))
        self.handler=p(c.addressof(self.vtbl))
        # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK, include only target process tree.
        params=(u*3)(1,pid,0)
        prop=Variant(65,(w.WORD*3)(),c.sizeof(params),c.addressof(params))
        client_iid=iid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2")
        self.parameters=params,prop,client_iid
        _pending.add(self)
        check(mm.ActivateAudioInterfaceAsync("VAD\\Process_Loopback",R(client_iid),R(prop),
                                              R(self.handler),R(self.op)),"audio activation")
        if not self.done.wait(6):
            raise TimeoutError("等待独立音轨超时")
        hr=i()
        check(call(self.op,3,(p,p),R(hr),R(self.client)),"GetActivateResult")
        check(hr.value,"process loopback")
        fmt=Format(1,2,self.RATE,self.RATE*4,4,16,0)
        check(call(self.client,3,(i,u,q,q,p,p),0,0x80020000,0,0,R(fmt),None),"IAudioClient.Initialize")
        check(call(self.client,14,(p,p),R(iid("c8adbd64-e71e-48a0-a4de-185c395cd317")),R(self.grab)),
              "IAudioCaptureClient")
        check(call(self.client,10),"audio start")
        self.started=True

    def reset(self):
        """Discard old pulses, keeping one audio client and MTA for a test window."""
        if not self.started:
            raise RuntimeError("独立音轨已关闭")
        self.poll()
        self.events.clear()
        self.bad=self.packets=self.max_sample=0

    def poll(self):
        length=u()
        while True:
            check(call(self.grab,5,(p,),R(length)),"GetNextPacketSize")
            if not length.value:
                break
            data,frames,flags,tick=p(),u(),u(),q()
            check(call(self.grab,3,(p,p,p,p,p),R(data),R(frames),R(flags),None,R(tick)),"GetBuffer")
            try:
                self.packets+=1
                if flags.value & 4 or not tick.value:
                    self.bad+=1
                    continue
                if flags.value & 2 or not data:
                    continue
                samples=memoryview(c.string_at(data.value,frames.value*4)).cast("h")[::2]
                peak=max(max(samples),-min(samples))
                self.max_sample=max(peak,self.max_sample)
                when=tick.value/1e7
                if peak>=3 and (not self.events or when-self.events[-1]>.35):
                    onset=next(k for k,x in enumerate(samples) if abs(x)>=3)
                    self.events.append(when+onset/self.RATE)
            finally:
                check(call(self.grab,4,(u,),frames.value),"ReleaseBuffer")

    def close(self):
        if getattr(self,"closed",False):
            return
        self.closed=True
        if self.started:
            call(self.client,11)
        self.started=False
        release(self.grab,self.client,self.op)
        self.grab,self.client,self.op=p(),p(),p()
        comb.RoUninitialize()
