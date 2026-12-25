# 许可、依赖与致谢

FrameKite（帧鸢）由独立开发者 Chengeeker 维护。Copyright © 2026 Chengeeker and FrameKite contributors.

本项目自行编写的代码采用 [GNU General Public License version 3 only](../LICENSE)，标识为 `GPL-3.0-only`。项目按该许可提供，不作适销性或特定用途适用性保证。上游材料保留原作者的版权和许可。下列说明记录了各项目与本仓库的关系，不能替代原始条款。

## 思路来源

- [Lossless Scaling（小黄鸭）](https://store.steampowered.com/app/993090/Lossless_Scaling/) 启发了把缩放和补帧分别选择、组合使用的交互设计。FrameKite 的 Qt 面板、网站规则和自建测试图由本项目实现。调用 LSFG 时使用用户已经安装的 Lossless Scaling，仓库不包含 LSFG、LS1 模型、商业软件本体或其界面素材。
- 智能稳帧的缓冲实验参考了极客湾在[手机游戏表现横评约 19 分 36 秒处的讲解](https://commons.wikimedia.org/wiki/TimedText:手機遊戲表現大橫評：廠商作弊太瘋狂！.webm.zh-cn.srt)。本项目基于实测帧间隔调整等待时间，没有使用荣耀的原厂实现。
- 帧率统计口径参考 [PresentMon 的 DXGI 事件处理](https://github.com/GameTechDev/PresentMon/blob/main/PresentData/PresentMonTraceConsumer.cpp) 与 [CapFrameX 的指标说明](https://www.capframex.com/blog/post/Explanation%2520of%2520different%2520performance%2520metrics)。游戏、捕获和输出提交对应不同测量点，数值不能直接等同于面板实际扫描出的帧率。

## 源码适配及接口参考

| 上游项目 | 在 FrameKite 中的用途 | 版权与声明 |
| --- | --- | --- |
| [Interpolate-it 1.1.1](https://github.com/Erik84/Interpolate-it/tree/v1.1.1) | `scripts/build_video.ps1` 从用户提供的源码包读取视频核心并改造 DirectML 启动、时序和合成流程。`native/video/` 增加字幕与弹幕保护、运动分析分辨率调整和自测。仓库包含适配代码和若干补丁上下文，不含上游完整源码包、模型或编译产物 | Erik Robberts © 2026，[MIT 原文](licenses/Interpolate-it-MIT.txt) |
| [openls](https://github.com/Jossec101/openls) | 参考其与已安装 Lossless Scaling 互操作的做法。[`lossless_core.py`](../framekite/engines/lossless_core.py) 使用 Python 在独立进程中适配指定构建，非官方 SDK | jossec101 © 2026，[MIT 原文](licenses/openls-MIT.txt) |
| [NVIDIA NVAPI](https://github.com/NVIDIA/nvapi) | [`driver_drs.py`](../framekite/game/driver_drs.py) 的接口编号、结构和调用约定参考 `nvapi.h` 与 `nvapi_interface.h`。运行时从系统读取已安装的驱动接口 | NVIDIA Corporation & Affiliates © 2019–2026，[头文件 MIT 声明](licenses/NVAPI-headers-MIT.txt) |
| [NVIDIA Profile Inspector](https://github.com/Orbmu2k/nvidiaProfileInspector) | 平滑动作的设置项和扩展接口签名参考该项目的设置定义与 DRS 包装代码 | Orbmu2k © 2016，[MIT 原文](licenses/nvidiaProfileInspector-MIT.txt) |
| [Intel PresentMon](https://github.com/GameTechDev/PresentMon) | [`game_present.py`](../framekite/diagnostics/game_present.py) 参考了 DXGI 事件语义，自行实现内存采样。未打包或启动 PresentMon | Intel Corporation © 2017–2024，[MIT 原文](licenses/PresentMon-MIT.txt) |

[许可原文](licenses/) 保留相关项目的版权及许可通知。接口或方法参考与直接修改上游代码的情况分别列在上表。构建或分发修改后的组件时，请保留适用的上游声明。

## Windows 便携版随附内容

每个便携版本的 [GitHub Release](https://github.com/Chengeeker/FrameKite/releases) 同时提供 `FrameKite-Windows-x64.zip` 与 `FrameKite-Sources.zip`。后者包含对应提交的项目源码、构建脚本以及以下三个上游源码归档，下载源码不另收费。校验值见同页的 `SHA256SUMS.txt`。

- 随附 [CPython 3.14.10 Windows x64 嵌入包](https://www.python.org/ftp/python/3.14.10/)，许可见 `app/runtime/LICENSE.txt` 和 [Python 许可页](https://docs.python.org/3.14/license.html)。使用未修改的解释器，程序仅在自身目录加载所需模块。
- 界面使用 [Qt Base](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/) 和 [Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) 6.12.1，包括 PySide6 Essentials、Shiboken6 及所需平台和图片插件。版权归 The Qt Company Ltd. 及各贡献者。采用 LGPLv3 许可的库以独立动态库提供，可在 `app/qt` 下替换为接口兼容的修改版。用户可为调试这些库的修改而进行逆向工程。库的许可证及适用的上游第三方通知随包放在 `docs/licenses` 下。对应原始源码为 `upstream/qtbase-everywhere-src-6.12.1.tar.xz` 和 `upstream/pyside-setup-everywhere-src-6.12.1.tar.xz`，另见 [Qt for Python 的第三方声明](https://doc.qt.io/qtforpython-6/licenses.html)。
- `app/video` 含基于 Interpolate-it 1.1.1 的 DirectML 适配库与原 MIT 许可。原始源码在 `upstream/source-1.1.1.zip`，适配和修改见 `native/video` 与 `scripts/build_video.ps1`。便携包不包含 Interpolate-it 安装器和模型。Windows 运行库随官方 Python 与 Qt 包提供，保留原有条款。
- `FrameKite.exe` 使用本项目的原生启动器，代码与图标生成步骤见 `native/launcher` 和 `scripts/portable`。从源码可选生成的本机入口使用 [pip](https://github.com/pypa/pip) 附带的 distlib，该入口不在便携包内。

## 按需从第三方获取的组件

以下外部软件、模型和专用运行环境保留各自的许可。选择「下载」时，程序从上游读取指定版本的原包，也支持用户自行提供相同文件。请在使用前阅读相应条款。

| 组件 | 关系与相关条款 |
| --- | --- |
| [Magpie Experimental 0.7.1](https://github.com/SAOG0721/Magpie/tree/v0.7.1-experimental) | 以独立程序运行，负责单独缩放。实验版由 [Magpie 上游](https://github.com/Blinue/Magpie)派生，沿用 [GPLv3](https://github.com/SAOG0721/Magpie/blob/v0.7.1-experimental/LICENSE)。其着色器和随包的 DLSS、FSR、XeSS 运行库另有作者及厂商声明，请保留原包所附文件。仓库只包含本项目的控制器和小体积配置，不包含该实验版的二进制文件、源码或修改补丁。 |
| [MFG Super Motion 1.1.5](https://github.com/NODIX-TECH/MFG-SUPER-MOTION/tree/1.1.5) | 外置 DLSS-G 与部分缩放功能调用独立进程，通过参数、控制命令和运行状态通信。该版本的作者 NODIX-TECH 指定了 [PolyForm Strict 1.0.0](https://github.com/NODIX-TECH/MFG-SUPER-MOTION/blob/1.1.5/LICENSE)。请先阅读[完整条款](https://polyformproject.org/licenses/strict/1.0.0/)，特别是非商业用途等限制。仓库仅含本项目的控制器和文件校验摘要，不包含引擎、其源码或修改补丁。 |
| [NVIDIA DLSS](https://github.com/NVIDIA/DLSS/tree/v310.9.16)、[Smooth Motion](https://www.nvidia.com/en-us/geforce/news/gfecnt/20251/nvidia-app-update-dlss-overrides-and-more/) 和 RTX Video | 依赖用户取得的 NVIDIA 运行库、显卡及驱动。请遵守相应 SDK、运行库和驱动条款。NVAPI 头文件的 MIT 声明不覆盖这些二进制文件。 |
| [Lossless Scaling](https://store.steampowered.com/app/993090/Lossless_Scaling/) | 商业软件。LSFG 是其专有模型。选用该方案时，独立子进程会加载本机正版安装目录内的 `Lossless.dll`。openls 的 MIT 许可不覆盖 Lossless Scaling。 |
| [InnoUnp](https://www.rathlev-home.de/tools/prog-e.html) | 准备视频组件时，使用作者提供的独立工具在临时目录解包指定的 Interpolate-it 安装文件。该工具不在帧鸢便携包中。 |
| [FFmpeg](https://ffmpeg.org/legal.html) | 回放与解码调用用户安装的 ffmpeg 和 ffprobe。不同构建的许可选项可能不同，开发验证用的 [Windows 构建](https://github.com/GyanD/codexffmpeg/releases/tag/9.1) 附有 GPLv3 文本。 |
| [PowerShell](https://github.com/PowerShell/PowerShell)、[.NET](https://github.com/dotnet/runtime)、[Roslyn](https://github.com/dotnet/roslyn) | 视频组件宿主和构建工具。选择准备视频增强时会获取独立的 PowerShell 7.6.11 ZIP。视频推理依赖上游包中的 [ONNX Runtime](https://github.com/microsoft/onnxruntime)、[DirectML](https://github.com/microsoft/DirectML) 等，具体声明以上游文件为准。 |

## 算法及验证资料

- 视频插帧参考 [RIFE](https://github.com/hzwer/ECCV2022-RIFE)。运行时模型来自用户准备的 Interpolate-it 版本。模型权重、实现代码和宿主软件的授权需要分别核对。
- 面板中的算法选项来自相应的外部引擎，名称用于说明选择。可参阅 [Anime4K](https://github.com/bloc97/Anime4K)、[CuNNy](https://github.com/funnyplanter/CuNNy)、[FSRCNNX](https://github.com/igv/FSRCNN-TensorFlow)、[NVIDIA Image Scaling](https://github.com/NVIDIAGameWorks/NVIDIAImageScaling) 及 [AMD FidelityFX FSR 1](https://github.com/GPUOpen-Effects/FidelityFX-FSR)。具体版本和实现以实际选择的引擎为准。
- [PhyriadFG](https://github.com/Swately/PhyriadFG) 只参与独立性能对照。[NumPy](https://numpy.org/doc/stable/license.html) 仅用于部分开发测试。FufuLauncher 可作为用户自己的游戏启动方式；本项目不分发芙芙启动器本体。
- `native/gametools` 与 `FrameKiteGameTools.dll` 改编自 [FufuLauncher.UnlockerIsland](https://github.com/Loyrli/FufuLauncher.UnlockerIsland)（提交 `4955579d4a9e5211b694966e69f0dfd9bba8ed0c`，AGPL-3.0）。按 AGPL-3.0 要求，修改后的源码随本仓库提供，许可证见 `native/gametools/LICENSE-AGPL-3.0.txt`；它引用的 [MinHook](https://github.com/TsudaKageyu/minhook) 使用 BSD-2-Clause，许可证见 `native/gametools/MinHook/LICENSE.txt`。帧鸢的修改去掉了原插件的联网检查、远程弹窗、控制台与日志写入，只保留进程内的游戏功能钩子，配置改由控制器在注入前通过只读共享内存传入。
- `native/magpiefx/magpiefx_runtime.cpp` 与 `MagpieFxRuntime.dll` 是帧鸢编写的进程内 MagpieFX v4 空间缩放运行时（`GPL-3.0-only`），直接通过 D3D11 compute shader 执行着色器，无需下载或启动外部 `Magpie.exe`。随附在 `framekite/assets/magpiefx/` 下的着色器文件保留原文件头与上游许可：`Bilinear.hlsl`、`Bicubic.hlsl`、`Lanczos.hlsl`（libretro common-shaders）、`SGSR.hlsl`（Snapdragon Game Super Resolution）、`CuNNy2/CuNNy-fast-NVL.hlsl`（funnyplanter/CuNNy，GPL-3.0）、`FSRCNNX/FSRCNNX.hlsl`（igv/FSRCNN-TensorFlow）、`NIS/NIS.hlsl` 与 `NIS_Scaler.hlsli` / `Coef_*.dds`（NVIDIA Image Scaling）。
- 这些游戏内工具会修改游戏进程内存，默认关闭且仅在高级功能中启用。它们与官方无关，使用风险由用户自行承担。

游戏、商标与产品名称归各自权利人所有。以上引用仅用于说明兼容性、技术来源及使用条件，不表示官方合作或背书。若需要补充署名或更正来源，请通过 [Issues](https://github.com/Chengeeker/FrameKite/issues) 提供项目链接和涉及文件。
