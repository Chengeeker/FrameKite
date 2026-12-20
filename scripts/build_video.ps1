# Explicit local opt-in only. Build the MIT video core, never an installer or any game binary.
# Roslyn comes with the signed PowerShell 7.6 installation. All inputs stay offline.
using namespace Microsoft.CodeAnalysis
using namespace Microsoft.CodeAnalysis.CSharp
using namespace System.Collections.Generic
using namespace System.IO
[CmdletBinding()]
param([Parameter(Mandatory)][switch]$VideoOnly,[switch]$IncludeSelfTest,[switch]$SurfaceTrial,
      [string]$InteropPath='C:\Program Files\dotnet\packs\Microsoft.NETCore.App.Ref\8.0.30\analyzers\dotnet\cs')
$ErrorActionPreference='Stop'
if (!$VideoOnly -or [Environment]::Version.Major -ne 10) { throw 'Use PowerShell 7.6 -VideoOnly' }
$projectRoot = Split-Path -Parent $PSScriptRoot
$work = Join-Path $projectRoot '.local\video-rife-111'
$inputZip = Join-Path $work 'source-1.1.1.zip'
$portable = Join-Path $work 'portable\{app}'
$dest = Join-Path $work 'directml'
if ((Get-FileHash -LiteralPath $inputZip).Hash -ne 'B592229481B421EE006DEB80DDFEAA69D6DD8657598CC2F102DA0819E7E646C6') {
    throw 'Unexpected Interpolate-it source archive'
}
foreach ($folder in @($work,$dest,$portable)) {
    if ([Directory]::Exists($folder) -and [DirectoryInfo]::new($folder).LinkTarget) { throw 'Linked path' }
}
$null=[Directory]::CreateDirectory($dest)
$trees=[List[SyntaxTree]]::new()
$resources=[List[ResourceDescription]]::new()
$refs=[List[MetadataReference]]::new()
$globalUsings = @'
global using System;
global using System.Collections.Generic;
global using System.IO;
global using System.Linq;
global using System.Net.Http;
global using System.Threading;
global using System.Threading.Tasks;
[assembly:System.Reflection.AssemblyVersion("1.1.1.0")]
[assembly:System.Reflection.AssemblyTitle("Interpolate-it 1.1.1 / DirectML video only")]
[assembly:System.Reflection.AssemblyCopyright("Copyright (c) 2026 Erik Robberts, MIT")]
'@
$trees.Add([CSharpSyntaxTree]::ParseText($globalUsings))
$custom=Join-Path $projectRoot 'native\video'
$units=@('BrowserEffects.cs')
# The offline pair-only test DLL never connects a browser or runs its timeline.
if (!$IncludeSelfTest) { $units+=@('BrowserCadence.cs','VerifyCadence.cs') }
if ($IncludeSelfTest) { $units+='VideoSelfTest.cs' }
if ($SurfaceTrial) { $units+='BrowserSurface.cs' }
foreach ($name in $units) {
    $trees.Add([CSharpSyntaxTree]::ParseText([File]::ReadAllText((Join-Path $custom $name)),$null,$name))
}
function Edit-VideoSource([string]$Text,[string]$Find,[string]$With) {
    if ($Text.IndexOf($Find) -lt 0 -or $Text.IndexOf($Find) -ne $Text.LastIndexOf($Find)) {
        throw "Expected one occurrence of $Find"
    }
    return $Text.Replace($Find,$With)
}
$zip=[Compression.ZipFile]::OpenRead($inputZip)
$patched=0
try {
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName -eq 'Interpolate-it-1.1.1/LICENSE') {
            $license = [StreamReader]::new($entry.Open())
            try { [File]::WriteAllText((Join-Path $dest 'LICENSE.txt'),$license.ReadToEnd()) } finally { $license.Dispose() }
        }
        if (!$entry.FullName.StartsWith('Interpolate-it-1.1.1/src/InterpolatIt.Core/')) {continue}
        if ($entry.Name.EndsWith('.hlsl')) {
            $bytes=[MemoryStream]::new()
            $src=$entry.Open()
            try { $src.CopyTo($bytes) } finally { $src.Dispose() }
            $buffer=$bytes.ToArray()
            $bytes.Dispose()
            if ($entry.Name -eq 'Synthesize.hlsl') {
                $shader=[Text.Encoding]::UTF8.GetString($buffer)
                $bands=[File]::ReadAllText((Join-Path $custom 'TextBands.hlsl'))
                $shader=Edit-VideoSource $shader 'float3 _pad;' 'float3 Protection;'
                $shader=Edit-VideoSource $shader 'float4 main(' ($bands+[Environment]::NewLine+'float4 main(')
                $shader=Edit-VideoSource $shader 'float2 flowA =' 'float keep = sourceWeight(uv.y);
    [branch] if (keep >= 1.0) return sourceText(pos.xy);
    float2 flowA ='
                $shader=Edit-VideoSource $shader 'return float4(a * m + b * (1.0 - m), 1.0);' 'float4 result = float4(a * m + b * (1.0 - m), 1.0);
    [branch] if (keep > 0.0) return lerp(result, sourceText(pos.xy), keep);
    return result;'
                $buffer=[Text.Encoding]::UTF8.GetBytes($shader)
                ++$patched
            }
            $factory={ return [MemoryStream]::new($buffer,$false) }.GetNewClosure()
            $resources.Add([ResourceDescription]::new(('Shaders/'+$entry.Name),$factory,$true))
        } elseif ($entry.Name.EndsWith('.cs')) {
            $reader=[StreamReader]::new($entry.Open())
            try { $code=$reader.ReadToEnd() } finally { $reader.Dispose() }
            if ($entry.Name -eq 'InterpolationSession.Interpolate.cs') {
                $start=$code.IndexOf("// Vendor providers come from")
                $end=$code.IndexOf("var backends = EpCatalog.GetBackends();")
                if ($start -lt 0 -or $end -le $start) { throw 'Source mismatch' }
                # DirectML is already in the published package. Never ask WinML to provision an external EP.
                $code=$code.Substring(0,$start)+'if (Options.BackendId != "dml") throw new InvalidOperationException("DirectML only");'+
                    [Environment]::NewLine+'        '+$code.Substring($end)
                if ($code.Contains('EnsureProviderAsync')) {throw 'Unexpected additional EP provisioning'}
                $code=Edit-VideoSource $code 'int maxPixels = InferenceSizing.TierAtOrBelow(Options.MaxInferencePixels);' 'var motionBudget = new MotionBudget();
        int maxPixels = InferenceSizing.TierAtOrBelow(Options.MaxInferencePixels);'
                $code=Edit-VideoSource $code 'stats.TargetFps = outputRate;' 'stats.TargetFps = outputRate;
                        if (motionBudget.Reduce(ref maxPixels, outputRate, 1.0 / period, false) &&
                            InferenceSizing.For(w,h,maxPixels,chosen.Multiple) != (inferenceWidth, inferenceHeight))
                        {
                            ResetTimeline();
                            foreach (var old in sessions.Values) old.Dispose();
                            sessions.Clear();
                            flow = null;
                            changes.Clear();
                            maskPair = (-1,-1);
                            inferenceMs = 0;
                            generation = 0.006;
                            id++;
                            continue;
                        }'
                $code=Edit-VideoSource $code 'model = PacingPolicy.Select(period, refresh, Options.Factor, locked).Kind == PacingKind.Continuous ? anyTimestep : chosen;' '
                            var initialMode = PacingPolicy.Select(period, refresh, Options.Factor, locked);
                            model = initialMode.Kind == PacingKind.Continuous ? anyTimestep : chosen;
                            motionBudget.Reduce(ref maxPixels, PacingPolicy.OutputRate(initialMode,refresh), 1.0/period, true);
                            var size = InferenceSizing.For(w,h,maxPixels,chosen.Multiple);
                            if (size != (inferenceWidth, inferenceHeight) && sessions.Count == 0)
                            {
                                (inferenceWidth, inferenceHeight) = size;
                                stats.InferenceWidth = inferenceWidth;
                                stats.InferenceHeight = inferenceHeight;
                                analyzer.Configure(inferenceWidth, inferenceHeight);
                                analyzer.Reset();
                                synthesizer.Configure(inferenceWidth, inferenceHeight);
                                tensor.Dispose();
                                tensor = new NativeBuffer(analyzer.TensorBytes);
                                analyzer.Analyze(stored.View, w, h, w, h, tensor.Pointer);
                            }'
                # The movie preset may need both models. Build the second one before
                # showing the overlay instead of stalling the first cadence switch.
                $code=Edit-VideoSource $code 'flow = SessionFor(model, inferenceWidth, inferenceHeight);      // seconds, the first time' '
                            if (chosen.Id != anyTimestep.Id)
                            {
                                var other = model.Id == chosen.Id ? anyTimestep : chosen;
                                SessionFor(other, inferenceWidth, inferenceHeight);
                                if (ctx.Stop.IsCancellationRequested) return;
                            }
                            flow = SessionFor(model, inferenceWidth, inferenceHeight);
                            discardBefore = Qpc.Now;'
                $code=Edit-VideoSource $code 'synthesizer.Render(a.View, b.View, w, h, w, h, target.Target);' 'synthesizer.Render(a.View, b.View, w, h, w, h, target.Target, Options.TextBands, p.T);'
                ++$patched
            } elseif ($entry.Name -eq 'InterpolationSession.cs') {
                $code=Edit-VideoSource $code 'if (Options.Passthrough) RunPassthrough();' 'if (Options.Passthrough && Options.Enhance) RunEnhancedVideo();
            else if (Options.Passthrough) RunPassthrough();'
                ++$patched
            } elseif ($entry.Name -eq 'EngineOptions.cs') {
                $code=Edit-VideoSource $code 'public int Factor' 'public int TextBands { get; init; } = 0;
    public int Factor'
                ++$patched
            } elseif ($entry.Name -eq 'Synthesizer.cs') {
                $code=Edit-VideoSource $code 'ID3D11RenderTargetView target)' 'ID3D11RenderTargetView target, int bands = 0, float t = 0.5f)'
                $code=Edit-VideoSource $code 'SnapFlowSquared = SnapFlowPixels * SnapFlowPixels,' 'SnapFlowSquared = SnapFlowPixels * SnapFlowPixels,
            Pad = new Vector3(bands==2 ? .22f : -1f, bands!=0 ? .80f : 2f, t),'
                ++$patched
            }
            if (!$IncludeSelfTest) {
                switch ($entry.Name) {
                    'FrameAnalyzer.cs' {
                        $code=Edit-VideoSource $code 'unsafe class FrameAnalyzer' 'unsafe partial class FrameAnalyzer'
                        $code=Edit-VideoSource $code 'int tilesX = TilesX, tilesY = TilesY;' 'int tilesX = TilesX, tilesY = TilesY;
        var (first, end) = InterpolatIt.Core.Pipeline.BrowserCadence.ContentRows(tilesY, TextBands);'
                        $code=Edit-VideoSource $code 'if (diff > DuplicateThreshold) changed++;' 'if (ty >= first && ty < end && diff > DuplicateThreshold) changed++;'
                        $code=Edit-VideoSource $code 'if (diff > StrongThreshold) strong++;' 'if (ty >= first && ty < end && diff > StrongThreshold) strong++;'
                        $code=Edit-VideoSource $code 'int tiles = tilesX * tilesY;' 'int tiles = tilesX * (end - first);'
                    }
                    'FrameStore.cs' {
                        $code=Edit-VideoSource $code 'sealed class FrameStore' 'sealed partial class FrameStore'
                    }
                    'EngineStats.cs' {
                        $code=Edit-VideoSource $code 'sealed class EngineStats' 'sealed partial class EngineStats'
                    }
                    'Presenter.cs' {
                        $code=Edit-VideoSource $code 'ctx.Stats.Presented.Mark(now);' 'ctx.Stats.Submit(now, frame.Kind, ctx.Overlay.IsCloaked);'
                        $code=Edit-VideoSource $code 'double idle = Math.Max(6 * ctx.SourcePeriod, 0.5);' 'double idle = ctx.Stats.OnlyTextMoving ? 0.10 : Math.Max(6 * ctx.SourcePeriod, 0.5);'
                    }
                    'InterpolationSession.Interpolate.cs' {
                        $code=Edit-VideoSource $code 'new FrameAnalyzer(ctx.Gpu);' 'new FrameAnalyzer(ctx.Gpu) { TextBands = Options.TextBands };'
                        $code=Edit-VideoSource $code 'estimator.Reset();' 'estimator.Reset();
                            lastAcceptedTime = 0;
                            stats.OnlyTextMoving = false;'
                        $start=$code.IndexOf('if (fs.HasPrevious && fs.ChangedTiles == 0)')
                        $end=$code.IndexOf('SourceStamp stamp = estimator.Accept(time);')
                        if ($start -lt 0 -or $end -le $start) { throw 'Cadence source mismatch' }
                        $code=$code.Substring(0,$start)+'double time = frame.Time;
                        var decision = BrowserCadence.Classify(fs, estimator.Classify(time),
                            time - lastAcceptedTime, ctx.SourcePeriod, changes);
                        if (decision != BrowserCadence.Result.Accept)
                        {
                            switch (decision)
                            {
                                case BrowserCadence.Result.Duplicate: stats.CountDuplicate(); break;
                                case BrowserCadence.Result.TextOnly: stats.CountTextOnly(); break;
                                case BrowserCadence.Result.OffGrid:
                                    estimator.NoteDropped();
                                    stats.CountOffGrid();
                                    break;
                                default: stats.CountMinor(); break;
                            }
                            analyzer.KeepReference();
                            store.DiscardLast(stored);
                            continue;
                        }
                        stats.OnlyTextMoving = false;
                        if (fs.HasPrevious && fs.StrongFraction < MinorChange) stats.CountSubtle();
                        if (ctx.Recorder is { } recorder && ctx.Overlay.IsCloaked) recorder.AddFrame(stored.Texture, w, h, time);
                        '+$code.Substring($end)
                        $code=Edit-VideoSource $code 'lastAcceptedTime = time;' ''
                        $code=Edit-VideoSource $code 'bool cut = fs.HasPrevious' 'lastAcceptedTime = time;
                        bool cut = fs.HasPrevious'
                    }
                }
            }
            if ($SurfaceTrial) {
                switch ($entry.Name) {
                    'OverlayWindow.cs' {
                        $code=Edit-VideoSource $code 'sealed class OverlayWindow' 'sealed partial class OverlayWindow'
                        $code=Edit-VideoSource $code 'OverlayWindow(nint owner, RECT bounds)' 'OverlayWindow(nint owner, RECT bounds, bool liveTop)'
                        $code=Edit-VideoSource $code 'Owner = owner;' 'Owner = owner;
        _liveTop = liveTop;'
                        $code=Edit-VideoSource $code 'Handle = _window.Handle;' 'Handle = _window.Handle;
            UpdateLiveRegion(Handle);'
                        $code=Edit-VideoSource $code 'case User32.WM_MOUSEACTIVATE:' 'case User32.WM_SIZE: UpdateLiveRegion(hwnd); break;
            case User32.WM_MOUSEACTIVATE:'
                        $code=Edit-VideoSource $code 'if (_cloaked == cloaked) return;
        _cloaked = cloaked;
        Dwm.SetCloak(Handle, cloaked);' 'ApplyCloak(cloaked);'
                    }
                    'InterpolationSession.cs' {
                        $code=Edit-VideoSource $code 'new OverlayWindow(hwnd, target.Bounds)' 'new OverlayWindow(hwnd, target.Bounds, options.TextBands == 2)'
                        $code=Edit-VideoSource $code '_recorder?.Stop();' '_ctx.Overlay.Withdraw();
        _recorder?.Stop();'
                    }
                    'WgcCapture.cs' {
                        # A resize notification can describe more pixels than the old texture holds.
                        $code=Edit-VideoSource $code 'var size = frame.ContentSize;' 'var size = frame.ContentSize;
        if (size.Width <= 0 || size.Height <= 0) { frame.Dispose(); return false; }'
                        $code=Edit-VideoSource $code '_poolSize = size;' 'frame.Dispose();
            _poolSize = size;'
                        $code=Edit-VideoSource $code '_pool.Recreate(_winrtDevice, DirectXPixelFormat.B8G8R8A8UIntNormalized, PoolBuffers, size);' '_pool.Recreate(_winrtDevice, DirectXPixelFormat.B8G8R8A8UIntNormalized, PoolBuffers, size);
            return false;'
                    }
                    'FrameStore.cs' {
                        # The presenter can still hold a dequeued frame when the source changes size.
                        $code=Edit-VideoSource $code 'foreach (var f in _real) f.Dispose();' 'using var lease = _gpu.UseContext();
        foreach (var f in _real) f.Dispose();'
                    }
                    'Presenter.cs' {
                        $code=Edit-VideoSource $code 'int presentsWhileCloaked = 0, timeouts = 0;' 'var layout = new BrowserTransition();
            int presentsWhileCloaked = 0, timeouts = 0;'
                        $code=Edit-VideoSource $code 'bool coverable = target.Coverable && ctx.Enabled;' 'bool changing = layout.Changing(target.Bounds.Width, target.Bounds.Height, User32.GetStyle(ctx.Tracker.Window), tick);
                bool coverable = !changing && target.Coverable && ctx.Enabled;'
                        $code=Edit-VideoSource $code 'if (!ctx.Overlay.IsCloaked) ctx.Overlay.SetCloaked(true);' 'if (!ctx.Overlay.IsCloaked) ctx.Overlay.SetCloaked(true);
                    else if (!Dwm.IsCloaked(ctx.Overlay.Handle)) Dwm.SetCloak(ctx.Overlay.Handle, true);'
                        $code=Edit-VideoSource $code 'bounds = target.Bounds;' 'if (resized) ctx.Overlay.SetCloaked(true);
                    bounds = target.Bounds;'
                        $code=Edit-VideoSource $code 'ctx.Overlay.SetCloaked(false);' 'if (ctx.Stop.IsCancellationRequested) break;
                    if (!ctx.Overlay.Placed(bounds, tick))
                    {
                        presentsWhileCloaked = 0;
                        ctx.Queue.Clear();
                        continue;
                    }
                    ctx.Overlay.SetCloaked(false);'
                        $code=Edit-VideoSource $code 'ctx.Gpu.Context.CopyResource(chain.BackBuffer, frame.Frame.Texture);' 'if (frame.Frame.Texture.NativePointer == 0 ||
                            ctx.ContentWidth != chain.Width || ctx.ContentHeight != chain.Height)
                        {
                            ctx.Overlay.SetCloaked(true);
                            presentsWhileCloaked = 0;
                            continue;
                        }
                        ctx.Gpu.Context.CopyResource(chain.BackBuffer, frame.Frame.Texture);'
                        $code=Edit-VideoSource $code 'chain.Present(ctx.SyncInterval);' 'var result = chain.Present(ctx.SyncInterval);
                        if (result.Code != 0)
                        {
                            ctx.Overlay.SetCloaked(true);
                            presentsWhileCloaked = 0;
                            result.CheckError();
                            continue;
                        }'
                        $code=Edit-VideoSource $code 'ctx.Stats.OnlyTextMoving ? 0.10 : Math.Max(6 * ctx.SourcePeriod, 0.5)' 'BrowserTransition.IdleLimit(ctx.Stats.OnlyTextMoving, ctx.SourcePeriod)'
                    }
                }
            }
            $trees.Add([CSharpSyntaxTree]::ParseText($code,$null,$entry.Name))
        }
    }
} finally { $zip.Dispose() }
if ($patched -ne 5 -or $resources.Count -ne 5 -or $trees.Count -ne 35+$units.Count) { throw 'Source layout mismatch' }
foreach ($file in [Directory]::GetFiles($portable,'*.dll') | Sort-Object) {
    $leaf=[Path]::GetFileName($file)
    if ($leaf -notmatch '^(System\.|SharpGen\.|Vortice\.|Microsoft\.(Windows\.|ML\.)|WinRT\.|mscorlib|netstandard|InterpolatIt\.Timing)') { continue }
    try { $null=[Reflection.AssemblyName]::GetAssemblyName($file) } catch { continue }
    $refs.Add([MetadataReference]::CreateFromFile($file))
}
$options=[CSharpCompilationOptions]::new([OutputKind]::DynamicallyLinkedLibrary).
    WithAllowUnsafe($true).WithOptimizationLevel([OptimizationLevel]::Release).
    WithNullableContextOptions([NullableContextOptions]::Enable).WithDeterministic($true).
    WithPlatform([Platform]::X64)
$comp=[CSharpCompilation]::Create('Video.DirectML',$trees,$refs,$options)
$loc=$InteropPath
$null=[Reflection.Assembly]::LoadFrom("$loc\Microsoft.Interop.SourceGeneration.dll")
$asm=[Reflection.Assembly]::LoadFrom("$loc\Microsoft.Interop.LibraryImportGenerator.dll")
$generator=[Activator]::CreateInstance($asm.GetType("Microsoft.Interop.LibraryImportGenerator",$true))
$driver=[CSharpGeneratorDriver]::Create([IIncrementalGenerator[]]@($generator))
$generated=$null
$problems=[System.Collections.Immutable.ImmutableArray[Diagnostic]]::Empty
$null=$driver.RunGeneratorsAndUpdateCompilation($comp,[ref]$generated,[ref]$problems,[Threading.CancellationToken]::None)
$problems | ForEach-Object { $_.ToString() }
$out=[MemoryStream]::new()
try {
    $result=$generated.Emit($out,$null,$null,$null,$resources)
    if (!$result.Success) {
        $result.Diagnostics | Where-Object Severity -eq Error | Select-Object -First 12 | ForEach-Object { $_.ToString() }
        throw 'Video build failed'
    }
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($out.ToArray()))
    $file=Join-Path $dest ('Video.DirectML.'+$hash.Substring(0,12)+'.dll')
    if (![File]::Exists($file)) { [File]::WriteAllBytes($file,$out.ToArray()) }
    if ((Get-FileHash -LiteralPath $file).Hash -ne $hash) { throw 'Output conflict' }
    [Console]::WriteLine("Video.DirectML SHA256 $hash")
    if (!$IncludeSelfTest) {
        [void][Reflection.Assembly]::LoadFrom((Join-Path $portable 'InterpolatIt.Timing.dll'))
        [void][Reflection.Assembly]::LoadFrom($file)
        [InterpolatIt.Core.Pipeline.InterpolationSession]::VerifyBrowserCadence()
        [Console]::WriteLine('Verified browser cadence, text-only rejection and submitted frame counts.')
    }
    if ($SurfaceTrial) {
        [InterpolatIt.Core.Presentation.VerifySurface]::Run()
        [Console]::WriteLine('Verified browser layout changes, idle limits and live top band.')
        $trial=Join-Path $projectRoot '.local\pack\video-check'
        [void][Directory]::CreateDirectory($trial)
        [File]::Copy($file,(Join-Path $trial ([Path]::GetFileName($file))),$false)
    }
} finally { $out.Dispose() }
