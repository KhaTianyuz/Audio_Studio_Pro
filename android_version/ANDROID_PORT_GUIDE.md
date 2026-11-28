# Audio Studio Pro v1.1 安卓版移植与纯 Windows CMD 一键打包指南

本目录 (`android_version/`) 是 **Audio Studio Pro v1.1** 的安卓手机端完整移植版本，提供 **纯 Windows CMD 原生编译方案（零 WSL2 依赖）**、**GitHub Actions 云端自动编译** 与 **Ubuntu/WSL2 编译** 三种打包途径。

## 一、 为什么之前的 `.bat` 会闪退？已如何修复？

1. **彻底移除括号代码块与 WSL2 强依赖**：
   - Windows `cmd.exe` 在解析 `if (...)` 块时，只要内部 `echo` 文本或路径带有右括号 `)` 就会直接触发语法崩溃闪退。
   - 现已改为**纯线性 `goto` 标签语法 + 纯 ASCII 编码 (`CRLF`)**，且每一个分支末尾均固定带有 `pause` 驻留指令，**绝不闪退**。
2. **新增纯 Windows CMD 原生 APK 构建器 (`windows_native_apk_builder.py`)**：
   - 双击 `build_apk_windows_cmd.bat`（或同名更新后的 `build_apk_windows_wsl.bat`）后，直接调用你电脑上的 Windows Python，全自动下载/配置便携版 **OpenJDK 17**、**Android SDK 授权签名** 与 **Gradle 8.4**（内置清华源/阿里云/腾讯云国内镜像加速），并通过 **Chaquopy** 直接拉取预编译好的 Android ARM64 `numpy` 轮子完成打包，**完全不需要安装 WSL2 或 Linux 虚拟机**。

## 二、 架构亮点与功能对照

1. **强制横屏专业工作台模式 (`sensorLandscape`)**
   * **顶部双行控制栏**：支持加载手机本地音频（`.wav` / `.mp3` / `.flac` / `.m4a` / `.aac` / `.ogg` / `.opus`）、一键生成内置卡农多声部演示曲、`0.25x ~ 2.0x` 倍速播放（含「保音高」开关）、`-12 ~ +12` 半音整曲升降调（含「变调不变速」开关）、`0 ~ 3` 个主音波峰标注、FFT 窗口大小（`512 ~ 8192`）及免责/开源协议弹窗。
   * **中部双联实时画布**：左侧绘制 15Hz~22kHz 实时 FFT 频谱曲线与主音音名标注；右侧实时绘制时域声波振动波形。
   * **底部 4 大功能工作台标签页**：
     * **Tab 1 — 🎚️ 触控曲线均衡器 (EQ)**：支持手指直接在手机屏幕上上下拖拽 10 个 ISO 频段控制点（`±24dB`），内置「平坦原声 / 低音增强 / 人声清晰 / 摇滚现场」预设。
     * **Tab 2 — 🎛️ 函数波合成器**：支持泛音包络触控绘制、自定义数学公式 `f(x)` 发声及全音阶基频选择。
     * **Tab 3 — 📼 重采样 / 录音 / 5.1&7.1 环绕声导出**：调用 Python + NumPy 后端支持 8k~96kHz、8/16/24-bit、单声道/立体声/5.1(6声道)/7.1(8声道，含 120Hz 二阶巴特沃斯 LFE 低通滤波与 ITU-R BS.1770 真实峰值防破音) 离线导出，以及**「软件内部播放内录」**与**「手机麦克风实时拾音」**双源录音。
     * **Tab 4 — 🔍 瞬态慢放 & 🎹 88 键触控钢琴**：支持 `±20ms` 瞬态截取、原样短促/1.5秒延音/慢放拉伸，以及专为手机优化的**“顶部 88 键全局缩略导航条 + 底部大尺寸可滑动触控弹奏琴键”**。

## 三、 如何打包生成 `.apk` 安装包？

### 方式 1：在 Windows 下直接双击纯 CMD 脚本打包（推荐，无需 WSL2）

1. 将完整压缩包解压到任意目录（例如 `E:\AI_Project\Audio_Studio_Pro`）。
2. 进入 `android_version` 文件夹，直接双击运行 **`build_apk_windows_cmd.bat`**（或 `build_apk_windows_wsl.bat`）。
3. 脚本会在纯 Windows CMD 窗口中自动执行以下 4 步（首次运行需下载便携版 JDK 17 与 Gradle/SDK 组件，耗时约 5~10 分钟，后续再次打包仅需数十秒）：
   - `[1/4]` 自动检测或下载便携版 OpenJDK 17 到 `.win_android_env\jdk17`
   - `[2/4]` 自动配置 Android SDK 与官方授权文件到 `.win_android_env\android-sdk`
   - `[3/4]` 自动下载 Gradle 8.4 并生成 Chaquopy (`Python 3 + NumPy`) 安卓工程
   - `[4/4]` 自动编译生成 **`android_version\bin\AudioStudioPro_v1.1_debug.apk`** 并自动打开输出文件夹！

### 方式 2：使用 GitHub Actions 云端全自动打包

项目根目录已配置好 `.github/workflows/build_android_apk.yml`：
1. 将项目推送到你的 GitHub 仓库后，点击仓库顶部的 **Actions** 标签页。
2. 选择 **Build Android APK (Audio Studio Pro v1.1)** 工作流并点击 **Run workflow**，编译完成后在底部 **Artifacts** 区域直接下载 `.apk`。

## 四、 在 Windows 电脑端直接预览安卓横屏界面

如果你想先在电脑上直接体验 Kivy 横屏手机版界面，可在 CMD 中运行：
```cmd
pip install kivy numpy sounddevice soundfile
python android_version\main.py
```
