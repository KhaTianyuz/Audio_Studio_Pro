#!/usr/bin/env bash
# ============================================================================
# Audio Studio Pro v1.1 — Ubuntu / WSL2 本地一键打包 Android APK 脚本
# ============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================================================"
echo "  Audio Studio Pro v1.1 — Android APK 本地一键交叉编译脚本 (Kivy + NumPy)"
echo "============================================================================"
echo ""

# 1. 安装 Ubuntu / WSL2 编译依赖与内置中文字体
echo "[1/4] 正在检查并安装 Ubuntu / WSL2 编译依赖库与中文字体..."
sudo apt-get update
sudo apt-get install -y \
    build-essential git zip unzip openjdk-17-jdk python3-dev python3-pip python3-venv \
    autoconf libtool pkg-config zlib1g-dev libncurses5-dev libncursesw5-dev \
    libtinfo5 cmake libffi-dev libssl-dev automake libltdl-dev \
    fonts-droid-fallback

# 2. 同步图标、免责声明与开源字体到 android_version 目录
echo ""
echo "[2/4] 正在同步应用图标、免责声明与内置中文字体..."
mkdir -p "$SCRIPT_DIR/assets/fonts"
if [ -f "$SCRIPT_DIR/../assets/app_icon.png" ]; then
    cp -f "$SCRIPT_DIR/../assets/app_icon.png" "$SCRIPT_DIR/assets/app_icon.png"
fi
if [ -f "$SCRIPT_DIR/../DISCLAIMER.md" ]; then
    cp -f "$SCRIPT_DIR/../DISCLAIMER.md" "$SCRIPT_DIR/DISCLAIMER.md"
fi
if [ -f "$SCRIPT_DIR/../LICENSE" ]; then
    cp -f "$SCRIPT_DIR/../LICENSE" "$SCRIPT_DIR/LICENSE"
fi
if [ -f "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf" ]; then
    cp -f "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf" "$SCRIPT_DIR/assets/fonts/DroidSansFallback.ttf"
    echo "  -> 已嵌入开源中文字体: assets/fonts/DroidSansFallback.ttf"
fi

# 3. 创建独立虚拟环境并安装 Buildozer 与 Cython (使用清华镜像加速并带官方源回退)
echo ""
echo "[3/4] 正在配置 Python 编译虚拟环境与 Buildozer..."
VENV_DIR="$HOME/.venvs/audiostudio_apk_env"
python3 -m venv "$VENV_DIR"
source "$VENV_DIR/bin/activate"

python -m pip install --upgrade pip setuptools wheel \
    -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn || \
    python -m pip install --upgrade pip setuptools wheel

python -m pip install "cython==0.29.36" buildozer virtualenv \
    -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn || \
    python -m pip install "cython==0.29.36" buildozer virtualenv

export JAVA_HOME="/usr/lib/jvm/java-17-openjdk-amd64"
export PATH="$JAVA_HOME/bin:$VENV_DIR/bin:$PATH"

# 4. 执行 Buildozer 打包生成 APK
echo ""
echo "[4/4] 正在启动 Buildozer 编译 Android APK (首次运行将自动下载 Android SDK/NDK，请耐心等待)..."
buildozer -v android debug

echo ""
echo "============================================================================"
echo "  [编译完成] APK 安装包已生成在以下路径："
ls -lh "$SCRIPT_DIR"/bin/*.apk
echo "  您可以将该 .apk 文件发送到安卓手机直接点击安装！"
echo "============================================================================"
