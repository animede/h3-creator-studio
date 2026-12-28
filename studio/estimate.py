# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""動画(MiniMax-H3)1 本の予想時間(docs/SPEC.md「予想時間」)。LLM は使わず、実測と式だけで出す。

式: 秒 = F + K × 仕事量。仕事量は x + 0.074x²(x = 幅 × 高さ × 秒 ÷ 100 万)。F は大きさによらずかかる時間(重みの受け渡し・参照の読み取り)、
K は GPU の速さで決まる。x² の係数は、同じ PC で大きさと長さだけを変えた 5 通りの記録(448×768・5 秒 〜 1344×768・10 秒)が 1% 以内で合う値。

F と K の出どころ(上から順に、あるものを使う):
1. この PC の記録(台帳の timings。同じ GPU・同じ構成)。式の予想との比を掛けるので、ノート PC の電力や SSD の速さの違いもここで合う。
2. 実機で測った GPU の値(MEASURED)。
3. 測った GPU と近い型番: 世代ごとの式に、公表の計算性能(GPUS。TFLOPS)を当てはめる。
どれも無ければ「まだ分かりません」(basis = none)。待ち時間と、エンジンの起動・読み込みは含まない。
"""
import math
import re
import statistics
from typing import Optional

from . import config, edition, h3config

SHAPE = 0.074
TEXT_MODES, REF_MODES = ("t2va", "fl2va"), ("ref2va",)
MODES = TEXT_MODES + REF_MODES            # 静止画(t2i / ref2i)は測っていないので出さない

# 型番 -> (世代, 計算性能 TFLOPS)。公表値(ブースト時)。電力の上限で公表値まで出ない 3 つ(PRO 5000 / PRO 6000 / 4060 Laptop)は、実測から逆算した値
GPUS = {
    "RTX 3050": (30, 9.1), "RTX 3050 6GB": (30, 6.8), "RTX 3060": (30, 12.7), "RTX 3060 TI": (30, 16.2), "RTX 3070": (30, 20.3), "RTX 3070 TI": (30, 21.7),
    "RTX 3080": (30, 29.8), "RTX 3080 TI": (30, 34.1), "RTX 3090": (30, 35.6), "RTX 3090 TI": (30, 40.0),
    "RTX A2000": (30, 8.0), "RTX A4000": (30, 19.2), "RTX A4500": (30, 23.7), "RTX A5000": (30, 27.8), "RTX A6000": (30, 38.7),
    "RTX 4060 LAPTOP": (40, 9.5), "RTX 4060": (40, 15.1), "RTX 4060 TI": (40, 22.1), "RTX 4070": (40, 29.1), "RTX 4070 SUPER": (40, 35.5),
    "RTX 4070 TI": (40, 40.1), "RTX 4070 TI SUPER": (40, 44.1), "RTX 4080": (40, 48.7), "RTX 4080 SUPER": (40, 52.2), "RTX 4090": (40, 82.6),
    "RTX 4000 SFF ADA": (40, 19.2), "RTX 4000 ADA": (40, 26.7), "RTX 5000 ADA": (40, 65.3), "RTX 6000 ADA": (40, 91.1),
    "RTX 5060": (50, 19.2), "RTX 5060 TI": (50, 23.7), "RTX 5070": (50, 30.9), "RTX 5070 TI": (50, 43.9), "RTX 5080": (50, 56.3), "RTX 5090": (50, 104.8),
    "RTX PRO 4000": (50, 46.9), "RTX PRO 5000": (50, 51.0), "RTX PRO 6000": (50, 120.0),
}
# ノート向けの公表値。実際に出る性能は電力で大きく変わる(4060 Laptop は公表 14.6 に対して、約 35W の実測から逆算して 9.5)ので、LAPTOP_RATIO を掛けて幅も広げる
LAPTOPS = {"RTX 3060 LAPTOP": (30, 10.9), "RTX 3070 LAPTOP": (30, 15.9), "RTX 3080 LAPTOP": (30, 19.0),
           "RTX 4050 LAPTOP": (40, 9.0), "RTX 4070 LAPTOP": (40, 15.6), "RTX 4080 LAPTOP": (40, 33.9), "RTX 4090 LAPTOP": (40, 39.7)}
LAPTOP_RATIO = 0.65
# 実機で測った (F, K)。(型番, 構成)。MV の場面 768×448・5 秒と、文章から動画 768×768・5 秒の 2 点から(checks/ の 2026-12-25〜26。3050 の 4bit だけは
# スタジオの MV 288×512・5.4 秒の 1 点)
MEASURED = {("RTX 3050 6GB", "int8"): (66, 121), ("RTX 3050 6GB", "light"): (32, 105), ("RTX 3060", "int8"): (29, 73.4),
            ("RTX 4060 TI", "int8"): (47, 24.1), ("RTX 4060 LAPTOP", "light"): (19, 44.9)}
# 世代ごとの (F, K × TFLOPS)。28GiB 未満の int8。30 系は 3060(3080 Ti・A4000 の実測と 8% 以内で合う)、40・50 系は 4060 Ti と、16GB 相当に絞った PRO 5000 から
SMALL_INT8 = {30: (29, 935), 40: (36, 532), 50: (36, 532)}
LIGHT_RATIO = (0.45, 0.8)                 # 4bit の int8 に対する比(PRO 5000 を 16GB 相当に絞った実測。3050・4060 Laptop の実機とも合う)
# 28GiB 以上の構成: (F, K × TFLOPS)。PRO 6000 の実測(README「3.0.0 で入ったもの」の表)から。高画質(48GB)と最高画質(高速)、30 ステップで回る最高画質は、式に足る実測が無い
LARGE = {("standard", "ref"): (17, 722), ("standard-fast", "ref"): (3, 722), ("standard", "text"): (8, 470),
         ("best", "ref"): (40, 890), ("best", "text"): (13, 765)}
LEAN_RATIO = 1.12                         # 32GB 級(28GiB 以上 40GiB 未満)は、標準の構成のデノイズが 1 割強遅い(H3_LEAN_BLOCK)

# 予想の幅(下, 上)。上を広めにして、短く言いすぎないようにする。own / own_scaled は、開発機の過去の 184 場面を古い順に予想し直して決めた(docs/SPEC.md)
SPREAD = {"own": (0.10, 0.20), "own_scaled": (0.15, 0.20), "gpu": (0.15, 0.20), "similar": (0.25, 0.35)}
FEW_EXTRA = 0.05                          # この PC の記録が 1 本だけのとき、幅の上下に足す
FAR_EXTRA = 0.10                          # 測った範囲(10 秒・仕事量 18)を超える大きさ、参照が多いときに足す
FAR_WORK, FAR_SECONDS = 18.0, 10.0
LAPTOP_EXTRA = GENERIC_EXTRA = 0.10     # ノート向け(電力が分からない)・表に無い GPU を記録だけから出すときに足す
MIN_SECONDS = 5                           # MV・ショート動画の短い場面も、エンジンは 5 秒で作る
OWN_LAST, OWN_MIN_EXACT = 5, 2            # 新しいほうから何本を見るか・同じ設定の記録が何本あれば、そのまま使うか
NONE = {"seconds": None, "low": None, "high": None, "basis": "none", "samples": 0}      # 分からないときの答え
GENERIC = (30, 40)                        # 表に無い GPU で、記録との比を取るための仮の値
READY_STEP = "準備完了"                    # scheduler が、もう載っているエンジンに出す唯一の経過


def work(width: int, height: int, seconds: float) -> float:
    x = width * height * seconds / 1e6
    return x + SHAPE * x * x


def gpu_key(name: Optional[str], total_mib: Optional[int] = None) -> str:
    """nvidia-smi の名前を GPUS の型番にそろえる("NVIDIA GeForce RTX 4060 Laptop GPU" -> "RTX 4060 LAPTOP")。知らない型番は、そろえた名前のまま返す。"""
    s = re.sub(r"\b(NVIDIA|GEFORCE|GPU|GENERATION|BLACKWELL|WORKSTATION|EDITION|SERVER|\d+GB)\b", " ", str(name or "").upper())
    s = " ".join(s.split())
    if s == "RTX 3050" and total_mib and total_mib < 7000:      # 6GB 版と 8GB 版は、同じ名前で別の性能
        return "RTX 3050 6GB"
    return s


def config_key(cfg=None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> Optional[str]:
    """速さの違う構成の名前: light(4bit。ライト版の動画も同じ)/ int8(28GiB 未満)/ standard / high48 / best_fast / best / best30(turbo を使わない最高画質)。"""
    cfg = cfg or config.settings
    if edition.is_lite(cfg):
        return "light"
    r = h3config.resolve(cfg, total_mib)
    if r["small"]:
        return "light" if r["config"] == "light" else "int8"
    if not r["available"]:
        return None
    return "best30" if r["config"] == "best" and not h3config.look_applies(cfg, total_mib, mode) else r["config"]


def _speed_key(conf: Optional[str], mode: str, finish: Optional[str]) -> Optional[str]:
    """仕上がり「高速」は、標準の構成の参照モードだけで速さが変わる。"""
    return "standard-fast" if conf == "standard" and finish == "fast" and mode in REF_MODES else conf


def table(gpu: str, conf: Optional[str], mode: str, finish: Optional[str] = None, total_mib: Optional[int] = None) -> Optional[tuple]:
    """(F, K, 根拠)。根拠は gpu(その型番の実測)/ similar(近い型番から)。表から分からなければ None。"""
    if (gpu, conf) in MEASURED:
        return (*MEASURED[gpu, conf], "gpu")
    if gpu in LAPTOPS:
        gen, perf = LAPTOPS[gpu][0], LAPTOPS[gpu][1] * LAPTOP_RATIO
    elif gpu in GPUS:
        gen, perf = GPUS[gpu]
    else:
        return None
    if conf in ("int8", "light"):
        f, k = SMALL_INT8[gen]
        rf, rk = LIGHT_RATIO if conf == "light" else (1, 1)
        return f * rf, k * rk / perf, "similar"
    row = LARGE.get((_speed_key(conf, mode, finish), "ref" if mode in REF_MODES else "text"))
    if row is None:
        return None
    lean = LEAN_RATIO if conf == "standard" and total_mib and total_mib < h3config.LEAN_OFF_MIB else 1
    return row[0], row[1] * lean / perf, "gpu" if gpu == "RTX PRO 6000" else "similar"


def _own(rows: list, base: tuple, req: dict) -> Optional[tuple]:
    """この PC の記録(新しい順)から (秒, 根拠, 本数)。同じ設定が OWN_MIN_EXACT 本あればその真ん中の値、無ければ、式の予想との比の真ん中の値を掛ける。
    エンジンを載せた直後の記録(cold)は長く出るので、ほかに無いときだけ使う。"""
    same_speed = [r for r in rows if _speed_key(r["config"], r["mode"], r["finish"]) == _speed_key(req["config"], req["mode"], req["finish"])]
    same_kind = [r for r in same_speed if (r["mode"] in REF_MODES) == (req["mode"] in REF_MODES)]
    pool = same_kind or same_speed
    pool = [r for r in pool if not r["cold"]] or pool
    exact = [r for r in pool if (r["width"], r["height"]) == (req["width"], req["height"]) and abs(r["seconds"] - req["seconds"]) < 0.3][:OWN_LAST]
    if len(exact) >= OWN_MIN_EXACT:
        return statistics.median(r["elapsed_s"] for r in exact), "own", len(exact)
    recent = pool[:OWN_LAST]
    if not recent:
        return None
    f, k = base
    predict = lambda r: f + k * work(r["width"], r["height"], r["seconds"])
    return predict(req) * statistics.median(r["elapsed_s"] / predict(r) for r in recent), "own_scaled", len(recent)


def estimate(*, gpu_name: Optional[str], total_mib: Optional[int], conf: Optional[str], mode: str, width: int, height: int, seconds: float,
             finish: Optional[str] = None, images: int = 0, videos: int = 0, rows: list = ()) -> dict:
    """{seconds, low, high, basis, samples}。basis: own / own_scaled(この PC の記録)/ gpu(この GPU の実測)/ similar(近い GPU から)/ none(分からない)。"""
    if mode not in MODES or not (width and height and seconds and seconds > 0):
        return dict(NONE)
    req = {"config": conf, "mode": mode, "finish": finish, "width": width, "height": height, "seconds": seconds}
    gpu = gpu_key(gpu_name, total_mib)
    row = table(gpu, conf, mode, finish, total_mib)
    own = _own([r for r in rows if r["gpu"] == gpu], row[:2] if row else GENERIC, req)
    if own:
        value, basis, n = own
    elif row:
        value, basis, n = row[0] + row[1] * work(width, height, seconds), row[2], 0
    else:
        return dict(NONE)
    extra = FEW_EXTRA if basis.startswith("own") and n == 1 else 0
    if basis != "own" and (videos > 0 or images > 1 or seconds > FAR_SECONDS or work(width, height, seconds) > FAR_WORK):
        extra += FAR_EXTRA
    if basis == "similar" and gpu in LAPTOPS:
        extra += LAPTOP_EXTRA
    if basis == "own_scaled" and row is None:
        extra += GENERIC_EXTRA
    down, up = (x + extra for x in SPREAD[basis])
    return {"seconds": round(value, 1), "low": round(value * (1 - down), 1), "high": round(value * (1 + up), 1), "basis": basis, "samples": n}


# ---- 制作案で使うもの: MV・ショート動画の全体、画像、音楽 ----

# MV・ショート動画の、場面の生成のほかにかかる時間(曲の分析・演出の文・結合)。開発機の過去の 32 作品は 6〜252 秒、真ん中 41 秒
PROJECT_EXTRA = (15, 150)
SCENE_MEAN_S = {"mv": 6.8, "short": 7.5}  # 1 場面の平均の長さ(5〜10 秒の設定のとき。MV は曲の切れ目で割るので、少し短くなる)
PAST_SPREAD = (0.30, 0.50)                # 画像・音楽の予想の幅。1 本ごとのばらつきが大きい


def scene_count(kind: str, seconds: float, min_s: float = 5.0, max_s: float = 10.0) -> int:
    mean = SCENE_MEAN_S[kind] if (min_s, max_s) == (5.0, 10.0) else (min_s + max_s) / 2
    lo, hi = max(1, math.ceil(seconds / max_s - 1e-9)), max(1, math.floor(seconds / min_s + 1e-9))
    return max(lo, min(hi, round(seconds / mean)))


def project(scene: dict, scenes: int) -> dict:
    """1 場面の予想 × 場面の数 + ほかの作業。1 場面の時間が分からなければ、そのまま(分からない)。"""
    if scene.get("seconds") is None:
        return dict(scene)
    n, extra = scenes, sum(PROJECT_EXTRA) / 2
    return {**scene, "seconds": round(scene["seconds"] * n + extra, 1), "low": round(scene["low"] * n + PROJECT_EXTRA[0], 1), "high": round(scene["high"] * n + PROJECT_EXTRA[1], 1)}


def image_cost(width: int, height: int) -> float:
    return 0.35 + 0.9 * width * height / 1e6


def song_cost(seconds: float, count: int = 1) -> float:
    return 6 + 0.11 * seconds * max(1, count)


def from_past(cost: float, past: list) -> dict:
    """この PC で作った画像・曲の記録 past = [(その 1 本の cost, かかった秒)](新しい順)から。GPU の表が無いので、記録が無ければ「分からない」。
    cost は大きさ・長さの比だけに使う(絶対値は意味を持たない)。"""
    recent = [(c, s) for c, s in past if c and s][:OWN_LAST]
    if not recent:
        return dict(NONE)
    value = cost * statistics.median(s / c for c, s in recent)
    down, up = PAST_SPREAD
    return {"seconds": round(value, 1), "low": round(value * (1 - down), 1), "high": round(value * (1 + up), 1), "basis": "own_scaled", "samples": len(recent)}


# ---- 記録(ジョブが終わったときに 1 行。main.py が JobRunner.on_finished に登録する) ----

def timing_of(job, ledger) -> Optional[dict]:
    """終わったジョブから、記録に残す 1 行を作る(動画タブの 1 本と、MV・ショート動画の 1 場面)。対象でなければ None。"""
    elapsed = (job.result or {}).get("generation_seconds")
    if job.status != "completed" or not elapsed:
        return None
    p = job.params
    if job.kind.startswith("h3."):
        mode, finish, width, height, seconds = job.kind[3:], p.get("finish"), p.get("width"), p.get("height"), p.get("seconds") or p.get("ref_audio_s")
    elif job.kind in ("mv.scene", "short.scene"):
        proj = ledger.get_mv_project(p.get("project_id"))
        scene = next((s for s in (proj or {}).get("scenes") or [] if s.get("index") == job.result.get("scene")), None)
        if scene is None:
            return None
        pp = proj["params"]
        mode, finish = job.result.get("mode") or "ref2va", pp.get("finish")
        width, height, seconds = pp.get("width"), pp.get("height"), max(MIN_SECONDS, float(scene.get("duration") or 0))
    else:
        return None
    if mode not in MODES or not (width and height and seconds):
        return None
    cold = any(s != READY_STEP for s in job.steps or [])
    return {"mode": mode, "finish": finish, "width": int(width), "height": int(height), "seconds": float(seconds), "elapsed_s": float(elapsed), "cold": cold}
