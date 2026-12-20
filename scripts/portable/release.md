FrameKite 0.2.0（2） · Windows 11 x64 便携版

## 本次更新

- 原神和视频增强两个页面的左下角都能打开「关于与支持」。在这里可以检查更新、搜索开放源代码许可、离线阅读隐私政策，或查看当前版本和构建号。
- 点「检查更新」会按上次选择的通道查一次。切换正式版或预发行版后，点弹窗里的「检查更新」再查。发现新版时会显示版本名和构建号，点「下载更新」由浏览器下载 Windows x64 便携包。没有匹配的包时可以打开发行页。
- 统一了任务栏标识、独立缩放配置名和源码版启动入口。源码版从 `FrameKite.cmd` 启动，重新生成入口时会检查已有的同名程序，避免覆盖其他应用。便携版仍然双击 `FrameKite.exe`，补充了移动目录后启动和重启的验证。

## 安装与使用

**下载 `FrameKite-Windows-x64.zip`，右键「全部提取」，双击 `FrameKite.exe`。** 适用于 Windows 11 x64，无需安装 Python、Qt 或管理员权限。保留随包的 `app` 文件夹。

- 在左下角「组件与路径」选择游戏或小黄鸭的安装位置，按需准备视频增强、独立缩放、外置补帧和回放。首次准备会显示来源和下载大小，也可从本地文件夹读取核验过的原包。
- 驱动、游戏、Steam 版 Lossless Scaling 和外部引擎需另备。游戏页目前面向国服《原神》和单张 RTX 50 系显卡。浏览器页支持 Chrome 和 Edge。部分视频效果有额外的硬件要求。
- 启动器未做商业代码签名。请从本仓库下载，使用 `SHA256SUMS.txt` 核对文件。个人设置和记录在解压目录的 `.local` 中。
- 从旧版升级时，先退出面板并备份 `.local`，将新版完整解压到新目录，再把原来的 `.local` 复制过去。

[使用指南](https://github.com/Chengeeker/FrameKite/blob/main/docs/GUIDE.md) · [隐私政策](https://github.com/Chengeeker/FrameKite/blob/main/docs/PRIVACY.md) · [组件与许可](https://github.com/Chengeeker/FrameKite/blob/main/docs/THIRD_PARTY_NOTICES.md)

`FrameKite-Sources.zip` 供开发者使用，包含对应的 FrameKite 源码、构建脚本、Qt Base、Qt for Python 和 Interpolate-it 的源码。日常使用只下载 Windows 便携包即可。
