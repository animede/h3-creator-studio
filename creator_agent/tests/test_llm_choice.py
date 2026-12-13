"""使う LLM の切り替え: 管理役の POST /api/agent/llm/ensure(404 なら従来の /api/llm/ensure)、接続先の種類ごとの鍵・ツール・思考・画像の判定、
接続先が替わったときの画像入力の確認のやり直し、GET /api/llms と PUT /api/llm。"""
import dataclasses
import json
import types

import httpx
import pytest

from yuzu_agent import llm as llm_mod
from yuzu_agent import server as server_mod
from yuzu_agent.agent import Agent
from yuzu_agent.config import Config
from yuzu_agent.llm import LLM
from yuzu_agent.media import Media
from yuzu_agent.server import create_app
from yuzu_agent.store import Store
from test_agent import MockLLM, MockMCP, config  # noqa: F401  (config はフィクスチャ)

BUNDLED = {"kind": "bundled", "base_url": "http://127.0.0.1:8701/v1", "model": "gemma", "context_tokens": 32768, "key": "26b-a4b",
           "label": "Gemma 4 26B A4B", "api_key_file": "", "tools": "full", "thinking": "on", "vision_trust": "high"}
API = {"kind": "api", "base_url": "http://qwen.test/v1", "model": "qwen3-vl", "context_tokens": 65536, "key": "",
       "label": "Qwen3-VL", "api_key_file": "", "tools": "full", "thinking": "auto", "vision_trust": "high"}


@pytest.fixture
def studio_config(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n[app]\ndata_dir = "'
                   + str(tmp_path / "data") + '"\n', encoding="utf-8")
    return Config.load(cfg)


def patch_studio(monkeypatch, handler):
    """管理役への通信(httpx.AsyncClient(base_url=studio_url))を handler に差し替える。"""
    real = httpx.AsyncClient
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda **kw: real(transport=kw.get("transport") or httpx.MockTransport(handler), base_url=kw.get("base_url", "")))


async def test_resolve_uses_the_new_endpoint_and_keeps_the_choice(studio_config, monkeypatch):
    calls = []
    patch_studio(monkeypatch, lambda req: (calls.append(req.url.path), httpx.Response(200, json=BUNDLED))[1])
    llm = LLM(studio_config)
    await llm.resolve_studio()
    assert calls == ["/api/agent/llm/ensure"]
    assert (llm.kind, llm.tools_mode, llm.vision_trust, llm.model_key, llm.model_label) == ("bundled", "full", "high", "26b-a4b", "Gemma 4 26B A4B")


async def test_resolve_falls_back_to_the_old_endpoint_on_404(studio_config, monkeypatch):
    """古い管理役(/api/agent/llm/ensure が無い)では従来の /api/llm/ensure。しばらくは新しい口を聞き直さない。"""
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/api/agent/llm/ensure":
            return httpx.Response(404, json={"detail": "Not Found"})
        return httpx.Response(200, json={"base_url": "http://127.0.0.1:8701/v1", "model": "gemma", "context_tokens": 16384, "key": "e4b", "label": "Gemma 4 E4B"})
    patch_studio(monkeypatch, handler)
    llm = LLM(studio_config)
    await llm.resolve_studio()
    await llm.resolve_studio()
    assert calls == ["/api/agent/llm/ensure", "/api/llm/ensure", "/api/llm/ensure"]
    assert llm.model == "gemma" and llm.kind == ""
    assert llm.tools_mode == studio_config.tools           # 管理役が教えないときは config の値
    assert llm.vision_trust == "low"                       # 古い管理役: 同梱 E4B は参考扱い(従来どおり)
    assert llm.wants_thinking()                            # 同梱は思考 ON(config の規則)


def test_api_key_comes_from_the_env_or_the_file_and_may_be_empty(studio_config, tmp_path, monkeypatch):
    monkeypatch.delenv("YUZU_AGENT_API_KEY", raising=False)
    llm = LLM(studio_config)
    llm._studio = {**llm_mod.EMPTY_STUDIO, **BUNDLED}
    assert llm.api_key() == ""                                 # 同梱は鍵なし
    llm._studio = {**llm_mod.EMPTY_STUDIO, **API}
    assert llm.api_key() == ""                                 # 鍵なしの API を許す
    key = tmp_path / "key"
    key.write_text("sk-test-1234567890\n")
    llm._studio["api_key_file"] = str(key)
    assert llm.api_key() == "sk-test-1234567890"
    assert llm.redact('{"x": "sk-test-1234567890"}') == '{"x": "[REDACTED]"}'
    monkeypatch.setenv("YUZU_AGENT_API_KEY", "from-env")
    assert llm.api_key() == "sk-test-1234567890"               # 登録のファイルが勝つ(YUZU_AGENT_API_KEY は、登録に鍵の指定が無いときだけ)
    llm._studio["api_key_file"] = ""
    assert llm.api_key() == "from-env"
    monkeypatch.setenv("YCS_TEST_KEY", "sk-from-named-env")
    llm._studio["api_key_env"] = "YCS_TEST_KEY"                # 登録の環境変数がいちばん先
    llm._studio["api_key_file"] = str(key)
    assert llm.api_key() == "sk-from-named-env"
    monkeypatch.delenv("YCS_TEST_KEY")
    with pytest.raises(RuntimeError, match="鍵の環境変数 YCS_TEST_KEY がありません"):
        llm.api_key()
    llm._studio["api_key_env"] = ""
    monkeypatch.delenv("YUZU_AGENT_API_KEY")
    llm._studio["api_key_file"] = str(tmp_path / "missing")
    with pytest.raises(RuntimeError):
        llm.api_key()
    llm._studio["api_key_file"] = ""
    assert llm.redact("abc") == "abc"                          # 鍵が空でも本文を壊さない


async def test_the_key_of_the_chosen_api_is_sent_after_resolving(studio_config, tmp_path, monkeypatch):
    """鍵は resolve_studio の後で決める(同梱 → API に替わった最初の要求から、API の鍵を付ける)。"""
    monkeypatch.delenv("YUZU_AGENT_API_KEY", raising=False)
    key = tmp_path / "key"
    key.write_text("sk-test-1234567890")
    seen = []
    patch_studio(monkeypatch, lambda req: httpx.Response(200, json={**API, "api_key_file": str(key)}))
    llm = LLM(studio_config)
    llm._transport = httpx.MockTransport(lambda req: (seen.append(req.headers.get("authorization")), httpx.Response(200, json={"data": []}))[1])
    await llm.request("GET", "models")
    assert seen == ["Bearer sk-test-1234567890"]


def test_thinking_follows_the_kind(studio_config):
    llm = LLM(studio_config)
    llm._studio = {**llm_mod.EMPTY_STUDIO, **BUNDLED, "thinking": "auto"}
    assert llm.wants_thinking()                                # 同梱は ON
    llm._studio = {**llm_mod.EMPTY_STUDIO, **API, "thinking": "auto"}
    assert not llm.wants_thinking()                            # API は触らない
    llm._studio["thinking"] = "on"
    assert llm.wants_thinking()
    llm._studio = {**llm_mod.EMPTY_STUDIO, **BUNDLED, "thinking": "off"}
    assert not llm.wants_thinking()
    openai = LLM(dataclasses.replace(studio_config, provider="openai", base_url="http://x/v1", model="m"))
    assert not openai.wants_thinking() and openai.kind == "api"        # provider = openai は今までどおり


def test_tools_and_vision_trust_follow_the_studio_answer(studio_config, tmp_path):
    llm = LLM(studio_config)
    llm._studio = {**llm_mod.EMPTY_STUDIO, **BUNDLED, "tools": "core", "vision_trust": "low"}
    assert (llm.tools_mode, llm.vision_trust) == ("core", "low")
    store = Store(studio_config.data_dir)
    agent = Agent(studio_config, store, MockMCP(), llm, Media(studio_config, store))
    assert agent.tools_mode() == "core" and agent.weak_eye()
    assert all(t["function"]["name"] in __import__("yuzu_agent.agent", fromlist=["CORE_TOOLS"]).CORE_TOOLS for t in agent.schemas())
    llm._studio.update(tools="full", vision_trust="high")
    assert agent.tools_mode() == "full" and not agent.weak_eye()
    agent.config = dataclasses.replace(studio_config, vision_trust="low")          # config の固定が勝つ
    assert agent.weak_eye()
    store.db.close()


async def test_a_new_target_makes_the_image_check_run_again(studio_config, monkeypatch):
    answers = [BUNDLED, API]
    patch_studio(monkeypatch, lambda req: httpx.Response(200, json=answers[0]))
    llm = LLM(studio_config)
    await llm.resolve_studio()
    llm._checked_at, llm._stream_ok = 12345.0, False
    await llm.resolve_studio()
    assert llm._checked_at == 12345.0 and llm._stream_ok is False       # 同じ接続先なら確認し直さない
    answers[0] = API
    await llm.resolve_studio()
    assert llm._checked_at == 0 and llm._stream_ok is True and llm.kind == "api"
    llm._checked_at = 99.0
    llm.forget_studio()
    assert llm._checked_at == 0 and llm.base_url == "" and not llm.capabilities["checked"]


# ---- server ----

class Handler:
    def __init__(self):
        self.calls = []
        self.put_status = 200

    def __call__(self, req):
        self.calls.append((req.method, req.url.path))
        if req.method == "GET":
            return httpx.Response(200, json={"selected": "studio:12b", "choices": [{"id": "studio:12b", "label": "Gemma 4 12B", "kind": "bundled", "available": True, "note": ""}]})
        if self.put_status != 200:
            return httpx.Response(self.put_status, json={"detail": "同梱 LLM が使用中です。終わってから替えてください"})
        return httpx.Response(200, json={"selected": json.loads(req.content)["id"], "choices": []})


def app_with(config, monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(server_mod, "httpx", types.SimpleNamespace(
        AsyncClient=lambda **kw: real(transport=httpx.MockTransport(handler), base_url=kw.get("base_url", "")), HTTPError=httpx.HTTPError))
    return create_app(config, MockMCP(), MockLLM())


async def call(app, method, path, **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers={"X-Yuzu-Request": "1"}) as c:
        return await c.request(method, path, **kw)


async def test_llms_relays_the_studio_list(studio_config, monkeypatch):
    h = Handler()
    app = app_with(studio_config, monkeypatch, h)
    r = await call(app, "GET", "/api/llms")
    assert r.status_code == 200 and r.json()["selected"] == "studio:12b" and r.json()["fixed"] is False
    assert h.calls == [("GET", "/api/agent/llms")]
    assert (await call(app, "GET", "/api/status")).json()["llm_choice"] == "studio:12b"
    app.state.store.db.close()


async def test_llms_is_fixed_for_my_own_llm_and_for_an_old_studio(config, studio_config, monkeypatch):
    app = create_app(config, MockMCP(), MockLLM())                    # provider = openai
    r = (await call(app, "GET", "/api/llms")).json()
    assert r["fixed"] is True and r["selected"] == "config" and r["choices"][0]["label"] == config.model
    assert (await call(app, "PUT", "/api/llm", json={"id": "studio:e4b"})).status_code == 400
    app.state.store.db.close()
    old = app_with(studio_config, monkeypatch, lambda req: httpx.Response(404, json={"detail": "Not Found"}))
    r = (await call(old, "GET", "/api/llms")).json()
    assert r["fixed"] is True and len(r["choices"]) == 1
    old.state.store.db.close()


async def test_put_llm_switches_and_forgets_the_old_target(studio_config, monkeypatch):
    h = Handler()
    app = app_with(studio_config, monkeypatch, h)
    r = await call(app, "PUT", "/api/llm", json={"id": "api:qwen"})
    assert r.status_code == 200 and r.json()["selected"] == "api:qwen"
    assert h.calls == [("PUT", "/api/agent/llm")]
    app.state.store.db.close()


async def test_put_llm_is_refused_while_a_reply_is_being_made(studio_config, monkeypatch):
    h = Handler()
    app = app_with(studio_config, monkeypatch, h)
    chat = app.state.store.new_chat()
    app.state.store.status(chat, "thinking")
    r = await call(app, "PUT", "/api/llm", json={"id": "studio:e4b"})
    assert r.status_code == 409 and "返事を作っている会話か、承認を待っている会話" in r.json()["detail"] and h.calls == []
    assert (await call(app, "GET", "/api/status")).json()["busy_chats"] == 1
    app.state.store.status(chat, "idle")
    h.put_status = 409                                                # 管理役の同梱 LLM が使用中
    r = await call(app, "PUT", "/api/llm", json={"id": "studio:e4b"})
    assert r.status_code == 409 and "使用中" in r.json()["detail"]
    app.state.store.db.close()


async def test_401_says_the_key_is_missing_or_wrong(studio_config, monkeypatch):
    """外部の API は鍵が要ることが多い。401 / 403 は鍵の置き場所を案内する(本文はそのまま見せない)。"""
    monkeypatch.delenv("YUZU_AGENT_API_KEY", raising=False)
    patch_studio(monkeypatch, lambda req: httpx.Response(200, json=API))
    llm = LLM(studio_config)
    llm._transport = httpx.MockTransport(lambda req: httpx.Response(401, text="<html>secret page</html>"))
    with pytest.raises(RuntimeError) as e:
        await llm.request("GET", "models")
    assert "鍵が無いか、違います" in str(e.value) and "api_key_env" in str(e.value) and "secret" not in str(e.value)
