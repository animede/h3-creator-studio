# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""外付け SSD に重みを置く(docs/STORAGE.md の実装。ここが唯一の出どころ)。

外付けを「倉庫」、内蔵 SSD の一部を「作業場」にする 2 段の置き方:
- ダウンロードとキャッシュ作りは倉庫に行う(setup が [storage] の環境変数を倉庫に向けて走らせる)。
- 生成のたびに重みをディスクから読む構成(低 VRAM・低 RAM の MiniMax-H3 / H3-Image)だけ、毎回読む重みを作業場へ写して、そこから流す。
  外付け(USB 10Gbps で実効 約 0.9GB/s)から直接読むと、デノイズがディスク待ちになるため。起動時に 1 回読むだけの重みは倉庫から直接読む。
- エンジンには「農場」(作業場の中の、倉庫と同じ並びのフォルダ)を指させる。写したものは実体、まだのものは倉庫への近道
  (Linux はシンボリックリンク、Windows はジャンクション。管理者権限は要らない)なので、エンジン側は何も変えずに済む。
- 写しは残し、上限を超えたら長く使っていないものから消す(何度切り替えても、写すのは最初の 1 回)。記録は <作業場>/.hot.json。

[storage] が無い(external_dir が空)・placement が external でないエンジンは、何もしない(今までどおり内蔵)。
判定(needs_staging)はエンジンの自動の規則を写したもの(エンジン側が変わったら合わせる):
- MiniMax-H3: 低 VRAM の段(group。32gb 級以下)で、ホスト RAM 48GB(10 進)未満か Windows(エンジンが H3_GROUP_STREAM_HOST=file を選ぶ)
- MiniMax-H3-Image: TE か本体をストリーミングする段(16gb / 8gb の構成)で、ホスト RAM 48GiB 未満(te_host / transformer_host の auto が file)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import stat
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import config, h3cache, h3config, h3imgcache
from .config import Settings
from .i18n import msg

log = logging.getLogger("studio.storage")

GiB = 1024 ** 3
COMPONENTS = ("h3", "h3image", "ace", "llm")          # 倉庫に置けるもの(AivisSpeech・道具・venv は対象外)
STAGED_COMPONENTS = ("h3", "h3image")                 # 生成のたびに重みを読む構成のあるエンジン
LABELS = {"h3": "MiniMax-H3(動画・静止画)", "h3image": "MiniMax-H3-Image(画像)", "ace": "ACE-Step(音楽)", "llm": "同梱 LLM"}
# 取り直す量の目安(GB。setup の空きの確認と、画面の「ローカルに入れ直す」の確認の文に使う)
APPROX_GB = {"h3": 100, "h3image": 40, "ace": 15, "llm": 5}
APPROX_GB_H3_NO_REF, APPROX_GB_ACE_XL = 68, 45

MARKER = ".yuzu-storage"         # 倉庫の目印(id と作成日時の JSON)。読めなければ「外れている」
HOT_INDEX = ".hot.json"          # 作業場の記録 {倉庫の中の相対パス: {component, size, last_used, source_mtime}}
STAGE_MODES = ("auto", "always", "never")
MIN_HOT_LIMIT = 20 * GiB         # hot_limit_gb = auto の下限
HOT_LIMIT_MARGIN = 1.1           # auto = いちばん大きな組み合わせ + 1 割
FREE_MARGIN = 2 * GiB            # 写すとき、内蔵に残す空き
PROBE_BYTES = 512 * 1024 ** 2    # 最初の 512MB で速さを測って残り時間を出す
SLOW_MBPS = 300                  # これ未満(MB/s)なら、古いデータの読み出しが遅くなっていると知らせる
CHUNK = 16 * 1024 ** 2
REPORT_EVERY_S = 1.0
CONNECT_CACHE_S = 5.0            # 目印の確認を、この間だけ覚える(画面は 1〜2 秒おきに状態を取りに来る)
SIZE_CACHE_S = 60.0

# 倉庫の中の並び(docs/STORAGE.md)。作業場の農場も同じ並び
HF_HUB = "hf-hub"
H3_PREQUANT = "h3/prequant"      # H3_TRANSFORMER_PREQUANT_DIR と H3_TE_PREQUANT_DIR(同じ場所)
H3IMG_ROOT = "h3image"           # H3IMG_MODELS_DIR(lora/ と prompts/ もこの下)
H3IMG_CACHE = "h3image/cache"
H3IMG_TE = "h3image/te"
ACE_CHECKPOINTS = "ace/checkpoints"
LLM_DIR = "llm"
# 農場で、中身を 1 つずつ近道か実体にするフォルダ(エンジンが新しいキャッシュを作る場所でもある)
FARM_DIRS = {"h3": (H3_PREQUANT,), "h3image": (H3IMG_CACHE,)}

# MiniMax-H3 の毎回読む重み(core/runner.py)。本体か参照モード用のどちらか(仕事による)・VAE デコーダ・投影 TE
H3_BASE, H3_REF, H3_VAE, H3_TE_PROJ_PREFIX = "transformer_int8", "transformer_ref_int8", "vae_decoder_fp16", "te_proj_"
H3_VAE_INT8 = "vae_decoder_int8"  # 映像 VAE のデコーダの int8 の写し(約 2.3GiB。エンジンが初めて要るときに作る。2026-12-25 のエンジンから)
H3_NEEDS = ("base", "ref")
H3_LITE_TIER = "lite"            # ライト版と、28GiB 未満のフル版の「軽くて速い(4bit)」: 4bit の本体を、いつもファイルから流す
H3_GROUP_TIERS, H3_BIG_TIERS = ("32gb", "16gb", "8gb", H3_LITE_TIER), ("48gb", "80gb", "96gb")
H3_GROUP_BELOW_GB = 40.0         # core/profile.py TIERS: 48gb 級の下限(総 VRAM、10 進の GB)。未満は group の級
H3_VAE_INT8_TIERS, H3_VAE_INT8_BELOW_GB = ("16gb", "8gb", H3_LITE_TIER), 20.0    # デコーダの int8 が既定の級(32gb 級の下限 20GB 未満)
H3_FILE_BELOW_GB = 48.0          # H3_GROUP_STREAM_FILE_BELOW_GB の既定(10 進の GB)
# core/profile.py MAIN_KNOBS: どれかが書いてあれば手動(級の既定を入れない)
H3_MAIN_KNOBS = ("H3_LOWVRAM", "H3_TRANSFORMER_QUANT", "H3_TE_PROJ", "H3_TE_QUANT", "H3_TE_PRUNE", "H3_VIDEO_VAE_FP16",
                 "H3_TE_STREAM", "H3_TE_DIET", "H3_TE_DEVICE", "H3_PRUNED", "H3_KEEP_TRANSFORMER")
# MiniMax-H3-Image(app/engine.py PROFILES): 予算(GiB)が 32gb 構成の need_same 未満なら TE を、16gb 構成の未満なら本体も流す
H3IMG_TE_STREAM_BELOW_GIB, H3IMG_TR_STREAM_BELOW_GIB = 30.5, 13.3
H3IMG_PINNED_MIN_GIB = 48.0      # TE_PINNED_MIN_HOST_GB(engine.py は GiB で数える)
H3IMG_CONTEXT_GIB = 0.5          # 予算は CUDA のコンテキストを作った後の空きから測る(その分の目安)
H3IMG_STREAM_QUANT = "ck-w4a8"   # ストリーミングする構成(16gb / 8gb)の量子化

MISSING_TEMPLATE = "外付けの SSD({dir})がつながっていません"
# ジョブ・載せ替えの失敗に出す文(エンジンの欄には MISSING_TEMPLATE と「もう一度確かめる」「ローカルに入れ直す」のボタンが出る)
MISSING_JOB_TEMPLATE = ("外付けの SSD({dir})がつながっていません。つなぎ直してからもう一度試すか、"
                        "エンジンの欄の「ローカルに入れ直す」で内蔵に取り直してください")
SLOW_HINT = "外付けの読み出しが遅くなっています。setup --refresh-storage で戻ります"
# 外付けが外れていても、載っている(ready の)エンジンはそのまま使える。起動・GPU に戻す(reload)は断る: エンジンは起動のたびに
# HF_HUB_CACHE(倉庫の hf-hub。VAE や設定のファイル)を読むので、写しがそろっていても途中で分かりにくく落ちる
OFFLINE_LOADED = "外付けの SSD がつながっていませんが、載っているエンジンはそのまま使います(止めると起動できません)"


class StorageMissing(Exception):
    """外付けに置いたエンジンを使おうとしたが、外付けがつながっていない(起動・reload は断る。載っているエンジンは写しで足りないとき)。
    message は利用者向けの文。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class _Cancelled(Exception):
    pass


def _is_win(plat: str = None) -> bool:
    return (plat or sys.platform) == "win32"


# ---- 設定([storage]) ----

def conf(cfg: Settings = None) -> dict:
    cfg = cfg or config.settings
    return dict(getattr(cfg, "storage", None) or {})


def _abs(cfg: Settings, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else Path(cfg.root) / p


def external_root(cfg: Settings = None) -> Optional[Path]:
    """倉庫のフォルダ。external_dir が空なら None(外付けを使わない)。"""
    cfg = cfg or config.settings
    value = str(conf(cfg).get("external_dir") or "").strip()
    return _abs(cfg, value) if value else None


def hot_root(cfg: Settings = None) -> Path:
    """作業場。hot_dir が空なら <components_dir>/.hot(既定では <リポジトリ>/components/.hot)。"""
    cfg = cfg or config.settings
    value = str(conf(cfg).get("hot_dir") or "").strip()
    return _abs(cfg, value) if value else _abs(cfg, str(cfg.components_dir)) / ".hot"


def placement(component: str, cfg: Settings = None) -> str:
    """"external"(倉庫)か "local"(内蔵)。倉庫が決まっていて、[storage.placement] に external と書いたものだけが external。"""
    cfg = cfg or config.settings
    if component not in COMPONENTS or external_root(cfg) is None:
        return "local"
    value = str((conf(cfg).get("placement") or {}).get(component) or "local").strip().lower()
    return "external" if value == "external" else "local"


def is_external(component: str, cfg: Settings = None) -> bool:
    return placement(component, cfg) == "external"


def external_components(cfg: Settings = None) -> list:
    return [c for c in COMPONENTS if is_external(c, cfg)]


def mode(cfg: Settings = None) -> str:
    """"external"(倉庫に置いたエンジンがある)か "local"。"""
    return "external" if external_components(cfg) else "local"


def stage_mode(cfg: Settings = None) -> str:
    value = str(conf(cfg).get("stage") or "auto").strip().lower()
    if value not in STAGE_MODES:
        log.warning("[storage] stage = %r は読めません(auto / always / never)。auto として扱います", value)
        return "auto"
    return value


def hot_limit_setting(cfg: Settings = None) -> Optional[float]:
    """hot_limit_gb(GB。GiB として数える)。auto・空・読めない値は None(自動)。"""
    value = conf(cfg).get("hot_limit_gb", "auto")
    if value in (None, "") or str(value).strip().lower() == "auto":
        return None
    try:
        gb = float(value)
    except (TypeError, ValueError):
        log.warning("[storage] hot_limit_gb = %r は数字ではありません。auto として扱います", value)
        return None
    return gb if gb > 0 else None


def reload(cfg: Settings = None) -> Settings:
    """studio.toml / studio.local.toml を読み直して、cfg の [storage] を入れ替える(setup が書き換えた後)。読み直した設定を返す。"""
    cfg = cfg or config.settings
    fresh = config.load_settings(cfg.root)
    cfg.storage = fresh.storage
    return fresh


# ---- 目印(つながっているかの判定) ----

def write_marker(root: Path) -> dict:
    """倉庫に目印を置く(既にあれば id はそのまま)。"""
    root = Path(root)
    data = read_marker(root) or {"id": uuid.uuid4().hex, "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (MARKER + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, root / MARKER)
    _connected_cache.pop(str(root), None)
    return data


def read_marker(root: Path) -> Optional[dict]:
    try:
        data = json.loads((Path(root) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("id") else None


_connected_cache: dict = {}


def connected(cfg: Settings = None, refresh: bool = False) -> bool:
    """倉庫の目印が読めるか(CONNECT_CACHE_S のあいだ覚える。refresh で読み直す)。倉庫が決まっていなければ False。"""
    root = external_root(cfg)
    if root is None:
        return False
    key, now = str(root), time.monotonic()
    hit = _connected_cache.get(key)
    if not refresh and hit and now - hit[0] < CONNECT_CACHE_S:
        return hit[1]
    ok = read_marker(root) is not None
    _connected_cache[key] = (now, ok)
    return ok


def missing_message(cfg: Settings = None):
    return msg(MISSING_TEMPLATE, dir=str(external_root(cfg) or ""))


def missing_job_message(cfg: Settings = None):
    return msg(MISSING_JOB_TEMPLATE, dir=str(external_root(cfg) or ""))


# ---- 置き場所と環境変数 ----

def _rel_in(root: Path, path) -> Optional[str]:
    """path が root の中なら、root からの相対(/ 区切り)。外なら None。"""
    for a, b in ((os.path.abspath(root), os.path.abspath(path)),
                 (os.path.realpath(root), os.path.realpath(path))):
        try:
            rel = os.path.relpath(b, a)
        except ValueError:          # Windows でドライブが違う
            continue
        if rel != "." and not rel.startswith(".."):
            return Path(rel).as_posix()
    return None


def h3image_te_rel(cfg: Settings = None) -> str:
    """H3-Image のテキストエンコーダの、倉庫の中の場所。setup が動画のエンジンの te_bnb-4bit_prune1 を共有させていて
    ([components.h3image.env] H3IMG_TE_DIR)、それが倉庫の中ならその場所。それ以外は h3image/te。"""
    cfg = cfg or config.settings
    root = external_root(cfg)
    value = str(cfg.component_env("h3image").get("H3IMG_TE_DIR") or "").strip()
    if root is not None and value:
        rel = _rel_in(root, value)
        if rel:
            return rel
    return H3IMG_TE


def engine_env(component: str, cfg: Settings = None, streaming: bool = False) -> dict:
    """倉庫に置いたエンジンへ足す環境変数(内蔵のエンジンは {})。streaming なら、毎回読む重みの場所は作業場の農場を指す。"""
    cfg = cfg or config.settings
    if not is_external(component, cfg):
        return {}
    ext = external_root(cfg)
    base = hot_root(cfg) if streaming else ext
    hub = str(ext / HF_HUB)
    if component == "h3":
        pq = str(base / H3_PREQUANT)
        return {"HF_HUB_CACHE": hub, "H3_TRANSFORMER_PREQUANT_DIR": pq, "H3_TE_PREQUANT_DIR": pq}
    if component == "h3image":
        return {"HF_HUB_CACHE": hub, "H3IMG_MODELS_DIR": str(ext / H3IMG_ROOT), "H3IMG_CACHE_DIR": str(base / H3IMG_CACHE),
                "H3IMG_TE_DIR": str(base / h3image_te_rel(cfg))}
    if component == "ace":
        return {"HF_HUB_CACHE": hub, "ACESTEP_CHECKPOINTS_DIR": str(ext / ACE_CHECKPOINTS)}
    return {}


def explicit_env(component: str, cfg: Settings = None) -> dict:
    """studio.local.toml の [components.<名前>.env]。倉庫に置いたエンジンで、値が倉庫の中を指す置き場所の変数(setup が共有させた
    H3IMG_TE_DIR など)だけは外す(engine_env が同じ場所を、農場か倉庫に読み替えて渡す)。それ以外の書いた値は、これまでどおり勝つ。"""
    cfg = cfg or config.settings
    env = cfg.component_env(component)
    root = external_root(cfg)
    if root is None or not is_external(component, cfg):
        return env
    managed = set(engine_env(component, cfg))
    return {k: v for k, v in env.items() if not (k in managed and _rel_in(root, v))}


def check_env(component: str, cfg: Settings = None) -> dict:
    """キャッシュの有無を確かめるときの場所(h3cache / h3imgcache の engine_env が重ねる)。つながっていれば倉庫、外れていれば
    作業場の農場(写しがあれば使えるので)。"""
    cfg = cfg or config.settings
    if not is_external(component, cfg):
        return {}
    return engine_env(component, cfg, streaming=not connected(cfg))


def llm_dir(cfg: Settings = None) -> Optional[Path]:
    """同梱 LLM を倉庫に置いたときの tools_dir(<倉庫>/llm)。内蔵なら None。"""
    cfg = cfg or config.settings
    return external_root(cfg) / LLM_DIR if is_external("llm", cfg) else None


def offline_message(component: str, cfg: Settings = None):
    """倉庫に置いたエンジンで、外付けが外れていれば「つながっていません」の文。それ以外は None。"""
    cfg = cfg or config.settings
    if is_external(component, cfg) and not connected(cfg):
        return missing_message(cfg)
    return None


def approx_gb(component: str) -> int:
    return APPROX_GB.get(component, 0)


def simple_state(component: str, cfg: Settings = None) -> Optional[dict]:
    """作業場に写さないもの(同梱 LLM など)の欄の状態: 内蔵なら None、外付けなら つながっていれば ok、外れていれば missing。"""
    if not is_external(component, cfg):
        return None
    if connected(cfg):
        return {"state": "ok", "message": ""}
    return {"state": "missing", "message": missing_message(cfg)}


# ---- 写す構成か(エンジンの自動の規則を写したもの) ----

def _num(value, default: float) -> float:
    try:
        return float(str(value).strip()) if str(value or "").strip() else default
    except ValueError:
        return default


def h3_lite_tier(env: dict) -> bool:
    return str(env.get("H3_PROFILE") or "").strip().lower() == H3_LITE_TIER


def h3_group(env: dict, vram_mib: Optional[int]) -> bool:
    """MiniMax-H3 が group(ブロックごとに GPU へ流す)の段で動くか(core/profile.py apply と同じ順に決める)。"""
    lowvram = str(env.get("H3_LOWVRAM") or "").strip().lower()
    if lowvram:
        return lowvram == "group"
    prof = str(env.get("H3_PROFILE") or "auto").strip().lower() or "auto"
    if prof in ("off", "0", "manual", "none"):
        return False
    if prof in H3_GROUP_TIERS:
        return True
    if prof in H3_BIG_TIERS:
        return False
    if any(k in env for k in H3_MAIN_KNOBS):      # 手動(級の既定を入れない)で H3_LOWVRAM が無い: group ではない
        return False
    return vram_mib is not None and vram_mib * 1024 ** 2 / 1e9 < H3_GROUP_BELOW_GB


def h3_vae_int8(env: dict, vram_mib: Optional[int]) -> bool:
    """MiniMax-H3 が映像 VAE のデコーダを int8 で動かす設定か(H3_VAE_INT8。書いてあればその値、無ければ core/profile.py の級の既定)。
    実際に使えるかはエンジンが決める(使えなければ fp16)ので、int8 の写しがあるかと合わせて見る。"""
    if "H3_VAE_INT8" in env:
        return str(env.get("H3_VAE_INT8") or "").strip() == "1"
    prof = str(env.get("H3_PROFILE") or "auto").strip().lower() or "auto"
    if prof != "auto":
        return prof in H3_VAE_INT8_TIERS
    if any(k in env for k in H3_MAIN_KNOBS):      # 手動: 級の既定は入らない
        return False
    return vram_mib is not None and vram_mib * 1024 ** 2 / 1e9 < H3_VAE_INT8_BELOW_GB


def h3_file_host(env: dict, plat: str = None, ram_bytes: Optional[int] = None) -> bool:
    """MiniMax-H3 が重みをファイルから流すか(H3_GROUP_STREAM_HOST。auto は Windows か、RAM が 48GB(10 進)未満)。"""
    host = str(env.get("H3_GROUP_STREAM_HOST") or "auto").strip().lower()
    if host in ("pinned", "file"):
        return host == "file"
    if _is_win(plat) or h3_lite_tier(env):
        return True
    below = _num(env.get("H3_GROUP_STREAM_FILE_BELOW_GB"), H3_FILE_BELOW_GB)
    return ram_bytes is not None and ram_bytes / 1e9 < below


def h3image_streams(env: dict, vram_mib: Optional[int]) -> tuple:
    """(TE を流すか, 本体を流すか)。H3IMG_TE_STREAM / H3IMG_TRANSFORMER_STREAM の明示が優先、auto は VRAM の予算の構成で決まる。"""
    def explicit(key):
        v = str(env.get(key) or "auto").strip()
        return None if v not in ("0", "1") else v == "1"
    te, tr = explicit("H3IMG_TE_STREAM"), explicit("H3IMG_TRANSFORMER_STREAM")
    if te is None or tr is None:
        if vram_mib is None:
            budget = None
        else:
            total = vram_mib / 1024
            want = str(env.get("H3IMG_VRAM_GB") or "auto").strip().lower()
            requested = _num(want, total) if want != "auto" else total
            budget = min(requested, total - H3IMG_CONTEXT_GIB - _num(env.get("H3IMG_VRAM_RESERVE_GB"), 1.0))
        if te is None:
            te = budget is not None and budget < H3IMG_TE_STREAM_BELOW_GIB
        if tr is None:
            tr = budget is not None and budget < H3IMG_TR_STREAM_BELOW_GIB
    return bool(te), bool(tr)


def h3image_reads_disk(env: dict, ram_bytes: Optional[int], te: bool, tr: bool) -> bool:
    """流す原本をディスク(file / mmap)から読むか。auto はホスト RAM 48GiB 未満で file(engine.py)。RAM が分からなければ pinned。"""
    def disk(key):
        v = str(env.get(key) or "auto").strip().lower()
        if v in ("file", "mmap"):
            return True
        if v == "pinned":
            return False
        return ram_bytes is not None and ram_bytes / GiB < H3IMG_PINNED_MIN_GIB
    return (te and disk("H3IMG_TE_HOST")) or (tr and disk("H3IMG_TRANSFORMER_HOST"))


def needs_staging(component: str, cfg: Settings = None, plat: str = None, vram_mib: Optional[int] = None,
                  ram_bytes: Optional[int] = None, env: dict = None) -> bool:
    """このエンジンの毎回読む重みを作業場へ写すか。倉庫に置いたエンジンだけ。stage = always / never はそのまま、auto はエンジンの規則。
    env はエンジンが受け取る環境変数(H3_PROFILE・H3_GROUP_STREAM_HOST などの明示を見る)。"""
    cfg = cfg or config.settings
    if component not in STAGED_COMPONENTS or not is_external(component, cfg):
        return False
    m = stage_mode(cfg)
    if m != "auto":
        return m == "always"
    env = {} if env is None else env
    if component == "h3":
        return h3_group(env, vram_mib) and h3_file_host(env, plat, ram_bytes)
    te, tr = h3image_streams(env, vram_mib)
    return h3image_reads_disk(env, ram_bytes, te, tr)


# ---- 毎回読む重みの組 ----

def _steps_of(needs, env: dict) -> int:
    try:
        steps = int(needs) if needs not in (None, "") else None
    except (TypeError, ValueError):
        steps = None
    return steps if steps in h3imgcache.STEP_TAGS else h3imgcache.default_steps(env)


def h3image_cache_rel(steps, env: dict = None) -> str:
    env = env or {}
    q = str(env.get("H3IMG_TRANSFORMER_QUANT") or "").strip()
    quant = q if q in h3imgcache.QUANT_DIRS else H3IMG_STREAM_QUANT
    return f"{H3IMG_CACHE}/{h3imgcache.QUANT_DIRS[quant]}{h3imgcache.STEP_TAGS[_steps_of(steps, env)]}"


def needs_variants(component: str) -> tuple:
    """仕事によって変わる組の種類(上限の自動の計算に使う)。"""
    if component == "h3":
        return H3_NEEDS
    if component == "h3image":
        return tuple(h3imgcache.STEP_TAGS)
    return (None,)


# ---- 近道(シンボリックリンク / ジャンクション) ----

def is_link(p) -> bool:
    """シンボリックリンクか Windows のジャンクション(どちらも中身を辿らずに消せる)。"""
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def _strip_prefix(p: str) -> str:
    return p[4:] if p.startswith("\\\\?\\") else p


def link_target(p) -> Optional[str]:
    try:
        return _strip_prefix(os.readlink(p))
    except (OSError, ValueError):
        return None


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(_strip_prefix(str(a)))) == os.path.normcase(os.path.abspath(_strip_prefix(str(b))))


def remove_link(p) -> None:
    """近道だけを消す(リンク先の中身は触らない)。Windows のジャンクションは rmdir で消える。"""
    try:
        os.unlink(p)
    except OSError:
        os.rmdir(p)


def _default_junction():
    import _winapi            # Windows だけ
    return _winapi.CreateJunction


def make_link(target: Path, link: Path, plat: str = None, junction: Callable = None) -> bool:
    """link に target への近道を作る。Windows: フォルダはジャンクション(管理者権限が要らない)、ファイルはシンボリックリンク
    (開発者モードでないと作れない)を試し、だめならハードリンク(同じドライブだけ)。作れなければ False(その名前は農場に置かない)。"""
    target, link = Path(target), Path(link)
    if _is_win(plat):
        if target.is_dir():
            (junction or _default_junction())(str(target), str(link))
            return True
        for make in (lambda: os.symlink(target, link), lambda: os.link(target, link)):
            try:
                make()
                return True
            except OSError:
                continue
        log.warning("作業場に %s への近道を作れません(Windows のファイルの近道は開発者モードが要ります)。農場に置きません", target)
        return False
    os.symlink(target, link, target_is_directory=target.is_dir())
    return True


# ---- 大きさ ----

def tree_stat(p: Path) -> tuple:
    """(バイト数, いちばん新しい更新時刻)。フォルダは中のファイルの合計。無ければ (0, 0)。"""
    p = Path(p)
    try:
        if p.is_file():
            st = p.stat()
            return st.st_size, st.st_mtime
        if not p.is_dir():
            return 0, 0.0
        size, newest = 0, p.stat().st_mtime
        for root, _dirs, files in os.walk(p, followlinks=True):
            for f in files:
                try:
                    st = os.stat(os.path.join(root, f))
                except OSError:
                    continue
                size += st.st_size
                newest = max(newest, st.st_mtime)
        return size, newest
    except OSError:
        return 0, 0.0


def _fmt_gb(value: float, total: float) -> str:
    return f"{value:.0f}" if total >= 10 else f"{value:.1f}"


def _eta_text(seconds: float) -> str:
    return f"残り 約 {max(1, round(seconds / 60))} 分" if seconds >= 120 else f"残り 約 {max(1, round(seconds))} 秒"


class _Meter:
    """写した量・速さ・残り時間を、1 秒おきに report へ書く(最初の 512MB で速さを測ってから残り時間を出す)。"""

    def __init__(self, total: int, report: Callable, cancel: threading.Event):
        self.total, self.report, self.cancel = max(1, int(total)), report, cancel
        self.done, self.t0 = 0, time.monotonic()
        self.last = self.t0                   # 始めの文は呼ぶ側が出す
        self.slow = False

    def mbps(self) -> Optional[float]:
        dt = time.monotonic() - self.t0
        return self.done / dt / 1e6 if dt > 0 and self.done >= min(PROBE_BYTES, self.total) else None

    def text(self) -> str:
        d, t = self.done / GiB, self.total / GiB
        base = f"外付けから内蔵へ写しています {_fmt_gb(d, t)}/{_fmt_gb(t, t)}GB"
        speed = self.mbps()
        if speed is None or self.done >= self.total:
            return base
        self.slow = speed < SLOW_MBPS
        out = f"{base}({_eta_text((self.total - self.done) / (speed * 1e6))})"
        return f"{out}。{SLOW_HINT}" if self.slow else out

    def add(self, n: int) -> None:
        if self.cancel.is_set():
            raise _Cancelled()
        self.done += n
        now = time.monotonic()
        if now - self.last >= REPORT_EVERY_S:
            self.last = now
            self.report(self.text(), progress=True)


def copy_tree(src: Path, dst: Path, meter: Optional[_Meter] = None) -> None:
    """src(フォルダかファイル)を dst に写す(dst は無い前提)。ファイルごとに fsync して更新時刻も写す(写しを倉庫と比べるため)。"""
    src, dst = Path(src), Path(dst)
    if src.is_file():
        _copy_file(src, dst, meter)
        return
    dst.mkdir(parents=True)
    for root, dirs, files in os.walk(src, followlinks=True):
        out = dst / os.path.relpath(root, src)
        for d in dirs:
            (out / d).mkdir(exist_ok=True)
        for f in files:
            _copy_file(Path(root) / f, out / f, meter)
    shutil.copystat(src, dst)


def _copy_file(src: Path, dst: Path, meter: Optional[_Meter]) -> None:
    buf = bytearray(CHUNK)
    view = memoryview(buf)
    with open(src, "rb", buffering=0) as fi, open(dst, "wb", buffering=0) as fo:
        while True:
            n = fi.readinto(buf)
            if not n:
                break
            fo.write(view[:n])
            if meter is not None:
                meter.add(n)
        os.fsync(fo.fileno())
    shutil.copystat(src, dst)


def _rmtree(p: Path) -> None:
    if is_link(p):
        remove_link(p)
    elif Path(p).is_dir():
        shutil.rmtree(p)
    elif Path(p).exists():
        os.unlink(p)


# ---- 作業場 ----

class Storage:
    """倉庫と作業場の操作(農場・写し・消す・取り込み・記録)と、画面に出す状態。scheduler がエンジンを載せる前に prepare を呼ぶ。

    cfg は呼ぶたびに読む(setup の後に [storage] を読み直したとき、そのまま効くように)。vram_mib / ram_bytes は判定に使う
    総 VRAM(MiB)と搭載 RAM(バイト)を返す関数(テストで差し替える)。junction は Windows のジャンクションを作る関数。"""

    def __init__(self, cfg: Settings = None, plat: str = None, junction: Callable = None,
                 vram_mib: Callable = None, ram_bytes: Callable = None, mode: str = "exclusive"):
        self.cfg = cfg or config.settings
        self.plat = plat
        self.junction = junction
        self._vram_fn, self._ram_fn = vram_mib, ram_bytes
        self._vram_cache = None
        self.mode = mode                       # exclusive / share(share は複数のエンジンの組が同時に要る。上限の自動の計算に使う)
        self.decisions: dict = {}              # エンジン -> 最後に載せたときの「写す構成か」
        self.current: dict = {}                # エンジン -> 最後に載せたときの組(他のエンジンを載せるときに消さない)
        self.staging: dict = {}                # エンジン -> 写している間の進み具合の文
        self.last_error: Optional[str] = None
        self._lock = asyncio.Lock()            # 写すのは 1 つずつ
        self._index_lock = threading.Lock()
        self._cancel = threading.Event()
        self._sizes: dict = {}                 # 倉庫の中の相対パス -> (測った時刻, バイト数, 更新時刻)

    # ---- 場所と判定 ----

    @property
    def ext(self) -> Optional[Path]:
        return external_root(self.cfg)

    @property
    def hot(self) -> Path:
        return hot_root(self.cfg)

    def is_external(self, component: str) -> bool:
        return is_external(component, self.cfg)

    def connected(self, refresh: bool = False) -> bool:
        return connected(self.cfg, refresh)

    def vram_mib(self) -> Optional[int]:
        if self._vram_fn is not None:
            return self._vram_fn()
        if self._vram_cache is None:
            from .gpu import smi_mib
            self._vram_cache = (smi_mib("total"),)
        return self._vram_cache[0]

    def ram_bytes(self) -> Optional[int]:
        if self._ram_fn is not None:
            return self._ram_fn()
        try:
            import psutil
            return psutil.virtual_memory().total
        except Exception:  # noqa: BLE001
            return None

    def default_env(self, component: str) -> dict:
        """エンジンを載せる前(状態の表示・上限の計算)に判定に使う環境: 管理役の環境 + 設定の env + 既定のステップ数。"""
        env = {**os.environ, **self.cfg.component_env(component)}
        if component == "h3" and h3config.light_active(self.cfg, self.vram_mib()):
            env["H3_PROFILE"] = H3_LITE_TIER
        if component == "h3image":
            env.setdefault("H3IMG_STEPS", str(h3imgcache.default_steps(env)))
        return env

    def streaming(self, component: str, env: dict = None) -> bool:
        env = self.default_env(component) if env is None else env
        return needs_staging(component, self.cfg, self.plat, self.vram_mib(), self.ram_bytes(), env)

    def decided(self, component: str) -> bool:
        """最後に載せたときの判定(まだ載せていなければ、いまの環境で判定する)。"""
        if component in self.decisions:
            return self.decisions[component]
        return self.streaming(component)

    def env_for(self, component: str, streaming: bool) -> dict:
        return engine_env(component, self.cfg, streaming)

    def working_set(self, component: str, needs=None, env: dict = None) -> list:
        """毎回読む重みの組(倉庫の中の相対パス)。H3: needs = "ref" なら参照モード用、それ以外は本体 + VAE デコーダ + 投影 TE。
        VAE デコーダは、エンジンが作った int8 の写しがあって使う設定ならそれ、無ければ fp16 の写し。
        H3-Image: needs = ステップ数(None ならエンジンの既定)のキャッシュ + テキストエンコーダ。"""
        env = self.default_env(component) if env is None else env
        if component == "h3":
            names = self._names(H3_PREQUANT)
            int8 = [H3_VAE_INT8] if H3_VAE_INT8 in names and h3_vae_int8(env, self.vram_mib()) else []
            if h3_lite_tier(env):          # 4bit の本体 + デコーダの int8 + 投影 TE(映像 VAE の fp16 はエンジンのフォルダにあるので、写さない)
                units = [h3cache.LITE_REF_CACHE if needs == "ref" else h3cache.LITE_BASE_CACHE] + int8
            else:
                units = [H3_REF if needs == "ref" else H3_BASE] + (int8 or [H3_VAE])
            return [f"{H3_PREQUANT}/{n}" for n in units + [n for n in names if n.startswith(H3_TE_PROJ_PREFIX)]]
        if component == "h3image":
            return [h3image_te_rel(self.cfg), h3image_cache_rel(needs, env)]
        return []

    def needs_key(self, component: str, needs=None):
        """仕事の組の見分け(H3: "base" / "ref"、H3-Image: ステップ数のキャッシュ。ほかは None)。載っているエンジンが、まだ読んでいない組を
        要るかを見る(写さない構成でも、H3 は参照モード用の本体を最初の参照モードの仕事で、H3-Image はステップ数のキャッシュを読む)。"""
        if component == "h3":
            return "ref" if needs == "ref" else "base"
        if component == "h3image":
            return h3image_cache_rel(needs, self.default_env(component))
        return None

    def _names(self, rel: str) -> list:
        """倉庫(外れていれば農場)のフォルダ rel の中の名前(作りかけ・隠しは除く)。"""
        base = (self.ext if self.connected() else self.hot)
        try:
            names = sorted(e.name for e in os.scandir(base / rel))
        except OSError:
            return []
        return [n for n in names if not _skip_name(n)]

    # ---- 記録(.hot.json) ----

    def index_path(self) -> Path:
        return self.hot / HOT_INDEX

    def load_index(self) -> dict:
        try:
            data = json.loads(self.index_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}

    def save_index(self, index: dict) -> None:
        with self._index_lock:
            p = self.index_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(p.name + ".part")
            tmp.write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, p)

    def staged(self, rel: str, index: dict = None) -> bool:
        """作業場に実体の写しがあるか(記録にあり、近道でない)。"""
        index = self.load_index() if index is None else index
        p = self.hot / rel
        return rel in index and p.exists() and not is_link(p)

    def _fresh(self, rel: str, index: dict) -> bool:
        """写しがあり、倉庫の中身が写した後に新しくなっていない。"""
        if not self.staged(rel, index):
            return False
        _, mtime = self.size_of(rel, refresh=True)
        return mtime <= float(index[rel].get("source_mtime") or 0) + 1.0

    def size_of(self, rel: str, refresh: bool = False) -> tuple:
        """倉庫の中の rel の (バイト数, 更新時刻)。SIZE_CACHE_S のあいだ覚える。外れていれば記録の大きさ。"""
        now = time.monotonic()
        hit = self._sizes.get(rel)
        if hit and not refresh and now - hit[0] < SIZE_CACHE_S:
            return hit[1], hit[2]
        if self.ext is not None and self.connected():
            size, mtime = tree_stat(self.ext / rel)
        else:
            entry = self.load_index().get(rel) or {}
            size, mtime = int(entry.get("size") or 0), float(entry.get("source_mtime") or 0)
        self._sizes[rel] = (now, size, mtime)
        return size, mtime

    def used_bytes(self, index: dict = None) -> int:
        index = self.load_index() if index is None else index
        return sum(int(e.get("size") or 0) for rel, e in index.items() if self.staged(rel, index))

    # ---- 上限 ----

    def set_bytes(self, units: Iterable[str]) -> int:
        return sum(self.size_of(u)[0] for u in units)

    def largest_set_bytes(self, component: str) -> int:
        return max((self.set_bytes(self.working_set(component, v)) for v in needs_variants(component)), default=0)

    def hot_limit_bytes(self) -> int:
        """作業場の上限。hot_limit_gb があればそれ。auto は、この PC で写す構成のエンジンの、いちばん大きな組
        (share は同時に載るので各エンジンの合計)+ 1 割。最低 20GB。大きさは倉庫の実際の大きさで数える。"""
        fixed = hot_limit_setting(self.cfg)
        if fixed is not None:
            return int(fixed * GiB)
        sizes = [self.largest_set_bytes(c) for c in STAGED_COMPONENTS if self.is_external(c) and self.decided(c)]
        largest = (sum(sizes) if self.mode == "share" else max(sizes, default=0))
        return max(MIN_HOT_LIMIT, int(largest * HOT_LIMIT_MARGIN))

    # ---- 農場 ----

    def ensure_link(self, rel: str) -> None:
        """農場の rel を倉庫への近道にする(実体の写しやエンジンが作ったものはそのまま。倉庫に無ければ何もしない)。"""
        p, target = self.hot / rel, self.ext / rel
        if is_link(p):
            if _same_path(link_target(p) or "", target):
                return
            remove_link(p)
        elif p.exists():
            return
        if not target.exists():
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        make_link(target, p, self.plat, self.junction)

    def build_farm(self, component: str, units: Iterable[str] = ()) -> None:
        """農場を作り直す: 倉庫のフォルダの中身を 1 つずつ近道に(写したものは実体のまま)。倉庫から消えたものの近道は外す。
        組の中で農場のフォルダの外にあるもの(H3-Image のテキストエンコーダ)も近道にする。外れているときは何もしない。"""
        if self.ext is None or not self.connected():
            return
        farms = FARM_DIRS.get(component, ())
        for d in farms:
            here = self.hot / d
            if is_link(here):
                remove_link(here)
            here.mkdir(parents=True, exist_ok=True)
            try:
                names = [e.name for e in os.scandir(self.ext / d)]
            except OSError:
                names = []
            for n in names:
                if not _skip_name(n):
                    self.ensure_link(f"{d}/{n}")
            for e in list(os.scandir(here)):
                if is_link(e.path) and not (self.ext / d / e.name).exists():
                    remove_link(e.path)
        for rel in units:
            if not any(rel.startswith(d + "/") for d in farms):
                self.ensure_link(rel)

    # ---- 取り込み(エンジンが農場に作ったもの → 倉庫) ----

    def adopt_new(self, component: str, report: Callable = None) -> list:
        """エンジンが農場に作った実体のフォルダ(初回起動時の投影 TE のキャッシュなど)で、倉庫に無いものを倉庫へ写して取り込む
        (作業場には写しとして残す)。エンジンが止まっているときに呼ぶ。取り込んだ相対パスを返す。"""
        report = report or _no_report
        if self.ext is None or not self.connected():
            return []
        index, adopted = self.load_index(), []
        for d in FARM_DIRS.get(component, ()):
            try:
                entries = list(os.scandir(self.hot / d))
            except OSError:
                continue
            for e in entries:
                rel = f"{d}/{e.name}"
                if _skip_name(e.name) or is_link(e.path) or rel in index:
                    continue
                dst = self.ext / rel
                if not dst.exists():
                    report(f"エンジンが作った {e.name} を外付けにも写しています")
                    tmp = dst.parent / f".{dst.name}.part"
                    try:
                        _rmtree(tmp)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        copy_tree(Path(e.path), tmp)
                        os.replace(tmp, dst)
                    except OSError as err:
                        log.warning("%s を倉庫に写せませんでした(作業場に残します): %s", rel, err)
                        _rmtree_quiet(tmp)
                        continue
                    adopted.append(rel)
                size, mtime = tree_stat(dst)
                index[rel] = {"component": component, "size": size, "last_used": time.time(), "source_mtime": mtime}
        if adopted or index != self.load_index():
            self.save_index(index)
        return adopted

    # ---- 写す・消す ----

    def stage(self, component: str, units: list, report: Callable = None, protect: Iterable[str] = ()) -> dict:
        """組を作業場へ写す(写してあり新しいものは飛ばす)。上限を超える分は、守るもの(いま載っている・仕事中のエンジンの組と、この組)
        以外を長く使っていない順に消してから写す。消せない・空きが足りない・写せないものは写さずに倉庫から直接読む(農場は近道のまま)。
        {"copied": [...], "direct": [...], "evicted": [...], "bytes": 写した量, "seconds": かかった秒, "mbps": 速さ}。"""
        report = report or _no_report
        index = self.load_index()
        protect = set(protect) | set(units)
        todo = [u for u in units if (self.ext / u).exists() and not self._fresh(u, index)]
        out = {"copied": [], "direct": [], "evicted": [], "bytes": 0, "seconds": 0.0, "mbps": None}
        sizes = {u: self.size_of(u, refresh=True)[0] for u in todo}
        limit, used = self.hot_limit_bytes(), self.used_bytes(index)
        plan = []
        for u in todo:
            if self.staged(u, index):       # 倉庫が新しくなった写し: 写し直す(数えている分を先に返す)
                used -= int(index[u].get("size") or 0)
            while used + sizes[u] > limit:
                victim = self._lru(index, protect)
                if victim is None:
                    break
                freed = int(index[victim].get("size") or 0)
                if self.evict(victim, index):
                    used -= freed
                    out["evicted"].append(victim)
                    report(f"作業場の {Path(victim).name} を消しました(しばらく使っていないため)")
                else:
                    protect.add(victim)     # Windows で開いているファイルは消せない: 写しを残す
            if used + sizes[u] > limit or self._free_bytes() < sizes[u] + FREE_MARGIN:
                out["direct"].append(u)
                report(f"作業場に空きが足りないので、{Path(u).name} は外付けから直接読みます(生成が遅くなります)")
                continue
            plan.append(u)
            used += sizes[u]
        if plan:
            meter = _Meter(sum(sizes[u] for u in plan), report, self._cancel)
            self.staging[component] = meter.text()

            def tracked(text, progress=False):
                self.staging[component] = text
                report(text, progress=progress)
            meter.report = tracked
            tracked(meter.text(), progress=True)
            t0 = time.monotonic()
            try:
                for u in plan:
                    try:
                        self._copy_in(u, meter)
                    except _Cancelled:
                        raise
                    except OSError as err:
                        log.warning("%s を作業場に写せませんでした: %s", u, err)
                        out["direct"].append(u)
                        report(f"{Path(u).name} を内蔵に写せませんでした({err})。外付けから直接読みます(生成が遅くなります)")
                        continue
                    size, mtime = tree_stat(self.ext / u)
                    index[u] = {"component": component, "size": size, "last_used": time.time(), "source_mtime": mtime}
                    self.save_index(index)
                    out["copied"].append(u)
            finally:
                self.staging.pop(component, None)
            out["seconds"] = time.monotonic() - t0
            out["bytes"] = meter.done
            out["mbps"] = meter.done / out["seconds"] / 1e6 if out["seconds"] > 0 else None
            if out["copied"]:
                text = (f"外付けから内蔵へ写しました({meter.done / GiB:.1f}GB、{out['seconds']:.0f} 秒、"
                        f"{out['mbps'] or 0:.0f}MB/s)")
                report(f"{text}。{SLOW_HINT}" if meter.slow else text)
        now = time.time()
        for u in units:
            if u in index and self.staged(u, index):
                index[u]["last_used"] = now
        self.save_index(index)
        return out

    def _copy_in(self, rel: str, meter: _Meter) -> None:
        """倉庫の rel を作業場へ: 一時的な名前(.<名前>.part)に写してから置き換える(作りかけを残さない)。"""
        src, dst = self.ext / rel, self.hot / rel
        tmp = dst.parent / f".{dst.name}.part"
        dst.parent.mkdir(parents=True, exist_ok=True)
        _rmtree_quiet(tmp)
        try:
            copy_tree(src, tmp, meter)
            if is_link(dst):
                remove_link(dst)
            elif dst.exists():                  # 古い写し(倉庫が新しくなった): どかしてから消す
                old = dst.parent / f".{dst.name}.old"
                _rmtree_quiet(old)
                os.replace(dst, old)
                _rmtree_quiet(old)
            os.replace(tmp, dst)
        except BaseException:
            _rmtree_quiet(tmp)
            if not dst.exists() and not is_link(dst):
                try:
                    self.ensure_link(rel)     # 近道を戻す(倉庫から直接読めるように)
                except OSError:
                    pass
            raise

    def _lru(self, index: dict, protect: set) -> Optional[str]:
        cands = [r for r in index if r not in protect and self.staged(r, index)]
        return min(cands, key=lambda r: float(index[r].get("last_used") or 0), default=None)

    def evict(self, rel: str, index: dict = None) -> bool:
        """写しを消して近道に戻す。先に名前を変えてから消す(Windows で開いているファイルがあると名前を変えられないので、そのときは
        写しを残して False)。index を渡せば、そこからも外す(保存は呼ぶ側)。"""
        p = self.hot / rel
        if not p.exists() or is_link(p):
            if index is not None:
                index.pop(rel, None)
            return True
        gone = p.parent / f".{p.name}.evict"
        try:
            _rmtree_quiet(gone)
            os.replace(p, gone)
        except OSError as err:
            log.info("作業場の %s を消せません(使用中かもしれません。残します): %s", rel, err)
            return False
        _rmtree_quiet(gone)
        if index is not None:
            index.pop(rel, None)
        try:
            if self.connected():
                self.ensure_link(rel)
        except OSError as err:
            log.warning("%s の近道を作れません: %s", rel, err)
        return True

    def _free_bytes(self) -> int:
        p = self.hot
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            return shutil.disk_usage(p).free
        except OSError:
            return 0

    def stop(self) -> None:
        """管理役を止めるとき: 写している途中なら止める(作りかけの .part は消す)。"""
        self._cancel.set()

    # ---- エンジンを載せる前(scheduler から) ----

    async def prepare(self, component: str, report: Callable = None, needs=None, env: dict = None, engine_alive: bool = False,
                      protect: Iterable[str] = (), streaming: Optional[bool] = None, ready: bool = False) -> bool:
        """倉庫に置いたエンジンを載せる前に呼ぶ。外付けを確かめ、写す構成なら組を作業場へ写す(農場も作り直す)。写す構成かを返す。
        外付けが外れていれば StorageMissing。ただし ready(載っているエンジンの次の仕事)で、この仕事の組が写してあれば、そのまま使う。
        内蔵のエンジンは何もしない(False)。"""
        report = report or _no_report
        if not self.is_external(component):
            return False
        streaming = self.streaming(component, env) if streaming is None else streaming
        self.decisions[component] = streaming
        units = self.working_set(component, needs, env) if streaming else []
        self.current[component] = units
        if not self.connected(refresh=True):
            index = self.load_index()
            if ready and streaming and units and all(self.staged(u, index) for u in units):
                report(OFFLINE_LOADED)
                now = time.time()
                for u in units:
                    index[u]["last_used"] = now
                self.save_index(index)
                return streaming
            raise StorageMissing(missing_job_message(self.cfg))
        if not streaming:
            return False
        async with self._lock:
            try:
                farm_ok = await asyncio.to_thread(self._prepare_sync, component, units, report, engine_alive, set(protect))
            except _Cancelled:
                raise StorageMissing(msg("{label} の重みを写している途中で止めました", label=LABELS.get(component, component)))
        if not self.connected(refresh=True):        # 写している間に外れた
            raise StorageMissing(missing_job_message(self.cfg))
        if not farm_ok and not engine_alive:
            # 農場を作れなかった(作業場に書けない・ジャンクションを作れない): 空の農場を指させず、倉庫から直接読ませる
            self.decisions[component], self.current[component] = False, []
            return False
        return streaming

    def _prepare_sync(self, component: str, units: list, report: Callable, engine_alive: bool, protect: set) -> bool:
        """取り込み → 農場 → 写す。農場を作れなければ False(写すのもやめる)。"""
        self.last_error = None
        try:
            if not engine_alive:
                self.adopt_new(component, report)
            self.build_farm(component, units)
        except OSError as err:
            self.last_error = f"作業場の準備に失敗しました: {err}"
            log.exception("作業場の準備に失敗: %s", component)
            report(f"作業場の準備に失敗しました({err})。外付けから直接読みます(生成が遅くなります)")
            return False
        try:
            self.stage(component, units, report, protect)
        except OSError as err:              # 記録が書けない、など(写せなかったものは近道のまま = 倉庫から直接読む)
            self.last_error = f"作業場の準備に失敗しました: {err}"
            log.exception("作業場への写しに失敗: %s", component)
            report(f"作業場の準備に失敗しました({err})。外付けから直接読みます(生成が遅くなります)")
        return True

    # ---- 画面 ----

    def component_state(self, component: str, loaded: bool = False) -> Optional[dict]:
        """エンジンの欄に出す {"state": "ok" | "missing" | "staging", "message"}。内蔵のエンジンは None。
        loaded = いま載っている(ready の)エンジン。外付けが外れていても、止めるまではそのまま使える。"""
        if not self.is_external(component):
            return None
        if component in self.staging:
            return {"state": "staging", "message": self.staging[component]}
        if self.connected():
            return {"state": "ok", "message": ""}
        if loaded:
            return {"state": "ok", "message": OFFLINE_LOADED}
        return {"state": "missing", "message": missing_message(self.cfg)}

    def status(self, loaded: Iterable[str] = ()) -> dict:
        """/api/storage の形(relocalizing・progress_text・error は main が導入役の様子で埋める)。loaded = いま載っているエンジン。"""
        ext = self.ext
        index = self.load_index()
        staged = [{"component": e.get("component"), "name": Path(rel).name, "size_gb": round(int(e.get("size") or 0) / GiB, 1),
                   "last_used": e.get("last_used")} for rel, e in sorted(index.items()) if self.staged(rel, index)]
        missing = []
        for c in external_components(self.cfg):
            st = self.component_state(c, loaded=c in loaded)
            if st and st["state"] == "missing":
                missing.append({"component": c, "label": LABELS.get(c, c), "size_gb": approx_gb(c)})
        return {"mode": mode(self.cfg), "external_dir": str(ext) if ext else "", "connected": self.connected(),
                "hot_dir": str(self.hot), "hot_limit_gb": round(self.hot_limit_bytes() / GiB, 1),
                "hot_used_gb": round(self.used_bytes(index) / GiB, 1), "staged": staged, "missing": missing,
                "relocalizing": None, "progress_text": next(iter(self.staging.values()), None), "error": self.last_error}


def _skip_name(name: str) -> bool:
    """作りかけ(.part / .tmp / .evict / .old)と隠しファイル(目印・記録)は、農場にも組にも入れない。"""
    return name.startswith(".") or name.endswith((".part", ".tmp"))


def _rmtree_quiet(p: Path) -> None:
    try:
        _rmtree(p)
    except FileNotFoundError:
        pass
    except OSError as err:
        log.warning("消せませんでした: %s(%s)", p, err)


def _no_report(text, progress=False) -> None:
    log.info("%s", text)
