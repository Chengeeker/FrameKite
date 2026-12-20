// Local integration for the MIT Interpolate-it 1.1.1 engine. See directml/LICENSE.txt.
using InterpolatIt.Core.Capture;
using InterpolatIt.Core.Gpu;
using InterpolatIt.Core.Inference;
using InterpolatIt.Core.Native;
using InterpolatIt.Timing;

namespace InterpolatIt.Core.Pipeline;

public sealed partial class InterpolationSession
{
    // Choose after cadence detection. Recheck when a slower warm-up hides a fast source.
    // At 180 Hz the 60 fps x2 tie is scheduled as 180. Two full flow runs per
    // source frame can overrun the interval. Only size the flow grid down, never
    // the captured frames, pair mask, protected text or the final composite.
    private sealed class MotionBudget
    {
        private int _votes;
        private const int Compact = 832 * 448;
        // No oscillation or model rebuild on every transient duplicate / animation.
        public bool Reduce(ref int pixels, double target, double source, bool starting)
        {
            if (pixels <= Compact) return false;
            if (target - source < 90 || !(source > 0))
            {
                _votes = Math.Max(0, _votes - 2);
                return false;
            }
            if (!starting && ++_votes < 12) return false;
            pixels = Compact;
            return true;
        }
    }

    // Offline integration check. Render pairs with zero flow and a 50/50 centre.
    // No desktop window, media or capture is involved.
    public static unsafe int VerifyVideoBands()
    {
        foreach (var (fps, factor, expectedW) in new[] { (24, 2, 1280), (30, 2, 1280), (60, 2, 832), (30, 4, 832) })
        {
            var pacing = PacingPolicy.Select(1d/fps, 1d/180, factor, true);
            int flowPixels = 1280 * 704;
            new MotionBudget().Reduce(ref flowPixels, PacingPolicy.OutputRate(pacing, 1d/180), fps, true);
            var size = InferenceSizing.For(2560, 1440, flowPixels);
            if (size.Width != expectedW) throw new Exception("Unexpected video inference tier");
        }
        int initial = 1280 * 704;
        var budget = new MotionBudget();
        for (int i=0; i<20; i++)
            if (budget.Reduce(ref initial, i%2==0 ? 180 : 60, 30, false))
                throw new Exception("A transient frame rate change switched tiers");
        for (int i=0; i<48; i++)
            if (budget.Reduce(ref initial, 180, 60, false) != (i==11))
                throw new Exception("Unexpected number of frame rate transitions");
        using var gpu = GpuDevice.Create();
        const int w = 640, h = 384, n = w*h;
        using var a = new GpuFrame(gpu, w, h);
        using var b = new GpuFrame(gpu, w, h);
        using var output = new GpuFrame(gpu, w, h);
        using var mixer = new Synthesizer(gpu);
        mixer.Configure(w,h);
        var pixels = new byte[4*n];
        foreach (var pair in new[] { (a, (byte)32), (b, (byte)224) })
        {
            Array.Fill(pixels, pair.Item2);
            fixed (byte* ptr = pixels)
            using (gpu.UseContext())
                gpu.Context.UpdateSubresource(pair.Item1.Texture, 0, null, (nint)ptr, w*4, n*4);
        }
        var field = new ushort[n*5];
        fixed (ushort* ptr = field)
            mixer.UploadField((nint)ptr, (nint)(ptr+4*n));
        int tested=0;
        foreach (int mode in new[]{0,1,2})
        foreach (float t in new[]{.25f,.5f,.75f})
        {
            mixer.Render(a.View,b.View,w,h,w,h,output.Target,mode,t);
            gpu.WaitForGpu();
            var data = gpu.ReadBack(output.Texture,w,h);
            for (int y=0; y<h; y++)
            {
                float fraction=(y+.5f)/h;
                if ((fraction>.22f && fraction<.234f) || (fraction>.786f && fraction<.80f)) continue;
                bool protectedRow=(mode>0 && fraction>=.80f) || (mode==2 && fraction<=.22f);
                int expected=protectedRow ? (t<=.5f ? 32 : 224) : 128;
                for (int x=0; x<w; ++x)
                {
                    if (Math.Abs(data[(y*w+x)*4]-expected)>1)
                        throw new InvalidOperationException($"Band mismatch at {x},{y} in mode {mode} t={t}");
                    tested++;
                }
            }
        }
        return tested;
    }

    // RTX enhancement without a motion model. Only decoded pictures are presented,
    // at most once each. Never send audio or record a window.
    private void RunEnhancedVideo()
    {
        var ctx = _ctx;
        var stats = ctx.Stats;
        using var enhancer = VideoEnhancer.TryCreate(ctx.Gpu, out var problem);
        if (enhancer is null)
        {
            stats.EnhanceProblem = problem ?? "no video processor";
            throw new InvalidOperationException(stats.EnhanceProblem);
        }
        using var capture = new WgcCapture(ctx.Gpu, Options.TargetWindow);
        using var store = new FrameStore(ctx.Gpu, realCapacity: 8, generatedCapacity: 1);
        WaitHandle[] handles = [capture.FrameSignal, ctx.Stop.Token.WaitHandle];
        stats.Pacing = "video cleanup only";
        stats.State = EngineState.Waiting;
        long id = 0;
        double last = double.NaN;
        double delay = 0;
        while (!ctx.Stop.IsCancellationRequested)
        {
            WaitHandle.WaitAny(handles, 100);
            if (capture.IsClosed) { ctx.RequestStop("the target window was closed"); break; }
            if (!capture.TryAcquire(out var first)) continue;
            var frame = first!;
            try
            {
                // A browser may repaint HTML at monitor rate. Avoid a growing queue.
                for (int i=0; i<3 && capture.TryAcquire(out var latest); ++i)
                {
                    frame.Dispose();
                    frame = latest!;
                }
                stats.Arrived.Mark();
                if (!ctx.Enabled || ctx.Stop.IsCancellationRequested) continue;
                int w = frame.ContentWidth, h = frame.ContentHeight;
                if (w <= 0 || h <= 0) continue;
                if (w != store.Width || h != store.Height)
                {
                    if (store.Width != 0) { ctx.RequestStop("window resized"); break; }
                    stats.Enhancing = false;
                    var (ww, wh) = VideoEnhancer.WorkSize(w, h);
                    if ((long)ww*wh < VideoEnhancer.MinPixels)
                    {
                        stats.EnhanceProblem = "video too small";
                        throw new InvalidOperationException(stats.EnhanceProblem);
                    }
                    enhancer.Configure(w, h, w, h);
                    EnhancerCheck result = enhancer.Check();
                    if (!result.Engaged)
                    {
                        stats.EnhanceProblem = "driver did not change test pixels";
                        throw new InvalidOperationException(stats.EnhanceProblem);
                    }
                    ctx.Queue.Clear();
                    store.Configure(w, h);
                    ctx.ContentWidth = stats.Width = w;
                    ctx.ContentHeight = stats.Height = h;
                    stats.EnhanceWidth = ww;
                    stats.EnhanceHeight = wh;
                    stats.Enhancing = true;
                    stats.EnhanceProblem = null;
                    stats.EnhanceMs = result.Milliseconds;
                    delay = Math.Clamp(result.Milliseconds * .001, .001, .05);
                    // Do not present the picture that waited for the driver check.
                    continue;
                }
                double start = Qpc.Now;
                if (start-frame.Time > .100) continue;
                var real = store.StoreReal(frame, id);
                enhancer.Process(real.Texture, real.Texture);
                ctx.Gpu.WaitForGpu();
                real.Enhanced = true;
                double cost = Qpc.Now-start;
                stats.EnhanceMs = .9*stats.EnhanceMs + cost*100;
                long refresh;
                double period;
                lock (ctx.Timing)
                {
                    period = ctx.Clock.Period;
                    long extra = 1 + (long)Math.Ceiling(delay/period);
                    refresh = GlassRefresh(ctx.Clock, frame.Time) + extra;
                    stats.DelayMs = extra*period*1000;
                }
                ctx.Queue.Enqueue(new QueuedFrame(refresh, real, PlannedKind.Real, id, id, 0f));
                stats.Accepted.Mark();
                if (frame.Time > last && frame.Time - last < .25)
                {
                    ctx.SourcePeriod = .9*ctx.SourcePeriod + .1*(frame.Time-last);
                    stats.TargetFps = stats.SourceFps = 1/ctx.SourcePeriod;
                }
                last = frame.Time;
                ++id;
            }
            finally { frame.Dispose(); }
        }
    }
}
