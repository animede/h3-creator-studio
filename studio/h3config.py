# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MiniMax-H3 の「構成」「画の傾向」「仕上がり」(docs/SPEC.md「H3 の構成と仕上がり」)。

- 構成(設定。studio.local.toml の [h3] config): 標準の構成(standard。4bit の MV 用モデルを常駐する H3_PROFILE=w4a8。32GB のカードでも動く)/
  高画質(48GB)(high48。MV 用モデルだけ刈り込み版の 8bit に替える。総 VRAM 44GiB 以上。lean block と FF 分割は H3 が使える VRAM が 56GiB 未満のとき当てる)/ 最高画質(高速)(best_fast。最高画質と同じ重みを GPU に載せたまま
  compile する。総 VRAM 70GB(10 進)以上)/ 最高画質(best。いままでの構成)。高速・標準の仕上がりを選べるのは標準の構成のときだけ
  (高画質(48GB)と最高画質(高速)は参照画像の短い辺を常に 2048 にする)。
- 画の傾向(設定。[h3] look): くっきり(crisp。turbo LoRA 8step)/ やわらか(soft。4step)。参照モード(ref2v)の turbo LoRA を H3_TURBO_LORA_FILE で替える。
  効くのは turbo が既定 ON の級だけ(look_applies: 標準の構成・高画質(48GB)・最高画質(高速)と、最高画質の 32gb / 16gb / 8gb 級。占有モードで総 VRAM 40GB(10 進)以上の最高画質は
  48gb / 80gb / 96gb 級 = turbo を使わず 30 ステップなので効かない。12-12 の監査)。文章から動画(fl2v)は常に 4step(8step の fl2v は無い)。
- 仕上がり(リクエストごと。finish): 標準(standard)= 参照画像の短い辺 2048 / 高速(fast。プレビュー向け)= 1024。標準の構成のときだけ送る。
- 総 VRAM が 28GiB 未満の PC と、ライト版(H3_PROFILE=lite)は、この 3 つを出さず、いままでどおり。
- ただし 28GiB 未満のフル版(small_pc)では、動画のモデルだけを選べる(2026-12-25): 今までどおり(int8)(best)/ 軽くて速い(4bit)(light。
  エンジンの級はライト版の動画と同じ H3_PROFILE=lite。画像と音楽のエンジンはフル版のまま)。重みは setup で入れ、両方あれば画面で切り替える。
  選んでいなければ int8(int8 が無く 4bit だけある PC は 4bit)。画の傾向・仕上がりは出さない。
- 更新前に作った作品は「最高画質 + やわらか」で作ったものとして扱う(LEGACY)。
測定の根拠: story-studio の docs/probe-ii-creator-fast-20261212.md。
"""
import logging
from pathlib import Path
from typing import Optional

from . import config, edition, h3cache
from .config import Settings

log = logging.getLogger("studio.h3config")

CONFIGS = ("standard", "high48", "best_fast", "best")       # 画面に並べる順
SMALL_CONFIGS = ("best", "light")                           # 28GiB 未満のフル版(small_pc)で選べるもの(画面に並べる順)
SAVED_CONFIGS = CONFIGS + ("light",)                         # [h3] config に書ける値
LOOKS = ("crisp", "soft")
FINISHES = ("standard", "fast")
DEFAULT_LOOK, DEFAULT_FINISH = "crisp", "standard"
LEGACY = {"h3_config": "best", "h3_look": "soft"}       # 記録の無い(更新前の)作品

CONFIG_LABEL = {"standard": "標準の構成", "high48": "高画質(48GB)", "best_fast": "最高画質(高速)", "best": "最高画質",
                "light": "軽くて速い(4bit)"}
SMALL_LABEL = {"best": "今までどおり(int8)", "light": CONFIG_LABEL["light"]}      # small_pc での名前(同じ int8 でも、28GiB 以上の「最高画質」とは級が違う)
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

# 高画質(48GB)・最高画質(高速)(12-13 の測定。story-studio の docs/probe-ii-creator-fast-20261212.md「最高画質を速くする」)。
# VRAM の数字は、いちばん大きい組(1344x768・15 秒の参照モードと文章から動画)を 96GB の PC で上限を掛けて測った最大(PyTorch、10 進 GB):
#   高画質(48GB): lean block + FF 分割あり = 33.1 / 35.9GB(文章から動画のあとの MV の場面で 41.5GB)。なし = 52.5 / 39.7GB(上限 50.53GB = 48GB のカード相当では
#                    参照モードの 1344x768・15 秒がメモリ不足)。なので、H3 が使える VRAM が 56GiB 未満なら lean block + FF 分割を当てる
#   最高画質(高速): 59.0 / 61.2GB(上限 67.93GB = 利用枠 64GiB で通る)
HIGH48_MIN_MIB = 44 * 1024                       # 高画質(48GB)を使える総 VRAM(48GB のカード = 約 48GiB。40GB のカードは、上の 41.5GB が収まらないので外す)
HIGH48_BUDGET_GIB = 44                           # share のときの H3 の既定の利用枠の下限(上限 46.4GB。上の 41.5GB + 余裕)
HIGH48_MIN_BUDGET_GIB = 42                       # 書いた利用枠がこれ未満なら警告
HIGH48_LEAN_OFF_MIB = 56 * 1024                  # H3 が使える VRAM がこれ以上なら lean block + FF 分割を外す(小さい動画のデノイズが 2 割近く速い。外すと 52.5GB まで使う)
HIGH48_LEAN = "8192"                             # 当てるときの H3_LEAN_BLOCK / H3_FF_CHUNK(w4a8 の級の既定と同じ値)
BEST_FAST_MIN_MIB = 70 * 1000 ** 3 // 1024 ** 2  # 最高画質(高速)を使える総 VRAM(10 進 70GB。80GB・96GB のカード)
BEST_FAST_BUDGET_GIB = 64                        # share のときの H3 の既定の利用枠の下限(上限 67.93GB で、上の 61.2GB が通るのを確かめた)
BEST_FAST_MIN_BUDGET_GIB = 60                    # 書いた利用枠がこれ未満なら警告(上限 63.6GB。上の 61.2GB + 余裕)
FIXED_EDGE = 2048                                # 高画質(48GB)・最高画質(高速)が参照モードに常に付ける reference_image_short_edge
HIGH48_ENV = {"H3_PROFILE": "w4a8", "H3_PRUNED_QUANT": "int8dyn-convrot", "H3_PRUNED_COMPILE": "3", "H3_BLOCK_COMPILE": "1",
              "H3_REF_LATENT_CACHE": "1"}       # + high48_lean(H3 が使える VRAM)
BEST_FAST_ENV = {"H3_PROFILE": "32gb", "H3_LOWVRAM": "1", "H3_KEEP_REF2VA": "1", "H3_TE_DIET": "1", "H3_TE_STREAM": "1",
                 "H3_REF_PREFIX_CACHE_SINGLE": "1", "H3_REF_PREFIX_PARK": "1", "H3_VAE_SPLIT": "1", "H3_VAE_PINNED": "1",
                 "H3_FL2VA_KEEP_TE": "1", "H3_REF_LATENT_CACHE": "1", "H3_TURBO_STEPS_DEFAULT": "4", "H3_BLOCK_COMPILE": "1"}
TURBO_CONFIGS = ("standard", "high48", "best_fast")      # turbo LoRA を使う(画の傾向が効く)構成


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
    """設定([h3])に書かれた値 {"config": standard / high48 / best_fast / best / light / None(未設定), "look": crisp / soft}。読めない値は警告を出して無いことにする。"""
    h3 = _cfg(cfg).h3
    out = {"config": None, "look": DEFAULT_LOOK}
    for key, allowed in (("config", SAVED_CONFIGS), ("look", LOOKS)):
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
    for key, value, allowed in (("config", conf, SAVED_CONFIGS), ("look", look, LOOKS)):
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


def small_pc(cfg: Settings = None, total_mib: Optional[int] = None) -> bool:
    """動画のモデル(今までの int8 / 4bit)だけを選べる PC か: 総 VRAM 28GiB 未満のフル版。総 VRAM が分からなければ出さない。"""
    cfg = _cfg(cfg)
    return bool(total_mib) and total_mib < STANDARD_MIN_MIB and not edition.is_lite(cfg)


def light_ready(cfg: Settings = None) -> bool:
    """「軽くて速い(4bit)」の重みが 2 つとも揃っているか(h3cache.light_ready)。"""
    cfg = _cfg(cfg)
    return h3cache.light_ready(cfg.component_dir("h3"), h3cache.engine_env(cfg))


def int8_usable(cfg: Settings = None) -> bool:
    """今までの int8 で動かせるか(h3cache.int8_usable)。"""
    cfg = _cfg(cfg)
    return h3cache.int8_usable(cfg.component_dir("h3"), h3cache.engine_env(cfg))


def light_active(cfg: Settings = None, total_mib: Optional[int] = None) -> bool:
    """28GiB 未満のフル版で、H3 が「軽くて速い(4bit)」(H3_PROFILE=lite)で動くか。"""
    return small_pc(cfg, total_mib) and resolve(cfg, total_mib)["config"] == "light"


def w4a8_ready(cfg: Settings = None) -> bool:
    """標準の構成の 4bit の重み(<エンジン>/models/prequant/ の transformer_base_pruned_ck_w4a8 と transformer_ref_pruned_ck_w4a8 の state)が
    両方あるか(MV 用モデルだけでは、文章から動画でエンジンが「ck-w4a8 base のキャッシュがありません」で止まる)。
    置き場所は h3cache.prequant_dir と同じ(外付けに置いたときは倉庫か作業場の農場、書いた env の置き場所の指定も見る)。"""
    cfg = _cfg(cfg)
    return h3cache.w4a8_ready(cfg.component_dir("h3"), h3cache.engine_env(cfg))


def high48_ready(cfg: Settings = None) -> bool:
    """高画質(48GB)の刈り込み版の 8bit のキャッシュ(transformer_ref_pruned_int8convrot)があるか。置き場所は w4a8_ready と同じ。"""
    cfg = _cfg(cfg)
    return h3cache.high48_ready(cfg.component_dir("h3"), h3cache.engine_env(cfg))


def high48_lean(usable_mib: Optional[int]) -> dict:
    """高画質(48GB)の lean block と FF 分割(H3_LEAN_BLOCK / H3_FF_CHUNK): H3 が使える VRAM(占有 = 総 VRAM、share = 利用枠)が 56GiB 以上なら外し、
    未満(48GB のカード、96GB の PC の既定の利用枠)なら当てる。8bit の活性化の計算なので、当てる・外すで画の細部が変わる(同じ構図・顔の似かたは同じ)。"""
    v = "0" if (usable_mib or 0) >= HIGH48_LEAN_OFF_MIB else HIGH48_LEAN
    return {"H3_LEAN_BLOCK": v, "H3_FF_CHUNK": v}


def high48_unavailable(cfg: Settings, total_mib: Optional[int]) -> Optional[str]:
    """高画質(48GB)を使えない理由(何が足りないか・どうすればよいか)。使えるなら None。"""
    if not total_mib or total_mib < HIGH48_MIN_MIB:
        return f"高画質(48GB)は総 VRAM が {HIGH48_MIN_MIB // 1024}GiB 以上のカードで使えます"
    if not w4a8_ready(cfg):
        return "標準の構成の 4bit の重みがありません(高画質(48GB)も、文章からの動画に使います)。先に setup --h3-4bit で足してください"
    if not high48_ready(cfg):
        return f"刈り込み版の 8bit の重みがありません。`{h3cache.HIGH48_COMMAND}` で足せます(約 38GB を取得して変換、残るのは約 20GB)"
    return None


def best_fast_unavailable(cfg: Settings, total_mib: Optional[int]) -> Optional[str]:
    """最高画質(高速)を使えない理由。使えるなら None。最高画質と同じ int8 の重み 2 つと、刈り込みのテキストエンコーダのキャッシュが要る。"""
    if not total_mib or total_mib < BEST_FAST_MIN_MIB:
        return "最高画質(高速)は総 VRAM が 70GB(10 進)以上(80GB・96GB のカード)で使えます"
    d, env = cfg.component_dir("h3"), h3cache.engine_env(cfg)
    if not h3cache.int8_ready(d, env):
        return "最高画質の int8 の重み(transformer_int8・transformer_ref_int8)がありません。先に setup --h3-best で足してください"
    if not h3cache.te_prune1_ready(d, env):
        return ("刈り込みのテキストエンコーダのキャッシュ(te_bnb-4bit_prune1)がありません。標準の構成で H3 を一度動かすと作られます"
                "(共有モードで動かしても作られます)")
    return None


LIGHT_UNREADY = f"4bit の重みがありません。`{h3cache.LIGHT_COMMAND}` で足せます(約 31GB。int8 は消しません)"
INT8_UNREADY = "int8 の重みがありません。`setup --only h3 --h3-best` で足せます(ディスク +約 78GB、数時間)"
LIGHT_ONLY_SMALL = "軽くて速い(4bit)は、総 VRAM 28GiB 未満のフル版で選べます(この PC では、標準の構成が 4bit です)"
SMALL_ONLY = "この構成は、総 VRAM 28GiB 以上のフル版で選べます"


def _resolve_small(cfg: Settings, out: dict) -> dict:
    """28GiB 未満のフル版: 動画のモデルを int8(best)と 4bit(light)から決める。env は light のときの H3_PROFILE=lite だけ(int8 は今までどおり何も足さない)。
    未設定なら int8、int8 が無く 4bit だけあれば 4bit。選んだほうの重みが無ければ、あるほうで起動して warning に出す。4bit を選んだのにどちらも無いときは
    4bit のままにする(int8 に倒すと、エンジンが約 133GB の取得を始めうるため)。"""
    light, int8 = light_ready(cfg), int8_usable(cfg)
    sv = {**out["saved"], "config": out["saved"]["config"] if out["saved"]["config"] in SMALL_CONFIGS else None}
    manual = {k: v for k, v in cfg.component_env("h3").items() if k == "H3_PROFILE" and str(v).strip()}
    conf, warning = sv["config"] or ("light" if light and not int8 else "best"), None
    if conf == "light" and not light:
        warning = LIGHT_UNREADY
        if int8:
            conf, warning = "best", f"{LIGHT_UNREADY}。{SMALL_LABEL['best']}で起動します"
    elif conf == "best" and light and not int8:
        conf, warning = "light", f"{INT8_UNREADY}。{SMALL_LABEL['light']}で起動します"
    if manual:                   # 書いた env の級で動く
        conf, warning = ("light" if manual["H3_PROFILE"].strip().lower() == "lite" else "best"), None
    out.update(small=True, select=light or int8, saved=sv, w4a8=light, manual=manual, warning=warning, config=conf,
               env={"H3_PROFILE": "lite"} if conf == "light" else {})
    return out


def look_of_file(filename: str) -> Optional[str]:
    return next((k for k, v in LOOK_FILES.items() if v == filename), None)


def resolve(cfg: Settings = None, total_mib: Optional[int] = None, saved_override: Optional[dict] = None) -> dict:
    """いまの設定から、この PC で H3 がどの構成・画の傾向で動くか。
    {available, small(28GiB 未満のフル版。config は best / light だけ = _resolve_small)、select(small で、画面に動画のモデルの選択を出すか)、config(実際に動く構成: standard / high48 / best_fast / best)、look(crisp / soft / custom(書いた env が別の LoRA を指す))、w4a8、saved、
     manual(書いた env が勝っている項目 {"H3_PROFILE": 値, "H3_TURBO_LORA_FILE": 値})、warning(黙って変えた分の知らせ。無ければ None)、env(エンジンに足す環境変数)}。
    standard を選んだのに 4bit が無ければ、最高画質で起動して warning に理由を出す(黙って変えない)。high48 を選んだのに使えなければ(4bit があれば標準の構成、
    無ければ最高画質)、best_fast を選んだのに使えなければ最高画質で起動し、warning に足りないものと足し方を出す。設定に何も無ければ、4bit があれば標準の構成、無ければ最高画質。
    [components.h3.env] に H3_PROFILE / H3_TURBO_LORA_FILE が書いてあれば、そちらが勝つ(manual。env にも載せるが、起動のときに書いた値が後から重なる)。"""
    cfg = _cfg(cfg)
    ok = available(cfg, total_mib)
    sv = saved(cfg)
    if saved_override:          # 保存する前に「この値ならどう動くか」を見る(PUT /api/h3/settings が、実効の構成が変わるときだけ H3 を止めるため)
        sv = {**sv, **{k: v for k, v in saved_override.items() if v is not None}}
    out = {"available": ok, "small": False, "select": False, "saved": sv, "w4a8": False, "manual": {}, "warning": None, "env": {},
           "config": "best", "look": LEGACY["h3_look"]}
    if small_pc(cfg, total_mib):
        return _resolve_small(cfg, out)
    if not ok:
        return out
    if sv["config"] == "light":          # 小さい PC で選んだ設定のまま、カードを替えた: 未設定とみなす(4bit があれば標準の構成)
        sv = out["saved"] = {**sv, "config": None}
    ready = out["w4a8"] = w4a8_ready(cfg)
    manual = {k: v for k, v in cfg.component_env("h3").items() if k in ("H3_PROFILE", "H3_TURBO_LORA_FILE") and str(v).strip()}
    out["manual"] = manual
    wanted = sv["config"] or ("standard" if ready else "best")
    conf = wanted
    if wanted == "standard" and not ready:
        conf = "best"
        out["warning"] = ("標準の構成の 4bit の重み(models/prequant/ の %s)が見つからないので、最高画質で起動します。標準の構成を使うには、4bit の重みを取ってください(setup)"
                          % "・".join(W4A8_CACHES))
    elif wanted == "high48":
        why = high48_unavailable(cfg, total_mib)
        if why:
            conf = "standard" if ready else "best"
            out["warning"] = f"{why}。{CONFIG_LABEL[conf]}で起動します"
    elif wanted == "best_fast":
        why = best_fast_unavailable(cfg, total_mib)
        if why:
            conf = "best"
            out["warning"] = f"{why}。最高画質で起動します"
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
    elif conf == "high48":
        env.update(HIGH48_ENV)
        env.update(high48_lean(total_mib))     # exclusive の「H3 が使える VRAM」= 総 VRAM(share は budget_env が利用枠で決め直す)
    elif conf == "best_fast":
        env.update(BEST_FAST_ENV)
    out["env"] = env
    return out


def standard_active(cfg: Settings = None, total_mib: Optional[int] = None) -> bool:
    """H3 が標準の構成で動くか(高速・標準の仕上がりが効き、32GB 級の大きさの上限が掛かる)。"""
    return resolve(cfg, total_mib)["config"] == "standard" and available(cfg, total_mib)


def active_config(cfg: Settings = None, total_mib: Optional[int] = None) -> Optional[str]:
    """H3 が動く構成(standard / high48 / best_fast / best)。構成・画の傾向を出さない PC(28GiB 未満・ライト版)は None。"""
    r = resolve(cfg, total_mib)
    return r["config"] if r["available"] else None


def look_applies(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> bool:
    """画の傾向(H3_TURBO_LORA_FILE)が効く構成か。エンジンは turbo LoRA を H3_TURBO_LORA=1 の級(w4a8 / lite / 32gb / 16gb / 8gb)でしか巻かず、
    スタジオは最高画質に H3_TURBO_LORA を渡さない(48gb / 80gb / 96gb 級は 30 ステップのいままでの構成)。なので、標準の構成は常に効き、
    高画質(48GB)・最高画質(高速)も常に効く(どちらも turbo LoRA の級)。最高画質は級が 32gb 以下のとき(占有 = 総 VRAM 40GB(10 進)未満、share = 利用枠 48GiB 未満)だけ効く。書いた H3_PROFILE があればその級で決める。"""
    cfg = _cfg(cfg)
    r = resolve(cfg, total_mib)
    if not r["available"]:
        return False
    if "H3_PROFILE" in r["manual"]:
        return r["manual"]["H3_PROFILE"].strip().lower() in TURBO_PROFILES
    if r["config"] in TURBO_CONFIGS:
        return True
    if mode == "share":
        use = usable_mib(cfg, total_mib, mode)
        return bool(use) and use < SHARE_TURBO_MAX_GIB * 1024
    return bool(total_mib) and total_mib < TURBO_TIER_MAX_MIB


def budget_env(env: dict, cfg: Settings, total_mib: Optional[int], budget_mib: Optional[int] = None) -> dict:
    """share のときの h3_budget_env の結果を、標準の構成なら H3_PROFILE = w4a8 に置き換える(VRAM の上限 H3_VRAM_LIMIT_GB はそのまま)。
    lean block は、利用枠(budget_mib)が 40GiB 以上なら外し(H3_LEAN_BLOCK=0)、未満なら級の既定を明示する(総 VRAM が大きくても、枠が小さければ外さない)。
    高画質(48GB)は H3_PROFILE = w4a8 と、利用枠で決めた lean block・FF 分割(high48_lean。56GiB 以上なら外す)、最高画質(高速)は H3_PROFILE = 32gb
    (h3_budget_env は利用枠 64GiB で 48gb 級を返すが、この構成は 32gb 級の組み合わせで測った)。28GiB 未満のフル版の「軽くて速い(4bit)」は H3_PROFILE = lite。"""
    r = resolve(cfg, total_mib)
    if r["config"] == "light":
        return {**env, "H3_PROFILE": "lite"}
    if not r["available"]:
        return env
    if r["config"] == "high48":
        return {**env, "H3_PROFILE": "w4a8", **high48_lean(budget_mib)}
    if r["config"] == "best_fast":
        return {**env, "H3_PROFILE": "32gb"}
    if r["config"] != "standard":
        return env
    lean = "0" if (budget_mib or 0) >= LEAN_OFF_MIB else LEAN_DEFAULT
    return {**env, "H3_PROFILE": "w4a8", "H3_LEAN_BLOCK": lean}


def default_budget_gib(cfg: Settings, total_mib: Optional[int], base_gib: Optional[float]) -> Optional[float]:
    """share のときの H3 の既定の利用枠(GiB)。標準の構成なら 31GiB 以上(5090 と同じ上限が保てる量)、高画質(48GB)は 44GiB 以上、最高画質(高速)は 64GiB 以上(どちらも実測から。定数のところ)。"""
    if base_gib is not None and total_mib:
        floor = {"standard": STANDARD_BUDGET_GIB, "high48": HIGH48_BUDGET_GIB, "best_fast": BEST_FAST_BUDGET_GIB}.get(active_config(cfg, total_mib))
        if floor is not None:
            return max(base_gib, floor)
    return base_gib


def budget_warning(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None, budget_gib: Optional[float] = None) -> Optional[str]:
    """高画質(48GB)・最高画質(高速)で、share の利用枠が要る量より小さいときの警告(落とさずに知らせる)。budget_gib は起動時の実際の枠(無ければ
    studio.toml に書いた vram_budget_gb。既定の枠は下限以上なので、書いていなければ出ない)。"""
    cfg = _cfg(cfg)
    if mode != "share":
        return None
    need = {"high48": HIGH48_MIN_BUDGET_GIB, "best_fast": BEST_FAST_MIN_BUDGET_GIB}.get(active_config(cfg, total_mib))
    gib = budget_gib if budget_gib is not None else cfg.component_budget_gb("h3")
    if need is None or gib is None or gib >= need:
        return None
    label = CONFIG_LABEL[active_config(cfg, total_mib)]
    return (f"H3 の利用枠({gib:g} GiB)が、{label}に要る {need}GiB より小さいので、VRAM 不足で止まることがあります。"
            f"利用枠(studio.toml の vram_budget_gb)を {need}GiB 以上にするか、設定で構成を替えてください")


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
    """ref2va のリクエストに付ける reference_image_short_edge。標準の構成は仕上がりの 2048 / 1024、高画質(48GB)・最高画質(高速)は常に 2048
    (仕上がりの欄は出ない)。最高画質・28GiB 未満・ライト版は None(付けない)。"""
    conf = active_config(cfg, total_mib)
    finish = check_finish(finish)
    if conf in ("high48", "best_fast"):
        return FIXED_EDGE
    return FINISH_EDGE[finish] if conf == "standard" else None


# ---- 作品の記録 ----

FAST_INEFFECTIVE = ("仕上がり「高速」は、この構成(最高画質・高画質(48GB)・最高画質(高速)・総 VRAM 28GiB 未満・ライト版)では効きません"
                    "(参照画像の短い辺は変えません)")


def fast_note(cfg: Settings, total_mib: Optional[int], finish) -> str:
    """仕上がり「高速」を、効かない構成で選んだときの知らせ(作品の警告に残す。黙って無視しない)。効くか選んでいなければ ""。"""
    if check_finish(finish) == "fast" and not standard_active(cfg, total_mib):
        return FAST_INEFFECTIVE
    return ""

def record(cfg: Settings, total_mib: Optional[int], finish=None) -> dict:
    """作品を作るときに params へ残す {h3_config, h3_look, finish}。28GiB 未満・ライト版は「最高画質 + やわらか」(いままでの構成そのもの)。"""
    r = resolve(cfg, total_mib)
    return {"h3_config": r["config"], "h3_look": r["look"] if r["available"] else LEGACY["h3_look"], "finish": check_finish(finish)}


def describe(conf: str, look: str, small: bool = False) -> str:
    if small and conf in SMALL_LABEL or conf == "light":          # 画の傾向は選べないので、動画のモデルの名前だけ
        return SMALL_LABEL[conf]
    return f"{CONFIG_LABEL.get(conf, conf)}・{LOOK_LABEL.get(look, look)}"


def mismatch_warning(params: dict, cfg: Settings, total_mib: Optional[int]) -> str:
    """作品の記録(無ければ最高画質 + やわらか)といまの設定が違うときの警告文。同じなら ""。"""
    rec = (params.get("h3_config") or LEGACY["h3_config"], params.get("h3_look") or LEGACY["h3_look"])
    now = record(cfg, total_mib)
    cur = (now["h3_config"], now["h3_look"])
    if rec == cur:
        return ""
    small = small_pc(cfg, total_mib)
    return (f"この作品は {describe(*rec, small)} で作りました。今の設定({describe(*cur, small)})で作り直すと見た目が変わることがあります")


# ---- 画面・API 用 ----

def config_unavailable(key: str, cfg: Settings = None, total_mib: Optional[int] = None) -> Optional[str]:
    """構成 key をこの PC で選べない理由(PUT /api/h3/settings が 400 で返す)。選べるなら None。標準の構成は 4bit が無くても保存できる
    (起動のとき最高画質に倒して警告する)ので、ここでは断らない。"""
    cfg = _cfg(cfg)
    if small_pc(cfg, total_mib):
        if key == "light":
            return None if light_ready(cfg) else LIGHT_UNREADY
        if key == "best":
            return None if int8_usable(cfg) else INT8_UNREADY
        return SMALL_ONLY
    if key == "light":
        return LIGHT_ONLY_SMALL
    if key == "high48":
        return high48_unavailable(cfg, total_mib)
    if key == "best_fast":
        return best_fast_unavailable(cfg, total_mib)
    return None


CONFIG_NOTE = {"standard": "4bit の MV 用モデルを GPU に載せたまま速く動かします(32GB のカードでも動きます)",
               "high48": "刈り込み版の 8bit の MV 用モデルを GPU に載せたままにします(VRAM 48GB 以上)",
               "best_fast": "最高画質と同じ重みを GPU に載せたままにします(VRAM 80GB 以上)",
               "best": "これまでの構成です"}
SMALL_NOTE = {"best": "これまでの構成です", "light": "4bit の小さいモデルをファイルから流して、速く動かします"}
STANDARD_UNREADY_NOTE = ("標準の構成の 4bit の重みがありません。選んで保存はできますが、最高画質で起動します"
                         "(setup --h3-4bit で足せます)")


def config_reason(key: str, cfg: Settings = None, total_mib: Optional[int] = None) -> Optional[str]:
    """使えない理由の種類: "vram"(総 VRAM が足りない。画面の箱には出さない)/ "weights"(重みが足りない。足し方を箱に出す)/ None(使える)。"""
    cfg = _cfg(cfg)
    if config_unavailable(key, cfg, total_mib) is None:
        return None
    need = {"high48": HIGH48_MIN_MIB, "best_fast": BEST_FAST_MIN_MIB}.get(key)
    return "vram" if need is not None and (not total_mib or total_mib < need) else "weights"


def choices(cfg: Settings = None, total_mib: Optional[int] = None) -> list:
    """画面の構成の選択肢 [{key, label, available, note, reason}](4 つ全部。reason は config_reason。note は使えない理由、使えるときは 1 行の説明。agent_llm.bundled_choices と同じ形)。
    標準の構成は 4bit が無くても保存できる(available は真。note に、最高画質で起動することを書く)。28GiB 未満のフル版は、動画のモデルの 2 つだけ。"""
    cfg = _cfg(cfg)
    out = []
    if small_pc(cfg, total_mib):
        for key in SMALL_CONFIGS:
            why = config_unavailable(key, cfg, total_mib)
            out.append({"key": key, "label": SMALL_LABEL[key], "available": why is None, "note": why or SMALL_NOTE[key], "reason": why and "weights"})
        return out
    for key in CONFIGS:
        why = config_unavailable(key, cfg, total_mib)
        note = why or (STANDARD_UNREADY_NOTE if key == "standard" and not w4a8_ready(cfg) else CONFIG_NOTE[key])
        out.append({"key": key, "label": CONFIG_LABEL[key], "available": why is None, "note": note, "reason": config_reason(key, cfg, total_mib)})
    return out


def view(cfg: Settings = None, total_mib: Optional[int] = None, mode: Optional[str] = None) -> dict:
    """GET /api/h3/settings の中身。"""
    cfg = _cfg(cfg)
    r = resolve(cfg, total_mib)
    return {"available": r["available"], "small": r["small"], "select": r["select"], "config": r["config"], "look": r["look"], "saved": r["saved"], "w4a8": r["w4a8"],
            "manual": r["manual"], "warning": r["warning"], "finish_choices": r["available"] and r["config"] == "standard",
            "look_applies": look_applies(cfg, total_mib, mode), "size_cap": size_cap(cfg, total_mib, mode), "total_mib": total_mib,
            "choices": choices(cfg, total_mib) if r["available"] or r["select"] else [], "budget_warning": budget_warning(cfg, total_mib, mode)}
