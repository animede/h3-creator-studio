# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""AI 拡大(2 倍・3 倍・4 倍。v1.3.0)。方式の一覧・使えるかの判定・倍率の検証・拡大の実行をここにまとめる。
使う口は 2 つ: 編集タブの書き出し(handlers/edit.py)と、ギャラリーの動画・画像を 1 つ直接拡大するジョブ(handlers/upscale.py の upscale.output)。

方式は 4 つ。どれも任意の道具で、編集タブの「入れる」(scripts/setup.py --only upscale-<方式>)で <tools_dir>(既定 components/upscale)に入れる。
  realesrgan : Real-ESRGAN ncnn-vulkan(Vulkan の動く GPU なら何でも。アニメ向けの realesr-animevideov3 だけ使う)。
               書き出した MP4 → ffmpeg でコマを PNG に → 実行ファイルがフォルダごと拡大 → ffmpeg で元の音声を付けて MP4
  rtxvsr     : NVIDIA RTX Video Super Resolution(PyPI の nvidia-vfx。NVIDIA の利用条件に同意が要るので同梱しない。画面で同意して入れる)。
               Tensor コアのある RTX(compute capability 7.5 以上)と 570 系以降のドライバだけ。scripts/upscale_rtxvsr.py を道具の venv の Python で動かし、
               音声は ffmpeg で元の MP4 から写す
  seedvr2    : SeedVR2(ByteDance Seed の拡散モデルによる動画の高画質化。numz/ComfyUI-SeedVR2_VideoUpscaler の CLI、Apache-2.0)。
               <tools_dir>/seedvr2 に repo(固定のコミット)・.venv(torch cu128)・models(3B の FP8 と VAE、約 3.7GB)。NVIDIA の GPU(7.5 以上)と
               VRAM 6GB 以上。scripts/upscale_seedvr2.py を道具の venv の Python で(cwd は repo)動かす。速さと VRAM は走る直前の空き VRAM と
               出力の画素数で段階を選ぶ(seedvr2_args)。きれいだが遅い(512² → 1024² の 124 コマで 48GB なら約 1 分、24GB なら約 2 分半)ので、
               auto では選ばない。CLI の動画には音声が無いので、ffmpeg で元の動画から付ける
  relayvsr   : RelayVSR(動画だけ・2 倍だけ。拡散モデルが 15 コマごとの基準のコマを描き、小さなモデルが間のコマを作る。Apache-2.0。推論のコードは
               scripts/relayvsr/ に同梱)。<tools_dir>/relayvsr に .venv と 8bit にした重み(終わりで約 12GB)。NVIDIA の RTX 30 以降と VRAM 8GB 以上。
               scripts/upscale_relayvsr.py を道具の venv の Python で動かし、音声は ffmpeg で元の動画から付ける。描き足す細部の強さ(strength、0〜1)を
               選べる。版・置き場所・メモリの見積もりは studio/relayvsr.py。時間がかかるので auto では選ばない
"auto" は、使える方式のうち rtxvsr → realesrgan の順で先のもの。

実行(run_*)は止まる処理なので、ハンドラが asyncio.to_thread で呼ぶ。走っている子プロセスは procs[ジョブの ID] に入れ、ハンドラの中止の口
(handlers/edit.py の cancel_ffmpeg・handlers/upscale.py の cancel)がそこから止める。失敗しても作りかけ(.part・.part.png)とコマのフォルダは残さない。
動画は H.264(yuv420p)なので幅・高さを偶数に切り下げる(アップロードには奇数の寸法もある)。画像は拡大した寸法のまま。
拡大はどの口からでも 1 つずつ(gpu_session)。走る間は GPU を押さえ(scheduler の hold_gpu)、GPU のエンジンに新しい生成を載せない。
"""
import asyncio
import contextlib
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import config, gpu, media, mv_audio, relayvsr
from .jobs import JobCancelled, JobFailed

log = logging.getLogger("studio.upscale")

AUTO = "auto"
MAX_EDGE_DEFAULT = 3840
RTXVSR_QUALITY_DEFAULT = "ULTRA"
NVIDIA_LICENSE_URL = "https://pypi.org/project/nvidia-vfx/"
KINDS = ("video", "image")
# id → 画面の名前(ja / en)、倍率、同意の要る利用条件、道具の名前、setup の --only の対象、setup に足す引数、(あれば)使える種類(既定は動画と画像)
METHODS = OrderedDict([
    ("realesrgan", {"ja": "Real-ESRGAN(アニメ向け)", "en": "Real-ESRGAN (anime)", "scales": (2, 3, 4), "license_url": None,
                    "tool": "realesrgan", "target": "upscale-realesrgan", "install_args": ()}),
    ("rtxvsr", {"ja": "RTX Video Super Resolution", "en": "RTX Video Super Resolution", "scales": (2, 3, 4), "license_url": NVIDIA_LICENSE_URL,
                "tool": "rtxvsr", "target": "upscale-rtxvsr", "install_args": ("--accept-nvidia-license",)}),
    ("seedvr2", {"ja": "SeedVR2(高画質・時間がかかります)", "en": "SeedVR2 (high quality, slow)", "scales": (2, 3, 4), "license_url": None,
                 "tool": "seedvr2", "target": "upscale-seedvr2", "install_args": ()}),
    ("relayvsr", {"ja": "RelayVSR(動画専用・高画質・2 倍)", "en": "RelayVSR (video only, high quality, 2×)", "scales": (relayvsr.SCALE,), "license_url": None,
                  "tool": "relayvsr", "target": "upscale-relayvsr", "install_args": (), "kinds": ("video",)}),
])
AUTO_ORDER = ("rtxvsr", "realesrgan")            # auto で先に選ぶ順(RTX VSR のほうが速く、きれい)。SeedVR2 と RelayVSR は遅いので、黙って選ばない
VACATE_METHODS = ("seedvr2", "relayvsr")          # VRAM を大きく使うので、始める前に GPU のエンジンと同梱 LLM を降ろす方式(gpu_session)
REALESRGAN_RELEASE = {
    "linux": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-ubuntu.zip",
    "win32": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-windows.zip",
}
REALESRGAN_MODEL = "realesr-animevideov3"
RTXVSR_SCRIPT = config.REPO_ROOT / "scripts" / "upscale_rtxvsr.py"
RTXVSR_MIN_COMPUTE_CAP = 7.5                     # Turing(RTX 20)以降。Tensor コアの無い GTX では nvidia-vfx が動かない
RTXVSR_MIN_DRIVER = {"win32": (570, 65), "linux": (570, 190)}
SMI_FIELDS = ["name", "driver_version", "compute_cap", "memory.total"]     # 1 回の nvidia-smi で RTX VSR と SeedVR2 の両方の条件を見る
SEEDVR2_REPO_URL = "https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler.git"
SEEDVR2_COMMIT = "f7362118d67db1045f4374428a0f5c814c7d0b7a"     # 2026-11-26。CLI の引数・ログの行・出力の名前はこの版で確かめた(上流は CLI をよく変える)
SEEDVR2_DIT = "seedvr2_ema_3b_fp8_e4m3fn.safetensors"         # 3B の FP8(約 3.2GB)。FP8 のまま持ち、計算の時に戻すので Ampere・Turing でも動く
SEEDVR2_VAE = "ema_vae_fp16.safetensors"                       # 約 480MB
SEEDVR2_MODEL_MIN_BYTES = 100 * 1024 * 1024                   # これより小さいモデルのファイルは、取得の途中で止まったもの
SEEDVR2_SCRIPT = config.REPO_ROOT / "scripts" / "upscale_seedvr2.py"
SEEDVR2_MIN_COMPUTE_CAP = 7.5                    # Turing(RTX 20・GTX 16)以降で確かめた範囲。bf16 の無い GPU は fp16 に落として動く
SEEDVR2_MIN_VRAM_MIB = int(5.5 * 1024)           # 6GB のカード(6144 MiB。少し小さく見えるものもある)は通し、4GB は断る(5GB に絞って動くことを確かめた)
SEEDVR2_STALL_S = 1800                           # 小さな GPU では、デコードの 1 バッチ(進みの行の間)に何分もかかる
SEEDVR2_OVERLAP = 4                              # 動画のバッチの境目で重ねるコマ数(境目のちらつきが大きく減った。2026-11-29 の実測)
# 空き VRAM(GiB、走る直前に測る)の下限 → 動画の batch_size(4n+1)、VAE の分割上限(GiB。configs_3b/main.yaml の vae.memory_limit、既定 0.5)、
# 載せ方の引数。512² → 1024² の 124 コマの実測(2026-11-29): 48GB は batch 61 で 75 秒(VAE 2.0 で 61 秒、山 24GB → 33GB)、
# 8GB に絞って batch 21・ブロックの入れ替え・512 の分割で 130 秒(山 8.6GB)、5GB に絞って batch 13・384 の分割で 219 秒(山 5.2GB)。
# VAE の分割上限 2.0 は 24GB では OOM か遅くなったので、40GB 以上の空きのときだけ。
# 段の下限は出力 1024²(SEEDVR2_REF_PIXELS)での値。大きな出力は、空き VRAM を画素数の比で割り引いてから段を選ぶ
# (24GB の GPU で 1532×1526 を batch 29 にすると VAE のエンコードで OOM、割り引いて選ぶ batch 21・768 の分割なら山 13.8GB で通った)
_OFFLOAD = ("--dit_offload_device", "cpu", "--vae_offload_device", "cpu")
_SWAP = ("--blocks_to_swap", "32", "--swap_io_components")
# 重み(DiT 3.2GB + VAE 0.5GB)を CPU へ逃がすか・ブロックを入れ替えるかは、出力の大きさではなく空き VRAM そのもので決める。大きな出力で段を
# 下げたとき、48GB の GPU でも重みを逃がしていて遅く、PC のメモリも余計に使っていた(2026-11-29、640×800 の 30 秒を ×4)
SEEDVR2_WEIGHTS_RESIDENT_GIB = 16                # これ以上空いていれば、重みは GPU に置いたまま(逃がさない・入れ替えない)
SEEDVR2_WEIGHTS_OFFLOAD_GIB = 10                 # これ以上なら CPU へ逃がすだけ(ブロックは入れ替えない)。未満は入れ替えも
# PC のメモリ: CLI は 1 回に読んだコマの出力を全部 PC のメモリに持ち、書き出す前に写しも作る。640×800 の 720 コマを ×4(2560×3200)にしたら
# 88GB に達して、メモリ不足で強制終了された(2026-11-29、RAM 94GB)。実測は出力の 1 画素あたり約 15 バイト。--chunk_size で、読んで書き出す
# 単位を PC のメモリの空きに収める(つなぎ目は CLI が前のチャンクの最後のコマを重ねてつなぐ)
SEEDVR2_RAM_BYTES_PER_PIXEL = 16
SEEDVR2_RAM_BASE_GIB = 6                         # 走らせるだけで使う分(torch・CUDA・CPU へ逃がした重み)
SEEDVR2_RAM_CHUNK_MAX_GIB = 24                   # 大きな PC でも、1 チャンクにはこれ以上使わない
SEEDVR2_RAM_CHUNK_MIN_GIB = 2


def _tiled(size: int) -> tuple:
    return ("--vae_encode_tiled", "--vae_decode_tiled", "--vae_encode_tile_size", str(size), "--vae_decode_tile_size", str(size))


SEEDVR2_TIERS = (
    (40, 61, 2.0, ()),
    (20, 29, 0.5, ()),
    (10, 21, 0.5, _OFFLOAD + _tiled(768)),
    (7, 21, 0.5, _SWAP + _OFFLOAD + _tiled(512)),
    (0, 13, 0.5, _SWAP + _OFFLOAD + _tiled(384)),
)
SEEDVR2_REF_PIXELS = 1024 * 1024                 # 段の下限を測った出力の画素数
SEEDVR2_UNKNOWN_FREE_MIB = 8 * 1024              # 空き VRAM が測れなければ 8GB とみなす(1024² なら 7〜10GB の段。8GB の実測が通った組み合わせ)
# これ未満の段は、PyTorch の確保を伸び縮みする区画にする(断片化で OOM にしない)。24GB の GPU で batch 29 は、20GB に絞ると既定の確保では
# デコードで OOM、伸び縮みする区画なら通った(2026-11-29)。40GB 以上の段は CLI の既定(cudaMallocAsync)のまま(速さはそれで測った)
SEEDVR2_EXPANDABLE_BELOW_GIB = 40
RELAYVSR_SCRIPT = config.REPO_ROOT / "scripts" / "upscale_relayvsr.py"
RELAYVSR_STALL_S = 1800                          # 初回は計算の部品の組み立てと重みの読み込みで、最初の進みの行まで時間がかかる
RELAYVSR_LOADED, RELAYVSR_DONE = 0.03, 0.95      # 進みの範囲: 拡大の始まり・終わり(残りは音声を付ける段)
RELAYVSR_OS_VRAM_GIB, RELAYVSR_OS_RAM_GIB = 0.8, 3.0      # ほかのアプリを閉じても空かない量の目安(総量から引いて、どうしても動かない大きさを先に断る)
SEEDVR2_INPUTS = (".mp4", ".m4v", ".mov")        # OpenCV でコマ数をそのまま読める入れ物。ほか(webm など)は先に MP4 にしてから渡す
POLL_S = 0.5                                     # 子プロセスの進みを見る間隔
STALL_S = 600                                    # 進みがこれだけ止まったら、止まったと見て中止する(Vulkan のドライバが固まる、など)
LOG_TAIL_LINES = 40
GPU_WAIT_POLL_S = 1.0                            # GPU のエンジンの生成が終わるのを待つ間隔(wait_gpu_idle)
MSG_WAIT_GPU = "GPU の生成が終わるのを待っています"
MSG_WAIT_UPSCALE = "ほかの拡大が終わるのを待っています"
MSG_VACATE = "GPU を空けています(ほかのエンジンを GPU から降ろします)"
MSG_SEEDVR2_OOM = "拡大に失敗しました(SeedVR2): GPU のメモリが足りませんでした。大きさを下げるか、GPU を使うほかのアプリを閉じてください"
MSG_RELAYVSR_OOM = "拡大に失敗しました(RelayVSR): GPU のメモリが足りませんでした。小さい動画で試すか、GPU を使うほかのアプリを閉じてください"
MSG_RELAYVSR_RAM = "拡大に失敗しました(RelayVSR): PC のメモリ(RAM)が足りませんでした。小さい動画で試すか、ほかのアプリを閉じてください"
WORK_DIRNAME = "upscale"                         # ギャラリーの拡大の作業フォルダ outputs/upscale/<ジョブの ID>(再起動のたびに丸ごと消す)
IMAGE_INPUTS = (".png", ".jpg", ".jpeg", ".webp")   # Real-ESRGAN の実行ファイルがそのまま読める画像。ほかは PNG にしてから渡す
AUDIO_COPY, AUDIO_AAC = "copy", "aac"            # 元の音声をそのまま写すか、AAC にし直すか(MP4 に入らない音声: webm の Vorbis など)


# ---- 置き場所 ----

def _settings(settings):
    return config.settings if settings is None else settings


def _cfg(settings) -> dict:
    """設定の [upscale] 表。Settings.upscale か、生の設定 Settings.data["upscale"]。無ければ空。"""
    for attr in ("upscale", "data"):
        v = getattr(settings, attr, None)
        if attr == "data" and isinstance(v, dict):
            v = v.get("upscale")
        if isinstance(v, dict):
            return v
    return {}


def tools_dir(settings=None) -> Path:
    """道具の置き場所: [upscale] tools_dir(既定 components/upscale。リポジトリ直下からの相対か絶対パス)。"""
    s = _settings(settings)
    root = Path(getattr(s, "root", None) or config.REPO_ROOT)
    p = Path(str(_cfg(s).get("tools_dir") or config.UPSCALE_DEFAULTS["tools_dir"])).expanduser()
    return p if p.is_absolute() else root / p


def max_edge(settings=None) -> int:
    try:
        return max(256, int(_cfg(_settings(settings)).get("max_edge") or MAX_EDGE_DEFAULT))
    except (TypeError, ValueError):
        return MAX_EDGE_DEFAULT


def rtxvsr_quality(settings=None) -> str:
    return str(_cfg(_settings(settings)).get("rtxvsr_quality") or RTXVSR_QUALITY_DEFAULT).strip().upper() or RTXVSR_QUALITY_DEFAULT


def relayvsr_strength(settings=None) -> float:
    """[upscale] relayvsr_strength: 描き足す細部の強さの既定(0〜1)。読めない・範囲の外なら STRENGTH_DEFAULT。"""
    try:
        v = float(_cfg(_settings(settings)).get("relayvsr_strength", relayvsr.STRENGTH_DEFAULT))
    except (TypeError, ValueError):
        return relayvsr.STRENGTH_DEFAULT
    return v if 0 <= v <= 1 else relayvsr.STRENGTH_DEFAULT


def relayvsr_home(settings=None) -> Path:
    return tools_dir(settings) / "relayvsr"


def realesrgan_dir(settings=None) -> Path:
    return tools_dir(settings) / "realesrgan"


def realesrgan_exe(settings=None, plat: str = None) -> Path:
    name = "realesrgan-ncnn-vulkan" + (".exe" if (plat or sys.platform) == "win32" else "")
    return realesrgan_dir(settings) / name


def rtxvsr_venv(settings=None) -> Path:
    return tools_dir(settings) / "rtxvsr" / ".venv"


def rtxvsr_python(settings=None, plat: str = None) -> Path:
    return mv_audio.venv_python(rtxvsr_venv(settings), plat)


def seedvr2_dir(settings=None) -> Path:
    return tools_dir(settings) / "seedvr2"


def seedvr2_repo(settings=None) -> Path:
    """SeedVR2 の本体(git の取得物。固定のコミット SEEDVR2_COMMIT)。CLI はここを cwd にして動かす。"""
    return seedvr2_dir(settings) / "repo"


def seedvr2_venv(settings=None) -> Path:
    return seedvr2_dir(settings) / ".venv"


def seedvr2_python(settings=None, plat: str = None) -> Path:
    return mv_audio.venv_python(seedvr2_venv(settings), plat)


def seedvr2_models(settings=None) -> Path:
    """モデルの置き場所(CLI の --model_dir。.safetensors が直下にあるフォルダ)。"""
    return seedvr2_dir(settings) / "models"


def seedvr2_model_ok(path) -> bool:
    """モデルのファイルがあり、取得の途中で止まったものでない(SEEDVR2_MODEL_MIN_BYTES 以上)。"""
    try:
        return Path(path).stat().st_size >= SEEDVR2_MODEL_MIN_BYTES
    except OSError:
        return False


def seedvr2_missing(settings=None, plat: str = None) -> list:
    """SeedVR2 の足りないもの(venv の Python・本体・モデル 2 つ)。空なら入っている。"""
    models = seedvr2_models(settings)
    parts = [(seedvr2_python(settings, plat), "python"), (seedvr2_repo(settings) / "inference_cli.py", "repo"),
             (models / SEEDVR2_DIT, "dit"), (models / SEEDVR2_VAE, "vae")]
    return [name for path, name in parts if not (seedvr2_model_ok(path) if name in ("dit", "vae") else path.is_file())]


# ---- 使えるか ----

def _version_tuple(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(text or "")))


def rtxvsr_gpu_ok(fields: Optional[list], plat: str = None) -> tuple:
    """nvidia-smi の [name, driver_version, compute_cap] から、RTX Video Super Resolution が動く GPU か → (使えるか, 使えない理由(日本語)か None)。
    Tensor コアのある Turing 以降(compute capability 7.5 以上)と、nvidia-vfx の要るドライバ(Windows 570.65 / Linux 570.190 以降)。"""
    plat = plat or sys.platform
    if not fields or len(fields) < 3:
        return False, "NVIDIA の GPU の情報を読めません(nvidia-smi が無いか古い)。RTX Video Super Resolution は NVIDIA の RTX だけで使えます"
    name, driver, cap = (str(x).strip() for x in fields[:3])
    try:
        cap_value = float(cap)
    except ValueError:
        return False, f"GPU の世代(compute capability)を読めません: {cap}"
    if cap_value < RTXVSR_MIN_COMPUTE_CAP:
        return False, f"{name} は RTX Video Super Resolution に対応していません(Tensor コアのある RTX 20 以降が要ります)"
    need = RTXVSR_MIN_DRIVER["win32" if plat == "win32" else "linux"]
    if _version_tuple(driver) < need:
        return False, f"NVIDIA のドライバが古いです({driver})。RTX Video Super Resolution には {'.'.join(map(str, need))} 以降が要ります"
    return True, None


def seedvr2_gpu_ok(fields: Optional[list]) -> tuple:
    """nvidia-smi の [name, driver_version, compute_cap, memory.total] から、SeedVR2 が動く GPU か → (使えるか, 使えない理由(日本語)か None)。
    NVIDIA の Turing 以降(compute capability 7.5 以上)と VRAM 6GB 以上(5GB に絞って動くことを確かめた。それより小さいと 1 バッチも載らない)。"""
    if not fields or len(fields) < 4:
        return False, "NVIDIA の GPU の情報を読めません(nvidia-smi が無いか古い)。SeedVR2 は NVIDIA の GPU だけで使えます"
    name, cap, total = str(fields[0]).strip(), str(fields[2]).strip(), str(fields[3]).strip()
    try:
        cap_value = float(cap)
    except ValueError:
        return False, f"GPU の世代(compute capability)を読めません: {cap}"
    if cap_value < SEEDVR2_MIN_COMPUTE_CAP:
        return False, f"{name} は SeedVR2 に対応していません(RTX 20 / GTX 16 以降の NVIDIA の GPU が要ります)"
    try:
        total_mib = int(float(total))
    except ValueError:
        return False, f"GPU のメモリの量を読めません: {total}"
    if total_mib < SEEDVR2_MIN_VRAM_MIB:
        return False, f"{name} の VRAM({total_mib / 1024:.1f}GB)では SeedVR2 を動かせません(6GB 以上が要ります)"
    return True, None


def relayvsr_gpu_ok(fields: Optional[list]) -> tuple:
    """nvidia-smi の [name, driver_version, compute_cap, memory.total] から、RelayVSR が動く GPU か → (使えるか, 使えない理由(日本語)か None)。
    NVIDIA の Ampere 以降(compute capability 8.0 以上)と VRAM 8GB 以上(8GB のノートで動くことを確かめた)。"""
    if not fields or len(fields) < 4:
        return False, "NVIDIA の GPU の情報を読めません(nvidia-smi が無いか古い)。RelayVSR は NVIDIA の GPU だけで使えます"
    name, cap, total = str(fields[0]).strip(), str(fields[2]).strip(), str(fields[3]).strip()
    try:
        cap_value = float(cap)
    except ValueError:
        return False, f"GPU の世代(compute capability)を読めません: {cap}"
    if cap_value < relayvsr.MIN_COMPUTE_CAP:
        return False, f"{name} は RelayVSR に対応していません(RTX 30 以降の NVIDIA の GPU が要ります)"
    try:
        total_mib = int(float(total))
    except ValueError:
        return False, f"GPU のメモリの量を読めません: {total}"
    if total_mib < relayvsr.MIN_VRAM_MIB:
        return False, f"{name} の VRAM({total_mib / 1024:.1f}GB)では RelayVSR を動かせません(8GB 以上が要ります)"
    return True, None


def relayvsr_memory_problem(width: int, height: int, free_vram: float, avail_ram: float, home=None) -> Optional[str]:
    """入力 width×height の動画を拡大するのに、VRAM(空き、バイト)か RAM(空き、バイト)が足りなければ、その理由(日本語)。足りれば None。"""
    p = relayvsr.plan(relayvsr.tokens_of(width, height), free_vram, avail_ram, relayvsr.block_bytes(home))
    if not p["vram_fits"]:
        return (f"RelayVSR で {width}×{height} の動画を拡大するには、GPU のメモリの空きが約 {p['vram_need_gib']}GB 要ります(使えるのは約 {max(0.0, free_vram) / relayvsr.GIB:.1f}GB)。"
                "小さい動画で試すか、ほかの方式を選んでください")
    if not p["ram_fits"]:
        return (f"RelayVSR で {width}×{height} の動画を拡大するには、PC のメモリ(RAM)の空きが約 {p['ram_need_gib']}GB 要ります(使えるのは約 {max(0.0, avail_ram) / relayvsr.GIB:.1f}GB)。"
                "ほかのアプリを閉じるか、小さい動画で試すか、ほかの方式を選んでください")
    return None


def _total_ram() -> int:
    import psutil      # 管理役の依存(gpu.py と同じ)
    return int(psutil.virtual_memory().total)


def _gpu_fields() -> Optional[list]:
    return gpu.smi_fields(SMI_FIELDS)


def status(settings=None, smi: Callable[[], Optional[list]] = None, plat: str = None) -> dict:
    """方式ごとの、入っているか・使えるか・使えない理由(hint)。auto_method は auto で選ばれる方式(使えるものが無ければ None)。
    installable は画面の「入れる」を出すか(まだ入っていなくて、入れれば使える GPU)。"""
    s, plat = _settings(settings), plat or sys.platform
    smi = smi or _gpu_fields
    out, fields = [], ()
    for mid, m in METHODS.items():
        label, hint, installable = m["ja"], None, False
        if m["tool"] == "realesrgan":
            exe = realesrgan_exe(s, plat)
            installed = exe.is_file()
            if not installed:
                if exe.parent.is_dir():
                    hint = f"{label} の実行ファイル(Vulkan)が見つかりません: {exe}。「入れる」でもう一度入れてください"
                else:
                    hint = f"{label}が入っていません。拡大の欄の「入れる」で入れてください"
                installable = True
        elif m["tool"] == "seedvr2":
            if fields == ():
                fields = smi()                   # nvidia-smi は 1 回だけ(RTX VSR と共通)
            ok, reason = seedvr2_gpu_ok(fields)
            missing = seedvr2_missing(s, plat)
            installed = not missing
            if not ok:
                hint = reason
            elif not installed:
                hint = (f"{label}の導入が途中で止まっています。拡大の欄の「入れる」でもう一度入れてください(続きから入れます)"
                        if seedvr2_dir(s).is_dir() else f"{label}が入っていません。拡大の欄の「入れる」で入れてください(約 7GB のダウンロードです)")
                installable = True
        elif m["tool"] == "relayvsr":
            if fields == ():
                fields = smi()
            ok, reason = relayvsr_gpu_ok(fields)
            home = relayvsr_home(s)
            installed = not relayvsr.missing(home, plat)
            if not ok:
                hint = reason
            elif not installed:
                hint = (f"{label}の導入が途中で止まっています。拡大の欄の「入れる」でもう一度入れてください(続きから入れます)"
                        if home.is_dir() else f"{label}が入っていません。拡大の欄の「入れる」で入れてください(約 13GB のダウンロードです)")
                installable = True
        else:
            if fields == ():
                fields = smi()
            ok, reason = rtxvsr_gpu_ok(fields, plat)
            installed = rtxvsr_python(s, plat).is_file()
            if not ok:
                hint = reason
            elif not installed:
                hint = f"{label}が入っていません。拡大の欄の「入れる」で入れてください(NVIDIA の利用条件への同意が要ります)"
                installable = True
        out.append({"id": mid, "label": label, "label_en": m["en"], "scales": list(m["scales"]), "installed": installed,
                    "usable": installed and hint is None, "installable": installable, "hint": hint, "license_url": m["license_url"],
                    "kinds": list(m.get("kinds", KINDS)), "strength": relayvsr_strength(s) if mid == "relayvsr" else None})
    usable = {x["id"] for x in out if x["usable"]}
    return {"methods": out, "default": AUTO, "auto_method": next((mid for mid in AUTO_ORDER if mid in usable), None),
            "vram_mib": _total_vram_mib(fields)}


def _total_vram_mib(fields) -> Optional[int]:
    """SMI_FIELDS の答えから、GPU のメモリの総量(MiB)。読めなければ None。"""
    try:
        return int(float(str(fields[3]).strip()))
    except (TypeError, ValueError, IndexError):
        return None


def even_size(width: int, height: int) -> tuple:
    """H.264(yuv420p)で作れる寸法(偶数に切り下げる)。奇数なら右と下を 1px 削る(encode_args の crop・upscale_rtxvsr.py と同じ)。"""
    return int(width) - int(width) % 2, int(height) - int(height) % 2


def parse_strength(value, settings=None) -> float:
    """描き足す細部の強さ(0〜1)。無ければ設定の既定。数でない・範囲の外なら ValueError。"""
    if value in (None, ""):
        return relayvsr_strength(settings)
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = -1.0
    if not 0 <= v <= 1:              # nan もここで落ちる
        raise ValueError("細部の強さは 0〜1 の数で指定してください")
    return round(v, 2)


def resolve(settings, method, scale, width: int, height: int, max_edge_px: int = None, st: dict = None, kind: str = "video", strength=None) -> Optional[dict]:
    """拡大の指定を検証し、{"method": 実際の方式, "scale", "width", "height"(拡大後)} にする。倍率 1 か方式なしなら None(拡大しない)。
    不正・使えないなら ValueError(日本語)。st は status() の結果(渡さなければ調べる)。kind が video なら拡大後の寸法を偶数に切り下げる。
    strength は描き足す細部の強さ(relayvsr だけが使い、戻りにも足す。無ければ設定の既定)。"""
    if method in (None, "") or scale in (None, "", 1, "1"):
        return None
    try:
        scale = int(str(scale).strip())          # 2.5 のような半端な倍率は通さない(int(2.5) は 2 になる)
    except (TypeError, ValueError):
        raise ValueError("拡大の倍率は 2 / 3 / 4 のいずれかです") from None
    if scale == 1:
        return None
    method = str(method).strip().lower()
    if method != AUTO and method not in METHODS:
        raise ValueError(f"拡大の方式が不明です: {method}")
    st = st if st is not None else status(settings)
    by_id = {x["id"]: x for x in st["methods"]}
    if method == AUTO:
        method = st.get("auto_method")
        if not method and by_id.get("seedvr2", {}).get("usable"):
            raise ValueError("「自動」は時間のかかる SeedVR2 を選びません。方式で SeedVR2 を選ぶか、Real-ESRGAN か RTX Video Super Resolution を入れてください")
        if not method and kind != "image" and by_id.get("relayvsr", {}).get("usable"):          # 画像では選べないので勧めない
            raise ValueError("「自動」は時間のかかる RelayVSR を選びません。方式で RelayVSR を選ぶか、Real-ESRGAN か RTX Video Super Resolution を入れてください")
        if not method:
            raise ValueError("拡大の方式が入っていません。拡大の欄の「入れる」で Real-ESRGAN か RTX Video Super Resolution を入れてください")
    elif not by_id[method]["usable"]:
        raise ValueError(by_id[method]["hint"] or f"{METHODS[method]['ja']}は使えません")
    if kind not in METHODS[method].get("kinds", KINDS):
        raise ValueError(f"{short_label(method)} は動画だけに使えます。画像はほかの方式を選んでください")
    if scale not in METHODS[method]["scales"]:
        raise ValueError(f"{METHODS[method]['ja']}の倍率は {' / '.join(map(str, METHODS[method]['scales']))} のいずれかです")
    w, h = int(width) * scale, int(height) * scale
    if kind == "video":
        w, h = even_size(w, h)
    limit = int(max_edge_px) if max_edge_px else max_edge(settings)
    if max(w, h) > limit:
        raise ValueError(f"拡大後の長辺が {limit}px を超えます({w}×{h})。大きさを下げてください")
    out = {"method": method, "scale": scale, "width": w, "height": h}
    if method == "relayvsr":
        out["strength"] = parse_strength(strength, settings)
        if st.get("vram_mib"):           # この PC では、ほかのアプリを全部閉じても足りない大きさ(空きの量は、走る直前にもう一度確かめる)
            problem = relayvsr_memory_problem(int(width), int(height), st["vram_mib"] * 1024 ** 2 - RELAYVSR_OS_VRAM_GIB * relayvsr.GIB,
                                              _total_ram() - RELAYVSR_OS_RAM_GIB * relayvsr.GIB, relayvsr_home(settings))
            if problem:
                raise ValueError(problem)
    return out


def shown_params(up: dict) -> dict:
    """生成物・台帳に残す拡大の指定: 方式・倍率と、あれば細部の強さ。"""
    out = {"method": up.get("method"), "scale": int(up["scale"]) if up.get("scale") is not None else None}
    return out if up.get("strength") is None else {**out, "strength": up["strength"]}


def check_params(up, state: dict) -> dict:
    """ジョブの params["upscale"](EditManager が resolve した辞書)の形を確かめる(方式・倍率と、拡大後の寸法)。不正なら ValueError。"""
    if not isinstance(up, dict):
        raise ValueError("upscale は {method, scale} の辞書で指定してください")
    method = str(up.get("method") or "").strip().lower()
    if method not in METHODS:
        raise ValueError(f"拡大の方式が不明です: {method}")
    try:
        scale = int(str(up.get("scale")).strip())
    except (TypeError, ValueError):
        raise ValueError("拡大の倍率は 2 / 3 / 4 のいずれかです") from None
    if scale not in METHODS[method]["scales"]:
        raise ValueError(f"{METHODS[method]['ja']}の倍率は {' / '.join(map(str, METHODS[method]['scales']))} のいずれかです")
    out = {"method": method, "scale": scale, "width": int(state["width"]) * scale, "height": int(state["height"]) * scale}
    if method == "relayvsr":
        out["strength"] = parse_strength(up.get("strength"))
    return out


def gpu_busy(ctx) -> bool:
    """GPU のエンジンに仕事が割り当てられているか(scheduler の _busy。無ければ False)。拡大の道具は VRAM を 1GB ほど使うので、6〜8GB の GPU で
    MiniMax-H3 の生成の最中に動かすと生成のほうが OOM になりかねない。生成が終わるまで待つための判定。"""
    busy = getattr(getattr(ctx, "sched", None), "_busy", None)
    if not isinstance(busy, dict):
        return False
    return any(int(n or 0) > 0 for n in busy.values())


async def wait_gpu_idle(job, ctx) -> None:
    """GPU のエンジン(MiniMax-H3 など)の生成が終わるまで待つ(gpu_busy)。拡大の道具は VRAM を 1GB ほど使うので、6〜8GB の GPU で
    生成と重なると生成のほうが OOM になりかねない。待っている間も中止できる。編集の書き出しとギャラリーの拡大の両方が使う。"""
    waiting = False
    while gpu_busy(ctx):
        if job.cancel_requested:
            raise JobCancelled()
        if not waiting:
            job.message, waiting = MSG_WAIT_GPU, True
        await asyncio.sleep(GPU_WAIT_POLL_S)
    if job.cancel_requested:
        raise JobCancelled()


def short_label(method: str) -> str:
    """方式の短い名前(括弧の前): 「SeedVR2(高画質・時間がかかります)」→「SeedVR2」。進みの文や GPU を押さえる理由に使う。"""
    return re.split(r"[(（]", METHODS[method]["ja"])[0].strip()


@dataclass
class GpuSession:
    """gpu_session の中で、拡大の実行に渡すもの。free_mib は SeedVR2 と RelayVSR のときだけ、GPU を空けた直後に測った空き VRAM(MiB。測れなければ None)。"""
    method: str
    free_mib: Optional[int] = None


_session_lock = asyncio.Lock()        # 拡大は、どの口(編集の書き出し・ギャラリー)からでも 1 つずつ


@contextlib.asynccontextmanager
async def gpu_session(job, ctx, method: str):
    """拡大の実行を囲む: ほかの拡大が終わるのを待ち(1 つずつ)、GPU を押さえ(scheduler の hold_gpu。GPU のエンジンに新しい生成を載せない)、
    走っている GPU の生成が終わるのを待つ(wait_gpu_idle)。SeedVR2 と RelayVSR(VACATE_METHODS)は VRAM を大きく使うので、さらに管理役の LLM と、仕事中でないエンジンを
    GPU から降ろし(vacate_gpu)、空き VRAM を測る(段階の選択に使う)。どの待ちの間も中止でき(JobCancelled)、抜けるときは、成功・失敗・中止の
    どれでも押さえを外す(外すと scheduler が JobRunner に割り当てを見直させる)。ctx.sched に押さえの口が無ければ(テストの偽物)、押さえずに進む。"""
    waiting = False
    while _session_lock.locked():         # 取れるようになるまで見張る(取る瞬間は await を挟まないので、2 つが同時に取ることはない)
        if job.cancel_requested:
            raise JobCancelled()
        if not waiting:
            job.message, waiting = MSG_WAIT_UPSCALE, True
        await asyncio.sleep(GPU_WAIT_POLL_S)
    if job.cancel_requested:
        raise JobCancelled()
    await _session_lock.acquire()          # 空いているので待たずに取れる
    sched = getattr(ctx, "sched", None)
    hold, release = getattr(sched, "hold_gpu", None), getattr(sched, "release_gpu", None)
    held = False
    try:
        if callable(hold) and callable(release):
            hold(job.id, f"AI 拡大({short_label(method)})が GPU を使っています")
            held = True
        await wait_gpu_idle(job, ctx)
        session = GpuSession(method)
        if method in VACATE_METHODS:
            job.message = MSG_VACATE
            llm = getattr(ctx, "llm", None)
            if llm is not None:
                await llm.release_before_gpu()          # 同梱 LLM が GPU に持っている VRAM(数 GB)を返す
            vacate = getattr(sched, "vacate_gpu", None)
            if callable(vacate):
                released = await vacate()
                if released:
                    log.info("%s の前に GPU から降ろしました: %s", short_label(method), ", ".join(released))
            if job.cancel_requested:
                raise JobCancelled()
            session.free_mib = await asyncio.to_thread(gpu.smi_mib, "free")
            log.info("%s: 空き VRAM %s MiB", short_label(method), session.free_mib)
        yield session
    finally:
        if held:
            release(job.id)
        _session_lock.release()


# ---- 引数(テストで確かめられる純粋な関数) ----

def _fps_text(fps) -> str:
    try:
        return f"{float(fps):.3f}".rstrip("0").rstrip(".") or "24"
    except (TypeError, ValueError):
        return "24"


def realesrgan_argv(exe, in_dir, out_dir, scale: int) -> list:
    """フォルダの画像を全部拡大する(同じ名前で out_dir に書く)。-m はモデルの場所(省くと作業フォルダ基準の models になり、見つからない)。"""
    exe = Path(exe)
    return [str(exe), "-i", str(in_dir), "-o", str(out_dir), "-n", REALESRGAN_MODEL, "-s", str(int(scale)), "-f", "png", "-m", str(exe.parent / "models")]


def rtxvsr_argv(python, src, tmp, scale: int, quality: str = RTXVSR_QUALITY_DEFAULT) -> list:
    return [str(python), str(RTXVSR_SCRIPT), str(src), str(tmp), "--scale", str(int(scale)), "--quality", str(quality)]


def realesrgan_image_argv(exe, src, dst_part, scale: int) -> list:
    """画像 1 枚を拡大する。出力の名前は .png で終える(実行ファイルが拡張子で形式を決め、.part のような名前は受け付けない)。"""
    exe = Path(exe)
    return [str(exe), "-i", str(src), "-o", str(dst_part), "-n", REALESRGAN_MODEL, "-s", str(int(scale)), "-f", "png", "-m", str(exe.parent / "models")]


def rtxvsr_image_argv(python, src, dst_part, scale: int, quality: str = RTXVSR_QUALITY_DEFAULT) -> list:
    return [str(python), str(RTXVSR_SCRIPT), "--image", str(src), str(dst_part), "--scale", str(int(scale)), "--quality", str(quality)]


def seedvr2_tier(free_mib, pixels: int = None) -> int:
    """空き VRAM(MiB)と出力の画素数 → SEEDVR2_TIERS の段の番号。出力が 1024² より大きければ、空き VRAM を画素数の比で割り引いて選ぶ
    (VAE とバッチの使う VRAM は画素数にほぼ比例する)。測れなければ SEEDVR2_UNKNOWN_FREE_MIB とみなす。"""
    free = float(SEEDVR2_UNKNOWN_FREE_MIB if free_mib is None else free_mib)
    if pixels and pixels > SEEDVR2_REF_PIXELS:
        free *= SEEDVR2_REF_PIXELS / pixels
    gib = free / 1024
    return next((i for i, tier in enumerate(SEEDVR2_TIERS) if gib >= tier[0]), len(SEEDVR2_TIERS) - 1)


def seedvr2_weights_args(free_mib) -> tuple:
    """重みの置き方の引数(空き VRAM そのもので決める。出力の大きさは見ない)。"""
    gib = float(SEEDVR2_UNKNOWN_FREE_MIB if free_mib is None else free_mib) / 1024
    if gib >= SEEDVR2_WEIGHTS_RESIDENT_GIB:
        return ()
    return _OFFLOAD if gib >= SEEDVR2_WEIGHTS_OFFLOAD_GIB else _SWAP + _OFFLOAD


def seedvr2_chunk(width_out: int, height_out: int, batch: int, avail_ram_bytes=None, frames: int = None) -> Optional[int]:
    """1 回に読んで書き出すコマ数(--chunk_size)。PC のメモリの空きの半分から走らせる分を引き、出力 1 コマの使う量で割る
    (SEEDVR2_RAM_CHUNK_MIN_GIB〜MAX_GIB に収める)。batch の倍数に切り下げる(半端なバッチを作らない)。全コマが収まるなら None(分けない)。"""
    per_frame = SEEDVR2_RAM_BYTES_PER_PIXEL * int(width_out) * int(height_out)
    avail = float(avail_ram_bytes) if avail_ram_bytes else 16 * 1024 ** 3
    budget = min(SEEDVR2_RAM_CHUNK_MAX_GIB, max(SEEDVR2_RAM_CHUNK_MIN_GIB, avail / 1024 ** 3 / 2 - SEEDVR2_RAM_BASE_GIB)) * 1024 ** 3
    n = max(int(batch), int(budget // per_frame) // int(batch) * int(batch))
    return None if frames is not None and n >= int(frames) else n


def seedvr2_args(free_mib, kind: str, width_out: int, height_out: int, avail_ram_bytes=None, frames: int = None) -> tuple:
    """SeedVR2 の CLI(inference_cli.py)の引数のうち、空き VRAM・PC のメモリ・出力の寸法で決まるもの → (引数の並び, VAE の分割上限 GiB, 足す環境変数)。
    --resolution は出力の短辺、--max_resolution は長辺(CLI は短辺を合わせ、長辺をそこで抑え、偶数に切り下げる)。画像は 1 コマのバッチで、重ねは無し。
    バッチと VAE の分割は出力の画素数で割り引いた空き VRAM の段から、重みの置き方は空き VRAM そのものから、動画の --chunk_size は PC のメモリから。"""
    tier = SEEDVR2_TIERS[seedvr2_tier(free_mib, int(width_out) * int(height_out))]
    floor_gib, batch, vae_mem, extra = tier
    extra = tuple(a for a in extra if a not in _OFFLOAD + _SWAP) + seedvr2_weights_args(free_mib)      # 段の分割(タイル)だけ残し、重みは別に決める
    w, h = int(width_out), int(height_out)
    args = ["--dit_model", SEEDVR2_DIT, "--resolution", str(min(w, h)), "--max_resolution", str(max(w, h)),
            "--batch_size", str(batch if kind == "video" else 1)]
    if kind == "video":
        args += ["--temporal_overlap", str(SEEDVR2_OVERLAP)]
        chunk = seedvr2_chunk(w, h, batch, avail_ram_bytes, frames)
        if chunk:
            args += ["--chunk_size", str(chunk)]
    args += ["--color_correction", "lab", "--video_backend", "ffmpeg", *extra]      # opencv の書き出しは開けないことがあった
    env = {"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"} if floor_gib < SEEDVR2_EXPANDABLE_BELOW_GIB else {}
    return args, vae_mem, env


def seedvr2_argv(python, models, src, out_dir, kind: str, args: list, vae_mem: float) -> list:
    """scripts/upscale_seedvr2.py(VAE の分割上限を差し替えてから CLI を動かす)の引数。出力は out_dir/<入力の名前>.mp4(画像は .png)。"""
    return [str(python), str(SEEDVR2_SCRIPT), "--vae-mem", f"{float(vae_mem):g}", "--", str(src), "--output", str(out_dir),
            "--output_format", "mp4" if kind == "video" else "png", "--model_dir", str(models), *args]


def relayvsr_argv(python, home, src, dst, strength: float) -> list:
    return [str(python), str(RELAYVSR_SCRIPT), "run", "--home", str(home), "--strength", f"{float(strength):g}",
            "--input", str(src), "--output", str(dst)]


_RELAYVSR_ERROR_RE = re.compile(r"^error: (vram|ram): ", re.MULTILINE)


def image_part(dst) -> Path:
    """拡大した画像の作りかけの名前: x_x2.png → x_x2.part.png(Real-ESRGAN は .png で終わる名前しか書かない。起動時の掃除は ledger.remove_stale_parts)。"""
    dst = Path(dst)
    return dst.with_name(dst.stem + ".part.png")


def _audio_args(audio: str) -> list:
    return ["-c:a", "aac", "-b:a", "192k"] if audio == AUDIO_AAC else ["-c:a", "copy"]


def extract_args(ffmpeg, src, in_dir) -> list:
    """書き出した MP4 の全コマを PNG(%06d.png)に。image2 の既定(passthrough)でコマを増減させない。"""
    return [str(ffmpeg), "-v", "error", "-y", "-progress", "pipe:1", "-nostats", "-i", str(src), str(Path(in_dir) / "%06d.png")]


def encode_args(ffmpeg, out_dir, src, dst_part, fps, audio: str = AUDIO_COPY) -> list:
    """拡大した PNG を元のコマ率で H.264 にし、元の動画の音声(あれば)を付ける(audio = copy はそのまま、aac は AAC にし直す)。出力は .part(成功したら置き換える)。
    crop は奇数の寸法を偶数に切り下げる(yuv420p は偶数しか作れない。奇数の寸法のアップロードを ×3 にした時など。偶数なら何もしない)。"""
    return [str(ffmpeg), "-v", "error", "-y", "-progress", "pipe:1", "-nostats", "-framerate", _fps_text(fps), "-i", str(Path(out_dir) / "%06d.png"),
            "-i", str(src), "-map", "0:v", "-map", "1:a?", "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v", "libx264", "-crf", "14", "-preset", "medium", "-pix_fmt", "yuv420p",
            *_audio_args(audio), "-shortest", "-movflags", "+faststart", "-f", "mp4", str(dst_part)]       # 出力は .part なので -f mp4 で形式を指す


def mux_args(ffmpeg, video_only, src, dst_part, audio: str = AUDIO_COPY) -> list:
    """RTX VSR が作った映像だけの MP4 に、元の動画の音声(あれば)を写す(映像は再エンコードしない。audio = aac なら音声だけ AAC にし直す)。"""
    return [str(ffmpeg), "-v", "error", "-y", "-progress", "pipe:1", "-nostats", "-i", str(video_only), "-i", str(src),
            "-map", "0:v", "-map", "1:a?", "-c", "copy", *(_audio_args(audio) if audio == AUDIO_AAC else []),
            "-shortest", "-movflags", "+faststart", "-f", "mp4", str(dst_part)]


_PROGRESS_RE = re.compile(r"^\s*progress\s+(\d+)\s*/\s*(\d+)\s*$")


def parse_progress(line: str) -> Optional[tuple]:
    """道具のスクリプトの「progress 完了数/総数」の行 → (完了数, 総数)。関係ない行は None。"""
    m = _PROGRESS_RE.match(line or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# SeedVR2 の CLI の段(ログの「Phase N: …」と「Encoding batch i/n」など)→ 全体の進みの範囲。デコードがいちばん長い(8GB の実測で全体の 6 割)
SEEDVR2_PHASES = {1: (0.0, 0.20), 2: (0.20, 0.40), 3: (0.40, 0.92), 4: (0.92, 0.95)}
SEEDVR2_DONE = 0.95
_SEEDVR2_BATCH = {"Encoding": 1, "Upscaling": 2, "Decoding": 3, "Post-processing": 4}
_SEEDVR2_PHASE_RE = re.compile(r"\bPhase ([1-4]):")
_SEEDVR2_BATCH_RE = re.compile(r"\b(Encoding|Upscaling|Decoding|Post-processing) batch (\d+)\s*/\s*(\d+)")
_SEEDVR2_ERROR_RE = re.compile(r"\[ERROR\]\s*(.+)$")
_SEEDVR2_CHUNK_RE = re.compile(r"\bChunk (\d+)\s*/\s*(\d+):")


def parse_seedvr2_chunk(line: str) -> Optional[tuple]:
    """チャンク処理の「Chunk 2/6: …」の行 → (2, 6)。関係ない行は None。"""
    m = _SEEDVR2_CHUNK_RE.search(line or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def seedvr2_overall(chunk: tuple, frac: float) -> float:
    """チャンクの中の進み frac(0〜SEEDVR2_DONE)→ 全体の進み。chunk は (今のチャンク, チャンクの数)。「completed successfully」は全体の SEEDVR2_DONE。"""
    i, n = chunk if chunk and chunk[1] > 0 else (1, 1)
    if frac >= SEEDVR2_DONE:
        return SEEDVR2_DONE if i >= n else round(SEEDVR2_DONE * i / n, 4)
    return round(SEEDVR2_DONE * ((i - 1) + frac / SEEDVR2_DONE) / n, 4)


def parse_seedvr2(line: str) -> Optional[float]:
    """SeedVR2 の CLI の 1 行 → 全体の進み(0〜0.95)。「Phase 2: DiT upscaling」は段の始まり、「Decoding batch 3/8」はその段で 2/8 済み
    (行はバッチを始める時に出る)、「completed successfully」は 0.95(残りは音声を付ける段)。関係ない行は None。"""
    line = line or ""
    m = _SEEDVR2_BATCH_RE.search(line)
    if m:
        lo, hi = SEEDVR2_PHASES[_SEEDVR2_BATCH[m.group(1)]]
        i, n = int(m.group(2)), int(m.group(3))
        return round(lo + (hi - lo) * min(1.0, max(0, i - 1) / n), 4) if n > 0 else lo
    m = _SEEDVR2_PHASE_RE.search(line)
    if m:
        return SEEDVR2_PHASES[int(m.group(1))][0]
    if "completed successfully" in line:
        return SEEDVR2_DONE
    return None


MSG_KILLED = "途中で強制終了されました(PC のメモリが足りなかった可能性があります。大きさか長さを下げてください)"
_NOISE_RE = re.compile(r"warnings\.warn|Warning:|resource_tracker|^\s*warn\(", re.IGNORECASE)


def last_reason(tail: str, code) -> str:
    """stderr の末尾から、失敗の理由として出す 1 行。終了時の警告(resource_tracker のセマフォの片付けなど)は理由ではないので飛ばす。
    シグナルで止められた(Linux のメモリ不足の強制終了など。終了コードが負か 137)なら、そう言う。"""
    if isinstance(code, int) and (code < 0 or code == 137):
        return MSG_KILLED
    lines = [x.strip() for x in (tail or "").splitlines() if x.strip() and not _NOISE_RE.search(x)]
    return lines[-1] if lines else f"終了コード {code}"


def seedvr2_reason(out_lines, err_tail: str, code) -> str:
    """失敗の理由の 1 行: CLI の「[ERROR] …」の最後の行、無ければ stderr の最後の意味のある行(last_reason)。stdout の最後は宣伝の行なので使わない。"""
    if isinstance(code, int) and (code < 0 or code == 137):
        return MSG_KILLED
    errors = [m.group(1).strip() for m in (_SEEDVR2_ERROR_RE.search(x) for x in out_lines) if m]
    if errors:
        return errors[-1]
    return last_reason(err_tail, code)


def ffmpeg_frame(line: str) -> Optional[int]:
    """ffmpeg の -progress の frame=N の行 → N。"""
    key, _, value = (line or "").strip().partition("=")
    if key == "frame":
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def upscaled_path(dest, scale: int, taken=()) -> Path:
    """拡大した動画・画像の置き場所: edit_<ID>.mp4 → edit_<ID>_x2.mp4。あれば _2、_3…(前のものを上書きしない)。
    taken は、まだファイルの無い、ほかのジョブが書くことに決めた場所(同時に走る 2 つのジョブが同じ名前を選ばないように)。"""
    dest = Path(dest)
    path, n = dest.with_name(f"{dest.stem}_x{int(scale)}{dest.suffix}"), 1
    while path.exists() or path in taken:
        n += 1
        path = dest.with_name(f"{dest.stem}_x{int(scale)}_{n}{dest.suffix}")
    return path


def _count_pngs(d: Path) -> int:
    try:
        return sum(1 for f in os.scandir(d) if f.name.endswith(".png"))
    except OSError:
        return 0


# ---- 子プロセスの実行 ----

def _run(job, argv: list, procs: dict, on_line: Callable[[str], None] = None, tick: Callable[[], None] = None, env: dict = None,
         cwd=None, stall_s: float = None) -> tuple:
    """子プロセス(ffmpeg・Real-ESRGAN・道具の Python)を走らせ、終わるまで待つ。procs[job.id] に登録し、中止はそこから proc.kill() で止める。
    stdout の 1 行ごとに on_line(行)、POLL_S ごとに tick()。戻りは (終了コード, stderr の末尾)。中止されていたら JobCancelled。
    起動できなければ JobFailed。進み(job.progress)が stall_s(既定 STALL_S)の間変わらなければ止めて JobFailed。cwd は子の作業フォルダ。"""
    stall_s = STALL_S if stall_s is None else stall_s
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", env=env, cwd=None if cwd is None else str(cwd), creationflags=mv_audio._no_window())
    except OSError as e:
        raise JobFailed(f"拡大に失敗しました: {Path(argv[0]).name} を起動できません({e})") from e
    procs[job.id] = proc
    tail, stalled = deque(maxlen=LOG_TAIL_LINES), []

    def drain_err() -> None:
        for line in proc.stderr:          # text モードは \r も行の区切りにするので、Real-ESRGAN の「12.34%」の上書き表示も行になる
            if line.strip():
                tail.append(line.rstrip())

    def drain_out() -> None:
        for line in proc.stdout:
            if on_line is not None:
                try:
                    on_line(line.rstrip())
                except Exception:  # noqa: BLE001  進みの読み取りの失敗で拡大を止めない
                    log.exception("子プロセスの出力を読めませんでした")

    threads = [threading.Thread(target=drain_err, daemon=True), threading.Thread(target=drain_out, daemon=True)]
    for t in threads:
        t.start()
    try:
        if job.cancel_requested:                # 走り出す前に中止が来ていた
            proc.kill()
        last_progress, last_at = job.progress, time.monotonic()
        while proc.poll() is None:
            time.sleep(POLL_S)
            if tick is not None:
                tick()
            if job.cancel_requested:
                proc.kill()
            if job.progress != last_progress:
                last_progress, last_at = job.progress, time.monotonic()
            elif time.monotonic() - last_at > stall_s:
                stalled.append(True)
                proc.kill()
    finally:
        procs.pop(job.id, None)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for t in threads:
            t.join(timeout=5)
        for pipe in (proc.stdout, proc.stderr):
            pipe.close()
    if job.cancel_requested:
        raise JobCancelled()
    if stalled:
        raise JobFailed(f"拡大が {int(stall_s // 60)} 分以上進まないので止めました({Path(argv[0]).name})", "\n".join(tail))
    return proc.returncode, "\n".join(tail)


def _check(code: int, tail: str, out: Path, what: str) -> None:
    """終了コードと出力のファイルを確かめ、失敗なら JobFailed(stderr の最後の行を添える)。"""
    if code != 0 or not out.exists() or (out.is_file() and out.stat().st_size == 0):
        raise JobFailed(f"拡大に失敗しました({what}): {last_reason(tail, code)}", tail)


def _msg_upscaling(label: str, scale: int, frac: float) -> str:
    return f"拡大しています({label} ×{scale}) {round(frac * 100)}%"


def _msg_encoding(frac: float) -> str:
    return f"拡大した動画を作っています {round(frac * 100)}%"


def _ffmpeg_progress(job, total: int, lo: float, hi: float) -> Callable[[str], None]:
    """ffmpeg の frame=N を、進み lo〜hi に写す on_line。"""
    def on_line(line: str) -> None:
        n = ffmpeg_frame(line)
        if n is not None and total > 0:
            frac = min(1.0, n / total)
            job.progress, job.message = round(lo + (hi - lo) * frac, 4), _msg_encoding(frac)
    return on_line


def _env() -> dict:
    """道具の Python に渡す環境: 進みの行をすぐ流し(PYTHONUNBUFFERED)、2 枚以上の GPU では管理する GPU に寄せる。"""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    env.update(gpu.pin_env(env))
    return env


def _prepare(work_dir: Path, dst: Path) -> Path:
    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = mv_audio._part(dst)
    tmp.unlink(missing_ok=True)
    return tmp


def run_realesrgan(job, exe, src, dst, scale: int, fps, work_dir, ffmpeg, procs: dict, audio: str = AUDIO_COPY) -> Path:
    """Real-ESRGAN で src を scale 倍にして dst に書く(音声は src から。audio は encode_args)。コマの PNG は work_dir/in・out に置き、終わったら(失敗しても)消す。"""
    src, dst, work_dir, scale = Path(src), Path(dst), Path(work_dir), int(scale)
    label = METHODS["realesrgan"]["ja"]
    in_dir, out_dir = work_dir / "in", work_dir / "out"
    tmp = _prepare(work_dir, dst)
    try:
        in_dir.mkdir()
        out_dir.mkdir()
        job.progress, job.message = 0.0, f"拡大の準備をしています({label} ×{scale})"
        code, tail = _run(job, extract_args(ffmpeg, src, in_dir), procs)
        _check(code, tail, in_dir, "コマの取り出し、ffmpeg")
        total = _count_pngs(in_dir)
        if total == 0:
            raise JobFailed("拡大に失敗しました: 動画からコマを取り出せませんでした", tail)

        def tick() -> None:
            frac = min(1.0, _count_pngs(out_dir) / total)
            job.progress, job.message = round(0.05 + 0.85 * frac, 4), _msg_upscaling(label, scale, frac)
        job.progress, job.message = 0.05, _msg_upscaling(label, scale, 0.0)
        code, tail = _run(job, realesrgan_argv(exe, in_dir, out_dir, scale), procs, tick=tick)
        _check(code, tail, out_dir, label)
        if _count_pngs(out_dir) < total:
            raise JobFailed(f"拡大に失敗しました({label}): 拡大できたコマが足りません({_count_pngs(out_dir)}/{total})", tail)
        job.progress, job.message = 0.9, _msg_encoding(0.0)
        code, tail = _run(job, encode_args(ffmpeg, out_dir, src, tmp, fps, audio), procs, on_line=_ffmpeg_progress(job, total, 0.9, 0.99))
        _check(code, tail, tmp, "動画の作成、ffmpeg")
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)


def run_rtxvsr(job, python, src, dst, scale: int, fps, work_dir, ffmpeg, procs: dict, quality: str = RTXVSR_QUALITY_DEFAULT,
               audio: str = AUDIO_COPY) -> Path:
    """RTX Video Super Resolution(scripts/upscale_rtxvsr.py を道具の venv の Python で)で src を scale 倍にして dst に書く。音声は ffmpeg で src から写す
    (audio は mux_args)。奇数の寸法は、スクリプトが偶数に切り下げる。"""
    src, dst, work_dir, scale = Path(src), Path(dst), Path(work_dir), int(scale)
    label = METHODS["rtxvsr"]["ja"]
    video_only = work_dir / "video_only.mp4"
    tmp = _prepare(work_dir, dst)
    try:
        job.progress, job.message = 0.0, f"拡大の準備をしています({label} ×{scale})"

        def on_line(line: str) -> None:
            p = parse_progress(line)
            if p is not None and p[1] > 0:
                frac = min(1.0, p[0] / p[1])
                job.progress, job.message = round(0.02 + 0.9 * frac, 4), _msg_upscaling(label, scale, frac)
        code, tail = _run(job, rtxvsr_argv(python, src, video_only, scale, quality), procs, on_line=on_line, env=_env())
        _check(code, tail, video_only, label)
        job.progress, job.message = 0.93, "拡大した動画に音声を付けています"
        code, tail = _run(job, mux_args(ffmpeg, video_only, src, tmp, audio), procs)
        _check(code, tail, tmp, "音声の結合、ffmpeg")
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)


# ---- SeedVR2 ----

def seedvr2_input_args(ffmpeg, src, dst, fps) -> list:
    """OpenCV がコマ数を当てにできない入れ物(webm など)を、映像だけの MP4(H.264、ほぼ劣化なし)にする。-r でコマ率を一定にする
    (可変のコマ率のままだと CLI の読むコマ数と長さがずれる)。奇数の寸法は右と下の 1px を削って偶数にする(yuv420p は偶数だけ。
    拡大した動画も偶数に切り下げるので、見込みの寸法のとおりになる)。音声は拡大の後で元の動画から付ける。"""
    return [str(ffmpeg), "-v", "error", "-y", "-progress", "pipe:1", "-nostats", "-i", str(src), "-map", "0:v:0", "-r", _fps_text(fps),
            "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2", "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an",
            "-f", "mp4", str(dst)]


def _seedvr2_env(env_extra: dict, ffmpeg=None) -> dict:
    """道具の環境(_env: 進みの行をすぐ流す・管理する GPU に寄せる)+ 段階の環境変数。CLI の書き出し(--video_backend ffmpeg)は PATH の
    ffmpeg を呼ぶので、管理役が見つけた ffmpeg のフォルダを先に置く。"""
    env = {**_env(), **env_extra}
    folder = os.path.dirname(str(ffmpeg or ""))
    if folder:
        env["PATH"] = folder + os.pathsep + env.get("PATH", "")
    return env


def _seedvr2_output(out_dir: Path, src: Path, suffix: str) -> Optional[Path]:
    """CLI が書いた出力: out_dir/<入力の名前><suffix>(無ければ out_dir にある同じ拡張子のもの)。空のファイルは数えない。"""
    expected = out_dir / f"{Path(src).stem}{suffix}"
    found = [expected] + sorted(p for p in out_dir.glob(f"*{suffix}") if p != expected)
    return next((p for p in found if p.is_file() and p.stat().st_size > 0), None)


def _seedvr2_run(job, python, repo, models, src: Path, out_dir: Path, kind: str, scale: int, free_mib, width_out: int, height_out: int,
                 procs: dict, ffmpeg=None) -> Path:
    """SeedVR2 の CLI を走らせ、書いた出力のファイル(out_dir の中)を返す。進みは CLI のログの行から(parse_seedvr2)。
    失敗は JobFailed: VRAM 不足なら分かる言葉で(OOM の行は、自分で片づけてやり直して成功した時にも出るので、失敗した時だけ見る)。"""
    label = short_label("seedvr2")
    import psutil      # 管理役の依存(gpu.py と同じ)
    frames = media.frame_count(src) if kind == "video" else None
    args, vae_mem, env_extra = seedvr2_args(free_mib, kind, width_out, height_out, psutil.virtual_memory().available, frames)
    argv = seedvr2_argv(python, models, src, out_dir, kind, args, vae_mem)
    out_lines = deque(maxlen=LOG_TAIL_LINES)
    chunk = [(1, 1)]

    def on_line(line: str) -> None:
        if line.strip():
            out_lines.append(line)
        c = parse_seedvr2_chunk(line)
        if c:
            chunk[0] = c
            return
        frac = parse_seedvr2(line)
        if frac is not None:
            frac = seedvr2_overall(chunk[0], frac)
            if frac > job.progress:         # 戻さない(OOM のやり直しで、同じバッチの行がもう一度出る)
                job.progress, job.message = frac, _msg_upscaling(label, scale, frac)
    job.progress, job.message = 0.0, _msg_upscaling(label, scale, 0.0)
    log.info("SeedVR2: 空き VRAM %s MiB → VAE の分割上限 %s GiB、%s", free_mib, vae_mem, " ".join(args))
    code, err = _run(job, argv, procs, on_line=on_line, env=_seedvr2_env(env_extra, ffmpeg), cwd=repo, stall_s=SEEDVR2_STALL_S)
    tail = "\n".join([*out_lines, *([err] if err else [])])
    produced = _seedvr2_output(out_dir, src, ".mp4" if kind == "video" else ".png")
    if code != 0 or produced is None:
        if "out of memory" in tail.lower():
            raise JobFailed(MSG_SEEDVR2_OOM, tail)
        if code == 0:            # 終わったのに出力が無い(CLI は読めるコマが無いと、警告だけ出して 0 で終わる)
            reason = "拡大した動画ができませんでした" if kind == "video" else "拡大した画像ができませんでした"
        else:
            reason = seedvr2_reason(out_lines, err, code)
        raise JobFailed(f"拡大に失敗しました({label}): {reason}", tail)
    return produced


def run_seedvr2(job, python, repo, models, src, dst, scale: int, fps, work_dir, ffmpeg, procs: dict, width_out: int, height_out: int,
                free_mib: Optional[int] = None, audio: str = AUDIO_COPY) -> Path:
    """SeedVR2(scripts/upscale_seedvr2.py を道具の venv の Python で、cwd は repo)で src を拡大して dst に書く。出力の寸法は width_out×height_out
    (CLI が偶数に丸めるので、実際の寸法は output_size で読む)。段階は free_mib(gpu_session が測った空き VRAM)で選ぶ。CLI の動画には音声が無いので、
    ffmpeg で src から付ける(audio は mux_args)。作業は work_dir(終わったら、失敗しても消す)。"""
    src, dst, work_dir, scale = Path(src), Path(dst), Path(work_dir), int(scale)
    label = short_label("seedvr2")
    out_dir = work_dir / "out"
    tmp = _prepare(work_dir, dst)
    try:
        out_dir.mkdir()
        job.progress, job.message = 0.0, f"拡大の準備をしています({label} ×{scale})"
        inp = src
        if src.suffix.lower() not in SEEDVR2_INPUTS:
            inp = work_dir / "input.mp4"
            code, tail = _run(job, seedvr2_input_args(ffmpeg, src, inp, fps), procs)
            _check(code, tail, inp, "入力の変換、ffmpeg")
        produced = _seedvr2_run(job, python, repo, models, inp, out_dir, "video", scale, free_mib, width_out, height_out, procs, ffmpeg)
        job.progress, job.message = SEEDVR2_DONE, "拡大した動画に音声を付けています"
        code, tail = _run(job, mux_args(ffmpeg, produced, src, tmp, audio), procs)
        _check(code, tail, tmp, "音声の結合、ffmpeg")
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)


# ---- RelayVSR ----

def run_relayvsr(job, python, home, src, dst, scale: int, fps, work_dir, ffmpeg, procs: dict, strength: float, free_mib: Optional[int] = None,
                 audio: str = AUDIO_COPY) -> Path:
    """RelayVSR(scripts/upscale_relayvsr.py を道具の venv の Python で)で動画 src を 2 倍にして dst に書く。free_mib(gpu_session が測った空き VRAM)と
    今の空き RAM で足りない大きさなら、始める前に JobFailed。音声は ffmpeg で src から付ける(audio は mux_args)。作業は work_dir(終わったら、失敗しても消す)。"""
    import psutil      # 管理役の依存(gpu.py と同じ)
    src, dst, work_dir, scale = Path(src), Path(dst), Path(work_dir), int(scale)
    label = short_label("relayvsr")
    video_only = work_dir / "video_only.mp4"
    tmp = _prepare(work_dir, dst)
    try:
        job.progress, job.message = 0.0, f"拡大の準備をしています({label} ×{scale})"
        info = media.probe(src)
        if free_mib is not None and info.get("width") and info.get("height"):
            problem = relayvsr_memory_problem(info["width"], info["height"], free_mib * 1024 ** 2, psutil.virtual_memory().available, home)
            if problem:
                raise JobFailed(problem)
        inp = src
        if src.suffix.lower() not in SEEDVR2_INPUTS:            # webm などは、コマ率を一定にした MP4 にしてから(長さと音声がずれないように)
            inp = work_dir / "input.mp4"
            code, tail = _run(job, seedvr2_input_args(ffmpeg, src, inp, fps), procs)
            _check(code, tail, inp, "入力の変換、ffmpeg")

        def on_line(line: str) -> None:
            if line.startswith(("plan ", "info ")):
                log.info("RelayVSR: %s", line)
            p = parse_progress(line)
            if p is not None and p[1] > 0:
                frac = min(1.0, p[0] / p[1])
                job.progress = round(RELAYVSR_LOADED + (RELAYVSR_DONE - RELAYVSR_LOADED) * frac, 4)
                job.message = _msg_upscaling(label, scale, frac)
        relayvsr.make_dirs(home)
        env = {**_env(), **relayvsr.child_env(home)}
        code, tail = _run(job, relayvsr_argv(python, home, inp, video_only, strength), procs, on_line=on_line, env=env, stall_s=RELAYVSR_STALL_S)
        short = _RELAYVSR_ERROR_RE.search(tail or "") if code else None
        if short:
            raise JobFailed(MSG_RELAYVSR_OOM if short.group(1) == "vram" else MSG_RELAYVSR_RAM, tail)
        _check(code, tail, video_only, label)
        job.progress, job.message = RELAYVSR_DONE, "拡大した動画に音声を付けています"
        code, tail = _run(job, mux_args(ffmpeg, video_only, src, tmp, audio), procs)
        _check(code, tail, tmp, "音声の結合、ffmpeg")
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)


def output_size(path, width: int, height: int) -> tuple:
    """拡大した動画の実際の幅・高さ(ffprobe)。読めなければ渡した値(拡大後の見込み)。SeedVR2 は寸法を丸めることがある
    (511×509 の ×3 は見込み 1532×1526 に対して 1530×1526)ので、ギャラリーには実際の値を載せる。止まる処理。"""
    info = media.probe(Path(path))
    w, h = info.get("width"), info.get("height")
    return (int(w), int(h)) if w and h else (int(width), int(height))


# ---- 画像 1 枚の拡大(ギャラリーの画像) ----

def _msg_upscaling_image(label: str, scale: int) -> str:
    return f"拡大しています({label} ×{scale})"          # 1 枚なので進みの割合は出せない(道具が 1 回で終える)


def prepare_image_input(src, work_dir, rgb_only: bool = False) -> Path:
    """道具に渡す画像: そのまま読める形式(IMAGE_INPUTS)で、EXIF の向きが無いならそのまま。ほか(GIF・BMP など)と、向きの付いた JPEG
    (スマートフォンの写真。道具は向きを見ないので、横倒しのまま拡大される)は、向きを直した PNG を work_dir に作ってそれを返す。止まる処理。
    rgb_only なら、8 ビットの RGB / RGBA でない画像(グレー・16 ビット・パレット・CMYK)も PNG にし直す(SeedVR2 の CLI は 3 か 4 チャンネルの 8 ビットしか読めない)。"""
    from PIL import Image, ImageOps   # 画像を扱うときだけ読み込む
    src, work_dir = Path(src), Path(work_dir)
    with Image.open(src) as im:
        mode_ok = not rgb_only or im.mode in ("RGB", "RGBA")
        if src.suffix.lower() in IMAGE_INPUTS and mode_ok and im.getexif().get(0x0112, 1) in (None, 1):     # 0x0112 = Orientation
            return src
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
        work_dir.mkdir(parents=True, exist_ok=True)
        out = work_dir / "input.png"
        im.save(out, "PNG")
    return out


def _run_image(job, argv: list, dst: Path, scale: int, label: str, procs: dict, env: dict = None) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = image_part(dst)
    tmp.unlink(missing_ok=True)
    try:
        job.progress, job.message = 0.0, _msg_upscaling_image(label, scale)
        code, tail = _run(job, argv, procs, env=env)
        _check(code, tail, tmp, label)
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)


def run_realesrgan_image(job, exe, src, dst, scale: int, procs: dict) -> Path:
    """Real-ESRGAN で画像 src を scale 倍にして dst(PNG)に書く。作りかけ(.part.png)は残さない。"""
    dst, scale = Path(dst), int(scale)
    return _run_image(job, realesrgan_image_argv(exe, src, image_part(dst), scale), dst, scale, METHODS["realesrgan"]["ja"], procs)


def run_rtxvsr_image(job, python, src, dst, scale: int, procs: dict, quality: str = RTXVSR_QUALITY_DEFAULT) -> Path:
    """RTX Video Super Resolution(scripts/upscale_rtxvsr.py --image)で画像 src を scale 倍にして dst(PNG。透過は捨てる)に書く。"""
    dst, scale = Path(dst), int(scale)
    return _run_image(job, rtxvsr_image_argv(python, src, image_part(dst), scale, quality), dst, scale, METHODS["rtxvsr"]["ja"], procs, env=_env())


def run_seedvr2_image(job, python, repo, models, src, dst, scale: int, work_dir, procs: dict, width_out: int, height_out: int,
                      free_mib: Optional[int] = None) -> Path:
    """SeedVR2 で画像 src(prepare_image_input(rgb_only=True) を通したもの)を拡大して dst(PNG。透過はそのまま)に書く。CLI は work_dir/seedvr2_out に
    書き、できたら dst に置き換える(作りかけを dst に残さない)。work_dir は呼び出し側のもの(入力の PNG があるかもしれない)なので、自分のフォルダだけ消す。"""
    dst, scale = Path(dst), int(scale)
    out_dir = Path(work_dir) / "seedvr2_out"
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        produced = _seedvr2_run(job, python, repo, models, Path(src), out_dir, "image", scale, free_mib, width_out, height_out, procs)
        os.replace(produced, dst)
        return dst
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
