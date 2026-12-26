
import json
import pytest


def test_studio_provider_needs_no_llm_endpoint(tmp_path):
    """provider = "studio" なら [llm] の接続先・モデル・キーは要らず、studio に毎回聞く(llm.resolve_studio)。"""
    import tomllib
    from yuzu_agent.config import Config
    from yuzu_agent.llm import LLM
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n[app]\nport = 8711\n', encoding="utf-8")
    c = Config.load(cfg)
    assert c.provider == "studio" and c.base_url == "" and c.model == "" and c.api_key() == ""
    llm = LLM(c)
    assert llm.base_url == "" and llm.model == ""
    llm._studio = {"base_url": "http://127.0.0.1:8701/v1", "model": "gemma"}
    assert llm.base_url == "http://127.0.0.1:8701/v1" and llm.model == "gemma"
    tomllib.loads(cfg.read_text(encoding="utf-8"))


def test_redact_with_no_key_leaves_text_alone(tmp_path):
    from yuzu_agent.config import Config
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n', encoding="utf-8")
    c = Config.load(cfg)
    assert c.redact('{"role": "assistant"}') == '{"role": "assistant"}'


def test_thinking_follows_provider_unless_fixed(tmp_path):
    """思考は provider = "studio" なら要求ごとに ON(auto)、"openai" なら触らない。"on" / "off" で固定できる。"""
    from yuzu_agent.config import Config
    base = '[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n'
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n' + base, encoding="utf-8")
    assert Config.load(cfg).wants_thinking()
    cfg.write_text('[llm]\nprovider = "studio"\nthinking = "off"\n' + base, encoding="utf-8")
    assert not Config.load(cfg).wants_thinking()
    cfg.write_text('[llm]\nbase_url = "http://x/v1"\nmodel = "m"\napi_key_file = "k"\n' + base, encoding="utf-8")
    assert not Config.load(cfg).wants_thinking()
    cfg.write_text('[llm]\nbase_url = "http://x/v1"\nmodel = "m"\napi_key_file = "k"\nthinking = "on"\n' + base, encoding="utf-8")
    c = Config.load(cfg)
    assert c.wants_thinking() and c.context_tokens == 0


def test_studio_python_picks_the_platform_venv(tmp_path):
    """studio の MCP サーバは studio の仮想環境の Python で動かす: Windows は .venv\\Scripts\\python.exe、それ以外は .venv/bin/python。"""
    import os
    from yuzu_agent.mcp_client import studio_python
    if os.name != "nt":
        assert studio_python(tmp_path) == tmp_path / ".venv" / "bin" / "python"
    (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
    (tmp_path / ".venv" / "Scripts" / "python.exe").write_text("")
    assert studio_python(tmp_path) == tmp_path / ".venv" / "Scripts" / "python.exe"


async def test_llm_request_retries_when_the_connection_drops(tmp_path, monkeypatch):
    """studio が llama-server を入れ替えた瞬間に切れた要求は、少し待って同じ要求をやり直す(タイムアウトは対象外)。"""
    import asyncio
    import httpx
    from yuzu_agent.config import Config
    from yuzu_agent.llm import LLM
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nbase_url = "http://llm.test/v1"\nmodel = "m"\napi_key_file = "' + str(tmp_path / "k") + '"\n[studio]\nroot = "'
                   + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n', encoding="utf-8")
    (tmp_path / "k").write_text("test-key-1234567890")
    llm = LLM(Config.load(cfg))
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if len(calls) < 3:
            raise httpx.RemoteProtocolError("Server disconnected")
        return httpx.Response(200, json={"data": [{"id": "m"}]})
    llm._transport = httpx.MockTransport(handler)
    monkeypatch.setattr(asyncio, "sleep", lambda s: _noop())                      # 待ち時間なしで回す
    assert await llm.models() == ["m"]
    assert len(calls) == 3
    calls.clear()

    def always_down(request):
        calls.append(1)
        raise httpx.ConnectError("refused")
    llm._transport = httpx.MockTransport(always_down)
    with pytest.raises(RuntimeError, match="ConnectError"):
        await llm.models()
    assert len(calls) == LLM.RETRIES


async def _noop():
    return None


def test_model_label_for_the_connection_panel(tmp_path):
    """画面の接続情報: studio の同梱 LLM なら studio が返す名前(Gemma 4 E4B)、無ければファイル名、自分の LLM ならモデル ID。"""
    from yuzu_agent.config import Config
    from yuzu_agent.llm import LLM
    base = '[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n'
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n' + base, encoding="utf-8")
    llm = LLM(Config.load(cfg))
    assert llm.model_label == ""
    llm._studio = {"base_url": "http://127.0.0.1:8701/v1", "model": "/x/models/gemma-4-E4B-it-Q4_0.gguf", "context_tokens": 16384, "label": ""}
    assert llm.model_label == "gemma-4-E4B-it-Q4_0.gguf"
    llm._studio["label"] = "Gemma 4 E4B"
    assert llm.model_label == "Gemma 4 E4B" and llm.context_tokens == 16384
    cfg.write_text('[llm]\nbase_url = "http://x/v1"\nmodel = "qwen"\napi_key_file = "k"\n' + base, encoding="utf-8")
    assert LLM(Config.load(cfg)).model_label == "qwen"


def _llm(tmp_path):
    from yuzu_agent.config import Config
    from yuzu_agent.llm import LLM
    cfg = tmp_path / "config.toml"
    (tmp_path / "k").write_text("test-key-1234567890")
    cfg.write_text('[llm]\nbase_url = "http://llm.test/v1"\nmodel = "m"\napi_key_file = "' + str(tmp_path / "k") + '"\n[studio]\nroot = "'
                   + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n', encoding="utf-8")
    return LLM(Config.load(cfg))


async def test_streamed_reply_is_reassembled_with_tool_calls(tmp_path):
    """stream の返事: 本文と思考を on_delta で流しながら、tool_calls を index ごとに組み直して、stream なしと同じ形で返す。"""
    import httpx
    llm = _llm(tmp_path)
    chunks = [{"choices": [{"delta": {"reasoning_content": "考え中"}}]},
              {"choices": [{"delta": {"content": "承知"}}]}, {"choices": [{"delta": {"content": "しました。"}}]},
              {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "generate_image", "arguments": "{\"pro"}}]}}]},
              {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "mpt\": \"apple\"}"}}]}}]},
              {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    seen = []

    def handler(request):
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})
    llm._transport = httpx.MockTransport(handler)
    answer = await llm.complete([{"role": "user", "content": "x"}], [], on_delta=lambda k, t: seen.append((k, t)))
    assert answer["content"] == "承知しました。"
    assert answer["tool_calls"] == [{"id": "c1", "type": "function", "function": {"name": "generate_image", "arguments": "{\"prompt\": \"apple\"}"}}]
    assert ("reasoning", "考え中") in seen and ("content", "しました。") in seen


def _sse(*chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode()


OVERFLOW = {"error": {"code": 500, "message": "Context size has been exceeded.", "type": "server_error"}}


async def test_an_error_inside_the_stream_is_retried_not_shown_as_an_empty_reply(tmp_path):
    """llama-server は、問い合わせが重なって文脈を超えると、HTTP 200 のまま途中で {"error": …} を流す(2026-12-26: 読み飛ばして「応答が空」になっていた)。"""
    import httpx
    llm = _llm(tmp_path)
    llm.BUSY_WAIT_S = 0
    replies = [_sse({"choices": [{"delta": {"content": "途中ま"}}]}, OVERFLOW), _sse({"choices": [{"delta": {"content": "できました。"}, "finish_reason": "stop"}]})]
    seen, streamed = [], []

    def handler(request):
        streamed.append(json.loads(request.content)["stream"])
        return httpx.Response(200, content=replies.pop(0), headers={"content-type": "text/event-stream"})
    llm._transport = httpx.MockTransport(handler)
    answer = await llm.complete([], [], on_delta=lambda k, t: seen.append((k, t)))
    assert answer["content"] == "できました。"                                       # 途中までの下書きは混ざらない
    assert seen == [("start", ""), ("content", "途中ま"), ("reset", ""), ("busy", ""), ("start", ""), ("content", "できました。")]
    assert streamed == [True, True] and llm._stream_ok


async def test_the_studio_requests_ahead_are_reported_before_the_reply(tmp_path):
    """同梱 LLM は 1 件ずつ答える。Studio 自身(曲の企画など)が先に使っていれば、返事が始まる前にその数を知らせる。"""
    import httpx
    llm = _llm(tmp_path)
    llm._transport = httpx.MockTransport(lambda r: httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})))
    for kind, want in (("bundled", [("ahead", 2), ("start", ""), ("content", "ok")]), ("api", [("start", ""), ("content", "ok")])):
        seen = []
        llm.config.provider = "studio"
        llm._studio.update(kind=kind, in_use=2, base_url="http://llm.test/v1", model="m")

        async def resolved():
            pass
        llm.resolve_studio = resolved
        await llm.complete([], [], on_delta=lambda k, t: seen.append((k, t)))
        assert seen == want, kind


async def test_an_overflow_before_the_first_word_is_retried_and_keeps_streaming(tmp_path):
    """1 文字も出ないうちに文脈を超えると HTTP 500 で届く。stream の拒否と取り違えて「接続先・キーを確認」と案内しない。"""
    import httpx
    llm = _llm(tmp_path)
    llm.BUSY_WAIT_S = 0
    replies = [httpx.Response(500, json=OVERFLOW), httpx.Response(200, content=_sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}))]
    streamed = []
    llm._transport = httpx.MockTransport(lambda r: (streamed.append(json.loads(r.content)["stream"]), replies.pop(0))[1])
    assert (await llm.complete([], [], on_delta=lambda k, t: None))["content"] == "ok"
    assert streamed == [True, True] and llm._stream_ok


@pytest.mark.parametrize("error,words", [(OVERFLOW, "問い合わせが重なって"), ({"error": {"message": "secret detail"}}, "途中でエラー"), ({"error": "secret detail"}, "途中でエラー")])
async def test_a_lasting_stream_error_tells_the_reason(tmp_path, error, words):
    import httpx
    llm = _llm(tmp_path)
    llm.BUSY_WAIT_S = 0
    calls = []
    llm._transport = httpx.MockTransport(lambda r: (calls.append(1), httpx.Response(200, content=_sse(error), headers={"content-type": "text/event-stream"}))[1])
    with pytest.raises(RuntimeError, match=words) as failed:
        await llm.complete([], [], on_delta=lambda k, t: None)
    assert len(calls) == llm.RETRIES and "secret" not in str(failed.value)           # 接続先の文は、そのまま出さない


async def test_stream_falls_back_when_the_server_refuses_it(tmp_path):
    """stream を受け付けない接続先(HTTP エラー)なら、stream なしで送り直し、以後は stream を使わない。"""
    import httpx
    llm = _llm(tmp_path)
    sent = []

    def handler(request):
        streaming = json.loads(request.content).get("stream", False)
        sent.append(streaming)
        if streaming:
            return httpx.Response(400, json={"error": "stream not supported"})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]})
    llm._transport = httpx.MockTransport(handler)
    assert (await llm.complete([], [], on_delta=lambda k, t: None))["content"] == "ok"
    assert (await llm.complete([], [], on_delta=lambda k, t: None))["content"] == "ok"
    assert sent == [True, False, False]


async def test_resolve_studio_retries_when_the_model_is_empty(tmp_path, monkeypatch):
    """Studio が LLM を入れ替えている瞬間は /api/llm/ensure の model が空で返る。少し待って聞き直す(2026-12-05 の実例)。"""
    import asyncio
    import httpx
    from yuzu_agent import llm as llm_mod
    from yuzu_agent.config import Config
    cfg = tmp_path / "config.toml"
    cfg.write_text('[llm]\nprovider = "studio"\n[studio]\nroot = "' + str(tmp_path) + '"\nurl = "http://127.0.0.1:8700"\n', encoding="utf-8")
    llm = llm_mod.LLM(Config.load(cfg))
    answers = [{"base_url": "http://127.0.0.1:8701/v1", "model": ""}, {"base_url": "http://127.0.0.1:8701/v1", "model": "gemma", "context_tokens": 32768}]
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=answers[min(len(calls) - 1, 1)])
    real = httpx.AsyncClient
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), base_url=kw.get("base_url", "")))
    real_sleep = asyncio.sleep
    monkeypatch.setattr(llm_mod.asyncio, "sleep", lambda s: real_sleep(0))
    await llm.resolve_studio()
    assert calls == ["/api/agent/llm/ensure", "/api/agent/llm/ensure"] and llm.model == "gemma"      # 新しい口(選んでいる LLM を管理役が決める)


async def test_chats_that_start_together_share_one_vision_check(tmp_path):
    import asyncio
    llm = _llm(tmp_path)
    probes = []

    async def request(method, path, payload=None):
        probes.append(path)
        await asyncio.sleep(0.01)
        return {"data": [{"id": llm.model}]} if path == "models" else {"choices": [{"message": {"content": "緑"}}]}
    llm.request = request
    done = await asyncio.gather(*[llm.ensure_capabilities() for _ in range(4)])
    assert probes == ["models", "chat/completions"] and all(c["vision"] is True for c in done)
