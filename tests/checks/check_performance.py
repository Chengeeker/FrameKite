"""Exercise actual Qt events, paint requests and window resizes, without the game."""
from time import perf_counter as now
import_started = now()
import sys
from statistics import median
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from framekite.ui.panel import Panel, QApplication, style_app, engine, ProfileStore, DEFAULTS
from PySide6.QtCore import QEvent, QObject, Qt, QPointF
from PySide6.QtGui import QEnterEvent, QMouseEvent


class PaintCount(QObject):
    def __init__(self):
        super().__init__()
        self.n = 0

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Paint:
            self.n += 1
        return False


def pump():
    # This includes Qt's backing-store flush, not the physical monitor scanout.
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.UpdateRequest)
    QApplication.processEvents()


def bench(name, count, action):
    costs, handlers = [], []
    for i in range(count):
        begin = now()
        action(i)
        handlers.append((now()-begin)*1000)
        pump()
        costs.append((now()-begin)*1000)
    p95 = sorted(costs)[(95 * len(costs)-1)//100]
    print(f"{name:13} {count:3}  {median(handlers):7.2f} ms callback   "
          f"{median(costs):7.2f} ms median   {p95:7.2f} p95   {max(costs):7.2f} max",flush=True)


def hover(widget, index):
    pt = QPointF(20, 20)
    # Synthetic events skip the OS hit test. Set the matching hover state
    # and request a full button paint so this cannot time just a no-op.
    widget.setAttribute(Qt.WA_UnderMouse,index%2==0)
    event = QEnterEvent(pt,pt,widget.mapToGlobal(pt)) if index % 2 == 0 else QEvent(QEvent.Leave)
    QApplication.sendEvent(widget,event)
    widget.update()


def drag(slider, x):
    pt = QPointF(x, slider.height()/2)
    event = QMouseEvent(QEvent.MouseMove,pt,slider.mapToGlobal(pt),
                        Qt.NoButton,Qt.LeftButton,Qt.NoModifier)
    QApplication.sendEvent(slider,event)


def measure(window, n):
    def click(group, value):
        window.groups[group].button(value).click()
    count = PaintCount()
    window.action.installEventFilter(count)
    bench("hover_main", n, lambda i:hover(window.action,i))
    assert count.n >= n, f"missing button paints: {count.n}/{n}"
    window.action.removeEventFilter(count)
    bench("hover_mode", n, lambda i:hover(window.groups["multiplier"].button(2),i))
    bench("multiplier", n, lambda i:click("multiplier",i%5+2))
    bench("mode", n//2, lambda i:click("adaptive",1-i%2))
    click("adaptive",0)
    pump()
    slider = window.scales["sharpness"]
    count.n = 0
    window.monitor.installEventFilter(count)
    slider.setSliderDown(True)
    bench("drag", n*2, lambda i:drag(slider, (22+6*i)/window.devicePixelRatioF()))
    assert slider.value()>0
    slider.setSliderDown(False)
    window.monitor.removeEventFilter(count)
    print("monitor paints during drag:",count.n)
    bench("tabs", n//2, lambda i:click("tabs",1-i%2))
    x,y,w,h = window.x(),window.y(),window.width(),window.height()
    bench("move", n, lambda i:window.move(x+i,y+i))
    bench("resize", n, lambda i:window.resize(w-2*i,h-i))
    window.flush()
    bench("write", n//2, lambda i:window.store.save(window.settings))


if __name__ == "__main__":
    with TemporaryDirectory() as directory, patch.object(engine,"preflight",return_value="Test GPU"):
        start = now()
        app = QApplication([])
        style_app(app)
        store = ProfileStore(Path(directory)/"profiles.json")
        store.save(dict(DEFAULTS, multiplier=4, hud_ai=1))
        pre = now()
        window = Panel(store)
        made = now()
        window.show()
        pump()
        done = now()
        print("import %.1f ms, Qt %.1f ms, create %.1f ms, first paint %.1f ms, UI total %.1f ms" %
              tuple(t*1000 for t in (start-import_started,pre-start,made-pre,done-made,done-start)),
              "window",window.size(),"DPR",window.devicePixelRatioF(),flush=True)
        try:
            measure(window, 6 if "--quick" in sys.argv else 40)
        finally:
            window.close()
