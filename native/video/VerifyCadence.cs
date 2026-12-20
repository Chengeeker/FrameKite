// Run the actual decision code without a GPU, a browser or any capture.
using InterpolatIt.Core.Gpu;
using InterpolatIt.Timing;

namespace InterpolatIt.Core.Pipeline;

public sealed partial class InterpolationSession
{
    public static void VerifyBrowserCadence()
    {
        static void Require(bool ok)
        {
            if (!ok) throw new InvalidOperationException("Video cadence regression.");
        }
        var tiny = new FrameStats(true, .1f, 4, 3, 1024, 1);
        var duplicate = new FrameStats(true, .002f, 0, 0, 1024, 1);
        var text = new FrameStats(true, .4f, 0, 0, 1024, 1);
        foreach (int fps in new[]{ 24, 25, 30, 50, 60 })
        {
            var history = new ChangeProfile();
            var estimator = new CadenceEstimator(1d/180);
            double last = 0;
            for (int i=1; i<=120; ++i)
            {
                double at = (double)i / fps;
                for (int n=1; n<=2; ++n)
                {
                    double between = last + (at-last)*n/3;
                    var grid = estimator.Classify(between);
                    Require(BrowserCadence.Classify(text, grid, between-last, 1d/fps, history) == BrowserCadence.Result.TextOnly);
                }
                var frame = i<=24 ? new FrameStats(true,.8f,620,480,1024,.8f) : tiny;
                var decision = BrowserCadence.Classify(frame, estimator.Classify(at), at-last, 1d/fps, history);
                Require(decision == BrowserCadence.Result.Accept);
                history.Add(frame.StrongFraction);
                estimator.Accept(at);
                last = at;
            }
            Require(BrowserCadence.Classify(duplicate, GridClass.OnGrid, 1d/fps, 1d/fps, history) == BrowserCadence.Result.Duplicate);
            Require(BrowserCadence.Classify(tiny, GridClass.OffGrid, .4/fps, 1d/fps, history) == BrowserCadence.Result.OffGrid);
        }
        Require(BrowserCadence.ContentRows(44,0)==(0,44));
        Require(BrowserCadence.ContentRows(44,1)==(0,35));
        Require(BrowserCadence.ContentRows(44,2)==(10,35));
        var stats = new EngineStats();
        stats.Submit(1,PlannedKind.Interpolated,true);
        stats.Submit(2,PlannedKind.Real,false);
        stats.Submit(3,PlannedKind.Interpolated,false);
        Require(stats.Presented.Total==2 && stats.Inserted==1 && stats.Generated.Total==0);
    }
}
