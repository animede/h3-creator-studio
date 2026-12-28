# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""管理役が持つ LLM: llama.cpp の llama-server(CUDA 版)で Gemma 4 E4B を動かす。プロンプト強化と作詞に使う。

考え方は ACE-Step-1.5-fast の easy-music(services/local_llm_service.py)を引き継ぐ:
- 最初に使うときに起こす(lazy)。`--fit on --fit-target 1536` で、いま GPU に載っているエンジンの隣の空き VRAM に
  入る分だけ GPU に載せ、残りは CPU で動かす。
- GPU で生成する直前に、GPU を使っている子を止めて VRAM を返す(release_before_gpu)。
- GPU の仕事が走っている(順番を待っている)間は、chat を待たせず、CUDA を隠した CPU 専用の子で動かす(遅くはなる)。
  仕事が無くなって次に使うときに、GPU 版へ戻す(行き来しないよう、仕事が走っても待ってもいないときだけ)。
- 子プロセスは procman で起動するので、管理役が死ねば道連れになる(Linux は PDEATHSIG、Windows は Job Object)。
- 画像・音声を読む(MV の人物の説明と曲の聞き取り)には、投影ファイル(mmproj。Gemma 4 E4B のものは画像と音声の入力を持つ)を付けて起動する。
  あれば常に付け(CPU 専用でも)、無ければ画像・音声を頼まれたときに 1 回だけ取得する。投影ファイルが無くても、テキストの chat は動く。
"""
import asyncio
import base64
import contextlib
import contextvars
import functools
import io
import logging
import os
import platform
import re
import shutil
import sys
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Union

import httpx

from . import procman, storage
from .config import Settings
from .gpu import smi_mib

log = logging.getLogger("studio.llm")

TAG = "b12475"             # Gemma 4 E4B(Q4_0 / UD-Q4_K_XL)で動作確認した llama.cpp のリリース
CUDA_WIN, CUDA_LINUX = "12.4", "12.8"
# 既定の E4B は unsloth の UD-Q4_K_XL(2026-12-21 に ggml-org の Q4_0 から差し替え)。同じ 14 の日本語課題で、Q4_0 は「曲と動画を作って」に
# 5 回とも曲しか呼ばなかったのが、UD-Q4_K_XL は 5 回とも 2 つ呼ぶ。漢字の読みも 7/10 → 8/10。VRAM は約 +0.17GB、生成は約 −6%。
# Q8_0 は UD-Q4_K_XL より良くならなかった(+1.7GB)。知識の誤り(枕草子を芭蕉と答えるなど)は量子化では直らない
MODEL_REPO, MODEL_FILE, MODEL_SIZE_HINT = "unsloth/gemma-4-E4B-it-GGUF", "gemma-4-E4B-it-UD-Q4_K_XL.gguf", "約 5.1GB"
LEGACY_MODEL_FILE = "gemma-4-E4B-it-Q4_0.gguf"   # 3.4.1 までの同梱(ggml-org)。新しいものを取得できない(オフラインなど)ときだけ使う
MMPROJ_REPO = "ggml-org/gemma-4-E4B-it-GGUF"      # 画像・音声を読む投影ファイルは今までどおり ggml-org のもの(UD-Q4_K_XL と組み合わせて画像の説明を確認済み)
MMPROJ_FILE, MMPROJ_SIZE_HINT = "mmproj-gemma-4-E4B-it-Q8_0.gguf", "約 0.56GB"
# 選べるモデル([llm] model)。既定の E4B は今までどおり。26B A4B(MoE、活性 4B)は RAM の大きい PC 向け: エキスパートを CPU 側(RAM 約 11GB)に置き、
# よく使うものだけ VRAM にキャッシュする(MOE_TIERS)。VRAM 8GB 級で 78〜89 t/s、12GB 以上なら全部 GPU で 107〜132 t/s(RTX A4000、2026-12-02 の実測。
# yuzu-creator-agent の docs/llm-validation-20261202.md)。思考(reasoning)を ON にする: ツール呼び出しの精度が上がる(Gemma 4 の公式の勧め)
MODELS = {
    "e4b": {"label": "Gemma 4 E4B", "repo": MODEL_REPO, "file": MODEL_FILE, "size": MODEL_SIZE_HINT,
            "mmproj": MMPROJ_FILE, "mmproj_size": MMPROJ_SIZE_HINT, "mmproj_repo": MMPROJ_REPO, "moe": False, "min_ram_gib": 0, "reasoning": False},
    "12b": {"label": "Gemma 4 12B", "repo": "ggml-org/gemma-4-12B-it-GGUF", "file": "gemma-4-12B-it-Q4_0.gguf", "size": "約 7.2GB",
            "mmproj": "mmproj-gemma-4-12B-it-Q8_0.gguf", "mmproj_size": "約 0.16GB", "moe": False, "min_ram_gib": 0, "reasoning": False},
    "26b-a4b": {"label": "Gemma 4 26B A4B", "repo": "unsloth/gemma-4-26B-A4B-it-GGUF", "file": "gemma-4-26B-A4B-it-UD-IQ3_S.gguf", "size": "約 11.3GB",
                "mmproj": "mmproj-F16.gguf", "mmproj_size": "約 1.2GB", "moe": True, "min_ram_gib": 28, "reasoning": True},
}
# 12B(密、Q4_0 約 7.6GB)は VRAM 8GB 級で E4B より大きく正確(dev.to の実測: 4 ツール 500 問で 12B 485 / E4B 思考あり 435)。思考は要らない(速さ優先)
MOE_MIN_RAM_HINT = "RAM 32GB 以上"
# MoE のモデルの載せ方: (必要な空き VRAM MiB, llama-server の追加の引数, 説明)。上から順に、空きが収まる最初のもの。どれにも収まらなければ CPU 専用。
# 数値は実測(gemma-4-26b-a4b-low-vram-guide: 4GB 級 3.7GB / 6GB 級 6.1GB / 8GB 級 7.8GB / 全部 GPU 12.4GB)に、KV と計算用の余白を足したもの
# まとめ読み(prefill)の単位。エキスパートを RAM に置く級では、まとめ読みのたびに重みを GPU に送るので、単位を大きくして送る回数を減らす
# (2026-12-04 の実測、エージェントの 6,335 トークン: キャッシュ 2.6GB 12.9 → 6.3 秒、キャッシュなし 17.7 → 7.9 秒。docs/llm-26b-tiers-20261204.md)。
# 計算用の領域が約 0.5GB 増える。キャッシュを削って入れると生成が 20〜30% 落ち、ふだんのターン(読み込みは増えた分だけ、生成は毎回)では
# かえって遅くなったので、キャッシュは削らず、VRAM に余裕があるときだけ足す(しきい値 = 使う量 + 約 0.3GB)。
BIG_UBATCH = ["-ub", "2048", "-b", "2048"]
MOE_TIERS = (
    (13500, [], "全部 GPU"),
    (9100, ["-cmoe", "--moe-cache-mib", "3900"] + BIG_UBATCH, "エキスパートは CPU、VRAM に 3.9GB をキャッシュ、まとめ読み 2048"),
    (8800, ["-cmoe", "--moe-cache-mib", "3900"], "エキスパートは CPU、VRAM に 3.9GB をキャッシュ"),
    (7800, ["-cmoe", "--moe-cache-mib", "2600"] + BIG_UBATCH, "エキスパートは CPU、VRAM に 2.6GB をキャッシュ、まとめ読み 2048"),
    (7000, ["-cmoe", "--moe-cache-mib", "2600"], "エキスパートは CPU、VRAM に 2.6GB をキャッシュ"),
    (4700, ["-cmoe", "--moe-cache-mib", "1024", "-ctk", "q8_0", "-ctv", "q8_0"] + BIG_UBATCH, "エキスパートは CPU、VRAM に 1GB をキャッシュ、KV は q8_0、まとめ読み 2048"),
    (4600, ["-cmoe", "--moe-cache-mib", "1024", "-ctk", "q8_0", "-ctv", "q8_0"], "エキスパートは CPU、VRAM に 1GB をキャッシュ、KV は q8_0"),
    (4400, ["-cmoe"] + BIG_UBATCH, "エキスパートは CPU(キャッシュなし)、まとめ読み 2048"),
    (3900, ["-cmoe"], "エキスパートは CPU(キャッシュなし)"),
)
MMPROJ_ON_GPU_MIN_MIB = 7000   # これより小さい級では、投影ファイル(1.2GB)を CPU に置く
# GPU に置いたまま([llm] resident)のときだけ使う級の表。空き VRAM ではなく「LLM に渡してよい量」に収める必要があるので、
# 投影ファイル(mmproj)を GPU に置かないときに実際に使う量(nvidia-smi のプロセスの使用量。文脈 32k。2026-12-17 に RTX PRO 5000 で実測:
# 全部 GPU 12.25GB / キャッシュ 3.9GB 7.54GB(まとめ読み 2048 は 8.07GB)/ キャッシュ 2.6GB 6.24GB(6.77GB)/ キャッシュなし 3.64GB(4.17GB))に
# 0.15GB ほどの余白を足したもの。投影ファイルは、級に MMPROJ_MIB も収まるときだけ GPU に置く(moe_args)。
# 「キャッシュ 1GB + KV q8_0」の級は、同じ実測でキャッシュなしより遅かった(20 t/s 対 43 t/s)ので入れていない。
# resident を使わないときは今までどおり MOE_TIERS(空き VRAM で決める)。
RESIDENT_MOE_TIERS = (
    (12400, [], "全部 GPU"),
    (8200, ["-cmoe", "--moe-cache-mib", "3900"] + BIG_UBATCH, "エキスパートは CPU、VRAM に 3.9GB をキャッシュ、まとめ読み 2048"),
    (7700, ["-cmoe", "--moe-cache-mib", "3900"], "エキスパートは CPU、VRAM に 3.9GB をキャッシュ"),
    (6900, ["-cmoe", "--moe-cache-mib", "2600"] + BIG_UBATCH, "エキスパートは CPU、VRAM に 2.6GB をキャッシュ、まとめ読み 2048"),
    (6400, ["-cmoe", "--moe-cache-mib", "2600"], "エキスパートは CPU、VRAM に 2.6GB をキャッシュ"),
    (4300, ["-cmoe"] + BIG_UBATCH, "エキスパートは CPU(キャッシュなし)、まとめ読み 2048"),
    (3800, ["-cmoe"], "エキスパートは CPU(キャッシュなし)"),
)
MMPROJ_MIB = 1300              # 投影ファイル(mmproj-F16、1.2GB)を GPU に置くときに増える VRAM(実測 1.29GB。RESIDENT_MOE_TIERS の判定に足す)
# 同梱 LLM を GPU に置いたままにする([llm] resident)。生成の間も降ろさず、エンジンには残りの VRAM だけを利用枠として渡す。
# auto のときに LLM が使ってよい VRAM(MiB)を、総 VRAM(MiB)の級で決める(上から順に、総 VRAM がその値以上の最初のもの)。
# 2026-12-17 の開発機の模擬(MV の 1 場面、ライト版の構成): 16GB + キャッシュ 2.6GB(投影は CPU)は動画の損なし、12GB + キャッシュなしは +14%、
# 16GB + キャッシュ 3.9GB(残り 5.5GB)はデコードが 5 倍かかって使えない。
RESIDENT_AUTO_MIB = (
    (40 * 1024, 13700),    # 40GB 以上: 全部 GPU(投影も GPU)
    (22 * 1024, 9500),     # 24GB 級: キャッシュ 3.9GB + まとめ読み(投影も GPU)
    (14 * 1024, 7000),     # 16GB 級: キャッシュ 2.6GB + まとめ読み(投影は CPU)。エンジンには約 8GB が残る
    (10 * 1024, 4400),     # 12GB 級: キャッシュなし + まとめ読み(投影は CPU)。エンジンには約 6.5GB が残る
)
RESIDENT_DENSE_MIB = {"e4b": 5800, "12b": 8700}      # 密なモデルを全部 GPU に載せたときの VRAM(重み + 文脈 32k + 投影。E4B は UD-Q4_K_XL で実測 4.97GB + 余白)
RESIDENT_OTHER_MIB = 1200        # 画面表示・ドライバなど、エンジンにも LLM にも渡せない分(Windows の WDDM で約 1GB)
RESIDENT_MIN_ENGINE_MIB = 6000   # エンジンに最低これだけ残す(ライト版の動画の構成が動く下限。残り 5.5GB ではデコードが 5 倍かかった)
DETAIL_MODEL = "26b-a4b"   # 絵の細かいところまで確かめられるモデル(reads_details)
IMAGE_MAX_SIDE = 1024      # LLM に渡す画像は、長辺をこれまでに縮める
FIT_TARGET_MIB = 1536      # --fit が GPU に残す余白(MiB)
N_CTX = 32768             # 画像 edit のプロンプト強化が 1 万トークンを超えるので 8192 では足りず、制作エージェント(26B は固定部分だけで約 1 万)には 16384 でも狭かった。
                          # Gemma 4 は大半の層が窓つきの注意なので、16k → 32k の VRAM は E4B +0.27GB、26B A4B +0.34GB(2026-12-04、docs/llm-26b-tiers-20261204.md)
HEALTH_TIMEOUT_S = 300     # 初回はモデルの読み込みに時間がかかる
REQUEST_TIMEOUT_S = 600    # CPU に溢れた分の推論は遅い
SESSION_WAIT_S = 300       # release_before_gpu が、使用中の chat の終わりを待つ最長
SETTLE_S = 2.5             # GPU 版を止めたあと、nvidia-smi の監視(2 秒おき)が空きを反映するのを待つ
# ジョブの中(作詞・台本など、GPU の仕事の下ごしらえ)からの LLM 呼び出しの印。RAM の少ない PC でも、これは待たせない(自分の仕事なので待つと止まる)。
IN_JOB: contextvars.ContextVar = contextvars.ContextVar("llm_in_job", default=False)
GPU_WAIT_MAX_S = 20 * 60     # RAM の少ない PC で、GPU の仕事が終わるのを待つ上限。超えたら従来どおり CPU 専用で起こす
CPU_ONLY_ENV = {"CUDA_VISIBLE_DEVICES": "-1"}   # CPU 専用で起動するときは、GPU を見せない(CUDA の文脈も作らせない)。空文字は Windows で未設定と同じ扱いになることがあるので -1

# Gemma 4 の思考チャネル / <think> ブロック(念のため両方除去)
THOUGHT_RE = re.compile(r"<\|channel>thought\n.*?<channel\|>\s*|<think>.*?</think>\s*", flags=re.DOTALL)


class LlmError(Exception):
    """LLM が使えない・失敗した。message は利用者向けの日本語。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ---- 設定の読み取り ----

def parse_gpu_setting(value) -> Union[str, int]:
    """[llm] gpu の値を "auto" / "off" / "all" / 層数(int)にそろえる。読めなければ auto。"""
    v = str(value).strip().lower()
    if v in ("off", "false", "no", "cpu", "0"):
        return "off"
    if v in ("", "auto", "on", "true"):
        return "auto"
    if v == "all":
        return "all"
    if v.isdigit():
        return int(v)
    log.warning("[llm] gpu = %r は読めません。auto として扱います", value)
    return "auto"


def use_gpu(mode, plat: str = None, machine: str = None, free_mib: Callable = None) -> bool:
    """CUDA 版を使うか。auto は x64 の Windows / Linux で nvidia-smi が見えるとき。"""
    if mode == "off":
        return False
    plat, machine = plat or sys.platform, (machine or platform.machine()).lower()
    if machine not in ("x86_64", "amd64") or not (plat == "win32" or plat.startswith("linux")):
        return False
    if mode == "auto":
        return (free_mib or smi_mib)("free") is not None
    return True


def release_asset(gpu: bool, tag: str = TAG, plat: str = None, machine: str = None) -> Optional[tuple]:
    """(アーカイブ名, llama-server の名前, cudart アーカイブ名 or None)。未対応のプラットフォームは None。"""
    plat, machine = plat or sys.platform, (machine or platform.machine()).lower()
    x64, arm = machine in ("x86_64", "amd64"), machine in ("aarch64", "arm64")
    if plat.startswith("linux"):
        if gpu and x64:
            return (f"llama-{tag}-bin-ubuntu-cuda-{CUDA_LINUX}-x64.tar.gz", "llama-server",
                    f"cudart-llama-{tag}-bin-ubuntu-cuda-{CUDA_LINUX}-x64.tar.gz")
        if x64 or arm:
            return f"llama-{tag}-bin-ubuntu-{'x64' if x64 else 'arm64'}.tar.gz", "llama-server", None
    elif plat == "win32":
        if gpu and x64:
            return (f"llama-{tag}-bin-win-cuda-{CUDA_WIN}-x64.zip", "llama-server.exe",
                    f"cudart-llama-bin-win-cuda-{CUDA_WIN}-x64.zip")
        if x64 or arm:
            return f"llama-{tag}-bin-win-cpu-{'x64' if x64 else 'arm64'}.zip", "llama-server.exe", None
    return None


# ---- llama-server の取得 ----

def extract_archive(archive: Path, dest_dir: Path) -> None:
    """zip / tar.gz を dest_dir に展開し、1 段のディレクトリに入っていれば中身を持ち上げる(.so / .dll は exe と同じ場所に要る)。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    before = set(os.listdir(dest_dir))
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(dest_dir)
    else:
        with tarfile.open(archive, mode="r:gz") as t:
            try:
                t.extractall(dest_dir, filter="data")
            except TypeError:      # filter 引数が無い古い Python
                t.extractall(dest_dir)
    added = [x for x in os.listdir(dest_dir) if x not in before]
    if len(added) == 1 and (dest_dir / added[0]).is_dir():
        sub = dest_dir / added[0]
        for item in os.listdir(sub):
            if not (dest_dir / item).exists():
                shutil.move(str(sub / item), str(dest_dir / item))
        shutil.rmtree(sub, ignore_errors=True)


# 取得の進み具合: progress(取得済みのバイト数, 全体のバイト数 or None)。初回の強化などで LLM を黙って数 GB 取得していて、
# 止まったように見えた(2026-11-28)ので、画面(エンジンの欄・見出し・強化の説明)に出す
Progress = Callable[[int, Optional[int]], None]


def http_fetch(url: str, dest: Path, progress: Optional[Progress] = None) -> None:
    """url を dest へ取得する(0.8GB 級なのでメモリに載せず、ファイルへ流す)。"""
    log.info("取得しています: %s", url)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60.0, read=600.0)) as r:
        r.raise_for_status()
        total = int(r.headers["content-length"]) if r.headers.get("content-length", "").isdigit() else None
        done = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
    tmp.replace(dest)


def hf_progress_class(progress: Progress):
    """hf_hub_download の tqdm_class に渡す、進み具合を progress に知らせるバー(管理役の画面には何も出さない)。
    Xet の取得はバーを 2 本(受信・書き込み)作るので、多い方を知らせる(どちらも増える一方なので、数字が戻らない)。"""
    from huggingface_hub.utils import tqdm as hf_tqdm
    bars: dict = {}

    class _Reporting(hf_tqdm):
        def __init__(self, *args, **kwargs):
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)
            bars[id(self)] = kwargs.get("initial") or 0

        def update(self, n=1):
            bars[id(self)] = bars.get(id(self), 0) + (n or 0)
            progress(max(bars.values()), self.total)
            return super().update(n)

    return _Reporting


def install_binary(dest_dir: Path, gpu: bool, fetch: Callable = http_fetch, tag: str = TAG) -> Path:
    """GitHub Releases の固定タグから llama-server(GPU なら CUDA 版 + cudart)を取得して dest_dir に展開する。"""
    asset = release_asset(gpu, tag)
    if asset is None:
        raise LlmError(f"この環境({sys.platform}/{platform.machine()})用の llama-server がありません。"
                       "studio.local.toml の [llm] llama_server に実行ファイルのパスを書いてください")
    name, exe_name, cudart = asset
    base = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/"
    dl = dest_dir / "_download"
    dl.mkdir(parents=True, exist_ok=True)
    try:
        for archive in [name] + ([cudart] if cudart else []):
            fetch(base + archive, dl / archive)
            extract_archive(dl / archive, dest_dir)
    finally:
        shutil.rmtree(dl, ignore_errors=True)
    exe = dest_dir / exe_name
    if not exe.exists():
        raise LlmError(f"展開しても {exe} がありません(アーカイブの構成が変わったかもしれません)")
    if sys.platform != "win32":
        exe.chmod(exe.stat().st_mode | 0o111)
    log.info("llama-server を用意しました: %s(%s)", exe, "CUDA" if gpu else "CPU")
    return exe


def binary_dir(tools_dir: Path, gpu: bool) -> Path:
    return tools_dir / (TAG + ("-cuda" if gpu else ""))


def find_binary(cfg: Settings, gpu: bool) -> Optional[Path]:
    """[llm] llama_server → tools_dir 内 → (CPU 版のみ)PATH の順。無ければ None。上書きがあるのに無いときは LlmError。"""
    override = str(cfg.llm["llama_server"]).strip()
    if override:
        p = Path(override).expanduser()
        if not p.is_file():
            raise LlmError(f"[llm] llama_server のファイルがありません: {p}")
        return p
    local = binary_dir(tools_dir_of(cfg), gpu) / ("llama-server.exe" if sys.platform == "win32" else "llama-server")
    if local.is_file():
        return local
    found = None if gpu else shutil.which("llama-server")     # PATH の llama-server は CPU 版かもしれないので GPU では使わない
    return Path(found) if found else None


# ---- モデルの取得 ----

def tools_dir_of(cfg: Settings) -> Path:
    """llama-server と GGUF の置き場所。外付けに置いた([storage.placement] llm = "external")ときは <倉庫>/llm(studio/storage.py)。"""
    ext = storage.llm_dir(cfg)
    if ext is not None:
        return ext
    p = Path(str(cfg.llm["tools_dir"])).expanduser()
    return p if p.is_absolute() else cfg.root / p


def model_of(cfg: Settings) -> dict:
    """[llm] model で選んだモデル(MODELS の 1 つ + "key")。知らない名前は LlmError。[llm] reasoning = on / off で思考の既定を上書きできる(auto = モデルの既定)。"""
    key = str(cfg.llm.get("model") or "e4b").strip().lower()
    if key not in MODELS:
        raise LlmError(f"[llm] model = {key!r} は知らないモデルです(選べるのは {', '.join(MODELS)})")
    out = {**MODELS[key], "key": key, "ctx": int(cfg.llm.get("ctx") or N_CTX)}
    want = str(cfg.llm.get("reasoning") or "auto").strip().lower()
    if want in ("on", "off"):
        out["reasoning"] = want == "on"
    return out


def moe_args(free_mib: Optional[int], mmproj: bool = False, resident: bool = False) -> Optional[list]:
    """MoE のモデル(26B A4B)を GPU で動かすときの追加の引数(MOE_TIERS)。空き VRAM が分からなければ全部 GPU。どの級にも収まらなければ None(CPU 専用)。
    小さい級で投影ファイルを付けるときは、投影を CPU に置く(1.2GB を VRAM から外す)。
    resident(GPU に置いたまま、free_mib = LLM に渡してよい量)のときは RESIDENT_MOE_TIERS で、投影は級に MMPROJ_MIB も収まるときだけ GPU に置く。"""
    tiers = RESIDENT_MOE_TIERS if resident else MOE_TIERS
    if free_mib is None:
        return list(tiers[0][1])
    for need, args, _ in tiers:
        if free_mib >= need:
            out = list(args)
            if mmproj and (free_mib < need + MMPROJ_MIB if resident else need < MMPROJ_ON_GPU_MIN_MIB):
                out += ["--no-mmproj-offload"]
            return out
    return None


def parse_resident(value) -> Optional[Union[str, int]]:
    """[llm] resident の値。off / 空 → None(今までどおり)。auto / on → "auto"(総 VRAM の級で決める)。数 → LLM が使ってよい VRAM(GiB → MiB)。"""
    v = str(value if value is not None else "off").strip().lower()
    if v in ("", "off", "false", "no", "0"):
        return None
    if v in ("auto", "on", "true", "yes"):
        return "auto"
    try:
        return int(float(v) * 1024)
    except ValueError:
        log.warning("[llm] resident = %r は読めません(off / auto / GiB の数)。off として扱います", value)
        return None


def resident_budget_mib(setting, total_mib: Optional[int], model: dict) -> tuple:
    """LLM を GPU に置いたままにするとき、LLM が使ってよい VRAM(MiB)。(MiB, None) か (None, 断る理由)。
    auto は RESIDENT_AUTO_MIB(MoE)か RESIDENT_DENSE_MIB(密なモデル)。数で指定されたらそれ。どちらも、エンジンに RESIDENT_MIN_ENGINE_MIB が残らなければ断る。"""
    if setting is None:
        return None, None
    if not total_mib:
        return None, "総 VRAM が分からない(nvidia-smi が無い)ので、LLM を GPU に置いたままにはしません"
    if setting == "auto":
        if model.get("moe"):
            budget = next((mib for floor, mib in RESIDENT_AUTO_MIB if total_mib >= floor), None)
        else:
            budget = RESIDENT_DENSE_MIB.get(model.get("key"))
        if budget is None:
            return None, f"{model['label']} を GPU に置いたままにするには総 VRAM が足りません({total_mib // 1024}GiB)"
    else:
        budget = int(setting)
    left = total_mib - RESIDENT_OTHER_MIB - budget
    if left < RESIDENT_MIN_ENGINE_MIB:
        hint = "" if model.get("moe") else "(26B A4B は VRAM を小さく抑えられます: [llm] model = \"26b-a4b\")"
        return None, (f"{model['label']} に VRAM {budget / 1024:.1f}GiB を渡すと、エンジンに {max(0, left) / 1024:.1f}GiB しか残らないので"
                      f"(最低 {RESIDENT_MIN_ENGINE_MIB / 1024:.0f}GiB)、GPU に置いたままにはしません{hint}")
    return budget, None


def moe_tier_label(free_mib: Optional[int], resident: bool = False) -> str:
    tiers = RESIDENT_MOE_TIERS if resident else MOE_TIERS
    if free_mib is None:
        return tiers[0][2]
    return next((label for need, _, label in tiers if free_mib >= need), "CPU 専用")


def find_gguf(cfg: Settings) -> Optional[Path]:
    """[llm] gguf → tools_dir の順。無ければ None(取得する)。3.4.1 までの E4B(Q4_0)は find_legacy_gguf で、取得できないときだけ使う。"""
    override = str(cfg.llm["gguf"]).strip()
    if override:
        p = Path(override).expanduser()
        if not p.is_file():
            raise LlmError(f"[llm] gguf のファイルがありません: {p}")
        return p
    p = tools_dir_of(cfg) / model_of(cfg)["file"]
    return p if p.is_file() else None


def find_legacy_gguf(cfg: Settings) -> Optional[Path]:
    """3.4.1 までの同梱 E4B(Q4_0)。tools_dir → 他のエンジンがすでに持っているコピー(ACE の easy-music、h3 の models/llm)の順。
    E4B を選んでいて、新しい UD-Q4_K_XL を取得できなかった(オフラインなど)ときの代わり。無ければ None。"""
    if model_of(cfg)["key"] != "e4b":
        return None
    for p in (tools_dir_of(cfg) / LEGACY_MODEL_FILE, cfg.component_dir("ace") / "easy-music" / "models" / LEGACY_MODEL_FILE,
              cfg.component_dir("h3") / "models" / "llm" / LEGACY_MODEL_FILE):
        if p.is_file():
            return p
    return None


def find_mmproj(cfg: Settings, gguf: Optional[Path] = None) -> Optional[Path]:
    """画像・音声を読む投影ファイル。[llm] mmproj → 見つかった GGUF の隣 → tools_dir の順。無ければ None(無くてもテキストの chat は動く)。
    [llm] mmproj のファイルが無いときは LlmError(find_gguf と同じ。起動では画像・音声を読めないだけにして、テキストの chat は続ける)。"""
    override = str(cfg.llm["mmproj"]).strip()
    if override:
        p = Path(override).expanduser()
        if not p.is_file():
            raise LlmError(f"[llm] mmproj のファイルがありません: {p}")
        return p
    if gguf is None:
        try:
            gguf = find_gguf(cfg) or find_legacy_gguf(cfg)
        except LlmError:
            gguf = None
    name = model_of(cfg)["mmproj"]
    for d in ((gguf.parent,) if gguf else ()) + (tools_dir_of(cfg),):
        if (d / name).is_file():
            return d / name
    return None


def _download(cfg: Settings, filename: str, hint: str, setting: str, progress: Optional[Progress] = None, repo: str = MODEL_REPO) -> Path:
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        raise LlmError("huggingface_hub がありません。`pip install huggingface_hub` するか、"
                       f"studio.local.toml の [llm] {setting} にファイルのパスを書いてください")
    dest = tools_dir_of(cfg)
    dest.mkdir(parents=True, exist_ok=True)
    log.info("モデルを取得しています: %s/%s(%s)", repo, filename, hint)
    extra = {"tqdm_class": hf_progress_class(progress)} if progress is not None else {}
    return Path(hf_hub_download(repo_id=repo, filename=filename, local_dir=str(dest), **extra))


def download_model(cfg: Settings, progress: Optional[Progress] = None) -> Path:
    m = model_of(cfg)
    return _download(cfg, m["file"], m["size"], "gguf", progress, m["repo"])


def download_mmproj(cfg: Settings, progress: Optional[Progress] = None) -> Path:
    m = model_of(cfg)
    return _download(cfg, m["mmproj"], m["mmproj_size"], "mmproj", progress, m.get("mmproj_repo") or m["repo"])


def host_ram_gib() -> Optional[float]:
    try:
        import psutil
        return psutil.virtual_memory().total / 2**30
    except Exception:  # noqa: BLE001
        return None


def _answer_text(choice: dict) -> str:
    return THOUGHT_RE.sub("", choice["message"]["content"]).strip()


def _yes_minus_no(choice: dict) -> float:
    top = choice["logprobs"]["content"][0]["top_logprobs"]
    p = lambda word: max((x["logprob"] for x in top if x["token"].strip().lower() == word), default=-20.0)
    return p("yes") - p("no")


def shrink_image(data: bytes, mime: str, max_side: int = IMAGE_MAX_SIDE) -> tuple:
    """LLM に渡す画像を整える: (バイト列, MIME)。長辺が max_side を超えるときは縮め、llama.cpp が読めない形式(WebP など)・透明つき・
    向きの印つきの画像は JPEG にし直す(透明は白で埋める)。小さな RGB の PNG / JPEG はそのまま。Pillow が無い・読めないときも、そのまま返す。"""
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as im:
            fmt, (w, h), turned = (im.format or "").upper(), im.size, im.getexif().get(0x0112, 1) != 1
            if fmt in ("PNG", "JPEG") and im.mode in ("RGB", "L") and max(w, h) <= max_side and not turned:
                return data, "image/png" if fmt == "PNG" else "image/jpeg"
            im = ImageOps.exif_transpose(im)
            if max(im.size) > max_side:
                k = max_side / max(im.size)
                im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                flat = Image.new("RGB", im.size, (255, 255, 255))
                flat.paste(im, mask=im.getchannel("A"))
                im = flat
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=90)
            return buf.getvalue(), "image/jpeg"
    except Exception:  # noqa: BLE001  Pillow が無い・画像として読めない: そのまま渡す(LLM が断れば、その理由が出る)
        return data, mime


def build_command(exe: Path, gguf: Path, port: int, gpu: bool, mode, cpu_only: bool = False, mmproj: Optional[Path] = None,
                  model: Optional[dict] = None, free_mib: Optional[int] = None, slot_dir: Optional[Path] = None,
                  resident_mib: Optional[int] = None) -> list:
    """cpu_only: CUDA 版の llama-server を、GPU に 1 層も載せずに起動する(環境変数 CPU_ONLY_ENV と組み合わせる)。
    mmproj: 画像・音声を読む投影ファイル(あれば付ける。CPU 専用でも付ける)。
    model: MODELS の 1 つ(無ければ E4B)。MoE のモデルは --fit でなく MOE_TIERS で載せ方を決める(free_mib = 空き VRAM)。思考は model["reasoning"]。
    resident_mib: GPU に置いたままにするときに LLM が使ってよい VRAM。MoE はその中に収まる級(RESIDENT_MOE_TIERS。空き VRAM ではなく)、密なモデルは全部 GPU(--fit は使わない)。"""
    model = model or MODELS["e4b"]
    if resident_mib is not None:
        free_mib = resident_mib
    cmd = [str(exe), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(port), "-c", str(model.get("ctx") or N_CTX),
           "-np", "1",                             # 1 件ずつ答える。枠が 4 つ(既定)だと文脈を分け合い、重なった問い合わせの合計が超えると全部失敗する(2026-12-26)
           "-t", str(max(4, (os.cpu_count() or 8) // 2)), "--reasoning", "on" if model.get("reasoning") else "off",
           "--reasoning-format", "auto"]            # 思考は reasoning_content に分け、content には答えだけ(要求ごとに enable_thinking で思考を足されても崩れない)
    if mmproj:
        cmd += ["--mmproj", str(mmproj)]
    if slot_dir:
        cmd += ["--slot-save-path", str(slot_dir)]      # KV キャッシュの保存と復元(止める前に保存し、起動したら戻す)
    if gpu and cpu_only:
        cmd += ["-ngl", "0", "--fit", "off"]
    elif gpu and model.get("moe"):
        extra = moe_args(free_mib, mmproj is not None, resident=resident_mib is not None)
        if extra is None:                            # どの級にも収まらない: CPU 専用と同じ(VRAM を使わない)
            cmd += ["-ngl", "0", "--fit", "off"]
        else:
            cmd += ["-fa", "on", "-ngl", "99", "--fit", "off"] + extra
    elif gpu and resident_mib is not None:
        cmd += ["-ngl", "99", "--fit", "off"]
    elif gpu:
        if mode == "auto":     # 空き VRAM に入る層数だけ GPU へ(他のエンジンが載っていても共存できる)
            cmd += ["--fit", "on", "--fit-target", str(FIT_TARGET_MIB)]
        else:
            cmd += ["-ngl", str(mode), "--fit", "off"]
    return cmd


@dataclass
class LlmSpec:
    """procman.start が読む、ComponentSpec と同じ形の最小限。"""
    dir: Path
    port: int
    cmd: list
    name: str = "llm"
    label: str = "LLM(Gemma 4 E4B)"
    extra_env: dict = field(default_factory=dict)
    env_add: dict = field(default_factory=dict)       # 起動のたびに決まる環境変数(CPU 専用なら CUDA を隠す)

    def build_command(self, d) -> list:
        return self.cmd

    def env(self, d, p) -> dict:
        return dict(self.env_add)


SLOT_MIN_TOKENS = 512           # これより短い読み込みは保存しない(保存しても得が無い)


def kv_slot_name(gguf: Path, cmd: list) -> str:
    """KV キャッシュの保存ファイルの名前。モデル・文脈長・KV の型が同じときだけ戻せるので、名前に入れる(級をまたいでも型が同じなら戻せる)。"""
    ctx = cmd[cmd.index("-c") + 1] if "-c" in cmd else "0"
    kv = cmd[cmd.index("-ctk") + 1] if "-ctk" in cmd else "f16"
    return f"{gguf.stem}-c{ctx}-{kv}.bin"


KEEP_GPU_MIN_MIB = 64 * 1024     # 総 VRAM がこれ以上なら、生成中も LLM を GPU に置いたまま(エンジンと同居しても足りる。PRO 6000 の 96GB など)


def keeps_gpu(cfg: Settings, total_mib: Optional[int] = None) -> bool:
    """生成(GPU の仕事)の間も、同梱 LLM を GPU に置いたままにするか。[llm] keep_gpu = on / off で固定、auto は総 VRAM で決める。
    2026-12-04: 96GB の PC でも画像の生成のたびに LLM を CPU に逃がし、エージェントの 1 回の返事に 84 秒(GPU なら 3 秒)かかった。"""
    value = str(cfg.llm.get("keep_gpu") or "auto").strip().lower()
    if value in ("on", "true", "yes", "1"):
        return True
    if value in ("off", "false", "no", "0"):
        return False
    total = total_mib if total_mib is not None else smi_mib("total")
    return bool(total and total >= KEEP_GPU_MIN_MIB)


class Llm:
    """llama-server の子プロセス 1 つ。busy() が True の間(GPU の仕事が走っている・待っている間)は、CPU 専用で動かす(待たせない)。"""

    def __init__(self, cfg: Settings, busy: Callable[[], bool] = lambda: False, transport=None,
                 poll_s: float = 0.5, settle_s: float = SETTLE_S):
        self.cfg, self.busy, self.transport = cfg, busy, transport
        self.port, self.mode = cfg.llm_port, parse_gpu_setting(cfg.llm["gpu"])
        self.poll_s, self.settle_s = poll_s, settle_s
        self.starts = 0
        self._proc: Optional[procman.Proc] = None
        self._external = False        # 同じポートで、すでに別の llama-server が動いていた
        self._gpu = False             # いまの子プロセスが GPU を使っているか(VRAM を持っているか)
        self._cpu_only = False        # いまの子プロセスは CUDA 版を、GPU を隠して起動したもの(VRAM を持たない)
        self._with_projector = False        # いまの子プロセスは、投影ファイル(--mmproj)つきで起動したもの(画像・音声を読める)
        self._projector_failed = False      # 投影ファイルつきでは起動できなかった(なしで起動し直した)。画像・音声のたびに起動し直しを繰り返さない
        self._releasing = False       # release_before_gpu が GPU 版を止めようとしている(止まるまで、新しい chat は入れない)
        self._starting = False
        self._error: Optional[str] = None
        self._users = 0               # chat / 強化の最中の数(release_before_gpu はこれが 0 になるのを待つ)
        # RAM の少ない PC(main が [gpu] free_cpu_engines と同じ規則で入れる)。GPU の仕事中に来た「ジョブ以外」の呼び出しは、CPU 専用で
        # 起こさず、仕事が終わるまで待つ(2026-12-05: RAM 16GB・VRAM 8GB で、生成中に起こした CPU 専用の E4B(RSS 6.3GB)が sd-server の
        # テキストエンコーダの RAM を奪い、画像生成が「RAM graph capacity exceeded」で失敗した)
        self.low_ram = False
        self._waiting = 0             # GPU の仕事が終わるのを待っている呼び出しの数(panel の waiting_gpu)
        self._download: Optional[dict] = None   # 取得中なら {what: binary / model / mmproj, done, total}(画面に進み具合を出す)
        self._start_lock = asyncio.Lock()
        self._keep_gpu: Optional[bool] = None      # keeps_gpu の結果(総 VRAM は変わらないので 1 回だけ調べる)
        self._slot_name: Optional[str] = None      # いまの子プロセスの KV キャッシュの保存ファイル名(None = 保存しない)
        self.resident_mib: Optional[int] = None    # GPU に置いたままにするときに使ってよい VRAM([llm] resident。configure_resident が決める。None = 今までどおり)
        self.kv_restored = 0                       # 最後の起動で戻せた KV のトークン数(画面・検査用)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def resident(self) -> bool:
        return self.resident_mib is not None

    def configure_resident(self, total_mib: Optional[int]) -> Optional[str]:
        """[llm] resident を読み、LLM を GPU に置いたままにできるか決める(起動時に 1 回)。できなければ理由を返す(今までどおり動く)。"""
        setting = parse_resident(self.cfg.llm.get("resident"))
        if setting is None:
            return None
        try:
            model = model_of(self.cfg)
        except LlmError as e:
            return e.message
        if not use_gpu(self.mode):
            return "GPU を使わない設定([llm] gpu = off か nvidia-smi が無い)なので、LLM を GPU に置いたままにはしません"
        ram = host_ram_gib()
        if model["min_ram_gib"] and ram is not None and ram < model["min_ram_gib"]:
            return f"{model['label']} は {MOE_MIN_RAM_HINT} の PC 向けです(この PC は {ram:.0f}GB)。GPU に置いたままにはしません"
        budget, why = resident_budget_mib(setting, total_mib, model)
        if budget is None:
            return why
        self.resident_mib = budget
        self._keep_gpu = True
        return None

    def running(self) -> bool:
        return self._external or (self._proc is not None and procman.is_alive(self._proc))

    async def _healthy(self, timeout: float = 2.0) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as c:
                return (await c.get(self.base_url + "/health")).status_code == 200
        except httpx.HTTPError:
            return False

    # ---- 起動と停止 ----

    async def wait_for_gpu_work(self) -> None:
        """RAM の少ない PC で、GPU の仕事が走っている(待っている)間は、ジョブ以外の呼び出しをここで待たせる。
        ジョブの中(IN_JOB)からは待たない。上限(GPU_WAIT_MAX_S)を超えたら、従来どおり CPU 専用で起こす側に進む。"""
        if not self.low_ram or IN_JOB.get() or not self.busy():
            return
        self._waiting += 1
        waited = 0.0
        try:
            log.info("LLM: GPU の仕事が終わるまで待ちます(RAM の少ない PC では、生成中に CPU 専用の LLM を起こさない)")
            while self.busy() and waited < GPU_WAIT_MAX_S:
                await asyncio.sleep(self.poll_s)
                waited += self.poll_s
            if self.busy():
                log.warning("LLM: GPU の仕事が %d 秒たっても終わらないので、CPU 専用で起こします", int(waited))
        finally:
            self._waiting -= 1

    async def ensure_running(self, projector: bool = False) -> str:
        """llama-server を使える状態にして、base URL を返す。起動に失敗したら LlmError。
        projector: 画像・音声を読むために呼ぶ。投影ファイル無しで起動した自分の子プロセスは、他に使っている chat が無ければ、投影ファイルつきで起動し直す。"""
        await self.wait_for_gpu_work()      # 待っている間は使用中に数えない(RAM の少ない PC で、runner が待機中の子を止められる)
        while self._releasing:              # GPU 版を止めている最中は、止まるまで待つ(2026-12-05: 止まりかけの子を「生きている」と見て base_url を返し、
            await asyncio.sleep(self.poll_s)   # /api/llm/ensure の model が空になってエージェントの確認が失敗した)
        async with self._start_lock:
            if self._proc is not None and not procman.is_alive(self._proc):
                self._proc = None
            if self.running() and await self._healthy():
                if self._cpu_only and await self._should_return_to_gpu():
                    log.info("LLM: GPU の仕事が無いので、CPU 専用の llama-server を GPU 版に戻します")
                elif projector and self._lacks_projector():
                    log.info("LLM: 画像・音声を読むため、投影ファイルつきで llama-server を起動し直します")
                else:
                    return self.base_url
                await self.stop()
            elif self._proc is not None:
                await self.stop()             # 生きているのに応答しない
            elif await self._healthy():
                log.info("ポート %d で llama-server が既に動いているので、それを使います(停止はしません)", self.port)
                self._external, self._cpu_only = True, False
                return self.base_url
            self._external, self._error, self._starting = False, None, True
            try:
                await self._start()
            except LlmError as e:
                self._error = e.message
                raise
            finally:
                self._starting = False
            return self.base_url

    async def keeps_gpu(self) -> bool:
        if self.resident:
            return True
        if self._keep_gpu is None:
            self._keep_gpu = await asyncio.to_thread(keeps_gpu, self.cfg) if await asyncio.to_thread(use_gpu, self.mode) else False
            if self._keep_gpu:
                log.info("LLM: VRAM に余裕があるので、生成の間も GPU に置いたままにします([llm] keep_gpu)")
        return self._keep_gpu

    async def _should_return_to_gpu(self) -> bool:
        """CPU 専用で動いている子を、GPU 版に戻してよいか。GPU の仕事が走っても待ってもいなくて(VRAM に余裕がある PC なら走っていても)、
        他に使っている chat が無いときだけ。"""
        if self._external or self._proc is None or self._releasing or self._users > 1:
            return False
        if self.busy() and not await self.keeps_gpu():
            return False
        return await asyncio.to_thread(use_gpu, self.mode)

    def _lacks_projector(self) -> bool:
        """自分の子プロセスが投影ファイル無しで動いていて、いまは投影ファイルがあり、起動し直しても他の chat を切らないか。"""
        if self._external or self._proc is None or self._with_projector or self._projector_failed or self._releasing or self._users > 1:
            return False
        try:
            return find_mmproj(self.cfg) is not None
        except LlmError:
            return False

    def _reporter(self, what: str) -> Progress:
        """取得の進み具合を self._download に書く関数(取得はスレッドで走り、画面は /api/status で読む)。"""
        self._download = {"what": what, "done": 0, "total": None}

        def report(done: int, total: Optional[int]) -> None:
            self._download = {"what": what, "done": int(done), "total": int(total) if total else None}
        return report

    async def _start(self) -> None:
        gpu = await asyncio.to_thread(use_gpu, self.mode)
        # GPU の仕事が走っている(待っている)間は、GPU を隠して CPU だけで動かす(VRAM に余裕がある PC では GPU のまま)
        cpu_only = gpu and bool(self.busy()) and not await self.keeps_gpu()      # GPU に置いたまま(resident)なら、いつも GPU
        model = model_of(self.cfg)
        ram = host_ram_gib()
        if model["min_ram_gib"] and ram is not None and ram < model["min_ram_gib"]:
            raise LlmError(f"[llm] model = {model['key']}({model['label']})は {MOE_MIN_RAM_HINT} の PC 向けです(この PC は {ram:.0f}GB)。"
                           "studio.local.toml の [llm] model を \"e4b\" に戻してください")
        offline = storage.offline_message("llm", self.cfg)
        if offline and (find_binary(self.cfg, gpu) is None or find_gguf(self.cfg) is None):
            # 外付けに置いていて外れている: 取得し直さない(つながっていない場所に取りに行くと、内蔵の空きを使ってしまう)
            raise LlmError(offline)
        try:
            exe = find_binary(self.cfg, gpu)
            if exe is None:
                fetch = functools.partial(http_fetch, progress=self._reporter("binary"))
                exe = await asyncio.to_thread(install_binary, binary_dir(tools_dir_of(self.cfg), gpu), gpu, fetch)
            gguf = find_gguf(self.cfg)
            if gguf is None:
                try:
                    gguf = await asyncio.to_thread(download_model, self.cfg, self._reporter("model"))
                except Exception as e:  # noqa: BLE001  取得できない: 3.4.1 までの E4B(Q4_0)があれば、それで動かす
                    gguf = find_legacy_gguf(self.cfg)
                    if gguf is None:
                        raise
                    log.warning("新しい E4B(%s)を取得できなかったので、今までの %s で動かします: %s", MODEL_FILE, gguf, e)
        except LlmError:
            raise
        except Exception as e:  # noqa: BLE001  ネットワーク・ディスクなど
            raise LlmError(f"LLM の用意に失敗しました: {type(e).__name__}: {e}"
                           "(studio.local.toml の [llm] に llama_server と gguf のパスを書けば、取得は不要です)")
        finally:
            self._download = None
        try:
            mmproj = find_mmproj(self.cfg, gguf)       # 画像・音声を読む投影ファイル。取得は、画像・音声を頼まれたときだけ(テキストの起動を遅らせない)
        except LlmError as e:
            log.warning("%s(画像・音声は読めません。テキストの chat は動きます)", e.message)
            mmproj = None
        free = await asyncio.to_thread(smi_mib, "free")
        tier = self.resident_mib if self.resident else free
        log.info("LLM: %s / %s%s / GPU 設定 %s%s / 空き VRAM %s MiB%s%s", exe, gguf.name, f" + {mmproj.name}" if mmproj else "", self.mode,
                 "(GPU の仕事の間は CPU 専用)" if cpu_only else "", free,
                 f" / GPU に置いたまま(VRAM {self.resident_mib / 1024:.1f}GiB まで)" if self.resident else "",
                 f" / {model['label']}: {moe_tier_label(tier, self.resident)}" if model["moe"] and gpu and not cpu_only else "")
        try:
            await self._spawn(exe, gguf, gpu, cpu_only, mmproj)
        except LlmError as e:
            if mmproj is None or not getattr(e, "exited", False):
                raise
            # 投影ファイルを読み込めずに終了した(VRAM が足りない・壊れたファイルなど): テキストの chat を守るため、投影ファイルなしで起動し直す
            log.warning("投影ファイルつきでは起動できませんでした。画像・音声なしで起動し直します: %s", e.message)
            self._projector_failed = True
            await self._spawn(exe, gguf, gpu, cpu_only, None)

    async def _spawn(self, exe: Path, gguf: Path, gpu: bool, cpu_only: bool, mmproj: Optional[Path]) -> None:
        """llama-server の子プロセスを起動し、応答するまで待つ。途中で終了したら LlmError(exited = True)。"""
        free = await asyncio.to_thread(smi_mib, "free") if gpu and not cpu_only else None
        model = model_of(self.cfg)
        slot_dir = self._slot_dir()
        cmd = build_command(exe, gguf, self.port, gpu, self.mode, cpu_only, mmproj, model, free, slot_dir,
                            self.resident_mib if gpu and not cpu_only else None)
        self._slot_name = kv_slot_name(gguf, cmd) if slot_dir else None
        spec = LlmSpec(dir=exe.parent, port=self.port, label=f"LLM({model['label']})", cmd=cmd,
                       env_add=dict(CPU_ONLY_ENV) if cpu_only else {})
        self._proc, self._gpu, self._cpu_only = procman.start(spec), gpu and not cpu_only, cpu_only    # Linux の PDEATHSIG のため、イベントループのスレッドから起動する
        self._with_projector = mmproj is not None
        self.starts += 1
        waited = 0.0
        while waited < HEALTH_TIMEOUT_S:
            if not procman.is_alive(self._proc):
                code = self._proc.popen.returncode if self._proc.popen else "?"
                self._proc = None
                err = LlmError(f"llama-server が途中で終了しました(終了コード {code})。{procman.log_tail('llm', 8)}")
                err.exited = True
                raise err
            if await self._healthy():
                log.info("LLM の準備ができました(%.0f 秒、%s)", waited, "GPU あり" if self._gpu else "CPU")
                await self._restore_slot()
                return
            await asyncio.sleep(self.poll_s)
            waited += self.poll_s
        await self.stop()
        raise LlmError(f"llama-server が {HEALTH_TIMEOUT_S} 秒以内に準備できませんでした")

    async def stop(self) -> bool:
        """自分で起動した子プロセスを止める。止めたら True(外部の llama-server には触れない)。止める前に KV キャッシュを保存する。"""
        if self._proc is None:
            return False
        await self._save_slot()
        proc, self._proc = self._proc, None
        if proc is None:
            return False
        self._cpu_only = False
        await asyncio.to_thread(procman.stop, proc)
        return True

    # ---- KV キャッシュの保存と復元 ----
    # LLM を入れ替える(GPU 版 ↔ CPU 専用、級の変更、管理役の再起動)と、読み込んだ会話の KV が消え、次の要求は全部を読み直す。
    # CPU 専用の 26B A4B ではエージェントの 6,335 トークンに 69 秒かかった。止める前に保存し、起動したら戻すと、読み直しは増えた分だけ
    # (2026-12-04 の実測: 保存 0.4 秒、復元 0.4 秒、戻した後の読み込み 5 トークン・0.5 秒。docs/llm-26b-tiers-20261204.md)。

    def _slot_dir(self) -> Optional[Path]:
        if str(self.cfg.llm.get("save_kv", "on")).strip().lower() in ("off", "false", "no", "0"):
            return None
        d = tools_dir_of(self.cfg) / "slots"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        return d

    async def _save_slot(self) -> None:
        """いちばん長く読み込んだスロットの KV をファイルに保存する(失敗しても止めるのは続ける)。"""
        if self._external or self._proc is None or not self._slot_name:
            return
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=2.0), transport=self.transport) as c:
                slots = (await c.get(self.base_url + "/slots")).json()
                best = max((x for x in slots if isinstance(x, dict) and not x.get("is_processing")),
                           key=lambda x: x.get("n_prompt_tokens") or 0, default=None)
                if not best or (best.get("n_prompt_tokens") or 0) < SLOT_MIN_TOKENS:
                    return
                r = await c.post(f"{self.base_url}/slots/{best['id']}?action=save", json={"filename": self._slot_name})
                if r.status_code == 200:
                    log.info("LLM: KV キャッシュを保存しました(%s トークン、%s)", r.json().get("n_saved"), self._slot_name)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            pass

    async def _restore_slot(self) -> None:
        """起動した直後に、同じモデル・文脈長・KV の型で保存した KV をスロット 0 に戻す(無ければ何もしない)。"""
        self.kv_restored = 0
        d = self._slot_dir()
        if self._external or not self._slot_name or d is None or not (d / self._slot_name).is_file():
            return
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=2.0), transport=self.transport) as c:
                r = await c.post(self.base_url + "/slots/0?action=restore", json={"filename": self._slot_name})
                if r.status_code == 200:
                    self.kv_restored = int(r.json().get("n_restored") or 0)
                    log.info("LLM: KV キャッシュを戻しました(%d トークン。次の要求は増えた分だけ読む)", self.kv_restored)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            pass

    def idle_stoppable(self) -> bool:
        """止めてよい待機中の子プロセスか(自分で起動した・使っている chat が無い・起動中でも止めている最中でもない)。RAM の少ない PC で、
        GPU の仕事の前に止めるのに使う(次の chat で起動し直す)。"""
        return (self._proc is not None and not self._external and self._users == 0 and not self._starting and not self._releasing
                and not self.resident and procman.is_alive(self._proc))

    def panel(self) -> dict:
        """エンジンの欄に出す軽い状態(nvidia-smi を呼ばない): state = stopped / starting / ready-gpu / ready-cpu、RAM(プロセスの RSS)、VRAM(分からないので null)。"""
        running = self.running()
        if self._starting:
            state = "starting"
        elif running:
            state = "ready-gpu" if self._gpu and not self._cpu_only else "ready-cpu"
        else:
            state = "stopped"
        rss = procman.rss_bytes(self._proc) if self._proc is not None and running else None
        return {"label": "同梱 LLM", "state": state, "external": self._external, "port": self.port, "in_use": self._users,
                "model": str(self.cfg.llm.get("model") or "e4b").strip().lower(),      # 画面のモデルの欄が、エージェントからの切り替えに追いつくため
                "waiting_gpu": self._waiting > 0,
                "rss_mib": round(rss / 1048576) if rss else None, "vram_mib": None,
                "resident": self.resident, "resident_mib": self.resident_mib,      # GPU に置いたまま([llm] resident。画面に札を出す。止めるボタンは出さない)
                "can_stop": bool(self._proc is not None and not self._external and not self.resident),
                "error": self._error, "download": dict(self._download) if self._download else None,
                "storage": storage.simple_state("llm", self.cfg)}       # 外付けに置いたとき(内蔵なら null)

    async def release_before_gpu(self) -> bool:
        """GPU エンジンを載せる直前に呼ぶ。GPU を使っている子プロセスが居れば止めて VRAM を返す(次の chat で、CPU 専用の子として起こし直す)。

        chat / 強化の最中なら、その終わりを待ってから止める。CPU だけで動いている子は VRAM を持たないので、待たず、止めない。
        """
        if self._proc is None or not self._gpu:
            return False
        if await self.keeps_gpu():      # VRAM に余裕がある PC: エンジンと同居させ、止めない(止めると次の返事が CPU で遅くなる)
            return False
        self._releasing = True       # 止める子に新しい chat を載せない(止まるまでの数秒だけ、入れずに待たせる)
        try:
            waited = 0.0
            while self._users > 0 and waited < SESSION_WAIT_S:
                await asyncio.sleep(self.poll_s)
                waited += self.poll_s
            if self._proc is None or not self._gpu:
                return False
            log.info("LLM を止めて VRAM を返します")
            stopped = await self.stop()
            if stopped and self.settle_s:
                await asyncio.sleep(self.settle_s)
            return stopped
        finally:
            self._releasing = False

    # ---- 使う ----

    @property
    def in_use(self) -> int:
        """管理役自身(プロンプト強化・作詞・曲の企画など)が、いま LLM を使っている数。制作エージェントの要求は入らない。"""
        return self._users

    @contextlib.asynccontextmanager
    async def session(self):
        """LLM を使う区間。GPU の仕事が走っていても入れる(CPU 専用の子で動く)。入っている間は release_before_gpu が止めるのを待つ。"""
        await self.wait_for_gpu_work()      # _users に数える前に待つ(待っている間は idle_stoppable のまま)
        while self._releasing:       # GPU 版を止めている最中だけは、止まるまで待つ(止まる子に chat を載せないため)
            await asyncio.sleep(self.poll_s)
        self._users += 1       # _releasing の確認から加算までに await が無いので、すれ違わない
        try:
            yield
        finally:
            self._users -= 1

    async def chat(self, system: str, user: str, max_tokens: int = 2000, temperature: float = 0.8, sampling: Optional[dict] = None) -> str:
        """sampling: この要求だけ、サンプリングの値を上書きする(top_k・presence_penalty・repeat_penalty など。FLUX 向けのプロンプト作りが公式の復号に合わせる)。"""
        async with self.session():
            base = await self.ensure_running()
            return await self._complete(base, [{"role": "system", "content": system}, {"role": "user", "content": user}], max_tokens, temperature, sampling)

    def _payload(self, messages: list, max_tokens: int, temperature: float, sampling: Optional[dict] = None) -> dict:
        """管理役自身の呼び出し(プロンプト強化・作詞・画像の説明・曲の聞き取り)は思考を使わない。思考 ON で起動したモデル(26B など)でも、
        要求ごとに enable_thinking = false を渡す(思考が max_tokens を食いつぶして content が空になる。2026-12-03、E4B 思考 ON の曲の聞き取りで実際に起きた)。
        制作エージェントは自分の要求で思考を使う(サーバの既定が ON)。"""
        payload = {"messages": messages, "max_tokens": max_tokens, "temperature": temperature, "top_p": 0.95, "top_k": 64, "repeat_penalty": 1.1}
        payload.update(sampling or {})
        try:
            if model_of(self.cfg).get("reasoning"):
                payload["chat_template_kwargs"] = {"enable_thinking": False}
        except LlmError:
            pass
        return payload

    async def _complete(self, base: str, messages: list, max_tokens: int, temperature: float, sampling: Optional[dict] = None, read: Callable = _answer_text):
        """read: 応答の choices[0] から答えを取り出す関数(既定は本文の文字列。yes_no は確率を読む)。"""
        payload = self._payload(messages, max_tokens, temperature, sampling)
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S, transport=self.transport) as c:
                r = await c.post(base + "/v1/chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise LlmError(f"LLM と通信できません: {type(e).__name__}: {e}")
        if r.status_code != 200:
            raise LlmError(f"LLM がエラーを返しました(HTTP {r.status_code}): {r.text[:200]}")
        try:
            return read(r.json()["choices"][0])
        except (ValueError, KeyError, IndexError, TypeError):
            raise LlmError("LLM の応答を読めませんでした")

    async def _ensure_projector(self) -> None:
        """画像・音声を読む投影ファイルがあるようにする。無ければ 1 回だけ取得を試み、取れなければ対処つきの LlmError。
        別の llama-server がすでに動いている(外部)ときは、そちらの設定なので何もしない。"""
        if await asyncio.to_thread(find_mmproj, self.cfg) is not None or (self._proc is None and await self._healthy()):
            return
        try:
            await asyncio.to_thread(download_mmproj, self.cfg, self._reporter("mmproj"))
        except Exception as e:  # noqa: BLE001  ネットワーク・ディスクなど
            raise LlmError(f"画像・音声を読む投影ファイル({MMPROJ_FILE}、{MMPROJ_SIZE_HINT})を取得できませんでした: {getattr(e, 'message', e)}。"
                           "ネットワークを確かめて `setup --llm` で取得するか、studio.local.toml の [llm] mmproj にファイルのパスを書いてください")
        finally:
            self._download = None

    async def chat_image(self, system: str, user: str, image_bytes: bytes, mime: str = "image/png", max_tokens: int = 700, temperature: float = 0.0) -> str:
        """画像を見て答える(MV の人物の説明)。OpenAI 互換のメッセージで、画像は data URI。大きな画像は縮めてから渡す(IMAGE_MAX_SIDE)。
        投影ファイルが無ければ、まず 1 回取得を試みる(初回は約 0.56GB)。"""
        data, mime = await asyncio.to_thread(shrink_image, image_bytes, mime)
        uri = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        return await self._chat_media("画像", system, [{"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": uri}}], max_tokens, temperature)

    async def chat_parts(self, system: str, parts: list, max_tokens: int = 2000, temperature: float = 0.0, sampling: Optional[dict] = None) -> str:
        """文と画像(OpenAI 互換の content の並び。画像は data URI)を何枚でも 1 回の要求で渡して答えを得る。画像の縮小は呼ぶ側の仕事
        (chat_image と違い、ここでは縮めない)。投影ファイルが無ければ、まず 1 回取得を試みる。画像が無い要求は chat を使う(投影ファイルは要らない)。"""
        return await self._chat_media("画像", system, parts, max_tokens, temperature, sampling)

    async def yes_no(self, parts: list) -> float:
        """画像つきの問いに yes / no の 1 語で答えさせ、yes の対数確率 − no の対数確率を返す(大きいほど yes)。言葉の答えより細かく比べられる(plancheck.py)。"""
        return await self._chat_media("画像", "", parts, 1, 0.0, {"logprobs": True, "top_logprobs": 20, "repeat_penalty": 1.0}, read=_yes_minus_no)

    async def missing_projector(self) -> str:
        """画像を見るのに要る投影ファイルがまだ無ければ、その大きさ(GB の数の文字列)。あれば ""。頼まれずに動く機能(plancheck.py)が、黙って取得を始めないために聞く。"""
        if await asyncio.to_thread(find_mmproj, self.cfg) is not None or (self._proc is None and await self._healthy()):
            return ""
        return re.sub(r"[^0-9.]", "", model_of(self.cfg)["mmproj_size"])

    def has_detail_model(self) -> bool:
        try:
            return model_of(self.cfg)["key"] == DETAIL_MODEL
        except LlmError:
            return False

    async def reads_details(self) -> bool:
        """絵の細かいところ(数・色・時刻)まで任せられるか: 26B が GPU で動いているとき。E4B は見落としが多く、CPU の 26B は 1 枚に 20 秒以上かかる(2026-12-28)。
        26B の設定なら、確かめるために起こす。"""
        if not self.has_detail_model():
            return False
        async with self.session():
            await self.ensure_running(projector=True)
            return self._external or (self._gpu and not self._cpu_only)

    async def chat_audio(self, system: str, user: str, clips: list, max_tokens: int = 400, temperature: float = 0.0) -> str:
        """音声を聞いて答える(MV の曲の聞き取り)。clips は WAV(16kHz モノラル、1 つ 30 秒まで)のバイト列の並びで、OpenAI 互換の input_audio で渡す。
        投影ファイルは画像と同じもの(Gemma 4 E4B の mmproj が音声の入力も持つ。llama.cpp では実験段階)。"""
        parts = [{"type": "text", "text": user}] + [{"type": "input_audio", "input_audio": {"data": base64.b64encode(c).decode("ascii"), "format": "wav"}} for c in clips]
        return await self._chat_media("音声", system, parts, max_tokens, temperature)

    async def _chat_media(self, what: str, system: str, parts: list, max_tokens: int, temperature: float, sampling: Optional[dict] = None,
                          read: Callable = _answer_text):
        """画像・音声つきの chat(what は「画像」か「音声」)。投影ファイルを用意し、投影ファイルつきの子プロセスで頼む。"""
        async with self.session():
            await self._ensure_projector()
            base = await self.ensure_running(projector=True)
            if self._projector_failed and not self._with_projector and not self._external:
                raise LlmError(f"この LLM は{what}を読めません(投影ファイルを読み込めなかったので、画像・音声なしで起動しています)。"
                               "logs/llm.log を確かめて、投影ファイルを取得し直す(`setup --llm`)か、[llm] mmproj を直してから、管理役を再起動してください")
            try:
                messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": parts}]
                return await self._complete(base, messages, max_tokens, temperature, sampling, read)
            except LlmError as e:
                if any(w in e.message.lower() for w in ("mmproj", "image input", "audio input", "multimodal")):      # 投影ファイル無しで動いている llama-server
                    raise LlmError(f"この LLM は{what}を読めません(投影ファイル mmproj が読み込まれていません)。他の仕事が終わってからもう一度試すか、"
                                   "llama-server を止めて(管理役の再起動でも)投影ファイルつきで起動し直してください") from e
                raise

    def status(self) -> dict:
        """画面用の状態。nvidia-smi を呼ぶので、イベントループの外(同期ルート)から呼ぶこと。"""
        running = self.running()
        try:
            gguf, binary = find_gguf(self.cfg), find_binary(self.cfg, (self._gpu or self._cpu_only) if running else use_gpu(self.mode))
        except LlmError as e:
            gguf, binary = None, None
            self._error = self._error or e.message
        try:
            mmproj = find_mmproj(self.cfg, gguf)
        except LlmError:
            mmproj = None
        try:
            model = model_of(self.cfg)
        except LlmError as e:
            model = {"key": str(self.cfg.llm.get("model")), "label": "?"}
            self._error = self._error or e.message
        return {"running": running, "starting": self._starting, "external": self._external,
                "model": model["key"], "model_label": model["label"],
                "gpu": self._gpu if running else use_gpu(self.mode), "cpu_only": self._cpu_only if running else False,
                "gpu_setting": str(self.mode),
                "free_vram_mib": smi_mib("free"), "starts": self.starts, "port": self.port,
                "gguf": str(gguf) if gguf else None, "mmproj": str(mmproj) if mmproj else None, "binary": str(binary) if binary else None,
                "in_use": self._users, "gpu_work": bool(self.busy()), "waiting_gpu": self._waiting > 0, "low_ram": self.low_ram,
                "keep_gpu": self._keep_gpu, "resident": self.resident, "resident_mib": self.resident_mib, "error": self._error,
                "download": dict(self._download) if self._download else None}
