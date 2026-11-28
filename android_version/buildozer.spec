[app]

# (str) 应用显示名称
title = Audio Studio Pro

# (str) 应用包名标识
package.name = audiostudiopro

# (str) 应用域名反转前缀 (最终包名: org.khatianyuz.audiostudiopro)
package.domain = org.khatianyuz

# (str) 源代码所在目录 (当前目录 android_version)
source.dir = .

# (list) 打包进 APK 的文件后缀 (包含中文字体、图标、免责声明与协议)
source.include_exts = py,png,jpg,ico,kv,atlas,ttf,otf,ttc,md,txt,json,wav

# (str) 软件版本号 (对应 Audio Studio Pro v1.1)
version = 1.1.0

# (list) Python 依赖包 (采用纯 NumPy DSP 架构，无需编译极易报错的 scipy)
requirements = python3,kivy==2.3.0,numpy,pyjnius,android

# (str) 强制横屏工作台模式 (landscape)
orientation = landscape

# (bool) 全屏沉浸式工作台模式
fullscreen = 1

# (str) 应用图标与启动画面
icon.filename = %(source.dir)s/assets/app_icon.png
presplash.filename = %(source.dir)s/assets/app_icon.png
presplash.color = #0B0F19

# (list) Android 权限声明 (手机麦克风拾音、音频文件读写、防息屏)
android.permissions = RECORD_AUDIO,READ_EXTERNAL_STORAGE,WRITE_EXTERNAL_STORAGE,READ_MEDIA_AUDIO,MODIFY_AUDIO_SETTINGS,WAKE_LOCK

# (int) 目标 Android API 级别 (Android 13 / 14 兼容)
android.api = 33

# (int) 最低支持的 Android API 级别 (Android 7.0+)
android.minapi = 24

# (str) 指定稳定的 Android NDK 版本
android.ndk = 25b

# (bool) 自动接受 Android SDK 许可证
android.accept_sdk_license = True

# (list) 目标手机 CPU 架构 (主流 64 位与 32 位安卓手机全覆盖)
android.archs = arm64-v8a, armeabi-v7a

# (bool) 允许备份应用数据
android.allow_backup = True

# (str) python-for-android 引导后端
p4a.bootstrap = sdl2
p4a.branch = master

[buildozer]

# (int) 日志级别 (2 = 详细调试输出)
log_level = 2

# (int) 以 root 权限运行时的警告提示
warn_on_root = 0
