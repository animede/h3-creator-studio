#!/usr/bin/env python
# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""YUZU Creator Studio のセットアップ(setup.sh / setup.bat から呼ばれる)。

エンジン(minimax-h3 / minimax-h3-image-server / ACE-Step-1.5-fast / AivisSpeech-Engine)を components/ に取り込み、
それぞれ自分のセットアップスクリプトで環境とモデルを用意する。何度実行してもよく、済んでいる所は飛ばし、
途中で止まっても再実行で続きから進む。

  python scripts/setup.py                 # 取り込み + 環境 + モデル + MV の音声処理の道具(スタジオ全体でディスクに約 165GB 残る。--no-ref は約 130GB、VRAM 28GiB 以上のフル版で動画を標準の構成の 4bit だけにすると約 104GB。ダウンロードは int8 で約 290GB・4bit で約 172GB。どちらも取得しながら量子化して元を消す)
  python scripts/setup.py --no-models     # 環境だけ(モデルは後で)
  python scripts/setup.py --h3-4bit       # 動画(h3)の標準の構成の 4bit の重み 2 つ(約 25GB)だけを入れる / 既に int8 で入れてあるエンジンに足す
                                          # (VRAM 28GiB 未満のフル版では「軽くて速い(4bit)」。int8 に足しても、画面で選ぶまで int8 のまま)
  python scripts/setup.py --h3-best       # 動画(h3)の最高画質の構成(int8 の重み 2 つ、ディスク +約 87GB)も入れる
  python scripts/setup.py --only h3 --h3-high48   # 動画(h3)の高画質(48GB)の重み(刈り込み版の 8bit。約 38GB を取得して変換、残るのは約 20GB)を足す。先に標準の構成の 4bit が要る
  python scripts/setup.py --only h3,ace   # 指定したエンジンだけ
  python scripts/setup.py --llm           # 同梱 LLM(llama-server + Gemma 4 E4B + 画像・音声を読む投影ファイル 約 0.56GB)も先に取得する
  python scripts/setup.py --no-mv         # MV の音声処理の道具(Demucs + librosa、CPU 版 torch。約 1.3GB。既定で入れる)を入れない
  python scripts/setup.py --only mvtools  # その道具だけ(--only には h3,mvtools のように混ぜて書ける。--only のときは書いた分だけ)
  python scripts/setup.py --shortcut      # Windows のデスクトップの起動アイコンだけ作る
  python scripts/setup.py --only upscale-realesrgan                        # 編集タブの AI 拡大: Real-ESRGAN(約 46MB)
  python scripts/setup.py --only upscale-rtxvsr --accept-nvidia-license    # 同: RTX Video Super Resolution(NVIDIA の利用条件に同意して。約 3GB)
  python scripts/setup.py --only upscale-seedvr2                           # 同: SeedVR2(高画質・遅い。NVIDIA の GPU と VRAM 6GB 以上。約 7GB)
  python scripts/setup.py --only upscale-relayvsr                          # 同: RelayVSR(動画専用・高画質・2 倍。NVIDIA の RTX 30 以降と VRAM 8GB 以上。約 13GB)
  python scripts/setup.py --only acemusic                                  # 任意の音楽エンジン: ACE Music v1 Flash(acemusic.cpp。約 4.5GB。重みは独自のライセンス)
  python scripts/setup.py --storage /media/you/ssd/yuzu-models            # モデルの重みを外付け SSD(倉庫)に入れる(docs/STORAGE.md)
  python scripts/setup.py --only h3 --storage local                       # h3 だけ、以後は内蔵に入れ直す(画面の「ローカルに入れ直す」)
  python scripts/setup.py --refresh-storage                               # 倉庫の重みを書き直して、古いデータの読み出しの遅さを戻す
  (--mv は以前の名残。既定で入れるので、付けても何も変わらない)

経過は logs/setup.log にも追記する(画面が消えても、どこで止まったか後から分かるように)。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from studio import edition, gpu as studio_gpu, h3cache, h3config, h3imgcache, h3skill, lite_setup, storage  # noqa: E402
from studio.config import Settings, load_settings  # noqa: E402

AIVIS_VERSION = "1.2.0"
AIVIS_BASE = f"https://github.com/Aivis-Project/AivisSpeech-Engine/releases/download/{AIVIS_VERSION}/"
MIN_RAM_GIB = 30           # 32GB の PC は 31 GiB 台で見えることがあるので、少し下に線を引く
MIN_VRAM_GIB = 5.8         # 6GB のカードは 5.9〜6.0 GiB で見える
# スタジオ全体の「ディスクに残る量」(setup の終わり)。2026-12-12 に実物で測った。取得の量(ダウンロード)はこれより多い(下)。
#   H3: int8(参照モード用を含む)約 88GB = int8 の 2 つ 32+32 + VAE など 15(fp32 の VAE 9.8・音声 VAE 0.6・fp16 の VAE のキャッシュ 4.6)+ 投影の TE 9(Qwen3-VL-4B 8.3・ClipProj 0.2)。
#       --no-ref は約 56GB。標準の構成(4bit)は約 35GB(4bit の 2 つ 25 + turbo LoRA 3 つ 4.1 + VAE など 約 5.5 = fp16 の映像 VAE 4.85 + 音声 VAE など 0.6。公式の fp32 の VAE 9.8 と
#       その fp16 の写し 4.6 は作らない: エンジンが models/vae_fp16 を読む)。スタジオ全体は 4bit だけで約 104GB(旧 113)。
#       最高画質も入れる(4bit + int8。fp16 の VAE も入れる)と H3 は約 122GB(--no-ref 約 90)、スタジオ全体は約 191GB(--no-ref 約 159)。
#   H3-Image 約 31.5GB(TE 17・本体のキャッシュ 11(既定のステップ数 6 の 1 つ)・LoRA 1.3・HF キャッシュ 2.2)、ACE-Step(既定の 2B)約 15.3GB、AivisSpeech 約 1.2GB、
#   Python 環境 約 21GB(h3 約 6・h3image 5.2・ace 8.7・管理役 0.1・MV の道具 1.2)。
#   32B のテキストエンコーダ(約 17GB)は画像のエンジンの分 1 つだけ数える(この setup が動画のエンジンと共有させるので。unify_te)。途中の増えはシャード 1 つ分(+5GB 程度)。
# 取得の量(ダウンロード。ディスクに残る量とは別。どれも取得しながら量子化・変換して元を消すので、残るのは上の合計):
#   int8 約 290GB(H3 152 = 小物 10.4・本体 66.7・参照用 66.7・投影 TE 8.5 / 画像 123 = TE 57(使う 51 層分のシャード 12 本。14 本 66.7GB のうち)・本体 62・小物 2.2・LoRA 1.4 / ACE 15 / Aivis 0.3)、--no-ref 約 224GB、
#   4bit 約 172GB(H3 33.9 = 小物 5.8(fp16 の映像 VAE 5.2 を含む)・4bit 24・LoRA 4.1)。旧 177(公式の fp32 の VAE を含む小物 10.4)。
#   最高画質も入れる(4bit + int8)約 325GB(--no-ref 約 258。H3 約 185 = 4bit の 34 + 本体 66.7・参照用 66.7・投影 TE 8.5・fp32 の VAE 10.4)。
NEED_DISK_GIB = 165            # int8(参照モード用を含む)のとき。旧 175
NEED_DISK_NO_REF_GIB = 130     # --no-ref のとき。旧 145
NEED_DISK_BEST_GIB = 195       # 4bit に最高画質(int8 の 2 つ・投影 TE・fp32 の VAE と写し = +約 87GB)も入れるとき(新規 + --h3-best / 問いに y)。約 191 の切り上げ
NEED_DISK_BEST_NO_REF_GIB = 160   # 同じく --no-ref(参照用の int8 32GB を作らない)。約 159
NEED_DISK_4BIT_GIB = 110       # 動画を標準の構成(4bit)だけにするとき。旧 120(公式の fp32 の VAE と写しを作っていた)、その前 115(旧は TE を数えていなかった。int8 の 2 つ 64GB と投影の TE 9GB を取らない)
NEED_DISK_LIGHT_GIB = 120      # 28GiB 未満のフル版で、動画を「軽くて速い(4bit)」だけにするとき。上の 4bit だけの約 104 に、投影の TE(約 9 と、初回に作る nf4 のキャッシュ 約 3)を足した約 116 の切り上げ
NEED_DISK_ADD_4BIT_GIB = 35    # int8 のある PC に 4bit だけを足すとき(--only h3 --h3-4bit。残るのは約 31GB)の切り上げ
# ライト版から --full で戻すときの確認(confirm_full_from_lite)に出す量。上の「2026-12-12 に実物で測った」ものだけを使う(ここで計算し直さない)。
# (取得 GB, ディスクに残る GB)。取得しながら量子化して元を消すので、2 つは別。動画は int8(28GiB 未満の PC の流れ)。--no-ref は参照用 66.7GB を取らない
FULL_FETCH_GB = {"image": (123, 31.5), "music": (15, 15.3), "video": (152, 88), "video_no_ref": (85, 56)}
FULL_ENV_GB = {"h3image": 5.2, "ace": 8.7}      # Python の環境がディスクに残る量(エンジンが入っていないときだけ数える。取得の量は測っていないので、取得の合計には入れない)
FULL_TRANSIENT_GB = 5                          # 途中の増え(シャード 1 つ分)


@dataclass(frozen=True)
class Comp:
    name: str
    label: str
    repo: str                       # components/ 内の既定のフォルダ名
    url: Optional[str]              # git の取得元。None なら配布版のダウンロード(aivis)
    notice: str = ""                # 環境・モデルの準備の前に表示する目安


COMPS = {
    "h3": Comp("h3", "MiniMax-H3(動画・静止画)", "minimax-h3", "https://github.com/animede/Diffusers_minimax-h3.git",
               "モデルの準備の取得(ダウンロード)は、標準の構成(4bit)だけなら約 34GB、最高画質も入れるなら約 185GB です(取得しながら量子化して元を消すので、"
               "ディスクに残るのは 4bit だけで約 35GB、最高画質も入れると約 122GB(--no-ref は約 90GB)。28GiB 未満の PC は int8 だけで約 88GB)。回線次第で数時間かかります(途中で止まっても再実行で続きから進みます)"),
    "h3image": Comp("h3image", "MiniMax-H3-Image(画像)", "minimax-h3-image-server",
                    "https://github.com/animede/minimax-h3-image-server.git",
                    "モデルの準備は、テキストエンコーダ(bf16 約 57GB を取得して量子化、残るのは約 17GB。動画のエンジンと 1 つにします)と、"
                    "本体のキャッシュ(既定のステップ数、約 11GB)の作成です。"
                    "どちらも bf16 をシャード 1 つずつ取得して作り、取得した分は消します(取得は合計 約 123GB、残るのは約 31.5GB)。回線次第で 1〜2 時間かかり、GPU を使います"),
    "ace": Comp("ace", "ACE-Step(音楽)", "ACE-Step-1.5-fast", "https://github.com/animede/ACE-Step-1.5-fast.git",
                "モデルは 2B 系だけ(約 15GB)です"),
    "aivis": Comp("aivis", "AivisSpeech(音声合成)", "AivisSpeech-Engine", None),
}
ORDER = ("h3", "h3image", "ace", "aivis")

# MV の音声処理の道具(components/mvtools/.venv)。エンジンではなく、管理役が子プロセスで使う Python 環境(studio/mv_audio.py)
MV_NAME = "mvtools"
MV_LABEL = "MV の音声処理の道具(Demucs + librosa、CPU 版 torch)"

# 編集タブの書き出しの AI 拡大の道具(v1.3.0)。エンジンでも MV の道具でもなく、既定では入れない(--only upscale-<方式> と書いたときだけ。
# 画面の「入れる」も同じコマンドを動かす)。置き場所・方式の一覧・GPU の条件は studio/upscale.py が唯一の出どころ
UPSCALE_TARGETS = {"upscale-realesrgan": "realesrgan", "upscale-rtxvsr": "rtxvsr", "upscale-seedvr2": "seedvr2",
                   "upscale-relayvsr": "relayvsr",
                   "facecheck": "facecheck",      # facecheck は拡大でなく顔照合(studio/facecheck.py)だが、同じ「任意の道具」として扱う
                   "agent": "agent",              # 制作エージェント(YUZU Creator Agent)も同じ経路で入れる(setup_agent)
                   "acemusic": "acemusic"}        # 任意の音楽エンジン ACE Music v1 Flash(acemusic.cpp。setup_acemusic)
# 制作エージェント(github.com/animede/yuzu-creator-agent)。版はコミットで固定する(studio の版ごとに上げる)
AGENT_DATA_SUB = "outputs/agent"                  # 会話・プレビューの置き場所(studio の outputs の下)。コードは creator_agent/ に同梱(v2.5.0)
TOOL_LABELS = {v: k for k, v in UPSCALE_TARGETS.items()}      # 方式 → --only の名前(表示用)
RTXVSR_TORCH_INDEX = "https://download.pytorch.org/whl/cu128"
RTXVSR_TORCH = ["torch==2.11.0"]                     # Blackwell(sm_120)まで動く CUDA 12.8 版。この組み合わせで実機確認(2026-11-29)
NVIDIA_INDEX = "https://pypi.nvidia.com"            # nvidia-vfx の本体(PyPI のものは、ここから取ってくる中継だけ)
RTXVSR_PACKAGES = ["nvidia-vfx==0.2.0.0", "av", "numpy"]
RTXVSR_IMPORTS = "import torch, av, numpy; from nvvfx import VideoSuperRes; assert torch.cuda.is_available(), 'CUDA が使えません'"
# SeedVR2(<tools_dir>/seedvr2 に repo・.venv・models)。torch は RTX VSR と同じ CUDA 12.8 版(Blackwell まで動く)。残りは本体の requirements.txt
SEEDVR2_TORCH = ["torch==2.11.0", "torchvision==0.26.0"]            # この組み合わせで実機確認(2026-11-29、RTX PRO 5000 / 4000)
SEEDVR2_IMPORTS = ("import torch, cv2; assert torch.cuda.is_available(), 'CUDA が使えません'; "
                   "from src.utils.downloads import download_weight")         # cwd は repo(本体の src を読む)
SEEDVR2_NOTICE = "約 7GB のダウンロード(CUDA 版の torch と CUDA の部品 約 3GB、モデル 約 3.7GB)で、ディスクには約 11GB 使います"
# RelayVSR(<tools_dir>/relayvsr に .venv・weights)。版・重み・置き場所は studio/relayvsr.py、推論のコードは scripts/relayvsr/ に同梱
RELAYVSR_IMPORTS = "import torch, triton, diffusers, accelerate, einops, av, safetensors, psutil; assert torch.cuda.is_available(), 'CUDA が使えません'"
RELAYVSR_NOTICE = ("約 13GB のダウンロード(重み 約 10.2GB、CUDA 版の torch など 約 3GB)で、ディスクは途中で最大 約 24GB、終わると約 12GB 使います")
MV_TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
# torch / torchaudio は CPU 版の cp312 の wheel が manylinux_2_28_x86_64 と win_amd64 の両方にある版(2.11.0)。
# Demucs 4.0.1 は torchaudio の上限を付けていないので、この版で動く(Linux で htdemucs の分離まで確認済み)
MV_TORCH = ["torch==2.11.0", "torchaudio==2.11.0"]
MV_PACKAGES = ["demucs==4.0.1", "soundfile", "librosa==0.11.0"]
MV_IMPORTS = "import torch, soundfile, librosa, demucs.apply, demucs.pretrained"
MV_WARMUP = "from demucs.pretrained import get_model; get_model('htdemucs')"


# setup の記録(logs/setup.log に追記)。Windows Terminal で画面が消え、どこで止まったか分からなかった(2026-11-28)。
# エンジン自身のスクリプトの出力は画面にだけ出る(記録には手順の始まりと終了コードが残る)
_log_file = None
_log_path: Optional[Path] = None


def say(msg: str = "") -> None:
    print(msg, flush=True)
    log_line(msg)


def log_line(msg: str) -> None:
    """記録にだけ書く(開いていなければ何もしない)。"""
    if _log_file is None:
        return
    try:
        _log_file.write(msg + "\n")
        _log_file.flush()
    except (OSError, ValueError):
        pass


def open_log(root: Path) -> Optional[Path]:
    global _log_file, _log_path
    try:
        (root / "logs").mkdir(exist_ok=True)
        _log_path = root / "logs" / "setup.log"
        _log_file = open(_log_path, "a", encoding="utf-8")
    except OSError:
        _log_file, _log_path = None, None
    return _log_path


def is_win(plat: str = None) -> bool:
    return (plat or sys.platform) == "win32"


# ---- 事前確認(純粋な部分) ----

def missing_tools(which: Callable = shutil.which, plat: str = None) -> list:
    """PATH に無い必須ツールを [(名前, 入れ方のヒント)] で返す。"""
    if is_win(plat):
        hints = {"git": "winget install --id Git.Git -e --source winget",
                 "ffmpeg": "winget install --id Gyan.FFmpeg -e --source winget"}
    else:
        hints = {"git": "sudo apt install git", "ffmpeg": "sudo apt install ffmpeg"}
    return [(t, h) for t, h in hints.items() if not which(t)]


def parse_gpu_query(text: str) -> Optional[tuple]:
    """`nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits` の最初の行 → (名前, 総 VRAM の MiB)。"""
    for line in text.strip().splitlines():
        name, _, total = line.rpartition(",")
        try:
            return name.strip(), int(float(total.strip()))
        except ValueError:
            continue
    return None


def resource_warnings(ram_gib: Optional[float], vram_mib: Optional[int]) -> list:
    out = []
    if ram_gib is not None and ram_gib < MIN_RAM_GIB:
        out.append(f"CPU メモリが {ram_gib:.0f}GB です。CPU メモリ 32GB 未満では動画の準備(量子化)と音楽の同梱 LLM が厳しくなります")
    if vram_mib is not None and vram_mib / 1024 < MIN_VRAM_GIB:
        out.append(f"VRAM が {vram_mib / 1024:.1f}GB です。6GB 未満では画角を絞っても動かない処理があります(推奨は 12GB 以上)")
    return out


def disk_warning(free_gib: float, models: bool, ref: bool = True, h3_4bit_only: bool = False, h3_best: bool = False, h3_light: bool = False,
                 h3_add: Optional[int] = None) -> Optional[str]:
    """h3_4bit_only: 動画は 4bit だけ(110)。h3_best: 4bit に最高画質も足す(195 / --no-ref 160)。どちらでもない = int8 だけの従来の流れ(165 / 130)。"""
    if h3_add is not None:             # 入っている int8 に 4bit を足すだけ(h3_add_need_gib)
        return f"ディスクの空きが {free_gib:.0f}GB です。4bit のモデルを足すには約 {h3_add}GB 要ります" if models and free_gib < h3_add else None
    if h3_light:                       # 28GiB 未満のフル版で 4bit だけ(120)
        need = NEED_DISK_LIGHT_GIB
    elif h3_4bit_only:
        need = NEED_DISK_4BIT_GIB
    elif h3_best:
        need = NEED_DISK_BEST_GIB if ref else NEED_DISK_BEST_NO_REF_GIB
    else:
        need = NEED_DISK_GIB if ref else NEED_DISK_NO_REF_GIB
    if models and free_gib < need:
        return f"ディスクの空きが {free_gib:.0f}GB です。モデルまで入れると約 {need}GB 要ります"
    return None


def h3_add_need_gib(selected: list, st: dict, tier: Optional[dict], ref: bool = True, high48: bool = False) -> Optional[int]:
    """setup --only h3 で、int8 のキャッシュが揃っている PC に 4bit を足すとき、足す分だけの空きの目安(もう入っていれば 0)。
    ほかのとき(新しく入れる・ほかのエンジンも入れる・int8 が揃っていない)は None = 全部を入れるときの目安を使う。
    st は h3cache.cache_status に "w4a8"(4bit の 2 つが揃っている)を足したもの。"""
    if list(selected) != ["h3"] or high48 or not (tier and tier["int8"] and tier["w4a8"]) or not st["base"] or (ref and not st["ref"]):
        return None
    return 0 if st["w4a8"] else NEED_DISK_ADD_4BIT_GIB


# ---- 取り込みの判断(純粋な部分) ----

@dataclass
class Source:
    action: str          # existing / missing-dir / present / blocked / home / clone / download
    path: Path
    message: str
    run_setup: bool      # この後、環境とモデルの準備をするか


def toml_dir_example(name: str, path: Path) -> str:
    """studio.local.toml に書く例。パスはリテラル文字列('...')にして、Windows の \\ をそのまま書けるようにする。"""
    return f"[components.{name}]\ndir = '{path}'"


def aivis_exe_name(plat: str = None) -> str:
    return "run.exe" if is_win(plat) else "run"


def find_aivis_exe(d: Path, plat: str = None) -> Optional[Path]:
    """studio.components の探し方と同じ: <dir>/run[.exe] か <dir>/Windows-x64|Linux-x64/run[.exe]。"""
    exe, sub = ("run.exe", "Windows-x64") if is_win(plat) else ("run", "Linux-x64")
    for c in (d / exe, d / sub / exe):
        if c.is_file():
            return c
    return None


# 既に入れてあるエンジンを探すときのフォルダ名(リポジトリ名の別名も)
REPO_ALIASES = {"h3": ("minimax-h3", "Diffusers_minimax-h3"), "h3image": ("minimax-h3-image-server",),
                "ace": ("ACE-Step-1.5-fast", "ACE-Step-1.5", "ACE-Step"), "aivis": ("AivisSpeech-Engine", "AivisSpeech")}


def existing_candidates(name: str, repo: str, home: Path, plat: str = None) -> list:
    """既に入れてあるかもしれない場所: ホーム直下・ホームの AI / ai / Documents・(Windows)各ドライブの直下と AI フォルダ。"""
    names = [repo, *[a for a in REPO_ALIASES.get(name, ()) if a != repo]]
    bases = [Path(home), *(Path(home) / d for d in ("AI", "ai", "Documents", "github", "src"))]
    if is_win(plat):
        for drive in "CDEF":
            root = Path(f"{drive}:/")       # WindowsPath では C:\ になる
            bases += [root, root / "AI", root / "ai"]
    out = []
    for b in bases:
        for n in names:
            c = b / n
            if c not in out:
                out.append(c)
    return out


def looks_installed(name: str, d: Path, plat: str = None) -> bool:
    """そのフォルダが、そのエンジンを入れたものらしいか(AivisSpeech は実行ファイル、他は git の取り込み + Python 環境)。"""
    try:
        if not d.is_dir():
            return False
        if name == "aivis":
            return find_aivis_exe(d, plat) is not None
        return (d / ".git").exists() and any((d / v).is_dir() for v in ("venv", ".venv"))
    except OSError:
        return False


def toml_string(value) -> str:
    """TOML の文字列リテラル。' を含まなければ '...'(Windows のパスの \\ をそのまま書ける)、含めば "..." で \\ と " を逃がす
    (O'Brien のようなフォルダ名で、読めない studio.local.toml を書いて管理役が起動しなくなっていた)。"""
    s = str(value)
    if "'" not in s:
        return f"'{s}'"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _bare(line: str) -> str:
    """節の見出しの比較用: 後ろのコメントを外す([components.h3]  # メモ)。"""
    s = line.strip()
    return s.split("#", 1)[0].strip() if s.startswith("[") else s


def write_local_dir(local_toml: Path, name: str, path: Path) -> None:
    """studio.local.toml に [components.<name>] dir = '...' を足す(無ければ作る)。同じ節があれば、その節の dir の行を置き換える。"""
    lines = local_toml.read_text(encoding="utf-8").splitlines() if local_toml.is_file() else []
    head, entry = f"[components.{name}]", f"dir = {toml_string(path)}"
    if head in (_bare(ln) for ln in lines):
        i = next(k for k, ln in enumerate(lines) if _bare(ln) == head)
        j = next((k for k in range(i + 1, len(lines)) if lines[k].lstrip().startswith("[")), len(lines))
        body = [ln for ln in lines[i + 1:j] if not re.match(r"\s*dir\s*=", ln)]
        lines = lines[:i + 1] + [entry] + body + lines[j:]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [head, entry]
    local_toml.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_local_env(local_toml: Path, name: str, key: str, value: str) -> bool:
    """studio.local.toml の [components.<name>.env] に key = '...' を書く(節が無ければ作る。同じキーがあれば置き換える)。
    [components.<name>] の中に env = {...} の形で書いてあると節を足せない(TOML の重複)ので、書かずに False。"""
    lines = local_toml.read_text(encoding="utf-8").splitlines() if local_toml.is_file() else []
    comp, head, entry = f"[components.{name}]", f"[components.{name}.env]", f"{key} = {toml_string(value)}"
    stripped = [_bare(ln) for ln in lines]
    if comp in stripped:
        i = stripped.index(comp)
        j = next((k for k in range(i + 1, len(lines)) if stripped[k].startswith("[")), len(lines))
        if any(re.match(r"env\s*=", ln) for ln in stripped[i + 1:j]):
            return False
    if head in stripped:
        i = stripped.index(head)
        j = next((k for k in range(i + 1, len(lines)) if stripped[k].startswith("[")), len(lines))
        body = [ln for ln in lines[i + 1:j] if not re.match(rf"\s*{re.escape(key)}\s*=", ln)]
        lines = lines[:i + 1] + [entry] + body + lines[j:]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [head, entry]
    local_toml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def write_local_value(local_toml: Path, head: str, key: str, literal: str) -> bool:
    """studio.local.toml の節 head(例 "[storage]"・"[storage.placement]")に key = literal を書く(節が無ければ作る。同じキーがあれば
    置き換える)。literal は TOML の値の書き方のまま(toml_string(...) か数字)。親の節に同じ名前の値が {...} の形で書いてあると節を足せない
    (TOML の重複)ので、書かずに False。"""
    lines = local_toml.read_text(encoding="utf-8").splitlines() if local_toml.is_file() else []
    stripped = [_bare(ln) for ln in lines]
    inner = head.strip("[]")
    if "." in inner:
        parent, leaf = inner.rsplit(".", 1)
        if f"[{parent}]" in stripped:
            i = stripped.index(f"[{parent}]")
            j = next((k for k in range(i + 1, len(lines)) if stripped[k].startswith("[")), len(lines))
            if any(re.match(rf"{re.escape(leaf)}\s*=", ln) for ln in stripped[i + 1:j]):
                return False
    entry = f"{key} = {literal}"
    if head in stripped:
        i = stripped.index(head)
        j = next((k for k in range(i + 1, len(lines)) if stripped[k].startswith("[")), len(lines))
        body = [ln for ln in lines[i + 1:j] if not re.match(rf"\s*{re.escape(key)}\s*=", ln)]
        lines = lines[:i + 1] + [entry] + body + lines[j:]
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [head, entry]
    local_toml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


ASSUME_YES = False       # --yes: 聞かずに既定で答える(画面の「ローカルに入れ直す」が、確認を済ませてから付ける)


def ask_yes(question: str, default: bool = True) -> bool:
    """端末で [Y/n] を聞く。端末でなければ(自動実行)既定にしない: False。--yes なら聞かずに既定。"""
    if ASSUME_YES:
        say(f"{question} [{'Y/n' if default else 'y/N'}] {'y' if default else 'n'}(--yes)")
        return default
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        ans = input(f"{question} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    except EOFError:
        return False
    return default if not ans else ans in ("y", "yes", "はい")


def decide_source(name: str, cfg: Settings, home: Path, clone_anyway: bool = False, plat: str = None) -> Source:
    """エンジン 1 つについて「既存を使う / 取り込み済み / 取り込む」を決める。何もダウンロードしない。"""
    comp = COMPS[name]
    target = cfg.component_dir(name)
    if cfg.components.get(name, {}).get("dir"):
        if target.is_dir():
            return Source("existing", target, f"既存を使います: {target}(取り込みもモデル取得も飛ばします)", False)
        return Source("missing-dir", target,
                      f"studio.local.toml の [components.{name}] dir のフォルダがありません: {target}\n"
                      "  パスを直すか、dir の行を消して setup をやり直してください(このエンジンは飛ばします)", False)
    if comp.url:
        present = (target / ".git").exists() or (target.is_dir() and any(target.iterdir()))
    else:
        present = find_aivis_exe(target, plat) is not None
    if present:
        return Source("present", target, f"取り込み済みです: {target}", True)
    if not comp.url and target.is_dir() and any(target.iterdir()):
        return Source("blocked", target,
                      f"{target} は空ではなく、AivisSpeech の実行ファイル({aivis_exe_name(plat)})もありません。"
                      "中身を確認して、不要ならそのフォルダを消してからやり直してください", False)
    repo = str(cfg.components.get(name, {}).get("repo", comp.repo))
    in_home = next((c for c in existing_candidates(name, repo, home, plat) if looks_installed(name, c, plat)), None)
    if in_home is not None:
        msg = (f"{in_home} が見つかりました。これを使うなら studio.local.toml に dir を書いてください(例):\n"
               + "\n".join("    " + ln for ln in toml_dir_example(name, in_home).splitlines())
               + "\n  新しく取り込み直すなら --clone-anyway を付けて setup をやり直してください(このエンジンは飛ばします)")
        if not clone_anyway:
            return Source("home", in_home, msg, False)
    return Source("download" if not comp.url else "clone", target,
                  f"取り込みます: {comp.url or aivis_url()} → {target}", True)


# ---- エンジンごとのコマンド(純粋な部分) ----

@dataclass
class Step:
    label: str
    argv: list
    cwd: str = "."                               # エンジンのフォルダからの相対
    env: dict = field(default_factory=dict)


def format_command(argv: list, plat: str = None) -> str:
    return subprocess.list2cmdline(argv) if is_win(plat) else shlex.join(argv)


def component_steps(name: str, models: bool = True, ace_xl: bool = False, have_venv: bool = False,
                    plat: str = None, h3_ref: bool = True, h3image_steps: int = h3imgcache.DEFAULT_STEPS, h3_int8: bool = True) -> list:
    """環境とモデルの準備に呼ぶコマンド(エンジン自身のスクリプト)。相対パスはエンジンのフォルダ基準。"""
    win = is_win(plat)
    env = {"HF_HUB_DISABLE_SYMLINKS": "1"} if win else {}
    if name == "h3":
        steps = [Step("h3: 環境の作成(scripts/install)", ["cmd", "/c", "scripts\\install.bat"] if win
                      else ["bash", "scripts/install.sh"])]
        if models:
            py = "venv\\Scripts\\python.exe" if win else "venv/bin/python"
            script = "scripts\\prepare_lowvram.py" if win else "scripts/prepare_lowvram.py"
            # --ref: 参照モード(Ref2VA / Ref2I、Vocal Lock)用の transformer_ref の量子化キャッシュ(+約 32GB)。
            # このスタジオは参照モードを使うので既定で付ける(--no-ref で外せる)
            if h3_int8:
                argv = [py, script] + (["--ref"] if h3_ref else [])
                steps.append(Step("h3: モデルの準備(scripts/prepare_lowvram.py)", argv, env=env))
            else:
                # 標準の構成だけ(4bit の 2 つと映像 VAE の fp16 は別の手順 lite_setup.install_h3_4bit が足す)。prepare_lowvram.py は使わない
                # (手順 1 が公式の fp32 の映像 VAE vae/*(約 10.4GB)を必ず取り、手順 3 がその fp16 の写し(約 4.6GiB)を作るため)。
                # bf16 の本体(transformer の重み 66GB × 2)も、4B + 投影のテキストエンコーダ(w4a8 の級では使わない)も取らず、
                # MiniMaxAI の小物(設定・音声 VAE・scheduler・tokenizer・processor・vae/config.json)だけ HF キャッシュへ取る
                argv = [py, "-c", lite_setup.h3_4bit_small_code()]
                steps.append(Step("h3: 小物の取得(MiniMaxAI の設定・音声 VAE など。公式の fp32 の映像 VAE は取りません。bf16 の本体も取りません)",
                                  argv, env=env))
        return steps
    if name == "h3image":
        py = ".venv\\Scripts\\python.exe" if win else ".venv/bin/python"
        req = "requirements-windows.txt" if win else "requirements.txt"
        steps = []
        if not have_venv:
            steps.append(Step("h3image: 仮想環境の作成(uv venv)", ["uv", "venv", "--python", "3.12", ".venv"]))
        # --index-strategy unsafe-best-match: requirements の --extra-index-url(PyTorch の配布元)に無い wheel(Windows の torchao など)を
        # PyPI からも探す(pip と同じ探し方。uv の既定は最初に見つかった取得先だけを見るので、Windows で依存が 1 つも入らなかった)
        steps.append(Step("h3image: 依存パッケージ(uv pip install)", ["uv", "pip", "install", "--python", py, "-r", req,
                                                                 "--index-strategy", "unsafe-best-match"]))
        if models:
            # --build-cache: 本体の transformer キャッシュ(ステップ数ごと、約 11GB)も作る。無いと最初の生成で 62GB を取得して作るので、
            # 1 時間以上かかり、RAM 16GB の PC ではメモリが埋まりきる(2026-11-26、Windows の実機の報告)。作るのは GPU(CUDA)を使う
            argv = h3imgcache.prepare_argv(h3image_steps, plat)
            steps.append(Step(f"h3image: モデルの準備と本体のキャッシュ(scripts/prepare_models.py --build-cache {h3image_steps}。GPU を使います)",
                              argv, env=env))
        return steps
    if name == "ace":
        # --no-client(easy-music の環境を作らない)は Linux の setup.sh だけにある。Windows の setup.bat は
        # 未知の引数を無視するが、紛らわしいので付けない(easy-music の .venv が作られるが使わないだけ)
        args = ([] if ace_xl else ["--12gb"]) + ([] if win else ["--no-client"]) + ([] if models else ["--no-models"])
        argv = (["cmd", "/c", "setup.bat"] if win else ["bash", "setup.sh"]) + args
        return [Step("ace: 環境とモデル(setup)", argv, env=env)]
    return []                                         # aivis は配布版


def python312_env(plat: str = None, which: Callable = shutil.which, run: Callable = subprocess.run) -> dict:
    """h3 の install.sh は python3.12 を探す。無ければ uv で入れて PYTHON を渡す(Linux のみ)。"""
    if is_win(plat) or which("python3.12"):
        return {}
    if not which("uv"):
        return {}
    run(["uv", "python", "install", "3.12"], check=False)
    out = run(["uv", "python", "find", "3.12"], capture_output=True, text=True, check=False)
    found = (out.stdout or "").strip().splitlines()
    return {"PYTHON": found[0]} if out.returncode == 0 and found else {}


# ---- 既に入れてあるエンジン(h3)の量子化キャッシュ ----
# setup は既存のエンジンの取り込みもモデルの準備もしないが、Windows と RAM 48GB 未満の PC では、エンジンが重みを量子化キャッシュの
# ファイルから流すので、キャッシュが無いと動かない(参照モード用が無いと、MV は曲の分離と演出に数分かけた後に最初のシーンで断られる。
# 2026-11-26、Windows の実機の報告)。そこで有無を確かめ、足りなければ作るか聞く。判定と場所は studio/h3cache.py(管理役と同じ)。

H3_CACHE_LABEL = {"base": "本体(transformer_int8、約 32GB。T2VA・FL2VA・T2I)",
                  "ref": "参照モード用(transformer_ref_int8、約 32GB。MV・参照画像のショート動画・動画タブの参照モード)"}
H3_CACHE_DISK_GB = {"base": 37, "ref": 37}      # 作るのに要るディスクの空き(どちらも書く 32GB + 取得中のシャード 1 つ分 4.7GB。12-12 に実物で測った)


def ensure_h3_skill(h3_dir: Path) -> bool:
    """動画のプロンプト強化に要る公式スキルの参照(エンジンの skills_cache/h3-prompt-writing)が無ければ取る(エンジンの scripts/fetch_h3_skill.py)。
    取れなくても setup は止めない(次の強化のときにもう一度取る。手で取るコマンドを出す)。"""
    if h3skill.ready(h3_dir):
        return True
    say("\n>>> h3: 公式プロンプトスキルの参照の取得(scripts/fetch_h3_skill.py。動画のプロンプト強化に要ります)")
    ok, msg = h3skill.fetch(h3_dir)
    say("    " + msg)
    return ok


def h3_venv_python(h3_dir: Path, plat: str = None) -> Optional[Path]:
    """エンジン(h3)の venv の python(studio.components と同じく venv → .venv の順)。無ければ None。"""
    sub = "Scripts/python.exe" if is_win(plat) else "bin/python"
    return next((p for p in (Path(h3_dir) / v / sub for v in ("venv", ".venv")) if p.is_file()), None)


def h3_cache_status(h3_dir: Path, want_ref: bool = True, env: dict = None, plat: str = None) -> dict:
    """既に入れてあるエンジン(h3)の量子化キャッシュ: {"base": 本体があるか, "ref": 参照モード用があるか, "venv": エンジンの venv の python か None,
    "missing": 作るもの(want_ref が False なら参照モード用は数えない), "dir": キャッシュの置き場所}。置き場所はエンジンと同じく、環境変数
    H3_TRANSFORMER_PREQUANT_DIR / H3_TE_PREQUANT_DIR があればそこ(env を渡さなければこのプロセスの環境)、無ければ <エンジン>/models/prequant。
    できあがりの印は、フォルダの config.json と meta.json(作りかけは <名前>.tmp にあるので数えない)。"""
    st = h3cache.cache_status(h3_dir, env)
    missing = [k for k in ("base", "ref") if not st[k] and (k == "base" or want_ref)]
    return {"base": st["base"], "ref": st["ref"], "venv": h3_venv_python(h3_dir, plat), "missing": missing, "dir": st["dir"]}


def h3_cache_step(h3_dir: Path, venv: Path, want_ref: bool = True, env: dict = None, plat: str = None) -> Step:
    """足りないキャッシュを作る手順: エンジンの venv の python で scripts/prepare_lowvram.py(+ --ref)。できているキャッシュは prepare が飛ばす。
    環境は component_steps の h3 のモデルの準備と同じ(Windows は HF_HUB_DISABLE_SYMLINKS。python312_env は install.sh 用なので要らない)。
    キャッシュの置き場所を環境変数で変えているときは、prepare にも同じ場所を H3_TE_PREQUANT_DIR で渡す(prepare はそれだけを見る)。"""
    win = is_win(plat)
    step_env = {"HF_HUB_DISABLE_SYMLINKS": "1"} if win else {}
    moved = h3cache.moved_prequant_dir(h3_dir, env)
    if moved:
        step_env["H3_TE_PREQUANT_DIR"] = str(moved)
    script = "scripts\\prepare_lowvram.py" if win else "scripts/prepare_lowvram.py"
    return Step("h3: 量子化キャッシュの準備(scripts/prepare_lowvram.py)", [str(venv), script] + (["--ref"] if want_ref else []), env=step_env)


def plan_existing_h3(h3_dir: Path, want_ref: bool = True, env: dict = None, plat: str = None, moved: bool = False) -> Optional[Step]:
    """既に入れてあるエンジン(h3)の量子化キャッシュを確かめて知らせ、足りなければ作るか聞く(既定は「はい」)。作るなら、その手順を返す
    (走らせるのは、ほかのエンジンの準備と同じ段で)。聞かないで None を返すのは: 足りている / エンジンの venv が無い(先に install)/
    この PC ではエンジンが起動時に bf16 から作れる(Linux で RAM 48GB 以上。ここで prepare を走らせると、エンジンが使う bf16 の重みを
    消してしまうので勧めない)/ 端末でない・「いいえ」(作るコマンドを出す)。env はエンジンが受け取る環境(既定はこのプロセスの環境)。"""
    env = os.environ if env is None else env
    st = h3_cache_status(h3_dir, want_ref, env, plat)
    if not st["missing"]:
        say(f"  キャッシュ: 本体 {'✓' if st['base'] else '未'} 参照用 " + ("✓" if st["ref"] else "未(--no-ref なので作りません)"))
        return None
    say(f"  量子化キャッシュがありません(場所: {st['dir']}):")
    for k in st["missing"]:
        say(f"    - {H3_CACHE_LABEL[k]}")
    if st["venv"] is None:
        say("  先にエンジンの install を実行してください(venv がありません)。終わってから setup をもう一度実行すると、キャッシュを作るか聞きます:")
        say(f"    cd {h3_dir}")
        say("    " + format_command(component_steps("h3", models=False, plat=plat)[0].argv, plat))
        return None
    if not h3cache.has_prepare_script(h3_dir):
        say("  このエンジンは古く、キャッシュを作る scripts/prepare_lowvram.py がありません。update(update.bat / update.sh。README の「更新(スタジオとエンジン)」)で"
            "更新してから、setup をもう一度実行してください")
        return None
    keep_source = False
    if not (h3cache.group_offload(env) and h3cache.file_streaming(env, plat)):
        if not moved:
            say("  この PC では、エンジンが起動時に bf16 の重みから作れるので、無くても動きます。先に作っておくなら(bf16 の重みは消さずに残します):")
            say("    " + h3cache.prepare_command(h3_dir, env, plat, ref=want_ref, keep_source=True))
            return None
        # 置き場所を変えた(--storage): 新しい場所には bf16 の重みも無いので作る。この PC のエンジンは bf16 も読むので残す
        keep_source = True
        say("  重みの置き場所を変えたので、新しい場所にキャッシュを作ります(この PC のエンジンは bf16 の重みも読むので、消さずに残します)")
    say("  この PC(Windows、または RAM 48GB 未満)では、エンジンは重みをこのキャッシュのファイルから流すので、無いと使えません")
    say(f"  作るには数時間かかります(重みをシャード 1 つずつ取得して量子化し、取得した分は消す。ディスクの空き 約 "
        f"{sum(H3_CACHE_DISK_GB[k] for k in st['missing'])}GB、RAM 16GB で作れます。GPU は使いません)")
    if not ask_yes("  いま作りますか?"):
        say("  作らずに進みます。後で作るなら(スタジオを止めてから):")
        say("    " + h3cache.prepare_command(h3_dir, env, plat, ref=want_ref, keep_source=keep_source))
        return None
    step = h3_cache_step(h3_dir, st["venv"], want_ref, env, plat)
    if keep_source:
        step.argv.append("--keep-source")
    return step


# ---- 動画のエンジン(h3)の構成: 標準の構成(4bit)と最高画質(int8)(studio/h3config.py)----
# VRAM 28GiB 以上のフル版では、新しく入れる人には 4bit の 2 つだけを入れる(標準の構成。約 25GB)。int8 の 2 つ(ディスク +約 64GB。元の bf16 133GB はシャードごとに取得・量子化して消す)は、
# 最高画質を選んだときだけ。既に int8 を入れている人には、4bit の 2 つを足せる(int8 は消さない)。28GiB 未満・ライト版・--no-models は今までどおり
# (int8、問いは出さない)。判定の部品は純粋に分けてあり、取得も変換もしない。

H3_BEST_QUESTION = ("  最高画質の構成(int8 の重み 2 つ。いままでの構成)も入れますか?(標準の構成の 4bit だけなら約 25GB です。"
                    "最高画質はディスクが +約 87GB(int8 の 2 つ 64GB・投影のテキストエンコーダ 9GB・fp32 の VAE とその写し 14GB。元の bf16 133GB はシャード 1 つずつ取得して量子化し、消しながら作る)で、数時間かかります。あとから setup --h3-best でも入れられます)")
H3_ADD_4BIT_QUESTION = ("  標準の構成の重み(4bit の 2 つ 約 25GB・fp16 の映像 VAE 約 5GB・turbo LoRA 約 1.4GB。取得もディスクも +約 31GB)を足しますか?"
                        "(int8 は消しません。足すと、設定の既定が標準の構成"
                        "(速く、32GB のカードでも動く)になります。最高画質は設定で戻せます)")


def h3_presence(h3_dir: Path, env: dict = None) -> dict:
    """エンジン(h3)の置き場所にある重み: {"int8": int8 のキャッシュが 1 つでもある(作りかけの手前まで進んだ人も「最高画質を使う人」とみなす),
    "w4a8": 標準の構成の 4bit が 2 つとも揃っている}。置き場所は h3cache.cache_status と同じ(env の指定も見る)。"""
    st = h3cache.cache_status(h3_dir, env)
    return {"int8": bool(st["base"] or st["ref"] or h3_int8_in_progress(h3_dir, env)), "w4a8": h3cache.w4a8_ready(h3_dir, env)}


def h3_int8_in_progress(h3_dir: Path, env: dict = None) -> bool:
    """作りかけの int8(prepare_lowvram.py が <名前>.tmp に作っている途中で止まったもの。ライト版の級では見ない)があるか。"""
    if h3cache.lite_profile(env):
        return False
    try:
        root = h3cache.prequant_dir(h3_dir, env)
        return any((root / (name + ".tmp")).exists() for name in (h3cache.BASE_CACHE, h3cache.REF_CACHE))
    except OSError:
        return False


def h3_tier_eligible(models: bool, lite: bool, vram_mib: Optional[int], cfg: Settings = None) -> bool:
    """構成の問いを出す PC か: モデルまで入れる、ライト版でない、総 VRAM 28GiB 以上(分からなければ出さない = 今までどおり)。"""
    return bool(models and not lite and vram_mib and vram_mib >= h3config.STANDARD_MIN_MIB and not (cfg is not None and edition.is_lite(cfg)))


def h3_tier_skip_reason(args, models: bool, lite: bool, vram_mib: Optional[int], selected: list) -> Optional[str]:
    """--h3-4bit / --h3-best が付いているのに効かないとき、その理由(付いていない・効くなら None)。効かないと今までの int8 の流れになる。"""
    flags = " / ".join(f for f, on in (("--h3-4bit", getattr(args, "h3_4bit", False)), ("--h3-best", getattr(args, "h3_best", False))) if on)
    if not flags:
        return None
    if "h3" not in selected:
        why = "--only に h3 がありません"
    elif lite:
        why = "ライト版です"
    elif not models:
        why = "--no-models です(モデルは入れません)"
    elif not vram_mib:
        why = "GPU の VRAM が分かりません(nvidia-smi が読めません)"
    else:
        return None
    return f"{flags} は使いません: {why}。動画(h3)は今までの手順(int8)で入れます"


# ---- 28GiB 未満のフル版の動画のモデル: 今までどおり(int8)と、軽くて速い(4bit)(studio/h3config.py の small_pc)----
# 新しく入れる人には 1 問だけ聞く(Enter だけなら今までどおりの int8)。int8 で使っている人には聞かず、足し方を 1 行で知らせる
# (--h3-4bit で足す。int8 は消さず、画面で選ぶまで int8 のまま)。画像と音楽のエンジンは変わらない。

H3_LIGHT_QUESTION = ("  動画のモデルを、軽くて速い(4bit)だけにしますか?\n"
                     "    Enter / n: 今までどおり(int8)。取得 約 152GB、ディスクに残るのは 約 88GB、数時間かかります\n"
                     "    y        : 軽くて速い(4bit)。取得 約 41GB、ディスクに残るのは 約 45GB。1 場面の生成も短くなります(画の細部は int8 と変わります)\n"
                     "  あとから、もう片方も足せます(--h3-4bit / --h3-best)。両方あれば、画面の「エンジン」の MiniMax-H3 の行で切り替えられます")


def h3_small_eligible(models: bool, lite: bool, vram_mib: Optional[int], cfg: Settings = None) -> bool:
    """動画のモデル(int8 / 4bit)を選べる PC か: モデルまで入れる、ライト版でない、総 VRAM 28GiB 未満(分からなければ今までどおり)。"""
    return bool(models and not lite and vram_mib and vram_mib < h3config.STANDARD_MIN_MIB and not (cfg is not None and edition.is_lite(cfg)))


def decide_h3_small(have: dict, prior: Optional[dict] = None, best: bool = False, four_bit: bool = False,
                    chosen: Optional[str] = None, ask: Callable = None) -> dict:
    """28GiB 未満のフル版で、動画のエンジン(h3)に何を入れるか。返す形は decide_h3_tier と同じで、"small": True と、4bit だけにしたので
    [h3] config = "light" を書くか("write_light")が付く。chosen は [h3] config に書いてある値(4bit を選んで途中で止まった人に、もう一度聞かない)。
    問いは、まだ何も入っていない人にだけ。int8 のある人の既定は変えない(4bit を足しても "light" は書かない)。"""
    ask = ask or ask_yes
    ref = prior or have
    if ref["int8"]:
        int8, w4a8 = True, bool(four_bit or ref["w4a8"])
    elif ref["w4a8"]:
        int8, w4a8 = bool(best), True
    elif best:
        int8, w4a8 = True, bool(four_bit)
    else:
        w4a8 = bool(four_bit or chosen == "light" or (chosen != "best" and ask(H3_LIGHT_QUESTION, default=False)))
        int8 = not w4a8
    return {"small": True, "int8": int8, "w4a8": w4a8, "write_best": False, "write_light": bool(w4a8 and not ref["int8"] and not (best and not ref["w4a8"]))}


def h3_high48_skip_reason(args, models: bool, lite: bool, vram_mib: Optional[int], selected: list) -> Optional[str]:
    """--h3-high48 が付いているのに効かないとき、その理由(付いていない・効くなら None)。効かないときは高画質(48GB)の重みを入れない。"""
    if not getattr(args, "h3_high48", False):
        return None
    if "h3" not in selected:
        why = "--only に h3 がありません"
    elif lite:
        why = "ライト版です"
    elif not models:
        why = "--no-models です(モデルは入れません)"
    elif not vram_mib:
        why = "GPU の VRAM が分かりません(nvidia-smi が読めません)"
    elif vram_mib < h3config.HIGH48_MIN_MIB:
        why = f"総 VRAM が {h3config.HIGH48_MIN_MIB // 1024}GiB 未満です"
    else:
        return None
    return f"--h3-high48 は使いません: {why}。高画質(48GB)の重みは入れません"


H3_HIGH48_NEEDS_4BIT = ("--h3-high48 には、標準の構成の 4bit の重みが先に要ります(高画質(48GB)も文章からの動画に 4bit を使います)。"
                        "先に python scripts/setup.py --only h3 --h3-4bit を実行してください(同じ回に --h3-4bit を付けてもかまいません)")


def h3_high48_needs_4bit(args, have_4bit: bool) -> bool:
    """--h3-high48 を付けたのに 4bit が無く、この回にも入れない(--h3-4bit / --h3-best が無い)とき真。"""
    return bool(getattr(args, "h3_high48", False) and not (have_4bit or args.h3_4bit or args.h3_best))


def h3_4bit_step_env(cfg: Settings, plat: str = None) -> dict:
    """install_h3_4bit に渡す環境: 倉庫の指定に、Windows では HF_HUB_DISABLE_SYMLINKS(ほかの取得の手順と同じ)。"""
    return {**({"HF_HUB_DISABLE_SYMLINKS": "1"} if is_win(plat) else {}), **storage_step_env("h3", cfg)}


def decide_h3_tier(have: dict, prior: Optional[dict] = None, best: bool = False, four_bit: bool = False,
                   ask: Callable = None) -> dict:
    """動画のエンジン(h3)に何を入れるか。返す {"int8": int8 の準備を流す(今までの手順)か, "w4a8": 4bit の 2 つを入れるか,
    "write_best": 最高画質を選んだので studio.local.toml の [h3] config = "best" を書くか}。
    have はいまの置き場所の h3_presence、prior は置き場所を変える入れ直しのとき、前の置き場所の h3_presence(同じものを入れ直す)。
    best / four_bit は --h3-best / --h3-4bit。問いは ask(質問, default)で 1 つだけ:
      - 何も入っていない(新しく入れる): 最高画質も入れるか(既定は入れない)。入れない = 4bit だけ。
      - int8 が入っている: 4bit を足すか(既定は足さない。足すと設定の既定が標準の構成になるので、黙って切り替えない)。
      - 4bit だけが入っている: 問わない(最高画質は --h3-best で足せる)。"""
    ask = ask or ask_yes
    ref = prior or have
    out = {"int8": bool(best or ref["int8"]), "w4a8": True, "write_best": False}
    if out["int8"]:
        out["w4a8"] = bool(best or four_bit or ref["w4a8"] or ask(H3_ADD_4BIT_QUESTION, default=False))
        out["write_best"] = bool(best and out["w4a8"])        # 4bit が入るので、既定が標準の構成に変わらないよう、選んだ最高画質を書く
    elif not (four_bit or ref["w4a8"]) and ask(H3_BEST_QUESTION, default=False):
        out["int8"], out["write_best"] = True, True
    return out


def h3_tier_message(tier: dict, have: dict) -> str:
    """決めたことを 1 行で。"""
    if tier.get("small"):
        names = [h3config.SMALL_LABEL[key] + ("(入っています)" if have[k] else "") for key, k in (("best", "int8"), ("light", "w4a8")) if tier[k]]
        hint = "" if tier["w4a8"] else (f"\n  軽くて速い(4bit)も {h3cache.LIGHT_COMMAND} で足せます(約 31GB。int8 は消しません。足したあと、画面で切り替えられます)")
        return "動画(h3)に入れるもの: " + " + ".join(names) + hint
    parts = []
    if tier["w4a8"]:
        parts.append("標準の構成の 4bit" + ("(入っています)" if have["w4a8"] else ""))
    if tier["int8"]:
        parts.append("最高画質の int8" + ("(入っています)" if have["int8"] else ""))
    return "動画(h3)に入れるもの: " + " + ".join(parts)


# ---- 画像のエンジン(h3image)のテキストエンコーダ: 動画のエンジン(h3)が作った量子化済みを使う ----
# 両エンジンのテキストエンコーダは同じもの(MiniMax-H3 の Qwen3-VL-32B を 51 層にして nf4 にしたもの。開発の PC では 1 つを共有して動いている)。
# h3 は 32gb / 48gb 級(およそ VRAM 20〜48GB のカード、またはスタジオの共有モード)で動いたときに保存する(studio/h3cache.py shared_te)。
# あれば h3image はそれを指し(H3IMG_TE_DIR)、prepare_models.py の約 57GB の取得と量子化を省く。8〜16GB の PC の h3 は小さい代わりの
# エンコーダを使うので、これは無い。書いた H3IMG_TE_DIR は、h3image の準備を流すたびに渡す(cfg.component_env。2 回目の setup で
# 渡し忘れ、省くはずの約 57GB の取得が始まっていた。2026-11-26 のレビュー)。

def share_h3_te(cfg: Settings, h3_dir: Optional[Path], img_dir: Path, local_toml: Path) -> dict:
    """h3image にテキストエンコーダが無く、h3 が作った量子化済みのものがあれば、それを使う(studio.local.toml の
    [components.h3image.env] に H3IMG_TE_DIR を書く)。prepare_models.py に渡す環境変数を返す(設定に書いてある分は、呼ぶ側が
    cfg.component_env で重ねる)。使わないなら {}。"""
    env = h3imgcache.engine_env(cfg)
    if h3imgcache.te_ready(img_dir, env):
        return {}
    if storage.placement("h3", cfg) != storage.placement("h3image", cfg):
        # 片方だけ外付け: 共有すると、内蔵に置いた方まで外付けが無いと動かなくなる(または倉庫の外を読む)ので、それぞれに置く
        say("  動画のエンジンと画像のエンジンの重みの置き場所(外付け / 内蔵)が違うので、テキストエンコーダは共有しません")
        return {}
    configured = str(cfg.component_env("h3image").get("H3IMG_TE_DIR") or "").strip()
    shared = h3cache.shared_te(h3_dir, h3cache.engine_env(cfg)) if h3_dir is not None and Path(h3_dir).is_dir() else None
    if shared is None:
        if configured:
            say(f"  studio.local.toml の [components.h3image.env] H3IMG_TE_DIR({configured})にテキストエンコーダがありません。"
                "準備はそこに作ります(動画のエンジンのものを使わないなら、その行を消してください)")
        return {}
    shared = shared.resolve()
    if not write_local_env(local_toml, "h3image", "H3IMG_TE_DIR", str(shared)):
        say(f"  動画のエンジンのテキストエンコーダ({shared})を使えますが、studio.local.toml の [components.h3image] に env = {{...}} が"
            " あるので書けませんでした。そこに H3IMG_TE_DIR を足すと、約 57GB の取得を省けます")
        return {}
    say(f"  テキストエンコーダは、動画のエンジンが作った量子化済みのものを使います: {shared}"
        "(約 57GB の取得と量子化を省きます。studio.local.toml の [components.h3image.env] に H3IMG_TE_DIR を書きました)")
    return {"H3IMG_TE_DIR": str(shared)}


# ---- テキストエンコーダを 1 つにする(動画のエンジンと画像のエンジンの両方がある PC) ----
# 動画のエンジン(h3)は、総 VRAM 20GB 以上で最初の起動のときに te_bnb-4bit_prune1 が無いと、元の bf16(66.7GB)を丸ごと取得して量子化し、
# 自分の分(約 17GB)を作る。画像のエンジンの準備(prepare_models.py)も同じものを 1 つずつ取得して量子化して作る。何もしないと、
# 新しく入れた PC では最初の起動のあとに約 84GB 増える(17GB の重複 + HF キャッシュに残る 66.7GB)。そこで、置き場所が同じなら 1 つにする:
#   1. どちらにも無い → 画像のエンジンの準備に、動画のエンジンの te_prequant_dir/te_bnb-4bit_prune1 へ作らせる(H3IMG_TE_DIR)
#   2. 画像のエンジンにだけある(既定の models/te) → 動画のエンジンの場所へ移して H3IMG_TE_DIR を書く(同じファイルシステムのときだけ)
#   3. 動画のエンジンにだけある → share_h3_te(画像のエンジンが使う)
#   4. 両方に別々にある → 何も消さず、案内だけ
# 倉庫(--storage)に置くときは今までどおり(share_h3_te だけ。倉庫の農場・作業場の読み替えとの整合は、確かめるまで広げない)。
# 総 VRAM が PROJ_TE_MAX_MIB 未満(32B を使わない)・片方のエンジンが無い・置き場所が違うときも今までどおり。
# te_quant.build は置き場所の親フォルダも作る(tmp.mkdir(parents=True))ので、動画のエンジンの models/prequant が先に無くてもよい。

def unify_te(cfg: Settings, h3_dir: Optional[Path], img_dir: Path, local_toml: Path, total_mib: Optional[int] = None) -> dict:
    """share_h3_te の拡張。prepare_models.py に渡す環境変数を返す(使わないなら {})。total_mib が None なら GPU が分からない扱い(条件に入れる)。"""
    if h3_dir is None or not Path(h3_dir).is_dir() or "h3" not in cfg.component_names() or "h3image" not in cfg.component_names():
        return share_h3_te(cfg, h3_dir, img_dir, local_toml)
    if storage.is_external("h3", cfg) or storage.is_external("h3image", cfg):
        return share_h3_te(cfg, h3_dir, img_dir, local_toml)
    if total_mib is not None and total_mib < h3cache.PROJ_TE_MAX_MIB:
        return share_h3_te(cfg, h3_dir, img_dir, local_toml)
    img_env = h3imgcache.engine_env(cfg)
    h3_env = h3cache.engine_env(cfg)
    configured = str(cfg.component_env("h3image").get("H3IMG_TE_DIR") or "").strip()
    target = (h3cache.te_prequant_dir(h3_dir, h3_env) / h3cache.SHARED_TE_NAME).resolve()
    shared = h3cache.shared_te(h3_dir, h3_env)
    own_ready = h3imgcache.te_ready(img_dir, img_env)
    own = h3imgcache.te_dir(img_dir, img_env)

    if shared is None and not own_ready:                                    # 1. どちらにも無い
        if configured:
            if (Path(img_dir) / configured).resolve() == target:
                return {}                                                   # 前の setup で書いた分(作りかけの再実行)。設定の env が準備に渡る
            return share_h3_te(cfg, h3_dir, img_dir, local_toml)            # 自分で決めた場所: 尊重する(案内は share_h3_te)
        if not write_local_env(local_toml, "h3image", "H3IMG_TE_DIR", str(target)):
            say("  テキストエンコーダを動画のエンジンと 1 つにしたいのですが、studio.local.toml の [components.h3image] に env = {...} が"
                f" あるので書けませんでした。そこに H3IMG_TE_DIR = {target} を足すと、最初の起動で約 67GB の取得と約 17GB の重複を省けます")
            return {}
        say(f"  テキストエンコーダ(約 17GB)は、動画のエンジンと画像のエンジンで 1 つにします。画像のエンジンの準備が {target} に作り、"
            "動画のエンジンは最初の起動でそれを使います(66.7GB の取得を省きます。studio.local.toml の [components.h3image.env] に H3IMG_TE_DIR を書きました)")
        return {"H3IMG_TE_DIR": str(target)}

    if shared is None:                                                      # 2. 画像のエンジンにだけある
        return {} if configured else _move_own_te(own, target, local_toml)  # 自分で場所を決めているときはそのまま

    if not own_ready:                                                       # 3. 動画のエンジンにだけある
        return share_h3_te(cfg, h3_dir, img_dir, local_toml)

    if own.resolve() != shared.resolve():                                   # 4. 両方に別々にある
        say(f"  テキストエンコーダ(約 17GB)が動画のエンジンと画像のエンジンに 1 つずつあります({shared} と {own})。"
            "どちらか 1 つで足りるので、容量を空けたいときは画像のエンジンの方を消し、studio.local.toml の [components.h3image.env] に "
            "H3IMG_TE_DIR = 動画のエンジンの場所 を書いてください(setup は何も消しません)")
    return {}


def _move_own_te(own: Path, target: Path, local_toml: Path) -> dict:
    """画像のエンジンの models/te を動画のエンジンの te_bnb-4bit_prune1 へ移して H3IMG_TE_DIR を書く。移せなければ案内だけ({})。"""
    if own.is_symlink() or target.exists() or target.is_symlink():
        say(f"  画像のエンジンのテキストエンコーダ({own})は、リンクか、移し先({target})が埋まっているので、移しません")
        return {}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.stat(own).st_dev != os.stat(target.parent).st_dev:
            say(f"  画像のエンジンのテキストエンコーダ({own})は、動画のエンジンの置き場所({target.parent})と別のドライブ(ファイルシステム)なので、"
                "移しません(約 17GB のコピーはしません)。動画のエンジンは最初の起動で自分の分を作ります(約 67GB の取得)。"
                "1 つにするなら、同じドライブへ手で移して、studio.local.toml の [components.h3image.env] に H3IMG_TE_DIR を書いてください")
            return {}
    except OSError as e:
        say(f"  テキストエンコーダを 1 つにするための確認に失敗したので、そのままにします({e})")
        return {}
    say(f"  画像のエンジンのテキストエンコーダ(約 17GB)を動画のエンジンの場所へ移して、1 つにします: {own} → {target}")
    try:
        os.replace(own, target)
    except OSError as e:
        say(f"  移せませんでした(使用中などです。エンジンとスタジオを止めてから、setup をもう一度実行してください)。そのままにします: {e}")
        return {}
    ok = False
    try:
        ok = write_local_env(local_toml, "h3image", "H3IMG_TE_DIR", str(target))
    finally:
        if not ok:
            try:
                os.replace(target, own)
            except OSError:
                say(f"  元に戻せませんでした。テキストエンコーダは {target} にあります。studio.local.toml の [components.h3image.env] に "
                    "H3IMG_TE_DIR を書いてください")
    if not ok:
        say("  studio.local.toml の [components.h3image] に env = {...} があって書けないので、移すのをやめました")
        return {}
    say("  移しました。studio.local.toml の [components.h3image.env] に H3IMG_TE_DIR を書きました(動画のエンジンは最初の起動でこれを使い、約 67GB を取りません)")
    return {"H3IMG_TE_DIR": str(target)}


# ---- 動画のエンジンの準備で残った bf16 の原本 ----

def sweep_h3_leftovers(h3_dir: Path, cfg: Settings, plat: str = None, total_mib: Optional[int] = None) -> float:
    """HF キャッシュ(models--MiniMaxAI--MiniMax-H3)の片づけ(studio/h3cache.py): 使っていない版のフォルダと、キャッシュが完成しているのに
    残っている bf16 の原本(Windows でシャードごとの削除に失敗した分。1 本 約 4.6GB)を消す。消した GB を返す。
    text_encoder の原本は、画像のエンジンが原本を要らず(量子化済みがある、または画像のエンジンを入れていない)、動画のエンジンも
    原本を読まない構成のときだけ。bf16 を直接読む構成(96gb 級)では何もしない。"""
    if total_mib is None:
        info = gpu_info()
        total_mib = info[1] if info else None
    env = h3cache.engine_env(cfg)
    # 画像のエンジンが text_encoder の原本を要らないか: 入れていない(無効か、フォルダが無い)か、量子化済みがある。
    # 画像のエンジンを入れないと、動画のエンジンは最初の起動で原本 66.7GB を丸ごと取って量子化するので、それを残さない(2026-12-12)。
    # 外付けの倉庫に置いた画像のエンジンは、つながっていないだけかもしれないので、量子化済みが見えるときだけ
    te_ready = True
    if "h3image" in cfg.component_names():
        img_dir = cfg.component_dir("h3image")
        if img_dir.is_dir() or storage.is_external("h3image", cfg):
            te_ready = img_dir.is_dir() and h3imgcache.te_ready(img_dir, h3imgcache.engine_env(cfg))
    stale = h3cache.stale_snapshots(env)
    found = h3cache.leftover_shards(h3_dir, env, plat, total_mib, te_ready)
    if not stale and not found:
        return 0.0
    if stale:
        say(f"  使っていない版のフォルダが {len(stale)} つあります(配布元の更新の前に取得したもの)。消します: {stale[0].parent}")
    if found:
        n = sum(len(v) for v in found.values())
        say(f"  使わなくなった bf16 の原本が {n} 本あります(量子化済みがあるので、動画のエンジンにも画像のエンジンにも要りません)。消します: {h3cache.hf_hub_cache(env)}")
    freed, failed = h3cache.sweep_leftovers(h3_dir, env, plat, total_mib, te_ready)
    if freed:
        say(f"  {freed:.1f}GB を空けました")
    for p in failed:
        say(f"  消せませんでした(エンジンもスタジオも止めてから、手で消してください): {p}")
    return freed


# ---- 既に入れてあるエンジン(h3image)の本体のキャッシュ ----
# setup は既存のエンジンのモデルの準備をしないが、キャッシュ(models/cache/ckw4a8_adaln_table_pdmd3 など)が無いと、最初の画像の生成で
# bf16 の本体 62GB を取得して作るので 1 時間以上かかる(2026-11-26、Windows の実機 8GB VRAM / 16GB RAM の報告)。判定は studio/h3imgcache.py。

def h3image_cache_status(img_dir: Path, steps: int = None, env: dict = None, plat: str = None) -> dict:
    """{"steps": 確かめたステップ数, "ready": あるか, "dir": 置き場所, "venv": エンジンの venv の python か None}。steps が None なら
    エンジンの既定(H3IMG_STEPS、無ければ 3)。"""
    env = os.environ if env is None else env
    st = h3imgcache.status(img_dir, env)
    steps = steps or st["default_steps"]
    sub = "Scripts/python.exe" if is_win(plat) else "bin/python"
    venv = next((p for p in (Path(img_dir) / v / sub for v in (".venv", "venv")) if p.is_file()), None)
    return {"steps": steps, "ready": st["ready"][steps], "dir": st["dir"], "venv": venv}


def plan_existing_h3image(img_dir: Path, steps: int = None, env: dict = None, plat: str = None,
                          extra_env: dict = None) -> Optional[Step]:
    """既に入れてあるエンジン(h3image)の本体のキャッシュとテキストエンコーダを確かめ、無ければ作るか聞く(既定は「はい」)。作るなら手順を返す。
    venv が無い・端末でない・「いいえ」なら、作るコマンドを出して None。extra_env は prepare_models.py に渡す環境変数
    (動画のエンジンのテキストエンコーダを使うときの H3IMG_TE_DIR。env にも重ねて確かめる)。"""
    extra_env = extra_env or {}
    env = {**(os.environ if env is None else env), **extra_env}
    st = h3image_cache_status(img_dir, steps, env, plat)
    te_ok = h3imgcache.te_ready(img_dir, env)
    if st["ready"] and te_ok:
        say(f"  本体のキャッシュ(ステップ数 {st['steps']}): ✓  テキストエンコーダ: ✓")
        return None
    if not te_ok:
        # 「既存を使う」と答えたが、モデルの準備がされていないエンジン(2026-11-26、Windows の実機。生成で text_encoder キャッシュが無いと失敗)
        say(f"  MiniMax-H3-Image のテキストエンコーダ(約 17GB。作るときに約 57GB を取得)がありません(場所: {h3imgcache.te_dir(img_dir, env)})。"
            "このままでは画像を生成できません")
    if not st["ready"]:
        say(f"  MiniMax-H3-Image の本体のキャッシュ(ステップ数 {st['steps']}、約 11GB)がありません(場所: {st['dir']})。"
            "初回の生成で 62GB をダウンロードして作るため 1 時間以上かかります")
    command = h3imgcache.prepare_command(img_dir, st["steps"], plat, {**env, **studio_gpu.pin_env(env)})
    if st["venv"] is None:
        say("  エンジンの venv がありません。環境を作ってから、次で作れます:")
        say("    " + command)
        return None
    say("  いま作ると、ここで 1 時間ほど(テキストエンコーダも作るなら、さらに約 57GB の取得)かかります"
        "(GPU を使います。取得した bf16 のシャードは 1 つずつ消すので、ディスクの空きは約 40GB で足ります)")
    if not ask_yes("  いま作りますか?"):
        say("  作らずに進みます。後で作るなら(スタジオを止めてから):")
        say("    " + command)
        return None
    script = "scripts\\prepare_models.py" if is_win(plat) else "scripts/prepare_models.py"
    step_env = {**({"HF_HUB_DISABLE_SYMLINKS": "1"} if is_win(plat) else {}), **extra_env}
    return Step(f"h3image: モデルの準備と本体のキャッシュ(scripts/prepare_models.py --build-cache {st['steps']})",
                [str(st["venv"]), script, "--build-cache", str(st["steps"])], env=step_env)


# ---- Windows: デスクトップの起動アイコン ----
# アイコンは run.bat --open を呼ぶ: 黒い画面(管理役)が開き、準備ができるとブラウザが開く。既に動いていればブラウザを開くだけ。
# 作るのは PowerShell の WScript.Shell(Windows に標準)。パスは環境変数で渡す(日本語や空白を含むパスでも引用符を考えずに済む)。
# デスクトップの場所は Base64 で受け取る: 出力が ASCII だけになり、コードページにも BOM にも左右されない。
# ([Console]::OutputEncoding を変えるとこの黒い画面全体のコードページが 65001 になり、Windows 10 では日本語が読めなくなる)
# うまくいかないときも黙って飛ばさず、理由と代わりの起動方法を出す(2026-11-28: 何も出ずに終わったという報告)。

SHORTCUT_NAME = "YUZU Creator Studio.lnk"
PS_DESKTOP = "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([Environment]::GetFolderPath('Desktop')))"
PS_SHORTCUT = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:YCS_LNK); $s.TargetPath = $env:YCS_TARGET; "
               "$s.Arguments = '--open'; $s.WorkingDirectory = $env:YCS_DIR; $s.IconLocation = $env:YCS_ICON + ',0'; "
               "$s.Description = 'YUZU Creator Studio'; $s.Save()")
SHORTCUT_FALLBACK = "  .\\run.bat --open で同じように起動できます。後でアイコンだけ作るなら .\\setup.bat --shortcut"


def powershell_exe() -> str:
    """Windows PowerShell の場所(PATH に無くても標準の場所を使う)。"""
    std = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(std) if std.exists() else "powershell"


def _ps_text(data) -> str:
    """PowerShell の出力を文字に(エラーは元のコードページで出るので UTF-8 で読めなければ oem / mbcs)。"""
    if not isinstance(data, bytes):
        return str(data or "")
    for enc in ("utf-8", "oem", "mbcs"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _ps_error(out) -> str:
    """PowerShell のエラーの要点(最初の意味のある 1 行、長ければ切る)。"""
    for line in _ps_text(getattr(out, "stderr", b"")).splitlines():
        line = line.strip()
        if line and not line.startswith("#< CLIXML"):
            return line[:200]
    return f"終了コード {out.returncode}"


def _run_ps(command: str, run: Callable, env: dict = None):
    """PowerShell を 1 回走らせる。入力はつながない(この画面の入力を PowerShell に触らせない)。"""
    return run([powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
               env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)


def desktop_dir(run: Callable = subprocess.run) -> tuple:
    """(デスクトップの場所 or None, 分からなかった理由)。OneDrive に移したものも、Windows が返すとおりに。"""
    try:
        out = _run_ps(PS_DESKTOP, run)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"PowerShell を起動できません: {e}"
    if out.returncode != 0:
        return None, f"PowerShell のエラー: {_ps_error(out)}"
    try:
        text = base64.b64decode(_ps_text(out.stdout).strip(), validate=True).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError):
        return None, "PowerShell の出力を読めません"
    if not text:
        return None, "Windows がデスクトップの場所を返しませんでした"
    return Path(text), ""


def make_shortcut(lnk: Path, root: Path, run: Callable = subprocess.run) -> str:
    """アイコンを作る。できたら ""、できなければ理由。"""
    env = {**os.environ, "YCS_LNK": str(lnk), "YCS_TARGET": str(root / "run.bat"), "YCS_DIR": str(root),
           "YCS_ICON": str(root / "web" / "favicon.ico")}
    try:
        out = _run_ps(PS_SHORTCUT, run, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return f"PowerShell を起動できません: {e}"
    if out.returncode != 0:
        return f"PowerShell のエラー: {_ps_error(out)}"
    return "" if lnk.exists() else "PowerShell は終わりましたが、アイコンのファイルができていません"


def offer_shortcut(root: Path, plat: str = None, run: Callable = subprocess.run) -> Optional[Path]:
    """Windows で、デスクトップに起動アイコンが無ければ作るか聞く(既定は「はい」。端末でなければ作らない)。作った・あったら場所。"""
    if not is_win(plat):
        return None
    desk, why = desktop_dir(run)
    if desk is None:
        say(f"\nデスクトップの起動アイコンを作れませんでした: デスクトップの場所が分かりません({why})")
        say(SHORTCUT_FALLBACK)
        return None
    lnk = desk / SHORTCUT_NAME
    if lnk.exists():
        say(f"\nデスクトップの起動アイコン: {lnk}(作成済み)")
        return lnk
    if not ask_yes("\nデスクトップに起動アイコン(YUZU Creator Studio)を作りますか?"):
        say("  作らずに終わります。後で作るなら .\\setup.bat --shortcut")
        return None
    why = make_shortcut(lnk, Path(root), run)
    if not why:
        say(f"  作りました: {lnk}")
        say("  ダブルクリックでスタジオが起動し、準備ができるとブラウザが開きます(起動中ならブラウザを開くだけ)。"
            "止めるときは、開いた黒い画面を閉じるか Ctrl+C")
        return lnk
    say(f"  作れませんでした({why})")
    say(SHORTCUT_FALLBACK)
    return None


# ---- 外付け SSD に重みを置く(--storage / --refresh-storage。docs/STORAGE.md。倉庫の並びと判定は studio/storage.py) ----
# 倉庫(外付け)にはダウンロードとキャッシュ作りを置き、生成のたびに読む重みだけを管理役が内蔵の作業場へ写す。setup は倉庫を決めて確かめ、
# この実行で入れるエンジンの placement を external にし、準備の手順を倉庫に向けた環境変数で走らせる。すでに内蔵にある重みは動かさない。

STORAGE_ENGINES = ("h3", "h3image", "ace")      # 倉庫に置けるエンジン(AivisSpeech・道具・venv は内蔵のまま)
SPEED_TEST_BYTES = 1024 ** 3
SPEED_CHUNK = 8 * 1024 ** 2
SPEED_FILE = ".yuzu-speedtest.part"
WARN_FS = ("exfat", "vfat", "fat", "fat32", "msdos")


def storage_need_gb(targets, ref: bool = True, ace_xl: bool = False) -> int:
    """倉庫に入れるものの合計の目安(GB)。"""
    table = {"h3": storage.APPROX_GB["h3"] if ref else storage.APPROX_GB_H3_NO_REF, "h3image": storage.APPROX_GB["h3image"],
             "ace": storage.APPROX_GB_ACE_XL if ace_xl else storage.APPROX_GB["ace"], "llm": storage.APPROX_GB["llm"]}
    return sum(table.get(t, 0) for t in targets)


def _proc_mounts_fs(path: Path, mounts: str = "/proc/mounts") -> Optional[str]:
    try:
        with open(mounts, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    real, best = os.path.realpath(path), ("", None)
    for ln in lines:
        parts = ln.split()
        if len(parts) < 3:
            continue
        mnt = parts[1].replace("\\040", " ")
        if (real == mnt or real.startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best[0]):
            best = (mnt, parts[2].lower())
    return best[1]


def _win_fs_type(path: Path) -> Optional[str]:
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        buf = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None, None, buf, len(buf))
        return buf.value.lower() if ok and buf.value else None
    except Exception:  # noqa: BLE001  分からなければ知らせないだけ
        return None


def fs_type(path: Path, plat: str = None, run: Callable = subprocess.run) -> Optional[str]:
    """フォルダのあるドライブのファイルシステム(小文字。分からなければ None)。Linux は findmnt(無ければ /proc/mounts)、
    Windows は GetVolumeInformationW。ほかの OS は確かめない。"""
    if is_win(plat):
        return _win_fs_type(Path(path))
    if (plat or sys.platform).startswith("linux"):
        try:
            out = run(["findmnt", "-no", "FSTYPE", "--target", str(path)], capture_output=True, text=True, timeout=10)
            if out.returncode == 0 and (out.stdout or "").strip():
                return out.stdout.strip().splitlines()[0].strip().lower()
        except (OSError, subprocess.SubprocessError):
            pass
        return _proc_mounts_fs(Path(path))
    return None


def _write_speed(path: Path, buf, n: int) -> float:
    """n 回 buf を書いて fsync するまでの速さ(MB/s)。Linux は O_DIRECT(OS のキャッシュを通さない)を先に試す。"""
    direct = getattr(os, "O_DIRECT", 0)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    for extra in ((direct, 0) if direct else (0,)):
        try:
            fd = os.open(path, flags | extra, 0o644)
        except OSError:
            continue
        try:
            t0 = time.monotonic()
            for _ in range(n):
                os.write(fd, buf)
            os.fsync(fd)
            dt = time.monotonic() - t0
        except OSError:
            if extra:            # O_DIRECT を受けないファイルシステム: 普通に書き直す
                continue
            raise
        finally:
            os.close(fd)
        return n * len(buf) / max(dt, 1e-6) / 1e6
    raise OSError(f"{path} を開けません")


def _win_read_unbuffered(path: Path, chunk: int) -> Optional[float]:
    """Windows: キャッシュを通さずに読む(FILE_FLAG_NO_BUFFERING)。だめなら None(呼ぶ側が普通に読む)。"""
    try:
        import ctypes
        import mmap
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = wintypes.HANDLE
        h = k32.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x20000000, None)     # GENERIC_READ, 共有読み, OPEN_EXISTING, NO_BUFFERING
        if not h or h == wintypes.HANDLE(-1).value:
            return None
        mm = mmap.mmap(-1, chunk)            # ページ境界にそろう(NO_BUFFERING の条件)
        cbuf = (ctypes.c_char * chunk).from_buffer(mm)
        got, total, t0 = wintypes.DWORD(), 0, time.monotonic()
        try:
            while k32.ReadFile(h, cbuf, chunk, ctypes.byref(got), None) and got.value:
                total += got.value
        finally:
            k32.CloseHandle(h)
            del cbuf
            mm.close()
        return total / max(time.monotonic() - t0, 1e-6) / 1e6 if total else None
    except Exception:  # noqa: BLE001
        return None


def _read_speed(path: Path, buf, plat: str = None) -> float:
    """読み込みの速さ(MB/s)。Linux は O_DIRECT、だめなら OS にキャッシュを捨てさせて(posix_fadvise)から読む。Windows は NO_BUFFERING。"""
    if is_win(plat):
        mbps = _win_read_unbuffered(path, len(buf))
        if mbps is not None:
            return mbps
    direct = getattr(os, "O_DIRECT", 0)
    for extra in ((direct, 0) if direct else (0,)):
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | extra)
        except OSError:
            continue
        try:
            if not extra and hasattr(os, "posix_fadvise"):
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            total, t0 = 0, time.monotonic()
            while True:
                got = os.readv(fd, [buf]) if hasattr(os, "readv") else len(os.read(fd, len(buf)))
                if not got:
                    break
                total += got
            dt = time.monotonic() - t0
        except OSError:
            if extra:
                continue
            raise
        finally:
            os.close(fd)
        return total / max(dt, 1e-6) / 1e6
    raise OSError(f"{path} を開けません")


def speed_test(folder: Path, size: int = SPEED_TEST_BYTES, plat: str = None) -> tuple:
    """size(既定 1GB)を書いて読む。(書き込み MB/s, 読み込み MB/s)。中身は乱数(圧縮する SSD でも実際の速さになるように)。"""
    import mmap
    path = Path(folder) / SPEED_FILE
    buf = mmap.mmap(-1, SPEED_CHUNK)       # ページ境界にそろった領域(O_DIRECT の条件)
    buf.write(os.urandom(SPEED_CHUNK))
    try:
        n = max(1, size // SPEED_CHUNK)
        return _write_speed(path, buf, n), _read_speed(path, buf, plat)
    finally:
        buf.close()
        try:
            path.unlink()
        except OSError:
            pass


def check_storage(folder, targets, ref: bool = True, ace_xl: bool = False, plat: str = None,
                  speed: Callable = None, fstype: Callable = None) -> Optional[Path]:
    """--storage <フォルダ> の確かめ: 書き込めるか・フォーマット(exFAT は警告)・空き(入れるものの合計と比べる)・速さ(1GB を書いて読む。
    読み込みが 300MB/s 未満なら警告)。続けられれば、そのフォルダ(絶対パス)。書き込めない・空きが足りず続けないなら None。
    speed / fstype は速さ・フォーマットを調べる関数(既定は speed_test / fs_type。テストで差し替える)。"""
    speed, fstype = speed or speed_test, fstype or fs_type
    d = Path(os.path.abspath(Path(folder).expanduser()))
    say("\n== 外付けの倉庫(モデルの重みの置き場所) ==")
    say(f"  場所: {d}")
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".yuzu-write-test.part"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as e:
        say(f"失敗しました: {d} に書き込めません({e})。外付けの SSD がつながっているか、書き込みの権限を確かめてください")
        return None
    fs = fstype(d, plat)
    say(f"  フォーマット: {fs or '不明'}")
    if fs in WARN_FS:
        say("  ※ exFAT(FAT)は、大きなファイルの多い使い方で遅くなりやすく、取り外しのときに壊れやすい形式です。"
            "NTFS(Windows)か ext4(Linux)でフォーマットし直すのをすすめます(このまま続けることもできます)")
    need = storage_need_gb(targets, ref, ace_xl)
    free_gb = shutil.disk_usage(d).free / 1e9
    say(f"  空き: {free_gb:.0f}GB(この実行で入れるもの: {', '.join(targets) or 'なし'}。約 {need}GB)")
    if targets and free_gb < need:
        say(f"  ※ 空きが足りないかもしれません(約 {need}GB 要ります)")
        if not ask_yes("  それでも続けますか?", default=False):
            return None
    say("  速さを測っています(1GB を書いて読みます)")
    try:
        write_mbps, read_mbps = speed(d)
    except OSError as e:
        say(f"  ※ 速さを測れませんでした({e})")
    else:
        say(f"  書き込み {write_mbps:.0f}MB/s / 読み込み {read_mbps:.0f}MB/s")
        if read_mbps < storage.SLOW_MBPS:
            say(f"  ※ 読み込みが {storage.SLOW_MBPS}MB/s 未満です。生成のたびに読む重みを内蔵へ写すのに時間がかかります"
                "(USB 3.2 Gen2(10Gbps)以上のポートとケースをすすめます)")
    return d


def local_weights_present(name: str, cfg: Settings, plat: str = None) -> bool:
    """いまの置き場所(内蔵)に、そのエンジンの重みがあるか(まとめの表の「モデル: あり」と同じ見方)。倉庫に置いたものは False。"""
    if storage.is_external(name, cfg):
        return False
    if name == "llm":
        from studio import llm
        return (llm.tools_dir_of(cfg) / llm.MODEL_FILE).is_file()
    d = cfg.component_dir(name)
    return bool(d.is_dir() and component_status(name, d, plat, env=h3imgcache.engine_env(cfg), cfg=cfg)[1])


def storage_targets(selected: list, want_llm: bool, explicit: bool, cfg: Settings, plat: str = None) -> tuple:
    """(倉庫に置くもの, 内蔵のままにするもの)。--only で名前を書いたものは、内蔵に重みがあっても倉庫に入れ直す。書いていなければ、
    すでに内蔵に重みのあるエンジンは動かさない(倉庫に移すには --only <エンジン> --storage <フォルダ> で入れ直す)。"""
    names = [n for n in selected if n in STORAGE_ENGINES] + (["llm"] if want_llm else [])
    keep = [] if explicit else [n for n in names if local_weights_present(n, cfg, plat)]
    return [n for n in names if n not in keep], keep


def _placement_toml(local_toml: Path, names, value: str) -> bool:
    ok = True
    for n in names:
        ok = write_local_value(local_toml, "[storage.placement]", n, toml_string(value)) and ok
    if not ok:
        say("  studio.local.toml の [storage] に placement = {...} があるので、placement を書けませんでした。"
            f"そこに {', '.join(f'{n} = {value!r}' for n in names)} を書いてください")
    return ok


def _set_placement(cfg: Settings, names, value: str) -> None:
    """このプロセスの設定にも置き場所を入れる(この後の準備の手順の環境変数・同梱 LLM の取得先が、新しい置き場所を見る)。"""
    st = dict(cfg.storage)
    st["placement"] = {**dict(st.get("placement") or {}), **{n: value for n in names}}
    cfg.storage = st


def apply_external_storage(cfg: Settings, local_toml: Path, folder: Path, targets: list) -> bool:
    """倉庫に目印を置き、studio.local.toml に [storage] external_dir と、この実行で入れるものの placement = "external" を書く
    (このプロセスの設定にも入れる)。"""
    storage.write_marker(folder)
    if not write_local_value(local_toml, "[storage]", "external_dir", toml_string(folder)):
        say("失敗しました: studio.local.toml に [storage] を書けませんでした")
        return False
    cfg.storage = {**dict(cfg.storage), "external_dir": str(folder)}
    _set_placement(cfg, targets, "external")
    _placement_toml(local_toml, targets, "external")
    for n in targets:
        say(f"  {storage.LABELS.get(n, n)}: 倉庫に入れます")
    return True


def storage_step_env(name: str, cfg: Settings) -> dict:
    """倉庫に置いたエンジンの準備の手順に渡す環境変数(HF_HUB_CACHE・H3_*_PREQUANT_DIR・H3IMG_*・ACESTEP_CHECKPOINTS_DIR。
    キャッシュは作業場ではなく倉庫に作る)。studio.local.toml の [components.<名前>.env] に書いた変数は、そちらを使う。"""
    explicit = storage.explicit_env(name, cfg)
    return {k: v for k, v in storage.engine_env(name, cfg, streaming=False).items() if k not in explicit}


def refresh_storage(cfg: Settings, report_s: float = 5.0) -> int:
    """倉庫の重みを書き直す(ファイルごとに一時的な名前へ写して置き換える。更新時刻はそのまま)。電源を入れずに長く置いた SSD の
    古いデータの読み出しが遅くなるのを戻す。終了コード。"""
    root = storage.external_root(cfg)
    if root is None:
        say("倉庫が決まっていません(setup --storage <フォルダ> で決めてください)")
        return 1
    if storage.read_marker(root) is None:
        say(f"外付けの SSD({root})がつながっていません(目印 {storage.MARKER} が読めません)")
        return 1
    files = []
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            f = Path(dirpath) / n
            if n == storage.MARKER or n.endswith(".part") or storage.is_link(f) or not f.is_file():
                continue
            files.append(f)
    total = sum(f.stat().st_size for f in files)
    say(f"== 倉庫の書き直し: {root} ==")
    say(f"  {len(files)} 個のファイル、{total / 2**30:.1f}GB を書き直します(古いデータの読み出しの遅さを戻します)。"
        "スタジオとエンジンを止めてから実行してください")
    done, t0, last, skipped = 0, time.monotonic(), time.monotonic(), []
    for f in files:
        size = f.stat().st_size
        if shutil.disk_usage(f.parent).free < size + 2**30:
            skipped.append(f)
            say(f"  空きが足りないので飛ばします: {f}")
            continue
        tmp = f.with_name(f".{f.name}.refresh.part")
        try:
            with open(f, "rb") as fi, open(tmp, "wb") as fo:
                while True:
                    buf = fi.read(storage.CHUNK)
                    if not buf:
                        break
                    fo.write(buf)
                    done += len(buf)
                    now = time.monotonic()
                    if now - last >= report_s:
                        last = now
                        mbps = done / max(now - t0, 1e-6) / 1e6
                        say(f"  ... {done / 2**30:.1f}/{total / 2**30:.1f}GB({mbps:.0f}MB/s、残り 約 {(total - done) / 1e6 / max(mbps, 1e-6) / 60:.0f} 分)")
                fo.flush()
                os.fsync(fo.fileno())
            shutil.copystat(f, tmp)        # 更新時刻はそのまま(作業場の写しを、倉庫が新しくなったと見て写し直さないように)
            os.replace(tmp, f)
        except OSError as e:
            skipped.append(f)
            say(f"  書き直せませんでした(使用中かもしれません): {f}({e})")
            try:
                tmp.unlink()
            except OSError:
                pass
    dt = time.monotonic() - t0
    say(f"  終わりました: {done / 2**30:.1f}GB、{dt:.0f} 秒({done / max(dt, 1e-6) / 1e6:.0f}MB/s)"
        + (f"。{len(skipped)} 個は書き直せませんでした" if skipped else ""))
    return 1 if skipped else 0


# ---- 状態の確認(まとめの表) ----

def component_status(name: str, d: Path, plat: str = None, env: dict = None, cfg: Settings = None) -> tuple:
    """(環境あり, モデルあり or None=不要)。env はエンジンの環境変数(h3image のテキストエンコーダの場所 H3IMG_TE_DIR を見る。
    動画のエンジンのものを使う設定では models/te が無いので、そこだけ見ると「モデル: 未」と出て再実行を促してしまう)。
    cfg を渡せば、外付けの倉庫に置いたエンジン(studio/storage.py)は倉庫の中を見る。"""
    def exists(*parts):
        return Path(d, *parts).exists()
    sub = "Scripts/python.exe" if is_win(plat) else "bin/python"
    ext = storage.external_root(cfg) if cfg is not None and storage.is_external(name, cfg) else None
    if name == "h3":
        models = (ext / storage.H3_PREQUANT / storage.H3_BASE).exists() if ext else exists("models", "prequant", "transformer_int8")
        if not models:          # 標準の構成の 4bit(最高画質の int8 を入れない人)も「モデルあり」
            models = h3cache.w4a8_ready(d, h3cache.engine_env(cfg) if cfg is not None else None)
        return exists("venv", sub) or exists(".venv", sub), models
    if name == "h3image":
        return exists(".venv", sub) or exists("venv", sub), h3imgcache.te_ready(d, env or {})
    if name == "ace":
        script = "run_api_server_fast.bat" if is_win(plat) else "run_api_server_fast.sh"
        models = (ext / storage.ACE_CHECKPOINTS / "acestep-v15-turbo").exists() if ext else exists("checkpoints", "acestep-v15-turbo")
        return exists(".venv", sub) and exists(script), models
    return find_aivis_exe(d, plat) is not None, None


# ---- AivisSpeech 配布版 ----

def aivis_url(plat: str = None) -> str:
    return AIVIS_BASE + f"AivisSpeech-Engine-{'Windows' if is_win(plat) else 'Linux'}-x64-{AIVIS_VERSION}.7z.001"


def _rename_retry(src: Path, dst: Path, tries: int = 10, wait: float = 0.5) -> None:
    """rename を PermissionError のときだけ再試行する(Windows では Defender やインデクサが展開直後のファイルを掴む)。"""
    for i in range(tries):
        try:
            src.rename(dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def _lift(sub: Path, dest: Path) -> None:
    """sub の中身を dest へ持ち上げて sub を消す(sub と同名の中身があっても衝突しないよう、一度どかす)。"""
    tmp = dest / f".lift-{os.getpid()}"
    _rename_retry(sub, tmp)
    for item in list(tmp.iterdir()):
        _rename_retry(item, dest / item.name)
    tmp.rmdir()


def normalize_aivis_layout(d: Path, plat: str = None) -> Optional[Path]:
    """展開した配布版の実行ファイルが <d>/run[.exe] か <d>/<Windows|Linux>-x64/run[.exe] に来るよう、1 段の入れ物を剥がす。"""
    exe = find_aivis_exe(d, plat)
    while exe is None:
        entries = list(d.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            _lift(entries[0], d)
            exe = find_aivis_exe(d, plat)
            continue
        break
    if exe is None:       # 入れ物が 1 つでないとき: run を探して、それと同じフォルダの中身を d へ持ち上げる
        found = next((p for p in sorted(d.rglob(aivis_exe_name(plat)), key=lambda p: len(p.parts)) if p.is_file()), None)
        if found is not None and found.parent != d:
            for item in list(found.parent.iterdir()):
                if not (d / item.name).exists():
                    _rename_retry(item, d / item.name)
            exe = find_aivis_exe(d, plat)
    if exe is not None and not is_win(plat):
        exe.chmod(exe.stat().st_mode | 0o111)
    return exe


def extract_7z(archive: Path, dest: Path) -> None:
    """.7z(.001 で終わる単一ボリュームでも、.002 以降がある分割でも)を dest へ展開する。"""
    import py7zr
    dest.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lstrip(".").isdigit() and archive.with_suffix(".002").exists():
        import multivolumefile
        with multivolumefile.open(archive.with_suffix(""), "rb") as mv, py7zr.SevenZipFile(mv) as z:
            z.extractall(dest)
    else:
        with py7zr.SevenZipFile(archive, "r") as z:
            z.extractall(dest)


def download(url: str, dest: Path) -> None:
    """url を dest へ(メモリに載せず、進み具合を表示しながら)取得する。"""
    import httpx
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    last = time.monotonic()
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60.0, read=300.0)) as r:
        r.raise_for_status()
        total, got = int(r.headers.get("content-length", 0)), 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if time.monotonic() - last > 5:
                    last = time.monotonic()
                    say(f"  ... {got / 2**20:.0f}MB" + (f" / {total / 2**20:.0f}MB" if total else ""))
    tmp.replace(dest)


def install_aivis(target: Path, plat: str = None, fetch: Callable = download, extract: Callable = extract_7z) -> Path:
    """配布版をダウンロード・展開して target に置く。実行ファイルのパスを返す。"""
    import platform
    if platform.machine().lower() not in ("x86_64", "amd64"):
        raise RuntimeError("AivisSpeech の配布版は x64 の Windows / Linux だけです")
    work = target.parent / "_download"
    tmp = target.parent / (target.name + ".tmp")
    for p in (work, tmp):
        shutil.rmtree(p, ignore_errors=True)
    archive = work / aivis_url(plat).rsplit("/", 1)[1]
    try:
        say(f"AivisSpeech Engine {AIVIS_VERSION} を取得しています(約 {'220' if is_win(plat) else '340'}MB)")
        fetch(aivis_url(plat), archive)
        say("展開しています")
        extract(archive, tmp)
        if normalize_aivis_layout(tmp, plat) is None:
            raise RuntimeError(f"展開しても {aivis_exe_name(plat)} が見つかりません(配布物の構成が変わったかもしれません)")
        if target.is_dir():
            target.rmdir()                  # 空のフォルダだけ(decide_source が空でないものは弾いている)
        _rename_retry(tmp, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(tmp, ignore_errors=True)
    exe = find_aivis_exe(target, plat)
    assert exe is not None
    return exe


# ---- 実行(副作用のある部分) ----

def ensure_uv_on_path() -> bool:
    """uv が PATH に無ければ、インストーラの置き場所(~/.local/bin など)を足してみる。"""
    if shutil.which("uv"):
        return True
    for d in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin",
              Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"):
        if (d / ("uv.exe" if is_win() else "uv")).is_file():
            os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
            return True
    return False


def resolve_argv(argv: list, cwd: Path) -> list:
    """相対パスで書いた実行ファイル(venv/bin/python など)を、cwd 基準の絶対パスにする(Windows は親の cwd で探すため)。"""
    first = argv[0]
    if (os.sep in first or "/" in first) and not os.path.isabs(first):
        return [str(cwd / first)] + argv[1:]
    return argv


def fail(step_label: str, argv: list, cwd: Path, rc: Optional[int] = None, env: dict = None) -> int:
    """env はこの手順に足した環境変数。やり直しのコマンドには、置き場所と使う GPU の分だけを付ける(API キーなどを記録に残さない)。"""
    say()
    say(f"失敗しました: {step_label}" + (f"(終了コード {rc})" if rc is not None else ""))
    say("上の出力に原因が出ています。直したら、setup をもう一度実行してください(済んでいる所は飛ばして続きから進みます)。")
    say("この手順だけをやり直すなら:")
    say(f"  cd {cwd}")
    say(f"  {h3imgcache.command_env(env)}{format_command(argv)}")
    if _log_path is not None:
        say(f"setup の経過の記録: {_log_path}")
    return 1


def run_step(step: Step, comp_dir: Path) -> bool:
    cwd = (comp_dir / step.cwd).resolve()
    argv = resolve_argv(step.argv, cwd)
    say(f"\n>>> {step.label}\n    ({cwd} で {format_command(step.argv)})")
    env = {**os.environ, "PYTHONUNBUFFERED": "1", **step.env}
    # GPU が 2 枚以上なら、エンジンの起動(studio/procman.py)と同じ 1 枚に寄せる。寄せないと、MiniMax-H3-Image の準備がテキストエンコーダ
    # (約 17GB)を 2 枚目の GPU に丸ごと置き、16GB の 2 枚目では OOM で setup が終わらなかった(Issue #4)
    pin = studio_gpu.pin_env(env)
    env.update(pin)
    t0 = time.time()
    try:
        rc = subprocess.call(argv, cwd=cwd, env=env)
    except OSError as e:
        say(f"実行できませんでした: {e}")
        rc = 127
    log_line(f"    (終了コード {rc}、{time.time() - t0:.0f} 秒)")
    if rc != 0:
        fail(step.label, step.argv, cwd, rc, {**step.env, **pin})
        return False
    return True


def git_clone(url: str, dest: Path) -> bool:
    existed = dest.exists()
    dest.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.call(["git", "clone", url, str(dest)])
    if rc != 0:
        if not existed:
            shutil.rmtree(dest, ignore_errors=True)         # 中途半端な clone を残さない(再実行で取り直せるように)
        fail(f"git clone {url}", ["git", "clone", url, str(dest)], dest.parent, rc)
        return False
    return True


def gpu_info() -> Optional[tuple]:
    """管理する GPU([gpu] devices の番号、CUDA_VISIBLE_DEVICES の先頭、無ければ 0 番)の (名前, 総 VRAM の MiB)。
    その番号が読めなければ、読める最初の GPU。"""
    exe = studio_gpu.find_nvidia_smi()
    if exe is None:
        return None
    for select in (["-i", str(studio_gpu._gpu_index())], []):
        try:
            out = subprocess.run([exe, *select, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        info = parse_gpu_query(out.stdout) if out.returncode == 0 else None
        if info is not None:
            return info
    return None


def check_prerequisites(selected: list, models: bool, free_path: Path, ref: bool = True, external: bool = False,
                        h3_4bit_only: bool = False, h3_best: bool = False, h3_light: bool = False, h3_add: Optional[int] = None) -> bool:
    """事前確認を表示する。続行できなければ False。"""
    say("== 事前確認 ==")
    ok = True
    for tool, hint in missing_tools():
        say(f"  {tool} が見つかりません → {hint}" + ("(入れたら PowerShell を開き直してください)" if is_win() else ""))
        ok = False
    if "h3" in selected and is_win() and not _py312_on_windows():
        say("  Python 3.12 が見つかりません → winget install --id Python.Python.3.12 -e --source winget(入れたら PowerShell を開き直す)")
        ok = False
    gpu = gpu_info()
    if gpu is None:
        say("  NVIDIA ドライバ(nvidia-smi)が見つかりません。GPU が使えないと生成は動きません(環境だけ作るなら続けられます)")
    else:
        say(f"  GPU: {gpu[0]}  VRAM {gpu[1] / 1024:.1f}GB")
    import psutil
    ram = psutil.virtual_memory().total / 2**30
    say(f"  CPU メモリ: {ram:.0f}GB")
    free_path.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(free_path).free / 2**30
    say(f"  ディスクの空き({free_path}): {free:.0f}GB")
    # 重みを倉庫(外付け)に入れるときは、内蔵の空きをモデルの大きさと比べない(倉庫の空きは check_storage が見る)
    for w in resource_warnings(ram, gpu[1] if gpu else None) + [x for x in [disk_warning(free, models and not external, ref, h3_4bit_only, h3_best, h3_light, h3_add)] if x]:
        say(f"  ※ {w}")
    return ok


def _py312_on_windows() -> bool:
    for cmd in (["py", "-3.12", "--version"], ["python", "--version"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and "3.12" in (out.stdout + out.stderr):
            return True
    return False


def parse_only(only: str, enabled: list, no_mv: bool = False) -> tuple:
    """--only の値 → (対象のエンジン, MV の音声処理の道具も対象か, 使えない名前)。空なら全部のエンジンと道具(--no-mv なら道具は除く)。
    --only があるときは書いた分だけ(--no-mv は見ない)。mvtools はエンジンではなく道具を指す(--only mvtools だけならエンジンは何も触らない)。"""
    if not only.strip():
        return list(enabled), not no_mv, []
    want = [x.strip() for x in only.split(",") if x.strip()]
    bad = [x for x in want if x != MV_NAME and x not in enabled]
    return [n for n in ORDER if n in want and n in enabled], MV_NAME in want, bad


def split_llm(only: str) -> tuple:
    """--only の値 → (同梱 LLM も対象か, 残りの --only)。llm はエンジンではないので取り分ける(--only llm --storage local は画面の「ローカルに入れ直す」)。"""
    want = [x.strip() for x in (only or "").split(",") if x.strip()]
    return "llm" in want, ",".join(x for x in want if x != "llm")


def split_upscale(only: str) -> tuple:
    """--only の値 → (拡大の道具の方式の並び, 残りの --only)。拡大の道具はエンジンでも MV の道具でもないので、parse_only の前に取り分ける。"""
    want = [x.strip() for x in (only or "").split(",") if x.strip()]
    return [UPSCALE_TARGETS[x] for x in want if x in UPSCALE_TARGETS], ",".join(x for x in want if x not in UPSCALE_TARGETS)


def mv_notice(plat: str = None) -> str:
    """導入の前に出す目安。ダウンロードは wheel の大きさの合計(実測): Linux で約 410MB(torch の CPU 版 約 190MB)、
    Windows で約 315MB(同 約 115MB)。どちらも Demucs の重み(約 80MB)を含む。ディスクは Linux の venv が約 1.2GB + 重み。"""
    total, torch_mb, rest = (315, 115, 120) if is_win(plat) else (410, 190, 140)
    return (f"約 {total}MB のダウンロード(torch の CPU 版 約 {torch_mb}MB、scipy・numba ほか 約 {rest}MB、Demucs の重み 約 80MB)で、"
            "ディスクには最大で約 1.3GB 使います。回線次第で数分かかります")


def mv_steps(venv: Path, py: Path, have_venv: bool = False) -> list:
    """MV の音声処理の道具を入れるコマンド(uv)。venv / py は絶対パス。
    torch / torchaudio を CPU 用のインデックスから先に入れておくと、あとの Demucs は(PyPI の CUDA 版ではなく)それを使う。"""
    steps = []
    if not have_venv:
        steps.append(Step("mvtools: 仮想環境の作成(uv venv)", ["uv", "venv", "--python", "3.12", str(venv)]))
    steps.append(Step("mvtools: torch / torchaudio(CPU 版)の導入",
                      ["uv", "pip", "install", "--python", str(py), "--index-url", MV_TORCH_INDEX] + MV_TORCH))
    steps.append(Step("mvtools: Demucs / soundfile / librosa の導入", ["uv", "pip", "install", "--python", str(py)] + MV_PACKAGES))
    return steps


def mv_warmup_step(py: Path) -> Step:
    """htdemucs の重み(約 80MB)を先に取得する。取得済みなら数秒で終わる。"""
    return Step("mvtools: Demucs の重み(htdemucs)の取得", [str(py), "-c", MV_WARMUP])


def mv_ready(py: Path, run: Callable = subprocess.run) -> bool:
    """その Python が torch / soundfile / librosa / demucs を import できるか。"""
    if not Path(py).is_file():
        return False
    try:
        r = run([str(py), "-c", MV_IMPORTS], capture_output=True, timeout=300)    # 初回の import は遅いことがある(Windows の Defender など)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def show_mv_import_error(py: Path) -> None:
    """import できない原因(トレースバック)を、そのまま表示する。"""
    try:
        subprocess.call([str(py), "-c", MV_IMPORTS])
    except OSError as e:
        say(f"  実行できませんでした: {e}")


def setup_mv(cfg: Settings, models: bool = True) -> bool:
    """MV の音声処理の道具を components/mvtools/.venv に用意する。Demucs と librosa を import できる venv があれば、導入は飛ばす
    (重みの取得だけは毎回流す。取得済みなら数秒で終わり、前回の失敗からの再開にもなる)。
    [mv] tools_python に自分の Python を書いてあるときは、そこを使い、何も入れない。"""
    from studio import mv_audio
    say(f"\n>>> {MV_LABEL}")
    ffmpeg_hint = dict(missing_tools()).get("ffmpeg")
    if ffmpeg_hint:
        say(f"  ※ ffmpeg が PATH にありません。MV の音声の変換と切り出しに要ります → {ffmpeg_hint}")
    if mv_audio.configured_python(cfg):
        try:
            py = mv_audio.tools_python(cfg)
        except mv_audio.MvToolsMissing as e:
            say(f"失敗しました: {e.message}")
            return False
        if not mv_ready(py):
            say(f"失敗しました: [mv] tools_python の Python({py})に Demucs / librosa などが入っていません。"
                "入れるか、tools_python の行を消して setup --only mvtools をやり直してください")
            show_mv_import_error(py)
            return False
        say(f"  既存を使います: {py}([mv] tools_python。導入も重みの取得も飛ばします)")
        return True
    tdir = mv_audio.tools_dir(cfg)
    venv = tdir / ".venv"
    py = mv_audio.venv_python(venv)
    if mv_ready(py):
        say(f"  準備済みです: {py}(Demucs と librosa が入っています。導入は飛ばします)")
    else:
        if not ensure_uv_on_path():
            say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
            return False
        say(f"  ※ {mv_notice()}")
        tdir.mkdir(parents=True, exist_ok=True)
        for step in mv_steps(venv, py, have_venv=py.is_file()):
            if not run_step(step, tdir):
                return False
        if not mv_ready(py):
            say("失敗しました: 導入は終わりましたが、torch / librosa / demucs を読み込めません。原因:")
            show_mv_import_error(py)
            return False
    if models:
        return run_step(mv_warmup_step(py), tdir)
    say("  Demucs の重み(約 80MB)は取得しません(--no-models)。MV の分離を最初に使うときに取得します")
    return True


# ---- 編集タブの AI 拡大の道具(--only upscale-realesrgan / upscale-rtxvsr / upscale-seedvr2 / upscale-relayvsr) ----

def _tiny_png() -> bytes:
    """Real-ESRGAN が GPU(Vulkan)で動くかを確かめる 16×16 の灰色の PNG(Pillow を使わずに作る)。"""
    import struct

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\x80" * 48 for _ in range(16))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def realesrgan_works(exe: Path, plat: str = None, run: Callable = subprocess.run) -> bool:
    """小さな画像を 1 枚拡大して、実行ファイルが GPU(Vulkan)で動くかを確かめる。動かなければ理由と対処を出して False。"""
    from studio import upscale
    work = exe.parent / "_check"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    src, dst = work / "in.png", work / "out.png"
    try:
        src.write_bytes(_tiny_png())
        try:
            r = run([str(exe), "-i", str(src), "-o", str(dst), "-n", upscale.REALESRGAN_MODEL, "-s", "2"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, cwd=str(exe.parent))
            ok, tail = r.returncode == 0 and dst.is_file(), (r.stderr or r.stdout or "").strip().splitlines()[-3:]
        except (OSError, subprocess.SubprocessError) as e:
            ok, tail = False, [str(e)]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if ok:
        say("  GPU(Vulkan)で動くことを確かめました")
        return True
    hint = ("GPU のドライバを新しくしてください" if is_win(plat)
            else "Vulkan の読み込み口が要ります(sudo apt install libvulkan1)。NVIDIA のドライバが入っていることも確かめてください")
    say(f"失敗しました: Real-ESRGAN を GPU(Vulkan)で動かせません。{hint}")
    for line in tail:
        say(f"  {line}")
    return False


def setup_realesrgan(cfg: Settings, plat: str = None, fetch: Callable = download, run: Callable = subprocess.run) -> bool:
    """Real-ESRGAN ncnn-vulkan の配布 zip(実行ファイルとモデル、約 46MB)を <tools_dir>/realesrgan に展開する。入っていれば、動くかだけ確かめる。"""
    from studio import upscale
    plat = plat or sys.platform
    exe = upscale.realesrgan_exe(cfg, plat)
    d = exe.parent
    model = d / "models" / f"{upscale.REALESRGAN_MODEL}-x2.param"
    if exe.is_file() and model.is_file():
        say(f"  準備済みです: {exe}")
        return realesrgan_works(exe, plat, run)
    url = upscale.REALESRGAN_RELEASE.get("win32" if is_win(plat) else "linux" if plat.startswith("linux") else "")
    if not url:
        say("失敗しました: この OS 用の Real-ESRGAN はありません(Windows と Linux だけ)")
        return False
    archive = d / "_download" / url.rsplit("/", 1)[1]
    try:
        say(f"  取得しています: {url}(約 46MB)")
        fetch(url, archive)
        say("  展開しています")
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():           # 外へ書き出す名前(.. や絶対パス)は受け付けない
                if name.startswith(("/", "\\")) or ".." in Path(name).parts or ":" in name:
                    raise RuntimeError(f"zip の中に不正な名前があります: {name}")
            z.extractall(d)
    except Exception as e:  # noqa: BLE001  ネットワーク・ディスク・壊れた zip
        say(f"失敗しました: Real-ESRGAN の取得と展開({e})。ネットワークを確かめて、もう一度実行してください")
        return False
    finally:
        shutil.rmtree(d / "_download", ignore_errors=True)
    for extra in ("onepiece_demo.mp4", "input.jpg", "input2.jpg"):       # 配布物の見本(要らない)
        (d / extra).unlink(missing_ok=True)
    if not (exe.is_file() and model.is_file()):
        say(f"失敗しました: 展開しても {exe.name} か {model.name} がありません(配布物の構成が変わったかもしれません)")
        return False
    if not is_win(plat):
        exe.chmod(exe.stat().st_mode | 0o111)
    return realesrgan_works(exe, plat, run)


def rtxvsr_steps(venv: Path, py: Path, have_venv: bool = False) -> list:
    """RTX Video Super Resolution の道具を入れるコマンド(uv)。torch は CUDA 12.8 版のインデックスから、nvidia-vfx は NVIDIA の配布元から取る。"""
    steps = []
    if not have_venv:
        steps.append(Step("upscale-rtxvsr: 仮想環境の作成(uv venv)", ["uv", "venv", "--python", "3.12", str(venv)]))
    steps.append(Step("upscale-rtxvsr: torch(CUDA 12.8 版)の導入",
                      ["uv", "pip", "install", "--python", str(py), "--index-url", RTXVSR_TORCH_INDEX] + RTXVSR_TORCH))
    steps.append(Step("upscale-rtxvsr: nvidia-vfx / PyAV / numpy の導入",
                      ["uv", "pip", "install", "--python", str(py), "--extra-index-url", NVIDIA_INDEX] + RTXVSR_PACKAGES))
    return steps


def rtxvsr_ready(py: Path, run: Callable = subprocess.run) -> bool:
    """その Python が torch(CUDA)・PyAV・nvidia-vfx を読み込めるか。"""
    if not Path(py).is_file():
        return False
    try:
        r = run([str(py), "-c", RTXVSR_IMPORTS], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def setup_rtxvsr(cfg: Settings, accept_license: bool = False, plat: str = None, smi: Callable = None,
                 run: Callable = subprocess.run) -> bool:
    """RTX Video Super Resolution(nvidia-vfx)を <tools_dir>/rtxvsr/.venv に入れる。NVIDIA の独自ライセンスなので、同意(--accept-nvidia-license)が
    無ければ入れない。使えない GPU(Tensor コアの無い GTX・古いドライバ)なら、数 GB を取得する前に断る。"""
    from studio import gpu, upscale
    if not accept_license:
        say(f"  nvidia-vfx は NVIDIA の独自ライセンスのソフトウェアです。利用条件({upscale.NVIDIA_LICENSE_URL})を読んで同意するなら、"
            "--accept-nvidia-license を付けてもう一度実行してください(画面の「入れる」は、同意の確認のあとで付けます)")
        say("失敗しました: NVIDIA の利用条件への同意がありません")
        return False
    ok, reason = upscale.rtxvsr_gpu_ok((smi or (lambda: gpu.smi_fields(upscale.SMI_FIELDS)))(), plat)
    if not ok:
        say(f"失敗しました: {reason}")
        return False
    venv, py = upscale.rtxvsr_venv(cfg), upscale.rtxvsr_python(cfg, plat)
    if rtxvsr_ready(py, run):
        say(f"  準備済みです: {py}")
        return True
    if not ensure_uv_on_path():
        say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
        return False
    say("  ※ 約 3GB のダウンロード(CUDA 版の torch と CUDA の部品、nvidia-vfx)で、ディスクには約 6.5GB 使います。回線次第で数分〜数十分かかります")
    venv.parent.mkdir(parents=True, exist_ok=True)
    for step in rtxvsr_steps(venv, py, have_venv=py.is_file()):
        if not run_step(step, venv.parent):
            return False
    if not rtxvsr_ready(py, run):
        say("失敗しました: 入れ終わりましたが、torch(CUDA)か nvidia-vfx を読み込めません。原因:")
        try:
            subprocess.call([str(py), "-c", RTXVSR_IMPORTS])
        except OSError as e:
            say(f"  実行できませんでした: {e}")
        return False
    say(f"  入りました: {py}")
    return True


def seedvr2_download_code(models: Path) -> str:
    """モデル(DiT の 3B FP8 と VAE)を、本体の download_weight(HuggingFace から取り、ハッシュを確かめる)で models に取る Python の文。"""
    from studio import upscale
    return ("import sys; from src.utils.downloads import download_weight; "
            f"sys.exit(0 if download_weight({upscale.SEEDVR2_DIT!r}, {upscale.SEEDVR2_VAE!r}, {str(models)!r}) else 1)")


def git_head(repo: Path, run: Callable = subprocess.run) -> Optional[str]:
    """repo のいまのコミット(git の取得物でない・git が無いなら None)。"""
    if not (Path(repo) / ".git").exists():
        return None
    try:
        r = run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    head = (r.stdout or "").strip() if r.returncode == 0 else ""
    return head or None


def seedvr2_steps(repo: Path, venv: Path, py: Path, models: Path, head: Optional[str], have_venv: bool = False) -> list:
    """SeedVR2 を入れるコマンド。head は repo のいまのコミット(None なら取得から)。本体は固定のコミット(upscale.SEEDVR2_COMMIT)に合わせる
    (上流は CLI の引数やログをよく変えるので、確かめた版だけを使う)。torch は CUDA 12.8 版を先に入れ、requirements.txt の torch はそれで満たす。"""
    from studio import upscale
    pin, steps = upscale.SEEDVR2_COMMIT, []
    if head is None:
        steps.append(Step("upscale-seedvr2: 本体の取得(git clone)", ["git", "clone", upscale.SEEDVR2_REPO_URL, str(repo)]))
    elif head != pin:
        steps.append(Step("upscale-seedvr2: 固定の版の取得(git fetch)", ["git", "-C", str(repo), "fetch", "--quiet", "origin"]))
    if head != pin:
        steps.append(Step(f"upscale-seedvr2: 固定の版({pin[:7]})に合わせる(git checkout)", ["git", "-C", str(repo), "checkout", "--quiet", pin]))
    if not have_venv:
        steps.append(Step("upscale-seedvr2: 仮想環境の作成(uv venv)", ["uv", "venv", "--python", "3.12", str(venv)]))
    steps.append(Step("upscale-seedvr2: torch / torchvision(CUDA 12.8 版)の導入",
                      ["uv", "pip", "install", "--python", str(py), "--index-url", RTXVSR_TORCH_INDEX] + SEEDVR2_TORCH))
    steps.append(Step("upscale-seedvr2: 依存パッケージ(requirements.txt)の導入",
                      ["uv", "pip", "install", "--python", str(py), "-r", str(Path(repo) / "requirements.txt")]))
    steps.append(Step(f"upscale-seedvr2: モデルの取得({upscale.SEEDVR2_DIT} と {upscale.SEEDVR2_VAE}、約 3.7GB)",
                      [str(py), "-c", seedvr2_download_code(models)], cwd=str(repo)))
    return steps


def seedvr2_ready(py: Path, repo: Path, models: Path, run: Callable = subprocess.run) -> bool:
    """SeedVR2 が使えるか: venv の Python が torch(CUDA)・OpenCV・本体の src.utils.downloads を読み込め(cwd は repo)、モデル 2 つがそろっている。"""
    from studio import upscale
    if not (Path(py).is_file() and (Path(repo) / "inference_cli.py").is_file()):
        return False
    if not all(upscale.seedvr2_model_ok(Path(models) / f) for f in (upscale.SEEDVR2_DIT, upscale.SEEDVR2_VAE)):
        return False
    try:
        r = run([str(py), "-c", SEEDVR2_IMPORTS], cwd=str(repo), capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def setup_seedvr2(cfg: Settings, plat: str = None, smi: Callable = None, run: Callable = subprocess.run) -> bool:
    """SeedVR2 を <tools_dir>/seedvr2 に入れる: repo(git。固定のコミット)・.venv(uv、Python 3.12、torch cu128)・models(約 3.7GB)。
    モデルは道具の一部なので、--no-models(画面の「入れる」が付ける)でも取る。使えない GPU(NVIDIA でない・7.5 未満・VRAM 6GB 未満)なら、
    何も取得する前に断る。入っていて固定の版なら、使えるかだけ確かめる。止まっても、もう一度実行すれば続きから進む(済んだ手順はすぐ終わる)。"""
    from studio import gpu, upscale
    plat = plat or sys.platform
    ok, reason = upscale.seedvr2_gpu_ok((smi or (lambda: gpu.smi_fields(upscale.SMI_FIELDS)))())
    if not ok:
        say(f"失敗しました: {reason}")
        return False
    d, repo, venv = upscale.seedvr2_dir(cfg), upscale.seedvr2_repo(cfg), upscale.seedvr2_venv(cfg)
    py, models = upscale.seedvr2_python(cfg, plat), upscale.seedvr2_models(cfg)
    head = git_head(repo, run)
    if head == upscale.SEEDVR2_COMMIT and seedvr2_ready(py, repo, models, run):
        say(f"  準備済みです: {d}")
        return True
    if repo.exists() and head is None:
        say(f"失敗しました: {repo} は git の取得物ではありません(壊れた取得の残りかもしれません)。消してから、もう一度実行してください")
        return False
    if shutil.which("git") is None:
        say("失敗しました: git が見つかりません。" + ("winget install --id Git.Git -e で入れてから、もう一度実行してください" if is_win(plat)
                                                  else "sudo apt install git などで入れてから、もう一度実行してください"))
        return False
    if not ensure_uv_on_path():
        say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
        return False
    say(f"  ※ {SEEDVR2_NOTICE}。回線次第で数分〜数十分かかります")
    d.mkdir(parents=True, exist_ok=True)
    models.mkdir(parents=True, exist_ok=True)
    for step in seedvr2_steps(repo, venv, py, models, head, have_venv=py.is_file()):
        if not run_step(step, d):
            if step.argv[:2] == ["git", "clone"]:
                shutil.rmtree(repo, ignore_errors=True)         # 中途半端な取得を残さない(再実行で取り直せるように)
            return False
    if not seedvr2_ready(py, repo, models, run):
        say("失敗しました: 入れ終わりましたが、torch(CUDA)・OpenCV・SeedVR2 の本体を読み込めないか、モデルがそろっていません。原因:")
        try:
            subprocess.call([str(py), "-c", SEEDVR2_IMPORTS], cwd=str(repo))
        except OSError as e:
            say(f"  実行できませんでした: {e}")
        if not is_win(plat):
            say("  (libGL.so.1 が無いと出ていれば、sudo apt install libgl1 で OpenCV が読み込めるようになります)")
        return False
    say(f"  入りました: {d}")
    return True


def relayvsr_steps(home: Path, plat: str = None) -> list:
    """RelayVSR の足りないものを入れるコマンド: 専用の環境 → 計算の部品(Triton)の確かめ → 重みの取得 → 8bit にする。
    動かない PC では、約 10GB の重みを取る前に、確かめの段で止まる。"""
    from studio import relayvsr, upscale
    py, env = relayvsr.python_of(home, plat), relayvsr.child_env(home, plat)
    run = [str(py), str(upscale.RELAYVSR_SCRIPT)]
    steps = []
    if not relayvsr.env_ready(home, plat):
        if not py.is_file():
            steps.append(Step("upscale-relayvsr: 仮想環境の作成(uv venv)", ["uv", "venv", "--python", "3.12", str(Path(home) / ".venv")]))
        steps.append(Step("upscale-relayvsr: torch(CUDA 12.8 版)の導入",
                          ["uv", "pip", "install", "--python", str(py), "--index-url", relayvsr.TORCH_INDEX] + relayvsr.TORCH))
        steps.append(Step("upscale-relayvsr: Triton / diffusers / PyAV などの導入", ["uv", "pip", "install", "--python", str(py)] + relayvsr.packages(plat)))
    steps.append(Step("upscale-relayvsr: 計算の部品(Triton)の確かめ", [*run, "check", "--home", str(home)], env=env))
    if not (relayvsr.flash_ready(home) and relayvsr.q8_ready(home)):
        steps.append(Step("upscale-relayvsr: 重みの取得(約 10.2GB。Hugging Face の kopper/RelayVSR)", [*run, "fetch", "--home", str(home)], env=env))
        steps.append(Step("upscale-relayvsr: 重みを 8bit に縮める", [*run, "prepare", "--home", str(home)], env=env))
    return steps


def relayvsr_ready(home: Path, plat: str = None, run: Callable = subprocess.run) -> bool:
    """RelayVSR が使えるか: 環境と重みがそろい、venv の Python が torch(CUDA)・Triton などを読み込める。"""
    from studio import relayvsr
    if relayvsr.missing(home, plat):
        return False
    try:
        return run([str(relayvsr.python_of(home, plat)), "-c", RELAYVSR_IMPORTS], capture_output=True, timeout=300).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def setup_relayvsr(cfg: Settings, plat: str = None, smi: Callable = None, run: Callable = subprocess.run) -> bool:
    """RelayVSR を <tools_dir>/relayvsr に入れる(専用の環境と、8bit にした重み)。重みは道具の一部なので、--no-models(画面の「入れる」が付ける)でも取る。
    使えない GPU とディスクの空き不足は、何も取得する前に断る。止まっても、もう一度実行すれば続きから進む。"""
    from studio import gpu, relayvsr, upscale
    plat = plat or sys.platform
    ok, reason = upscale.relayvsr_gpu_ok((smi or (lambda: gpu.smi_fields(upscale.SMI_FIELDS)))())
    if not ok:
        say(f"失敗しました: {reason}")
        return False
    home = upscale.relayvsr_home(cfg)
    if relayvsr_ready(home, plat, run):
        relayvsr.drop_source(home)                  # 前の導入で消せなかった元の重み(約 10GB)が残っていれば片づける
        say(f"  準備済みです: {home}")
        return True
    if not ensure_uv_on_path():
        say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
        return False
    relayvsr.make_dirs(home)
    have = sum(f.stat().st_size for f in home.rglob("*") if f.is_file() and not f.is_symlink()) / 2**30      # 途中まで入っている分は、もう要らない
    free = shutil.disk_usage(home).free / 2**30
    if not relayvsr.q8_ready(home) and free + have < relayvsr.DISK_NEED_GIB:
        say(f"失敗しました: ディスクの空きが足りません(途中で最大 約 {relayvsr.DISK_NEED_GIB}GB 使います。今の空きは {free:.0f}GB)。空けてから、もう一度実行してください")
        return False
    say(f"  ※ {RELAYVSR_NOTICE}。回線次第で数十分かかります")
    marker = relayvsr.env_marker(home)
    for step in relayvsr_steps(home, plat):
        if not run_step(step, home):
            return False
        if step.argv[:3] == ["uv", "pip", "install"] and "--index-url" not in step.argv:      # 環境の最後の手順が済んだ印
            marker.write_text(json.dumps(relayvsr.TORCH + relayvsr.packages(plat)), encoding="utf-8")
    if not relayvsr_ready(home, plat, run):
        say(f"失敗しました: 入れ終わりましたが、torch(CUDA)か Triton を読み込めないか、重みがそろっていません({', '.join(relayvsr.missing(home, plat)) or 'import'})。原因:")
        try:
            subprocess.call([str(relayvsr.python_of(home, plat)), "-c", RELAYVSR_IMPORTS])
        except OSError as e:
            say(f"  実行できませんでした: {e}")
        return False
    say(f"  入りました: {home}")
    return True


AGENT_KEYS = ("provider", "base_url", "model", "api_key_file", "tools", "thinking", "vision_trust", "stream", "context_tokens", "auto_approve")


def migrate_old_agent(cfg: Settings) -> list:
    """v2.4 までの components/agent/config.toml(別リポジトリの時代)を studio.local.toml の [agent] に写す(既定と違う値だけ)。写したキーを返す。"""
    old = cfg.component_dir("agent") / "config.toml"
    if not old.is_file() or str(cfg.component_dir("agent").name) == "creator_agent":
        return []
    try:
        import tomllib
        with old.open("rb") as f:
            data = tomllib.load(f)
    except (OSError, ValueError):
        return []
    from studio.config import AGENT_DEFAULTS
    local = Path(cfg.root) / "studio.local.toml"
    try:
        with local.open("rb") as f:
            written = tomllib.load(f).get("agent", {})          # 利用者がもう書いているキーは触らない
    except (OSError, ValueError):
        written = {}
    moved = []
    merged = {**data.get("llm", {}), **{k: v for k, v in data.get("app", {}).items() if k == "auto_approve"}}
    for key in AGENT_KEYS:
        if key in merged and merged[key] != AGENT_DEFAULTS.get(key) and key not in written:
            if write_local_value(Path(cfg.root) / "studio.local.toml", "[agent]", key, toml_string(merged[key]) if isinstance(merged[key], str) else
                                 ("true" if merged[key] is True else "false" if merged[key] is False else str(merged[key]))):
                moved.append(key)
    return moved


# studio.local.toml に書き足す、外部の LLM の登録のひな形(全部コメントなので、外すまで効かない)。studio.local.toml.example にも同じものがある
AGENT_LLM_TEMPLATE = """# 制作エージェントで使う外部の LLM(OpenAI 互換の API)。使うときは行頭の「# 」を外して書き換え、スタジオを起動し直す。
# 登録したものは、エージェントの画面の左下「使う LLM」に出る(docs/USAGE.md の「制作エージェント」)。名前(cloud)は英数字・-・_ で、いくつでも書ける。
# 鍵(API キー)はここに直接書かず、環境変数(api_key_env)か、鍵を 1 行だけ書いたファイル(api_key_file)で渡す。
# [agent.llms.cloud]
# label = "クラウドの LLM"               # 画面の名前
# base_url = "https://api.example.com/v1"
# model = "model-name"
# api_key_env = "CLOUD_LLM_API_KEY"     # 鍵を入れた環境変数の名前(または api_key_file = "~/.yuzu-keys/cloud.key")
# context_tokens = 0                    # 文脈長(トークン)。分かれば書く(0 = 大きいとみなす)
"""


def add_agent_llm_template(local_toml: Path) -> bool:
    """studio.local.toml に外部の LLM の登録のひな形(コメント)を書き足す。登録([agent.llms.…])が既にある・ひな形が既にあるなら何もしない。書いたら True。"""
    text = local_toml.read_text(encoding="utf-8") if local_toml.is_file() else ""
    if "agent.llms." in text:
        return False
    local_toml.write_text(text + ("" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")) + AGENT_LLM_TEMPLATE, encoding="utf-8")
    return True


def setup_agent(cfg: Settings, plat: str = None, run: Callable = subprocess.run) -> bool:
    """制作エージェント(YUZU Creator Agent)を使う設定にする。コードは creator_agent/ に同梱(v2.5.0)で、管理役の仮想環境で動くので、
    入れるものは無い。[components.agent] enabled = true を studio.local.toml に書き、会話の置き場所を作る。v2.4 までの別導入があれば設定を写す。"""
    from studio import components
    code = components.agent_code_dir(cfg) / "yuzu_agent" / "__main__.py"
    if not code.is_file():
        say(f"  creator_agent/ が見つかりません({code.parent})。git pull で取り直してください")
        return False
    if write_local_value(Path(cfg.root) / "studio.local.toml", "[components.agent]", "enabled", "true"):
        say("  [components.agent] enabled = true を studio.local.toml に書きました")
    moved = migrate_old_agent(cfg)
    if moved:
        say(f"  以前の components/agent/config.toml の設定を studio.local.toml の [agent] に写しました: {', '.join(moved)}(components/agent は消してよい)")
    elif (cfg.component_dir("agent") / ".venv").is_dir():
        say("  以前の別導入(components/agent)は使わなくなりました。フォルダは消してよい(会話は outputs/agent にあり、そのまま使える)")
    if add_agent_llm_template(Path(cfg.root) / "studio.local.toml"):
        say("  外部の LLM(OpenAI 互換の API)を登録するひな形を studio.local.toml に書き足しました(コメントのまま。使うときは「# 」を外す)")
    (Path(cfg.root) / AGENT_DATA_SUB).mkdir(parents=True, exist_ok=True)
    say("  使えます(追加のダウンロードはありません)。管理役を起動すると、画面右上の「エージェント」から開けます")
    return True


def setup_facecheck(cfg: Settings, plat: str = None, run: Callable = subprocess.run) -> bool:
    """顔照合の道具(insightface + onnxruntime + OpenCV)を <facecheck tools_dir>/.venv に入れる(studio/facecheck.py)。CPU で動く。
    モデル(buffalo_l、約 280MB)は初回の照合で <tools_dir>/models に取得される。"""
    from studio import facecheck
    py = facecheck.python_path(cfg, plat)
    if str(cfg.facecheck.get("python") or "").strip():
        say(f"  [facecheck] python が設定されています: {py}" + ("(読み込めます)" if facecheck.ready(py, run) else "(insightface を読み込めません)"))
        return facecheck.ready(py, run)
    if facecheck.ready(py, run):
        say(f"  準備済みです: {py}")
        return True
    if not ensure_uv_on_path():
        say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
        return False
    say("  ※ 約 150MB のダウンロード(onnxruntime・OpenCV・insightface)。Windows では insightface のビルドに C++ のビルドツールが要ることがあります")
    venv = facecheck.tools_dir(cfg) / ".venv"
    venv.parent.mkdir(parents=True, exist_ok=True)
    for desc, argv in facecheck.install_steps(cfg, plat):
        if not run_step(Step(desc, argv), venv.parent):
            return False
    if not facecheck.ready(py, run):
        say("失敗しました: 入れ終わりましたが、insightface / onnxruntime / cv2 を読み込めません")
        return False
    say(f"  入りました: {py}")
    return True


def setup_acemusic(cfg: Settings, accept_license: bool = False, use: Optional[bool] = None) -> bool:
    """ACE Music v1 Flash(acemusic.cpp)を components/acemusic に入れ、音楽のエンジンをそれに切り替えるか聞く(studio.local.toml の [edition] music)。
    use は切り替えの答え(None なら聞く。端末でなければ切り替えない)。元に戻すには [edition] の music の行を消す。"""
    from studio import edition, lite_setup
    try:
        if not lite_setup.install_acemusic(cfg, _lite_tools(), accept_license):
            return False
    except RuntimeError as e:
        say(f"失敗しました: {e}")
        return False
    if edition.engine("music", cfg) == "acemusic":
        say("  音楽のエンジンは ACE Music v1 Flash になっています")
        return True
    if use is None:
        use = ask_yes("  音楽タブで ACE Music v1 Flash を使うようにしますか?(いいえなら、今のエンジンのまま。後から studio.local.toml の [edition] music = 'acemusic' で切り替えられます)")
    if use:
        lite_setup.write_toml_section(Path(cfg.root) / "studio.local.toml", "edition", {"music": "acemusic"})
        say("  studio.local.toml に [edition] music = 'acemusic' を書きました(スタジオを起動し直すと切り替わります。戻すにはこの行を消します)")
    else:
        say("  音楽のエンジンは今のままです(切り替えるには studio.local.toml の [edition] に music = 'acemusic' と書きます)")
    return True


def setup_upscale(cfg: Settings, method: str, accept_license: bool = False) -> bool:
    """任意の道具を 1 つ入れる。拡大の 4 方式のほか、顔照合(facecheck)と制作エージェント(agent)も同じ経路(--only の名前は UPSCALE_TARGETS)。"""
    from studio import facecheck, upscale
    if method == "facecheck":
        say(f"\n>>> 顔照合の道具(置き場所 {facecheck.tools_dir(cfg)})")
        return setup_facecheck(cfg)
    if method == "agent":
        say("\n>>> 制作エージェント(YUZU Creator Agent、同梱の creator_agent/)")
        return setup_agent(cfg)
    say(f"\n>>> 編集タブの AI 拡大の道具: {upscale.METHODS[method]['ja']}(置き場所 {upscale.tools_dir(cfg)})")
    if method == "realesrgan":
        return setup_realesrgan(cfg)
    if method == "seedvr2":
        return setup_seedvr2(cfg)
    if method == "relayvsr":
        return setup_relayvsr(cfg)
    return setup_rtxvsr(cfg, accept_license)


LLM_CHOICES = {"e4b": "Gemma 4 E4B(約 5.1GB)", "12b": "Gemma 4 12B(約 7.4GB)", "26b-a4b": "Gemma 4 26B A4B(約 12.5GB)"}
LLM_DOWNLOAD = {"12b": "約 7.4GB(本体 7.2GB + 画像・音声を読む投影ファイル 0.16GB)", "26b-a4b": "約 12.5GB(本体 11.3GB + 投影ファイル 1.2GB)"}
LLM_RAM_26B_GIB = 30          # 26B A4B: エキスパートを RAM に置くので RAM で決める(VRAM は載せ方の級を変えるだけ)
LLM_RAM_12B_GIB = 23          # 12B Q4(7.2GB): 生成中は CPU で動き RAM を 8GB 近く使うので、H3 と同居できる RAM が要る
LLM_VRAM_12B_MIB = 7500       # 12B は VRAM 8GB 級以上(それ未満だと --fit で半分以上が CPU に落ちて遅い)


def recommend_llm_model(ram_gib: Optional[float], vram_mib: Optional[int]) -> tuple:
    """RAM と VRAM から同梱 LLM の勧めを決める → (MODELS のキー, 理由)。分からない値(None)は小さいとみなす。
    RAM 30GiB 以上 → 26B A4B / VRAM 8GB 級以上かつ RAM 23GiB 以上 → 12B / それ以外 → E4B(2026-12-03 の実測に基づく。docs/USAGE.md の [llm] model)。"""
    ram = ram_gib or 0.0
    vram = vram_mib or 0
    if ram >= LLM_RAM_26B_GIB:
        return "26b-a4b", f"RAM {ram:.0f}GB"
    if vram >= LLM_VRAM_12B_MIB and ram >= LLM_RAM_12B_GIB:
        return "12b", f"VRAM {vram / 1024:.0f}GB・RAM {ram:.0f}GB"
    return "e4b", f"RAM {ram:.0f}GB・VRAM {vram / 1024:.0f}GB"


def local_llm_model_written(root: Path) -> bool:
    """studio.local.toml の [llm] に model = が書いてあるか(書いてあれば、利用者か前の setup が決めた値なので聞かない)。"""
    local = root / "studio.local.toml"
    if not local.is_file():
        return False
    try:
        import tomllib
        with local.open("rb") as f:
            return "model" in (tomllib.load(f).get("llm") or {})
    except (OSError, ValueError):
        return False


def host_ram_gib() -> Optional[float]:
    try:
        import psutil
        return psutil.virtual_memory().total / 2**30
    except Exception:  # noqa: BLE001
        return None


def prefetch_llm(cfg: Settings) -> bool:
    """同梱 LLM(llama-server と GGUF と、画像・音声を読む投影ファイル)を、管理役と同じ関数で先に取得する。"""
    from studio import llm
    m = llm.model_of(cfg)
    say(f"\n>>> 同梱 LLM(llama.cpp + {m['label']}、{m['size']} + 画像・音声を読む投影ファイル {m['mmproj_size']})")
    try:
        gpu = llm.use_gpu(llm.parse_gpu_setting(cfg.llm["gpu"]))
        exe = llm.find_binary(cfg, gpu)
        if exe is None:
            exe = llm.install_binary(llm.binary_dir(llm.tools_dir_of(cfg), gpu), gpu)
        say(f"  llama-server: {exe}")
        gguf = llm.find_gguf(cfg) or llm.download_model(cfg)
        say(f"  GGUF: {gguf}")
        mmproj = llm.find_mmproj(cfg, gguf) or llm.download_mmproj(cfg)
        say(f"  画像・音声を読む投影ファイル: {mmproj}")
    except Exception as e:  # noqa: BLE001
        say(f"失敗しました: 同梱 LLM の取得({getattr(e, 'message', e)})")
        say("管理役は最初に使うときにも取得します。ネットワークを確かめて、setup --llm をやり直すこともできます。")
        return False
    return True


def print_summary(cfg: Settings, selected: list, mv: Optional[bool] = None, ups: Optional[dict] = None) -> None:
    """mv: MV の音声処理の道具を対象にしたときの結果(None なら対象外)。ups: 拡大の道具の {方式: 結果}(対象にしたものだけ)。"""
    say("\n== まとめ ==")
    for name in selected:
        d = cfg.component_dir(name)
        env_ok, models_ok = component_status(name, d, env=h3imgcache.engine_env(cfg), cfg=cfg)
        say(f"  {name:8} {COMPS[name].label}")
        say(f"           場所: {d}")
        if storage.is_external(name, cfg):
            say(f"           重み: 外付けの倉庫 {storage.external_root(cfg)}")
        say(f"           環境: {'あり' if env_ok else '未'}    モデル: "
            + ("不要(配布版)" if models_ok is None else "あり" if models_ok else "未"))
    if mv is not None:
        from studio import mv_audio
        say(f"  {MV_NAME:8} {MV_LABEL}")
        say(f"           場所: {mv_audio.tools_dir(cfg)}")
        say(f"           環境: {'あり' if mv else '未'}")
    if ups:
        from studio import upscale
        from studio import facecheck
        for method, ok in ups.items():
            if method == "agent":
                say(f"  {'agent':8} 制作エージェント(YUZU Creator Agent。画面右上の「エージェント」。会話は {AGENT_DATA_SUB})")
            elif method == "facecheck":
                say(f"  {'facecheck':8} 顔照合の道具(MV・ショート動画の人物の同一性)")
                say(f"           場所: {facecheck.tools_dir(cfg)}")
            elif method == "acemusic":
                say(f"  {'acemusic':8} 音楽のエンジン ACE Music v1 Flash(acemusic.cpp。重みは ACE Music v1 Flash Community License)")
                say(f"           場所: {cfg.component_dir('acemusic')}")
            else:
                say(f"  {'upscale-' + method:8} {upscale.METHODS[method]['ja']}(編集タブの AI 拡大)")
                say(f"           場所: {upscale.tools_dir(cfg) / method}")
            say(f"           環境: {'あり' if ok else '未'}")
    start = ".\\run.bat" if is_win() else "./run.sh"
    say(f"\n起動: {start}   → ブラウザで http://{cfg.host}:{cfg.port}")
    if any(component_status(n, cfg.component_dir(n), env=h3imgcache.engine_env(cfg), cfg=cfg)[1] is False for n in selected):
        say("モデルが「未」のエンジンは、setup(--no-models なし)をもう一度実行すると続きから用意します。")


def parse_args(argv: list = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="YUZU Creator Studio のセットアップ(何度実行しても安全。続きから進みます)")
    p.add_argument("--no-models", action="store_true", help="環境だけ作り、モデルは取得しない")
    p.add_argument("--only", default="", help="対象のエンジンをカンマ区切りで(h3,h3image,ace,aivis。mvtools は MV の音声処理の道具だけを指す)")
    p.add_argument("--components-dir", default="", help="エンジンを取り込むフォルダ(既定は studio.toml の components_dir)")
    p.add_argument("--clone-anyway", action="store_true", help="~/<エンジン名> があっても components/ に取り込み直す")
    p.add_argument("--ace-xl", action="store_true", help="音楽に XL モデルも入れる(約 45GB。既定は 2B のみで約 15GB)")
    p.add_argument("--no-ref", action="store_true", help="h3 の参照モード用キャッシュ(最高画質の int8 の transformer_ref、+約 32GB)を作らない"
                                                        "(標準の構成の 4bit の 2 つには効かない)")
    p.add_argument("--h3-4bit", action="store_true", dest="h3_4bit",
                   help="VRAM 28GiB 未満のフル版: 動画の「軽くて速い(4bit)」の重み(約 31GB)を足す(int8 は消さず、画面で切り替える。新しく入れるときは int8 の代わりに 4bit だけを入れる)。"
                        "28GiB 以上: 動画(h3)の標準の構成の 4bit の重み 2 つ(Kijai の W4A8、約 25GB)を入れる。int8 で入れてあるエンジンには足す(int8 は消さない。"
                        "足すと設定の既定が標準の構成になる)。VRAM 28GiB 以上のフル版が対象(オプション無しでも、足すかを 1 問聞く)。--no-ref でも 2 つ入れる")
    p.add_argument("--h3-best", action="store_true", dest="h3_best",
                   help="動画(h3)の最高画質の構成(int8 の重み 2 つ・投影のテキストエンコーダ・fp32 の VAE で、ディスク +約 87GB。元は取得しながら量子化して消す)も入れる(聞かずに)。4bit の 2 つも入り、"
                        "studio.local.toml の [h3] config に best を書く。オプション無しの新規の入れ方は、4bit だけ(最高画質も入れるかを 1 問聞く。既定は入れない)")
    p.add_argument("--h3-high48", action="store_true", dest="h3_high48",
                   help="動画(h3)の高画質(48GB)の重み(刈り込み版の 8bit の MV 用モデル)を足す(約 38GB を取得して変換し、残るのは約 20GB。取得した bf16 は消す)。"
                        "総 VRAM 44GiB 以上のフル版が対象で、標準の構成の 4bit が先に要る。既定では入れない(問いも出さない)。足したあとは、画面の「H3 の構成」で選ぶ")
    p.add_argument("--llm", action="store_true", help="同梱 LLM(llama-server と GGUF、約 5GB。画像・音声を読む投影ファイル 約 0.56GB を含む)も先に取得する")
    p.add_argument("--no-mv", action="store_true", help="MV の音声処理の道具(Demucs + librosa + CPU 版 torch、約 1.3GB。既定で入れる)を入れない")
    p.add_argument("--mv", action="store_true", help="以前の名残(道具は既定で入れるので、何も変わらない)")
    p.add_argument("--shortcut", action="store_true", help="Windows のデスクトップの起動アイコンだけを作る(ほかは何もしない)")
    p.add_argument("--accept-nvidia-license", action="store_true",
                   help="--only upscale-rtxvsr で、NVIDIA の利用条件(nvidia-vfx の独自ライセンス)に同意して入れる")
    p.add_argument("--storage", default="", metavar="フォルダ|local",
                   help="モデルの重みを外付け SSD のフォルダ(倉庫)に入れる。local なら以後は内蔵に入れる(--only と組み合わせて、そのエンジンだけ入れ直す)")
    p.add_argument("--refresh-storage", action="store_true", help="倉庫の重みを書き直して、古いデータの読み出しの遅さを戻す(ほかは何もしない)")
    p.add_argument("--lite", action="store_true", help="ライト版を入れる(docs/LITE.md。小さな重みと C++ のエンジン、約 55GB)。"
                                                      "オプション無しでも、小さな PC には自動でライト版をすすめる")
    p.add_argument("--full", action="store_true", help="フル版を入れる(ライト版をすすめられても聞かずに)")
    p.add_argument("--agent", action="store_true", help="制作エージェント(YUZU Creator Agent。コードは同梱、追加のダウンロード無し。画面右上の「エージェント」)も入れる。"
                                                       "オプション無しでも、エンジンを入れるときに聞く")
    p.add_argument("--no-agent", action="store_true", help="制作エージェントを入れない(聞かない)")
    p.add_argument("--llm-model", default="", choices=["", "e4b", "12b", "26b-a4b"],
                   help="同梱 LLM のモデル: e4b(既定、約 5.1GB)/ 12b(Gemma 4 12B、約 7.4GB。VRAM 8GB 級以上かつ RAM 24GB 以上向け)/ 26b-a4b(Gemma 4 26B A4B、約 12.5GB。RAM 32GB 以上の PC 向け)。"
                        "制作エージェントの基準は 26b-a4b(12b と e4b は RAM が足りない PC の縮退)。書かなければ、エージェントを入れるときに RAM と VRAM から勧める。"
                        "studio.local.toml の [llm] model に書いて取得する")
    p.add_argument("--accept-flux-license", action="store_true", help="FLUX 3 Klein の重みの FLUX Kommunity License に同意済み(ライト版。聞かない)")
    p.add_argument("--accept-acemusic-license", action="store_true",
                   help="--only acemusic で、ACE Music v1 Flash の重みの ACE Music v1 Flash Community License に同意済み(聞かない)")
    p.add_argument("--yes", action="store_true", help="確かめる質問に既定で答える(画面の「ローカルに入れ直す」が使う)")
    return p.parse_args(argv)


def _lite_tools():
    import types
    return types.SimpleNamespace(say=say, ask_yes=ask_yes, run_step=run_step, Step=Step, download=download,
                                 git_clone=git_clone, write_local_env=write_local_env)


def full_engines_installed(cfg: Settings) -> bool:
    """フル版の画像(h3image)と音楽(ace)のエンジンが、どちらも入っているらしいか(looks_installed)。"""
    return all(looks_installed(n, cfg.component_dir(n)) for n in ("h3image", "ace"))


def decide_lite(args: argparse.Namespace, cfg: Settings) -> bool:
    """ライト版を入れるか(docs/LITE.md)。--lite / --full が無ければ、PC を見てすすめて 1 問だけ聞く。
    --only や --storage など、部品を指定した実行はこれまでどおり(ライト版の判定はしない)。
    フル版のエンジン(h3image と ace)が両方入っている PC には、ライト版を聞かない(更新の setup でフル版がライト版に変わってしまった)。"""
    if args.full:
        return False
    if args.lite:
        return True
    if args.only.strip() or args.storage.strip() or args.refresh_storage or args.shortcut:
        return False
    if edition.is_lite(cfg):
        say("ライト版として設定されています(LITE の目印)。続きを進めます。フル版に戻すなら setup --full")
        return True
    if full_engines_installed(cfg):
        say("フル版が入っているので、フル版のまま続けます(ライト版に切り替えるなら --lite)")
        return False
    gpu = gpu_info()
    try:
        import psutil
        ram = psutil.virtual_memory().total / 2**30
    except Exception:  # noqa: BLE001
        ram = None
    try:
        free = shutil.disk_usage(Path(cfg.root)).free / 2**30
    except OSError:
        free = None
    rec, reason = lite_setup.recommend(gpu[1] if gpu else None, ram, free)
    if rec == "lite":
        say(f"この PC({reason})には、ライト版(小さな重みと C++ のエンジン、約 55GB)をおすすめします。")
        say("  フル版(約 190GB。H3-Image と ACE-Step の Python 版)は、あとから setup --full で足せます。")
        return ask_yes("ライト版を入れますか?(n でフル版)", default=True)
    say(f"この PC({reason})にはフル版(約 190GB)を入れます。小さく始めるならライト版(約 55GB)も選べます。")
    return not ask_yes("フル版を入れますか?(n でライト版)", default=True)


def back_to_full(cfg: Settings, local_toml: Path, args: argparse.Namespace, models: bool) -> bool:
    """ライト版の PC を、この実行でフル版に戻す(--full か、--only に h3image と ace の両方)。入れ終わっていて、モデルも取った実行で、
    両方のエンジンが入っているときだけ(画像・音楽のエンジンが無いまま版だけフル版にしない)。戻したら True。"""
    only = {n.strip() for n in args.only.split(",") if n.strip()}
    if not (args.full or {"h3image", "ace"} <= only):
        return False
    if not models:
        say("\nライト版のままです: --no-models ではフル版の重みを取らないので、版は切り替えません(setup --full で重みも入れると、フル版に戻ります)")
        return False
    if not full_engines_installed(cfg):
        say("\nライト版のままです: 画像(h3image)と音楽(ace)のエンジンが、まだ両方は入っていません。setup --full をもう一度実行してください")
        return False
    # --full は動画のエンジンもフル版の構成に戻す。--only h3image,ace は画像・音楽だけ(動画は H3_PROFILE = 'lite' のまま。重みを取り直さない)
    lite_setup.finish_full(cfg, local_toml, _lite_tools(), h3=bool(args.full))
    return True


def as_full_for_this_run(cfg: Settings) -> None:
    """--full でライト版から戻す実行の間だけ、読み込んだ設定(メモリの中)をフル版として扱う。ファイルは変えない(変えるのは入れ終わってからの
    back_to_full)。こうしないと、H3_PROFILE = 'lite' のままでは動画のエンジンの重みがライト版の 4bit で足りていると見え、フル版の重みを
    確かめずに戻してしまう。総 VRAM 28GiB 以上の PC の構成の問いも、ライト版のあいだは出ない。"""
    cfg.edition = {k: v for k, v in cfg.edition.items()
                   if not (k in ("image", "music") and str(v).strip().lower() == edition.DEFAULT_ENGINES["lite"][k])}
    cfg.edition["lite"] = False
    env = (cfg.components.get("h3") or {}).get("env")
    if isinstance(env, dict) and str(env.get("H3_PROFILE", "")).strip().lower() == "lite":
        del env["H3_PROFILE"]


def full_presence(cfg: Settings, no_ref: bool = False) -> dict:
    """ライト版から --full で戻すとき、フル版の何が足りないか(入っているかの判定は looks_installed / component_status / h3_cache_status を使う)。
    {"h3image": (環境あり, モデルあり), "ace": (環境あり, モデルあり), "int8_missing": 動画の int8 のキャッシュが足りないか}。"""
    out = {}
    for n in ("h3image", "ace"):
        d = cfg.component_dir(n)
        env_ok, models_ok = component_status(n, d, env=h3imgcache.engine_env(cfg) if n == "h3image" else None, cfg=cfg)
        out[n] = (looks_installed(n, d) and bool(env_ok), bool(models_ok))
    out["int8_missing"] = bool(h3_cache_status(cfg.component_dir("h3"), not no_ref, h3cache.engine_env(cfg))["missing"])
    return out


def plan_full_fetch(presence: dict, vram_mib: Optional[int], no_ref: bool = False, only: set = None, four_bit: bool = False) -> dict:
    """足りない大きな部品と合計(純粋。何も確かめない)。only は --only で指した名前(空なら全部)。動画は総 VRAM 28GiB 未満(h3_tier_eligible でない)で
    int8 の流れに入る PC だけ数える(four_bit = --h3-4bit なら、動画はいまの 4bit のまま使うので数えない。28GiB 以上はライト版の 4bit が標準の構成の重みなので、この段では大きな取得は無い)。
    {"pieces": [(名前, 取得 GB(Python の環境は None = 測っていない), 残る GB, 補足)], "download": モデルの取得の合計(整数 GB), "disk": 整数 GB,
     "image_music": 画像か音楽が足りないか, "video": 動画の int8 を取るか}。"""
    only = only or set()
    pieces, dl, disk, image_music, video = [], 0.0, 0.0, False, False
    for name, key, label in (("h3image", "image", "MiniMax-H3-Image(画像)"), ("ace", "music", "ACE-Step(音楽)")):
        if only and name not in only:
            continue
        env_ok, models_ok = presence[name]
        if env_ok and models_ok:
            continue
        d, k = FULL_FETCH_GB[key]
        pieces.append((label, d, k, ""))
        dl, disk, image_music = dl + d, disk + k, True
        if not env_ok:          # Python の環境は別の行(ディスクに残る量だけ。取得の量は測っていない)
            pieces.append((f"Python の環境({name})", None, FULL_ENV_GB[name], ""))
            disk += FULL_ENV_GB[name]
    if (not only or "h3" in only) and not four_bit and not h3_tier_eligible(True, False, vram_mib) and presence["int8_missing"]:
        d, k = FULL_FETCH_GB["video_no_ref" if no_ref else "video"]
        pieces.append(("MiniMax-H3(動画)の int8", d, k, "参照用を取らない(--no-ref)" if no_ref else ""))
        dl, disk, video = dl + d, disk + k, True
    return {"pieces": pieces, "download": round(dl), "disk": round(disk), "image_music": image_music, "video": video}


def confirm_full_from_lite(plan: dict, vram_mib: Optional[int], free_gib: Optional[float]) -> Optional[bool]:
    """plan を見せて続けるか決める。続けるなら True。何も足りなければ聞かずに続ける。--yes は要約を見せて聞かずに続ける。
    利用者が「いいえ」(Enter)なら False(失敗ではない。setup は 0 で終わる)。端末でなく --yes も無ければ、始めずに None
    (確認できなかった。setup は 1 で終わる。ask_yes の「端末でない = False」を「いいえ」と区別する)。"""
    if not plan["pieces"]:
        say("フル版に戻します: 入っているエンジンと重みを再利用します(大きな取得はありません)")
        return True
    say("フル版に戻します。次を取得します(ライト版から始めた PC では大きなダウンロードです):")
    for label, dl, disk, note in plan["pieces"]:
        if dl is None:
            say(f"  - {label}: ディスクに約 {disk:g}GB")
        else:
            say(f"  - {label}: 取得 約 {dl:g}GB、残るのは約 {disk:g}GB" + (f"({note})" if note else ""))
    say("  取得しながら量子化して元を消すので、取得とディスクに残る量は別です" + ("。動画の int8 は数時間かかります" if plan.get("video") else ""))
    say(f"  合計: モデルの取得 約 {plan['download']}GB、ディスクに残るのは約 {plan['disk']}GB"
        + (f"(いまの空き 約 {free_gib:.0f}GB)" if free_gib is not None else ""))
    if free_gib is not None and free_gib < plan["disk"] + FULL_TRANSIENT_GB:
        say(f"  ※ ディスクの空きが足りません(残る分 約 {plan['disk']}GB + 途中の増え 約 {FULL_TRANSIENT_GB}GB が要ります)")
    if vram_mib is not None and vram_mib / 1024 < lite_setup.LITE_VRAM_BELOW_GIB:
        say(f"  ※ フル版は VRAM 12GB 以上を推奨しています。この PC(VRAM {vram_mib / 1024:.1f}GB)では重みが VRAM に載りきらず、"
            "生成に時間がかかります。速くするための切り替えではありません(替わるのは画像と音楽のエンジン、動画の重みです)")
    if plan.get("video") and vram_mib:
        say("  動画は、いまの重みのまま「軽くて速い(4bit)」で使うこともできます(動画の取得が要りません): setup --full --h3-4bit")
    if plan["image_music"]:
        say("  画像と音楽だけ替えるなら setup --only h3image,ace(動画はライト版の構成のまま)")
    if ASSUME_YES:
        say("  --yes なので、確認せずに続けます")
        return True
    if not sys.stdin or not sys.stdin.isatty():
        say("始めませんでした(端末でないので確認できません)。確認なしで進めるなら --yes を付けてください。何も変えていません")
        return None
    if ask_yes("フル版に戻して、上を取得しますか?", default=False):
        return True
    say("何も変えていません。ライト版のままです")
    return False


def main(argv: list = None) -> int:
    global ASSUME_YES
    try:
        return _main(argv)
    finally:
        ASSUME_YES = False            # --yes はその実行の間だけ


def _main(argv: list = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    global ASSUME_YES
    args = parse_args(argv)
    ASSUME_YES = bool(args.yes)
    cfg = load_settings(REPO_ROOT)
    studio_gpu.configure_devices(cfg.gpu_devices)     # 管理役と同じ GPU で準備する(run_step と gpu_info が見る)
    if args.shortcut:
        if not is_win():
            say("起動アイコンを作るのは Windows だけです。Linux は ./run.sh --open で、準備ができたらブラウザが開きます。")
            return 0
        return 0 if offer_shortcut(Path(cfg.root)) else 1
    if args.refresh_storage:
        return refresh_storage(cfg)
    if args.components_dir:
        cfg.components_dir = args.components_dir
        say(f"エンジンの取り込み先: {cfg.component_dir('h3').parent}(この場所を使い続けるなら studio.local.toml に components_dir = '...' を書いてください)")
    was_lite = edition.is_lite(cfg)
    lite = decide_lite(args, cfg)
    if was_lite and args.full:
        as_full_for_this_run(cfg)
        if not args.no_models:         # 何かを取り込む・入れる・取得する前に、取得の量を見せて聞く(--no-models は何も取らないので聞かない)
            gpu0 = gpu_info()
            vram0 = gpu0[1] if gpu0 else None
            try:
                free0 = shutil.disk_usage(Path(cfg.root)).free / 2**30
            except OSError:
                free0 = None
            only0 = {n.strip() for n in args.only.split(",") if n.strip()}
            keep4 = args.h3_4bit and not args.h3_best and h3_small_eligible(True, False, vram0)
            go = confirm_full_from_lite(plan_full_fetch(full_presence(cfg, args.no_ref), vram0, args.no_ref, only0, keep4), vram0, free0)
            if not go:
                return 0 if go is False else 1      # 利用者の「いいえ」は失敗ではない。端末でなくて確認できなかったときだけ 1
    if lite:
        # ライト版: 動画のエンジンは venv だけここで作り(重みは lite_setup が入れる)、読み上げと同梱 LLM・MV の道具は今までどおり。
        # 画像(sdcpp)と音楽(acecpp)の部品は lite_setup が入れる
        args.only, args.no_models, args.llm = "h3,aivis", True, True
    enabled = [n for n in ORDER if n in cfg.component_names()]
    llm_only, only = split_llm(args.only)
    ups, rest = split_upscale(only)
    if args.agent and "agent" not in ups:
        ups.append("agent")
    if args.only.strip() and not rest:          # 拡大の道具・同梱 LLM だけ(エンジンも MV の道具も触らない)
        selected, want_mv, bad = [], False, []
    else:
        selected, want_mv, bad = parse_only(rest, enabled, args.no_mv)
    if bad:
        say(f"--only に使えない名前があります: {', '.join(bad)}(使えるのは {', '.join(enabled + [MV_NAME, 'llm'] + list(UPSCALE_TARGETS))})")
        return 2
    want_llm = args.llm or llm_only
    models = not args.no_models
    if not args.only.strip() and not args.no_agent and "agent" not in ups and not args.shortcut and not args.refresh_storage:
        from studio.components import agent_installed
        if agent_installed(cfg):
            ups.append("agent")          # 使う設定になっている: 以前の別導入があれば設定を写す(setup_agent)。聞かない
        else:
            say("制作エージェント(YUZU Creator Agent): 会話でスタジオを動かす部品です(コードは同梱、追加のダウンロードはありません。CPU だけ。画面右上の「エージェント」で開く)。")
            if ask_yes("  制作エージェントを使いますか?", default=True):
                ups.append("agent")
    # 制作エージェントを使うなら顔照合の道具も入れる(2026-12-05: エージェントの自動確認は人物の同一性を顔照合の数値に寄せる設計で、
    # 特に縮退(E4B)では LLM の目が当てにならない。CPU だけ・約 280MB なので聞かずに入れる。--no-models でも入る。--only facecheck と同じ経路)
    if "agent" in ups and "facecheck" not in ups and not args.only.strip():
        from studio import facecheck
        if not facecheck.ready(facecheck.python_path(cfg)):
            say(f"顔照合の道具(insightface、CPU、{facecheck.MODEL_SIZE_HINT}): 制作エージェントの品質確認が人物の同一性を数値で確かめるのに使うので、一緒に入れます")
            ups.append("facecheck")
    # 同梱 LLM は RAM と VRAM の両方を見て勧める(recommend_llm_model)。エージェントを入れるときだけ、まだ [llm] model を書いていない PC で 1 回聞く
    # (n と答えたら e4b を書いて、次から聞かない)。小さい PC は E4B のまま = 今までどおり
    want_llm_model = args.llm_model
    if not want_llm_model and "agent" in ups and not args.only.strip() and not local_llm_model_written(Path(cfg.root)):
        ram, gpu = host_ram_gib(), gpu_info()
        key, reason = recommend_llm_model(ram, gpu[1] if gpu else None)
        if key == "e4b":
            say(f"この PC は {reason} なので、エージェントは Gemma 4 E4B で縮退して動きます(基準は 26B A4B = RAM 30GB 以上。縮退では画像の判定は参考扱い、確認の記録は粗い)。")
        else:
            say(f"この PC は {reason} なので、エージェント向けの LLM に {LLM_CHOICES[key]} を勧めます(思考つきでツール呼び出しが正確)。")
            say(f"  ※ 選ぶと、この setup の中で追加のダウンロード {LLM_DOWNLOAD[key]} があります(E4B のままなら追加の取得はありません)。"
                + ("" if models else " --no-models なので今回は取得せず、次の setup で取得します。"))
            if ask_yes(f"  {LLM_CHOICES[key]} を使いますか?(n なら今までの Gemma 4 E4B のまま)", default=True):
                want_llm_model = key
            elif write_local_value(Path(cfg.root) / "studio.local.toml", "[llm]", "model", toml_string("e4b")):
                say("  [llm] model = \"e4b\" を studio.local.toml に書きました(次の setup では聞きません。変えるなら setup --llm-model か studio.local.toml)")
    if want_llm_model:
        if write_local_value(Path(cfg.root) / "studio.local.toml", "[llm]", "model", toml_string(want_llm_model)):
            say(f"  [llm] model = \"{want_llm_model}\" を studio.local.toml に書きました")
            cfg = load_settings(Path(cfg.root))
        want_llm = True
    say(f"対象: {', '.join(selected + ([MV_NAME] if want_mv else []) + (['llm'] if want_llm else []) + [TOOL_LABELS[m] for m in ups])}"
        + ("   [環境だけ。モデルは取得しません]" if not models else ""))

    # 動画のエンジン(h3)の置き場所を変える入れ直しは、前の置き場所に入っていたものと同じものを入れる(置き場所を変える前に確かめる)
    h3_prior = None
    if args.storage.strip() and "h3" in selected and models:
        h3_prior = h3_presence(cfg.component_dir("h3"), h3cache.engine_env(cfg))

    # 重みの置き場所(--storage)。外付けは、確かめてから [storage] を書き、この実行で入れるものの準備を倉庫に向ける。local は終わってから書く
    local_toml = Path(cfg.root) / "studio.local.toml"
    storage_arg = args.storage.strip()
    ext_targets, local_targets = [], []
    try:
        if storage_arg.lower() == "local":
            local_targets = [n for n in selected if n in STORAGE_ENGINES] + (["llm"] if want_llm else [])
            if storage.external_root(cfg) is None:
                say("重みの置き場所: 倉庫(外付け)は決まっていません。いまも内蔵に入れます")
            elif local_targets:
                _set_placement(cfg, local_targets, "local")
                say(f"重みの置き場所: {', '.join(local_targets)} を内蔵に入れ直します(倉庫の重みはそのまま残します)")
        elif storage_arg:
            ext_targets, kept = storage_targets(selected, want_llm, bool(args.only.strip()), cfg)
            for n in kept:
                say(f"  {storage.LABELS.get(n, n)}: 重みがすでに内蔵にあるので、内蔵のまま使います"
                    f"(倉庫に移すには setup --only {n} --storage <フォルダ> で入れ直します)")
            folder = check_storage(storage_arg, ext_targets, ref=not args.no_ref, ace_xl=args.ace_xl)
            if folder is None or not apply_external_storage(cfg, local_toml, folder, ext_targets):
                return 1
    except KeyboardInterrupt:
        return 130
    moved = set(ext_targets) | set(local_targets)       # 置き場所を変えたもの(既存のエンジンでも、新しい場所にキャッシュを作る)

    # 動画のエンジン(h3)に入れるもの(VRAM 28GiB 以上のフル版だけ。標準の構成の 4bit / 最高画質の int8。問いは最大 1 つ)。ほかは今までどおり(None)
    gpu = gpu_info()
    vram_mib = gpu[1] if gpu else None
    h3_tiers = {}

    def h3_tier_for(src: Source) -> Optional[dict]:
        small = h3_small_eligible(models, lite, vram_mib, cfg)
        if not (src.action in ("existing", "present", "clone") and (small or h3_tier_eligible(models, lite, vram_mib, cfg))):
            return None
        if small and was_lite and not args.h3_4bit:       # ライト版から --full で戻す: 今までどおり int8 を入れる(確認で見せた取得のとおり)
            return None
        key = str(src.path)
        if key not in h3_tiers:
            have = h3_presence(src.path, h3cache.engine_env(cfg))
            if small and not have["int8"]:           # キャッシュが無くても、エンジンが bf16 から作って動いている PC(RAM の多い Linux)は「int8 で使っている人」
                have["int8"] = h3cache.int8_usable(src.path, h3cache.engine_env(cfg))
            prior = h3_prior if "h3" in moved else None
            tier = (decide_h3_small(have, prior, args.h3_best, args.h3_4bit, h3config.saved(cfg)["config"]) if small
                    else decide_h3_tier(have, prior, args.h3_best, args.h3_4bit))
            tier["disk_add"] = h3_add_need_gib(selected, {**h3cache.cache_status(src.path, h3cache.engine_env(cfg)), "w4a8": have["w4a8"]}, tier,
                                               ref=not args.no_ref, high48=args.h3_high48)
            say(h3_tier_message(tier, have))
            h3_tiers[key] = tier
        return h3_tiers[key]

    skip_reason = h3_tier_skip_reason(args, models, lite, vram_mib, selected)
    if skip_reason:
        say(skip_reason)
    high48_skip = h3_high48_skip_reason(args, models, lite, vram_mib, selected)
    if high48_skip:
        say(high48_skip)
    elif args.h3_high48:
        h3_have = h3_presence(decide_source("h3", cfg, Path.home(), args.clone_anyway).path, h3cache.engine_env(cfg))
        if h3_high48_needs_4bit(args, h3_have["w4a8"]):
            say(H3_HIGH48_NEEDS_4BIT)
            return 1
    h3_early = h3_tier_for(decide_source("h3", cfg, Path.home(), args.clone_anyway)) if "h3" in selected else None
    try:
        external = any(storage.is_external(n, cfg) for n in selected)
        if selected and not check_prerequisites(selected, models, Path(cfg.root) / cfg.components_dir, ref=not args.no_ref,
                                                external=external, h3_4bit_only=bool(h3_early and not h3_early["int8"]),
                                                h3_best=bool(h3_early and h3_early["int8"] and h3_early["w4a8"]),
                                                h3_light=bool(h3_early and h3_early.get("small") and not h3_early["int8"]),
                                                h3_add=h3_early.get("disk_add") if h3_early else None):
            say("\n足りないものを入れてから、setup をもう一度実行してください。")
            return 1
    except KeyboardInterrupt:
        return 130

    try:
        # 1. 取り込み(すべて先に済ませる。ここは短い)
        if selected:
            say("\n== エンジンの取り込み ==")
        sources = {}
        img_build = None         # 既に入れてあるエンジン(h3image)で、本体のキャッシュを作る手順(作ると答えたときだけ)
        img_env = {}             # h3image の準備に渡す環境変数(動画のエンジンのテキストエンコーダを使うときの H3IMG_TE_DIR)
        h3_build = None          # 既に入れてあるエンジン(h3)で、足りない量子化キャッシュを作る手順(作ると答えたときだけ。走らせるのは 2. で)
        for name in selected:
            src = decide_source(name, cfg, Path.home(), args.clone_anyway)
            if src.action == "home":
                say(f"[{name}] 既に入れてある {COMPS[name].label} が見つかりました: {src.path}")
                if ask_yes(f"  これを使いますか?(studio.local.toml に場所を書きます。取り込みもモデル取得もしません)"):
                    write_local_dir(Path(cfg.root) / "studio.local.toml", name, src.path)
                    src = Source("existing", src.path, f"既存を使います: {src.path}(studio.local.toml に書きました)", False)
            sources[name] = src
            say(f"[{name}] {src.message}")
            tier = h3_tier_for(src) if name == "h3" else None
            if name == "h3" and src.action == "existing" and models:
                if tier is not None and not tier["int8"]:
                    say("  int8 のキャッシュは作りません(軽くて速い(4bit)だけ。足すなら setup --only h3 --h3-best)" if tier.get("small")
                        else "  最高画質の int8 のキャッシュは作りません(標準の構成の 4bit だけ。足すなら setup --h3-best)")
                else:
                    h3_build = plan_existing_h3(src.path, want_ref=not args.no_ref, env=h3cache.engine_env(cfg), moved="h3" in moved)
                    if h3_build is not None:
                        h3_build.env = {**storage_step_env("h3", cfg), **h3_build.env}
            if name == "h3image" and models and src.action in ("existing", "present", "clone"):
                h3_src = sources.get("h3")
                h3_dir = h3_src.path if h3_src is not None and h3_src.action in ("existing", "present") else cfg.component_dir("h3")
                gpu = gpu_info()
                img_env = unify_te(cfg, h3_dir, src.path, Path(cfg.root) / "studio.local.toml", gpu[1] if gpu else None)
            if name == "h3image" and src.action == "existing" and models:
                img_build = plan_existing_h3image(src.path, env=h3imgcache.engine_env(cfg),
                                                  extra_env={**storage.explicit_env("h3image", cfg), **img_env})
                if img_build is not None:
                    img_build.env = {**storage_step_env("h3image", cfg), **img_build.env}
            if src.action == "clone":
                if not git_clone(COMPS[name].url, src.path):
                    return 1
            elif src.action == "download":
                try:
                    install_aivis(src.path)
                except Exception as e:  # noqa: BLE001
                    say(f"失敗しました: AivisSpeech の取得({e})")
                    say("ネットワークを確かめて、setup をもう一度実行してください。")
                    return 1

        # 2. 環境とモデル
        todo = [n for n in selected if sources[n].run_setup and COMPS[n].url]
        if todo or h3_build is not None or img_build is not None:
            say("\n== 環境とモデルの準備 ==")
            if any(n in ("h3image", "ace") for n in todo):
                if not ensure_uv_on_path():
                    say("uv が見つかりません。setup.sh / setup.bat から実行してください(uv を入れます)。")
                    return 1
        for name in todo:
            d = sources[name].path
            say(f"\n[{name}] {COMPS[name].label}")
            if models and COMPS[name].notice:
                say(f"  ※ {COMPS[name].notice}")
            ensure_uv_on_path()
            # h3image の準備には、設定の [components.h3image.env](H3IMG_TE_DIR / H3IMG_STEPS など)も渡す(エンジンの起動と同じ環境で作る)
            extra_env = python312_env() if name == "h3" else {**storage.explicit_env("h3image", cfg), **img_env} if name == "h3image" else {}
            have_venv = (d / ".venv" / ("Scripts/python.exe" if is_win() else "bin/python")).exists()
            tier = h3_tier_for(sources[name]) if name == "h3" else None
            for step in component_steps(name, models=models, ace_xl=args.ace_xl, h3_ref=not args.no_ref, have_venv=have_venv,
                                        h3image_steps=h3imgcache.default_steps(h3imgcache.engine_env(cfg)),
                                        h3_int8=tier["int8"] if tier is not None else True):
                step.env = {**storage_step_env(name, cfg), **step.env}       # 倉庫に置くエンジンは、取得もキャッシュ作りも倉庫に
                step.env.update(extra_env)
                if not run_step(step, d):
                    return 1
        if "h3" in sources:
            ensure_h3_skill(sources["h3"].path)
        if h3_build is not None:
            say(f"\n[h3] {COMPS['h3'].label}(既存のエンジン: {sources['h3'].path})")
            say("  ※ 量子化キャッシュを作ります。数時間かかります(止めても、できあがったキャッシュは次に飛ばします。作りかけの分は最初から作り直します)")
            if not run_step(h3_build, sources["h3"].path):
                return 1
        h3_tier = h3_tier_for(sources["h3"]) if "h3" in sources else None
        if h3_tier is not None and h3_tier["w4a8"]:
            h3_dir = sources["h3"].path
            h3_py = h3_venv_python(h3_dir)
            if h3_py is None:
                say("\n[h3] 4bit の重みを入れるには、先にエンジンの install が要ります(venv がありません)。終わってから setup をもう一度実行してください:")
                say(f"    cd {h3_dir}")
                say("    " + format_command(component_steps("h3", models=False)[0].argv))
                return 1
            # 最高画質を選んだ記録は 4bit の前に(4bit が失敗して再実行すると「4bit を足しますか」の経路になり、最初の選択が失われる)
            if h3_tier["write_best"] and h3config.saved(cfg)["config"] is None:
                if write_local_value(local_toml, "[h3]", "config", toml_string("best")):
                    say("  最高画質を選んだので、[h3] config = \"best\" を studio.local.toml に書きました(設定の「構成」で標準の構成にも切り替えられます)")
            if h3_tier.get("write_light") and h3config.saved(cfg)["config"] is None:       # 同じ理由で、4bit を選んだ記録も先に
                if write_local_value(local_toml, "[h3]", "config", toml_string("light")):
                    say("  [h3] config = \"light\"(軽くて速い(4bit))を studio.local.toml に書きました")
            if not lite_setup.install_h3_4bit(cfg, _lite_tools(), h3_dir, h3cache.prequant_dir(h3_dir, h3cache.engine_env(cfg)),
                                              h3_4bit_step_env(cfg), str(h3_py), want_vae=True, light=bool(h3_tier.get("small"))):
                # fp16 の映像 VAE は 4bit を入れるときは常に(標準の構成はそれを読む。最高画質も入れる人・int8 に足す人も。--h3-best の非対話で
                # int8 の準備が走らなかったとき、fp32 の VAE が無いまま標準の構成が起動して 10GB を取りに行くのも防ぐ。12-12 の監査)
                return 1
        if args.h3_high48 and not high48_skip and "h3" in sources and sources["h3"].action in ("existing", "present", "clone"):
            h3_dir = sources["h3"].path
            h3_py = h3_venv_python(h3_dir)
            if h3_py is None:
                say("\n[h3] 高画質(48GB)の重みを入れるには、先にエンジンの install が要ります(venv がありません)。終わってから setup をもう一度実行してください")
                return 1
            if not lite_setup.install_h3_high48(cfg, _lite_tools(), h3_dir, h3cache.prequant_dir(h3_dir, h3cache.engine_env(cfg)),
                                                h3_4bit_step_env(cfg), str(h3_py)):
                return 1
        if "h3" in sources and models and sources["h3"].action in ("existing", "present", "clone"):
            sweep_h3_leftovers(sources["h3"].path, cfg)

        if img_build is not None:
            say(f"\n[h3image] {COMPS['h3image'].label}(既存のエンジン: {sources['h3image'].path})")
            if not run_step(img_build, sources["h3image"].path):
                return 1

        if want_llm and not prefetch_llm(cfg):
            return 1
        mv_ok = None
        if want_mv:
            mv_ok = setup_mv(cfg, models)
            if not mv_ok:
                return 1
        up_ok = {}
        for method in ups:
            if method == "acemusic":        # 任意の音楽エンジン(同意の印が別: --accept-acemusic-license)
                say(f"\n>>> 音楽のエンジン ACE Music v1 Flash(置き場所 {cfg.component_dir('acemusic')})")
                up_ok[method] = setup_acemusic(cfg, args.accept_acemusic_license)
            else:
                up_ok[method] = setup_upscale(cfg, method, accept_license=args.accept_nvidia_license)
            if not up_ok[method]:
                return 1
        if lite:
            say("\n== ライト版の重みとエンジン ==")
            tools = _lite_tools()
            if not (lite_setup.install_h3_lite(cfg, tools, want_ref=not args.no_ref)
                    and lite_setup.install_sdcpp(cfg, tools, accept_license=args.accept_flux_license)
                    and lite_setup.install_acecpp(cfg, tools)):
                return 1
    except KeyboardInterrupt:
        say("\n中断しました。setup をもう一度実行すると続きから進みます。")
        return 130
    if lite:
        lite_setup.finish(cfg, local_toml, _lite_tools())
    elif was_lite:
        back_to_full(cfg, local_toml, args, models)

    if local_targets and storage.external_root(cfg) is not None:
        # 内蔵に入れ直せた: 以後このエンジンは内蔵から起動する(管理役は「ローカルに入れ直す」の終わりに読み直す)
        _placement_toml(local_toml, local_targets, "local")
        say(f"\n重みの置き場所: {', '.join(local_targets)} は以後、内蔵に置きます(studio.local.toml の [storage.placement] に書きました)")
    print_summary(cfg, selected, mv_ok, up_ok)
    if selected and not ASSUME_YES:     # 道具だけを入れたとき(画面の「入れる」も含む)・画面からの入れ直しは、起動アイコンの確認を出さない
        offer_shortcut(Path(cfg.root))
    return 0


def run_logged(argv: list = None, root: Path = REPO_ROOT) -> int:
    """main を記録つきで走らせる(始まり・終わりの時刻と終了コード、落ちたときはトレースバックも残す)。"""
    open_log(root)
    log_line(f"\n===== setup {time.strftime('%Y-%m-%d %H:%M:%S')}  args: {' '.join(sys.argv[1:] if argv is None else argv)}"
             f"  ({sys.platform}, Python {sys.version.split()[0]}) =====")
    rc = 1
    try:
        rc = main(argv)
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
        raise
    except BaseException:
        log_line(traceback.format_exc().rstrip())
        raise
    finally:
        log_line(f"===== 終わり {time.strftime('%H:%M:%S')}  終了コード {rc} =====")
    return rc


if __name__ == "__main__":
    sys.exit(run_logged())
