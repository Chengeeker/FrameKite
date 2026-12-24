# 安装与依赖

[返回首页](../README.md) · [详细操作](GUIDE.md) · [隐私政策](PRIVACY.md) · [第三方声明](THIRD_PARTY_NOTICES.md)

## Windows 便携版

从 [GitHub Releases](https://github.com/Chengeeker/FrameKite/releases) 下载 `FrameKite-Windows-x64.zip`，右键「全部提取」到可写目录，双击 `FrameKite.exe`。保留 `app` 目录，不要放在游戏、Steam、浏览器或系统安装目录里。`FrameKite-Sources.zip` 是对应源码，无需为启动程序下载。启动器未做代码签名，下载时可用 `Get-FileHash -Algorithm SHA256` 与同版本的 `SHA256SUMS.txt` 对照。

在左下角打开「组件与路径」，只准备要用的部分。

| 用途 | 第一次需要做什么 |
| --- | --- |
| 浏览器补帧、字幕保护或 RTX 视频超分 | 选择「视频增强」。从上游下载约 234 MB 的文件，包含独立的 PowerShell 运行环境，无需在系统安装 PowerShell 或 .NET。安装包仅解压，解包工具会在临时目录中运行。 |
| 游戏固定或自适应外置补帧 | 选择 `YuanShen.exe` 并保存路径，阅读上游许可后按需准备「外置 DLSS-G」，约 155 MB。驱动平滑动作 2× 可跳过这项。 |
| 单独放大小窗 | 准备「独立缩放」，约 10 MB。 |
| 本地回放 | 准备「游戏回放」，约 37 MB，仍需支持 NVENC 的显卡。 |
| 小黄鸭 | 选择 Steam 正版安装目录内的 `LosslessScaling.exe` 并保存路径。无需下载其他补帧引擎。 |

点击准备按钮先查看文件、来源与条款。选择「下载」后才会联网获取原包，校验大小与 SHA-256，通过后解压到本程序的 `.local`。下载不便时可点击「复制链接」，把列出的原文件按原名放进同一文件夹，再用「选本地文件夹」导入。已有同名目录时程序会保留内容。遇到损坏或版本冲突，请先正常退出面板，把对应的旧目录移到别处留作备份。部分 RAR 和 7z 格式需要支持它们的 Windows 11 系统解压工具。

**移动或更新**时先停止增强，确认已恢复驱动设置，再退出面板。移动请保留整个文件夹。更新请解压到新目录，保留旧版本备份，再将原目录的 `.local` 复制到尚未使用的新目录。该目录包含个人路径和本地记录，不要把它打包分享。

## 1. 从源码打开面板

使用 Windows 11 64 位、[Python](https://www.python.org/downloads/windows/) 3.14 x64 和 pip。把 [FrameKite 仓库](https://github.com/Chengeeker/FrameKite) 克隆或解压到独立、可写的普通目录。请保留项目目录结构，避免放进游戏、Steam 或浏览器的安装目录。

在项目根目录打开 PowerShell。首次安装以下命令会从 PyPI 获取 [PySide6 Essentials 6.12.1](https://pypi.org/project/PySide6-Essentials/6.12.1/) 和 Shiboken6 的预编译包。

```powershell
python --version
python -I -B -m pip install --only-binary=:all: --no-compile --target ".local\qt" PySide6-Essentials==6.12.1
python -I -B -X utf8 .\FrameKite.pyw
```

以后双击 `FrameKite.cmd` 即可打开同一个面板。如需无命令行的入口，安装好完整 Python 和 pip 后，可用 `python -I -B .\scripts\install_entry.py` 在源码目录生成 `FrameKite.exe`。它调用同目录的 `FrameKite.pyw`，依赖生成时的 Python 路径。升级旧版源码时请重新执行上面的入口生成命令，并将桌面快捷方式指向新的 EXE。移动目录时一并保留 `.local`，配置和回放都在里面。

**面板启动不等于引擎已就绪。** 首次打开时，游戏页可能提示未找到原神、显卡或引擎文件。只要面板打开就能切到视频页、查看方案和自建样张。准备好对应组件后再开始增强。

## 2. 设置本机路径

仅使用浏览器视频并且不用小黄鸭时可跳过。面板内可用「组件与路径 → 选择程序」定位游戏或小黄鸭，保存后重开面板。如需手动编辑，先退出面板，再运行以下命令。已有文件不会被覆盖。

```powershell
if (-not (Test-Path -LiteralPath '.local\paths.ini')) {
    Copy-Item -LiteralPath '.\docs\paths.example.ini' -Destination '.local\paths.ini'
}
notepad.exe '.local\paths.ini'
```

把 `game_dir` 设为包含 `YuanShen.exe` 的目录，把 `lossless_dir` 设为 Steam 下包含 `LosslessScaling.exe` 的目录。不用的项可以删除。用本地绝对路径，不加引号或命令行参数，以 UTF-8 保存。重开面板后生效。这些路径独立于可导入的图形配置。示例中的目录只作说明。

## 3. 按用途准备组件

不必把所有组件装齐。下面的版本与校验值对应实际验证过的组合。请从上游取得自己有权使用的文件，完整保留原包附带的授权文本。不要用来源不明的 DLL，不要跳过程序校验。下载前请查看[第三方声明](THIRD_PARTY_NOTICES.md)。

| 我想用 | 要准备的部分 |
| --- | --- |
| 原神固定 2×，使用显卡驱动 | [NVIDIA 平滑动作](#nvidia-平滑动作) |
| 原神外置固定 2–6×、自适应、基础缩放 | [外置 DLSS-G](#外置-dlss-g) |
| 只放大较小的游戏或视频窗口 | [Magpie](#magpie) |
| LSFG 4、LS1 或小黄鸭的缩放组合 | [Lossless Scaling](#lossless-scaling) |
| 浏览器视频的自动、日常、弹幕、电影等 RIFE 方案或 RTX 视频增强 | [视频组件](#视频组件) |
| 缓存补帧后的游戏回放 | [FFmpeg](#ffmpeg) |

### NVIDIA 平滑动作

当前游戏模式会检查 Windows 11、单张 RTX 50 系显卡、`nvidia-smi.exe` 和国服游戏路径。驱动需支持对应游戏配置。在原神完全退出时，关闭画面缩放、选固定 2× 和 NVIDIA Smooth Motion，再由面板启动。原神已在运行时请先停止并退出，或用支持连接现有窗口的外置模式。

这个模式不需要 MFG Super Motion。程序会临时调整原神的平滑动作选项。停止后会尝试恢复原值，驱动效果可能持续到游戏退出。遇到异常请先查看[驱动恢复步骤](GUIDE.md#选择帧生成后端)。

### 外置 DLSS-G

1. 先阅读 [MFG Super Motion 1.1.5 的限制](https://github.com/NODIX-TECH/MFG-SUPER-MOTION/blob/1.1.5/LICENSE)。符合条款时，从[上游发行页](https://github.com/NODIX-TECH/MFG-SUPER-MOTION/releases/tag/1.1.5)取得便携包。完整解压到 `.local\portable`，确认存在 `.local\portable\Engine\nvngx.dll`。
2. 按 [NVIDIA DLSS v310.9.16](https://github.com/NVIDIA/DLSS/releases/tag/v310.9.16) 的使用条件取得该版本的 [Windows x64 运行库](https://github.com/NVIDIA/DLSS/blob/v310.9.16/lib/Windows_x86_64/rel/nvngx_dlssg.dll)。将校验通过的文件放到 `.local\portable\Engine\libraries\nvngx_dlssg.dll`。保留 `Engine` 根目录内的所有原包文件，尤其不要覆盖另一个同名 DLL。全程不需要往游戏目录复制文件。
3. 在项目根目录运行 `python -I -B -X utf8 .\framekite\game\genshin_mfg.py --check`。检查包括显卡、游戏路径、引擎文件和已有驱动配置，不会打开原神。引擎目录中的增删或版本变化都会影响 [校验清单](../framekite/assets/engine-sha256.json)。
4. 用窗口或无边框启动游戏，确认没有另一套补帧运行。面板中选「外置 DLSS-G → 连接已运行的原神」。快速体验建议从 2× 或 3× 开始。`Ctrl + Alt + F10` 停止。

### Magpie

从 [Magpie Experimental v0.7.1](https://github.com/SAOG0721/Magpie/releases/tag/v0.7.1-experimental) 获取 x64 便携 ZIP，保留原文件 `.local\magpie-0.7.1-experimental\Magpie-Experimental-x64.zip`。将同一个 ZIP 解压到同级 `portable`，即把压缩包内的 `Magpie-Experimental-x64` 目录内容放到 `.local\magpie-0.7.1-experimental\portable`，应当能看到 `.local\magpie-0.7.1-experimental\portable\Magpie.exe`。启动前会对照原压缩包逐个检查文件，解压后约需 809 MiB。

先从托盘正常退出其他 Magpie 实例。把源窗口缩小并关闭面板补帧，再选择单独缩放算法：CuNNy、FSRCNNX、NIS 为空间缩放；DLSS SR、FSR 4、FSR 3、FSR 2、XeSS SR 为实验性时序重建，直接从已捕获的画面估算运动，不读取游戏的原生深度和相机抖动，快速镜头可能有拖影，显卡或后端不支持时会启动失败。不要把个人 Magpie 配置目录作为便携目录，面板需要写入独立的临时配置。

### Lossless Scaling

需通过 [Steam](https://store.steampowered.com/app/993090/Lossless_Scaling/) 自行安装正版软件。当前适配 3.3.0.0、Steam 构建 `27515791`，会核对 Steam 清单和本机文件版本。更新后校验不符时请改用其他可用方案。FrameKite 不下载或提取 LSFG 模型。

先从托盘正常退出小黄鸭。游戏需要先启动再连接。视频仅用 LSFG 补帧时会等待全屏播放，若需放大则使用小于屏幕的独立播放窗口。部分组合不支持文字保护，界面会标出条件。

### 视频组件

RIFE 和 RTX 视频增强需要专门的 DirectML 视频组件。便携版已附带编译好的适配器，在客户端准备视频增强即可。以下步骤只供源码开发使用。

1. 准备 [PowerShell 7.6](https://github.com/PowerShell/PowerShell/releases)、.NET 10 环境及构建所用的 .NET 8 引用包。当前脚本使用 `C:\Program Files\PowerShell\7\pwsh.exe` 和 `C:\Program Files\dotnet\packs\Microsoft.NETCore.App.Ref\8.0.30\analyzers\dotnet\cs` 中的互操作生成器。不同版本可能产生不同哈希。
2. 从 [Interpolate-it v1.1.1](https://github.com/Erik84/Interpolate-it/releases/tag/v1.1.1) 获取该版本源码 ZIP 和安装包。源码 ZIP 保持原样，保存为 `.local\video-rife-111\source-1.1.1.zip`。
3. 用支持该包格式的 [InnoUnp](https://github.com/jrathlev/InnoUnpacker-Windows-GUI) 将已核验安装包的应用内容解包到 `.local\video-rife-111\portable\{app}`。`{app}` 是包含大括号的实际目录名。该目录下应直接包含 `InterpolatIt.Timing.dll`、`models` 和 `licenses`。保持原目录树，不要把安装包、源 ZIP 或工具放进 `{app}`。
4. 构建入口为 `pwsh -NoProfile -File .\scripts\build_video.ps1 -VideoOnly`。脚本从固定版本的源码和本地程序集生成 `.local\video-rife-111\directml\Video.DirectML.33E73E6A2672.dll` 并保留上游 MIT 许可。`-IncludeSelfTest` 只用于开发自测。主程序同时检查视频库哈希和 `{app}` 文件树，版本不匹配时不会加载。
5. 用单独的 Chrome 或 Edge 窗口播放普通视频。在「视频增强」中选择「按网站自动」和「常规」，点击「开始增强」，随后在 15 秒内切回播放窗口。不要用受保护、含隐私或无法授权捕获的内容测试。

### FFmpeg

仅在需要游戏回放时准备。[Windows Essentials 9.1](https://github.com/GyanD/codexffmpeg/releases/tag/9.1) 解压后，`ffmpeg.exe` 和 `ffprobe.exe` 应位于 `.local\ffmpeg-9.1-essentials_build\bin`。回放采集依赖可用的窗口捕获和 NVIDIA NVENC。默认关闭，使用时见[本地诊断](GUIDE.md#本地诊断)。

## 4. 版本核验

可用 PowerShell 的 `Get-FileHash -Algorithm SHA256 -LiteralPath` 加实际文件名检查下载结果。遇到版本差异时先核对来源和目录结构。

| 文件 | 已验证的 SHA-256 |
| --- | --- |
| MFG Super Motion 1.1.5 便携 RAR | `83fe51442835bb940b8d603c60cbd3117b50bce0d362fb1da28f1a6f8e7542be` |
| NVIDIA DLSS-G v310.9.16 x64 运行库 | `8d59d49b36410dd6b62fef2503a5871d347415bd85d943fa0848563a95dd50c7` |
| Magpie Experimental 0.7.1 x64 ZIP | `a043ab5af2629f0f87e7dcf69492789b2af63a4f4881b70f1ea5ad634e6a306c` |
| Interpolate-it v1.1.1 源码 ZIP | `b592229481b421ee006deb80ddfeaa69d6dd8657598cc2f102da0819e7e646c6` |
| Interpolate-it v1.1.1 安装包 | `182c99fafb433a28350a65a43c01ad168e43348a6fbcf9214aa33bd332704755` |
| InnoUnp 2.72 工具 ZIP | `d987918fa192bd05c775492be3f49b73cba526d74102c6bf7d81839c6ca445fa` |
| 上述视频组件的生产构建 | `33e73e6a26728230cdb25492b48add354649155e6303b0a743b5ef9677abbcbc` |
| FFmpeg 9.1 Essentials 7z | `835b9a733445ba7a56a37a26cf7bde84e2f3ce7da2a8ec984276bb2abb1b922c` |

## 构建便携版

对应版本的 `FrameKite-Sources.zip` 中，`FrameKite` 是项目目录，`upstream` 存放对应的 Qt Base、Qt for Python 与 Interpolate-it 源码。Windows x64 构建步骤见 [GitHub Actions 工作流](https://github.com/Chengeeker/FrameKite/blob/main/.github/workflows/portable.yml) 和 [打包脚本](../scripts/portable/)。在自己的 GitHub 仓库中可以手动运行 **Windows portable** 工作流生成测试包。构建使用带 C++ 工具链的 Windows 运行器和 Python 3.14，核验上游输入后编译启动器和视频适配器。构建完成会对移动过的解压目录运行 `FrameKite.exe --self-test`。

## 开发验证

装好 Qt 后，在项目根目录运行以下离线检查。单元测试位于 [tests/unit](../tests/unit/)，手动检查和分析工具位于 [tests/checks](../tests/checks/)。界面回归使用临时配置和离屏窗口，不会打开原神。

```powershell
python -B -X utf8 -m unittest discover
$env:QT_QPA_PLATFORM = "offscreen"
python -B -X utf8 -m tests.checks.check_panel
python -B -X utf8 -m tests.checks.check_video_panel
```

可选的高帧率运动复查依赖 `.local\guard-probe\motion_sensor.dll`。构建入口为 `.\scripts\build_motion_sensor.cmd`，需要 VS 2022 Build Tools 和 Windows SDK。缺失或校验不通过时仍使用引擎画面保护。`.\scripts\build_dxgi_pattern.cmd` 只用于开发测试图案。

其他 `tests/checks/check_*.py` 可能需要专用组件、独立浏览器、显卡或前台窗口，部分会生成报告与画面记录。先阅读对应脚本和[使用指南](GUIDE.md#命令行与检查)。
