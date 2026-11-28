#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audio Studio Pro v1.1 — Android 移动端全功能移植版 (Kivy OpenGL + 纯 NumPy DSP 引擎)
====================================================================================
架构特点：
1. 强制横屏专业工作台布局 (Landscape Workbench)，100% 继承桌面版 v1.1 核心功能：
   - 0.25x ~ 2.0x 倍速播放（含「保音高」开关）与 -12 ~ +12 半音升降调（含「变调不变速」开关）
   - 实时 FFT 频谱分析（32 ~ 8192 窗长补零平滑、对数/线性频率轴、C0~C8 音名标尺、暂停留图）
   - 0 / 1 / 2 / 3 个主音波峰实时寻峰标注（#1 金黄、#2 青绿、#3 粉紫）
   - 触控可拖拽 10 段曲线均衡器 (Stateful WOLA EQ) 与 4 组经典预设
   - 三模式函数波合成器（模式 A 泛音包络触控绘制 + 5 种乐器预设 / 模式 B 多振荡器 / 模式 C 数学公式 f(x)）
   - 实时重采样预览与离线导出（支持 1ch / 2ch / 5.1 环绕声 6ch / 7.1 环绕声 8ch 及 120Hz 二阶巴特沃斯 LFE 低通）
   - 双源录音与实时分析：「手机麦克风实时拾音 (Android AudioRecord)」+「软件内部播放内录 (Internal Bus Loopback)」
   - 瞬态声音截取（±10ms~100ms）、原样/1.5秒延音/2x~20x 相位声码器慢放、88 键全局缩略条 + 可滑动触控弹奏钢琴键盘
   - 首次启动免责声明与第三方开源协议确认弹窗 (GNU AGPL v3.0)
2. 零 SciPy 依赖：所有滤波、PCHIP 保形插值、寻峰、重采样、WAV/FLAC 编码均由纯 NumPy 向量化实现，
   确保通过 Buildozer / python-for-android 在 ARM64 安卓手机上 100% 稳定编译与高帧率运行。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

# 尝试加载可选桌面端音频库（用于电脑端直接预览调试 Kivy 界面）
try:
    import sounddevice as sd
    HAS_SOUNDDEVICE = True
except Exception:
    sd = None
    HAS_SOUNDDEVICE = False

try:
    import soundfile as sf
    HAS_SOUNDFILE = True
except Exception:
    sf = None
    HAS_SOUNDFILE = False


# ===========================================================================
# 0. 全局常量与预设定义 (与桌面版 v1.1 完全对齐)
# ===========================================================================

APP_VERSION = "v1.1"
APP_TITLE = f"Audio Studio Pro {APP_VERSION} (Android)"
GITHUB_REPO_URL = "https://github.com/KhaTianyuz/Audio_Studio_Pro"

MIN_PLOT_FREQ_HZ = 15.0
MAX_PLOT_FREQ_HZ = 22000.0
MIN_PLOT_DB = -100.0
MAX_PLOT_DB = 0.0

NOTE_NAMES_12 = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
DEFAULT_EQ_FREQS = [31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0]
FFT_WINDOW_SIZES = ["32", "64", "128", "256", "512", "1024", "2048", "4096", "8192"]

PLAYBACK_SPEED_OPTIONS: List[Tuple[str, float]] = [
    ("0.25x 极慢", 0.25),
    ("0.50x 慢速", 0.50),
    ("0.75x 稍慢", 0.75),
    ("1.00x 原速", 1.00),
    ("1.25x 稍快", 1.25),
    ("1.50x 快速", 1.50),
    ("2.00x 倍速", 2.00),
]

PEAK_COUNT_OPTIONS: List[Tuple[str, int]] = [
    ("0个(关)", 0),
    ("1个主音", 1),
    ("2个主音", 2),
    ("3个主音", 3),
]

# 波峰标注与钢琴高亮前 3 名配色（#1 金黄、#2 青绿、#3 粉紫）
PEAK_RANK_COLORS_HEX = ["#FBBF24", "#2DD4BF", "#F472B6"]
PEAK_RANK_COLORS_RGBA = [
    (0.984, 0.749, 0.141, 1.0),  # #FBBF24 金黄
    (0.176, 0.831, 0.749, 1.0),  # #2DD4BF 青绿
    (0.957, 0.447, 0.714, 1.0),  # #F472B6 粉紫
]


def generate_full_piano_notes_c0_to_c8() -> List[Tuple[str, float]]:
    """返回从 C0 (MIDI 12, 16.35Hz) 到 C8 (MIDI 108, 4186.01Hz) 的全部音符及频率"""
    notes: List[Tuple[str, float]] = []
    for midi in range(12, 109):
        note_name = NOTE_NAMES_12[midi % 12]
        octave = (midi // 12) - 1
        freq = 440.0 * (2.0 ** ((midi - 69) / 12.0))
        notes.append((f"{note_name}{octave} ({freq:.1f}Hz)", round(freq, 2)))
    return notes


FULL_PIANO_NOTES_LIST = generate_full_piano_notes_c0_to_c8()


@dataclass
class OscillatorItem:
    """单个自定义振荡器配置项"""
    enabled: bool = True
    waveform: str = "sine"  # sine, square, triangle, sawtooth, custom, noise
    freq_hz: float = 440.0
    gain_db: float = -12.0
    phase_deg: float = 0.0
    formula: str = "sin(x)"


@dataclass
class AppPresetConfig:
    """支持导入/导出的全局预设数据"""
    version: str = "1.5"
    name: str = "Custom Mobile Preset"
    eq_enabled: bool = True
    eq_points: List[List[float]] = field(
        default_factory=lambda: [[f, 0.0] for f in DEFAULT_EQ_FREQS]
    )
    synth_mode: str = "harmonic_curve"  # harmonic_curve, multi_osc, custom_formula
    fundamental_hz: float = 261.63
    num_harmonics: int = 24
    base_waveform: str = "sine"
    custom_formula: str = "sin(x) + 0.35*sin(2*x) + 0.15*cos(3*x)"
    harmonic_curve_points: List[List[float]] = field(
        default_factory=lambda: [
            [32.7, -45.0],
            [65.4, -25.0],
            [130.8, -12.0],
            [261.6, -3.0],
            [523.3, -6.0],
            [1046.5, -12.0],
            [2093.0, -20.0],
            [4186.0, -32.0],
            [8372.0, -50.0],
            [16744.0, -72.0],
        ]
    )
    oscillators: List[Dict] = field(
        default_factory=lambda: [
            asdict(OscillatorItem(True, "sine", 440.0, -10.0, 0.0, "sin(x)")),
            asdict(OscillatorItem(False, "triangle", 880.0, -18.0, 0.0, "sin(x)")),
            asdict(OscillatorItem(False, "custom", 660.0, -20.0, 0.0, "sin(x) + 0.3*sin(3*x)")),
        ]
    )
    resample_live_enabled: bool = False
    target_sample_rate: int = 44100
    target_bit_depth: int = 16
    target_channels: int = 2
    peak_annotation_count: int = 1
    bpm_capture_enabled: bool = False
    bpm_value: float = 60.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "AppPresetConfig":
        data = json.loads(text)
        valid_keys = {k for k in cls.__dataclass_fields__.keys()}
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)


INSTRUMENT_ENVELOPE_PRESETS: Dict[str, List[List[float]]] = {
    "小提琴": [
        [32.7, -50.0], [65.4, -35.0], [130.8, -15.0], [261.6, -5.0],
        [523.3, -2.0], [1046.5, -5.0], [2093.0, -8.0], [3100.0, -4.0],
        [6000.0, -22.0], [16000.0, -68.0],
    ],
    "单簧管": [
        [32.7, -55.0], [65.4, -30.0], [130.8, -15.0], [261.6, -2.0],
        [523.3, -22.0], [784.9, -4.0], [1046.5, -26.0], [1308.1, -8.0],
        [4186.0, -35.0], [16000.0, -75.0],
    ],
    "长笛": [
        [32.7, -60.0], [65.4, -40.0], [130.8, -20.0], [261.6, -2.0],
        [523.3, -4.0], [1046.5, -18.0], [2093.0, -36.0], [4186.0, -54.0],
        [8372.0, -70.0], [16000.0, -78.0],
    ],
    "铜管小号": [
        [32.7, -55.0], [65.4, -35.0], [130.8, -18.0], [261.6, -8.0],
        [523.3, -5.0], [1046.5, -1.0], [2093.0, -3.0], [4186.0, -14.0],
        [8372.0, -36.0], [16000.0, -65.0],
    ],
    "管风琴": [
        [16.35, -18.0], [32.7, -10.0], [65.4, -5.0], [130.8, -3.0],
        [261.6, -2.0], [523.3, -3.0], [1046.5, -5.0], [2093.0, -9.0],
        [4186.0, -16.0], [16000.0, -55.0],
    ],
}

EQ_CURVE_PRESETS: Dict[str, List[List[float]]] = {
    "平坦原声": [[f, 0.0] for f in DEFAULT_EQ_FREQS],
    "低音增强": [
        [31.0, 9.0], [62.0, 7.5], [125.0, 4.5], [250.0, 1.5], [500.0, 0.0],
        [1000.0, 0.0], [2000.0, 0.5], [4000.0, 1.0], [8000.0, 1.5], [16000.0, 1.5],
    ],
    "人声清晰": [
        [31.0, -4.0], [62.0, -2.5], [125.0, -1.0], [250.0, 1.0], [500.0, 3.0],
        [1000.0, 4.5], [2000.0, 5.0], [4000.0, 3.0], [8000.0, 0.5], [16000.0, -1.5],
    ],
    "摇滚现场": [
        [31.0, 6.0], [62.0, 5.0], [125.0, 2.5], [250.0, -1.5], [500.0, -3.0],
        [1000.0, -1.5], [2000.0, 2.0], [4000.0, 4.5], [8000.0, 6.0], [16000.0, 6.5],
    ],
}


# ===========================================================================
# 1. 跨平台路径、存储目录与免责声明管理
# ===========================================================================

def is_android_platform() -> bool:
    return "ANDROID_ARGUMENT" in os.environ or "ANDROID_BOOTLOGO" in os.environ


def get_app_root_dir() -> Path:
    return Path(__file__).resolve().parent


def get_writable_data_dir() -> Path:
    """获取安卓或桌面端可写配置与输出目录"""
    if is_android_platform():
        try:
            from android.storage import app_storage_path, primary_external_storage_path  # type: ignore
            ext = Path(primary_external_storage_path()) / "Music" / "AudioStudioPro"
            ext.mkdir(parents=True, exist_ok=True)
            return ext
        except Exception:
            pass
        fallback = Path("/sdcard/Music/AudioStudioPro")
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
        except Exception:
            pass
    local_out = get_app_root_dir() / "AudioStudio_Output"
    local_out.mkdir(parents=True, exist_ok=True)
    return local_out


def get_disclaimer_state_path() -> Path:
    if is_android_platform():
        try:
            from android.storage import app_storage_path  # type: ignore
            p = Path(app_storage_path()) / ".audio_studio_pro_disclaimer_v1_1.json"
            return p
        except Exception:
            pass
    return get_writable_data_dir() / ".audio_studio_pro_disclaimer_v1_1.json"


DEFAULT_DISCLAIMER_TEXT = """# 免责声明、开源合规与第三方组件声明 (Disclaimer & Open-Source Notice)

欢迎使用 **Audio Studio Pro v1.1 (Android 移动版)**。在使用本软件前，请仔细阅读以下条款：

1. **软件性质与许可协议**
   本软件基于 **GNU Affero General Public License v3.0 (AGPL-3.0)** 开源发布。您可以自由使用、修改和分发本软件，但任何修改版本或网络服务衍生版本必须以相同 AGPL-3.0 协议开源并保留原作者版权与免责声明。
   官方开源仓库：https://github.com/KhaTianyuz/Audio_Studio_Pro

2. **听力保护与音频设备安全警告（重要）**
   本软件具备高增益曲线均衡器 (±24dB)、多振荡器叠加、数学公式发声、瞬态延音及多声道导出功能。
   - 在调节均衡器大幅增益、切换自定义数学公式或开启手机麦克风实时拾音前，**请务必先将手机/耳机音量调至较低水平（建议 20%~30%）**，并避免手机扬声器直接靠近麦克风产生正反馈啸叫。
   - 开发者不对因操作不当、音量过高、啸叫或极高频/极低频测试信号造成的听力损伤、耳机振膜损坏或扬声器硬件故障承担任何责任。

3. **录音与版权合规声明**
   本软件提供的「手机麦克风拾音」、「软件内部播放内录」与「重采样/环绕声导出」功能仅供个人声学研究、乐器练习、音频工程学习与合法授权素材处理使用。请勿将本软件用于录制、传播受版权保护的商业音乐或侵犯他人隐私。因用户录制或分发行为引发的一切法律责任由用户自行承担。

4. **无担保声明 (AS-IS)**
   本软件按“原样 (AS-IS)”提供，不附带任何明示或暗示的担保（包括但不限于适销性、特定用途适用性及不侵权担保）。

5. **第三方开源组件致谢**
   - Kivy (MIT License) — 跨平台 OpenGL ES 2.0 触控图形界面框架
   - NumPy (BSD 3-Clause License) — 高性能多维数组与快速傅里叶变换计算库
   - Pyjnius / Python-for-Android (MIT License) — Android 原生 AudioTrack / AudioRecord / MediaCodec 桥接组件
"""


def load_disclaimer_markdown() -> str:
    candidates = [
        get_app_root_dir() / "DISCLAIMER.md",
        get_app_root_dir().parent / "DISCLAIMER.md",
    ]
    for c in candidates:
        if c.is_file():
            try:
                return c.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                pass
    return DEFAULT_DISCLAIMER_TEXT


def is_disclaimer_accepted() -> bool:
    st = get_disclaimer_state_path()
    if not st.is_file():
        return False
    try:
        data = json.loads(st.read_text(encoding="utf-8"))
        return bool(data.get("accepted", False))
    except Exception:
        return False


def save_disclaimer_accepted() -> None:
    st = get_disclaimer_state_path()
    try:
        st.parent.mkdir(parents=True, exist_ok=True)
        st.write_text(
            json.dumps(
                {
                    "accepted": True,
                    "version": APP_VERSION,
                    "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


# ===========================================================================
# 2. 纯 NumPy 科学计算替代层 (彻底消除安卓端 SciPy 编译依赖)
# ===========================================================================

class PureNumpySciPyReplacement:
    """
    提供与桌面版 scipy.interpolate.PchipInterpolator、scipy.signal.find_peaks、
    scipy.signal.butter、scipy.signal.sosfilt、scipy.signal.resample_poly 及
    scipy.io.wavfile 完全等效的纯 NumPy 向量化实现。
    """

    @staticmethod
    def pchip_interpolate(x: np.ndarray, y: np.ndarray, x_new: np.ndarray) -> np.ndarray:
        """Fritsch-Carlson 单调三次 Hermite 插值 (PCHIP)，严格防止曲线过冲振荡"""
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        x_new = np.asarray(x_new, dtype=np.float64)
        n = len(x)
        if n == 0:
            return np.zeros_like(x_new)
        if n == 1:
            return np.full_like(x_new, y[0])
        if n == 2:
            return np.interp(x_new, x, y)

        h = np.diff(x)
        delta = np.diff(y) / np.maximum(h, 1e-12)
        d = np.zeros(n, dtype=np.float64)

        # 内部节点斜率计算 (Fritsch-Carlson 加权调和平均)
        for k in range(1, n - 1):
            if delta[k - 1] * delta[k] <= 0.0:
                d[k] = 0.0
            else:
                w1 = 2.0 * h[k] + h[k - 1]
                w2 = h[k] + 2.0 * h[k - 1]
                d[k] = (w1 + w2) / (w1 / delta[k - 1] + w2 / delta[k])

        # 端点斜率
        d0 = ((2.0 * h[0] + h[1]) * delta[0] - h[0] * delta[1]) / (h[0] + h[1])
        if d0 * delta[0] <= 0.0:
            d0 = 0.0
        elif (delta[0] * delta[1] <= 0.0) and (abs(d0) > abs(3.0 * delta[0])):
            d0 = 3.0 * delta[0]
        d[0] = d0

        dn = ((2.0 * h[-1] + h[-2]) * delta[-1] - h[-1] * delta[-2]) / (h[-1] + h[-2])
        if dn * delta[-1] <= 0.0:
            dn = 0.0
        elif (delta[-1] * delta[-2] <= 0.0) and (abs(dn) > abs(3.0 * delta[-1])):
            dn = 3.0 * delta[-1]
        d[-1] = dn

        # 分段三次 Hermite 求值
        x_clamped = np.clip(x_new, x[0], x[-1])
        idx = np.searchsorted(x, x_clamped, side="right") - 1
        idx = np.clip(idx, 0, n - 2)

        hk = h[idx]
        s = (x_clamped - x[idx]) / np.maximum(hk, 1e-12)
        s2 = s * s
        s3 = s2 * s

        h00 = 2.0 * s3 - 3.0 * s2 + 1.0
        h10 = s3 - 2.0 * s2 + s
        h01 = -2.0 * s3 + 3.0 * s2
        h11 = s3 - s2

        y_out = h00 * y[idx] + h10 * hk * d[idx] + h01 * y[idx + 1] + h11 * hk * d[idx + 1]
        y_out = np.where(x_new <= x[0], y[0], y_out)
        y_out = np.where(x_new >= x[-1], y[-1], y_out)
        return y_out

    @staticmethod
    def find_peaks_with_prominence(
        v_db: np.ndarray, min_height: float = -78.0, min_prominence: float = 1.2
    ) -> np.ndarray:
        """纯 NumPy 局部极大值与局部突出度寻峰"""
        n = len(v_db)
        if n < 3:
            return np.array([], dtype=int)
        cond = (v_db[1:-1] > v_db[:-2]) & (v_db[1:-1] >= v_db[2:]) & (v_db[1:-1] >= min_height)
        cand_indices = np.nonzero(cond)[0] + 1
        if len(cand_indices) == 0:
            return np.array([], dtype=int)

        kept: List[int] = []
        radius = 12
        for idx in cand_indices:
            left_slice = v_db[max(0, idx - radius) : idx]
            right_slice = v_db[idx + 1 : min(n, idx + radius + 1)]
            left_min = float(np.min(left_slice)) if len(left_slice) > 0 else float(v_db[idx] - min_prominence)
            right_min = float(np.min(right_slice)) if len(right_slice) > 0 else float(v_db[idx] - min_prominence)
            prom = float(v_db[idx]) - max(left_min, right_min)
            if prom >= min_prominence:
                kept.append(int(idx))
        return np.array(kept, dtype=int)

    @staticmethod
    def butterworth_2nd_lowpass_sos(fc_hz: float, sample_rate: float) -> np.ndarray:
        """解析计算二阶巴特沃斯低通滤波器 (Q = 1/sqrt(2)) 的 SOS 系数矩阵"""
        sr_d = max(8000.0, float(sample_rate))
        fc = max(10.0, min(float(fc_hz), sr_d * 0.45))
        w0 = 2.0 * math.pi * fc / sr_d
        cos_w0 = math.cos(w0)
        sin_w0 = math.sin(w0)
        alpha = sin_w0 / math.sqrt(2.0)

        b0 = (1.0 - cos_w0) * 0.5
        b1 = 1.0 - cos_w0
        b2 = (1.0 - cos_w0) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
        inv_a0 = 1.0 / a0
        return np.array(
            [[b0 * inv_a0, b1 * inv_a0, b2 * inv_a0, 1.0, a1 * inv_a0, a2 * inv_a0]],
            dtype=np.float64,
        )

    @staticmethod
    def eval_sos_freq_response(sos: np.ndarray, n_fft: int) -> np.ndarray:
        """向量化计算任意级联 SOS 滤波器在 rfft 频率网格上的复数频率响应 H(e^{jw})"""
        n_bins = n_fft // 2 + 1
        w = np.linspace(0.0, np.pi, n_bins, dtype=np.float64)
        zm1 = np.exp(-1j * w)
        zm2 = zm1 * zm1
        H = np.ones(n_bins, dtype=np.complex128)
        for row in sos:
            b0, b1, b2, a0, a1, a2 = row
            if abs(b0 - 1.0) < 1e-12 and abs(b1) < 1e-12 and abs(b2) < 1e-12 and abs(a1) < 1e-12 and abs(a2) < 1e-12:
                continue
            num = b0 + b1 * zm1 + b2 * zm2
            den = a0 + a1 * zm1 + a2 * zm2
            H *= num / np.where(np.abs(den) < 1e-12, 1e-12, den)
        return H

    @staticmethod
    def resample_fft_poly(audio: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
        """纯 NumPy 高精度频域 Sinc 重采样（支持多声道与任意采样率转换）"""
        if orig_sr == target_sr or audio.size == 0:
            return audio.astype(np.float32)
        was_1d = audio.ndim == 1
        work = audio[:, None].astype(np.float64) if was_1d else audio.astype(np.float64)
        n_in, n_ch = work.shape
        n_out = max(1, int(round(n_in * float(target_sr) / float(orig_sr))))
        if n_in < 8 or n_out < 8:
            x_old = np.linspace(0.0, 1.0, n_in)
            x_new = np.linspace(0.0, 1.0, n_out)
            out = np.column_stack([np.interp(x_new, x_old, work[:, ch]) for ch in range(n_ch)])
            return (out[:, 0] if was_1d else out).astype(np.float32)

        # 对长音频分块带重叠进行 FFT 重采样，避免单次超大 FFT 占用过多手机内存
        chunk_in = 65536
        if n_in <= chunk_in:
            spec = np.fft.rfft(work, axis=0)
            n_bins_in = spec.shape[0]
            n_bins_out = n_out // 2 + 1
            spec_out = np.zeros((n_bins_out, n_ch), dtype=np.complex128)
            copy_bins = min(n_bins_in, n_bins_out)
            # 施加平滑抗混叠滚降窗
            spec_out[:copy_bins] = spec[:copy_bins]
            if copy_bins > 16:
                taper = np.linspace(1.0, 0.0, 8)[:, None]
                spec_out[copy_bins - 8 : copy_bins] *= taper
            out = np.fft.irfft(spec_out, n=n_out, axis=0) * (float(n_out) / float(n_in))
            return (out[:, 0] if was_1d else out).astype(np.float32)

        # 大文件线性+抗混叠低通重采样
        if target_sr < orig_sr:
            fc = 0.45 * float(target_sr)
            sos_aa = PureNumpySciPyReplacement.butterworth_2nd_lowpass_sos(fc, orig_sr)
            H_aa = PureNumpySciPyReplacement.eval_sos_freq_response(sos_aa, 4096)
            work = PureNumpySciPyReplacement.fft_convolve_multichannel(work, H_aa, 4096)

        x_old = np.linspace(0.0, float(n_in - 1), n_out, dtype=np.float64)
        i0 = np.clip(x_old.astype(np.int64), 0, max(0, n_in - 2))
        frac = (x_old - i0)[:, None]
        out = (1.0 - frac) * work[i0] + frac * work[i0 + 1]
        return (out[:, 0] if was_1d else out).astype(np.float32)

    @staticmethod
    def fft_convolve_multichannel(work: np.ndarray, H_freq: np.ndarray, n_fft: int = 4096) -> np.ndarray:
        """使用重叠保留/重叠相加快速频域滤波处理长多声道数组"""
        was_1d = work.ndim == 1
        arr = work[:, None] if was_1d else work
        n_samples, n_ch = arr.shape
        block_len = n_fft // 2
        out = np.zeros((n_samples + n_fft, n_ch), dtype=np.float64)
        H_col = H_freq[:, None]
        pos = 0
        while pos < n_samples:
            chunk = arr[pos : pos + block_len]
            spec = np.fft.rfft(chunk, n=n_fft, axis=0)
            filt = np.fft.irfft(spec * H_col, n=n_fft, axis=0)
            out[pos : pos + n_fft] += filt
            pos += block_len
        res = out[:n_samples]
        return res[:, 0] if was_1d else res


# ===========================================================================
# 3. 原生多格式音频读写与 Android MediaCodec 硬件解码引擎
# ===========================================================================

class UniversalAudioFormatConverter:
    """
    跨平台（Android + Windows + Linux）全自动音频解码与多声道 WAV/FLAC 导出引擎：
    - 原生支持 8 / 16 / 24 / 32-bit PCM 与 32-bit Float WAV 读写（支持 1~8 声道 5.1/7.1）
    - 原生支持 16 / 24-bit 无损 FLAC 编码导出
    - 在 Android 端自动调用系统级 MediaExtractor + MediaCodec 或 FFmpeg 解码 MP3/FLAC/AAC/M4A/OGG
    """

    @staticmethod
    def read_wav_pure_numpy(wav_path: str) -> Tuple[np.ndarray, int]:
        """不依赖 scipy.io.wavfile 的纯 Python + NumPy 多声道 WAV 读取器（支持 8/16/24/32-bit PCM 与 IEEE Float）"""
        with open(wav_path, "rb") as f:
            riff = f.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                raise ValueError("非标准 RIFF WAVE 文件")

            audio_format = 1
            num_channels = 2
            sample_rate = 44100
            bits_per_sample = 16
            data_bytes = b""

            while True:
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                chunk_id = hdr[:4]
                chunk_size = struct.unpack("<I", hdr[4:8])[0]
                if chunk_id == b"fmt ":
                    fmt_data = f.read(chunk_size)
                    if chunk_size >= 16:
                        audio_format, num_channels, sample_rate, _, _, bits_per_sample = struct.unpack(
                            "<HHIIHH", fmt_data[:16]
                        )
                        # WAVE_FORMAT_EXTENSIBLE (0xFFFE)
                        if audio_format == 0xFFFE and chunk_size >= 40:
                            sub_format = struct.unpack("<H", fmt_data[24:26])[0]
                            audio_format = sub_format
                elif chunk_id == b"data":
                    data_bytes = f.read(chunk_size)
                    break
                else:
                    f.seek(chunk_size, 1)
                if chunk_size % 2 == 1:
                    f.seek(1, 1)

        if not data_bytes:
            raise ValueError("WAV 文件不包含有效的音频数据块")

        if audio_format == 3 and bits_per_sample == 32:
            raw = np.frombuffer(data_bytes, dtype="<f4").astype(np.float32)
        elif bits_per_sample == 8:
            u8 = np.frombuffer(data_bytes, dtype=np.uint8)
            raw = (u8.astype(np.float32) - 128.0) / 128.0
        elif bits_per_sample == 16:
            i16 = np.frombuffer(data_bytes, dtype="<i2")
            raw = i16.astype(np.float32) / 32768.0
        elif bits_per_sample == 24:
            n_samples = len(data_bytes) // 3
            b_view = np.frombuffer(data_bytes[: n_samples * 3], dtype=np.uint8).reshape(n_samples, 3)
            padded = np.zeros((n_samples, 4), dtype=np.uint8)
            padded[:, 1:4] = b_view
            i32 = padded.view("<i4").reshape(-1)
            raw = i32.astype(np.float32) / 2147483648.0
        elif bits_per_sample == 32:
            i32 = np.frombuffer(data_bytes, dtype="<i4")
            raw = i32.astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"不支持的 WAV 位深: {bits_per_sample}-bit")

        n_frames = len(raw) // max(1, num_channels)
        frames = raw[: n_frames * num_channels].reshape(n_frames, num_channels)
        return UniversalAudioFormatConverter._normalize_stereo(frames), int(sample_rate)

    @staticmethod
    def write_wav_pure_numpy(
        output_path: str, audio: np.ndarray, sr: int, bit_depth: int = 16
    ) -> None:
        """支持 1~8 声道 (含 5.1/7.1) 及 8/16/24/32-bit 的纯 NumPy WAV 写入器"""
        clipped = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
        if clipped.ndim == 1:
            clipped = clipped[:, None]
        n_frames, n_ch = clipped.shape
        sr_int = int(max(8000, sr))

        if bit_depth == 8:
            pcm = np.round((clipped + 1.0) * 127.5).astype(np.uint8)
            raw_bytes = pcm.tobytes()
            samp_width = 1
        elif bit_depth == 24:
            pcm32 = np.round(clipped * 8388607.0).astype("<i4")
            b_arr = np.frombuffer(pcm32.tobytes(), dtype=np.uint8).reshape(-1, 4)[:, :3]
            raw_bytes = b_arr.tobytes()
            samp_width = 3
        else:
            pcm16 = np.round(clipped * 32767.0).astype("<i2")
            raw_bytes = pcm16.tobytes()
            samp_width = 2

        with wave.open(output_path, "wb") as wf:
            wf.setnchannels(n_ch)
            wf.setsampwidth(samp_width)
            wf.setframerate(sr_int)
            wf.writeframes(raw_bytes)

    @staticmethod
    def _downmix_multichannel_to_stereo(flat_arr: np.ndarray, channels: int) -> np.ndarray:
        if channels <= 1:
            return np.column_stack([flat_arr, flat_arr]).astype(np.float32)
        n_frames = len(flat_arr) // channels
        if n_frames <= 0:
            return np.zeros((0, 2), dtype=np.float32)
        frames = flat_arr[: n_frames * channels].reshape(n_frames, channels).astype(np.float32)
        if channels == 2:
            return frames
        c_mix = np.float32(0.70710678)
        l = frames[:, 0].copy()
        r = frames[:, 1].copy()
        if channels == 3:
            l += c_mix * frames[:, 2]
            r += c_mix * frames[:, 2]
        elif channels == 4:
            l += c_mix * frames[:, 2]
            r += c_mix * frames[:, 3]
        elif channels == 5:
            l += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 4])
            r += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 4])
        elif channels == 6:
            # ITU-R BS.775 5.1 下混
            l += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 4])
            r += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 5])
        elif channels >= 7:
            l += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 4] + frames[:, 6])
            r += c_mix * (frames[:, 2] + frames[:, 3] + frames[:, 5] + frames[:, min(7, channels - 1)])
        peak = float(np.max(np.abs(np.column_stack([l, r])))) if n_frames > 0 else 0.0
        if peak > 0.99:
            scale = np.float32(0.98 / peak)
            l *= scale
            r *= scale
        return np.column_stack([l, r]).astype(np.float32)

    @staticmethod
    def _normalize_stereo(data: np.ndarray) -> np.ndarray:
        audio = np.asarray(data, dtype=np.float32)
        max_val = float(np.max(np.abs(audio))) if audio.size > 0 else 0.0
        if max_val > 1.05:
            audio = audio / max_val
        if audio.ndim == 1:
            audio = np.column_stack([audio, audio])
        elif audio.shape[1] == 1:
            audio = np.column_stack([audio[:, 0], audio[:, 0]])
        elif audio.shape[1] > 2:
            audio = UniversalAudioFormatConverter._downmix_multichannel_to_stereo(
                audio.reshape(-1), audio.shape[1]
            )
        return np.clip(audio, -1.0, 1.0).astype(np.float32)

    @staticmethod
    def _decode_android_mediacodec(file_path: str) -> Optional[Tuple[np.ndarray, int]]:
        """在 Android 上调用原生硬件解码器 MediaExtractor + MediaCodec 解码 MP3/AAC/M4A/FLAC/OGG"""
        if not is_android_platform():
            return None
        try:
            from jnius import autoclass  # type: ignore

            MediaExtractor = autoclass("android.media.MediaExtractor")
            MediaCodec = autoclass("android.media.MediaCodec")
            MediaFormat = autoclass("android.media.MediaFormat")
            BufferInfo = autoclass("android.media.MediaCodec$BufferInfo")

            extractor = MediaExtractor()
            extractor.setDataSource(file_path)
            num_tracks = extractor.getTrackCount()
            audio_track_idx = -1
            fmt = None
            mime = ""
            for i in range(num_tracks):
                t_fmt = extractor.getTrackFormat(i)
                t_mime = t_fmt.getString(MediaFormat.KEY_MIME)
                if t_mime and t_mime.startswith("audio/"):
                    audio_track_idx = i
                    fmt = t_fmt
                    mime = t_mime
                    break

            if audio_track_idx < 0 or fmt is None:
                extractor.release()
                return None

            extractor.selectTrack(audio_track_idx)
            sample_rate = int(fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE))
            channels = int(fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT))

            codec = MediaCodec.createDecoderByType(mime)
            codec.configure(fmt, None, None, 0)
            codec.start()

            info = BufferInfo()
            input_eos = False
            output_eos = False
            pcm_chunks: List[bytes] = []
            timeout_us = 10000

            while not output_eos:
                if not input_eos:
                    in_idx = codec.dequeueInputBuffer(timeout_us)
                    if in_idx >= 0:
                        in_buf = codec.getInputBuffer(in_idx)
                        sample_size = extractor.readSampleData(in_buf, 0)
                        if sample_size < 0:
                            codec.queueInputBuffer(
                                in_idx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM
                            )
                            input_eos = True
                        else:
                            pts = extractor.getSampleTime()
                            codec.queueInputBuffer(in_idx, 0, sample_size, pts, 0)
                            extractor.advance()

                out_idx = codec.dequeueOutputBuffer(info, timeout_us)
                if out_idx >= 0:
                    if info.size > 0:
                        out_buf = codec.getOutputBuffer(out_idx)
                        out_buf.position(info.offset)
                        out_buf.limit(info.offset + info.size)
                        raw_arr = bytearray(info.size)
                        out_buf.get(raw_arr)
                        pcm_chunks.append(bytes(raw_arr))
                    codec.releaseOutputBuffer(out_idx, False)
                    if (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0:
                        output_eos = True
                elif out_idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED:
                    new_fmt = codec.getOutputFormat()
                    sample_rate = int(new_fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE))
                    channels = int(new_fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT))

            codec.stop()
            codec.release()
            extractor.release()

            if not pcm_chunks:
                return None
            all_bytes = b"".join(pcm_chunks)
            pcm_i16 = np.frombuffer(all_bytes, dtype="<i2").astype(np.float32) / 32768.0
            stereo = UniversalAudioFormatConverter._downmix_multichannel_to_stereo(pcm_i16, max(1, channels))
            return stereo, sample_rate
        except Exception:
            return None

    @staticmethod
    def load_and_auto_convert_to_wav(file_path: str) -> Tuple[np.ndarray, int, str]:
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"找不到音频文件: {file_path}")

        src_path = Path(file_path).resolve()
        ext = src_path.suffix.lower()

        if ext == ".wav":
            try:
                audio, sr = UniversalAudioFormatConverter.read_wav_pure_numpy(str(src_path))
                return audio, sr, str(src_path)
            except Exception:
                pass

        # 1. Android MediaCodec 原生硬件解码
        mc_res = UniversalAudioFormatConverter._decode_android_mediacodec(str(src_path))
        if mc_res is not None:
            audio, sr = mc_res
            out_wav = get_writable_data_dir() / (src_path.stem + "_converted.wav")
            try:
                UniversalAudioFormatConverter.write_wav_pure_numpy(str(out_wav), audio, sr, 16)
            except Exception:
                pass
            return audio, sr, str(out_wav)

        # 2. soundfile 解码回退
        if HAS_SOUNDFILE:
            try:
                data, sr = sf.read(str(src_path), dtype="float32", always_2d=True)
                audio = UniversalAudioFormatConverter._normalize_stereo(data)
                return audio, int(sr), str(src_path)
            except Exception:
                pass

        # 3. 系统 ffmpeg 回退
        ffmpeg_bin = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
        if ffmpeg_bin:
            import subprocess
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_wav = tmp.name
            try:
                proc = subprocess.run(
                    [ffmpeg_bin, "-y", "-i", str(src_path), "-vn", "-acodec", "pcm_s16le", tmp_wav],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )
                if proc.returncode == 0 and os.path.exists(tmp_wav):
                    audio, sr = UniversalAudioFormatConverter.read_wav_pure_numpy(tmp_wav)
                    return audio, sr, str(src_path)
            finally:
                if os.path.exists(tmp_wav):
                    try:
                        os.remove(tmp_wav)
                    except OSError:
                        pass

        # 4. 最后尝试直接按 WAV 解析
        audio, sr = UniversalAudioFormatConverter.read_wav_pure_numpy(str(src_path))
        return audio, sr, str(src_path)

    @staticmethod
    def _crc8_flac(data: bytes) -> int:
        crc = 0
        for b in data:
            crc ^= b
            for _ in range(8):
                crc = ((crc << 1) ^ 0x07) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
        return crc

    _FLAC_CRC16_TABLE: Optional[List[int]] = None

    @staticmethod
    def _crc16_flac(data: bytes) -> int:
        if UniversalAudioFormatConverter._FLAC_CRC16_TABLE is None:
            tbl: List[int] = []
            for i in range(256):
                c = i << 8
                for _ in range(8):
                    c = ((c << 1) ^ 0x8005) & 0xFFFF if (c & 0x8000) else (c << 1) & 0xFFFF
                tbl.append(c)
            UniversalAudioFormatConverter._FLAC_CRC16_TABLE = tbl
        table = UniversalAudioFormatConverter._FLAC_CRC16_TABLE
        crc = 0
        for b in data:
            crc = ((crc << 8) & 0xFFFF) ^ table[((crc >> 8) ^ b) & 0xFF]
        return crc

    @staticmethod
    def _encode_flac_utf8_int(val: int) -> bytes:
        if val < 0x80:
            return bytes([val])
        elif val < 0x800:
            return bytes([0xC0 | (val >> 6), 0x80 | (val & 0x3F)])
        elif val < 0x10000:
            return bytes([0xE0 | (val >> 12), 0x80 | ((val >> 6) & 0x3F), 0x80 | (val & 0x3F)])
        elif val < 0x200000:
            return bytes([
                0xF0 | (val >> 18),
                0x80 | ((val >> 12) & 0x3F),
                0x80 | ((val >> 6) & 0x3F),
                0x80 | (val & 0x3F),
            ])
        return bytes([
            0xF8 | (val >> 24),
            0x80 | ((val >> 18) & 0x3F),
            0x80 | ((val >> 12) & 0x3F),
            0x80 | ((val >> 6) & 0x3F),
            0x80 | (val & 0x3F),
        ])

    @staticmethod
    def write_flac_pure_numpy(
        output_path: str, audio: np.ndarray, sr: int, bit_depth: int = 16
    ) -> None:
        bps = 24 if bit_depth >= 24 else 16
        arr = np.asarray(audio, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr[:, None]
        n_frames, n_ch = arr.shape
        n_ch = min(2, max(1, n_ch))
        arr = np.clip(arr[:, :n_ch], -1.0, 1.0)
        if bps == 16:
            pcm = np.round(arr * 32767.0).astype(np.int16)
        else:
            pcm = np.round(arr * 8388607.0).astype(np.int32)

        block_size = 4096
        st = bytearray(34)
        st[0:2] = block_size.to_bytes(2, "big")
        st[2:4] = block_size.to_bytes(2, "big")
        packed64 = (
            ((int(sr) & 0xFFFFF) << 44)
            | (((n_ch - 1) & 0x7) << 41)
            | (((bps - 1) & 0x1F) << 36)
            | (n_frames & 0xFFFFFFFFF)
        )
        st[10:18] = packed64.to_bytes(8, "big")

        ch_assign = 0 if n_ch == 1 else 1
        bps_code = 0b100 if bps == 16 else 0b110

        with open(output_path, "wb") as fh:
            fh.write(bytes([0x66, 0x4C, 0x61, 0x43, 0x80, 0x00, 0x00, 0x22]))
            fh.write(st)

            frame_idx = 0
            for start in range(0, n_frames, block_size):
                chunk = pcm[start : start + block_size]
                cur_len = chunk.shape[0]
                hdr = bytearray([0xFF, 0xF8])
                hdr.append((0b0111 << 4) | 0b0000)
                hdr.append((ch_assign << 4) | (bps_code << 1) | 0)
                hdr.extend(UniversalAudioFormatConverter._encode_flac_utf8_int(frame_idx))
                hdr.extend((cur_len - 1).to_bytes(2, "big"))
                hdr.append(UniversalAudioFormatConverter._crc8_flac(hdr))

                frame_buf = bytearray(hdr)
                for ch in range(n_ch):
                    frame_buf.append(0x02)
                    col = chunk[:, ch]
                    if bps == 16:
                        frame_buf.extend(col.astype(">i2").tobytes())
                    else:
                        be4 = col.astype(">i4").tobytes()
                        b24 = np.frombuffer(be4, dtype=np.uint8).reshape(-1, 4)[:, 1:4].tobytes()
                        frame_buf.extend(b24)

                f_crc16 = UniversalAudioFormatConverter._crc16_flac(frame_buf)
                frame_buf.extend(f_crc16.to_bytes(2, "big"))
                fh.write(frame_buf)
                frame_idx += 1

    @staticmethod
    def export_and_convert_audio(
        audio_data: np.ndarray,
        orig_sr: int,
        output_path: str,
        target_sr: int = 44100,
        target_bit_depth: int = 16,
        target_channels: int = 2,
    ) -> str:
        effective_sr = int(orig_sr) if int(target_sr) <= 0 else int(target_sr)
        processed = AudioDSPEngine.offline_resample(
            audio_data, orig_sr, effective_sr, target_bit_depth, target_channels
        )
        ext = os.path.splitext(output_path)[1].lower()
        if ext == ".flac" and target_channels <= 2:
            UniversalAudioFormatConverter.write_flac_pure_numpy(
                output_path, processed, effective_sr, target_bit_depth
            )
            return output_path
        if not ext or ext != ".wav":
            output_path = str(Path(output_path).with_suffix(".wav"))
        UniversalAudioFormatConverter.write_wav_pure_numpy(
            output_path, processed, effective_sr, target_bit_depth
        )
        return output_path

    @staticmethod
    def generate_demo_polyphonic_track(sample_rate: int = 44100, duration_sec: float = 12.0) -> Tuple[np.ndarray, int]:
        """生成一首内置立体声多声部泛音演示曲（卡农进行 + 旋律主音 + 低音伴奏），方便手机安装后一键体验全部功能"""
        n_total = int(sample_rate * duration_sec)
        t = np.arange(n_total, dtype=np.float64) / float(sample_rate)
        left = np.zeros(n_total, dtype=np.float64)
        right = np.zeros(n_total, dtype=np.float64)

        # 卡农经典八小节和弦与主旋律 (C4-G3-A3-E3-F3-C3-F3-G3 + 高音旋律)
        events = [
            # (start_s, dur_s, melody_midi, bass_midi, third_midi)
            (0.0, 1.5, 76, 48, 60),  # E5, C3, C4
            (1.5, 1.5, 74, 43, 59),  # D5, G2, B3
            (3.0, 1.5, 72, 45, 60),  # C5, A2, C4
            (4.5, 1.5, 71, 40, 55),  # B4, E2, G3
            (6.0, 1.5, 69, 41, 57),  # A4, F2, A3
            (7.5, 1.5, 67, 36, 52),  # G4, C2, E3
            (9.0, 1.5, 69, 41, 57),  # A4, F2, A3
            (10.5, 1.5, 71, 43, 59), # B4, G2, B3
        ]

        for start_s, dur_s, m_midi, b_midi, t_midi in events:
            i0 = int(start_s * sample_rate)
            i1 = min(n_total, int((start_s + dur_s) * sample_rate))
            if i1 <= i0:
                continue
            lt = np.arange(i1 - i0, dtype=np.float64) / float(sample_rate)
            env_m = np.exp(-1.8 * lt) * (1.0 - np.exp(-80.0 * lt))
            env_b = np.exp(-1.2 * lt) * (1.0 - np.exp(-60.0 * lt))

            fm = 440.0 * (2.0 ** ((m_midi - 69) / 12.0))
            fb = 440.0 * (2.0 ** ((b_midi - 69) / 12.0))
            ft = 440.0 * (2.0 ** ((t_midi - 69) / 12.0))

            mel = (
                0.45 * np.sin(2.0 * np.pi * fm * lt)
                + 0.16 * np.sin(2.0 * np.pi * 2.0 * fm * lt)
                + 0.07 * np.sin(2.0 * np.pi * 3.0 * fm * lt)
            ) * env_m
            bass = (
                0.30 * np.sin(2.0 * np.pi * fb * lt)
                + 0.12 * np.sin(2.0 * np.pi * 2.0 * fb * lt)
            ) * env_b
            harm = 0.20 * np.sin(2.0 * np.pi * ft * lt) * env_b

            left[i0:i1] += mel * 0.90 + bass * 0.85 + harm * 0.65
            right[i0:i1] += mel * 0.80 + bass * 0.85 + harm * 0.95

        stereo = np.column_stack([left, right])
        peak = float(np.max(np.abs(stereo)))
        if peak > 1e-6:
            stereo *= 0.82 / peak
        return stereo.astype(np.float32), sample_rate


# ===========================================================================
# 4. 64-bit 曲线均衡器与核心 DSP 引擎 (纯 NumPy 向量化高速实现)
# ===========================================================================

class StatefulOverlapAddEQ:
    """
    64-bit 双精度 10 段级联 RBJ Biquad 参量均衡器（支持重叠相加连续块滤波，零 SciPy 依赖）：
    - 当均衡器处于 0dB 平坦状态时执行 100% 比特级直通；
    - 当频段增益非零时，使用精确 RBJ 二阶节传递函数结合 50% Hann 窗重叠相加或状态连续滤波。
    """

    ISO_FREQS = np.array(DEFAULT_EQ_FREQS, dtype=np.float64)

    def __init__(self, block_size: int = 2048, channels: int = 2) -> None:
        self.block_size = block_size
        self.channels = channels
        self._tail = np.zeros((0, channels), dtype=np.float64)

    def reset(self) -> None:
        self._tail = np.zeros((0, self.channels), dtype=np.float64)

    @classmethod
    def build_sos_matrix(cls, sample_rate: int, eq_points: List[List[float]]) -> Tuple[np.ndarray, float]:
        band_gains_db = AudioDSPEngine.evaluate_smooth_curve_db(
            eq_points, cls.ISO_FREQS, min_db=-24.0, max_db=24.0
        )
        max_boost = float(np.max(band_gains_db))
        headroom_db = -(max_boost - 1.5) * 0.75 if max_boost > 1.5 else 0.0
        pre_gain = float(10.0 ** (headroom_db / 20.0))

        sr_d = float(max(8000, int(sample_rate)))
        sos = np.zeros((len(cls.ISO_FREQS), 6), dtype=np.float64)
        sos[:, 0] = 1.0
        sos[:, 3] = 1.0

        Q = 1.00
        for i, (f0, db) in enumerate(zip(cls.ISO_FREQS, band_gains_db)):
            if abs(float(db)) < 0.03 or f0 >= sr_d * 0.475:
                continue
            A = 10.0 ** (float(db) / 40.0)
            w0 = 2.0 * math.pi * float(f0) / sr_d
            cos_w0 = math.cos(w0)
            sin_w0 = math.sin(w0)
            alpha = sin_w0 / (2.0 * Q)

            b0 = 1.0 + alpha * A
            b1 = -2.0 * cos_w0
            b2 = 1.0 - alpha * A
            a0 = 1.0 + alpha / A
            a1 = -2.0 * cos_w0
            a2 = 1.0 - alpha / A
            inv_a0 = 1.0 / a0
            sos[i] = [b0 * inv_a0, b1 * inv_a0, b2 * inv_a0, 1.0, a1 * inv_a0, a2 * inv_a0]
        return sos, pre_gain

    def process_block(
        self,
        audio_block: np.ndarray,
        sample_rate: int,
        eq_points: List[List[float]],
    ) -> np.ndarray:
        if audio_block.size == 0 or not eq_points:
            return audio_block

        max_abs_pt = max((abs(float(p[1])) for p in eq_points), default=0.0)
        if max_abs_pt < 0.05:
            self.reset()
            return audio_block

        was_1d = audio_block.ndim == 1
        work = audio_block[:, None].astype(np.float64) if was_1d else audio_block.astype(np.float64)
        n_frames, n_ch = work.shape

        sos, pre_gain = self.build_sos_matrix(sample_rate, eq_points)
        n_fft = max(2048, 2 ** int(math.ceil(math.log2(max(256, n_frames * 2)))))
        H = PureNumpySciPyReplacement.eval_sos_freq_response(sos, n_fft) * pre_gain

        spec = np.fft.rfft(work, n=n_fft, axis=0)
        full_ir = np.fft.irfft(spec * H[:, None], n=n_fft, axis=0)

        out = full_ir[:n_frames].copy()
        if self._tail.shape[0] > 0 and self._tail.shape[1] == n_ch:
            overlap = min(n_frames, self._tail.shape[0])
            out[:overlap] += self._tail[:overlap]

        rem = full_ir[n_frames:]
        if self._tail.shape[0] > n_frames and self._tail.shape[1] == n_ch:
            rem_tail_len = self._tail.shape[0] - n_frames
            rem[:rem_tail_len] += self._tail[n_frames:]
        self._tail = rem

        out_f32 = out.astype(np.float32)
        if float(np.max(np.abs(out_f32))) > 0.985:
            out_f32 = AudioDSPEngine.soft_knee_limiter(out_f32, threshold=0.88)
        return out_f32[:, 0] if was_1d else out_f32


class AudioDSPEngine:
    """
    核心 DSP 引擎（与桌面版 v1.1 算法完全一致，纯 NumPy 无 SciPy 依赖）：
    - 实时 WSOLA 变速与半音升降调（-12 ~ +12 半音，支持「保音高」与「变调不变速」）
    - 离线整曲升降调与 5.1/7.1 环绕声上混（含 120Hz 二阶巴特沃斯 LFE 低通与 ITU-R BS.1770 峰值防护）
    - 实时 FFT 频谱、0~3 主音寻峰、88 键钢琴发声、三模式函数波合成、瞬态延音与相位声码器慢放
    """

    NOTE_NAMES = NOTE_NAMES_12
    _DEFAULT_WSOLA_STATE: Dict[str, int] = {}

    @staticmethod
    def soft_knee_limiter(audio: np.ndarray, threshold: float = 0.80) -> np.ndarray:
        abs_x = np.abs(audio)
        over_mask = abs_x > threshold
        if not np.any(over_mask):
            return audio
        out = audio.copy()
        headroom = 0.99 - threshold
        excess = (abs_x[over_mask] - threshold) / max(1e-4, headroom)
        compressed = threshold + headroom * np.tanh(excess)
        out[over_mask] = np.sign(audio[over_mask]) * compressed
        return out.astype(np.float32)

    @staticmethod
    def freq_to_midi(freq_hz: float) -> int:
        if freq_hz <= 14.0 or not np.isfinite(freq_hz):
            return -1
        return int(round(69.0 + 12.0 * math.log2(freq_hz / 440.0)))

    @staticmethod
    def midi_to_note_name(midi: int) -> str:
        if midi < 0 or midi > 127:
            return "--"
        note = AudioDSPEngine.NOTE_NAMES[midi % 12]
        octave = (midi // 12) - 1
        return f"{note}{octave}"

    @staticmethod
    def freq_to_note_name(freq_hz: float) -> str:
        return AudioDSPEngine.midi_to_note_name(AudioDSPEngine.freq_to_midi(freq_hz))

    @staticmethod
    def extract_variable_speed_block(
        audio_buffer: np.ndarray,
        play_cursor: int,
        out_frames: int,
        speed: float = 1.0,
        keep_pitch: bool = True,
        wsola_state: Optional[Dict[str, int]] = None,
        pitch_semitones: int = 0,
        pitch_keep_speed: bool = True,
    ) -> Tuple[np.ndarray, int]:
        state = AudioDSPEngine._DEFAULT_WSOLA_STATE if wsola_state is None else wsola_state
        total_len = audio_buffer.shape[0]
        if total_len == 0 or play_cursor >= total_len:
            state.clear()
            return np.zeros((out_frames, 2), dtype=np.float32), 0

        spd = max(0.1, min(4.0, float(speed)))
        semi = max(-12, min(12, int(pitch_semitones)))
        semi_ratio = 2.0 ** (float(semi) / 12.0)

        r_tempo = spd if pitch_keep_speed else (spd * semi_ratio)
        r_pitch = semi_ratio if keep_pitch else (spd * semi_ratio)

        if abs(r_tempo - 1.0) < 1e-4 and abs(r_pitch - 1.0) < 1e-4:
            take = min(out_frames, total_len - play_cursor)
            block = np.zeros((out_frames, 2), dtype=np.float32)
            block[:take] = audio_buffer[play_cursor : play_cursor + take]
            next_cur = play_cursor + take
            if next_cur >= total_len:
                next_cur = 0
                state.clear()
            else:
                state["read_head"] = next_cur
                state["expected_cursor"] = next_cur
                state["buf_len"] = total_len
            return block, next_cur

        nominal_advance = max(1, int(round(out_frames * r_tempo)))
        next_cur = play_cursor + nominal_advance

        if abs(r_tempo - r_pitch) < 1e-4:
            idx_float = play_cursor + np.arange(out_frames, dtype=np.float64) * r_pitch
            valid_mask = idx_float < (total_len - 1)
            idx_clamped = np.clip(idx_float, 0.0, max(0.0, float(total_len - 2)))
            idx0 = idx_clamped.astype(np.int64)
            frac = (idx_clamped - idx0).astype(np.float32)[:, None]
            out = (1.0 - frac) * audio_buffer[idx0] + frac * audio_buffer[idx0 + 1]
            out[~valid_mask] = 0.0
            if next_cur >= total_len:
                next_cur = 0
            state.clear()
            return out.astype(np.float32), next_cur

        int_frames = max(32, int(round(out_frames * r_pitch)))
        if (
            state.get("expected_cursor") == play_cursor
            and state.get("buf_len") == total_len
            and 0 <= state.get("read_head", -1) < total_len
        ):
            read_a = int(state["read_head"])
        else:
            read_a = play_cursor

        grain_a = np.zeros((int_frames, 2), dtype=np.float32)
        take_a = min(int_frames, total_len - read_a)
        if take_a > 0:
            grain_a[:take_a] = audio_buffer[read_a : read_a + take_a]

        target_next_cur = min(total_len, next_cur)
        if target_next_cur >= total_len:
            state.clear()
            if int_frames == out_frames:
                return grain_a, 0
            x_idx = np.linspace(0.0, float(int_frames - 1), out_frames, dtype=np.float64)
            i0 = np.clip(x_idx.astype(np.int64), 0, max(0, int_frames - 2))
            fr = (x_idx - i0).astype(np.float32)[:, None]
            res_end = (1.0 - fr) * grain_a[i0] + fr * grain_a[i0 + 1]
            return res_end.astype(np.float32), 0

        xfade_len = min(int_frames, target_next_cur)
        if xfade_len < 32:
            state["read_head"] = target_next_cur
            state["expected_cursor"] = target_next_cur
            state["buf_len"] = total_len
            if int_frames == out_frames:
                return grain_a, target_next_cur
            x_idx = np.linspace(0.0, float(int_frames - 1), out_frames, dtype=np.float64)
            i0 = np.clip(x_idx.astype(np.int64), 0, max(0, int_frames - 2))
            fr = (x_idx - i0).astype(np.float32)[:, None]
            res_short = (1.0 - fr) * grain_a[i0] + fr * grain_a[i0 + 1]
            return res_short.astype(np.float32), target_next_cur

        search_radius = min(512, xfade_len // 3)
        min_end_b = max(xfade_len, target_next_cur - search_radius)
        max_end_b = min(total_len, target_next_cur + search_radius)

        best_end_b = target_next_cur
        if max_end_b > min_end_b and take_a >= int_frames:
            cmp_len = min(512, xfade_len // 2)
            rel_offset = (xfade_len - cmp_len) // 2
            a_start = int_frames - xfade_len + rel_offset
            ref_seg = grain_a[a_start : a_start + cmp_len, 0]
            if float(np.dot(ref_seg, ref_seg)) > 1e-8:
                col0 = audio_buffer[:, 0]
                s_start = min_end_b - xfade_len + rel_offset
                s_end = max_end_b - xfade_len + rel_offset + cmp_len
                search_slice = col0[s_start:s_end]
                if len(search_slice) >= len(ref_seg):
                    corrs = np.correlate(search_slice, ref_seg, mode="valid")
                    offsets = np.arange(len(corrs), dtype=np.float32) + (min_end_b - target_next_cur)
                    window_bias = 1.0 - 0.12 * (np.abs(offsets) / max(1.0, float(search_radius)))
                    weighted_corrs = np.where(corrs > 0, corrs * window_bias, corrs)
                    best_end_b = min_end_b + int(np.argmax(weighted_corrs))

        out_int = grain_a.copy()
        grain_b_tail = audio_buffer[best_end_b - xfade_len : best_end_b]

        theta = np.linspace(0.0, 0.5 * np.pi, xfade_len, dtype=np.float32)[:, None]
        w_a = np.cos(theta) ** 2
        w_b = np.sin(theta) ** 2
        out_int[int_frames - xfade_len :] = grain_a[int_frames - xfade_len :] * w_a + grain_b_tail * w_b

        if int_frames == out_frames:
            out = out_int
        else:
            x_idx = np.linspace(0.0, float(int_frames - 1), out_frames, dtype=np.float64)
            i0 = np.clip(x_idx.astype(np.int64), 0, max(0, int_frames - 2))
            fr = (x_idx - i0).astype(np.float32)[:, None]
            out = (1.0 - fr) * out_int[i0] + fr * out_int[i0 + 1]

        if next_cur >= total_len:
            next_cur = 0
            state.clear()
        else:
            state["read_head"] = best_end_b
            state["expected_cursor"] = next_cur
            state["buf_len"] = total_len

        return out.astype(np.float32), next_cur

    @staticmethod
    def apply_pitch_shift_offline(
        audio_data: np.ndarray,
        pitch_semitones: int = 0,
        pitch_keep_speed: bool = True,
    ) -> np.ndarray:
        semi = max(-12, min(12, int(pitch_semitones)))
        if semi == 0 or audio_data is None or audio_data.size == 0:
            return audio_data
        work = audio_data.astype(np.float32)
        if work.ndim == 1:
            work = np.column_stack([work, work])
        in_frames = work.shape[0]
        if in_frames < 8:
            return work
        semi_ratio = 2.0 ** (float(semi) / 12.0)
        if not pitch_keep_speed:
            out_len = max(4, int(round(in_frames / semi_ratio)))
            x_idx = np.linspace(0.0, float(in_frames - 1), out_len, dtype=np.float64)
            i0 = np.clip(x_idx.astype(np.int64), 0, max(0, in_frames - 2))
            fr = (x_idx - i0).astype(np.float32)[:, None]
            return ((1.0 - fr) * work[i0] + fr * work[i0 + 1]).astype(np.float32)

        chunk_sz = 2048
        cur = 0
        w_state: Dict[str, int] = {}
        chunks: List[np.ndarray] = []
        total_out = 0
        while total_out < in_frames:
            need = min(chunk_sz, in_frames - total_out)
            blk, next_c = AudioDSPEngine.extract_variable_speed_block(
                work,
                play_cursor=cur,
                out_frames=need,
                speed=1.0,
                keep_pitch=True,
                wsola_state=w_state,
                pitch_semitones=semi,
                pitch_keep_speed=True,
            )
            chunks.append(blk[:need])
            total_out += need
            if next_c == 0 and cur > 0:
                break
            cur = next_c
        if not chunks:
            return work
        res = np.vstack(chunks)
        if res.shape[0] < in_frames:
            pad = np.zeros((in_frames - res.shape[0], 2), dtype=np.float32)
            res = np.vstack([res, pad])
        return res[:in_frames].astype(np.float32)

    @staticmethod
    def synthesize_piano_key_note(
        midi_note: int, sample_rate: int = 44100, duration_sec: float = 0.85
    ) -> np.ndarray:
        freq_hz = 440.0 * (2.0 ** ((midi_note - 69) / 12.0))
        n_samples = max(1024, int(round(duration_sec * sample_rate)))
        t = np.arange(n_samples, dtype=np.float64) / float(sample_rate)

        harmonics = [
            (1, 1.00, 3.2),
            (2, 0.45, 4.5),
            (3, 0.22, 6.0),
            (4, 0.12, 8.0),
            (5, 0.06, 10.0),
            (6, 0.03, 12.0),
        ]
        sig = np.zeros(n_samples, dtype=np.float64)
        nyquist = sample_rate * 0.46
        for k, amp, decay_rate in harmonics:
            fk = k * freq_hz
            if fk < nyquist:
                env_k = np.exp(-decay_rate * t)
                sig += amp * env_k * np.sin(2.0 * np.pi * fk * t)

        attack = min(n_samples // 10, max(16, int(0.005 * sample_rate)))
        release = min(n_samples // 5, max(32, int(0.050 * sample_rate)))
        sig[:attack] *= np.linspace(0.0, 1.0, attack)
        sig[-release:] *= np.linspace(1.0, 0.0, release)

        peak = float(np.max(np.abs(sig)))
        if peak > 1e-6:
            sig *= 0.80 / peak
        return np.column_stack([sig, sig]).astype(np.float32)

    @staticmethod
    def find_top_n_spectral_peaks(
        freqs: np.ndarray,
        mag_db: np.ndarray,
        top_n: int = 3,
        min_db: float = -78.0,
        min_semitone_sep: float = 1.15,
    ) -> List[Dict[str, object]]:
        if top_n <= 0:
            return []
        valid_mask = (freqs >= MIN_PLOT_FREQ_HZ) & (freqs <= MAX_PLOT_FREQ_HZ)
        if not np.any(valid_mask):
            return []

        v_freqs = freqs[valid_mask]
        v_db = mag_db[valid_mask]
        if len(v_db) < 3:
            return []

        peak_indices = PureNumpySciPyReplacement.find_peaks_with_prominence(
            v_db, min_height=min_db, min_prominence=1.2
        )
        if len(peak_indices) == 0:
            max_i = int(np.argmax(v_db))
            if v_db[max_i] >= min_db:
                peak_indices = np.array([max_i], dtype=int)
            else:
                return []

        sorted_order = np.argsort(v_db[peak_indices])[::-1]
        sorted_indices = peak_indices[sorted_order]

        selected: List[Dict[str, object]] = []
        for idx in sorted_indices:
            if 0 < idx < len(v_db) - 1:
                y0, y1, y2 = float(v_db[idx - 1]), float(v_db[idx]), float(v_db[idx + 1])
                denom = y0 - 2.0 * y1 + y2
                if abs(denom) > 1e-9:
                    delta = float(np.clip(0.5 * (y0 - y2) / denom, -0.5, 0.5))
                    df = float(v_freqs[idx + 1] - v_freqs[idx])
                    true_f = float(v_freqs[idx]) + delta * df
                    true_db = y1 - 0.25 * (y0 - y2) * delta
                else:
                    true_f = float(v_freqs[idx])
                    true_db = y1
            else:
                true_f = float(v_freqs[idx])
                true_db = float(v_db[idx])

            if true_db < min_db or true_f < MIN_PLOT_FREQ_HZ:
                continue

            too_close = False
            for existing in selected:
                ex_f = float(existing["freq_hz"])
                semitone_diff = abs(12.0 * math.log2(true_f / ex_f))
                if semitone_diff < min_semitone_sep:
                    too_close = True
                    break
            if too_close:
                continue

            rank = len(selected) + 1
            midi_num = AudioDSPEngine.freq_to_midi(true_f)
            selected.append(
                {
                    "rank": rank,
                    "freq_hz": round(true_f, 2),
                    "mag_db": round(true_db, 1),
                    "note": AudioDSPEngine.midi_to_note_name(midi_num),
                    "midi": midi_num,
                    "amp_linear": float(10.0 ** (true_db / 20.0)),
                }
            )
            if len(selected) >= top_n:
                break

        return selected

    @staticmethod
    def build_raw_snippet_playback(snippet: np.ndarray, sample_rate: int) -> np.ndarray:
        if snippet.size == 0:
            return np.zeros((1024, 2), dtype=np.float32)
        work = snippet.astype(np.float32).copy()
        if work.ndim == 1:
            work = np.column_stack([work, work])

        n = work.shape[0]
        fade_len = min(n // 4, max(8, int(0.002 * sample_rate)))
        if fade_len > 1:
            fade_in = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, fade_len))).astype(np.float32)[:, None]
            fade_out = fade_in[::-1]
            work[:fade_len] *= fade_in
            work[-fade_len:] *= fade_out
        return np.clip(work, -0.98, 0.98)

    @staticmethod
    def build_sustain_playback(
        snippet: np.ndarray,
        sample_rate: int,
        duration_sec: float = 1.5,
        top_peaks: Optional[List[Dict[str, object]]] = None,
        use_harmonic_resynthesis: bool = False,
    ) -> np.ndarray:
        target_len = max(1024, int(round(duration_sec * sample_rate)))
        if snippet.size == 0:
            return np.zeros((target_len, 2), dtype=np.float32)

        work = snippet.astype(np.float32)
        if work.ndim == 1:
            work = np.column_stack([work, work])

        if use_harmonic_resynthesis and top_peaks:
            t = np.arange(target_len, dtype=np.float64) / float(sample_rate)
            sig = np.zeros(target_len, dtype=np.float64)
            for p in top_peaks:
                f_hz = float(p["freq_hz"])
                amp = float(p["amp_linear"])
                sig += amp * np.sin(2.0 * np.pi * f_hz * t)
            peak = float(np.max(np.abs(sig)))
            if peak > 1e-6:
                sig = sig * (0.85 / peak)
            out = np.column_stack([sig, sig]).astype(np.float32)
        else:
            win_len = work.shape[0]
            if win_len < 64:
                reps = int(math.ceil(64.0 / max(1, win_len)))
                work = np.tile(work, (reps, 1))
                win_len = work.shape[0]

            hop = max(16, win_len // 2)
            hanning = np.hanning(win_len).astype(np.float32)[:, None]
            windowed_grain = work * hanning

            out = np.zeros((target_len + win_len, 2), dtype=np.float32)
            pos = 0
            while pos < target_len:
                out[pos : pos + win_len] += windowed_grain
                pos += hop
            out = out[:target_len]

            peak = float(np.max(np.abs(out)))
            orig_peak = float(np.max(np.abs(work)))
            if peak > 1e-6:
                out *= min(0.90, max(0.35, orig_peak)) / peak

        attack = min(target_len // 4, int(0.025 * sample_rate))
        release = min(target_len // 3, int(0.080 * sample_rate))
        if attack > 1:
            out[:attack] *= np.linspace(0.0, 1.0, attack, dtype=np.float32)[:, None]
        if release > 1:
            out[-release:] *= np.linspace(1.0, 0.0, release, dtype=np.float32)[:, None]

        return np.clip(out, -0.98, 0.98).astype(np.float32)

    @staticmethod
    def build_time_stretched_playback(
        snippet: np.ndarray,
        sample_rate: int,
        stretch_factor: float = 10.0,
        keep_pitch: bool = True,
    ) -> np.ndarray:
        if snippet.size == 0:
            return np.zeros((1024, 2), dtype=np.float32)

        work = snippet.astype(np.float32)
        if work.ndim == 1:
            work = np.column_stack([work, work])

        factor = max(1.0, min(50.0, float(stretch_factor)))
        n_in = work.shape[0]
        n_out = max(64, int(round(n_in * factor)))

        if not keep_pitch or n_in < 128:
            x_old = np.linspace(0.0, 1.0, n_in)
            x_new = np.linspace(0.0, 1.0, n_out)
            out = np.zeros((n_out, 2), dtype=np.float32)
            for ch in range(2):
                out[:, ch] = np.interp(x_new, x_old, work[:, ch]).astype(np.float32)
        else:
            n_fft = min(512, max(64, 2 ** int(math.log2(n_in // 2))))
            hop_in = max(8, n_fft // 4)
            out_channels = []
            win = np.hanning(n_fft)

            for ch in range(2):
                sig = work[:, ch].astype(np.float64)
                frames = []
                for start in range(0, max(1, len(sig) - n_fft + 1), hop_in):
                    frames.append(np.fft.rfft(sig[start : start + n_fft] * win))
                if len(frames) < 2:
                    out_ch = AudioDSPEngine.build_sustain_playback(
                        work[:, ch], sample_rate, duration_sec=n_out / float(sample_rate)
                    )[:, 0]
                    out_channels.append(out_ch)
                    continue

                stft_mat = np.array(frames)
                n_stft_frames, n_bins = stft_mat.shape
                time_steps = np.linspace(0, n_stft_frames - 1, int(round(n_stft_frames * factor)))

                omega = 2.0 * np.pi * hop_in * np.arange(n_bins) / float(n_fft)
                phase_acc = np.angle(stft_mat[0]).copy()
                y_out = np.zeros(len(time_steps) * hop_in + n_fft, dtype=np.float64)

                for i, step in enumerate(time_steps):
                    idx0 = min(int(math.floor(step)), n_stft_frames - 1)
                    idx1 = min(idx0 + 1, n_stft_frames - 1)
                    frac = step - idx0

                    mag = (1.0 - frac) * np.abs(stft_mat[idx0]) + frac * np.abs(stft_mat[idx1])
                    dphi = np.angle(stft_mat[idx1]) - np.angle(stft_mat[idx0]) - omega
                    dphi = (dphi + np.pi) % (2.0 * np.pi) - np.pi
                    phase_acc += omega + dphi

                    synth_spec = mag * np.exp(1j * phase_acc)
                    grain = np.fft.irfft(synth_spec, n=n_fft) * win
                    pos = i * hop_in
                    y_out[pos : pos + n_fft] += grain

                peak = float(np.max(np.abs(y_out)))
                orig_peak = float(np.max(np.abs(sig)))
                if peak > 1e-6:
                    y_out *= max(0.35, orig_peak) / peak
                out_channels.append(y_out.astype(np.float32))

            min_len = min(len(out_channels[0]), len(out_channels[1]))
            out = np.column_stack([out_channels[0][:min_len], out_channels[1][:min_len]])

        fade = min(out.shape[0] // 6, int(0.015 * sample_rate))
        if fade > 1:
            out[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)[:, None]
            out[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)[:, None]
        return np.clip(out, -0.98, 0.98).astype(np.float32)

    @staticmethod
    def compute_fft_spectrum_db(
        audio_chunk: np.ndarray, sample_rate: int, fft_size: int = 4096
    ) -> Tuple[np.ndarray, np.ndarray, Dict[str, float]]:
        win_len = max(16, int(fft_size))
        n_fft = max(win_len, 2048)

        if audio_chunk.size == 0:
            freqs = np.linspace(0, sample_rate / 2.0, n_fft // 2 + 1)
            mag_db = np.full_like(freqs, -100.0)
            return freqs, mag_db, {
                "peak_freq_hz": 0.0,
                "peak_db": -100.0,
                "rms_db": -100.0,
                "centroid_hz": 0.0,
            }

        mono = np.mean(audio_chunk, axis=1) if audio_chunk.ndim > 1 else audio_chunk
        if len(mono) >= win_len:
            frame = mono[-win_len:].astype(np.float64)
        else:
            frame = np.zeros(win_len, dtype=np.float64)
            frame[-len(mono) :] = mono

        rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2)) + 1e-12)
        rms_db = float(np.clip(20.0 * math.log10(rms), -100.0, 6.0))

        window = np.hanning(win_len)
        win_sum = np.sum(window)
        spectrum = np.fft.rfft(frame * window, n=n_fft)
        mag_linear = (2.0 * np.abs(spectrum)) / (win_sum + 1e-12)
        mag_linear[0] /= 2.0

        mag_db = 20.0 * np.log10(np.maximum(mag_linear, 1e-5))
        mag_db = np.clip(mag_db, -100.0, 12.0)
        freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sample_rate))

        valid_mask = freqs >= MIN_PLOT_FREQ_HZ
        if np.any(valid_mask):
            valid_freqs = freqs[valid_mask]
            valid_db = mag_db[valid_mask]
            valid_lin = mag_linear[valid_mask]
            max_idx = int(np.argmax(valid_db))
            peak_freq_hz = float(valid_freqs[max_idx])
            peak_db = float(valid_db[max_idx])
            lin_sum = float(np.sum(valid_lin))
            centroid_hz = (
                float(np.sum(valid_freqs * valid_lin) / lin_sum) if lin_sum > 1e-9 else 0.0
            )
        else:
            peak_freq_hz = 0.0
            peak_db = -100.0
            centroid_hz = 0.0

        return freqs, mag_db, {
            "peak_freq_hz": peak_freq_hz,
            "peak_db": peak_db,
            "rms_db": rms_db,
            "centroid_hz": centroid_hz,
        }

    @staticmethod
    def evaluate_smooth_curve_db(
        control_points: List[List[float]],
        query_freqs: np.ndarray,
        min_db: float = -24.0,
        max_db: float = 24.0,
    ) -> np.ndarray:
        if not control_points:
            return np.zeros_like(query_freqs, dtype=np.float64)

        pts = sorted(control_points, key=lambda p: max(1.0, float(p[0])))
        unique_f: List[float] = []
        unique_db: List[float] = []
        for f, db in pts:
            f_clamped = max(10.0, min(24000.0, float(f)))
            if unique_f and abs(f_clamped - unique_f[-1]) < 0.5:
                unique_db[-1] = float(db)
            else:
                unique_f.append(f_clamped)
                unique_db.append(float(db))

        if len(unique_f) == 1:
            return np.full_like(
                query_freqs, np.clip(unique_db[0], min_db, max_db), dtype=np.float64
            )

        log_pts = np.log10(np.array(unique_f, dtype=np.float64))
        db_pts = np.clip(np.array(unique_db, dtype=np.float64), min_db, max_db)
        q_safe = np.maximum(np.asarray(query_freqs, dtype=np.float64), 10.0)
        log_q = np.log10(q_safe)

        interp_db = PureNumpySciPyReplacement.pchip_interpolate(log_pts, db_pts, log_q)
        return np.clip(interp_db, min_db, max_db)

    @staticmethod
    def live_resample_effect_block(
        audio_block: np.ndarray,
        orig_sr: int,
        target_sr: int,
        target_bit_depth: int,
        target_channels: int,
    ) -> np.ndarray:
        if audio_block.size == 0:
            return audio_block
        work = audio_block.copy()
        n_frames = work.shape[0]

        if target_channels == 1 and work.ndim == 2 and work.shape[1] >= 2:
            mono = np.mean(work, axis=1, keepdims=True)
            work = np.repeat(mono, work.shape[1], axis=1)

        if target_sr != orig_sr and target_sr >= 2000 and n_frames >= 16:
            down = PureNumpySciPyReplacement.resample_fft_poly(work, orig_sr, target_sr)
            work = PureNumpySciPyReplacement.resample_fft_poly(down, target_sr, orig_sr)
            if work.shape[0] > n_frames:
                work = work[:n_frames]
            elif work.shape[0] < n_frames:
                pad = np.zeros((n_frames - work.shape[0], work.shape[1]), dtype=np.float32)
                work = np.vstack([work, pad])

        work = np.clip(work, -1.0, 1.0)
        if target_bit_depth in (8, 16, 24) and work.size > 0:
            scale = 127.0 if target_bit_depth == 8 else (32767.0 if target_bit_depth == 16 else 8388607.0)
            active_mask = np.abs(work) >= 1e-8
            tpdf = (
                np.random.random(work.shape).astype(np.float32)
                - np.random.random(work.shape).astype(np.float32)
            ) * active_mask
            work = np.clip(np.round(work * scale + tpdf), -scale, scale) / scale

        return work.astype(np.float32)

    @staticmethod
    def offline_resample(
        audio_data: np.ndarray,
        orig_sr: int,
        target_sr: int,
        target_bit_depth: int,
        target_channels: int,
    ) -> np.ndarray:
        work = audio_data.astype(np.float32)
        if work.ndim == 1:
            work = np.column_stack([work, work])

        orig_ch = work.shape[1]
        eff_ch = orig_ch if target_channels <= 0 else int(np.clip(target_channels, 1, 8))
        if eff_ch == 1:
            work = np.mean(work[:, : min(2, orig_ch)], axis=1)
        elif eff_ch == 2 and orig_ch > 2:
            work = UniversalAudioFormatConverter._downmix_multichannel_to_stereo(
                work.reshape(-1), orig_ch
            )
        elif eff_ch == 2 and orig_ch == 1:
            work = np.column_stack([work[:, 0], work[:, 0]])
        elif eff_ch > orig_ch:
            n_f = work.shape[0]
            upmixed = np.zeros((n_f, eff_ch), dtype=np.float32)
            upmixed[:, :orig_ch] = work
            l_ch = work[:, 0].astype(np.float64)
            r_ch = work[:, 1].astype(np.float64) if orig_ch >= 2 else l_ch
            mid = 0.5 * (l_ch + r_ch)

            sr_d = float(max(8000, int(orig_sr)))
            fc_lfe = min(120.0, sr_d * 0.20)
            if n_f >= 8:
                sos_lfe = PureNumpySciPyReplacement.butterworth_2nd_lowpass_sos(fc_lfe, sr_d)
                H_lfe = PureNumpySciPyReplacement.eval_sos_freq_response(sos_lfe, 4096)
                lfe_sig = PureNumpySciPyReplacement.fft_convolve_multichannel(mid, H_lfe, 4096) * 0.85
            else:
                lfe_sig = mid * 0.85

            upmixed[:, 0] = l_ch.astype(np.float32)
            if eff_ch >= 2:
                upmixed[:, 1] = r_ch.astype(np.float32)
            if eff_ch >= 3 and orig_ch < 3:
                upmixed[:, 2] = (0.70710678 * mid).astype(np.float32)
            if eff_ch >= 4 and orig_ch < 4:
                upmixed[:, 3] = lfe_sig.astype(np.float32)
            if eff_ch >= 6 and orig_ch < 6:
                upmixed[:, 4] = (0.55 * (l_ch - 0.65 * r_ch)).astype(np.float32)
                upmixed[:, 5] = (0.55 * (r_ch - 0.65 * l_ch)).astype(np.float32)
            if eff_ch >= 8 and orig_ch < 8:
                upmixed[:, 6] = (0.60 * l_ch - 0.25 * r_ch).astype(np.float32)
                upmixed[:, 7] = (0.60 * r_ch - 0.25 * l_ch).astype(np.float32)
            work = upmixed

        if target_sr > 0 and target_sr != orig_sr:
            work = PureNumpySciPyReplacement.resample_fft_poly(work, orig_sr, target_sr)

        post_peak = float(np.max(np.abs(work))) if work.size > 0 else 0.0
        if post_peak > 0.985:
            work = work * np.float32(0.98 / post_peak)

        work = np.clip(work, -1.0, 1.0)
        if target_bit_depth == 8:
            work = np.round(work * 127.0) / 127.0
        elif target_bit_depth == 16:
            work = np.round(work * 32767.0) / 32767.0
        elif target_bit_depth == 24:
            work = np.round(work * 8388607.0) / 8388607.0

        return work.astype(np.float32)

    @staticmethod
    def eval_waveform_or_formula(
        phase_rad: np.ndarray,
        waveform: str = "sine",
        custom_formula: str = "sin(x)",
    ) -> np.ndarray:
        w = waveform.lower().strip()
        if w == "sine":
            return np.sin(phase_rad)
        elif w == "square":
            return np.where(np.sin(phase_rad) >= 0.0, 1.0, -1.0)
        elif w == "triangle":
            return (2.0 / np.pi) * np.arcsin(np.sin(phase_rad))
        elif w == "sawtooth":
            norm = (phase_rad / (2.0 * np.pi)) % 1.0
            return 2.0 * norm - 1.0
        elif w == "noise":
            rng = np.random.default_rng()
            return rng.uniform(-1.0, 1.0, size=phase_rad.shape)

        expr = (custom_formula or "sin(x)").strip()
        safe_env = {
            "__builtins__": {},
            "x": phase_rad,
            "t": (phase_rad / (2.0 * np.pi)) % 1.0,
            "pi": np.pi,
            "e": np.e,
            "sin": np.sin,
            "cos": np.cos,
            "tan": np.tan,
            "arcsin": np.arcsin,
            "arccos": np.arccos,
            "arctan": np.arctan,
            "sinh": np.sinh,
            "cosh": np.cosh,
            "tanh": np.tanh,
            "exp": np.exp,
            "log": np.log,
            "sqrt": np.sqrt,
            "abs": np.abs,
            "sign": np.sign,
            "mod": np.mod,
            "floor": np.floor,
            "ceil": np.ceil,
            "square": lambda p: np.where(np.sin(p) >= 0.0, 1.0, -1.0),
            "triangle": lambda p: (2.0 / np.pi) * np.arcsin(np.sin(p)),
            "sawtooth": lambda p: 2.0 * ((p / (2.0 * np.pi)) % 1.0) - 1.0,
        }
        result = eval(expr, safe_env, {})  # noqa: S307
        if np.isscalar(result):
            arr = np.full_like(phase_rad, float(result), dtype=np.float64)
        else:
            arr = np.asarray(result, dtype=np.float64)
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        peak = float(np.max(np.abs(arr)))
        if peak > 1e-6:
            arr = arr / peak
        return arr

    @staticmethod
    def synthesize_harmonic_curve_block(
        n_frames: int,
        sample_rate: int,
        fundamental_hz: float,
        num_harmonics: int,
        envelope_points: List[List[float]],
        phase_state: np.ndarray,
        base_waveform: str = "sine",
        custom_formula: str = "sin(x)",
    ) -> Tuple[np.ndarray, List[Tuple[float, float]]]:
        nyquist = sample_rate * 0.48
        k_indices = np.arange(1, max(1, int(num_harmonics)) + 1, dtype=np.float64)
        harmonic_freqs = k_indices * float(fundamental_hz)
        valid_mask = harmonic_freqs <= nyquist

        if not np.any(valid_mask):
            return np.zeros((n_frames, 2), dtype=np.float32), []

        active_freqs = harmonic_freqs[valid_mask]
        active_dbs = AudioDSPEngine.evaluate_smooth_curve_db(
            envelope_points, active_freqs, min_db=-80.0, max_db=0.0
        )
        active_amps = np.where(active_dbs <= -78.0, 0.0, 10.0 ** (active_dbs / 20.0))

        t_steps = np.arange(n_frames, dtype=np.float64) / float(sample_rate)
        mixed = np.zeros(n_frames, dtype=np.float64)

        for idx, (f_hz, amp) in enumerate(zip(active_freqs, active_amps)):
            if idx >= len(phase_state):
                break
            phi0 = phase_state[idx]
            phases = phi0 + 2.0 * np.pi * f_hz * t_steps
            if amp > 1e-5:
                if base_waveform == "sine":
                    mixed += amp * np.sin(phases)
                else:
                    mixed += amp * AudioDSPEngine.eval_waveform_or_formula(
                        phases, base_waveform, custom_formula
                    )
            phase_state[idx] = float(
                (phi0 + 2.0 * np.pi * f_hz * (n_frames / float(sample_rate))) % (2.0 * np.pi)
            )

        peak = float(np.max(np.abs(mixed)))
        if peak > 0.95:
            mixed = mixed * (0.95 / peak)

        stereo = np.column_stack([mixed, mixed]).astype(np.float32)
        harmonic_info = [(float(f), float(db)) for f, db in zip(active_freqs, active_dbs)]
        return stereo, harmonic_info

    @staticmethod
    def synthesize_multi_osc_block(
        n_frames: int,
        sample_rate: int,
        oscillators: List[OscillatorItem],
        phase_state: np.ndarray,
    ) -> np.ndarray:
        t_steps = np.arange(n_frames, dtype=np.float64) / float(sample_rate)
        mixed = np.zeros(n_frames, dtype=np.float64)

        for idx, osc in enumerate(oscillators):
            if idx >= len(phase_state) or not osc.enabled:
                continue
            amp = 0.0 if osc.gain_db <= -78.0 else 10.0 ** (osc.gain_db / 20.0)
            phi0 = phase_state[idx] + math.radians(osc.phase_deg)
            phases = phi0 + 2.0 * np.pi * osc.freq_hz * t_steps
            try:
                wave_vals = AudioDSPEngine.eval_waveform_or_formula(
                    phases, osc.waveform, osc.formula
                )
                mixed += amp * wave_vals
            except Exception:
                pass
            phase_state[idx] = float(
                (phase_state[idx] + 2.0 * np.pi * osc.freq_hz * (n_frames / float(sample_rate)))
                % (2.0 * np.pi)
            )

        peak = float(np.max(np.abs(mixed)))
        if peak > 0.95:
            mixed = mixed * (0.95 / peak)

        return np.column_stack([mixed, mixed]).astype(np.float32)

    @staticmethod
    def synthesize_custom_formula_block(
        n_frames: int,
        sample_rate: int,
        fundamental_hz: float,
        custom_formula: str,
        phase_state: np.ndarray,
        gain_db: float = -6.0,
    ) -> np.ndarray:
        t_steps = np.arange(n_frames, dtype=np.float64) / float(sample_rate)
        phi0 = float(phase_state[0])
        phases = phi0 + 2.0 * np.pi * float(fundamental_hz) * t_steps
        try:
            wave_vals = AudioDSPEngine.eval_waveform_or_formula(
                phases, "custom", custom_formula
            )
        except Exception:
            wave_vals = np.sin(phases)

        phase_state[0] = float(
            (phi0 + 2.0 * np.pi * float(fundamental_hz) * (n_frames / float(sample_rate)))
            % (2.0 * np.pi)
        )
        amp = 10.0 ** (float(gain_db) / 20.0)
        sig = np.clip(wave_vals * amp, -0.95, 0.95).astype(np.float32)
        return np.column_stack([sig, sig])


# ===========================================================================
# 5. Android 手机麦克风实时拾音 & 实时音频输出硬件桥接层
# ===========================================================================

def request_android_runtime_permissions() -> None:
    """在 Android 6.0+ 动态申请麦克风录音与音频文件读写权限"""
    if not is_android_platform():
        return
    try:
        from android.permissions import Permission, request_permissions  # type: ignore
        perms = [
            Permission.RECORD_AUDIO,
            Permission.READ_EXTERNAL_STORAGE,
            Permission.WRITE_EXTERNAL_STORAGE,
        ]
        if hasattr(Permission, "READ_MEDIA_AUDIO"):
            perms.append(Permission.READ_MEDIA_AUDIO)
        request_permissions(perms)
    except Exception:
        pass


class MobileMicrophoneCapture:
    """
    手机麦克风实时拾音采集器（Android AudioRecord + 桌面 sounddevice 自动回退）：
    用于用户在安卓端选择「手机麦克风拾音」作为实时频谱分析源或录音源。
    """

    def __init__(self) -> None:
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.sample_rate: int = 44100
        self.channels: int = 1
        self.device_name: str = "手机麦克风 (未启动)"
        self._lock = threading.Lock()
        self.on_audio_chunk_callback: Optional[Callable[[np.ndarray, int], None]] = None

    def start(self, callback: Optional[Callable[[np.ndarray, int], None]] = None) -> Tuple[bool, str]:
        if self.running:
            if callback is not None:
                self.on_audio_chunk_callback = callback
            return True, f"正在拾音: {self.device_name}"

        request_android_runtime_permissions()
        self.on_audio_chunk_callback = callback
        self.running = True

        if is_android_platform():
            self.thread = threading.Thread(target=self._run_android_audiorecord, daemon=True)
            self.thread.start()
            return True, "已启动 Android 手机麦克风实时拾音 (44.1kHz PCM)"

        if HAS_SOUNDDEVICE:
            self.thread = threading.Thread(target=self._run_desktop_sounddevice, daemon=True)
            self.thread.start()
            return True, "已启动桌面麦克风实时拾音"

        # 无物理声卡环境下的模拟环境噪声底（保证界面测试不报错）
        self.thread = threading.Thread(target=self._run_simulated_mic, daemon=True)
        self.thread.start()
        return True, "麦克风模拟测试流已启动"

    def stop(self) -> None:
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.6)
        self.thread = None

    def _run_android_audiorecord(self) -> None:
        try:
            from jnius import autoclass  # type: ignore

            AudioRecord = autoclass("android.media.AudioRecord")
            AudioFormat = autoclass("android.media.AudioFormat")
            MediaRecorderAudioSource = autoclass("android.media.MediaRecorder$AudioSource")

            sr = 44100
            ch_cfg = AudioFormat.CHANNEL_IN_MONO
            enc = AudioFormat.ENCODING_PCM_16BIT
            min_buf = AudioRecord.getMinBufferSize(sr, ch_cfg, enc)
            buf_bytes = max(min_buf * 2, 8192)

            recorder = AudioRecord(
                MediaRecorderAudioSource.MIC,
                sr,
                ch_cfg,
                enc,
                buf_bytes,
            )
            if recorder.getState() != AudioRecord.STATE_INITIALIZED:
                self.running = False
                return

            self.sample_rate = sr
            self.channels = 1
            self.device_name = "Android 手机内置麦克风"
            recorder.startRecording()

            chunk_bytes = 2048 * 2  # 2048 samples * 2 bytes (int16)
            byte_buf = bytearray(chunk_bytes)

            while self.running:
                read_len = recorder.read(byte_buf, 0, chunk_bytes)
                if read_len > 0:
                    n_s = read_len // 2
                    i16 = np.frombuffer(bytes(byte_buf[: n_s * 2]), dtype="<i2")
                    f32 = (i16.astype(np.float32) / 32768.0)
                    stereo = np.column_stack([f32, f32])
                    if self.on_audio_chunk_callback:
                        self.on_audio_chunk_callback(stereo, sr)
                else:
                    time.sleep(0.01)

            recorder.stop()
            recorder.release()
        except Exception:
            self.running = False

    def _run_desktop_sounddevice(self) -> None:
        try:
            sr = 44100
            self.sample_rate = sr
            self.device_name = "系统默认麦克风"

            def _cb(indata, frames, time_info, status):
                if not self.running:
                    return
                arr = indata.astype(np.float32)
                if arr.ndim == 1 or arr.shape[1] == 1:
                    col = arr.reshape(-1)
                    stereo = np.column_stack([col, col])
                else:
                    stereo = arr[:, :2]
                if self.on_audio_chunk_callback:
                    self.on_audio_chunk_callback(stereo, sr)

            with sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=1024, callback=_cb):
                while self.running:
                    time.sleep(0.05)
        except Exception:
            self._run_simulated_mic()

    def _run_simulated_mic(self) -> None:
        sr = 44100
        self.sample_rate = sr
        self.device_name = "虚拟麦克风输入"
        phase = 0.0
        frames = 1024
        while self.running:
            t = (np.arange(frames, dtype=np.float64) / sr) + phase
            sig = 0.08 * np.sin(2.0 * np.pi * 440.0 * t) + 0.02 * np.sin(2.0 * np.pi * 880.0 * t)
            phase += frames / float(sr)
            stereo = np.column_stack([sig, sig]).astype(np.float32)
            if self.on_audio_chunk_callback:
                self.on_audio_chunk_callback(stereo, sr)
            time.sleep(frames / float(sr))


class CrossPlatformAudioOutputStream:
    """
    跨平台实时低延迟音频输出流：
    - Android 端：使用 pyjnius 调用原生 android.media.AudioTrack (MODE_STREAM, PCM_16BIT)
    - 桌面端：使用 sounddevice.OutputStream 或高精度定时器驱动回调（确保软件内录与实时频谱在无声卡环境也能运行）
    """

    def __init__(self, sample_rate: int, block_size: int, render_callback: Callable[[int], np.ndarray]) -> None:
        self.sample_rate = sample_rate
        self.block_size = block_size
        self.render_callback = render_callback
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self._sd_stream = None

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        if is_android_platform():
            self.thread = threading.Thread(target=self._run_android_audiotrack, daemon=True)
            self.thread.start()
            return

        if HAS_SOUNDDEVICE:
            try:
                def _sd_cb(outdata, frames, time_info, status):
                    blk = self.render_callback(frames)
                    outdata[:] = blk

                self._sd_stream = sd.OutputStream(
                    samplerate=self.sample_rate,
                    blocksize=self.block_size,
                    channels=2,
                    dtype="float32",
                    callback=_sd_cb,
                )
                self._sd_stream.start()
                return
            except Exception:
                self._sd_stream = None

        self.thread = threading.Thread(target=self._run_timer_fallback, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.running = False
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=0.6)
        self.thread = None

    def _run_android_audiotrack(self) -> None:
        try:
            from jnius import autoclass  # type: ignore

            AudioTrack = autoclass("android.media.AudioTrack")
            AudioFormat = autoclass("android.media.AudioFormat")
            AudioManager = autoclass("android.media.AudioManager")

            ch_cfg = AudioFormat.CHANNEL_OUT_STEREO
            enc = AudioFormat.ENCODING_PCM_16BIT
            min_buf = AudioTrack.getMinBufferSize(self.sample_rate, ch_cfg, enc)
            buf_size = max(min_buf * 2, self.block_size * 4 * 2)

            track = AudioTrack(
                AudioManager.STREAM_MUSIC,
                self.sample_rate,
                ch_cfg,
                enc,
                buf_size,
                AudioTrack.MODE_STREAM,
            )
            track.play()

            while self.running:
                stereo_f32 = self.render_callback(self.block_size)
                pcm16 = np.round(np.clip(stereo_f32, -1.0, 1.0) * 32767.0).astype("<i2")
                raw_bytes = pcm16.tobytes()
                track.write(raw_bytes, 0, len(raw_bytes))

            track.stop()
            track.release()
        except Exception:
            self._run_timer_fallback()

    def _run_timer_fallback(self) -> None:
        interval = float(self.block_size) / float(self.sample_rate)
        next_t = time.perf_counter()
        while self.running:
            self.render_callback(self.block_size)
            next_t += interval
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()


# ===========================================================================
# 6. Kivy OpenGL 移动端横屏界面组件 (频谱画布、可拖拽曲线、88键触控钢琴)
# ===========================================================================

def bootstrap_kivy_And_run_app() -> None:
    """配置 Kivy 横屏与中文字体环境并启动主程序"""
    os.environ.setdefault("KIVY_NO_ARGS", "1")
    from kivy.config import Config  # type: ignore

    # 桌面端预览时默认设置为 16:9 横屏手机尺寸 (1280x720)
    if not is_android_platform():
        Config.set("graphics", "width", "1280")
        Config.set("graphics", "height", "720")
        Config.set("graphics", "minimum_width", "960")
        Config.set("graphics", "minimum_height", "540")

    from kivy.app import App  # type: ignore
    from kivy.clock import Clock  # type: ignore
    from kivy.core.text import Label as CoreLabel, LabelBase, DEFAULT_FONT  # type: ignore
    from kivy.core.window import Window  # type: ignore
    from kivy.graphics import Color, Ellipse, Line, Rectangle, RoundedRectangle  # type: ignore
    from kivy.metrics import dp, sp  # type: ignore
    from kivy.uix.boxlayout import BoxLayout  # type: ignore
    from kivy.uix.button import Button  # type: ignore
    from kivy.uix.checkbox import CheckBox  # type: ignore
    from kivy.uix.filechooser import FileChooserListView  # type: ignore
    from kivy.uix.gridlayout import GridLayout  # type: ignore
    from kivy.uix.label import Label  # type: ignore
    from kivy.uix.modalview import ModalView  # type: ignore
    from kivy.uix.scrollview import ScrollView  # type: ignore
    from kivy.uix.slider import Slider  # type: ignore
    from kivy.uix.spinner import Spinner  # type: ignore
    from kivy.uix.textinput import TextInput  # type: ignore
    from kivy.uix.togglebutton import ToggleButton  # type: ignore
    from kivy.uix.widget import Widget  # type: ignore

    # 自动扫描并注册系统/内置中文字体，彻底解决安卓 Kivy 中文方块乱码问题
    def register_cjk_font() -> str:
        root = get_app_root_dir()
        candidates = [
            str(root / "assets" / "fonts" / "NotoSansSC-Regular.otf"),
            str(root / "assets" / "fonts" / "DroidSansFallbackFull.ttf"),
            str(root / "assets" / "fonts" / "DroidSansFallback.ttf"),
            # Android 系统内置中文字体路径
            "/system/fonts/NotoSansCJK-Regular.ttc",
            "/system/fonts/NotoSansSC-Regular.otf",
            "/system/fonts/DroidSansFallback.ttf",
            "/system/fonts/MiSansVF.ttf",
            "/system/fonts/HarmonyOS_Sans_SC_Regular.ttf",
            # Windows 中文字体路径
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/msyh.ttf",
            "C:/Windows/Fonts/simhei.ttf",
            # Linux / Ubuntu 中文字体路径
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        ]
        for path in candidates:
            if os.path.isfile(path):
                try:
                    LabelBase.register(DEFAULT_FONT, path)
                    return path
                except Exception:
                    continue
        return ""

    register_cjk_font()
    Window.clearcolor = (0.043, 0.059, 0.098, 1.0)  # #0B0F19 深色科技风背景

    def make_styled_btn(
        text: str,
        bg_rgba: Tuple[float, float, float, float] = (0.12, 0.16, 0.23, 1.0),
        fg_rgba: Tuple[float, float, float, float] = (0.95, 0.96, 0.98, 1.0),
        font_sp: float = 12.0,
        size_hint_x: Optional[float] = None,
        width_dp: Optional[float] = None,
    ) -> Button:
        btn = Button(
            text=text,
            font_size=sp(font_sp),
            color=fg_rgba,
            background_normal="",
            background_color=bg_rgba,
        )
        if size_hint_x is not None:
            btn.size_hint_x = size_hint_x
        elif width_dp is not None:
            btn.size_hint_x = None
            btn.width = dp(width_dp)
        return btn

    class SpectrumAndWaveCanvas(Widget):
        """
        OpenGL 实时双视图画布：
        - 左侧 74% 宽度：实时 FFT 频谱分析图（15Hz~22kHz 对数/线性坐标、C1~C8 钢琴音名辅助线、
          实时频谱曲线、峰值保持线、前 1~3 主音波峰彩色圆点与音名/频率/分贝标签）
        - 右侧 26% 宽度：实时立体声/单声道时域声波示波器与 RMS/Peak 电平表
        """

        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.use_log_x = True
            self.freqs = np.linspace(20.0, 22000.0, 512)
            self.mag_db = np.full(512, -100.0)
            self.peak_hold_db = np.full(512, -100.0)
            self.top_peaks: List[Dict[str, object]] = []
            self.waveform = np.zeros(512, dtype=np.float32)
            self.rms_db = -100.0
            self.bind(pos=self._redraw, size=self._redraw)

        def _freq_to_norm_x(self, f_hz: float) -> float:
            f_c = max(MIN_PLOT_FREQ_HZ, min(MAX_PLOT_FREQ_HZ, float(f_hz)))
            if self.use_log_x:
                lo = math.log10(MIN_PLOT_FREQ_HZ)
                hi = math.log10(MAX_PLOT_FREQ_HZ)
                return (math.log10(f_c) - lo) / (hi - lo)
            return (f_c - MIN_PLOT_FREQ_HZ) / (MAX_PLOT_FREQ_HZ - MIN_PLOT_FREQ_HZ)

        def update_spectrum_and_wave(
            self,
            freqs: np.ndarray,
            mag_db: np.ndarray,
            peak_hold_db: np.ndarray,
            top_peaks: List[Dict[str, object]],
            wave_chunk: np.ndarray,
            rms_db: float,
        ) -> None:
            self.freqs = freqs
            self.mag_db = mag_db
            self.peak_hold_db = peak_hold_db
            self.top_peaks = top_peaks
            if wave_chunk.ndim > 1:
                self.waveform = wave_chunk[:, 0]
            else:
                self.waveform = wave_chunk
            self.rms_db = rms_db
            self._redraw()

        def _draw_text_texture(
            self, text: str, x: float, y: float, font_px: float = 11.0, rgba=(0.8, 0.85, 0.92, 1.0)
        ) -> None:
            try:
                lbl = CoreLabel(text=text, font_size=sp(font_px), color=rgba)
                lbl.refresh()
                tex = lbl.texture
                if tex:
                    Color(*rgba)
                    Rectangle(texture=tex, pos=(x, y), size=tex.size)
            except Exception:
                pass

        def _redraw(self, *args) -> None:
            self.canvas.clear()
            if self.width < 40 or self.height < 40:
                return

            pad_l = dp(34)
            pad_b = dp(20)
            pad_t = dp(18)
            pad_r = dp(8)

            split_x = self.x + self.width * 0.73
            spec_x = self.x + pad_l
            spec_y = self.y + pad_b
            spec_w = max(dp(40), split_x - spec_x - dp(6))
            spec_h = max(dp(30), self.height - pad_b - pad_t)

            wave_x = split_x + dp(6)
            wave_y = spec_y
            wave_w = max(dp(30), self.right - wave_x - pad_r)
            wave_h = spec_h

            with self.canvas:
                # 1. 背景面板
                Color(0.055, 0.075, 0.125, 1.0)
                RoundedRectangle(pos=(spec_x, spec_y), size=(spec_w, spec_h), radius=[dp(4)])
                RoundedRectangle(pos=(wave_x, wave_y), size=(wave_w, wave_h), radius=[dp(4)])

                # 2. 频谱图水平 dB 网格线 (-80, -60, -40, -20, 0 dB)
                Color(0.16, 0.22, 0.32, 0.7)
                for db_val in (-80, -60, -40, -20, 0):
                    ny = (db_val - MIN_PLOT_DB) / (MAX_PLOT_DB - MIN_PLOT_DB)
                    gy = spec_y + ny * spec_h
                    Line(points=[spec_x, gy, spec_x + spec_w, gy], width=1.0)
                    self._draw_text_texture(
                        f"{db_val}", self.x + dp(2), gy - dp(6), 9.5, (0.58, 0.64, 0.72, 1.0)
                    )

                # 3. 钢琴 C1~C8 垂直参考线与频率坐标标签
                piano_guides = [
                    (32.7, "C1"),
                    (65.4, "C2"),
                    (130.8, "C3"),
                    (261.6, "C4"),
                    (523.3, "C5"),
                    (1046.5, "C6"),
                    (2093.0, "C7"),
                    (4186.0, "C8"),
                    (10000.0, "10k"),
                ]
                for f_g, tag in piano_guides:
                    nx = self._freq_to_norm_x(f_g)
                    gx = spec_x + nx * spec_w
                    Color(0.22, 0.30, 0.42, 0.55)
                    Line(points=[gx, spec_y, gx, spec_y + spec_h], width=1.0)
                    self._draw_text_texture(
                        tag, gx - dp(8), self.y + dp(2), 9.5, (0.58, 0.75, 0.95, 1.0)
                    )

                # 4. 绘制峰值保持曲线 (Peak Hold) 与实时 FFT 频谱曲线
                valid = (self.freqs >= MIN_PLOT_FREQ_HZ) & (self.freqs <= MAX_PLOT_FREQ_HZ)
                if np.any(valid):
                    vf = self.freqs[valid]
                    vm = self.mag_db[valid]
                    vh = self.peak_hold_db[valid]
                    # 降采样至最多 220 个顶点保证手机 60FPS 流畅度
                    step = max(1, len(vf) // 220)
                    vf_s = vf[::step]
                    vm_s = vm[::step]
                    vh_s = vh[::step]

                    if self.use_log_x:
                        lo = math.log10(MIN_PLOT_FREQ_HZ)
                        hi = math.log10(MAX_PLOT_FREQ_HZ)
                        xs = spec_x + ((np.log10(vf_s) - lo) / (hi - lo)) * spec_w
                    else:
                        xs = spec_x + ((vf_s - MIN_PLOT_FREQ_HZ) / (MAX_PLOT_FREQ_HZ - MIN_PLOT_FREQ_HZ)) * spec_w

                    ys_hold = spec_y + np.clip((vh_s - MIN_PLOT_DB) / (MAX_PLOT_DB - MIN_PLOT_DB), 0.0, 1.0) * spec_h
                    ys_main = spec_y + np.clip((vm_s - MIN_PLOT_DB) / (MAX_PLOT_DB - MIN_PLOT_DB), 0.0, 1.0) * spec_h

                    if len(xs) >= 2:
                        hold_pts = np.column_stack([xs, ys_hold]).reshape(-1).tolist()
                        Color(0.45, 0.52, 0.64, 0.55)
                        Line(points=hold_pts, width=1.0)

                        main_pts = np.column_stack([xs, ys_main]).reshape(-1).tolist()
                        Color(0.22, 0.74, 0.97, 0.98)  # #38BDF8 亮天蓝
                        Line(points=main_pts, width=dp(1.3))

                # 5. 绘制前 0~3 个主音波峰高亮圆点与顶部信息角标
                for p in self.top_peaks:
                    rank = int(p.get("rank", 1))
                    f_hz = float(p.get("freq_hz", 0.0))
                    db_v = float(p.get("mag_db", -100.0))
                    note_str = str(p.get("note", "--"))
                    rgba = PEAK_RANK_COLORS_RGBA[min(2, max(0, rank - 1))]

                    px = spec_x + self._freq_to_norm_x(f_hz) * spec_w
                    py = spec_y + np.clip((db_v - MIN_PLOT_DB) / (MAX_PLOT_DB - MIN_PLOT_DB), 0.0, 1.0) * spec_h

                    Color(*rgba)
                    r_dot = dp(4.5)
                    Ellipse(pos=(px - r_dot, py - r_dot), size=(r_dot * 2, r_dot * 2))
                    self._draw_text_texture(
                        f"#{rank} {note_str} ({f_hz:.0f}Hz {db_v:.1f}dB)",
                        spec_x + dp(6) + (rank - 1) * (spec_w * 0.32),
                        spec_y + spec_h - dp(15),
                        10.0,
                        rgba,
                    )

                # 6. 右侧实时时域声波振动图
                mid_wy = wave_y + wave_h * 0.5
                Color(0.20, 0.28, 0.38, 0.7)
                Line(points=[wave_x, mid_wy, wave_x + wave_w, mid_wy], width=1.0)

                if len(self.waveform) >= 4:
                    w_step = max(1, len(self.waveform) // 140)
                    w_sub = np.clip(self.waveform[::w_step], -1.0, 1.0)
                    w_xs = np.linspace(wave_x + dp(2), wave_x + wave_w - dp(2), len(w_sub))
                    w_ys = mid_wy + w_sub * (wave_h * 0.44)
                    w_pts = np.column_stack([w_xs, w_ys]).reshape(-1).tolist()
                    Color(0.20, 0.83, 0.60, 0.95)  # #34D399 翠绿时域波形
                    Line(points=w_pts, width=dp(1.2))

                self._draw_text_texture(
                    f"时域波形 | RMS: {self.rms_db:.1f} dB",
                    wave_x + dp(6),
                    wave_y + wave_h - dp(15),
                    10.0,
                    (0.65, 0.95, 0.82, 1.0),
                )

    class TouchDraggableCurveCanvas(Widget):
        """
        支持手指触控直接拖拽控制点的曲线画布（用于 Tab 1 曲线均衡器 EQ 与 Tab 2 模式 A 泛音包络）：
        手指按住或滑动任意控制点即可实时改变增益并回调 DSP 引擎。
        """

        def __init__(
            self,
            control_points: List[List[float]],
            min_db: float = -24.0,
            max_db: float = 24.0,
            line_rgba=(0.96, 0.62, 0.04, 1.0),
            on_curve_changed: Optional[Callable[[List[List[float]]], None]] = None,
            **kwargs,
        ) -> None:
            super().__init__(**kwargs)
            self.control_points = [list(p) for p in control_points]
            self.min_db = min_db
            self.max_db = max_db
            self.line_rgba = line_rgba
            self.on_curve_changed = on_curve_changed
            self._active_idx: Optional[int] = None
            self.bind(pos=self._redraw, size=self._redraw)

        def set_points(self, pts: List[List[float]], notify: bool = True) -> None:
            self.control_points = [[float(p[0]), float(p[1])] for p in pts]
            self._redraw()
            if notify and self.on_curve_changed:
                self.on_curve_changed(self.control_points)

        def _plot_rect(self) -> Tuple[float, float, float, float]:
            px = self.x + dp(34)
            py = self.y + dp(18)
            pw = max(dp(40), self.width - dp(44))
            ph = max(dp(24), self.height - dp(26))
            return px, py, pw, ph

        def _freq_to_x(self, f_hz: float, px: float, pw: float) -> float:
            lo = math.log10(MIN_PLOT_FREQ_HZ)
            hi = math.log10(MAX_PLOT_FREQ_HZ)
            fc = max(MIN_PLOT_FREQ_HZ, min(MAX_PLOT_FREQ_HZ, float(f_hz)))
            return px + ((math.log10(fc) - lo) / (hi - lo)) * pw

        def _db_to_y(self, db: float, py: float, ph: float) -> float:
            dc = max(self.min_db, min(self.max_db, float(db)))
            return py + ((dc - self.min_db) / (self.max_db - self.min_db)) * ph

        def _y_to_db(self, y_pos: float, py: float, ph: float) -> float:
            norm = (y_pos - py) / max(1.0, ph)
            return float(np.clip(self.min_db + norm * (self.max_db - self.min_db), self.min_db, self.max_db))

        def on_touch_down(self, touch) -> bool:
            if not self.collide_point(*touch.pos):
                return super().on_touch_down(touch)
            px, py, pw, ph = self._plot_rect()
            best_i = None
            best_dist = dp(28)
            for i, (f_hz, db) in enumerate(self.control_points):
                cx = self._freq_to_x(f_hz, px, pw)
                cy = self._db_to_y(db, py, ph)
                dist = math.hypot(touch.x - cx, touch.y - cy)
                if dist < best_dist:
                    best_dist = dist
                    best_i = i
            if best_i is None and self.control_points:
                # 若点击空白处，自动吸附到水平距离最近的频段控制点
                dists_x = [abs(touch.x - self._freq_to_x(p[0], px, pw)) for p in self.control_points]
                best_i = int(np.argmin(dists_x))
            if best_i is not None:
                self._active_idx = best_i
                self.control_points[best_i][1] = round(self._y_to_db(touch.y, py, ph), 1)
                touch.grab(self)
                self._redraw()
                if self.on_curve_changed:
                    self.on_curve_changed(self.control_points)
                return True
            return super().on_touch_down(touch)

        def on_touch_move(self, touch) -> bool:
            if touch.grab_current is self and self._active_idx is not None:
                px, py, pw, ph = self._plot_rect()
                self.control_points[self._active_idx][1] = round(self._y_to_db(touch.y, py, ph), 1)
                self._redraw()
                if self.on_curve_changed:
                    self.on_curve_changed(self.control_points)
                return True
            return super().on_touch_move(touch)

        def on_touch_up(self, touch) -> bool:
            if touch.grab_current is self:
                touch.ungrab(self)
                self._active_idx = None
                return True
            return super().on_touch_up(touch)

        def _redraw(self, *args) -> None:
            self.canvas.clear()
            if self.width < 40 or self.height < 30:
                return
            px, py, pw, ph = self._plot_rect()
            with self.canvas:
                Color(0.06, 0.085, 0.14, 1.0)
                RoundedRectangle(pos=(px, py), size=(pw, ph), radius=[dp(4)])

                # 0dB 或中线网格
                Color(0.22, 0.30, 0.42, 0.75)
                for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                    gy = py + frac * ph
                    Line(points=[px, gy, px + pw, gy], width=1.0)
                    val_db = self.min_db + frac * (self.max_db - self.min_db)
                    lbl = CoreLabel(text=f"{val_db:+.0f}", font_size=sp(9), color=(0.6, 0.68, 0.78, 1))
                    lbl.refresh()
                    if lbl.texture:
                        Rectangle(texture=lbl.texture, pos=(self.x + dp(2), gy - dp(6)), size=lbl.texture.size)

                # 绘制平滑 PCHIP 插值曲线
                q_freqs = np.logspace(math.log10(MIN_PLOT_FREQ_HZ), math.log10(MAX_PLOT_FREQ_HZ), 140)
                q_dbs = AudioDSPEngine.evaluate_smooth_curve_db(
                    self.control_points, q_freqs, min_db=self.min_db, max_db=self.max_db
                )
                xs = [self._freq_to_x(f, px, pw) for f in q_freqs]
                ys = [self._db_to_y(d, py, ph) for d in q_dbs]
                pts_flat = np.column_stack([xs, ys]).reshape(-1).tolist()
                Color(*self.line_rgba)
                Line(points=pts_flat, width=dp(1.5))

                # 绘制可拖拽控制手柄圆点与频率标注
                r_pt = dp(5.5)
                for f_hz, db in self.control_points:
                    cx = self._freq_to_x(f_hz, px, pw)
                    cy = self._db_to_y(db, py, ph)
                    Color(0.98, 0.98, 1.0, 1.0)
                    Ellipse(pos=(cx - r_pt, cy - r_pt), size=(r_pt * 2, r_pt * 2))
                    Color(*self.line_rgba)
                    Ellipse(pos=(cx - r_pt + dp(1.5), cy - r_pt + dp(1.5)), size=((r_pt - dp(1.5)) * 2, (r_pt - dp(1.5)) * 2))

                    f_str = f"{int(f_hz // 1000)}k" if f_hz >= 1000 else f"{int(f_hz)}"
                    lbl = CoreLabel(text=f_str, font_size=sp(8.5), color=(0.65, 0.75, 0.88, 1))
                    lbl.refresh()
                    if lbl.texture:
                        Rectangle(texture=lbl.texture, pos=(cx - dp(8), self.y + dp(1)), size=lbl.texture.size)

    class TransientHarmonicWaveCanvas(Widget):
        """
        瞬态声波振动图与前 1~3 主音正弦分量叠加视图（对齐桌面版 v1.1 左侧时域分量视图）：
        - 绿色实线：真实截取的瞬态合成声波
        - 金黄 / 青绿 / 粉紫曲线：前 1~3 个主音的独立正弦波分量
        """

        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.snippet = np.zeros(512, dtype=np.float32)
            self.sample_rate = 44100
            self.top_peaks: List[Dict[str, object]] = []
            self.bind(pos=self._redraw, size=self._redraw)

        def update_transient_data(
            self, snippet: np.ndarray, sample_rate: int, top_peaks: List[Dict[str, object]]
        ) -> None:
            self.snippet = snippet[:, 0] if snippet.ndim > 1 else snippet
            self.sample_rate = max(8000, int(sample_rate))
            self.top_peaks = top_peaks
            self._redraw()

        def _redraw(self, *args) -> None:
            self.canvas.clear()
            if self.width < 40 or self.height < 30:
                return
            px, py = self.x + dp(8), self.y + dp(6)
            pw, ph = self.width - dp(16), self.height - dp(12)
            mid_y = py + ph * 0.5

            with self.canvas:
                Color(0.06, 0.085, 0.14, 1.0)
                RoundedRectangle(pos=(px, py), size=(pw, ph), radius=[dp(4)])
                Color(0.20, 0.28, 0.38, 0.7)
                Line(points=[px, mid_y, px + pw, mid_y], width=1.0)

                n = len(self.snippet)
                if n >= 8:
                    step = max(1, n // 240)
                    sub = np.clip(self.snippet[::step], -1.0, 1.0)
                    xs = np.linspace(px + dp(4), px + pw - dp(4), len(sub))
                    t_arr = np.arange(0, n, step, dtype=np.float64) / float(self.sample_rate)

                    # 绘制前 1~3 个主音的正弦分量波
                    for p in self.top_peaks:
                        rank = int(p.get("rank", 1))
                        f_hz = float(p.get("freq_hz", 0.0))
                        amp = min(0.85, float(p.get("amp_linear", 0.2)) * 2.5)
                        rgba = PEAK_RANK_COLORS_RGBA[min(2, max(0, rank - 1))]
                        sin_y = mid_y + amp * np.sin(2.0 * np.pi * f_hz * t_arr) * (ph * 0.42)
                        pts_p = np.column_stack([xs, sin_y]).reshape(-1).tolist()
                        Color(rgba[0], rgba[1], rgba[2], 0.80)
                        Line(points=pts_p, width=dp(1.1))

                    # 绘制真实绿色瞬态合成波形
                    ys = mid_y + sub * (ph * 0.44)
                    pts = np.column_stack([xs, ys]).reshape(-1).tolist()
                    Color(0.20, 0.88, 0.55, 0.98)
                    Line(points=pts, width=dp(1.4))

                lbl = CoreLabel(
                    text="📈 瞬态真实声波 (绿) + 主音正弦分量 (#1金黄 / #2青绿 / #3粉紫)",
                    font_size=sp(10),
                    color=(0.75, 0.88, 0.96, 1.0),
                )
                lbl.refresh()
                if lbl.texture:
                    Color(0.75, 0.88, 0.96, 1.0)
                    Rectangle(texture=lbl.texture, pos=(px + dp(8), py + ph - dp(16)), size=lbl.texture.size)

    class TouchPiano88Widget(Widget):
        """
        专为手机横屏优化的双层 88 键标准钢琴可视化与触控弹奏键盘 (A0 ~ C8, MIDI 21 ~ 108)：
        - 顶部 26% 高度：88 键全局缩略指示条（实时高亮音乐中的第 1~3 主音，且显示当前视口框，手指在缩略条上滑动可快速平移八度）
        - 底部 74% 高度：大尺寸可触控弹奏琴键区（默认一屏展示 24 个白键约 3.5 个八度，手指点击任意白键/黑键直接弹奏发声，并同步高亮主音与音名标签）
        """

        BLACK_SEMITONES = {1, 3, 6, 8, 10}

        def __init__(
            self,
            on_key_pressed: Optional[Callable[[int, float, str], None]] = None,
            **kwargs,
        ) -> None:
            super().__init__(**kwargs)
            self.on_key_pressed = on_key_pressed
            self.highlighted_peaks: List[Dict[str, object]] = []
            self.clicked_midi: Optional[int] = None
            # 全部 52 个白键的 MIDI 列表
            self.all_white_midis = [
                m for m in range(21, 109) if (m % 12) not in self.BLACK_SEMITONES
            ]
            # 视口起始白键索引（默认居中在 C3~C6 常用音区，共显示 22 个白键）
            self.viewport_start_white_idx = 14
            self.viewport_white_count = 22
            self._white_rects: Dict[int, Tuple[float, float, float, float]] = {}
            self._black_rects: Dict[int, Tuple[float, float, float, float]] = {}
            self.bind(pos=self._redraw, size=self._redraw)

        def set_highlighted_peaks(self, peaks: List[Dict[str, object]]) -> None:
            self.highlighted_peaks = peaks
            self._redraw()

        def scroll_octaves(self, delta_white_keys: int) -> None:
            max_start = max(0, len(self.all_white_midis) - self.viewport_white_count)
            self.viewport_start_white_idx = int(
                np.clip(self.viewport_start_white_idx + delta_white_keys, 0, max_start)
            )
            self._redraw()

        def on_touch_down(self, touch) -> bool:
            if not self.collide_point(*touch.pos):
                return super().on_touch_down(touch)

            top_bar_y = self.y + self.height * 0.72
            if touch.y >= top_bar_y:
                # 点击顶部 88 键全局导航条：直接跳转视口中心到点击位置
                rel_x = np.clip((touch.x - self.x) / max(1.0, self.width), 0.0, 1.0)
                center_idx = int(round(rel_x * len(self.all_white_midis)))
                max_start = max(0, len(self.all_white_midis) - self.viewport_white_count)
                self.viewport_start_white_idx = int(
                    np.clip(center_idx - self.viewport_white_count // 2, 0, max_start)
                )
                touch.grab(self)
                self._redraw()
                return True

            # 点击下方大琴键区：先检测黑键，再检测白键
            hit_midi = None
            for m, (bx, by, bw, bh) in self._black_rects.items():
                if bx <= touch.x <= bx + bw and by <= touch.y <= by + bh:
                    hit_midi = m
                    break
            if hit_midi is None:
                for m, (wx, wy, ww, wh) in self._white_rects.items():
                    if wx <= touch.x <= wx + ww and wy <= touch.y <= wy + wh:
                        hit_midi = m
                        break

            if hit_midi is not None:
                self.clicked_midi = hit_midi
                freq = 440.0 * (2.0 ** ((hit_midi - 69) / 12.0))
                note_name = AudioDSPEngine.midi_to_note_name(hit_midi)
                self._redraw()
                if self.on_key_pressed:
                    self.on_key_pressed(hit_midi, freq, note_name)
                touch.grab(self)
                return True

            return super().on_touch_down(touch)

        def on_touch_move(self, touch) -> bool:
            if touch.grab_current is self and touch.y >= self.y + self.height * 0.70:
                rel_x = np.clip((touch.x - self.x) / max(1.0, self.width), 0.0, 1.0)
                center_idx = int(round(rel_x * len(self.all_white_midis)))
                max_start = max(0, len(self.all_white_midis) - self.viewport_white_count)
                self.viewport_start_white_idx = int(
                    np.clip(center_idx - self.viewport_white_count // 2, 0, max_start)
                )
                self._redraw()
                return True
            return super().on_touch_move(touch)

        def on_touch_up(self, touch) -> bool:
            if touch.grab_current is self:
                touch.ungrab(self)
                self.clicked_midi = None
                self._redraw()
                return True
            return super().on_touch_up(touch)

        def _redraw(self, *args) -> None:
            self.canvas.clear()
            if self.width < 40 or self.height < 30:
                return

            peak_map: Dict[int, Dict[str, object]] = {}
            for p in self.highlighted_peaks:
                m_id = int(p.get("midi", -1))
                if 21 <= m_id <= 108 and m_id not in peak_map:
                    peak_map[m_id] = p

            top_h = self.height * 0.25
            top_y = self.y + self.height - top_h
            main_h = self.height - top_h - dp(3)
            main_y = self.y

            self._white_rects.clear()
            self._black_rects.clear()

            with self.canvas:
                # 1. 绘制顶部 88 键全局缩略条
                Color(0.08, 0.11, 0.18, 1.0)
                Rectangle(pos=(self.x, top_y), size=(self.width, top_h))
                mini_ww = self.width / 52.0
                for idx, wm in enumerate(self.all_white_midis):
                    mx = self.x + idx * mini_ww
                    if wm in peak_map:
                        rank = int(peak_map[wm].get("rank", 1))
                        Color(*PEAK_RANK_COLORS_RGBA[min(2, max(0, rank - 1))])
                    else:
                        Color(0.82, 0.85, 0.90, 1.0)
                    Rectangle(pos=(mx + 0.5, top_y + dp(2)), size=(max(1.0, mini_ww - 1.0), top_h - dp(4)))

                # 顶部视口高亮框
                vp_x = self.x + self.viewport_start_white_idx * mini_ww
                vp_w = self.viewport_white_count * mini_ww
                Color(0.22, 0.74, 0.97, 0.35)
                Rectangle(pos=(vp_x, top_y), size=(vp_w, top_h))
                Color(0.22, 0.74, 0.97, 1.0)
                Line(rectangle=(vp_x, top_y + 1, vp_w, top_h - 2), width=dp(1.2))

                # 2. 绘制底部可触控大琴键区
                vis_whites = self.all_white_midis[
                    self.viewport_start_white_idx : self.viewport_start_white_idx + self.viewport_white_count
                ]
                if not vis_whites:
                    return
                ww = self.width / float(len(vis_whites))
                white_x_map: Dict[int, float] = {}

                for i, wm in enumerate(vis_whites):
                    wx = self.x + i * ww
                    white_x_map[wm] = wx
                    self._white_rects[wm] = (wx, main_y, ww, main_h)

                    if wm == self.clicked_midi:
                        Color(0.22, 0.74, 0.97, 1.0)
                    elif wm in peak_map:
                        rank = int(peak_map[wm].get("rank", 1))
                        Color(*PEAK_RANK_COLORS_RGBA[min(2, max(0, rank - 1))])
                    else:
                        Color(0.95, 0.96, 0.98, 1.0)
                    RoundedRectangle(pos=(wx + dp(1), main_y + dp(1)), size=(ww - dp(2), main_h - dp(2)), radius=[dp(3)])

                    # 标注 C 音或高亮音名
                    note_str = AudioDSPEngine.midi_to_note_name(wm)
                    if wm % 12 == 0 or wm in peak_map:
                        lbl = CoreLabel(
                            text=note_str,
                            font_size=sp(9.5),
                            color=(0.08, 0.10, 0.15, 1.0),
                        )
                        lbl.refresh()
                        if lbl.texture:
                            Rectangle(
                                texture=lbl.texture,
                                pos=(wx + (ww - lbl.texture.width) * 0.5, main_y + dp(3)),
                                size=lbl.texture.size,
                            )

                # 绘制黑键
                bw = ww * 0.62
                bh = main_h * 0.60
                by = main_y + main_h - bh
                min_m, max_m = vis_whites[0], vis_whites[-1]
                for m in range(min_m, max_m + 1):
                    if (m % 12) in self.BLACK_SEMITONES and (m - 1) in white_x_map:
                        bx = white_x_map[m - 1] + ww - bw * 0.5
                        self._black_rects[m] = (bx, by, bw, bh)
                        if m == self.clicked_midi:
                            Color(0.22, 0.74, 0.97, 1.0)
                        elif m in peak_map:
                            rank = int(peak_map[m].get("rank", 1))
                            Color(*PEAK_RANK_COLORS_RGBA[min(2, max(0, rank - 1))])
                        else:
                            Color(0.10, 0.13, 0.19, 1.0)
                        RoundedRectangle(pos=(bx, by), size=(bw, bh), radius=[dp(2)])


    # =======================================================================
    # 7. 主应用类：AudioStudioAndroidApp (强制横屏专业工作台)
    # =======================================================================

    class AudioStudioAndroidApp(App):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            self.title = APP_TITLE
            self.preset = AppPresetConfig()
            self.eq_processor = StatefulOverlapAddEQ(block_size=1024, channels=2)
            self.mic_capture = MobileMicrophoneCapture()

            # 播放与 DSP 状态
            self.sample_rate = 44100
            self.audio_data: np.ndarray = np.zeros((0, 2), dtype=np.float32)
            self.play_cursor: int = 0
            self.is_playing_file: bool = False
            self.playback_speed: float = 1.0
            self.keep_pitch_on_speed: bool = True
            self.pitch_semitones: int = 0
            self.pitch_keep_speed: bool = True
            self._wsola_state: Dict[str, int] = {}

            # 实时分析音源: "file" (当前音频文件/合成器), "mic" (手机麦克风拾音), "internal" (软件内部播放内录)
            self.analysis_source: str = "file"
            self.fft_size: int = 4096
            self.use_log_freq: bool = True
            self.hold_spectrum_on_pause: bool = True
            self.peak_hold_db: Optional[np.ndarray] = None

            # 合成器与钢琴点击混音状态
            self.is_synth_playing: bool = False
            self._synth_phase = np.zeros(64, dtype=np.float64)
            self._transient_overlay_buf: np.ndarray = np.zeros((0, 2), dtype=np.float32)
            self._transient_overlay_cur: int = 0

            # 滚动音频历史缓存（用于 FFT 与瞬态截取）
            self._rolling_history = np.zeros((44100 * 3, 2), dtype=np.float32)
            self._mic_latest_chunk = np.zeros((2048, 2), dtype=np.float32)
            self._lock = threading.Lock()

            # 瞬态截取数据
            self.captured_snippet = np.zeros((1024, 2), dtype=np.float32)
            self.snapshot_window_ms: int = 20
            self.slow_stretch_factor: float = 10.0

            # 录音缓冲
            self.is_recording: bool = False
            self.rec_source_mode: str = "internal"  # "internal" or "mic"
            self.rec_channels_target: int = 2       # 2, 6 (5.1), 8 (7.1)
            self.recorded_chunks: List[np.ndarray] = []

            self.audio_out: Optional[CrossPlatformAudioOutputStream] = None

        def build(self):
            root = BoxLayout(orientation="vertical", padding=dp(5), spacing=dp(4))

            # 1. 顶部双行高密度控制栏 (Top Toolbar)
            root.add_widget(self._build_top_toolbar())

            # 2. 中部实时频谱与时域波形 OpenGL 画布 (占高 42%)
            self.spec_canvas = SpectrumAndWaveCanvas(size_hint_y=0.42)
            root.add_widget(self.spec_canvas)

            # 3. 底部 4 大功能工作台切换栏 + 内容区 (占高 41%)
            root.add_widget(self._build_bottom_workbench())

            # 4. 底部状态栏
            self.status_label = Label(
                text=f"就绪 | {APP_TITLE} | 开源协议: GNU AGPL v3.0 | 仓库: {GITHUB_REPO_URL}",
                size_hint_y=None,
                height=dp(18),
                font_size=sp(10),
                color=(0.58, 0.68, 0.82, 1.0),
                halign="left",
                valign="middle",
            )
            self.status_label.bind(size=lambda inst, val: setattr(inst, "text_size", val))
            root.add_widget(self.status_label)

            # 启动默认加载内置多声部演示曲，方便手机安装后即刻试听
            demo_audio, demo_sr = UniversalAudioFormatConverter.generate_demo_polyphonic_track(44100, 12.0)
            self.audio_data = demo_audio
            self.sample_rate = demo_sr

            # 启动实时音频输出引擎与 30FPS OpenGL 刷新定时器
            self.audio_out = CrossPlatformAudioOutputStream(
                sample_rate=self.sample_rate,
                block_size=1024,
                render_callback=self._audio_master_callback,
            )
            self.audio_out.start()
            Clock.schedule_interval(self._on_ui_refresh_tick, 1.0 / 30.0)

            # 首次启动弹出免责声明与开源协议确认框
            if not is_disclaimer_accepted():
                Clock.schedule_once(lambda dt: self.show_disclaimer_popup(require_accept=True), 0.3)

            return root

        def on_stop(self) -> None:
            if self.audio_out:
                self.audio_out.stop()
            self.mic_capture.stop()

        # -------------------------------------------------------------------
        # 顶部控制栏构建
        # -------------------------------------------------------------------
        def _build_top_toolbar(self) -> BoxLayout:
            bar = BoxLayout(orientation="vertical", size_hint_y=0.17, spacing=dp(3))

            # 第一行：文件加载、播放控制、进度条、音源切换、免责声明
            r1 = BoxLayout(orientation="horizontal", spacing=dp(4))
            btn_open = make_styled_btn("📂 打开音频", (0.15, 0.39, 0.92, 1.0), width_dp=86)
            btn_open.bind(on_release=lambda *_: self.show_file_chooser_popup())
            r1.add_widget(btn_open)

            btn_demo = make_styled_btn("🎵 演示曲", (0.14, 0.32, 0.48, 1.0), width_dp=72)
            btn_demo.bind(on_release=lambda *_: self.load_builtin_demo_track())
            r1.add_widget(btn_demo)

            self.btn_play = ToggleButton(
                text="▶ 播放",
                font_size=sp(12),
                size_hint_x=None,
                width=dp(72),
                background_normal="",
                background_color=(0.09, 0.64, 0.29, 1.0),
            )
            self.btn_play.bind(on_release=self._on_play_toggled)
            r1.add_widget(self.btn_play)

            btn_stop = make_styled_btn("⏹ 停止", (0.75, 0.18, 0.22, 1.0), width_dp=62)
            btn_stop.bind(on_release=lambda *_: self._on_stop_clicked())
            r1.add_widget(btn_stop)

            self.seek_slider = Slider(min=0, max=1000, value=0, size_hint_x=0.35)
            self.seek_slider.bind(on_touch_up=self._on_seek_touch_up)
            r1.add_widget(self.seek_slider)

            self.time_label = Label(
                text="00:00.0 / 00:12.0",
                size_hint_x=None,
                width=dp(106),
                font_size=sp(11),
                color=(0.82, 0.88, 0.96, 1.0),
            )
            r1.add_widget(self.time_label)

            self.spn_source = Spinner(
                text="音源:音频文件",
                values=["音源:音频文件", "音源:手机麦克风", "音源:软件内录"],
                size_hint_x=None,
                width=dp(116),
                font_size=sp(11),
                background_normal="",
                background_color=(0.20, 0.27, 0.38, 1.0),
            )
            self.spn_source.bind(text=self._on_source_spinner_changed)
            r1.add_widget(self.spn_source)

            btn_disc = make_styled_btn("📜 免责/开源", (0.28, 0.22, 0.42, 1.0), width_dp=84)
            btn_disc.bind(on_release=lambda *_: self.show_disclaimer_popup(require_accept=False))
            r1.add_widget(btn_disc)

            # 第二行：倍速 + 保音高、升降调 (-12~+12) + 变调不变速、主音数量、FFT窗、对数坐标、暂停留图
            r2 = BoxLayout(orientation="horizontal", spacing=dp(4))

            self.spn_speed = Spinner(
                text="1.00x 原速",
                values=[x[0] for x in PLAYBACK_SPEED_OPTIONS],
                size_hint_x=None,
                width=dp(88),
                font_size=sp(11),
                background_normal="",
                background_color=(0.14, 0.20, 0.30, 1.0),
            )
            self.spn_speed.bind(text=self._on_speed_changed)
            r2.add_widget(self.spn_speed)

            self.btn_keep_pitch = ToggleButton(
                text="✓保音高",
                state="down",
                size_hint_x=None,
                width=dp(64),
                font_size=sp(11),
                background_normal="",
                background_color=(0.12, 0.45, 0.42, 1.0),
            )
            self.btn_keep_pitch.bind(
                on_release=lambda b: setattr(self, "keep_pitch_on_speed", b.state == "down")
            )
            r2.add_widget(self.btn_keep_pitch)

            btn_p_minus = make_styled_btn("降调-", (0.22, 0.26, 0.36, 1.0), width_dp=48)
            btn_p_minus.bind(on_release=lambda *_: self._change_semitones(-1))
            r2.add_widget(btn_p_minus)

            self.btn_pitch_zero = make_styled_btn("0 原调", (0.16, 0.22, 0.32, 1.0), width_dp=68)
            self.btn_pitch_zero.bind(on_release=lambda *_: self._set_semitones(0))
            r2.add_widget(self.btn_pitch_zero)

            btn_p_plus = make_styled_btn("升调+", (0.22, 0.26, 0.36, 1.0), width_dp=48)
            btn_p_plus.bind(on_release=lambda *_: self._change_semitones(1))
            r2.add_widget(btn_p_plus)

            self.btn_pitch_keep_spd = ToggleButton(
                text="✓变调不变速",
                state="down",
                size_hint_x=None,
                width=dp(86),
                font_size=sp(11),
                background_normal="",
                background_color=(0.12, 0.45, 0.42, 1.0),
            )
            self.btn_pitch_keep_spd.bind(
                on_release=lambda b: setattr(self, "pitch_keep_speed", b.state == "down")
            )
            r2.add_widget(self.btn_pitch_keep_spd)

            self.spn_peaks = Spinner(
                text="1个主音",
                values=[x[0] for x in PEAK_COUNT_OPTIONS],
                size_hint_x=None,
                width=dp(76),
                font_size=sp(11),
                background_normal="",
                background_color=(0.14, 0.20, 0.30, 1.0),
            )
            self.spn_peaks.bind(text=self._on_peak_count_changed)
            r2.add_widget(self.spn_peaks)

            self.spn_fft = Spinner(
                text="FFT:4096",
                values=[f"FFT:{s}" for s in FFT_WINDOW_SIZES],
                size_hint_x=None,
                width=dp(78),
                font_size=sp(11),
                background_normal="",
                background_color=(0.14, 0.20, 0.30, 1.0),
            )
            self.spn_fft.bind(
                text=lambda _, v: setattr(self, "fft_size", int(v.split(":")[1]))
            )
            r2.add_widget(self.spn_fft)

            self.btn_log_axis = ToggleButton(
                text="对数轴",
                state="down",
                size_hint_x=None,
                width=dp(58),
                font_size=sp(11),
                background_normal="",
                background_color=(0.18, 0.32, 0.52, 1.0),
            )
            self.btn_log_axis.bind(on_release=self._on_log_axis_toggled)
            r2.add_widget(self.btn_log_axis)

            self.btn_hold_spec = ToggleButton(
                text="📌留图",
                state="down",
                size_hint_x=None,
                width=dp(60),
                font_size=sp(11),
                background_normal="",
                background_color=(0.18, 0.32, 0.52, 1.0),
            )
            self.btn_hold_spec.bind(
                on_release=lambda b: setattr(self, "hold_spectrum_on_pause", b.state == "down")
            )
            r2.add_widget(self.btn_hold_spec)

            bar.add_widget(r1)
            bar.add_widget(r2)
            return bar

        # -------------------------------------------------------------------
        # 底部 4 大工作台标签页构建
        # -------------------------------------------------------------------
        def _build_bottom_workbench(self) -> BoxLayout:
            wrap = BoxLayout(orientation="vertical", size_hint_y=0.41, spacing=dp(3))

            # 顶部标签切换条
            nav = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28), spacing=dp(4))
            self._tab_buttons: List[ToggleButton] = []
            tab_titles = [
                "🎚️ 1. 触控曲线均衡器 (EQ)",
                "🎛️ 2. 三模式函数波合成器",
                "📼 3. 重采样 / 录音 / 5.1&7.1导出",
                "🔍 4. 瞬态慢放 & 🎹 88键触控钢琴",
            ]
            for idx, title in enumerate(tab_titles):
                tb = ToggleButton(
                    text=title,
                    group="workbench_tabs",
                    state="down" if idx == 3 else "normal",
                    allow_no_selection=False,
                    font_size=sp(11.5),
                    background_normal="",
                    background_color=(0.16, 0.42, 0.72, 1.0) if idx == 3 else (0.11, 0.15, 0.22, 1.0),
                )
                tb.bind(on_release=lambda btn, i=idx: self._switch_workbench_tab(i))
                self._tab_buttons.append(tb)
                nav.add_widget(tb)

            wrap.add_widget(nav)

            self.tab_container = BoxLayout(orientation="vertical")
            self.panel_eq = self._build_panel_eq()
            self.panel_synth = self._build_panel_synth()
            self.panel_resample_rec = self._build_panel_resample_and_record()
            self.panel_piano_snap = self._build_panel_piano_and_snapshot()

            self._panels = [
                self.panel_eq,
                self.panel_synth,
                self.panel_resample_rec,
                self.panel_piano_snap,
            ]
            # 默认展示极具特色的 Tab 4 (瞬态慢放 & 88键触控钢琴)
            self.tab_container.add_widget(self.panel_piano_snap)
            wrap.add_widget(self.tab_container)
            return wrap

        def _switch_workbench_tab(self, index: int) -> None:
            for i, btn in enumerate(self._tab_buttons):
                btn.background_color = (0.16, 0.42, 0.72, 1.0) if i == index else (0.11, 0.15, 0.22, 1.0)
            self.tab_container.clear_widgets()
            self.tab_container.add_widget(self._panels[index])

        def _build_panel_eq(self) -> BoxLayout:
            box = BoxLayout(orientation="vertical", spacing=dp(3))
            ctrl = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28), spacing=dp(5))

            self.btn_eq_enable = ToggleButton(
                text="✓ 启用 64-bit 曲线均衡器",
                state="down",
                size_hint_x=None,
                width=dp(165),
                font_size=sp(11),
                background_normal="",
                background_color=(0.10, 0.52, 0.36, 1.0),
            )
            self.btn_eq_enable.bind(
                on_release=lambda b: setattr(self.preset, "eq_enabled", b.state == "down")
            )
            ctrl.add_widget(self.btn_eq_enable)

            for preset_name in ("平坦原声", "低音增强", "人声清晰", "摇滚现场"):
                b = make_styled_btn(preset_name, (0.18, 0.24, 0.35, 1.0), width_dp=78)
                b.bind(
                    on_release=lambda _, nm=preset_name: self.eq_curve_widget.set_points(
                        EQ_CURVE_PRESETS[nm]
                    )
                )
                ctrl.add_widget(b)

            btn_exp_json = make_styled_btn("📤 导出预设", (0.14, 0.36, 0.52, 1.0), width_dp=82)
            btn_exp_json.bind(on_release=lambda *_: self.export_preset_json())
            ctrl.add_widget(btn_exp_json)

            btn_imp_json = make_styled_btn("📥 导入预设", (0.24, 0.30, 0.46, 1.0), width_dp=82)
            btn_imp_json.bind(on_release=lambda *_: self.import_preset_json())
            ctrl.add_widget(btn_imp_json)

            ctrl.add_widget(
                Label(
                    text="手指上下拖动节点调节 (±24dB)",
                    font_size=sp(10),
                    color=(0.68, 0.78, 0.90, 1.0),
                )
            )
            box.add_widget(ctrl)

            self.eq_curve_widget = TouchDraggableCurveCanvas(
                control_points=self.preset.eq_points,
                min_db=-24.0,
                max_db=24.0,
                line_rgba=(0.96, 0.62, 0.04, 1.0),
                on_curve_changed=self._on_eq_points_changed,
            )
            box.add_widget(self.eq_curve_widget)
            return box

        def _build_panel_synth(self) -> BoxLayout:
            box = BoxLayout(orientation="vertical", spacing=dp(3))
            top = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28), spacing=dp(4))

            self.btn_synth_play = ToggleButton(
                text="🔊 启动合成器发声",
                size_hint_x=None,
                width=dp(135),
                font_size=sp(11),
                background_normal="",
                background_color=(0.55, 0.22, 0.75, 1.0),
            )
            self.btn_synth_play.bind(on_release=self._on_synth_play_toggled)
            top.add_widget(self.btn_synth_play)

            self.spn_synth_mode = Spinner(
                text="模式A:泛音包络",
                values=["模式A:泛音包络", "模式B:多振荡器", "模式C:数学公式f(x)"],
                size_hint_x=None,
                width=dp(130),
                font_size=sp(11),
                background_normal="",
                background_color=(0.18, 0.25, 0.38, 1.0),
            )
            self.spn_synth_mode.bind(text=self._on_synth_mode_changed)
            top.add_widget(self.spn_synth_mode)

            self.spn_piano_note = Spinner(
                text="C4 (261.6Hz)",
                values=[n[0] for n in FULL_PIANO_NOTES_LIST],
                size_hint_x=None,
                width=dp(118),
                font_size=sp(11),
                background_normal="",
                background_color=(0.16, 0.22, 0.34, 1.0),
            )
            self.spn_piano_note.bind(text=self._on_synth_note_selected)
            top.add_widget(self.spn_piano_note)

            for inst_name in ("小提琴", "单簧管", "长笛", "铜管小号", "管风琴"):
                b = make_styled_btn(inst_name, (0.20, 0.28, 0.42, 1.0), width_dp=64)
                b.bind(
                    on_release=lambda _, nm=inst_name: self.harm_curve_widget.set_points(
                        INSTRUMENT_ENVELOPE_PRESETS[nm]
                    )
                )
                top.add_widget(b)

            box.add_widget(top)

            # 公式输入行 + 泛音曲线触控画布
            mid = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28), spacing=dp(4))
            mid.add_widget(
                Label(text="数学公式 f(x):", size_hint_x=None, width=dp(88), font_size=sp(11))
            )
            self.txt_formula = TextInput(
                text=self.preset.custom_formula,
                multiline=False,
                font_size=sp(11),
                background_color=(0.08, 0.12, 0.20, 1.0),
                foreground_color=(0.95, 0.98, 1.0, 1.0),
            )
            self.txt_formula.bind(text=lambda _, v: setattr(self.preset, "custom_formula", v))
            mid.add_widget(self.txt_formula)

            btn_fm_preset = make_styled_btn("FM金属钟声公式", (0.24, 0.30, 0.44, 1.0), width_dp=108)
            btn_fm_preset.bind(
                on_release=lambda *_: setattr(
                    self.txt_formula, "text", "sin(x + 2.5*sin(3*x)) * exp(-0.5*t)"
                )
            )
            mid.add_widget(btn_fm_preset)
            box.add_widget(mid)

            self.harm_curve_widget = TouchDraggableCurveCanvas(
                control_points=self.preset.harmonic_curve_points,
                min_db=-80.0,
                max_db=0.0,
                line_rgba=(0.66, 0.33, 0.97, 1.0),
                on_curve_changed=lambda pts: setattr(self.preset, "harmonic_curve_points", pts),
            )
            box.add_widget(self.harm_curve_widget)
            return box

        def _build_panel_resample_and_record(self) -> BoxLayout:
            box = BoxLayout(orientation="vertical", spacing=dp(5), padding=[dp(4), dp(2)])

            # 第一行：重采样参数与一键导出（含 5.1 / 7.1 环绕声）
            r1 = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(32), spacing=dp(5))
            self.btn_live_resamp = ToggleButton(
                text="实时重采样预览",
                size_hint_x=None,
                width=dp(116),
                font_size=sp(11),
                background_normal="",
                background_color=(0.16, 0.32, 0.48, 1.0),
            )
            self.btn_live_resamp.bind(
                on_release=lambda b: setattr(self.preset, "resample_live_enabled", b.state == "down")
            )
            r1.add_widget(self.btn_live_resamp)

            self.spn_target_sr = Spinner(
                text="采样率:44100Hz",
                values=[
                    "采样率:8000Hz",
                    "采样率:16000Hz",
                    "采样率:22050Hz",
                    "采样率:44100Hz",
                    "采样率:48000Hz",
                    "采样率:96000Hz",
                ],
                size_hint_x=None,
                width=dp(122),
                font_size=sp(11),
            )
            self.spn_target_sr.bind(
                text=lambda _, v: setattr(
                    self.preset, "target_sample_rate", int(v.split(":")[1].replace("Hz", ""))
                )
            )
            r1.add_widget(self.spn_target_sr)

            self.spn_target_bits = Spinner(
                text="位深:16-bit",
                values=["位深:8-bit", "位深:16-bit", "位深:24-bit"],
                size_hint_x=None,
                width=dp(95),
                font_size=sp(11),
            )
            self.spn_target_bits.bind(
                text=lambda _, v: setattr(
                    self.preset, "target_bit_depth", int(v.split(":")[1].replace("-bit", ""))
                )
            )
            r1.add_widget(self.spn_target_bits)

            self.spn_target_ch = Spinner(
                text="声道:2(立体声)",
                values=["声道:1(单声道)", "声道:2(立体声)", "声道:6(5.1环绕)", "声道:8(7.1环绕)"],
                size_hint_x=None,
                width=dp(125),
                font_size=sp(11),
            )
            self.spn_target_ch.bind(
                text=lambda _, v: setattr(self.preset, "target_channels", int(v.split(":")[1][0]))
            )
            r1.add_widget(self.spn_target_ch)

            self.spn_export_fmt = Spinner(
                text="格式:WAV",
                values=["格式:WAV", "格式:FLAC"],
                size_hint_x=None,
                width=dp(86),
                font_size=sp(11),
            )
            r1.add_widget(self.spn_export_fmt)

            btn_export = make_styled_btn(
                "💾 导出音频文件 (含升降调/EQ/5.1&7.1环绕声)",
                (0.08, 0.55, 0.38, 1.0),
            )
            btn_export.bind(on_release=lambda *_: self.export_current_audio_file())
            r1.add_widget(btn_export)
            box.add_widget(r1)

            # 第二行：手机麦克风录音 & 软件内部播放内录
            r2 = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(32), spacing=dp(5))
            self.spn_rec_src = Spinner(
                text="录音源:软件内部播放内录",
                values=["录音源:软件内部播放内录", "录音源:手机麦克风实时拾音"],
                size_hint_x=None,
                width=dp(178),
                font_size=sp(11),
            )
            self.spn_rec_src.bind(
                text=lambda _, v: setattr(
                    self, "rec_source_mode", "mic" if "麦克风" in v else "internal"
                )
            )
            r2.add_widget(self.spn_rec_src)

            self.spn_rec_ch = Spinner(
                text="录制声道:2(立体声)",
                values=["录制声道:2(立体声)", "录制声道:6(5.1环绕)", "录制声道:8(7.1环绕)"],
                size_hint_x=None,
                width=dp(145),
                font_size=sp(11),
            )
            self.spn_rec_ch.bind(
                text=lambda _, v: setattr(self, "rec_channels_target", int(v.split(":")[1][0]))
            )
            r2.add_widget(self.spn_rec_ch)

            self.btn_record = ToggleButton(
                text="⏺ 开始录音",
                size_hint_x=None,
                width=dp(106),
                font_size=sp(11),
                background_normal="",
                background_color=(0.78, 0.18, 0.24, 1.0),
            )
            self.btn_record.bind(on_release=self._on_record_toggled)
            r2.add_widget(self.btn_record)

            btn_save_rec = make_styled_btn("💾 保存录音文件", (0.15, 0.42, 0.78, 1.0), width_dp=124)
            btn_save_rec.bind(on_release=lambda *_: self.save_recorded_audio())
            r2.add_widget(btn_save_rec)

            self.lbl_rec_info = Label(
                text="状态: 待机 (支持录制软件内录或手机麦克风，并自动写入手机 Music/AudioStudioPro 目录)",
                font_size=sp(10.5),
                color=(0.75, 0.85, 0.95, 1.0),
                halign="left",
                valign="middle",
            )
            self.lbl_rec_info.bind(size=lambda i, v: setattr(i, "text_size", v))
            r2.add_widget(self.lbl_rec_info)
            box.add_widget(r2)

            # 第三行：输出目录提示
            out_dir_lbl = Label(
                text=f"📁 手机/本地默认音频导出路径: {get_writable_data_dir()}",
                font_size=sp(10.5),
                color=(0.56, 0.88, 0.72, 1.0),
            )
            box.add_widget(out_dir_lbl)
            return box

        def _build_panel_piano_and_snapshot(self) -> BoxLayout:
            box = BoxLayout(orientation="vertical", spacing=dp(3))
            ctrl = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28), spacing=dp(4))

            btn_cap = make_styled_btn("📸 截取瞬态", (0.82, 0.42, 0.08, 1.0), width_dp=88)
            btn_cap.bind(on_release=lambda *_: self.capture_audio_snapshot())
            ctrl.add_widget(btn_cap)

            self.spn_snap_win = Spinner(
                text="窗口:±20ms",
                values=["窗口:±10ms", "窗口:±20ms", "窗口:±40ms", "窗口:±100ms"],
                size_hint_x=None,
                width=dp(88),
                font_size=sp(11),
            )
            self.spn_snap_win.bind(
                text=lambda _, v: setattr(
                    self, "snapshot_window_ms", int(v.split("±")[1].replace("ms", ""))
                )
            )
            ctrl.add_widget(self.spn_snap_win)

            btn_raw = make_styled_btn("▶ 原样短促", (0.16, 0.48, 0.36, 1.0), width_dp=80)
            btn_raw.bind(on_release=lambda *_: self.play_snapshot_mode("raw"))
            ctrl.add_widget(btn_raw)

            btn_sus = make_styled_btn("🎹 延音1.5秒", (0.16, 0.42, 0.68, 1.0), width_dp=92)
            btn_sus.bind(on_release=lambda *_: self.play_snapshot_mode("sustain"))
            ctrl.add_widget(btn_sus)

            btn_slow = make_styled_btn("🐢 慢速拉伸", (0.52, 0.25, 0.72, 1.0), width_dp=86)
            btn_slow.bind(on_release=lambda *_: self.play_snapshot_mode("slow"))
            ctrl.add_widget(btn_slow)

            self.spn_slow_fac = Spinner(
                text="慢放:10x",
                values=["慢放:2x", "慢放:5x", "慢放:10x", "慢放:20x"],
                size_hint_x=None,
                width=dp(78),
                font_size=sp(11),
            )
            self.spn_slow_fac.bind(
                text=lambda _, v: setattr(
                    self, "slow_stretch_factor", float(v.split(":")[1].replace("x", ""))
                )
            )
            ctrl.add_widget(self.spn_slow_fac)

            btn_oct_l = make_styled_btn("◀ 左移八度", (0.20, 0.26, 0.36, 1.0), width_dp=82)
            btn_oct_l.bind(on_release=lambda *_: self.piano_widget.scroll_octaves(-7))
            ctrl.add_widget(btn_oct_l)

            btn_oct_r = make_styled_btn("右移八度 ▶", (0.20, 0.26, 0.36, 1.0), width_dp=82)
            btn_oct_r.bind(on_release=lambda *_: self.piano_widget.scroll_octaves(7))
            ctrl.add_widget(btn_oct_r)

            btn_tap = make_styled_btn("🥁 Tap测速", (0.28, 0.24, 0.44, 1.0), width_dp=78)
            btn_tap.bind(on_release=lambda *_: self.on_tap_tempo())
            ctrl.add_widget(btn_tap)

            self.btn_snap_view = ToggleButton(
                text="视图:🎹钢琴",
                size_hint_x=None,
                width=dp(86),
                font_size=sp(11),
                background_normal="",
                background_color=(0.15, 0.38, 0.58, 1.0),
            )
            self.btn_snap_view.bind(on_release=self._on_toggle_snap_view)
            ctrl.add_widget(self.btn_snap_view)

            box.add_widget(ctrl)

            self.snap_view_holder = BoxLayout(orientation="vertical")
            self.piano_widget = TouchPiano88Widget(on_key_pressed=self._on_piano_key_touched)
            self.transient_wave_widget = TransientHarmonicWaveCanvas()
            self.snap_view_holder.add_widget(self.piano_widget)
            box.add_widget(self.snap_view_holder)
            return box

        # -------------------------------------------------------------------
        # 核心音频实时渲染与内录/麦克风回调
        # -------------------------------------------------------------------
        def _on_mic_chunk_received(self, stereo_chunk: np.ndarray, sr: int) -> None:
            with self._lock:
                self._mic_latest_chunk = stereo_chunk
                if self.analysis_source == "mic":
                    self._append_rolling_history(stereo_chunk)
                if self.is_recording and self.rec_source_mode == "mic":
                    self.recorded_chunks.append(stereo_chunk.copy())

        def _append_rolling_history(self, chunk: np.ndarray) -> None:
            n = chunk.shape[0]
            if n <= 0:
                return
            if n >= self._rolling_history.shape[0]:
                self._rolling_history[:] = chunk[-self._rolling_history.shape[0] :]
            else:
                self._rolling_history[:-n] = self._rolling_history[n:]
                self._rolling_history[-n:] = chunk

        def _audio_master_callback(self, frames: int) -> np.ndarray:
            out = np.zeros((frames, 2), dtype=np.float32)

            # 1. 文件播放（带 WSOLA 倍速与半音升降调）
            if self.is_playing_file and self.audio_data.shape[0] > 0:
                blk, next_c = AudioDSPEngine.extract_variable_speed_block(
                    self.audio_data,
                    play_cursor=self.play_cursor,
                    out_frames=frames,
                    speed=self.playback_speed,
                    keep_pitch=self.keep_pitch_on_speed,
                    wsola_state=self._wsola_state,
                    pitch_semitones=self.pitch_semitones,
                    pitch_keep_speed=self.pitch_keep_speed,
                )
                out += blk
                self.play_cursor = next_c

            # 2. 三模式函数波合成器混音
            if self.is_synth_playing:
                mode = self.preset.synth_mode
                if mode == "harmonic_curve":
                    s_blk, _ = AudioDSPEngine.synthesize_harmonic_curve_block(
                        frames,
                        self.sample_rate,
                        self.preset.fundamental_hz,
                        self.preset.num_harmonics,
                        self.preset.harmonic_curve_points,
                        self._synth_phase,
                        self.preset.base_waveform,
                        self.preset.custom_formula,
                    )
                elif mode == "multi_osc":
                    osc_items = [OscillatorItem(**d) for d in self.preset.oscillators]
                    s_blk = AudioDSPEngine.synthesize_multi_osc_block(
                        frames, self.sample_rate, osc_items, self._synth_phase
                    )
                else:
                    s_blk = AudioDSPEngine.synthesize_custom_formula_block(
                        frames,
                        self.sample_rate,
                        self.preset.fundamental_hz,
                        self.preset.custom_formula,
                        self._synth_phase,
                    )
                out += s_blk * 0.65

            # 3. 钢琴点按音符或瞬态回放叠加
            if self._transient_overlay_buf.shape[0] > 0:
                rem = self._transient_overlay_buf.shape[0] - self._transient_overlay_cur
                if rem > 0:
                    take = min(frames, rem)
                    out[:take] += self._transient_overlay_buf[
                        self._transient_overlay_cur : self._transient_overlay_cur + take
                    ]
                    self._transient_overlay_cur += take
                else:
                    self._transient_overlay_buf = np.zeros((0, 2), dtype=np.float32)
                    self._transient_overlay_cur = 0

            # 4. 64-bit 曲线均衡器滤波
            if self.preset.eq_enabled and np.any(np.abs(out) > 1e-7):
                out = self.eq_processor.process_block(out, self.sample_rate, self.preset.eq_points)

            # 5. 实时重采样听感预览
            if self.preset.resample_live_enabled:
                out = AudioDSPEngine.live_resample_effect_block(
                    out,
                    self.sample_rate,
                    self.preset.target_sample_rate,
                    self.preset.target_bit_depth,
                    self.preset.target_channels,
                )

            out = AudioDSPEngine.soft_knee_limiter(out, threshold=0.88)

            with self._lock:
                if self.analysis_source in ("file", "internal"):
                    if self.is_playing_file or self.is_synth_playing or self._transient_overlay_buf.shape[0] > 0:
                        self._append_rolling_history(out)
                if self.is_recording and self.rec_source_mode == "internal":
                    self.recorded_chunks.append(out.copy())

            return out

        def _on_ui_refresh_tick(self, dt: float) -> None:
            # 更新进度条与时间
            total_frames = self.audio_data.shape[0]
            if total_frames > 0:
                cur_s = self.play_cursor / float(self.sample_rate)
                tot_s = total_frames / float(self.sample_rate)
                self.time_label.text = f"{int(cur_s // 60):02d}:{cur_s % 60:04.1f} / {int(tot_s // 60):02d}:{tot_s % 60:04.1f}"
                if self.is_playing_file:
                    self.seek_slider.value = (self.play_cursor / float(total_frames)) * 1000.0

            active_audio = (
                self.is_playing_file
                or self.is_synth_playing
                or self.analysis_source == "mic"
                or self._transient_overlay_buf.shape[0] > 0
            )
            if not active_audio and self.hold_spectrum_on_pause:
                return

            with self._lock:
                chunk = self._rolling_history[-max(2048, self.fft_size) :].copy()

            freqs, mag_db, stats = AudioDSPEngine.compute_fft_spectrum_db(
                chunk, self.sample_rate, self.fft_size
            )
            if self.peak_hold_db is None or len(self.peak_hold_db) != len(mag_db):
                self.peak_hold_db = mag_db.copy()
            else:
                self.peak_hold_db = np.maximum(self.peak_hold_db - 0.35, mag_db)

            peaks = AudioDSPEngine.find_top_n_spectral_peaks(
                freqs, mag_db, top_n=self.preset.peak_annotation_count
            )
            self.spec_canvas.update_spectrum_and_wave(
                freqs, mag_db, self.peak_hold_db, peaks, chunk[-1024:], stats["rms_db"]
            )
            self.piano_widget.set_highlighted_peaks(peaks)

        # -------------------------------------------------------------------
        # 交互事件响应
        # -------------------------------------------------------------------
        def _on_play_toggled(self, btn: ToggleButton) -> None:
            self.is_playing_file = btn.state == "down"
            btn.text = "⏸ 暂停" if self.is_playing_file else "▶ 播放"
            btn.background_color = (0.85, 0.52, 0.08, 1.0) if self.is_playing_file else (0.09, 0.64, 0.29, 1.0)

        def _on_stop_clicked(self) -> None:
            self.is_playing_file = False
            self.btn_play.state = "normal"
            self.btn_play.text = "▶ 播放"
            self.btn_play.background_color = (0.09, 0.64, 0.29, 1.0)
            self.play_cursor = 0
            self.seek_slider.value = 0

        def _on_seek_touch_up(self, slider: Slider, touch) -> None:
            if slider.collide_point(*touch.pos) and self.audio_data.shape[0] > 0:
                self.play_cursor = int((slider.value / 1000.0) * self.audio_data.shape[0])
                self._wsola_state.clear()

        def _on_source_spinner_changed(self, spinner: Spinner, text: str) -> None:
            if "麦克风" in text:
                self.analysis_source = "mic"
                ok, msg = self.mic_capture.start(callback=self._on_mic_chunk_received)
                self.status_label.text = f"🎤 实时音源已切换为【手机麦克风拾音】 | {msg}"
            elif "软件内录" in text:
                self.analysis_source = "internal"
                self.mic_capture.stop()
                self.status_label.text = "🔁 实时音源已切换为【软件内部播放内录】"
            else:
                self.analysis_source = "file"
                self.mic_capture.stop()
                self.status_label.text = "🎵 实时音源已切换为【当前选中音频文件】"

        def _on_speed_changed(self, spinner: Spinner, text: str) -> None:
            for label, val in PLAYBACK_SPEED_OPTIONS:
                if label == text:
                    self.playback_speed = val
                    break

        def _change_semitones(self, delta: int) -> None:
            self._set_semitones(max(-12, min(12, self.pitch_semitones + delta)))

        def _set_semitones(self, semi: int) -> None:
            self.pitch_semitones = semi
            if semi == 0:
                self.btn_pitch_zero.text = "0 原调"
                self.btn_pitch_zero.background_color = (0.16, 0.22, 0.32, 1.0)
            else:
                self.btn_pitch_zero.text = f"{semi:+d} 半音"
                self.btn_pitch_zero.background_color = (0.65, 0.28, 0.12, 1.0)
            self.status_label.text = f"🎵 整曲半音变调已设为: {semi:+d} 半音 ({'变调不变速' if self.pitch_keep_speed else '同步变速'})"

        def _on_peak_count_changed(self, spinner: Spinner, text: str) -> None:
            for label, cnt in PEAK_COUNT_OPTIONS:
                if label == text:
                    self.preset.peak_annotation_count = cnt
                    break

        def _on_log_axis_toggled(self, btn: ToggleButton) -> None:
            self.use_log_freq = btn.state == "down"
            btn.text = "对数轴" if self.use_log_freq else "线性轴"
            self.spec_canvas.use_log_x = self.use_log_freq
            self.spec_canvas._redraw()

        def _on_eq_points_changed(self, pts: List[List[float]]) -> None:
            self.preset.eq_points = pts

        def _on_synth_play_toggled(self, btn: ToggleButton) -> None:
            self.is_synth_playing = btn.state == "down"
            btn.text = "🔇 停止合成发声" if self.is_synth_playing else "🔊 启动合成器发声"

        def _on_synth_mode_changed(self, spinner: Spinner, text: str) -> None:
            if "模式A" in text:
                self.preset.synth_mode = "harmonic_curve"
            elif "模式B" in text:
                self.preset.synth_mode = "multi_osc"
            else:
                self.preset.synth_mode = "custom_formula"

        def _on_synth_note_selected(self, spinner: Spinner, text: str) -> None:
            for label, freq in FULL_PIANO_NOTES_LIST:
                if label == text:
                    self.preset.fundamental_hz = freq
                    break

        def _on_piano_key_touched(self, midi_note: int, freq_hz: float, note_name: str) -> None:
            note_audio = AudioDSPEngine.synthesize_piano_key_note(midi_note, self.sample_rate, 0.80)
            with self._lock:
                self._transient_overlay_buf = note_audio
                self._transient_overlay_cur = 0
                self._append_rolling_history(note_audio[:1024])
            self.status_label.text = f"🎹 触控弹奏琴键: {note_name} (MIDI {midi_note} | {freq_hz:.2f} Hz)"

        def _on_toggle_snap_view(self, btn: ToggleButton) -> None:
            self.snap_view_holder.clear_widgets()
            if btn.state == "down":
                btn.text = "视图:📈分量波"
                self.snap_view_holder.add_widget(self.transient_wave_widget)
                self.capture_audio_snapshot()
            else:
                btn.text = "视图:🎹钢琴"
                self.snap_view_holder.add_widget(self.piano_widget)

        def on_tap_tempo(self) -> None:
            now = time.perf_counter()
            if not hasattr(self, "_tap_times"):
                self._tap_times = []
            self._tap_times = [t for t in self._tap_times if now - t < 3.0]
            self._tap_times.append(now)
            if len(self._tap_times) >= 2:
                intervals = np.diff(self._tap_times)
                bpm = float(np.clip(60.0 / max(0.1, float(np.mean(intervals))), 30.0, 240.0))
                self.preset.bpm_value = round(bpm, 1)
                self.capture_audio_snapshot()
                self.status_label.text = f"🥁 Tap 测速: {self.preset.bpm_value:.1f} BPM (已同步截取当前拍瞬态波形)"
            else:
                self.status_label.text = "🥁 请跟随音乐节拍连续点击「Tap测速」按钮..."

        def export_preset_json(self) -> None:
            out_file = get_writable_data_dir() / "AudioStudio_Preset_v1_1.json"
            try:
                out_file.write_text(self.preset.to_json(), encoding="utf-8")
                self.status_label.text = f"📤 预设 JSON 已导出至: {out_file}"
            except Exception as exc:
                self.status_label.text = f"❌ 预设导出失败: {exc}"

        def import_preset_json(self) -> None:
            in_file = get_writable_data_dir() / "AudioStudio_Preset_v1_1.json"
            if not in_file.is_file():
                self.status_label.text = f"⚠️ 未找到预设文件 {in_file}，请先点击「导出预设」"
                return
            try:
                loaded = AppPresetConfig.from_json(in_file.read_text(encoding="utf-8"))
                self.preset = loaded
                self.eq_curve_widget.set_points(self.preset.eq_points, notify=False)
                self.harm_curve_widget.set_points(self.preset.harmonic_curve_points, notify=False)
                self.txt_formula.text = self.preset.custom_formula
                self.status_label.text = f"📥 已成功加载预设: {in_file}"
            except Exception as exc:
                self.status_label.text = f"❌ 预设导入失败: {exc}"

        def capture_audio_snapshot(self) -> None:
            win_samples = max(256, int((self.snapshot_window_ms * 2.0 / 1000.0) * self.sample_rate))
            with self._lock:
                self.captured_snippet = self._rolling_history[-win_samples:].copy()
            freqs, mag_db, _ = AudioDSPEngine.compute_fft_spectrum_db(
                self.captured_snippet, self.sample_rate, self.fft_size
            )
            peaks = AudioDSPEngine.find_top_n_spectral_peaks(
                freqs, mag_db, top_n=max(1, self.preset.peak_annotation_count)
            )
            if hasattr(self, "transient_wave_widget"):
                self.transient_wave_widget.update_transient_data(
                    self.captured_snippet, self.sample_rate, peaks
                )
            self.status_label.text = f"📸 已截取当前瞬态声音片段 (±{self.snapshot_window_ms}ms, 共 {win_samples} 采样点)"

        def play_snapshot_mode(self, mode: str) -> None:
            if self.captured_snippet.size == 0:
                self.capture_audio_snapshot()
            if mode == "raw":
                buf = AudioDSPEngine.build_raw_snippet_playback(self.captured_snippet, self.sample_rate)
                desc = "原样短促回放"
            elif mode == "sustain":
                buf = AudioDSPEngine.build_sustain_playback(self.captured_snippet, self.sample_rate, 1.5)
                desc = "1.5秒延音重构回放"
            else:
                buf = AudioDSPEngine.build_time_stretched_playback(
                    self.captured_snippet, self.sample_rate, self.slow_stretch_factor, True
                )
                desc = f"{self.slow_stretch_factor:.0f}x 相位声码器慢速拉伸回放"

            with self._lock:
                self._transient_overlay_buf = buf
                self._transient_overlay_cur = 0
            self.status_label.text = f"🔊 正在播放瞬态分析音频: {desc}"

        def load_builtin_demo_track(self) -> None:
            demo_audio, demo_sr = UniversalAudioFormatConverter.generate_demo_polyphonic_track(44100, 12.0)
            self.audio_data = demo_audio
            self.sample_rate = demo_sr
            self.play_cursor = 0
            self.status_label.text = "🎵 已加载内置立体声多声部演示曲 (卡农和弦与旋律, 44.1kHz)"

        def export_current_audio_file(self) -> None:
            if self.audio_data.shape[0] == 0:
                self.status_label.text = "⚠️ 当前无音频数据可导出"
                return
            work = self.audio_data.copy()
            if self.pitch_semitones != 0:
                work = AudioDSPEngine.apply_pitch_shift_offline(
                    work, self.pitch_semitones, self.pitch_keep_speed
                )
            ext = ".flac" if "FLAC" in self.spn_export_fmt.text else ".wav"
            ch = self.preset.target_channels
            ch_tag = f"{ch}ch_5.1" if ch == 6 else (f"{ch}ch_7.1" if ch == 8 else f"{ch}ch")
            semi_tag = f"_pitch{self.pitch_semitones:+d}" if self.pitch_semitones != 0 else ""
            fname = f"AudioStudio_Export_{self.preset.target_sample_rate}Hz_{self.preset.target_bit_depth}bit_{ch_tag}{semi_tag}_{int(time.time())}{ext}"
            out_path = str(get_writable_data_dir() / fname)
            try:
                saved = UniversalAudioFormatConverter.export_and_convert_audio(
                    work,
                    self.sample_rate,
                    out_path,
                    target_sr=self.preset.target_sample_rate,
                    target_bit_depth=self.preset.target_bit_depth,
                    target_channels=ch,
                )
                self.status_label.text = f"✅ 导出成功: {saved}"
            except Exception as exc:
                self.status_label.text = f"❌ 导出失败: {exc}"

        def _on_record_toggled(self, btn: ToggleButton) -> None:
            if btn.state == "down":
                self.recorded_chunks.clear()
                if self.rec_source_mode == "mic":
                    self.mic_capture.start(callback=self._on_mic_chunk_received)
                self.is_recording = True
                btn.text = "⏹ 停止录音"
                self.lbl_rec_info.text = f"🔴 正在录制 ({'手机麦克风' if self.rec_source_mode == 'mic' else '软件内部播放内录'} -> 目标 {self.rec_channels_target} 声道)..."
            else:
                self.is_recording = False
                btn.text = "⏺ 开始录音"
                n_chunks = len(self.recorded_chunks)
                self.lbl_rec_info.text = f"⏹ 录音已停止 (共捕获 {n_chunks} 个音频块，点击「保存录音文件」导出)"

        def save_recorded_audio(self) -> None:
            if not self.recorded_chunks:
                self.lbl_rec_info.text = "⚠️ 暂无录音数据，请先点击「开始录音」"
                return
            raw_rec = np.vstack(self.recorded_chunks)
            ch = self.rec_channels_target
            ch_tag = "5.1_6ch" if ch == 6 else ("7.1_8ch" if ch == 8 else "2ch")
            fname = f"AudioStudio_Record_{self.rec_source_mode}_{ch_tag}_{int(time.time())}.wav"
            out_path = str(get_writable_data_dir() / fname)
            try:
                saved = UniversalAudioFormatConverter.export_and_convert_audio(
                    raw_rec,
                    self.sample_rate,
                    out_path,
                    target_sr=self.sample_rate,
                    target_bit_depth=16,
                    target_channels=ch,
                )
                self.lbl_rec_info.text = f"✅ 录音已保存: {saved}"
                self.status_label.text = f"✅ 录音文件已导出至: {saved}"
            except Exception as exc:
                self.lbl_rec_info.text = f"❌ 保存失败: {exc}"

        # -------------------------------------------------------------------
        # 弹窗：音频文件选择器 & 免责声明与开源协议弹窗
        # -------------------------------------------------------------------
        def show_file_chooser_popup(self) -> None:
            request_android_runtime_permissions()
            modal = ModalView(size_hint=(0.88, 0.86), auto_dismiss=True)
            box = BoxLayout(orientation="vertical", padding=dp(8), spacing=dp(6))

            start_dir = "/sdcard" if is_android_platform() and os.path.isdir("/sdcard") else str(Path.home())
            fc = FileChooserListView(
                path=start_dir,
                filters=["*.wav", "*.mp3", "*.flac", "*.m4a", "*.aac", "*.ogg", "*.opus"],
            )
            box.add_widget(fc)

            btns = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36), spacing=dp(8))
            btn_load = make_styled_btn("✓ 加载选中音频文件", (0.09, 0.60, 0.32, 1.0))

            def _do_load(*_):
                if fc.selection:
                    sel_path = fc.selection[0]
                    try:
                        audio, sr, _ = UniversalAudioFormatConverter.load_and_auto_convert_to_wav(sel_path)
                        self.audio_data = audio
                        self.sample_rate = sr
                        self.play_cursor = 0
                        self.status_label.text = f"✅ 已加载音频: {os.path.basename(sel_path)} ({sr}Hz)"
                        modal.dismiss()
                    except Exception as exc:
                        self.status_label.text = f"❌ 加载失败: {exc}"

            btn_load.bind(on_release=_do_load)
            btn_cancel = make_styled_btn("取消关闭", (0.35, 0.22, 0.25, 1.0))
            btn_cancel.bind(on_release=lambda *_: modal.dismiss())
            btns.add_widget(btn_load)
            btns.add_widget(btn_cancel)
            box.add_widget(btns)
            modal.add_widget(box)
            modal.open()

        def show_disclaimer_popup(self, require_accept: bool = False) -> None:
            modal = ModalView(size_hint=(0.90, 0.88), auto_dismiss=not require_accept)
            box = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(6))

            title_lbl = Label(
                text=f"📜 {APP_TITLE} — 免责声明与开源许可协议 (GNU AGPL v3.0)",
                size_hint_y=None,
                height=dp(26),
                font_size=sp(13),
                color=(0.98, 0.82, 0.25, 1.0),
            )
            box.add_widget(title_lbl)

            sv = ScrollView(size_hint_y=1.0)
            disc_text = load_disclaimer_markdown()
            content_lbl = Label(
                text=disc_text,
                font_size=sp(11),
                color=(0.88, 0.92, 0.96, 1.0),
                size_hint_y=None,
                halign="left",
                valign="top",
            )
            content_lbl.bind(
                width=lambda inst, w: setattr(inst, "text_size", (w - dp(12), None)),
                texture_size=lambda inst, ts: setattr(inst, "height", ts[1] + dp(16)),
            )
            sv.add_widget(content_lbl)
            box.add_widget(sv)

            btm = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36), spacing=dp(8))
            btn_agree = make_styled_btn(
                "✓ 我已完整阅读并同意上述免责声明与开源协议，进入软件",
                (0.09, 0.62, 0.34, 1.0),
            )

            def _on_accept(*_):
                save_disclaimer_accepted()
                modal.dismiss()

            btn_agree.bind(on_release=_on_accept)
            btm.add_widget(btn_agree)

            if require_accept:
                btn_exit = make_styled_btn("拒绝并退出", (0.72, 0.18, 0.22, 1.0), width_dp=110)
                btn_exit.bind(on_release=lambda *_: sys.exit(0))
                btm.add_widget(btn_exit)

            box.add_widget(btm)
            modal.add_widget(box)
            modal.open()

    AudioStudioAndroidApp().run()


if __name__ == "__main__":
    bootstrap_kivy_And_run_app()
