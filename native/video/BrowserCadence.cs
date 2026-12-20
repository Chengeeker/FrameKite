// Browser-only integration for the MIT Interpolate-it 1.1.1 engine.
using InterpolatIt.Core.Gpu;
using InterpolatIt.Timing;

namespace InterpolatIt.Core.Pipeline
{
    public sealed partial class EngineStats
    {
        // Render completion and presentation are separate events. A queued
        // interpolation can still miss its slot or be replaced by a newer frame.
        private long _inserted, _textOnly, _subtle;
        public long Subtle => Interlocked.Read(ref _subtle);
        internal void CountSubtle() => Interlocked.Increment(ref _subtle);
        public long Inserted => Interlocked.Read(ref _inserted);
        public long TextOnly => Interlocked.Read(ref _textOnly);
        internal volatile bool OnlyTextMoving;
        internal void CountTextOnly()
        {
            OnlyTextMoving = true;
            Interlocked.Increment(ref _textOnly);
        }
        internal void Submit(double now, PlannedKind kind, bool cloaked)
        {
            if (cloaked) return;
            Presented.Mark(now);
            if (kind == PlannedKind.Interpolated) Interlocked.Increment(ref _inserted);
        }
    }

    internal static class BrowserCadence
    {
        internal enum Result { Accept, Duplicate, TextOnly, Minor, OffGrid }

        internal static Result Classify(FrameStats frame, GridClass grid, double gap,
                                        double period, ChangeProfile changes)
        {
            if (!frame.HasPrevious) return Result.Accept;
            if (frame.ChangedTiles == 0)
                return frame.MaxTileDiff > FrameAnalyzer.DuplicateThreshold ? Result.TextOnly : Result.Duplicate;
            if (Due(grid, gap, period)) return Result.Accept;
            if (grid == GridClass.OffGrid && frame.ChangedFraction < .02f) return Result.OffGrid;
            return changes.IsMinor(frame.StrongFraction) ? Result.Minor : Result.Accept;
        }

        // The video can change from a pan to a moving mouth in a single frame.
        // Once on the video clock, don't make motion beat the previous scene's
        // histogram. Still reject unchanged pictures and interleaved UI updates.
        private static bool Due(GridClass grid, double gap, double period)
        {
            if (grid == GridClass.OnGrid) return true;
            if (!(period > 0)) period = 1d / 30;
            period = Math.Clamp(period, 1d / 60, 1d / 20);
            // Allow one refresh of jitter on a typical 30 fps source. A late
            // change may also be the first frame after a pause or a seek.
            return gap >= .74 * period;
        }

        internal static (int first, int end) ContentRows(int rows, int bands)
        {
            int first = bands == 2 ? (int)Math.Ceiling(rows * .22) : 0;
            int end = bands > 0 ? (int)Math.Floor(rows * .80) : rows;
            return first < end ? (first, end) : (0, rows);
        }
    }
}

namespace InterpolatIt.Core.Gpu
{
    public sealed unsafe partial class FrameAnalyzer
    {
        internal int TextBands { get; init; }

        // A skipped sample must not become the next reference. This lets a
        // slow fade accumulate above the threshold without another GPU pass.
        internal void KeepReference()
        {
            _current = 1 - _current;
            (_lumaCur, _lumaPrev) = (_lumaPrev, _lumaCur);
        }
    }

    public sealed partial class FrameStore
    {
        // Only an unqueued, freshly captured slot may be returned. Frequent
        // webpage repaints must not evict a real frame still awaiting its turn.
        internal void DiscardLast(GpuFrame frame)
        {
            int index = (_nextReal + _real.Length - 1) % _real.Length;
            if (!ReferenceEquals(_real[index], frame)) throw new InvalidOperationException();
            frame.Id = -1;
            _nextReal = index;
        }
    }
}
