# FrameKite 交接文档（给 Antigravity）

- 编写时间：2026-12-25 20:40 左右（UTC+08:00）
- 工作目录：`D:\App\FrameKite`（Windows，PowerShell）
- 仓库：`Chengeeker/FrameKite`，`origin` = `https://github.com/Chengeeker/FrameKite.git`，分支 `main`
- 代码基线：`e031eaace0c4cb6408e0cdf7e6a7ebc7b3c1ddda`（本交接文档在其上单独提交）
- 代码基线最后一次 CI：run `51647129351`，`completed success`（2026-12-24 18:49 UTC 触发）
- 本会话的持久 goal 已被用户暂停：`goal-f8023be2-1cd0-4db1-9c35-69fd6fa642c9`，`paused`，`revision 4`。原目标是接芙芙启动器游戏内功能、重排高级功能页、移出直接启动，并推进 Magpie 原生集成。前三项已完成；**Magpie 原生集成没有完成**。

> 接手先看这一节。不要被「已推送的 Magpie 集成」误导：现在推上 main 的 Magpie 仍然是**外部进程**集成，不是原生内嵌。

## 0. 一句话现状

- **已完成并推送、CI 绿**：
  1. 芙芙启动器 `FufuLauncher.UnlockerIsland` 的游戏内功能以独立原生 DLL 接入，设置由 FrameKite 写共享内存，保留所有原始钩子/特征码，去掉联网、远程弹窗、控制台、日志、文件配置。
  2. 「高级功能」页重排为三个页签，覆盖这些功能并做了离屏渲染截图检查。
  3. 「没有启动器时直接启动原神」移出高级功能，主面板常驻，无需解锁。
  4. Magpie Experimental 0.7.1 已接入并新增 5 个实验性时序重建选项——**仍然是下载、安装、外调 `Magpie.exe`**。
  5. 「帧率解锁」旧命名已从全部 git 历史/tag 清除并强推。
- **未完成、未提交、未集成**：MagpieFX 空间缩放的进程内运行时原型 `native/magpiefx/` 和它的自测 `tests/checks/magpiefx_selftest.cpp`。DLL 能编译、着色器能编译、D3D11 调用也能跑通，但**输出像素不正确**，还没有任何 Python、UI、引擎、打包或 CI 接入。
- 本会话**没有启动原神**。芙芙 DLL 的实机效果未验证；原生 Magpie 原型只在离屏 D3D11 合成图上测过，而且未通过。

## 1. 交接前必须知道的 Git 状态

### 1.1 最近提交（新→旧）

| 提交 | 内容 |
| --- | --- |
| `e031eaa` | 修正游戏工具测试对本地预编译 DLL 的依赖（CI 在测试阶段还没有 DLL） |
| `f9ced40` | 接入芙芙启动器游戏内工具并重构高级功能页 |
| `2f33d7c` | 保留旧版高级设置的启用状态与帧率上限（v1/更旧字段迁移） |
| `6e1973b` | 接入 Magpie Experimental 0.7.1 并新增实验性时序重建 |
| `5605ebe` | 重命名帧率组件为中性命名（上一轮历史清理后的收尾） |

以上全部已推送 `origin/main`。

### 1.2 历史已被重写强推（重要）

12-24 已用 `git filter-repo` 把 `FpsUnlock` / `fps_unlock` / `帧率解锁` 等旧命名从**所有历史、文件内容、提交消息和 tag**中清除；`main` 与 tags `v0.1.0`、`v0.2.0`、`v0.2.1` 已强制推送，本地旧对象已 gc。

- 备份 bundle：`%TEMP%\fk-backup\framekite-before-rewrite.bundle`（临时目录，可能被清理）。
- 任何在 12-24 之前的旧 clone 不能直接 pull，需要重新 clone 或 reset 到新历史。
- 不要无授权再次强推或改写历史；之后的提交是正常线性追加。

### 1.3 当前工作区（`git status --short` 快照）

```text
 M framekite/ui/qt_video.py            # 用户自己的本地修改，未提交，禁止提交/还原/清理
 M framekite/video/video_profiles.py    # 用户自己的本地修改，未提交，禁止提交/还原/清理
?? SHA256SUMS.txt                        # 本地构建产物校验清单，未跟踪，不要提交
?? native/magpiefx/                     # 本次 Magpie 原生原型（未提交）
?? tests/checks/magpiefx_selftest.cpp   # 原型自测（未提交）
```

- 不要用 `git add -A`、`git clean -fd`、`git checkout -- .`、`git stash pop` 之类的批量操作。
- 这两份视频改动导致本地全量单测有 6 项已知失败（见 §5）；之前 stash 后验证全过，但不要为此动用户的文件。
- `.local/` 整个被 gitignore。真实用户配置在 `.local/advanced.json`、`.local/profiles.json`，**测试不得覆盖**。

### 1.4 CI 与发布产物

- `.github/workflows/portable.yml`，`runs-on: windows-2025`，push main 或 tag `v*` 触发。步骤顺序：
  1. `python -I -B -X utf8 scripts/portable/package.py prepare`
  2. `python -B -X utf8 -m unittest discover`（在构建原生 DLL **之前**跑）
  3. `scripts\portable\launcher.cmd`
  4. `scripts\build_frame_cap.cmd`
  5. `scripts\build_gametools.cmd`
  6. `package.py package`
  7. `package.py verify`
  8. 上传 artifact `framekite-windows`
- 当前**没有** `build_magpiefx` 或 MagpieFX 相关 CI 步骤。
- 已发布基线产物（由 CI run `51647129351` 生成，已从 artifact 同步到本地）：

| 文件 | SHA-256 |
| --- | --- |
| `FrameKite-Windows-x64.zip` | `1cf94a77a88d118ff5fa9448f3855d3d9fd63e28c5d2ffb03097c0a504c84418` |
| `FrameKite-Sources.zip` | `fcf9fc5495329ae91bb35f61edc970de8055d2da4dbfa544d2ee9e1509954eb3` |
| `framekite/assets/FrameCap.dll`（104960 B） | `36046255cca7b3052d6a2401d3ab5eeb0563401ef552468aae7198b38c50d918` |
| `framekite/assets/FrameKiteGameTools.dll`（373760 B） | `d4e61facaff4ad42db940422299f0e39c25ed57250116f52bee4737c29417773` |

- 注意：`framekite/assets/*.dll` 是被跟踪的 CI 产物，被 `.gitignore` 的 `*.dll` 忽略但仍可更新；`.local/pack/FrameKiteGameTools.dll` 是更早的本地 sanity 构建，**不是**发布用的那份。
- 本地 `FrameKite-Windows-x64.zip` / `FrameKite-Sources.zip` / `SHA256SUMS.txt` 是下载的发布产物，不要提交。

## 2. 已完成的工作（可直接交付）

### 2.1 外部 Magpie Experimental 0.7.1（`6e1973b`）

- 实现：`framekite/engines/magpie_runtime.py`；运行目录 `.local/magpie-0.7.1-experimental`（源码/存档校验 SHA-256 `a043ab5a…a306c` 完整版）。旧的 `.local/magpie-0.13.0` 还在但不用。
- 配置从旧版升级为 Magpie v4e 完整配置合并，保留新默认字段；9 个默认快捷键全部清空；关闭时写 Lanczos neutral 配置；流式哈希校验。
- `framekite/ui/panel.py` 的 `_scaler_choices` 增加 5 个实验性时序模式（`mp_mode` 4–8：DLSS SR、FSR 4、FSR 3、FSR 2、XeSS SR），与原有 CuNNy、FSRCNNX、NIS 并列。它们从捕获帧估算运动，不读游戏原生深度，标为实验性；无样张时比较逻辑跳过。
- `docs/SETUP.md`、`GUIDE.md`、`PRIVACY.md`、`THIRD_PARTY_NOTICES.md` 已按「外部 Magpie 便携包」更新。
- **这是外部进程方案**：启动 `.local/magpie-0.7.1-experimental/.../Magpie.exe`，不是把 Magpie 源码编进 FrameKite。

### 2.2 芙芙启动器游戏内工具（`f9ced40`）

**来源与许可**

- 上游：`D:\Download\FufuLauncher-原始源码\FufuLauncher.UnlockerIsland`，提交 `4955579d4a9e5211b694966e69f0dfd9bba8ed0c`，AGPL-3.0，保留 `native/gametools/LICENSE-AGPL-3.0.txt` 和上游版权头。
- 全部模块搬入 `native/gametools/`：AntiCensor、Automation、Camera*、DomainMap、FreeCamera、HideUI、PaimonFollow、RainbowDamage、ResinChoices、UnderwaterMask、Visual、Hooks、Patterns/Game73.h 等。
- `docs/THIRD_PARTY_NOTICES.md` 已加入 `FufuLauncher.UnlockerIsland`（AGPL-3.0）和 MinHook（BSD-2）条目。

**必须做的改造（原样照搬不安全/不可构建）**

- 删除上游 `Core/dllmain.cpp`（它会开控制台、轮询 `fufu.skin` 远程 dialog 配置并弹窗、按 UID 远程封禁结果可能 `TerminateProcess`、写 `heartbeat.log`、读写自身 `config.ini`）。
- 新入口 `native/gametools/Core/FrameKiteEntry.cpp`：DllMain 启 worker，先读命名共享内存 `Local\FrameKite.GameTools.v1`（8 字节头：`uint32 magic = 0x31474B46`、`uint32 size = 208`，后跟 `ModConfig` 208 字节），`Config::Apply` 后 `Hooks::Init()`。**不联网、不开控制台、不写文件**；只有一个可选的热键轮询线程（`craft_key`）。
- `Config/Config.cpp` 重写为 `Config::Apply(const unsigned char*, size_t)`，用 `offsetof` 按字段偏移读；`ModConfig` 改成 POD（`custom_title_text[64]` 取代 `std::string`）；fps/fov/相机距离速度等有钳位。旧 `Load/SaveOverlayPos/GetConfigPath` 成为 no-op。
- `Hooks.cpp` 删除远程弹窗、offset dump；`TriggerReloadPopup` 只保留隐私态应用；`Visual.cpp` 的 `LogOffset` 变 no-op；vendored cpp 的 `std::cout/cerr` 改为 `__fk_sink`（注意这些文件有 UTF-8 BOM，改动用带 BOM 写回）。
- `Hooks::Init()` 先校验 PE 指纹（原神 **7.3 CN/OS**），不匹配拒绝注入。**版本不符时功能不会生效，需要重新适配**。
- MinHook 不再用上游预编译 `.lib`，改 vendored 官方源码（`native/gametools/MinHook/`，BSD-2，含 LICENSE）；`src/hook.c` 的 include 改为 `../MinHook.h`。没有编译上游那个 `.lib`。
- 构建：`scripts/build_gametools.cmd`，vswhere 找 VS2022 BuildTools，`cl /std:c++20 /O2 /MT /EHsc /utf-8 /W3`（上游告警较多，没开 `/W4 /WX`），编译各 cpp + MinHook C，`ml64` 汇编 `AntiCensor/AssetRegion.asm`，链接 `/Fe:FrameKiteGameTools.dll`，用户库 user32 gdi32 psapi windowscodecs d3d11 advapi32 ole32，拷贝到 `.local/pack/FrameKiteGameTools.dll`。
- `.github/workflows/portable.yml` 新增 step「Build the optional in-game tools (FufuLauncher UnlockerIsland, AGPL-3.0)」；`scripts/portable/package.py` 打包时会把 `.local/pack/FrameKiteGameTools.dll` 放进 `app/framekite/assets/`。
- CI 产出的 DLL 只导入 KERNEL32/USER32/ole32 等系统库，没有网络库（本地早先 sanity build 的导入检查）。正式那份是 CI 编译的 373760 字节版本。

**Python 控制器与注入**

- `framekite/game_tools.py`：
  - `ModConfig(ctypes.LittleEndianStructure)` 208 字节，字段布局与 `native/gametools/Config/Config.h` 一致（已用本地 MSVC probe 核对 offsetof：`selected_fps` 4、`fov` 12、`cam_max` 20、`offset key` 28、`title` 62（64 字节）、`resin` 51–55、`rainbow` 160/164/168、`render` 173/176、`freecam` 180..200、`paimon` 204）。改 C 结构必须两端同步并重新核对。
  - `DEFAULTS`：全 inert（vsync/fps_override/fps_clamp false、fov_limit_check true、五个 resin true 等）。`enabled(values)` = 任一字段 ≠ DEFAULTS；`validate`；`pack` 返回 208 字节；`summary`。
  - `camera_offset_key` 默认改为 `0x24`（与 UI 下拉一致）。
  - **没有 live reload**：DLL 只在注入时读一次配置。游戏运行中改开关/数值不会更新当前会话，要重启游戏再注入。
- `framekite/advanced.py` 升级 schema v2：
  - 键：`version:2, activated, framecap, fps_limit, direct_launch, gametools(bool), tools(dict)`。
  - `_V1_KEYS` / `_LEGACY_KEYS`（`unlocked`、`fps_unlock`）迁移；旧 `direct_launch` 继续存 advanced.json 但**不再受 activated gate**。
  - `set_gametools(enabled, values=None)` 写入并受 `activated` 约束（gate 在 `set_gametools`/UI，不在直接启动）。
- `framekite/frame_cap.py`：新增通用 `load(pid, module)`（OpenProcess/VirtualAllocEx/WriteProcessMemory/CreateRemoteThread，校验 pid）；`inject(pid, fps)` 改为调用它。`available()` 检查 `ASSETS/"FrameCap.dll"`。
- `framekite/game/session.py`：`Session(..., gametools=None)`（packed bytes）。`_apply_gametools(pid)` 创建共享内存 `Local\FrameKite.GameTools.v1`（8+208），`frame_cap.load(pid, STUB.with_name("FrameKiteGameTools.dll"))`，发事件 `gametools_applied` / `gametools_failed`；多个注入点（`_launch_directly`、`_drive`、fullscreen、wait-attach、direct pid 去重）调用；`finally` 关闭 `self.tools_block`。
  - 注意原有结构：`_work` 的 alternative 分支（Magpie / LS）不调用 `_apply_framecap` / `_apply_gametools`；仅 demo/游戏引擎/直接启动等常规分支会注入。
  - `_toggle` / Session start 传入 `advanced.direct_launch` 与 `gametools=game_tools.pack(advanced.tools)` 当 `advanced.activated and advanced.gametools`。

### 2.3 高级功能页改版与直接启动（`f9ced40`）

`framekite/ui/qt_advanced.py` 完全重写为 `QDialog`，700×700 默认（min 620×560），三个页签，每页 `Section` / `Rows` 分组；字体在离屏检查时手动加载微软雅黑。共 ~55 个 `ModConfig` 字段可配。功能映射：

| 页签 | 功能（对应 game_tools / ModConfig 字段） |
| --- | --- |
| 帧率与相机 | 调整游戏帧率上限（继续走 FrameCap，不用 DLL 的 `fps_override`，初始 150 保留）、`vsync_override`、解锁视场角 `fov_override` + `fov_value` + 瞄准时保持 `fov_limit_check`、关镜头平滑 `camera_smooth` / 混合 `camera_blend` / 碰撞 `camera_collision`、解除相机最大距离 `camera_distance` + `camera_max_distance`、相机偏移 `camera_offset` + X/Y/Z + 切换键 `camera_offset_key`（combo）、自由相机 `free_cam` + `free_cam_speed` / `free_cam_sprint` / `free_cam_sensitivity` / `free_cam_key` / `free_cam_lock_key`、`camera_height_speed` |
| 画面与隐私 | `hide_uid`、`hide_main_ui`、`hide_quest_banner`、`hide_profile_uid`、`hide_profile_birthday`、`hide_damage_text`、`system_cursor`、`anti_censor`、`disable_fog`、`disable_character_fade`、`underwater_mask`、`rainbow_damage`（`rainbow_mode` 循环/固定 + `rainbow_color` 8 色板）、`hide_grass`、`hide_grass_all`、`low_render_scale` + `render_scale`、`paimon_follow` |
| 操作与便利 | `clock_speedup`、`auto_cook`（F10）、`auto_expedition`（F9）、`redirect_craft`、`remove_team_anim`、`domain_map`、`touch_screen`、树脂过滤五项 `resin_000106` 等、`custom_title` + `custom_title_text` |

- 首次开启帧率上限仍有风险确认 `QMessageBox(CONFIRM)`；`_collect` 用 `game_tools.validate` 校验，失败只显示状态不写入。
- `_commit_current()` 先处理 FrameCap（`fps_switch` 开启→`set_framecap(True, limit)`，关闭→False），再 `set_gametools(game_tools.enabled(values), values)`，并强制 `values["fps_override"]=False`。即使数值校验失败，`_toggled` 仍会以 `ignore_numbers=True` 持久化开关状态。
- 数值编辑 `editingFinished` 提交；`_sync` 用 `QSignalBlocker`；`_enable_all` 依据 `activated` 与各开关。
- 内部 `_widgets`：key→(Switch, invert) 或 QComboBox；`camera_offset_key` 单独存 `_offset_key_combo`，`_collect` 用它 `currentData()`。
- **直接启动**：`framekite/ui/panel.py` 左侧 `direct_launch_switch = Switch("没有启动器时直接启动原神")` 放在 foot 之后、始终可见、无 gate，toggled → `_advanced().set_direct_launch(bool)`，`_load` 调 `_sync_direct_launch`。它是主面板常驻开关，不是高级功能。
- `_handle` 新增 `gametools_applied` note「游戏内工具已载入，下次启动游戏后生效。」/ `gametools_failed`。

### 2.4 相关文档

- `docs/GUIDE.md` 增加「高级功能（原神）」章节及直接启动说明；`docs/PRIVACY.md` 增加 `advanced.json` 与共享内存行；`docs/THIRD_PARTY_NOTICES.md` 增加 FufuLauncher.UnlockerIsland（AGPL-3.0）、MinHook（BSD-2）。
- 以上文档只描述**已经完成**的功能；Magpie 部分仍写的是外部便携包方案，**没有**描述原生原型。

## 3. Magpie 原生集成：当前未提交原型（交接重点）

### 3.1 用户期望与已选方向

用户明确要的是「把 Magpie 效果直接集成进 FrameKite 本身，而不是下载后外调」，并接受 LSFG 模型本地安装。上一轮只交付了外调 0.7.1，因此本轮从**纯着色器空间缩放**的最小可行路线开始：不启动 `Magpie.exe`，把 MagpieFX 效果解析成 HLSL，用 D3D11 compute 在进程内执行。

时间用完时仅做到未提交原型（用户随后决定交接）。**外部 Magpie 仍是唯一可用的 Magpie 路径。**

### 3.2 现有文件、参考源码与构建方式

仓库内（均 untracked，未提交）：

- `native/magpiefx/magpiefx_runtime.cpp`：约 21000 字节 / 493 行，SPDX `GPL-3.0-only`。自写的最小 MagpieFX v4 运行时，不是 Magpie.Core 的直接复制。
- `tests/checks/magpiefx_selftest.cpp`：C++ D3D11 自测（合成 RGBA8 图 160×90 → 320×180，CPU bilinear 参考比较）。

本机临时文件（`%TEMP%`，可能被清理，不属于仓库）：

- `%TEMP%\magpie-exp\`：SAOG0721/Magpie experimental 源码（`src\Magpie.Core\EffectCompiler.cpp`、`src\Effects\StubDefs.hlsli` 等）。
- `%TEMP%\magpie-test\Magpie-Experimental-x64\effects\`：发布包原封不动的 MagpieFX 效果目录（Bilinear.hlsl、Bicubic.hlsl、SGSR.hlsl、Lanczos.hlsl、NIS\、FSRCNNX\、CuNNy2\ 等）。
- `%TEMP%\magpie-pkg\`：Magpie Experimental 0.7.1 zip（610 MB，之前校验过）。
- `%TEMP%\fk-fx-probe\build.cmd`、`%TEMP%\fk-fx-probe\selftest.cmd`：本地 MSVC sanity 构建脚本（vcvars64 `C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat`）。
- `%TEMP%\fk-fx-build\MagpieFxRuntime.dll`（68608 字节）、`fx_selftest.exe`：本地编译产物。

运行/重建原型自测（本地 sanity，不是正式构建）：

```powershell
cmd /c "$env:TEMP\fk-fx-probe\build.cmd"        # cl /std:c++20 /EHsc /utf-8 /O2 /MD /LD ... d3d11.lib d3dcompiler.lib
cmd /c "$env:TEMP\fk-fx-probe\selftest.cmd"     # cl /std:c++20 /EHsc /utf-8 /O2 /MD ... d3d11.lib
& "$env:TEMP\fk-fx-build\fx_selftest.exe" `
    "$env:TEMP\fk-fx-build\MagpieFxRuntime.dll" `
    "$env:TEMP\magpie-test\Magpie-Experimental-x64\effects"
```

### 3.3 原型已实现的内容

- 导出（`extern "C" __declspec(dllexport)`）：`MagpieFxCreate(ID3D11Device*, const char* effectFile)`、`MagpieFxError`、`MagpieFxCompile`、`MagpieFxSetParam`、`MagpieFxResize`、`MagpieFxRun(void* h, const void* rgbaPixels)`、`MagpieFxReadback`、`MagpieFxDestroy`、`MagpieFxParamCount`、`MagpieFxParamName`、`MagpieFxParamDefault`。共 11 个。
- 解析器：只接受 MagpieFX v4 的**单 pass、PS 风格、单输出 OUTPUT、无 `//!SOURCE` 外部纹理**效果。会剥注释、删 `#include "...StubDefs.hlsli"` 行、按 `//!PARAMETER/TEXTURE/SAMPLER/PASS` 分块，提取参数默认值（float/int）、输出名。
- 生成 HLSL：自带 `kPrelude`（`MF*` 宏、`MP_BLOCK_*`）+ cbuffer `b0`（`uint2 __inputSize`、`__outputSize`、`float2 __inputPt`、`__outputPt`、`__scale`，偏移 0/8/16/24/32，之后参数每 4 字节）+ `Texture2D<float4> INPUT : register(t0)` + `RWTexture2D<float4> OUTPUT : register(u0)` + 采样器 + `kHelpers`（`GetInputSize/Pt`、`GetOutputPt/Size`、`GetScale`、`MulAdd`、`GetFrameCount`、`Rmp8x8`）+ effect body + 自写 `__M`。
- D3D11：`D3DCompile(..., "__M", "cs_5_0", D3DCOMPILE_ENABLE_STRICTNESS | D3DCOMPILE_OPTIMIZATION_LEVEL3)`（未传 macros；`MP_FP16` 结构体里声明了但没用，MF=float 32 位），`CreateComputeShader`、一个线性 clamp sampler、256 字节 DYNAMIC cbuffer；`MagpieFxResize` 建 DEFAULT RGBA8_UNORM 输入 SRV 和输出 UAV；`MagpieFxRun` 用 `UpdateSubresource` 上传输入、`Map(WRITE_DISCARD)` 写 cbuffer、绑定 t0/u0/s0/b0、Dispatch `((outW+15)/16, (outH+15)/16)`、清理绑定并 `Flush`；`MagpieFxReadback` 建 staging + copy + map 读回。
- `MagpieFxCreate` 解析失败时仍返回非空 handle（错误存 `rt->error`，供 `MagpieFxError` 取）；`MagpieFxCompile` 此时返回 2。API 无线程安全保护。

### 3.4 已实际验证的结果（截至交接）

- 本地 MSVC 编译链接通过；DLL 导入 `D3DCOMPILER_47.dll`、MSVCP140/VCRUNTIME140/CRT、KERNEL32；无 Magpie 进程/核心库依赖。**不是 CI 产物，没有进 `framekite/assets`。**
- `Bilinear.hlsl`、`Bicubic.hlsl`、`SGSR.hlsl` 都能被 D3DCompile 编译（`MagpieFxCompile` 返回 0），`MagpieFxResize`、`MagpieFxRun`、`MagpieFxReadback` 也都返回 0。
- **但自测像素比对不通过**，最后一次运行输出：

```text
Bilinear.hlsl: mean|diff|=117.551 maxDiff=255 example=0,0,40,255
Bicubic.hlsl: mean|diff|=117.802 maxDiff=255 example=0,0,32,255
SGSR.hlsl: mean|diff|=117.551 maxDiff=255 example=0,0,40,255
```

  `example` 是读回输出的前 4 个字节。`RefBilinear` 是唯一对应的参考；Bicubic/SGSR 目前也只拿 bilinear CPU 参考做粗糙比较，不能当正确性标准。**自测程序目前只在编译/运行错误时累加 `failures` 并返回非零——像素差异只打印，不会让进程退出非零。不要看到 rc=0 就以为通过。**

### 3.5 失败原因：已定位到的高度可疑点（尚未修，尚未验证）

对照 `%TEMP%\magpie-exp\src\Magpie.Core\EffectCompiler.cpp` 与原型：

1. **`Rmp8x8` 用了 stub 版本，映射错了。** 原型 `kHelpers` 照抄 `src\Effects\StubDefs.hlsli` 的 `uint2 Rmp8x8(uint a) { return uint2(a / 8, a % 8); }`；那只是给 D3DCompile 静态检查用的占位实现。Magpie 真正生成的 prelude（`EffectCompiler.cpp` 第 1301–1303 行）是位运算 swizzle：

   ```hlsl
   uint __Bfe(uint src, uint off, uint bits) { uint mask = (1u << bits) - 1; return (src >> off) & mask; }
   uint __BfiM(uint src, uint ins, uint bits) { uint mask = (1u << bits) - 1; return (ins & mask) | (src & (~mask)); }
   uint2 Rmp8x8(uint a) { return uint2(__Bfe(a, 1u, 3u), __BfiM(__Bfe(a, 3u, 3u), a, 1u)); }
   ```

2. **每个线程只写 1 个像素，原版写 4 个。** 原版 PS wrapper（`EffectCompiler.cpp` 第 1428–1456 行）是 `[numthreads(64,1,1)]`，`gxy = (gid.xy << 4u) + Rmp8x8(tid.x)`，`pos = (gxy + 0.5) * __outputPt`，`step = 8 * __outputPt`；一个线程依次写：
   - `OUTPUT[gxy] = Pass1(pos)`
   - `gxy.x += 8; pos.x += step.x;` 若在界内再写
   - `gxy.y += 8; pos.y += step.y;` 若在界内再写
   - `gxy.x -= 8; pos.x -= step.x;` 若在界内再写

   原型 wrapper 只有 `uint2 gxy = (gid.xy << 4u) + Rmp8x8(tid.x); ... OUTPUT[gxy] = Pass1(pos);`。16×16 的 group 区域 64 线程只覆盖 1/4 像素；UAV 未写位置大概率保持 0。映射错误 + 覆盖不足足以解释 ~117 的平均差异。**下一步应先按原版补全 `__Bfe/__BfiM/Rmp8x8` 与 4 像素循环，再重跑 Bilinear 与 CPU 参考的比对。**

3. 其他已知不等价处（即使修完上面也要处理）：
   - 采样器写死 `MIN_MAG_MIP_LINEAR` + `CLAMP`，完全忽略效果的 `//!FILTER POINT` 与 `//!ADDRESS WRAP`。SGSR 声明的是 POINT，修完映射后 SGSR 与 bilinear 参考也不会一致。
   - `kPrelude` 把 `MP_BLOCK_WIDTH/HEIGHT` 写死 16；Magpie StubDefs 是 8×8、64 threads。PS wrapper 实际是 16×16 group 映射；CS 风格的 `BLOCK_SIZE`/`NUM_THREADS` 应从 pass 元数据取值。目前这两项都没解析、不支持。
   - Bicubic 有两个 float 参数 paramB/paramC、SGSR 有 EdgeSharpness/EdgeThreshold，参数解析目前只支持“块内第一行以 `;` 结尾”的声明，不检查类型/范围/默认值格式/choice。
   - HLSL 生成假设输入叫 `INPUT`、输出叫 `OUTPUT`，sampler 依次 s0..sN，多 pass 的中间纹理命名未处理。

### 3.6 距离「原生集成可用」还缺什么（全部未开始）

- [ ] 修复 PS wrapper（见 §3.5），Bilinear 与 CPU 参考误差降到正常小值（0–2 LSB 级别）；给 Bicubic/SGSR 建立真正的 golden 参考；让自测在像素误差超阈值时返回非零。
- [ ] 真正的 MagpieFX 运行时能力：
  - 多 pass（`//!PASS 1..N` 排序、pass 间纹理/UAV 切换与资源屏障、每 pass 的 `__passNOutputSize/Pt`、中间纹理 `//!WIDTH/HEIGHT/FORMAT` 表达式求值、输入/输出绑定表、多渲染目标）。
  - CS 风格 pass（无 `//!STYLE PS`）：`BLOCK_SIZE`、`NUM_THREADS`、`MP_BLOCK_WIDTH/HEIGHT`/`MP_NUM_THREADS_*` 宏、`PassN(uint2 blockStart, uint3 threadId)` 调用约定、groupshared、多输出。
  - 纹理格式：至少 RGBA8_UNORM、RGBA16_FLOAT/RGBA16_UNORM 等，对应 `Texture2D<T>`/`RWTexture2D<T>` 与 SRV/UAV 格式；FP16 capability / `MP_FP16` 实际宏传递。
  - 外部资源 `//!SOURCE *.dds`（NIS 需要 `Coef_Scale.dds`、`Coef_USM.dds`，运行时需从 effect 目录加载成只读纹理）、`EffectCompiler` 的 `PassInclude` 等价机制（`NIS_Scaler.hlsli` 等本地 `#include`，不能简单全删）。
  - `//!USE MulAdd` / `Dynamic` / `//!COMMON` / 参数范围与标签等元数据；真实 prelude 的 `__Bfe/__BfiM`、精确宏集合。
  - 错误码、参数钳位、线程安全、资源释放（注意 `Runtime::~Runtime` 只在 `ctx` 非空时解绑）。
- [ ] 把选中的 MagpieFX 效果源码从 `%TEMP%\magpie-test\...\effects` **vendor 进仓库**（目前完全从临时目录读，仓库里没有任何效果文件或对应许可说明）。Magpie 整体 GPL-3.0；Bilinear/Bicubic 等来自 Magpie/上游 shader 项目，SGSR 来自 Snapdragon，FSRCNNX 来自 libretro common-shaders 等，逐一保留原文件头与许可，更新 `docs/THIRD_PARTY_NOTICES.md`。
- [ ] `scripts/build_magpiefx.cmd`（对照 `scripts/build_gametools.cmd`：vswhere、vcvars64、`/O2`、`/LD`、输出到 `.local/pack/` 或统一位置）、`.github/workflows/portable.yml` 构建步骤、`scripts/portable/package.py` 把它打进 `framekite/assets/`、把 CI 产物同步到本地。现在 `*.dll` 被忽略，不能把本地编译的 DLL 当正式交付提交。
- [ ] Python 侧：ctypes 封装（加载 DLL、编译、参数、resize/run/readback、错误处理）和测试（无 GPU CI 时至少 mock/解析单测，真实 D3D11 应放可选 check）。
- [ ] 真正的产品接入：FrameKite 现在没有可复用给效果运行的 D3D11「捕获→效果→呈现」完整管线（外部 Magpie 自己抓窗口并显示）；原生效果要接到 FrameKite 的捕获/缩放/渲染路径、设置模型、UI 缩放方式选择与迁移里。**本原型只是离屏计算内核，没有接任何 FrameKite 运行路径。**
- [ ] 文档更新（SETUP/GUIDE/PRIVACY/THIRD_PARTY）与测试。
- [ ] 时序模式（DLSS SR、FSR 4/3/2、XeSS SR）不在本原型范围。它们依赖 NVIDIA/AMD/Intel 的专有运行库/SDK，且没有游戏原生深度/相机抖动；上游 `docs/THIRD_PARTY_AND_REDISTRIBUTION.md` 明确把 NVIDIA DLSS 运行库与 GPLv3 的再分发列为未解决风险。短期应继续外调或仅做评估，不要承诺原生化这些。

### 3.7 接手后的建议顺序

1. 读本文档 §1.3（别丢/别提交用户改动）、§3.4–3.6；决定保留还是丢弃未提交原型并向用户确认（现在两个文件仍是 untracked，删除不可逆）。
2. 若继续：先修 PS wrapper（`Rmp8x8` 真实实现 + 每线程 4 像素 + 界内检查），重跑 Bilinear 对比 CPU 参考；再给 Bicubic/SGSR 正确参考。
3. 下一步拿 `Lanczos.hlsl`（2 个 PS pass、R16G16B16A16_FLOAT 中间纹理、`//!HEIGHT INPUT_HEIGHT` 表达式）练多 pass/中间纹理/格式，再拿 FSRCNNX/CuNNy 练 CS 风格、groupshared、多输出；NIS 还需 DDS 外部系数纹理。
4. 效果能稳定跑对后，再设计 FrameKite 内的实际渲染接入和设置 UI；正式构建走 GitHub Actions。

## 4. 环境细节

- Python：项目根 `python -I -B -X utf8 ...`；PySide6 6.12.1 在 `.local/qt`；UI 离屏检查需微软雅黑字体（`C:\Windows\Fonts\msyh.ttc`）否则中文是方框。
- 离屏 UI 检查示例（验证过通过）：

```powershell
$env:QT_QPA_PLATFORM='offscreen'; $env:PYTHONPATH='D:\App\FrameKite'
python -B -X utf8 tests\checks\check_advanced.py
python -B -X utf8 tests\checks\check_panel.py
```

- `gh` 已登录 `Chengeeker`，token 可能过期/网络偶尔不稳；下载大 artifact 之前用了 `%TEMP%\fk-rewrite\dl3.py` 的并发 range 脚本（把 artifact id 换掉可参考）。
- 机器有 VS2022 BuildTools；工作区约定是**默认只通过 GitHub Actions 正式编译**，本轮的原型本地编译是临时 sanity 检查，未写入仓库构建流程。
- 以前轮次启动过的外部 Magpie / 用户自己的进程可能仍在运行，**不要随便 kill 不认识的 `magpie.exe`**；本轮没有启动原神。

## 5. 测试与验证状态

- CI 在基线 `e031eaa` 全部通过：`unittest discover` + 原生构建 + 打包验证。
- 本地最近一次全量单测（12-25 凌晨）：531 项，6 项失败，均为用户未提交的视频改动引起：
  - `tests.unit.test_video.VideoSettings.test_private_store_and_collision`
  - `tests.unit.test_video_sites.SiteSession` 相关 5 项
  之前 stash 用户的两份视频改动后 6 项全过，CI 也全过。**不要通过还原用户改动来让本地测试变绿。**
- 新增/更新测试（都已随 `f9ced40`/`e031eaa` 推送）：
  - `tests/unit/test_gametools.py` 13 项：结构体 208 字节与字段偏移 vs `Config.h`、magic/共享内存名/无网络关键字、默认 inert、校验、pack、注入事件与错误、无效 pid、`frame_cap.inject` 走通用 load（patch `available=True`，不依赖预编译 DLL）。
  - `tests/unit/test_advanced.py` 更新 v2 迁移。
  - `tests/checks/check_advanced.py`：Qt offscreen 检查三页签/字段覆盖/确认/持久化/校验；patch `ADVANCED_PATH` 到临时目录。
  - `tests/checks/check_panel.py` 末尾 `main` patch `advanced.ADVANCED_PATH`，避免把真实配置改掉（此前发生过一次误写，已恢复用户偏好）。
- 关键规则：任何构造 Panel/Advanced 的测试都必须先 patch `framekite.advanced.ADVANCED_PATH`（或传临时路径），**绝不能读写真实 `.local/advanced.json` / `.local/profiles.json`**。
- 真实 `.local/advanced.json` 当前内容（12-25 09:36 用户自己改的）：`version 2, activated true, framecap true, fps_limit 120, direct_launch true, gametools true`，tools 中仅 `fov_limit_check:false` 与默认不同。不要覆盖。`.local/profiles.json`（last 09:34）同理。
- `.local/magpie-0.7.1-experimental` 完整安装保留；`.local/magpie-0.13.0` 旧的不用。`.local/pack/` 有本地旧 build，`.local/gametools-build/` 是残留。
- 未在实机验证：
  - 原神没有启动，因此芙芙插件在游戏里的实际效果、热键、UI 隐藏等都没有现场数据；注入口只在单测/编译层验证，设备指纹只针对 7.3 CN/OS。
  - 原生 Magpie 原型只做过合成图离屏 D3D11 自测，且像素比对未通过。

## 6. 禁止事项 / 合规提醒

- 不提交、不还原 `framekite/ui/qt_video.py`、`framekite/video/video_profiles.py`；不提交 `SHA256SUMS.txt`、`.local/**`、本地临时 DLL。
- 不覆盖用户 `.local/advanced.json`、`.local/profiles.json`。
- 不随意启动原神；不随意 kill 用户进程。
- 再次强推/改写历史需要新授权。
- 原生组件许可：`native/gametools` 是 AGPL-3.0（含上游 LICENSE 与通知）；`native/magpiefx` 原型标注 GPL-3.0-only；MagpieFX 各效果文件有各自的上游作者/许可头。**在把 MagpieFX 效果或运行时 DLL 打进发布包之前，必须把对应源码、许可和第三方声明补齐**，并满足 GPL-3.0/AGPL-3.0 的对应源码义务。不要把 NVIDIA/AMD/Intel 专有运行库打进 GPL 程序。
