// Browser overlay policy for the MIT Interpolate-it 1.1.1 presenter.
using System.Runtime.InteropServices;
using InterpolatIt.Core.Native;

namespace InterpolatIt.Core.Presentation;

// A maximized Chromium window and the full-screen player can cover the same
// rectangle. Also watch frame decorations and WS_MAXIMIZE. While they change,
// keep the underlying page live, even when the inference thread is busy.
internal struct BrowserTransition
{
    private int _width, _height;
    private uint _style;
    private double _until;

    internal bool Changing(int width, int height, uint style, double now)
    {
        uint frame = style & 0x01C40000u; // WS_MAXIMIZE | WS_CAPTION | WS_THICKFRAME
        if (_width != 0 && (_width != width || _height != height || _style != frame))
            _until = now + .060;
        (_width, _height, _style) = (width, height, frame);
        return now < _until;
    }

    // A silent decoder, model rebuild or paused page must not leave a still
    // image over live browser controls. Never add buffering to moving video.
    internal static double IdleLimit(bool textOnly, double sourcePeriod) =>
        textOnly ? .10 : Math.Clamp(3 * sourcePeriod, .12, .18);
}

public sealed partial class OverlayWindow
{
    private readonly bool _liveTop;
    private long _regionSize;
    private bool _settingRegion;
    private double _retryPlacement;
    private readonly object _visibility = new();
    private bool _withdrawn;

    [DllImport("gdi32.dll", ExactSpelling=true)]
    private static extern nint CreateRectRgn(int left, int top, int right, int bottom);
    [DllImport("gdi32.dll", ExactSpelling=true)]
    private static extern int DeleteObject(nint handle);
    [DllImport("user32.dll", ExactSpelling=true)]
    private static extern int SetWindowRgn(nint window, nint region, int redraw);

    private static long Size(int width, int height) => ((long)height << 32) | (uint)width;
    internal static int Top(int height) => (int)Math.Round(height * .22);

    // Only this window's own message thread changes its region. Never change
    // the target browser. The browser can animate text between video samples,
    // including on refreshes where no new interpolated frame is due.
    private void UpdateLiveRegion(nint window)
    {
        if (!_liveTop || _settingRegion || window == 0 || window != Handle ||
            !User32.GetClientRect(window, out var rect) || rect.IsEmpty) return;
        long size = Size(rect.Width, rect.Height);
        if (Interlocked.Read(ref _regionSize) == size) return;
        _settingRegion = true;
        try
        {
            nint region = CreateRectRgn(0, Top(rect.Height), rect.Width, rect.Height);
            if (region == 0 || SetWindowRgn(window, region, 1) == 0)
            {
                if (region != 0) DeleteObject(region);
                Interlocked.Exchange(ref _regionSize, -1);
                return;
            }
            // USER owns the region on success.
            Interlocked.Exchange(ref _regionSize, size);
        }
        finally { _settingRegion = false; }
    }

    // SetWindowPos is posted asynchronously. A requested rectangle does not
    // establish that the old fullscreen surface has actually moved.
    internal bool Placed(RECT target, double tick)
    {
        long region = Interlocked.Read(ref _regionSize);
        if (region < 0) throw new InvalidOperationException("Could not expose the browser text band.");
        if ((!_liveTop || region == Size(target.Width, target.Height)) &&
            Dwm.TryGetExtendedFrameBounds(Handle, out var actual) &&
            actual.Left == target.Left && actual.Top == target.Top &&
            actual.Right == target.Right && actual.Bottom == target.Bottom)
            return true;
        if (tick >= _retryPlacement)
        {
            _retryPlacement = tick + .10;
            SetBounds(target);
        }
        return false;
    }

    private void ApplyCloak(bool hide)
    {
        lock (_visibility)
        {
            if (_withdrawn || _cloaked == hide) return;
            Dwm.SetCloak(Handle, hide);
            _cloaked = hide;
        }
    }

    // Do this before waiting on the presenter, GPU and model at shutdown.
    // An in-flight presentation must not uncover the overlay again.
    internal void Withdraw()
    {
        lock (_visibility)
        {
            _withdrawn = true;
            _cloaked = true;
            Dwm.SetCloak(Handle, true);
        }
    }
}

public static class VerifySurface
{
    public static void Run()
    {
        static void Require(bool ok)
        {
            if (!ok) throw new InvalidOperationException("Browser surface regression.");
        }
        var change = new BrowserTransition();
        Require(!change.Changing(2560, 1440, 0, 1.0));
        Require(change.Changing(2560, 1440, 0x01C40000, 1.1));
        Require(change.Changing(2560, 1400, 0x01C40000, 1.15));
        Require(change.Changing(2560, 1400, 0x01C40000, 1.18));
        Require(!change.Changing(2560, 1400, 0x11C40000, 1.22));
        Require(change.Changing(1384, 830, 0x00C40000, 1.3));
        Require(!change.Changing(1384, 830, 0x00C40000, 1.37));
        Require(OverlayWindow.Top(1440) == 317 && OverlayWindow.Top(830) == 183);
        Require(BrowserTransition.IdleLimit(true, 1d/24) == .10);
        Require(BrowserTransition.IdleLimit(false, 1d/60) == .12);
        Require(BrowserTransition.IdleLimit(false, 1d/10) == .18);
    }
}
