# Headless host for a DirectML-only build of the MIT Interpolate-it 1.1.1 engine.
# The Python controller verifies the complete portable tree before invoking this script.
[CmdletBinding()]
param(
    [switch]$Probe,
    [switch]$ProbeInference,
    [switch]$ProbeEnhance,
    [switch]$ProbeBands,
    [switch]$CheckPairs,
    [switch]$CompactFlow,
    [switch]$Examples,
    [switch]$EnhanceOnly,
    [ValidateSet('none','bottom','both')][string]$Protection='none',
    [long]$WindowId,
    [int]$OwnerId,
    [ValidateSet(2,3,4)][int]$Factor=2,
    [ValidateSet('rife-v4.6','rife-v4.25')][string]$Model='rife-v4.6',
    [switch]$Enhance
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$portableClient = Test-Path -LiteralPath (Join-Path $projectRoot 'portable.json') -PathType Leaf
if ($portableClient) { $projectRoot = Split-Path -Parent $projectRoot }
$session = $null
function Write-VideoStatus([hashtable]$Data) {
    [Console]::WriteLine((ConvertTo-Json -Compress -InputObject $Data))
    [Console]::Out.Flush()
}
try {
    $dir = Join-Path $projectRoot '.local\video-rife-111\portable\{app}'
    $env:PATH = $dir+';'+[System.Environment]::SystemDirectory+';'+$env:SystemRoot
    [System.Environment]::CurrentDirectory = $dir
    [System.Globalization.CultureInfo]::CurrentCulture = [System.Globalization.CultureInfo]::InvariantCulture
    [System.Globalization.CultureInfo]::DefaultThreadCurrentCulture = [System.Globalization.CultureInfo]::InvariantCulture
    [AppContext]::SetSwitch('CSWINRT_USE_WINDOWS_UI_XAML_PROJECTIONS',$false)
    foreach ($component in @('WinRT.Runtime','Microsoft.Windows.SDK.NET','InterpolatIt.Timing',
        'SharpGen.Runtime','SharpGen.Runtime.COM','Vortice.Mathematics','Vortice.DirectX',
        'Vortice.DXGI','Vortice.Direct3D11','Vortice.D3DCompiler','Microsoft.ML.OnnxRuntime',
        'Microsoft.Windows.AI.MachineLearning.Projection')) {
        [void][Reflection.Assembly]::LoadFrom((Join-Path $dir ($component+'.dll')))
    }
    $sha='33E73E6A26728230CDB25492B48ADD354649155E6303B0A743B5EF9677ABBCBC'
    if ($CheckPairs) {
        if ($WindowId -or $OwnerId) { throw 'No live window allowed in diagnostics.' }
        $sha='3730CCBA2BDD0C3B7C3B554FC26BF2056E074876CA116F566E162C08E361E7D7'
    }
    $library = if ($portableClient -and !$CheckPairs) { 'app\video' } else { '.local\video-rife-111\directml' }
    $binary = Join-Path $projectRoot ($library+'\Video.DirectML.'+$sha.Substring(0,12)+'.dll')
    if ((Get-FileHash -LiteralPath $binary).Hash -ne $sha) { throw 'Unverified DirectML component.' }
    [void][Reflection.Assembly]::LoadFrom($binary)
    [void][InterpolatIt.Core.Native.User32]::SetProcessDpiAwarenessContext([intptr](-4))
    $options = [InterpolatIt.Core.Pipeline.EngineOptions]::new()
    $options.Factor = $Factor
    $options.ModelId = $Model
    $options.ModelsDirectory = Join-Path $dir 'models'
    $options.Enhance = [bool]$Enhance
    $options.TextBands = @{none=0;bottom=1;both=2}[$Protection]
    $options.Passthrough = [bool]$EnhanceOnly
    if ($EnhanceOnly -and (!$Enhance -or $options.TextBands)) { throw 'Invalid enhancement-only settings.' }
    $options.BackendId = 'dml'
    $options.RecordSound = $false
    $options.RaiseGpuPriority = $false
    if ($CheckPairs) {
        [InterpolatIt.Core.Pipeline.VideoSelfTest]::Test($options.ModelsDirectory,$Model,[Console]::OpenStandardInput(),[bool]$Enhance,[bool]$Examples,[bool]$CompactFlow)
        exit 0
    }
    if ($ProbeBands) {
        $tested=[InterpolatIt.Core.Pipeline.InterpolationSession]::VerifyVideoBands()
        Write-VideoStatus @{type='bands';tested=$tested}
        exit 0
    }
    if ($ProbeEnhance) {
        $device=[InterpolatIt.Core.Gpu.GpuDevice]::Create()
        $unit=$null
        try {
            $problem=$null
            $unit=[InterpolatIt.Core.Gpu.VideoEnhancer]::TryCreate($device,[ref]$problem)
            if (!$unit) { throw $problem }
            foreach ($width in @(2560,2560,1280,1920,2560)) {
                $height=[int]($width*9/16)
                $unit.Configure($width,$height,$width,$height)
                $check=$unit.Check()
                Write-VideoStatus @{type='enhance';width=$width;height=$height;engaged=$check.Engaged;
                    changed=[Math]::Round($check.ChangedShare,5);ms=[Math]::Round($check.Milliseconds,3)}
            }
        } finally {
            if ($unit) {$unit.Dispose()}
            $device.Dispose()
        }
        exit 0
    }
    if ($ProbeInference) {
        $reg=[InterpolatIt.Core.Inference.ModelRegistry]::Load($options.ModelsDirectory)
        $b=([InterpolatIt.Core.Inference.EpCatalog]::GetBackends() | Where-Object Id -eq 'dml' | Select-Object -First 1)
        $m=$reg.Find($options.ModelId,$b.Precision)
        $f=[InterpolatIt.Core.Inference.FlowSession]::Create($b,$m,640,384,[InterpolatIt.Core.Inference.FlowSessionOptions]::new())
        try {
            $bytes=[byte[]]::new([int]$f.ImageBytes)
            [Runtime.InteropServices.Marshal]::Copy($bytes,0,$f.NewFrameInput,$bytes.Length)
            $f.SubmitFrame()
            [Runtime.InteropServices.Marshal]::Copy($bytes,0,$f.NewFrameInput,$bytes.Length)
            $f.SubmitFrame()
            $f.Run(0.5)
            Write-VideoStatus @{type='inference';backend=$b.Id;gpu=$b.DeviceName;model=$m.Id;submitted=$f.FramesSubmitted}
        } finally { $f.Dispose() }
        exit 0
    }
    if ($Probe) {
        Write-VideoStatus @{type='ready';core=[InterpolatIt.Core.Pipeline.InterpolationSession].Assembly.GetName().Name;model=$options.ModelId}
        exit 0
    }
    if ($WindowId -le 0 -or $OwnerId -le 0) { throw 'Missing browser handle.' }
    $hwnd = [intptr]$WindowId
    $actual = [uint32]0
    [void][InterpolatIt.Core.Native.User32]::GetWindowThreadProcessId($hwnd,[ref]$actual)
    if ($actual -ne $OwnerId -or [InterpolatIt.Core.Native.User32]::GetForegroundWindow() -ne $hwnd) {
        throw 'The browser lost focus before initialization.'
    }
    $processName = [System.Diagnostics.Process]::GetProcessById($OwnerId).ProcessName
    if ($processName -notin @('chrome','msedge','firefox','brave')) { throw 'Unexpected application.' }
    $options.TargetWindow = $hwnd
    $control = [IO.StreamReader]::new([Console]::OpenStandardInput())
    $inputStop = $control.ReadLineAsync()
    if ($inputStop.IsCompleted) { exit 0 }
    $session = [InterpolatIt.Core.Pipeline.InterpolationSession]::Start($options)
    $stats = $session.Stats
    $uptime = [Diagnostics.Stopwatch]::StartNew()
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($session.IsRunning -and !$inputStop.IsCompleted -and [InterpolatIt.Core.Native.User32]::GetForegroundWindow() -eq $hwnd) {
        if ($timer.ElapsedMilliseconds -ge 360) {
            $timer.Restart()
            Write-VideoStatus @{
                type='rates'; state=$stats.State.ToString(); width=$stats.Width; height=$stats.Height
                elapsedMs=$uptime.ElapsedMilliseconds; inserted=$stats.Inserted
                minor=$stats.MinorDropped; offGrid=$stats.OffGridDropped; stale=$stats.StaleDropped
                textOnly=$stats.TextOnly; subtle=$stats.Subtle; reanchors=$stats.Reanchors
                lockFailures=$stats.LockFailures; repairs=$stats.OverlayRepairs
                source=[Math]::Round($stats.SourceFps,2); fps=[Math]::Round($stats.ActualFps,2)
                target=[Math]::Round($stats.TargetFps,2); generated=$stats.Generated.Total
                shown=$stats.Presented.Total; accepted=$stats.Accepted.Total; arrived=$stats.Arrived.Total
                delay=[Math]::Round($stats.DelayMs,2); inference=[Math]::Round($stats.InferenceMs,2)
                model=$stats.Model; locked=$stats.CadenceLocked; missed=$stats.Misses; late=$stats.LatePresents
                enhanceOnly=[bool]$EnhanceOnly; enhanceMs=[Math]::Round($stats.EnhanceMs,2); protection=$Protection
                analyzedWidth=$stats.InferenceWidth; analyzedHeight=$stats.InferenceHeight
                cuts=$stats.SceneCuts; skipped=$stats.Duplicates; enhancing=$stats.Enhancing
                vsrUnavailable=($null -ne $stats.EnhanceProblem)
            }
        }
        [void]$inputStop.Wait(25)
    }
    if ($stats.State.ToString() -eq 'Failed') {
        if ($stats.EnhanceProblem) { Write-VideoStatus @{type='error';vsrUnavailable=$true;message=$stats.EnhanceProblem}; exit 1 }
        throw $session.StopReason
    }
} catch {
    $reason = $_.Exception
    while ($null -ne $reason.InnerException) { $reason = $reason.InnerException }
    Write-VideoStatus @{type='error';message=$reason.Message;where=$_.InvocationInfo.ScriptLineNumber}
    exit 1
} finally {
    if ($null -ne $session) { $session.Dispose() }
}
