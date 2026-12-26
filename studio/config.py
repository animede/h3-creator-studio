# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""設定の読み込み: studio.toml(既定)→ studio.local.toml(個人の上書き)。"""
import copy
import logging
import re
from pathlib import Path
from typing import Optional

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 以前
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("studio.config")


def deep_merge(base: dict, over: dict) -> dict:
    """テーブルは再帰的に混ぜ、それ以外の値は over が勝つ。"""
    out = copy.deepcopy(base)
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def _read_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)


LLM_DEFAULTS = {"port": 8701, "gpu": "auto", "gguf": "", "mmproj": "", "llama_server": "", "tools_dir": "components/llm",
                "model": "e4b", "reasoning": "auto",      # model = "e4b"(既定)/ "12b" / "26b-a4b"(studio/llm.py の MODELS)。reasoning = auto(モデルの既定)/ on / off
                "keep_gpu": "auto",       # 生成中も LLM を GPU に置いたままにするか。auto = 総 VRAM 64GB 以上の PC だけ / on / off
                "resident": "off",        # LLM を起動時に GPU へ載せて置いたままにし、エンジンには残りの VRAM だけを渡す。off / auto / GiB の数(studio/llm.py)
                "save_kv": "on"}          # LLM を入れ替える前後で KV キャッシュを保存・復元する(<tools_dir>/slots、26B で 1 ファイル約 1.2GB)。off で使わない
# 編集タブの書き出しの AI 拡大(studio/upscale.py)。tools_dir = 道具(Real-ESRGAN・RTX VSR の venv)の置き場所、max_edge = 拡大後の長辺の上限(px)
UPSCALE_DEFAULTS = {"tools_dir": "components/upscale", "max_edge": 3840, "rtxvsr_quality": "ULTRA", "relayvsr_strength": 0.6}
# 制作エージェント(creator_agent/)の設定の上書き。既定は管理役の同梱 LLM を共有する。provider = "openai" で自分の LLM(base_url / model / api_key_file)
# llm = 選んでいる LLM("studio" = 同梱 LLM / [agent.llms.<名前>] に登録した API の名前。空なら provider から決める)、llms = 登録した API(studio/agent_llm.py)
AGENT_DEFAULTS = {"provider": "studio", "base_url": "", "model": "", "api_key_file": "", "llm": "", "llms": {},
                  "tools": "auto",             # auto = 同梱 LLM が 26B A4B なら全部、それ以外(縮退)は制作に要る 26 個 / "full" / "core"
                  "thinking": "auto", "vision_trust": "auto", "stream": True, "context_tokens": 0, "auto_approve": False,
                  "timeout_seconds": 600, "max_tokens": 8192, "retry_max_tokens": 16384}
FACECHECK_DEFAULTS = {"tools_dir": "components/facecheck", "python": ""}     # 顔照合(studio/facecheck.py)。python は計算役の Python の上書き(絶対パス)
GPU_MODES = ("auto", "exclusive", "share")


def parse_gpu_mode(value) -> str:
    """[gpu] mode の値を "auto" / "exclusive" / "share" にそろえる。読めなければ auto。"""
    v = str(value).strip().lower()
    if v in GPU_MODES:
        return v
    log.warning("[gpu] mode = %r は読めません(auto / exclusive / share のいずれか)。auto として扱います", value)
    return "auto"


class Settings:
    def __init__(self, data: dict, root: Path):
        self.root = Path(root)
        self.host = str(data.get("host", "127.0.0.1"))
        self.port = int(data.get("port", 8700))
        self.components_dir = str(data.get("components_dir", "components"))
        self.components = {name: dict(tbl) for name, tbl in data.get("components", {}).items()}
        self.llm = {**LLM_DEFAULTS, **data.get("llm", {})}     # 管理役が持つ LLM(llama-server)の設定
        self.agent = {**AGENT_DEFAULTS, **data.get("agent", {})}     # 制作エージェントの設定の上書き
        self.llm_port = int(self.llm["port"])
        self.gpu_mode = parse_gpu_mode(data.get("gpu", {}).get("mode", "auto"))     # GPU に載せるエンジンを 1 つにするか、複数にするか
        self.gpu_devices = str(data.get("gpu", {}).get("devices", "auto"))   # 2 枚以上の GPU のとき、エンジンを寄せる GPU(auto / all / 番号)
        # RAM の少ない PC で、GPU の仕事の前に待機中の読み上げ・同梱 LLM を止めるか(auto = 搭載 RAM 32GiB 未満のとき / always / never)
        self.free_cpu_engines = str(data.get("gpu", {}).get("free_cpu_engines", "auto")).strip().lower()
        self.stop_on_switch = str(data.get("gpu", {}).get("stop_on_switch", "auto")).strip().lower()
        self.mv = dict(data.get("mv", {}))     # MV・ショート動画の音声処理などの設定。tools_python = Demucs と librosa の入った Python
        self.upscale = {**UPSCALE_DEFAULTS, **data.get("upscale", {})}
        self.facecheck = {**FACECHECK_DEFAULTS, **data.get("facecheck", {})}     # 顔照合の道具の置き場所と計算役の Python(studio/facecheck.py)     # 編集タブの書き出しの AI 拡大(道具の置き場所・長辺の上限・RTX VSR の品質)
        # 外付け SSD に重みを置く設定(external_dir / hot_dir / hot_limit_gb / stage / placement)。読み方は studio/storage.py。無ければ今までどおり内蔵
        self.storage = dict(data.get("storage", {}))
        self.edition = dict(data.get("edition", {}))     # 版(studio/edition.py): lite = true、image / music = 使う部品
        self.h3 = dict(data.get("h3", {}))     # 動画エンジンの構成と画の傾向(studio/h3config.py): config = standard / best、look = crisp / soft

    def component_names(self) -> list[str]:
        return [n for n, c in self.components.items() if c.get("enabled", True)]

    def component_dir(self, name: str) -> Path:
        """エンジンのフォルダ。dir があればそれ(相対ならリポジトリ直下から)、無ければ <components_dir>/<repo>。"""
        cfg = self.components.get(name, {})
        if cfg.get("dir"):
            p = Path(str(cfg["dir"])).expanduser()
        else:
            p = Path(self.components_dir) / str(cfg.get("repo", name))
        return p if p.is_absolute() else self.root / p

    def component_port(self, name: str, default: int) -> int:
        return int(self.components.get(name, {}).get("port", default))

    def component_env(self, name: str) -> dict:
        return {str(k): str(v) for k, v in self.components.get(name, {}).get("env", {}).items()}

    def component_budget_gb(self, name: str) -> Optional[float]:
        """share のときの VRAM の利用枠(GiB)の上書き(vram_budget_gb)。書かれていなければ None(総 VRAM から決める)。"""
        v = self.components.get(name, {}).get("vram_budget_gb")
        if v in (None, ""):
            return None
        try:
            gb = float(v)
        except (TypeError, ValueError):
            log.warning("[components.%s] vram_budget_gb = %r は数字ではありません。無視します", name, v)
            return None
        return gb if gb > 0 else None


def load_settings(root: Path = REPO_ROOT) -> Settings:
    root = Path(root)
    data = deep_merge(_read_toml(root / "studio.toml"), _read_toml(root / "studio.local.toml"))
    return Settings(data, root)


def _bare(line: str) -> str:
    """節の見出しの比較用: 後ろのコメントを外す([h3]  # メモ)。"""
    s = line.strip()
    return s.split("#", 1)[0].strip() if s.startswith("[") else s


def toml_string(value) -> str:
    """TOML の文字列リテラル。' を含まなければ '...'、含めば "..." で \\ と " を逃がす。"""
    s = str(value)
    if "'" not in s:
        return f"'{s}'"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_local_value(local_toml: Path, head: str, key: str, literal: str) -> bool:
    """studio.local.toml の節 head(例 "[h3]")に key = literal を書く(節が無ければ作る。同じキーがあれば置き換える)。
    literal は TOML の値の書き方のまま(toml_string(...) か数字)。親の節に同じ名前の値が {...} の形で書いてあると節を足せない
    (TOML の重複)ので、書かずに False。scripts/setup.py の write_local_value と同じ規則(画面の設定から書くために、こちらにも置く)。"""
    local_toml = Path(local_toml)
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


settings = load_settings()


def component_dir(name: str) -> Path:
    return settings.component_dir(name)
