# FrameKite · 帧鸢

**Windows 实时画面增强工具。** 给游戏补帧，放大低分辨率窗口，或者让浏览器里的视频播放得更流畅。补帧和缩放可以分别开启，也可以按场景搭配。

**[下载 Windows x64 便携版](https://github.com/Chengeeker/FrameKite/releases/latest/download/FrameKite-Windows-x64.zip)** · [首次设置](docs/SETUP.md) · [使用指南](docs/GUIDE.md) · [隐私政策](docs/PRIVACY.md) · [第三方声明](docs/THIRD_PARTY_NOTICES.md)

## 为什么会有帧鸢

我一开始只是想给《原神》适配 DLSS 帧生成。

折腾了一段时间，我发现一个很有意思的问题。计数器明明已经跑到三百多帧了，角色挥剑时看起来却还是不够连贯。快速转镜，画面还会有点像果冻一样晃。为了弄清楚问题出在哪，我把原始帧率和补帧后的帧率分开显示，又加上了 1% Low 和能回看问题发生前后几秒的录像。

后来我想，既然已经可以处理一个窗口里的画面，那看视频的时候能不能也用上？于是又有了浏览器视频增强、字幕和弹幕保护、按网站切换方案。能选的引擎越来越多，缩放和补帧也各自有了开关。最初那个只为《原神》写的小工具，就这样慢慢变成了现在的 FrameKite。

## 目前能做什么

| 原神 | 浏览器视频 |
| --- | --- |
| [![原神模式，选择外置帧生成与固定倍率](docs/game.png)](docs/game.png) | [![视频模式，选择补帧、超分与文字保护](docs/video.png)](docs/video.png) |
| 分别设置缩放、固定倍率或自适应，查看原始与输出 FPS、1% Low，标记问题并回看。 | 为普通视频、直播或动画选择补帧和超分，按域名保护字幕与弹幕。左上角可查看增强状态和 RIFE 输入、输出帧率。 |

点击图片可查看原图。左图的 240 FPS 是启动前按 60 FPS 输入、4 倍生成估算的数值。实际流畅度还取决于输入帧率、帧间隔、显卡负载和显示器刷新率。

| 想解决的问题 | 可以先试 |
| --- | --- |
| 已经用启动器进入游戏，想试试补帧 | 选择外置 DLSS-G，从较低倍率开始，点击「连接已运行的原神」。同一时间只开一套补帧。 |
| 小窗口放大后，文字和图标边缘有锯齿 | 先单独开启缩放，在「效果对比」里看文字平滑、Lanczos 和其他算法的样张。 |
| 看视频时字幕换行或弹幕滚动出现变形 | 选「文字保护 → 按网站自动」。B 站默认保留浏览器顶部弹幕，YouTube 默认保护底部字幕。规则可以修改和重置。 |
| 帧率很高却仍有卡顿 | 同时看原始与补帧后的 1% Low。需要回看画面时，提前在「诊断记录」里开启本次回放缓存。 |

### 字幕保护有什么用？

下面是自制测试片中两句字幕切换时的同一张中间帧，使用 RIFE 4.6 做 2 倍补帧。

| 处理方式 | 字幕区域实测 |
| --- | --- |
| 整幅补帧 | ![前后两句字幕被混合，笔画变形](framekite/assets/samples/video-89-all.png) |
| 保留下方字幕 | ![保留原帧字幕，文字清晰](framekite/assets/samples/video-89-guard.png) |

开启保护后，字幕区域沿用相邻原帧，其他区域继续补帧。代价是保护区内的运动仍保留原有节奏。画面中间的文字也可能变形。

## 先了解适配范围

- **游戏**目前适配国服《原神》`YuanShen.exe`。游戏页当前会检查 Windows 11、64 位 Python 和单张 RTX 50 系显卡。主要测试设备为 RTX 5070 与 180 Hz 显示器。
- **外置 DLSS-G** 处理捕获到的窗口画面，游戏内部的渲染精度和抗锯齿仍由游戏控制。FrameKite 没有给游戏加入原生 DLSS 超分或原生帧生成。快速运动仍可能出现重影、扭曲或额外延迟。
- **视频**已用 Chrome 和 Edge 播放自制测试片验证。增强范围是所选浏览器窗口，建议单独开一个播放窗口。音频仍由浏览器播放。受保护内容可能无法捕获，遇到黑屏请停止。
- **引擎**按需准备。游戏可选外置 DLSS-G、NVIDIA Smooth Motion 或 LSFG，视频可选 RIFE 或 LSFG。不同方案有各自的硬件、版本与授权条件。

## 开始使用

1. 在 Windows 11 x64 上从 [Releases](https://github.com/Chengeeker/FrameKite/releases) 下载 **`FrameKite-Windows-x64.zip`**，右键选「全部提取」，双击 **`FrameKite.exe`**。保留同目录的 `app` 文件夹。无需自行安装 Python 和 Qt。
2. 看视频直接切到「视频增强」，点击「准备视频增强」。玩游戏先选择 `YuanShen.exe`。也可以从左下角「组件与路径」准备要用的效果，支持在线下载或导入本地原包。
3. 首次准备只做文件校验与解压。完成后回到面板，按[使用指南](docs/GUIDE.md)开始增强。显卡驱动、游戏和正版小黄鸭需自行安装。

需要从源码启动、离线准备或迁移设置时，请看[安装与依赖](docs/SETUP.md)。

| 快捷键 | 原神模式 | 视频增强模式 |
| --- | --- | --- |
| `Ctrl + Alt + F9` | 运行中标记问题 | 面板停留在视频页时，在浏览器中启动或停止增强 |
| `Ctrl + Alt + F10` | 停止当前会话 | 停止当前会话 |

视频页的[播放状态浮窗](docs/GUIDE.md#浏览器视频)会显示正在使用的文字保护模式。看 B 站可以选「按网站自动」和「常规」。顶部弹幕由浏览器直接显示，画面中部由 RIFE 补帧。普通窗口与全屏之间切换时先显示原画，待新画面就绪后自动恢复增强。这些调整已加入主线源码，v0.2.0 便携包尚未包含。

游戏性能诊断默认在本地保存。截图和回放默认关闭。驱动模式可能临时调整原神的平滑动作设置，恢复方法见[使用指南](docs/GUIDE.md#选择帧生成后端)。

## 查看源码

[主程序](framekite/) 按[游戏](framekite/game/)、[视频](framekite/video/)、[界面](framekite/ui/)、[外部引擎](framekite/engines/)和[诊断回放](framekite/diagnostics/)分组。开发时可查阅[原生组件](native/)、[构建脚本](scripts/)、[测试与验证](tests/)和[开发验证步骤](docs/SETUP.md#开发验证)。

## 隐私、开源许可与致谢

- [隐私政策](docs/PRIVACY.md)说明了窗口捕获、域名识别、诊断数据和清理方式。反馈问题前，请先检查截图、录像和日志中的 UID、聊天内容与个人路径。
- FrameKite 自有代码使用 [GNU GPL v3.0 only](LICENSE)（`GPL-3.0-only`）。独立软件、驱动、模型和其他第三方材料保留各自的许可。
- 把缩放和补帧放在同一个面板、让用户分别选择的思路，受 [Lossless Scaling（小黄鸭）](https://store.steampowered.com/app/993090/Lossless_Scaling/) 启发。LSFG 依赖用户自行安装的正版软件。
- 感谢 [Magpie](https://github.com/Blinue/Magpie)、[Interpolate-it](https://github.com/Erik84/Interpolate-it)、[openls](https://github.com/Jossec101/openls)、[MFG Super Motion](https://github.com/NODIX-TECH/MFG-SUPER-MOTION) 及其他项目。具体使用方式、技术参考与版权声明见[第三方声明](docs/THIRD_PARTY_NOTICES.md)。

FrameKite 由独立开发者 [Chengeeker](https://github.com/Chengeeker) 维护，与上述项目和游戏、硬件厂商没有官方隶属关系。
