# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""制作エージェントが使う LLM の選択: 同梱 LLM のモデル(Gemma 4 E4B / 12B / 26B A4B)か、studio.local.toml に登録した OpenAI 互換の API。

選んだものは studio.local.toml の [agent] llm に残る(再起動後も同じ)。エージェントは毎回の要求の前に resolve() の結果(POST /api/agent/llm/ensure)で
接続先・ツールの数・思考・画像の判定の信用度を知る。同梱のモデルはスタジオ自身(プロンプト強化・作詞)と共有する。

登録の書き方(studio.local.toml):
    [agent]
    llm = "studio"             # "studio" = 同梱 LLM([llm] model のモデル)/ 登録した API の名前
    [agent.llms.qwen]
    label = "Qwen3-VL 32B"     # 省略時は model
    base_url = "http://127.0.0.1:8080/v1"
    model = "qwen3-vl-32b"
    api_key_env = "QWEN_API_KEY"   # 鍵を入れた環境変数の名前(こちらを勧める)。要らなければ書かない
    api_key_file = ""          # または、鍵の 1 行だけのファイル。どちらも無ければ鍵なし
    # 省略可: context_tokens = 0 / thinking = "auto"|"on"|"off" / vision_trust = "auto"|"low"|"high" / tools = "auto"|"full"|"core"
鍵の決め方: api_key_env → api_key_file → (どちらも書いていなければ)環境変数 YUZU_AGENT_API_KEY → 鍵なし。鍵の中身は管理役も返さない。
後方互換: [agent] provider = "openai" + base_url / model / api_key_file は、名前 "custom" の登録として扱う。
"""
import copy
import logging
import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx

from . import config as config_mod
from . import llm as llmmod
from .config import Settings

log = logging.getLogger("studio.agent_llm")

BUNDLED = "studio"                  # [agent] llm の値: 同梱 LLM
CUSTOM = "custom"                   # 後方互換の登録名([agent] provider = "openai")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_warned: set = set()                # 同じ警告を何度も出さない(画面が読み直すたびに増えるので)


class Busy(Exception):
    """同梱 LLM が使用中・起動中で、モデルを替えられない(API では 409)。message は利用者向けの日本語。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _warn(msg: str) -> None:
    if msg not in _warned:
        _warned.add(msg)
        log.warning(msg)


def _pick(value, allowed: tuple, default: str = "auto") -> str:
    v = str(value or "").strip().lower()
    return v if v in allowed else default


# ---- 登録された API ----

def registered(cfg: Settings) -> dict:
    """登録された API {名前: {label, base_url, model, api_key_env, api_key_file, context_tokens, thinking, vision_trust, tools}}。不正なものは警告を出して除く。"""
    a = cfg.agent
    out = {}
    llms = a.get("llms")
    for name, e in (llms.items() if isinstance(llms, dict) else []):
        name = str(name)
        if not NAME_RE.match(name) or name == BUNDLED:
            _warn(f"[agent.llms.{name}] の名前は使えません(英数字・-・_ だけ。\"{BUNDLED}\" は同梱 LLM の名前)。無視します")
            continue
        if not isinstance(e, dict):
            _warn(f"[agent.llms.{name}] は表(節)で書いてください。無視します")
            continue
        base_url, model = str(e.get("base_url") or "").strip(), str(e.get("model") or "").strip()
        if not base_url or not model:
            _warn(f"[agent.llms.{name}] に base_url か model がありません。無視します")
            continue
        out[name] = _entry(e, base_url, model)
    if CUSTOM not in out and str(a.get("provider") or "studio").strip().lower() == "openai":     # 古い書き方: [agent] provider = "openai"
        base_url, model = str(a.get("base_url") or "").strip(), str(a.get("model") or "").strip()
        if base_url and model:
            out[CUSTOM] = _entry({"api_key_file": a.get("api_key_file"), "context_tokens": a.get("context_tokens")}, base_url, model)
        else:
            _warn("[agent] provider = \"openai\" ですが base_url か model がありません。同梱 LLM を使います")
    return out


def _entry(e: dict, base_url: str, model: str) -> dict:
    try:
        ctx = max(0, int(e.get("context_tokens") or 0))
    except (TypeError, ValueError):
        ctx = 0
    return {"label": str(e.get("label") or "").strip() or model, "base_url": base_url.rstrip("/"), "model": model,
            "api_key_env": _env_name(e.get("api_key_env"), base_url), "api_key_file": str(e.get("api_key_file") or "").strip(), "context_tokens": ctx,
            "thinking": _pick(e.get("thinking"), ("auto", "on", "off")),
            "vision_trust": _pick(e.get("vision_trust"), ("auto", "low", "high")),
            "tools": _pick(e.get("tools"), ("auto", "full", "core"))}


def _env_name(value, where: str) -> str:
    name = str(value or "").strip()
    if name and not ENV_RE.match(name):
        _warn(f"api_key_env = {name!r}({where})は環境変数の名前として使えません(英数字と _、先頭は数字以外)。無視します")
        return ""
    return name


def key_state(e: dict) -> tuple:
    """登録の鍵の状態 → (使えるか, 画面の注記)。鍵の中身は見せない。環境変数はこのプロセスのもの(エージェントは管理役から起動され、同じ環境変数を受け継ぐ)。"""
    if e.get("api_key_env"):
        name = e["api_key_env"]
        return (True, f"鍵: 環境変数 {name}") if os.environ.get(name, "").strip() else (False, f"鍵の環境変数 {name} がありません")
    if e.get("api_key_file"):
        path = Path(e["api_key_file"]).expanduser()
        return (True, "鍵: ファイル") if path.is_file() else (False, f"鍵のファイルがありません: {path}")
    if os.environ.get("YUZU_AGENT_API_KEY", "").strip():
        return True, "鍵: 環境変数 YUZU_AGENT_API_KEY"
    return True, "鍵なし"


def current(cfg: Settings) -> str:
    """いま選んでいる LLM: "studio"(同梱)か、登録した API の名前。"""
    apis = registered(cfg)
    want = str(cfg.agent.get("llm") or "").strip()
    if not want:
        return CUSTOM if CUSTOM in apis else BUNDLED
    if want == BUNDLED:
        return BUNDLED
    if want in apis:
        return want
    _warn(f"[agent] llm = {want!r} は登録されていません([agent.llms.{want}])。同梱 LLM を使います")
    return BUNDLED


def selected_id(cfg: Settings) -> str:
    cur = current(cfg)
    return "api:" + cur if cur != BUNDLED else "studio:" + str(cfg.llm.get("model") or "e4b").strip().lower()


# ---- 選択肢 ----

def _gguf_present(cfg: Settings, key: str) -> bool:
    """key のモデルの重みがこの PC にあるか。[llm] gguf で重みを指定しているときは、いまの [llm] model だけ(指定のファイルがあれば)。"""
    now = str(cfg.llm.get("model") or "e4b").strip().lower()
    if str(cfg.llm.get("gguf") or "").strip() and key != now:
        return False
    probe = copy.copy(cfg)
    probe.llm = {**cfg.llm, "model": key}
    try:
        return llmmod.find_gguf(probe) is not None
    except llmmod.LlmError:
        return False


def _host_of(url: str) -> str:
    p = urlparse(url)
    return p.netloc or url


def choices(cfg: Settings, llm=None) -> dict:
    """{"selected": id, "choices": [{id, label, kind: bundled|api, available, note}]}。llm(Llm)は外部の llama-server かの判定に使う。"""
    external = False
    if llm is not None:
        try:
            external = bool(llm.panel().get("external"))
        except Exception:  # noqa: BLE001
            external = False
    now = str(cfg.llm.get("model") or "e4b").strip().lower()
    ram = llmmod.host_ram_gib()
    out = []
    for key, m in llmmod.MODELS.items():
        ok, note = True, ""
        if not _gguf_present(cfg, key):
            ok, note = False, f"重みがありません(setup --llm-model {key} で入れる。{m['size']})"
        elif m["min_ram_gib"] and ram is not None and ram < m["min_ram_gib"]:
            ok, note = False, f"{llmmod.MOE_MIN_RAM_HINT} の PC 向けです(この PC は {ram:.0f}GB)"
        elif external and key != now:
            ok, note = False, "外部の llama-server を使っているので替えられません"
        out.append({"id": "studio:" + key, "label": m["label"], "kind": "bundled", "available": ok, "note": note})
    for name, e in registered(cfg).items():
        ok, key_note = key_state(e)
        out.append({"id": "api:" + name, "label": e["label"], "kind": "api", "available": ok, "note": f"{_host_of(e['base_url'])} · {key_note}"})
    return {"selected": selected_id(cfg), "choices": out}


# ---- 選ぶ ----

async def select(cfg: Settings, llm, choice_id: str) -> dict:
    """選択を studio.local.toml に書いて、メモリの設定にも反映する。不明・使えない id は ValueError、同梱 LLM が使用中のときは Busy。"""
    table = {c["id"]: c for c in choices(cfg, llm)["choices"]}
    c = table.get(str(choice_id))
    if c is None:
        raise ValueError(f"不明な LLM です: {choice_id}")
    if not c["available"]:
        raise ValueError(f"{c['label']} は使えません: {c['note']}")
    local = Path(cfg.root) / "studio.local.toml"
    if c["kind"] == "api":
        name = c["id"][len("api:"):]
        _write(local, "[agent]", "llm", name)
        cfg.agent["llm"] = name
        return choices(cfg, llm)
    await _switch_bundled(cfg, llm, c["id"][len("studio:"):])
    _write(local, "[agent]", "llm", BUNDLED)
    cfg.agent["llm"] = BUNDLED
    return choices(cfg, llm)


async def _switch_bundled(cfg: Settings, llm, key: str) -> None:
    """同梱 LLM のモデルを key にする([llm] model を書き、自分で起動した llama-server が動いていれば止める)。使用中・起動中なら Busy。"""
    now = str(cfg.llm.get("model") or "e4b").strip().lower()
    if key == now:
        return
    p = llm.panel()
    if p.get("in_use") or p.get("state") == "starting":
        raise Busy("同梱 LLM が使用中です。終わってから替えてください")
    _write(Path(cfg.root) / "studio.local.toml", "[llm]", "model", key)
    cfg.llm["model"] = key
    if llm.panel().get("can_stop"):       # 自分で起動した llama-server は古いモデルのまま。止めると次に使うとき新しいモデルで起動する
        await llm.stop()


# ---- スタジオの画面(エンジンの欄の同梱 LLM の行)から: 同梱のモデルだけを替える ----

def bundled_choices(cfg: Settings, llm=None) -> dict:
    """{"selected": "e4b" など, "choices": [{key, label, available, note}], "agent": 制作エージェントが登録した API を使っていればその名前(画面の注記用。同梱なら "")}。"""
    ch = choices(cfg, llm)
    out = [{"key": c["id"][len("studio:"):], "label": c["label"], "available": c["available"], "note": c["note"]}
           for c in ch["choices"] if c["kind"] == "bundled"]
    cur = current(cfg)
    agent = "" if cur == BUNDLED else registered(cfg)[cur]["label"]
    return {"selected": str(cfg.llm.get("model") or "e4b").strip().lower(), "choices": out, "agent": agent}


async def select_bundled(cfg: Settings, llm, key: str) -> dict:
    """スタジオの画面から同梱のモデルを替える。[agent] llm には触らない(制作エージェントが API を選んでいれば、そのまま)。
    不明・使えないモデルは ValueError、使用中は Busy。"""
    table = {c["key"]: c for c in bundled_choices(cfg, llm)["choices"]}
    c = table.get(str(key))
    if c is None:
        raise ValueError(f"不明な LLM です: {key}")
    if not c["available"]:
        raise ValueError(f"{c['label']} は使えません: {c['note']}")
    await _switch_bundled(cfg, llm, c["key"])
    return bundled_choices(cfg, llm)


def _write(local: Path, head: str, key: str, value: str) -> None:
    if not config_mod.write_local_value(local, head, key, config_mod.toml_string(value)):
        raise ValueError(f"studio.local.toml の {head} に書けませんでした({head.strip('[]')} が別の形で書かれています)")


# ---- エージェントが毎回聞く ----

def tools_mode(cfg: Settings) -> str:
    """LLM に出すツールの数("full" / "core")。[agent] tools が full / core ならそれ。auto なら 同梱 26B A4B → full・他の同梱 → core・API → 登録の tools(auto は full)。"""
    mode = _pick(cfg.agent.get("tools"), ("auto", "full", "core"))
    if mode != "auto":
        return mode
    cur = current(cfg)
    if cur == BUNDLED:
        return "full" if str(cfg.llm.get("model") or "e4b").strip().lower() == "26b-a4b" else "core"
    t = registered(cfg)[cur]["tools"]
    return t if t != "auto" else "full"


def thinking_mode(cfg: Settings) -> str:
    """"on" / "off" / "auto"(= 触らない)。[agent] thinking が on / off ならそれ、auto なら 同梱 → on・API → 登録の thinking。"""
    mode = _pick(cfg.agent.get("thinking"), ("auto", "on", "off"))
    if mode != "auto":
        return mode
    cur = current(cfg)
    return "on" if cur == BUNDLED else registered(cfg)[cur]["thinking"]


def vision_trust(cfg: Settings) -> str:
    """"low" / "high"。[agent] vision_trust が low / high ならそれ、auto なら 同梱 E4B → low・他の同梱 → high・API → 登録の値(auto は high)。"""
    mode = _pick(cfg.agent.get("vision_trust"), ("auto", "low", "high"))
    if mode != "auto":
        return mode
    cur = current(cfg)
    if cur == BUNDLED:
        return "low" if str(cfg.llm.get("model") or "e4b").strip().lower() == "e4b" else "high"
    v = registered(cfg)[cur]["vision_trust"]
    return v if v != "auto" else "high"


async def ensure_bundled(llm, cfg: Settings) -> dict:
    """同梱 LLM を使える状態にして口を返す(画像入力が要るので投影ファイルつき)。起動できなければ LlmError。"""
    base = await llm.ensure_running(projector=True)
    model = ""
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(base + "/v1/models")
            model = next((m.get("id") for m in (r.json().get("data") or []) if m.get("id")), "") if r.status_code == 200 else ""
    except (httpx.HTTPError, ValueError):
        pass
    chosen = llmmod.model_of(cfg)
    return {"base_url": base + "/v1", "model": model, "context_tokens": chosen["ctx"],
            "key": chosen["key"], "label": chosen["label"]}      # エージェントの画面に「同梱 LLM: Gemma 4 E4B」と出すため


async def resolve(cfg: Settings, llm) -> dict:
    """エージェントが毎回の要求の前に呼ぶ口。同梱なら llama-server を起こして口を返し、API なら触らずに登録の値を返す。鍵の中身は返さない(パスだけ)。"""
    cur = current(cfg)
    common = {"tools": tools_mode(cfg), "thinking": thinking_mode(cfg), "vision_trust": vision_trust(cfg)}
    if cur == BUNDLED:
        return {"kind": "bundled", **await ensure_bundled(llm, cfg), "api_key_env": "", "api_key_file": "", **common,
                "in_use": llm.in_use}      # 先に使っている数(同梱は 1 件ずつ答えるので、エージェントが「混み合っています」と出すのに使う)
    e = registered(cfg)[cur]
    return {"kind": "api", "base_url": e["base_url"], "model": e["model"], "label": e["label"], "context_tokens": e["context_tokens"],
            "key": "", "api_key_env": e["api_key_env"], "api_key_file": e["api_key_file"], **common}
