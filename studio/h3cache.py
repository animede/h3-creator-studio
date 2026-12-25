# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MiniMax-H3 の量子化キャッシュ(<エンジン>/models/prequant)の有無と、参照モード(Ref2VA / Ref2I)にキャッシュが要るかどうか。

エンジン(minimax-h3 の core/runner.py)は、重みを量子化キャッシュのファイルから流す構成(H3_GROUP_STREAM_HOST=file。Windows と、
搭載 RAM が 48GB 未満の PC で自動で選ばれる)で参照モード用のキャッシュ(transformer_ref_int8)が無いと、Ref2VA / Ref2I を断る
(bf16 の 66GB から RAM の上で量子化できないため)。MV は曲の分離と演出に数分かけてから最初のシーンで断られる(2026-11-26、Windows の
実機の報告)ので、管理役が先に確かめて、作り方(エンジンの scripts/prepare_lowvram.py --ref)を出す。setup(scripts/setup.py)も、
既に入れてあるエンジンのキャッシュをここで確かめる。判定はエンジンの実装を写したもの(エンジン側が変わったら合わせる)。
"""
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Optional

from . import config
from .config import Settings
from .i18n import msg

COMPONENT = "h3"
BASE_CACHE, REF_CACHE = "transformer_int8", "transformer_ref_int8"     # 本体(T2VA / FL2VA / T2I)と参照モード用
FILE_STREAM_BELOW_GB = 48.0         # エンジンの H3_GROUP_STREAM_FILE_BELOW_GB の既定(10 進の GB)
ENGINE_REFUSAL = "int8 cache of transformer_ref"      # エンジンが参照モードを断るときの英文(RuntimeError)の一部
MISSING_TEMPLATE = ("MiniMax-H3 の参照モード用のキャッシュ(transformer_ref_int8、約 32GB)がありません。MV・参照画像を使うショート動画・"
                    "動画タブの参照モードに要ります。スタジオを止めてから、次を実行して作ってください(数時間。途中で止めると、作りかけの分は"
                    "再実行で最初から作り直します): {command}。または setup.bat --only h3(Linux は ./setup.sh --only h3)でも作れます")


def _is_win(plat: str = None) -> bool:
    return (plat or sys.platform) == "win32"


def engine_env(cfg: Settings = None) -> dict:
    """エンジンが受け取る環境変数。管理役は自分の環境に studio.toml の [components.h3.env] を重ねて渡す(procman.start)。
    外付けに置いたとき(studio/storage.py)は、キャッシュの場所を倉庫(外れていれば作業場の写し)にする。書いた env が勝つ。"""
    from . import storage
    cfg = cfg or config.settings
    return {**os.environ, **storage.check_env(COMPONENT, cfg), **storage.explicit_env(COMPONENT, cfg)}


# ---- キャッシュの場所と有無 ----

def prequant_dir(h3_dir, env: dict = None) -> Path:
    """量子化キャッシュの置き場所。エンジンと同じく H3_TRANSFORMER_PREQUANT_DIR → H3_TE_PREQUANT_DIR → <エンジン>/models/prequant
    (相対パスはエンジンのフォルダから。エンジンはそこで起動する)。"""
    env = os.environ if env is None else env
    for key in ("H3_TRANSFORMER_PREQUANT_DIR", "H3_TE_PREQUANT_DIR"):
        value = str(env.get(key) or "").strip()
        if value:
            return Path(h3_dir) / value       # 絶対パスならそのまま
    return Path(h3_dir) / "models" / "prequant"


# 32B のテキストエンコーダの量子化済み(Qwen3-VL-32B を 51 層にして nf4 にしたもの)。MiniMax-H3 は 32gb / 48gb 級(H3_TE_PRUNE=1。
# およそ VRAM 20〜48GB のカード、またはスタジオの共有モード)で動いたときに、ここへ保存する(core/runner.py _te_prequant_dir)。
# 80gb / 96gb 級は層を減らさない別の名前(te_bnb-4bit_prune0)で保存し、prepare_lowvram.py は作らない(8〜16GB の級は小さい代わりの
# エンコーダ(4B + 投影)を使う)。画像のエンジン(MiniMax-H3-Image)のテキストエンコーダと同じもので、setup はあれば画像のエンジンにも
# 使わせる(画像のエンジンの準備の約 57GB の取得と量子化を省く)
SHARED_TE_NAME = "te_bnb-4bit_prune1"


def te_prequant_dir(h3_dir, env: dict = None) -> Path:
    """テキストエンコーダの量子化済みの置き場所。エンジンと同じく H3_TE_PREQUANT_DIR → <エンジン>/models/prequant。"""
    env = os.environ if env is None else env
    value = str(env.get("H3_TE_PREQUANT_DIR") or "").strip()
    return Path(h3_dir) / value if value else Path(h3_dir) / "models" / "prequant"


def shared_te(h3_dir, env: dict = None) -> Optional[Path]:
    """動画のエンジンが作った 32B のテキストエンコーダ(できあがったもの。保存は一時フォルダからの名前の変更なので、config.json が
    あれば揃っている)。無ければ None。"""
    d = te_prequant_dir(h3_dir, env) / SHARED_TE_NAME
    return d if (d / "config.json").is_file() else None


def cache_ready(d) -> bool:
    """キャッシュのフォルダができあがっているか。prepare_lowvram.py もエンジンも <名前>.tmp に作ってから名前を変えるので、作りかけは
    この名前にならない。エンジンの読み込みは config.json と meta.json の両方を要る(meta.json が無いと bf16 から作り直そうとする)。"""
    return (Path(d) / "config.json").is_file() and (Path(d) / "meta.json").is_file()


LITE_BASE_CACHE, LITE_REF_CACHE = "transformer_base_pruned_ck_w4a8", "transformer_ref_pruned_ck_w4a8"   # ライト版(H3_PROFILE=lite)
LITE_STATE = "pruned_ck_w4a8_state.safetensors"
LITE_MISSING_TEMPLATE = ("MiniMax-H3 の参照モード用のキャッシュ(ライト版、transformer_ref_pruned_ck_w4a8、約 12.5GB)がありません。"
                         "MV・参照画像を使うショート動画・動画タブの参照モードに要ります。スタジオを止めてから、"
                         "setup.bat --lite(Linux は ./setup.sh --lite)を実行すると足せます(Kijai の公開済みの重み 11.8GB を取得して変換します)")


def lite_profile(env: dict = None) -> bool:
    """エンジンがライト版の級(H3_PROFILE=lite、docs/LITE.md)で動くか。キャッシュの名前と有無の見方が変わる。"""
    env = os.environ if env is None else env
    return str(env.get("H3_PROFILE") or "").strip().lower() == "lite"


def lite_cache_ready(d) -> bool:
    """ライト版のキャッシュ(scripts/convert_kijai_w4a8.py の出力): config.json と safetensors(meta.json は書かない)。"""
    return (Path(d) / "config.json").is_file() and (Path(d) / LITE_STATE).is_file()


W4A8_CACHES = (LITE_BASE_CACHE, LITE_REF_CACHE)       # 標準の構成(H3_PROFILE=w4a8)は文章から動画・最初と最後の画からも 4bit の本体を使う
W4A8_STATES = ("pruned_ck_w4a8_state.safetensors", "pruned_ck_w4a8_state.pt")
STANDARD_MISSING_TEMPLATE = ("MiniMax-H3 の標準の構成に要る 4bit の重み(transformer_base_pruned_ck_w4a8・transformer_ref_pruned_ck_w4a8、"
                             "約 25GB)がありません。スタジオを止めてから、setup.bat --h3-4bit(Linux は ./setup.sh --h3-4bit)を実行すると足せます"
                             "(Kijai の公開済みの重み 約 24GB を取得して変換します)。または、設定で最高画質に切り替えてください")


# 28GiB 未満のフル版で「軽くて速い(4bit)」(studio/h3config.py の light。エンジンの級はライト版と同じ H3_PROFILE=lite)を選んだときに使う重み
LIGHT_COMMAND = "setup --only h3 --h3-4bit"
LIGHT_MISSING_TEMPLATE = ("MiniMax-H3 の「軽くて速い(4bit)」に要る重み(transformer_base_pruned_ck_w4a8・transformer_ref_pruned_ck_w4a8、"
                          "約 25GB)がありません。スタジオを止めてから、setup.bat --only h3 --h3-4bit(Linux は ./setup.sh --only h3 --h3-4bit)を"
                          "実行すると足せます(Kijai の公開済みの重み 約 24GB を取得して変換します)")


def light_ready(h3_dir, env: dict = None) -> bool:
    """「軽くて速い(4bit)」の重みが 2 つとも揃っているか。lite の級はファイルから流すので、config.json と safetensors が要る
    (標準の構成が受ける .pt だけでは足りない)。置き場所は prequant_dir と同じ。"""
    try:
        root = prequant_dir(h3_dir, env)
        return all(lite_cache_ready(root / cache) for cache in W4A8_CACHES)
    except OSError:
        return False


def int8_usable(h3_dir, env: dict = None, plat: str = None) -> bool:
    """今までの int8 で動かせるか: int8 のキャッシュが 1 つでもできている(--no-ref の人は本体だけ)か、エンジンが起動時に作れる
    (重みをファイルから流さない PC = RAM の多い Linux で、bf16 の原本が HF のキャッシュにある)。"""
    env = os.environ if env is None else env
    try:
        d = prequant_dir(h3_dir, env)
        if cache_ready(d / BASE_CACHE) or cache_ready(d / REF_CACHE):
            return True
        if file_streaming(env, plat):
            return False
        return any((hf_hub_cache(env) / HF_MODEL_DIR / "snapshots").glob(f"*/transformer/{SHARD_GLOB}"))
    except OSError:
        return False


def w4a8_ready(h3_dir, env: dict = None) -> bool:
    """標準の構成の 4bit の重み(transformer_base_pruned_ck_w4a8 と transformer_ref_pruned_ck_w4a8 の state)が両方あるか。
    置き場所は prequant_dir と同じ(env の置き場所の指定も見る)。MV 用だけでは文章から動画でエンジンが止まるので、両方を要る。"""
    try:
        root = prequant_dir(h3_dir, env)
        return all(any((root / cache / name).is_file() for name in W4A8_STATES) for cache in W4A8_CACHES)
    except OSError:
        return False


# 高画質(48GB)(H3_PROFILE=w4a8 + 参照モードだけ刈り込み版の 8bit。studio/h3config.py): エンジンが H3_PRUNED_QUANT=int8dyn-convrot で作るキャッシュ
# (core/pruned.py PRUNED_QUANT_SPECS の cache_name と state_filename。meta.json はエンジンが読むときの照合に要る)。文章から動画・最初と最後の画は 4bit の本体
HIGH48_CACHE = "transformer_ref_pruned_int8convrot"
HIGH48_STATE = "pruned_int8convrot_state.pt"
HIGH48_FILES = (HIGH48_STATE, "config.json", "meta.json")
HIGH48_COMMAND = "setup --only h3 --h3-high48"       # 足す手順(画面の短い案内に出す文字列。1 か所。ほかの案内の「setup --h3-4bit」と同じ書き方 = setup.bat / ./setup.sh に付ける)
HIGH48_MISSING_TEMPLATE = ("MiniMax-H3 の高画質(48GB)に要る刈り込み版の 8bit の重み(transformer_ref_pruned_int8convrot、約 20GB)がありません。"
                           "スタジオを止めてから、setup.bat --only h3 --h3-high48(Linux は ./setup.sh --only h3 --h3-high48)を実行すると足せます"
                           "(約 38GB を取得して変換します。残るのは約 20GB)。"
                           "または、設定で標準の構成に切り替えてください")


def high48_ready(h3_dir, env: dict = None) -> bool:
    """高画質(48GB)に要る刈り込み版の 8bit のキャッシュ(<prequant>/transformer_ref_pruned_int8convrot/ の state・config.json・meta.json)が
    あるか。置き場所は prequant_dir と同じ(env の置き場所の指定も見る)。ライト版の級(H3_PROFILE=lite)は見ない。"""
    try:
        d = prequant_dir(h3_dir, env) / HIGH48_CACHE
        return all((d / name).is_file() for name in HIGH48_FILES)
    except OSError:
        return False


def int8_ready(h3_dir, env: dict = None) -> bool:
    """最高画質の int8(transformer_int8 と transformer_ref_int8)が両方できあがっているか(最高画質(高速)の条件。ライト版の級は見ない)。"""
    try:
        d = prequant_dir(h3_dir, env)
        return cache_ready(d / BASE_CACHE) and cache_ready(d / REF_CACHE)
    except OSError:
        return False


def te_prune1_ready(h3_dir, env: dict = None) -> bool:
    """刈り込みのテキストエンコーダのキャッシュ(te_bnb-4bit_prune1。shared_te)があるか(最高画質(高速)の条件)。"""
    try:
        return shared_te(h3_dir, env) is not None
    except OSError:
        return False


def cache_status(h3_dir, env: dict = None) -> dict:
    """{"base": 本体のキャッシュがあるか, "ref": 参照モード用があるか, "dir": 置き場所}。ライト版は W4A8 のキャッシュを見る。"""
    d = prequant_dir(h3_dir, env)
    if lite_profile(env):
        return {"base": lite_cache_ready(d / LITE_BASE_CACHE), "ref": lite_cache_ready(d / LITE_REF_CACHE), "dir": d}
    return {"base": cache_ready(d / BASE_CACHE), "ref": cache_ready(d / REF_CACHE), "dir": d}


# ---- 準備(prepare_lowvram.py)で残った bf16 の原本 ----
# prepare はシャードを 1 つずつ落として int8 化し、読み終わったら消すが、Windows では Defender の検査などがファイルを掴んでいて
# 消せないことがあり、警告を出して残したまま続ける(1 本 約 4.6GB。2026-11-26、Windows 10 の実機でディスクが足りなくなった)。
# 新しいエンジンは最後にもう一度消す(sweep_sources)が、古いエンジンで作った分と、それでも残った分を setup が片づける。
# 消すのは、int8 キャッシュが完成していて、かつエンジンがそのキャッシュから流す構成(file streaming: Windows か RAM 48GB 未満)のときだけ。
# bf16 を直接読む構成(RAM 48GB 以上の Linux、96GB 級)では原本をエンジンが使うので触らない。

HF_MODEL_DIR = "models--MiniMaxAI--MiniMax-H3"
SHARD_GLOB = "diffusion_pytorch_model-*-of-*.safetensors"
TE_SHARD_GLOB = "model-*-of-*.safetensors"          # text_encoder(32B、14 本 66.7GB)。画像のエンジンの準備がここから量子化する
BF16_TIER_MIB = 90 * 1024          # 96gb 級(エンジンの core/profile.py TIERS: 総 VRAM 90GB 以上)は量子化せず bf16 を読む
BF16_TE_TIER_MIB = 70 * 1000 ** 3 // 1024 ** 2   # 80gb 級(総 VRAM 70GB(10 進)以上)から上は TE を枝刈りせず(H3_TE_PRUNE なし)、量子化済み
                                   # te_bnb-4bit_prune0 を bf16 の原本から作る。prune1 があっても原本は要る(12-12 の監査。unify_te が prune1 を作るようになったため)
PROJ_TE_MAX_MIB = 19073            # 16gb / 8gb 級(総 VRAM 20GB(10 進)未満)は 32B のテキストエンコーダを使わない(4B + 投影)


def hf_hub_cache(env: dict = None) -> Path:
    """Hugging Face のキャッシュ(hub)の場所。huggingface_hub と同じ: HF_HUB_CACHE → HF_HOME/hub → ~/.cache/huggingface/hub(Windows も同じ)。"""
    env = os.environ if env is None else env
    value = str(env.get("HF_HUB_CACHE") or "").strip()
    if value:
        return Path(value)
    home = str(env.get("HF_HOME") or "").strip()
    return (Path(home) if home else Path.home() / ".cache" / "huggingface") / "hub"


def stale_snapshots(env: dict = None) -> list:
    """いま使っていない版の snapshots/<コミット> フォルダ。Hugging Face は版ごとにフォルダを作り、refs/main がいまの版を指す。
    Windows はリンクを使わず実体をコピーするので、配布元が更新されるたびに版ごと重複する(2026-11-26、Windows 10 の実機: 72GB × 2)。
    refs/main が読めなければ [](どれが使われているか分からないので触らない)。"""
    env = os.environ if env is None else env
    root = hf_hub_cache(env) / HF_MODEL_DIR
    try:
        current = (root / "refs" / "main").read_text(encoding="utf-8").strip()
    except OSError:
        return []
    if not current or not (root / "snapshots" / current).is_dir():
        return []
    return sorted(p for p in (root / "snapshots").iterdir() if p.is_dir() and p.name != current)


def te_source_unused(h3_dir, env: dict = None, total_mib: Optional[int] = None) -> bool:
    """動画のエンジンが 32B のテキストエンコーダの bf16 の原本を読まない構成か: 16gb / 8gb 級(4B + 投影を使う)か、
    70GB(10 進)未満の級(32gb / 48gb / w4a8)で量子化済み(te_bnb-4bit_prune1)を持っている。それ以外(32gb / 48gb 級で量子化済みが
    まだ無い、80gb 以上 = prune1 を使わず原本から prune0 を作る)は原本を読むことがある。"""
    env = os.environ if env is None else env
    if total_mib is not None and total_mib < PROJ_TE_MAX_MIB:
        return True
    if total_mib is not None and total_mib >= BF16_TE_TIER_MIB:
        return False                   # 80gb / 96gb 級: 枝刈りしない TE(prune0)を原本から作るので、prune1 があっても原本は消せない
    return shared_te(h3_dir, env) is not None


def leftover_shards(h3_dir, env: dict = None, plat: str = None, total_mib: Optional[int] = None, te_ready: bool = False) -> dict:
    """消してよい原本 {"transformer": [...], "transformer_ref": [...], "text_encoder": [...]}(完成したキャッシュがある分だけ。無ければ {})。
    transformer / transformer_ref は int8 キャッシュが完成していて、エンジンが重みをファイルから流す構成(file streaming)のときだけ
    (RAM の多い PC は bf16 の本体を直接読むことがある)。text_encoder は、画像のエンジンが原本を要らず(te_ready: 量子化済みがある、
    または画像のエンジンを入れていない)、動画のエンジンも原本を読まない構成(te_source_unused)のとき。動画のエンジンは量子化済みの
    テキストエンコーダがあれば先にそれを読む(core/runner.py _load_te_from_prequant)ので、text_encoder は file streaming かどうかに
    よらない(RAM の多い Linux の PC でも、最初の起動で取った 66.7GB の原本を消せる。2026-12-12)。96gb 級は bf16 を読むので {}。
    いまの版の snapshots だけを見る(使っていない版は stale_snapshots で丸ごと消す)。"""
    env = os.environ if env is None else env
    if total_mib is not None and total_mib >= BF16_TIER_MIB:
        return {}
    st = cache_status(h3_dir, env) if file_streaming(env, plat) else {"base": False, "ref": False}
    base = hf_hub_cache(env) / HF_MODEL_DIR / "snapshots"
    stale = {p.name for p in stale_snapshots(env)}
    out = {}
    for sub, ok, glob in (("transformer", st["base"], SHARD_GLOB), ("transformer_ref", st["ref"], SHARD_GLOB),
                          ("text_encoder", te_ready and te_source_unused(h3_dir, env, total_mib), TE_SHARD_GLOB)):
        if not ok or not base.is_dir():
            continue
        files = sorted(p for p in base.glob(f"*/{sub}/{glob}") if (p.is_file() or p.is_symlink()) and p.parent.parent.name not in stale)
        if files:
            out[sub] = files
    return out


def sweep_leftovers(h3_dir, env: dict = None, plat: str = None, total_mib: Optional[int] = None, te_ready: bool = False) -> tuple:
    """残った原本(symlink と実体の両方)と、使っていない版のフォルダを消す。(空けた GB, 消せなかったパス)。"""
    import shutil

    freed, failed = 0.0, []
    for snap in stale_snapshots(env):
        size = sum(f.stat().st_size for f in snap.rglob("*") if f.is_file() and not f.is_symlink())    # リンクの先(blob)は数えない
        shutil.rmtree(snap, ignore_errors=True)
        if snap.exists():
            failed.append(snap)
        else:
            freed += size / 1e9
    for files in leftover_shards(h3_dir, env, plat, total_mib, te_ready).values():
        for p in files:
            real = Path(os.path.realpath(p))
            size = real.stat().st_size if real.exists() else 0
            ok = True
            for q in (p, real):
                try:
                    q.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    ok = False
            if ok:
                freed += size / 1e9
            else:
                failed.append(p)
    return freed, failed


# ---- 参照モードにキャッシュが要る構成か ----

def total_ram_gb() -> Optional[float]:
    """搭載 RAM(GB、10 進)。エンジンの ram_gb() と同じ値: /proc/meminfo があればその MemTotal(kB)/ 1e6、無ければ psutil の
    total / 1e9(どちらも小数 1 桁に丸める)。読めなければ None。"""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1e6, 1)
    except (OSError, ValueError, IndexError):
        pass
    try:
        import psutil
        return round(psutil.virtual_memory().total / 1e9, 1)
    except Exception:  # noqa: BLE001
        return None


def file_streaming(env: dict = None, plat: str = None) -> bool:
    """エンジンが重みを量子化キャッシュのファイルから流す構成(file)になるか。エンジンの _group_stream_host_hint() と同じ:
    H3_GROUP_STREAM_HOST の明示(pinned / file)があればそれ。無ければ(auto)Windows は常に file(WDDM ではピン留めの転送が遅いため)、
    それ以外は搭載 RAM が H3_GROUP_STREAM_FILE_BELOW_GB(既定 48、10 進の GB)未満なら file。RAM が分からなければ file としない。"""
    env = os.environ if env is None else env
    host = str(env.get("H3_GROUP_STREAM_HOST") or "auto").strip().lower()
    if host in ("pinned", "file"):
        return host == "file"
    if _is_win(plat):
        return True
    try:
        below = float(str(env.get("H3_GROUP_STREAM_FILE_BELOW_GB") or "").strip() or FILE_STREAM_BELOW_GB)
    except ValueError:
        below = FILE_STREAM_BELOW_GB
    ram = total_ram_gb()
    return ram is not None and ram < below


def group_offload(env: dict = None) -> bool:
    """参照モードを group(ブロックごとに GPU へ流す)の経路で読むか。キャッシュが無いと断るのはこの経路だけ。H3_LOWVRAM を group 以外
    ("0" / "1")に明示していれば使わない。書いていなければ、エンジンが VRAM の級で決める(32GB 以下の級は group)ので、使うとみなす。"""
    env = os.environ if env is None else env
    return str(env.get("H3_LOWVRAM") or "").strip().lower() in ("", "group")


# ---- 作り方 ----

def _venv_python(h3_dir, win: bool) -> str:
    """エンジンの venv の python(エンジンのフォルダからの相対)。components.py と同じく venv → .venv の順で探し、無ければ venv。"""
    for v in ("venv", ".venv"):
        if (Path(h3_dir) / v / ("Scripts/python.exe" if win else "bin/python")).is_file():
            return f".\\{v}\\Scripts\\python.exe" if win else f"{v}/bin/python"
    return ".\\venv\\Scripts\\python.exe" if win else "venv/bin/python"


def _ps_literal(text: str) -> str:
    """PowerShell の文字列 '...'(中の ' は 2 つ重ねる。\\ はそのまま)。"""
    return "'" + text.replace("'", "''") + "'"


def _ps_arg(text: str) -> str:
    """PowerShell の引数。空白や記号があるときだけ '...' で囲む。"""
    return _ps_literal(text) if re.search(r"[\s'\"`$&;(){}@#,|<>]", text) else text


def moved_prequant_dir(h3_dir, env: dict = None) -> Optional[Path]:
    """置き場所を環境変数で変えていれば、その場所(prepare_lowvram.py にも H3_TE_PREQUANT_DIR で渡す。prepare はそれだけを見る)。"""
    target = prequant_dir(h3_dir, env)
    return None if target == Path(h3_dir) / "models" / "prequant" else target


def prepare_command(h3_dir, env: dict = None, plat: str = None, ref: bool = True, keep_source: bool = False) -> str:
    """キャッシュを作る 1 行(Windows は PowerShell、それ以外は bash)。ref で参照モード用も(--ref)、keep_source で bf16 の重みを
    消さずに残す(--keep-source。prepare は既定で、量子化したシャードを HF のキャッシュから消す)。できているキャッシュは prepare が飛ばす。"""
    win = _is_win(plat)
    d = Path(h3_dir)
    moved = moved_prequant_dir(d, env)
    args = (" --ref" if ref else "") + (" --keep-source" if keep_source else "")
    py = _venv_python(d, win)
    if win:
        env_part = f"$env:H3_TE_PREQUANT_DIR={_ps_literal(str(moved))}; " if moved else ""
        return f"cd {_ps_arg(str(d))}; {env_part}{py} scripts\\prepare_lowvram.py{args}"
    env_part = f"H3_TE_PREQUANT_DIR={shlex.quote(str(moved))} " if moved else ""
    return f"cd {shlex.quote(str(d))} && {env_part}{py} scripts/prepare_lowvram.py{args}"


def command_for(cfg: Settings = None, plat: str = None) -> str:
    """設定のエンジン(h3)のフォルダで、参照モード用のキャッシュを作る 1 行。"""
    cfg = cfg or config.settings
    return prepare_command(cfg.component_dir(COMPONENT), engine_env(cfg), plat)


# ---- 管理役が使う口 ----

def has_prepare_script(h3_dir) -> bool:
    """エンジンに scripts/prepare_lowvram.py があるか(2026-11-18 から。参照モードを断るのも同じ日から。それより古いエンジンは断らない)。"""
    return (Path(h3_dir) / "scripts" / "prepare_lowvram.py").is_file()


def four_bit_config(cfg: Settings, env: dict, total_mib: Optional[int] = None) -> Optional[str]:
    """H3 が 4bit の本体で動く構成なら、その名前(standard / high48。28GiB 未満のフル版の「軽くて速い(4bit)」は light)。そうでなければ None(最高画質・最高画質(高速)・ライト版)。
    4bit が無く、書いた env も級を指していなければ、4bit の構成にはならない(resolve は最高画質に倒す)ので、総 VRAM を測らずに None。"""
    from . import gpu, h3config
    if lite_profile(env):
        return None
    manual = str(cfg.component_env(COMPONENT).get("H3_PROFILE") or "").strip()
    if not (manual or h3config.w4a8_ready(cfg) or h3config.saved(cfg)["config"] == "light"):
        return None
    if total_mib is None:
        total_mib = gpu.smi_mib("total")
    conf = h3config.resolve(cfg, total_mib)["config"]
    return conf if conf in ("standard", "high48", "light") else None


def standard_active(cfg: Settings, env: dict, total_mib: Optional[int] = None) -> bool:
    """H3 が標準の構成(H3_PROFILE=w4a8。4bit の重みで動く)で動くか(studio/h3config.py の判定)。"""
    return four_bit_config(cfg, env, total_mib) == "standard"


def ref_cache_state(cfg: Settings = None, plat: str = None, total_mib: Optional[int] = None) -> dict:
    """参照モード用のキャッシュの様子: {"needed": 要る構成か, "ready": あるか, "dir": エンジンのフォルダ, "cache_dir": キャッシュのフォルダ,
    "command": 作る 1 行}。h3 が無効か、エンジンのフォルダが無ければ needed は False(エンジンが動かないので、そちらの案内が先)。
    prepare_lowvram.py の無い古いエンジンも False(作るコマンドが無く、エンジンもこの理由では断らない。失敗はエンジンの理由で出る)。
    標準の構成で動くとき(four_bit_config。total_mib は総 VRAM、無ければ nvidia-smi)は、int8 ではなく 4bit の 2 つを見る("standard": True。高画質(48GB)は 4bit の 2 つ + 刈り込み版の 8bit を見る("high48": True)。
    4bit が無いのは、書いた env が H3_PROFILE=w4a8 を指しているときだけ。設定の選び方では、4bit が無ければ最高画質で動くので、下の int8 の見方になる)。"""
    cfg = cfg or config.settings
    d = cfg.component_dir(COMPONENT)
    env = engine_env(cfg)
    if lite_profile(env):
        # ライト版: 級が file で流す構成なので、参照用の W4A8 キャッシュ(safetensors)が要る。作り方は setup --lite
        cache = prequant_dir(d, env) / LITE_REF_CACHE
        needed = COMPONENT in cfg.component_names() and d.is_dir()
        return {"needed": bool(needed), "ready": lite_cache_ready(cache), "dir": str(d), "cache_dir": str(cache),
                "command": "setup --lite", "lite": True}
    four = four_bit_config(cfg, env, total_mib)
    if four == "high48":
        # 高画質(48GB): 参照モードは刈り込み版の 8bit(+ 文章から動画は 4bit の本体)。最高画質の int8(transformer_ref_int8)は要らない
        needed = COMPONENT in cfg.component_names() and d.is_dir()
        return {"needed": bool(needed), "ready": w4a8_ready(d, env) and high48_ready(d, env), "dir": str(d),
                "cache_dir": str(prequant_dir(d, env) / HIGH48_CACHE), "command": HIGH48_COMMAND, "lite": False, "high48": True}
    if four == "light":
        needed = COMPONENT in cfg.component_names() and d.is_dir()
        return {"needed": bool(needed), "ready": light_ready(d, env), "dir": str(d), "cache_dir": str(prequant_dir(d, env) / LITE_REF_CACHE),
                "command": LIGHT_COMMAND, "lite": False, "light": True}
    if four == "standard":
        needed = COMPONENT in cfg.component_names() and d.is_dir()
        return {"needed": bool(needed), "ready": w4a8_ready(d, env), "dir": str(d), "cache_dir": str(prequant_dir(d, env) / LITE_REF_CACHE),
                "command": "setup --h3-4bit", "lite": False, "standard": True}
    cache = prequant_dir(d, env) / REF_CACHE
    needed = (COMPONENT in cfg.component_names() and d.is_dir() and has_prepare_script(d) and group_offload(env)
              and file_streaming(env, plat))
    return {"needed": bool(needed), "ready": cache_ready(cache), "dir": str(d), "cache_dir": str(cache),
            "command": prepare_command(d, env, plat), "lite": False}


def missing_message(command: str, lite: bool = False, standard: bool = False, high48: bool = False, light: bool = False):
    """キャッシュが無いときの案内(画面・400・ジョブの失敗に出す。英訳は studio/i18n.py の EN)。"""
    if light:
        return msg(LIGHT_MISSING_TEMPLATE)
    if high48:
        return msg(HIGH48_MISSING_TEMPLATE)
    if standard:
        return msg(STANDARD_MISSING_TEMPLATE)
    return msg(LITE_MISSING_TEMPLATE) if lite else msg(MISSING_TEMPLATE, command=command)


def ref_cache_hint(st: dict, cfg: Settings = None):
    """ref_cache_state の結果から、要るのに無いときの案内(無ければ None)。外付けに置いていて外れているだけなら、作り方ではなく
    「外付けの SSD がつながっていません」(作り直すと、つなぎ直したときに 32GB を無駄に作ることになる)。"""
    from . import storage
    if not (st["needed"] and not st["ready"]):
        return None
    return storage.offline_message(COMPONENT, cfg) or missing_message(st["command"], st.get("lite", False), st.get("standard", False), st.get("high48", False),
                                                                      st.get("light", False))


def ref_cache_error(cfg: Settings = None, total_mib: Optional[int] = None) -> Optional[str]:
    """参照モードに要るキャッシュが無ければ、その案内。要らない構成か、あれば None。"""
    return ref_cache_hint(ref_cache_state(cfg, total_mib=total_mib), cfg)


def check_ref_cache(cfg: Settings = None, total_mib: Optional[int] = None) -> None:
    """参照モードを使う仕事を受ける前に確かめる。キャッシュが要るのに無ければ ValueError(案内。API は 400 にする)。
    標準の構成で動くときは 4bit の 2 つを、最高画質などは今までどおり int8 を見る。"""
    err = ref_cache_error(cfg, total_mib)
    if err:
        raise ValueError(err)


def is_engine_refusal(detail: str) -> bool:
    """エンジンの失敗の理由が「参照モード用のキャッシュが無い」か(古い制作の再開・やり直しは、ここで案内に置き換える)。"""
    return ENGINE_REFUSAL in str(detail or "")
