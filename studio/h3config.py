# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MiniMax-H3 の「構成」「画の傾向」「仕上がり」(docs/SPEC.md「H3 の構成と仕上がり」)。

- 構成(設定。studio.local.toml の [h3] config): 標準の構成(standard。4bit の MV 用モデルを常駐する H3_PROFILE=w4a8。32GB のカードでも動く)/
  最高画質(best。いままでの構成)。高速・標準の仕上がりを選べるのは標準の構成のときだけ。
- 画の傾向(設定。[h3] look): くっきり(crisp。turbo LoRA 8step)/ やわらか(soft。4step)。参照モード(ref2v)の turbo LoRA を H3_TURBO_LORA_FILE で替える。
  効くのは turbo が既定 ON の級だけ(look_applies: 標準の構成と、最高画質の 32gb / 16gb / 8gb 級。占有モードで総 VRAM 40GB(10 進)以上の最高画質は
  48gb / 80gb / 96gb 級 = turbo を使わず 30 ステップなので効かない。12-12 の監査)。文章から動画(fl2v)は常に 4step(8step の fl2v は無い)。
- 仕上がり(リクエストごと。finish): 標準(standard)= 参照画像の短い辺 2048 / 高速(fast。プレビュー向け)= 1024。標準の構成のときだけ送る。
- 総 VRAM が 28GiB 未満の PC と、ライト版(H3_PROFILE=lite)は、この 3 つを出さず、いままでどおり。
- 更新前に作った作品は「最高画質 + やわらか」で作ったものとして扱う(LEGACY)。
測定の根拠: story-studio の docs/probe-ii-creator-fast-20261212.md。
"""
import logging
from pathlib import Path
from typing import Optional

from . import config, edition, h3cache
from .config import Settings

log = logging.getLogger("studio.h3config")

CONFIGS = ("standard", "best")
LOOKS = ("crisp", "soft")
FINISHES = ("standard", "fast")
DEFAULT_LOOK, DEFAULT_FINISH = "crisp", "standard"
LEGACY = {"h3_config": "best", "h3_look": "soft"}       # 記録の無い(更新前の)作品

CONFIG_LABEL = {"standard": "標準の構成", "best": "最高画質"}
LOOK_LABEL = {"crisp": "くっきり", "soft": "やわらか", "custom": "書いた LoRA"}   # custom = [components.h3.env] の H3_TURBO_LORA_FILE が別のファイル
FINISH_LABEL = {"standard": "標準", "fast": "高速(プレビュー向け)"}

LOOK_FILES = {"crisp": "minimax_h3_ref2v_turbo_8step_v1.0_768p_bf16.safetensors",
              "soft": "minimax_h3_ref2v_turbo_4step_v1.0_768p_bf16.safetensors"}
FINISH_EDGE = {"standard": 2048, "fast": 1024}          # reference_image_short_edge

STANDARD_MIN_MIB = 28 * 1024        # この未満の PC は、構成・画の傾向・仕上がりを出さない(いままでどおり)
CAP_MAX_MIB = 40 * 1024             # 28GiB 以上 40GiB 未満 = 32GB 級(標準の構成の大きさの上限が掛かる)
CAP_PIXEL_SECONDS = 15.5e6          # 32GB 級の「画素 × 秒」の上限(1344x768・15 秒 = 15.48M まで)
LEAN_OFF_MIB = 40 * 1024            # H3 が使える VRAM がこれ以上なら、lean block(H3_LEAN_BLOCK。32GB 級の余裕のため、デノイズが 1 割強遅くなる)を外す
LEAN_DEFAULT = "8192"               # w4a8 の級の既定(share で外さないときに、明示して戻す値)
STANDARD_BUDGET_GIB = 31            # share のときの H3 の利用枠の下限(5090 と同じ上限が保てる量)
TURBO_TIER_MAX_MIB = 40 * 1000 ** 3 // 1024 ** 2   # エンジンの級の自動判定(core/profile.py TIERS)は 10 進 40GB 以上で 48gb 級。turbo が既定 ON なのは 32gb / 16gb / 8gb
SHARE_TURBO_MAX_GIB = 48            # share の利用枠は components.h3_profile で決まり、48GiB 以上は 48gb 級(turbo なし)
TURBO_PROFILES = ("w4a8", "lite", "32gb", "16gb", "8gb")   # 書いた H3_PROFILE のうち turbo LoRA を既定で使う級

W4A8_CACHE = "transformer_ref_pruned_ck_w4a8"                  # MV 用モデル(参照モード)
W4A8_CACHES = h3cache.W4A8_CACHES      # 標準の構成は文章から動画・最初と最後の画からも 4bit の本体を使う(エンジンの w4a8 級)
W4A8_STATES = h3cache.W4A8_STATES
SWITCH_HINT = "設定で最高画質に切り替えれば作れます"


def _cfg(cfg: Settings = None) -> Settings:
    return cfg or config.settings


def total_mib(sched=None) -> Optional[int]:
    """管理する GPU の総 VRAM(MiB)を、どの呼び出し側でも同じ順で: 管理役が起動時に測った値(sched.total_mib)、無ければ(起動時に nvidia-smi が
    失敗した)測り直す。sched が無い(テスト・道具の単体)なら None。main.py はこの間に監視の値も挟む。12-12 の監査で、呼び出し側ごとに
    取り方が違っていた(作品は最高画質で記録され、上限も効かない)のを 1 つにした。"""
    if sched is None:
        return None
    if getattr(sched, "total_mib", None):
        return sched.total_mib
    from . import gpu
    return gpu.smi_mib("total")


# ---- 設定の読み書き ----

def saved(cfg: Settings = None) -> dict:
    """設定([h3])に書かれた値 {"config": standard / best / None(未設定), "look": crisp / soft}。読めない値は警告を出して無いことにする。"""
    h3 = _cfg(cfg).h3
    out = {"config": None, "look": DEFAULT_LOOK}
    for key, allowed in (("config", CONFIGS), ("look", LOOKS)):
        v = str(h3.get(key) or "").strip().lower()
        if not v:
            continue
        if v in allowed:
            out[key] = v
        else:
            log.warning("[h3] %s = %r は読めません(%s のいずれか)。無視します", key, h3.get(key), " / ".join(allowed))
    return out


def save(cfg: Settings, conf: Optional[str] = None, look: Optional[str] = None) -> None:
    """設定を studio.local.toml の [h3] に書き、メモリの設定にも反映する(次に H3 を起動するときから効く)。不正な値は ValueError。"""
    writes = {}
    for key, value, allowed in (("config", conf, CONFIGS), ("look", look, LOOKS)):
        if value is None:
            continue
        if value not in allowed:
            raise ValueError(f"{key} は " + " / ".join(allowed) + " のいずれかです")
        writes[key] = value
    local = Path(cfg.root) / "studio.local.toml"
    for key, value in writes.items():
        if not config.write_local_value(local, "[h3]", key, config.toml_string(value)):
            raise ValueError("studio.local.toml に [h3] を書けませんでした(h3 が別の形で書かれています)")
    cfg.h3.update(writes)


# ---- この PC で使えるか・4bit があるか ----

def available(cfg: Settings = None, total_mib: Optional[int] = None) -> bool:
    """構成・画の傾向・仕上がりを出す PC か: 総 VRAM 28GiB 以上で、ライト版でない。総 VRAM が分からなければ出さない。"""
    cfg = _cfg(cfg)
    return bool(total_mib) and total_mib >= STANDARD_MIN_MIB and not edition.is_lite(cfg)


def w4a8_ready(cfg: Settings = None) -> bool:
    """標準の構成の 4bit の重み(<エンジン>/models/prequant/ の transformer_base_pruned_ck_w4a8 と transformer_ref_pruned_ck_w4a8 の state)が
    両方あるか(MV 用モデルだけでは、文章から動画でエンジンが「ck-w4a8 base のキャッシュがありません」で止まる)。
    置き場所は h3cache.prequant_dir と同じ(外付けに置いたときは倉庫か作業場の農場、書いた env の置き場所の指定も見る)。"""
    cfg = _cfg(cfg)
    return h3cache.w4a8_ready(cfg.component_dir("h3"), h3cache.engine_env(cfg))


def look_of_file(filename: str) -> Optional[str]:
    return next((k for k, v in LOOK_FILES.items() if v == filename), None)


def resolve(cfg: Settings = None, total_mib: Optional[int] = None, saved_override: Optional[dict] = None) -> dict:
    """いまの設定から、この PC で H3 がどの構成・画の傾向で動くか。
    {available, config(実際に動く構成: standard / best)、look(crisp / soft / custom(書いた env が別の LoRA を指す))、w4a8、saved、
     manual(書いた env が勝っている項目 {"H3_PROFILE": 値, "H3_TURBO_LORA_FILE": 値})、warning(黙って変えた分の知らせ。無ければ None)、env(エンジンに足す環境変数)}。
    standard を選んだのに 4bit が無ければ、最高画質で起動して warning に理由を出す(黙って変えない)。設定に何も無ければ、4bit があれば標準の構成、無ければ最高画質。
    [components.h3.env] に H3_PROFILE / H3_TURBO_LORA_FILE が書いてあれば、そちらが勝つ(manual。env にも載せるが、起動のときに書いた値が後から重なる)。"""
    cfg = _cfg(cfg)
    ok = available(cfg, total_mib)
    sv = saved(cfg)
    if saved_override:          # 保存する前に「この値ならどう動くか」を見る(PUT /api/h3/settings が、実効の構成が変わるときだけ H3 を止めるため)
        sv = {**sv, **{k: v for k, v in saved_override.items() if v is not None}}
    out = {"available": ok, "saved": sv, "w4a8": False, "manual": {}, "warning": None, "env": {},
           "config": "best", "look": LEGACY["h3_look"]}
    if not ok:
        return out
    ready = out["w4a8"] = w4a8_ready(cfg)
    manual = {k: v for k, v in cfg.component_env("h3").items() if k in ("H3_PROFILE", "H3_TURBO_LORA_FILE") and str(v).strip()}
    out["manual"] = manual
    wanted = sv["config"] or ("standard" if ready else "best")
    conf = wanted
    if wanted == "standard" and not ready:
        conf = "best"
        out["warning"] = ("標準の構成の 4bit の重み(models/prequant/ の %s)が見つからないので、最高画質で起動します。標準の構成を使うには、4bit の重みを取ってください(setup)"
                          % "・".join(W4A8_CACHES))
    if "H3_PROFILE" in manual:
        conf = "standard" if manual["H3_PROFILE"].strip().lower() == "w4a8" else "best"
        out["warning"] = None        # 書いた env の級で動く(4bit の有無は設定の選び方の話ではない)
    look = sv["look"]
    if "H3_TURBO_LORA_FILE" in manual:
        look = look_of_file(manual["H3_TURBO_LORA_FILE"].strip()) or "custom"
    out["config"], out["look"] = conf, look
    env = {"H3_TURBO_LORA_FILE": LOOK_FILES[sv["look"]]}
    if conf == "standard":
        env["H3_PROFILE"] = "w4a8"
        if total_mib >= LEAN_OFF_MIB:          # exclusive の「H3 が使える VRAM」= 総 VRAM(share は budget_env が利用枠で決め直す)
            env["H3_LEAN_BLOCK"] = "0"
    out["env"] = env
    return out


def standard_active(cfg: Settings = None, total_mib: Optional[int] = None) -> bool:
    """H3 が標準の構成で動くか(高速・標準の仕上がりが効き、32GB 級の大きさの上限が掛かる)。"""
    return resolve(cfg, total_mib)["config"] == "standard" and available(cfg, total_mib)


def look_applies(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> bool:
    """画の傾向(H3_TURBO_LORA_FILE)が効く構成か。エンジンは turbo LoRA を H3_TURBO_LORA=1 の級(w4a8 / lite / 32gb / 16gb / 8gb)でしか巻かず、
    スタジオは最高画質に H3_TURBO_LORA を渡さない(48gb / 80gb / 96gb 級は 30 ステップのいままでの構成)。なので、標準の構成は常に効き、
    最高画質は級が 32gb 以下のとき(占有 = 総 VRAM 40GB(10 進)未満、share = 利用枠 48GiB 未満)だけ効く。書いた H3_PROFILE があればその級で決める。"""
    cfg = _cfg(cfg)
    r = resolve(cfg, total_mib)
    if not r["available"]:
        return False
    if "H3_PROFILE" in r["manual"]:
        return r["manual"]["H3_PROFILE"].strip().lower() in TURBO_PROFILES
    if r["config"] == "standard":
        return True
    if mode == "share":
        use = usable_mib(cfg, total_mib, mode)
        return bool(use) and use < SHARE_TURBO_MAX_GIB * 1024
    return bool(total_mib) and total_mib < TURBO_TIER_MAX_MIB


def budget_env(env: dict, cfg: Settings, total_mib: Optional[int], budget_mib: Optional[int] = None) -> dict:
    """share のときの h3_budget_env の結果を、標準の構成なら H3_PROFILE = w4a8 に置き換える(VRAM の上限 H3_VRAM_LIMIT_GB はそのまま)。
    lean block は、利用枠(budget_mib)が 40GiB 以上なら外し(H3_LEAN_BLOCK=0)、未満なら級の既定を明示する(総 VRAM が大きくても、枠が小さければ外さない)。"""
    r = resolve(cfg, total_mib)
    if not (r["available"] and r["config"] == "standard"):
        return env
    lean = "0" if (budget_mib or 0) >= LEAN_OFF_MIB else LEAN_DEFAULT
    return {**env, "H3_PROFILE": "w4a8", "H3_LEAN_BLOCK": lean}


def default_budget_gib(cfg: Settings, total_mib: Optional[int], base_gib: Optional[float]) -> Optional[float]:
    """share のときの H3 の既定の利用枠(GiB)。標準の構成なら 31GiB 以上(5090 と同じ上限が保てる量)。"""
    if base_gib is not None and total_mib and standard_active(cfg, total_mib):
        return max(base_gib, STANDARD_BUDGET_GIB)
    return base_gib


# ---- 32GB 級の大きさの上限 ----

def usable_mib(cfg: Settings, total_mib: Optional[int], mode: Optional[str] = None) -> Optional[int]:
    """H3 が使える VRAM(MiB): exclusive なら総 VRAM、share なら H3 の利用枠(studio.toml の vram_budget_gb、無ければ総 VRAM の半分(最大 48GiB)を
    標準の構成なら 31GiB 以上に)。"""
    if not total_mib or mode != "share":
        return total_mib
    gib = _cfg(cfg).component_budget_gb("h3")
    if gib is None:
        gib = default_budget_gib(cfg, total_mib, min(total_mib / 1024 * 0.5, 48))
    return int(gib * 1024)


def size_cap(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> Optional[float]:
    """標準の構成で、H3 が使える VRAM(usable_mib)が 28GiB 以上 40GiB 未満(32GB 級)のときの「画素 × 秒」の上限。それ以外は None(いままでの上限を見る)。"""
    use = usable_mib(_cfg(cfg), total_mib, mode)
    if use and STANDARD_MIN_MIB <= use < CAP_MAX_MIB and standard_active(cfg, total_mib):
        return CAP_PIXEL_SECONDS
    return None


# ---- リクエストごとの仕上がり ----

def check_finish(value) -> str:
    v = str(value or DEFAULT_FINISH).strip().lower()
    if v not in FINISHES:
        raise ValueError("finish は " + " / ".join(FINISHES) + " のいずれかです")
    return v


def reference_edge(cfg: Settings, total_mib: Optional[int], finish) -> Optional[int]:
    """ref2va のリクエストに付ける reference_image_short_edge。標準の構成のときだけ(2048 / 1024)、最高画質・28GiB 未満・ライト版は None(付けない)。"""
    if not standard_active(cfg, total_mib):
        return None
    return FINISH_EDGE[check_finish(finish)]


# ---- 作品の記録 ----

FAST_INEFFECTIVE = "仕上がり「高速」は、この構成(最高画質・総 VRAM 28GiB 未満・ライト版)では効きません(参照画像の短い辺は変えません)"


def fast_note(cfg: Settings, total_mib: Optional[int], finish) -> str:
    """仕上がり「高速」を、効かない構成で選んだときの知らせ(作品の警告に残す。黙って無視しない)。効くか選んでいなければ ""。"""
    if check_finish(finish) == "fast" and not standard_active(cfg, total_mib):
        return FAST_INEFFECTIVE
    return ""

def record(cfg: Settings, total_mib: Optional[int], finish=None) -> dict:
    """作品を作るときに params へ残す {h3_config, h3_look, finish}。28GiB 未満・ライト版は「最高画質 + やわらか」(いままでの構成そのもの)。"""
    r = resolve(cfg, total_mib)
    return {"h3_config": r["config"], "h3_look": r["look"] if r["available"] else LEGACY["h3_look"], "finish": check_finish(finish)}


def describe(conf: str, look: str) -> str:
    return f"{CONFIG_LABEL.get(conf, conf)}・{LOOK_LABEL.get(look, look)}"


def mismatch_warning(params: dict, cfg: Settings, total_mib: Optional[int]) -> str:
    """作品の記録(無ければ最高画質 + やわらか)といまの設定が違うときの警告文。同じなら ""。"""
    rec = (params.get("h3_config") or LEGACY["h3_config"], params.get("h3_look") or LEGACY["h3_look"])
    now = record(cfg, total_mib)
    cur = (now["h3_config"], now["h3_look"])
    if rec == cur:
        return ""
    return (f"この作品は {describe(*rec)} で作りました。今の設定({describe(*cur)})で作り直すと見た目が変わることがあります")


# ---- 画面・API 用 ----

def view(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> dict:
    """GET /api/h3/settings の中身。"""
    cfg = _cfg(cfg)
    r = resolve(cfg, total_mib)
    return {"available": r["available"], "config": r["config"], "look": r["look"], "saved": r["saved"], "w4a8": r["w4a8"],
            "manual": r["manual"], "warning": r["warning"], "finish_choices": r["available"] and r["config"] == "standard",
            "look_applies": look_applies(cfg, total_mib, mode), "size_cap": size_cap(cfg, total_mib, mode), "total_mib": total_mib}
