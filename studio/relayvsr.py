# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""RelayVSR(動画専用の拡大。拡散モデルが 15 コマごとの基準のコマを描き、小さなモデルが間のコマを作る)の、版・置き場所・メモリの見積もり。

管理役(studio/upscale.py)・導入(scripts/setup.py)・道具の Python で動く実行部分(scripts/upscale_relayvsr.py)の 3 つが同じものを使う。
道具の venv には管理役の依存が無いので、ここは標準ライブラリだけで書く(ほかの studio のモジュールも読まない)。

置き場所 <tools_dir>/relayvsr(home):
  .venv      : 専用の Python 環境(torch cu128・Triton など)。env.json は、入れ終わった部品の版(途中で止まった導入と見分ける)
  weights/   : flash.safetensors(間のコマのモデル)と wan_q8.bin・wan_q8.json(基準のコマのモデルを 8bit にして 1 つにまとめたもの)
  tc/ tmp/   : Triton が組み立てた計算の部品と、その作業用
"""
import json
import math
import os
import sys
import time
from pathlib import Path

GIB = 1024 ** 3
# 重み(Hugging Face。Apache-2.0)。名前 → (大きさ, SHA-256)。版はコミットで固定する
HF_REPO, HF_REVISION = "kopper/RelayVSR", "751954dc8adf34aa1d636a39fc548b9089703c85"
FLASH, WAN = "flash.safetensors", "wan.safetensors"
WEIGHTS = {FLASH: (127759784, "7b8b8c99275fd5c4501b0589cc7b4c4506456a5df83160ef4e207e147b30f714"),
           WAN: (10066399024, "638acb6a27c17ba87b2e66a1770f17e61a99ad87cfff6fa3d3e05c2d57f2eb98")}
Q8, Q8_INDEX, Q8_VERSION = "wan_q8.bin", "wan_q8.json", 1       # WAN(bf16、約 10GB)から作る 8bit のファイル(約 4.8GB)。作ったら WAN は消す
# 専用の環境。この組み合わせで実機確認(2026-12-26: Windows の RTX 4060 Laptop 8GB・RTX 3060 12GB・RTX 4060 Ti 16GB、Linux の RTX PRO 5000)
TORCH_INDEX = "https://download.pytorch.org/whl/cu128"
TORCH = ["torch==2.11.0"]
SCALE = 2                       # モデルは 4 倍で作り、2 倍に縮めて使う(確かめたのは 2 倍だけ)
STRENGTH_DEFAULT = 0.6          # 描き足した細部を、ただの引き伸ばしに混ぜる割合。1.0 では細部が元の約 2 倍になり、15 コマごとの揺れも目立った
MIN_COMPUTE_CAP = 8.0           # Ampere(RTX 30)以降。bf16 の計算が要る
MIN_VRAM_MIB = int(7.5 * 1024)  # 8GB のカード(8188 MiB などと見える)から
DISK_NEED_GIB = 24              # 導入の途中でいちばん多いとき(環境 約 7 + 元の重み 約 10 + 8bit 約 5)。終わると約 12

# ---- メモリの見積もり(実機 3 台で合うことを確かめた値) ----
BLOCKS = 30                     # 基準のコマのモデルの段の数
BLOCK_BYTES = 165_000_000       # 8bit にした 1 段の大きさ(実際の値は wan_q8.json にある。読めないときの代わり)
RAM_BASE_GIB = 2.2              # 重みと KV のほかに使う RAM(torch・CUDA・動画の読み書き)
RAM_SPARE_GIB = 1.0             # OS に残しておく RAM
VRAM_SPARE_GIB = 0.6            # VRAM に残しておく量(画面の表示など)
COMPUTE_BASE_GIB, COMPUTE_PER_KTOKEN_GIB = 1.5, 0.25      # 段を 1 つも GPU に置かないときの、計算に使う VRAM


def packages(plat: str = None) -> list:
    win = (plat or sys.platform) == "win32"
    return ["triton-windows==3.6.0.post26" if win else "triton==3.6.0", "diffusers==0.43.0", "accelerate==1.16.0", "einops==0.8.2",
            "av==19.0.2", "safetensors==0.8.0", "numpy", "pillow", "psutil"]


def weights_dir(home) -> Path:
    return Path(home) / "weights"


def python_of(home, plat: str = None) -> Path:
    return Path(home) / ".venv" / ("Scripts/python.exe" if (plat or sys.platform) == "win32" else "bin/python")


def env_marker(home) -> Path:
    return Path(home) / "env.json"


def env_ready(home, plat: str = None) -> bool:
    """専用の環境を、今の版の部品で最後まで入れ終わっているか。"""
    try:
        return python_of(home, plat).is_file() and json.loads(env_marker(home).read_text(encoding="utf-8")) == TORCH + packages(plat)
    except (OSError, ValueError):
        return False


def flash_ready(home) -> bool:
    try:
        return (weights_dir(home) / FLASH).stat().st_size == WEIGHTS[FLASH][0]
    except OSError:
        return False


def read_index(home) -> dict:
    """wan_q8.json。無い・読めない・版が違うなら空。"""
    try:
        d = json.loads((weights_dir(home) / Q8_INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("version") == Q8_VERSION else {}


def q8_ready(home) -> bool:
    """8bit のファイルが、作り終わった大きさであるか。"""
    idx = read_index(home)
    try:
        return bool(idx) and (weights_dir(home) / Q8).stat().st_size == idx.get("size")
    except OSError:
        return False


def drop_source(home, tries: int = 5) -> bool:
    """8bit のファイルができていれば、もう使わない元の重み(約 10GB)を消す。残っていなければ True。Windows では、ほかのプログラム(ウイルス対策など)が
    開いている間は消せないので、少し待ってやり直す。消せなくても拡大はできるので、失敗にはしない。"""
    src = weights_dir(home) / WAN
    for i in range(tries):
        if not src.is_file():
            return True
        if not q8_ready(home):
            return False
        try:
            src.unlink()
        except OSError:
            if i < tries - 1:
                time.sleep(1)
    return not src.is_file()


def missing(home, plat: str = None) -> list:
    """足りないもの(env・flash・q8)。空なら入っている。"""
    return [name for name, ok in (("env", env_ready(home, plat)), ("flash", flash_ready(home)), ("q8", q8_ready(home))) if not ok]


def child_env(home, plat: str = None) -> dict:
    """道具の Python に足す環境変数。計算の部品の置き場所を home の中にする(利用者の名前に日本語があるフォルダや、ほかの Triton のものと混ざらない)。"""
    home = Path(home)
    env = {"TRITON_CACHE_DIR": str(home / "tc"), "HF_HOME": str(home / "hf"), "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_SYMLINKS": "1",
           "HF_HUB_DISABLE_PROGRESS_BARS": "1", "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if (plat or sys.platform) == "win32":
        env["TEMP"] = env["TMP"] = str(home / "tmp")
    return env


def make_dirs(home) -> None:
    for d in ("weights", "tc", "tmp"):
        (Path(home) / d).mkdir(parents=True, exist_ok=True)


# ---- 置き方を決める ----

def tokens_of(width: int, height: int) -> int:
    """入力の寸法 → 1 コマのトークンの数(4 倍の出力 ÷ 32)。"""
    return math.ceil(int(height) / 8) * math.ceil(int(width) / 8)


def block_bytes(home=None) -> int:
    groups = (read_index(home).get("groups") or []) if home is not None else []
    sizes = [int(g.get("size") or 0) for g in groups[:-1]]          # 最後の 1 つは段以外の重み
    return max(sizes) if sizes else BLOCK_BYTES


def plan(tokens: int, free_vram: float, avail_ram: float, block: int = BLOCK_BYTES, blocks: int = BLOCKS, weights: str = "auto") -> dict:
    """空き VRAM と空き RAM(バイト)から、段の置き方を決める。
      GPU に置く段   : 重みも、過去 4 枚ぶんの記憶(KV)も GPU に置いたまま。空き VRAM に入るだけ
      残りの段       : KV は RAM。重みは RAM に置いて使うときだけ GPU へ運ぶ("ram")か、RAM が足りなければ毎回ファイルから読む("file")
    それでも RAM が足りなければ、GPU に丸ごと置く段を減らし、空いた所に KV だけを置く(kv_blocks。重みはファイルから読めるが、KV は RAM か GPU にしか
    置けない)。ram_fits / vram_fits が False なら、その大きさは動かせない。*_need は、空いている必要のある量(GiB、残しておく分こみ)で、
    動かせないときの ram_need_gib は、いちばん切り詰めた置き方での量。"""
    kv = int(tokens) * 4 * 2 * (3072 + 24 * 4)                      # 1 段の KV(int8。トークンと頭ごとの倍率つき)
    compute = (COMPUTE_BASE_GIB + COMPUTE_PER_KTOKEN_GIB * tokens / 1000) * GIB
    room = free_vram - VRAM_SPARE_GIB * GIB - compute
    on_gpu = max(0, min(blocks, int(room // (block + kv))))
    rest = blocks - on_gpu
    room_ram = avail_ram - (RAM_BASE_GIB + RAM_SPARE_GIB) * GIB
    where = weights if weights != "auto" else ("ram" if rest * (block + kv) <= room_ram else "file")
    need = rest * (kv + (block if where == "ram" else 0))
    with_kv = on_gpu                                                # KV が GPU にある段の数(丸ごと置く段も含む)
    while where == "file" and need > room_ram and on_gpu > 0:
        on_gpu -= 1
        rest = blocks - on_gpu
        with_kv = min(blocks, on_gpu + int((room - on_gpu * (block + kv)) // kv))
        need = (blocks - with_kv) * kv
    return {"gpu_blocks": on_gpu, "kv_blocks": with_kv, "rest": rest, "weights": where if rest else "gpu", "ram_fits": need <= room_ram, "vram_fits": room >= 0,
            "ram_need_gib": round(need / GIB + RAM_BASE_GIB + RAM_SPARE_GIB, 1), "vram_need_gib": round(compute / GIB + VRAM_SPARE_GIB, 1)}
