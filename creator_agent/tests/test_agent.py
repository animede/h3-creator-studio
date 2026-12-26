# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from yuzu_agent.agent import Agent, context_messages
from yuzu_agent.config import Config
from yuzu_agent.media import Media
from yuzu_agent.server import create_app
from yuzu_agent.store import Store
from yuzu_agent.__main__ import instance_lock


def tool(name, props=None, required=None):
    return {"name": name, "description": name, "inputSchema": {"type": "object", "properties": props or {}, "required": required or []}}


class MockMCP:
    def __init__(self):
        self.tools = {"studio_status": tool("studio_status"),
            "generate_image": tool("generate_image", {"prompt": {"type": "string"}, "wait": {"type": "boolean"}}, ["prompt"]),
            "get_job": tool("get_job", {"job_id": {"type": "string"}, "wait_s": {"type": "integer"}}, ["job_id"]),
            "upload_media": tool("upload_media", {"path": {"type": "string"}}, ["path"]),
            "enhance_prompt": tool("enhance_prompt", {"text": {"type": "string"}, "tab": {"type": "string"}}, ["text"])}
        self.calls = []
        self.error = None
        self.task = None
        self.fail = False

    async def start(self):
        self.task = asyncio.create_task(asyncio.Event().wait())

    async def close(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)

    async def call(self, name, args):
        self.calls.append((name, args))
        if self.fail:
            raise RuntimeError("MCP応答が不明です。")
        data = ({"job_id": "job-1", "status": "running"} if name == "generate_image"
                else {"prompt": "Wet autumn leaves on dark asphalt after rain, soft overcast light."} if name == "enhance_prompt" else {"ok": True})
        return {"content": [{"type": "text", "text": json.dumps(data)}]}


def call(name, args, id_="call1"):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


class MockLLM:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    async def complete(self, messages, tools, tool_choice="auto", on_delta=None):
        self.requests.append(messages)
        return self.answers.pop(0) if self.answers else {"role": "assistant", "content": "確認しました。"}

    async def models(self):
        return ["test"]


@pytest.fixture
def config(tmp_path):
    key = tmp_path / "key"
    key.write_text("test-private-key-12345")
    return Config("http://localhost:8080/v1", "test", key, tmp_path / "studio", "http://localhost:8700", tmp_path / "data")


def setup(config, *answers):
    store = Store(config.data_dir)
    mcp, llm = MockMCP(), MockLLM(*answers)
    agent = Agent(config, store, mcp, llm, Media(config, store))
    chat = store.new_chat()
    return agent, store, mcp, llm, chat


async def pending(agent, store, chat):
    for _ in range(100):
        approvals = store.snapshot(chat)["approvals"]
        if approvals:
            return approvals[0]
        await asyncio.sleep(0.001)
    raise AssertionError("approval not created")


async def test_read_tool_round_trip(config):
    agent, store, mcp, llm, chat = setup(config, call("studio_status", {}))
    agent.submit(chat, "状況は？")
    await agent.tasks[chat]
    assert mcp.calls == [("studio_status", {})]
    assert store.chat(chat)["status"] == "idle"
    assert [m["role"] for m in llm.requests[1]] == ["system", "user", "assistant", "tool", "user"]   # 末尾は現在の状態
    store.db.close()


async def test_write_requires_approval_exact_effective_args(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat", "wait": True}))
    agent.submit(chat, "画像を作成")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert mcp.calls == []
    assert a["args"] == {"prompt": "cat", "wait": False}
    agent.decide(chat, a["id"], True)
    with pytest.raises(ValueError):
        agent.decide(chat, a["id"], True)
    await task
    assert mcp.calls == [("generate_image", {"prompt": "cat", "wait": False})]
    assert store.snapshot(chat)["watches"][0]["id"] == "job-1"
    store.db.close()


async def test_reject_does_not_execute_or_retry(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    agent.submit(chat, "画像")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    agent.decide(chat, a["id"], False)
    await task
    assert not mcp.calls
    assert len(llm.requests) == 1
    assert store.messages(chat)[-1]["role"] == "tool"
    store.db.close()


async def test_unknown_outcome_no_retry(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    mcp.fail = True
    agent.submit(chat, "画像")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    agent.decide(chat, a["id"], True)
    await task
    assert len(mcp.calls) == 1
    assert len(llm.requests) == 1
    assert store.db.execute("SELECT state FROM approvals").fetchone()[0] == "unknown"
    assert store.messages(chat)[-1]["role"] == "tool"
    store.db.close()


@pytest.mark.parametrize("name,args", [("upload_media", {"path": "/etc/passwd"}), ("shell", {}), ("generate_image", {}), ("generate_image", {"prompt": "cat", "path": "/etc/passwd"}), ("generate_image", {"prompt": 4})])
def test_unknown_tools_and_bad_args_blocked(config, name, args):
    agent, store, *_ = setup(config)
    with pytest.raises(ValueError):
        agent.validated(name, json.dumps(args))
    store.db.close()


async def test_cancel_waiting_closes_protocol(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    agent.submit(chat, "画像")
    task = agent.tasks[chat]
    await pending(agent, store, chat)
    task.cancel()
    await task
    assert not mcp.calls
    assert store.chat(chat)["status"] == "idle"
    assert store.messages(chat)[-1]["role"] == "tool"
    assert not store.snapshot(chat)["approvals"]
    store.db.close()


def test_restart_expires_approval_never_replays(config):
    store = Store(config.data_dir)
    chat = store.new_chat()
    store.message(chat, {"role": "user", "content": "画像"})
    store.message(chat, call("generate_image", {"prompt": "cat"}))
    store.status(chat, "running")
    store.execute("INSERT INTO approvals VALUES (?,?,?,?,?)", ("approve1", chat, "generate_image", "{}", "executing"))
    store.db.close()
    store = Store(config.data_dir)
    assert store.chat(chat)["status"] == "idle"
    assert store.db.execute("SELECT state FROM approvals").fetchone()[0] == "expired"
    assert store.messages(chat)[-1]["role"] == "tool"
    store.db.close()


def test_context_crop_preserves_tool_pairs():
    groups = [[{"role": "user", "content": "x" * 1000}, call("studio_status", {}, str(i)), {"role": "tool", "tool_call_id": str(i), "content": "ok"}] for i in range(6)]
    cropped = context_messages([m for g in groups for m in g], budget=2400)
    assert cropped[0]["role"] == "user"
    ids = {c["id"] for m in cropped for c in m.get("tool_calls", [])}
    assert all(m["tool_call_id"] in ids for m in cropped if m["role"] == "tool")
    assert len(cropped) < 18


def test_media_containment_and_symlink(config, tmp_path):
    store = Store(config.data_dir)
    media = Media(config, store)
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    assert media.register(outside) is None
    media.outputs.mkdir(parents=True)
    image = media.outputs / "test.png"
    image.write_bytes(b"test")
    asset = media.register(image)
    assert asset
    image.unlink()
    image.symlink_to(outside)
    assert media.resolve(asset["url"].split("/")[-1]) is None
    store.db.close()


async def test_api_csrf_read_only_lifecycle_and_no_key(config):
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            assert (await c.get("/api/status")).status_code == 403
            h = {"X-Yuzu-Request": "1"}
            r = await c.get("/api/status", headers=h)
            assert r.status_code == 200
            assert "test-private-key" not in r.text
            assert (await c.post("/api/chats", headers=h | {"Origin": "https://evil.example"})).status_code == 403
            assert (await c.get("/api/status", headers=h | {"Host": "evil.example"})).status_code == 400
            assert (await c.get("/", headers=h)).status_code == 200
            chat = (await c.post("/api/chats", headers=h)).json()["id"]
            r = await c.post(f"/api/chats/{chat}/messages", headers=h, json={"text": "hello test-private-key-12345"})
            assert r.status_code == 202
            task = app.state.agent.tasks.get(chat)
            if task:
                await task
            r = await c.get(f"/api/chats/{chat}", headers=h)
            assert "test-private-key" not in r.text
            assert "[REDACTED]" in r.text
            assert (await c.post("/api/connection-test", headers=h)).json()["ok"]


async def test_multiple_turns_reject_overlap(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    agent.submit(chat, "画像")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    with pytest.raises(ValueError):
        agent.submit(chat, "more")
    agent.decide(chat, a["id"], False)
    await task
    store.db.close()


def test_second_instance_cannot_modify_live_store(config):
    with instance_lock(config):
        with pytest.raises(RuntimeError, match="既に起動"):
            with instance_lock(config):
                pytest.fail("Second instance acquired the lock")
    with instance_lock(config):
        pass


def test_tracking_project_kind_terminal_and_pause(config):
    agent, store, mcp, llm, chat = setup(config)
    agent.track(chat, "create_short_video", {}, [{"project_id": "short-1", "state": "running"}])
    watch = store.snapshot(chat)["watches"][0]
    assert watch["kind"] == "short" and watch["active"] == 1
    agent.track(chat, "get_project", {"kind": "short"}, [{"project_id": "short-1", "state": "completed"}])
    assert store.snapshot(chat)["watches"][0]["active"] == 0
    agent.track(chat, "get_project", {"kind": "short"}, [{"project_id": "short-1", "state": "paused"}])
    assert store.snapshot(chat)["watches"][0]["active"] == 0
    agent.track(chat, "list_projects", {}, [{"project_id": "unrelated", "state": "running"}])
    assert len(store.snapshot(chat)["watches"]) == 1
    store.db.close()


async def test_reused_model_call_id_does_not_break_recovery(config):
    agent, store, mcp, llm, chat = setup(config, call("studio_status", {}),
        {"role": "assistant", "content": "ok"}, call("generate_image", {"prompt": "cat"}))
    agent.submit(chat, "status")
    await agent.tasks[chat]
    agent.submit(chat, "image")
    task = agent.tasks[chat]
    await pending(agent, store, chat)
    task.cancel()
    await task
    calls = [c["id"] for m in store.messages(chat) for c in m.get("tool_calls", [])]
    results = [m["tool_call_id"] for m in store.messages(chat) if m["role"] == "tool"]
    assert len(calls) == 2 and len(set(calls)) == 2
    assert results == calls
    store.db.close()


async def test_background_monitor_completion_once_without_llm(config):
    agent, store, mcp, llm, chat = setup(config)
    agent.track(chat, "generate_image", {}, [{"job_id": "job-1", "status": "running"}])
    async def completed(name, args):
        mcp.calls.append((name, args))
        return {"content": [{"type": "text", "text": '{"job_id":"job-1","status":"completed"}'}]}
    mcp.call = completed
    await agent.poll_once()
    await agent.poll_once()
    assert mcp.calls == [("get_job", {"job_id": "job-1", "wait_s": 0})]
    assert not llm.requests
    assert store.snapshot(chat)["watches"][0]["active"] == 0
    assert len(store.snapshot(chat)["events"]) == 1
    store.db.close()


async def test_background_monitor_error_stops_and_reports_once(config):
    agent, store, mcp, llm, chat = setup(config)
    agent.track(chat, "generate_image", {}, [{"job_id": "job-1", "status": "running"}])
    mcp.fail = True
    await agent.poll_once()
    await agent.poll_once()
    assert len(mcp.calls) == 1
    assert store.snapshot(chat)["events"][0]["kind"] == "error"
    assert store.snapshot(chat)["watches"][0]["active"] == 0
    store.db.close()


def test_history_budget_follows_context_size():
    from yuzu_agent.agent import history_budget, estimate_tokens, SYSTEM
    fixed = SYSTEM + json.dumps([{"name": "t" * 400}] * 18)
    assert history_budget(0, fixed) == 65000                       # 文脈長が不明・大きい LLM は従来どおり
    small, large = history_budget(16384, fixed), history_budget(32768, fixed)
    assert 3000 <= small < large <= 65000
    assert history_budget(1000, fixed) == 3000                     # 固定部分だけで溢れても最低限は残す
    assert 2000 < estimate_tokens(SYSTEM) < 3600                   # 実測 2676(Gemma 4 のトークナイザ)。2026-12-21: 承認カードと複数生成の 2 行で見積もり 3531


def test_scene_lists_written_as_strings_are_parsed():
    from yuzu_agent.agent import parse_int_list, expects_int_list
    assert parse_int_list("3,4,5") == [3, 4, 5]
    assert parse_int_list("1-8") == list(range(1, 9))
    assert parse_int_list("[2, 3]") == [2, 3]
    assert parse_int_list("3, x") is None and parse_int_list("8-1") is None
    assert expects_int_list({"anyOf": [{"type": "array", "items": {"type": "integer"}}, {"type": "null"}]})
    assert not expects_int_list({"type": "array", "items": {"type": "string"}}) and not expects_int_list(None)


def test_mentions_tool_detects_tool_names_in_prose():
    from yuzu_agent.agent import mentions_tool
    schemas = [{"type": "function", "function": {"name": "retry_scene"}}, {"type": "function", "function": {"name": "get_project"}}]
    assert mentions_tool("`retry_scene` を実行します。", schemas)
    assert mentions_tool("次に retry_scene の direction に英語で書きます", schemas)
    assert not mentions_tool("シーン 4 の構図は窓際の引きがよいと思います。", schemas)
    assert not mentions_tool("my_retry_scene_helper", schemas)        # 別の識別子の一部は数えない
    assert mentions_tool("承知いたしました。「桜の木」の画像を生成します。\n生成を開始します。", schemas)     # 操作の宣言だけで呼ばない
    assert mentions_tool("シーン 4 をやり直します。", schemas)
    assert mentions_tool("まず、ジョブ ffc8c7fa6643 の現在の実行ステータスを確認します。", schemas)
    assert not mentions_tool("完成したらギャラリーで確認してください。", schemas)
    assert mentions_tool("素材を確認しました。これらの確認を行います。", schemas)
    assert mentions_tool("次に動画の生成を進めます。", schemas)
    assert not mentions_tool("確認が済んだら教えてください。", schemas)
    assert mentions_tool("この設定で生成を開始しますか？", schemas)                        # 開始の確認は承認カードが取る(2026-12-21: UD-Q4_K_XL が案を並べて確かめ、止まった)
    assert mentions_tool("これらの設定で、まず音楽と代表画像を生成を開始してもよろしいでしょうか？", schemas)
    assert not mentions_tool("画風はアニメと映画のどちらにしますか？", schemas)              # 足りない情報を聞く問いかけは答えを待つ
    assert not mentions_tool("retry_scene でシーン 4 を直してよろしいでしょうか", schemas)
    assert not mentions_tool("よろしいですか？\n生成を開始します。", schemas)             # ユーザーに聞いている返事は答えを待つ
    assert not mentions_tool("制作の目的を教えてください。これらの情報をもとに、制作の初期案を作成いたします。", schemas)
    assert mentions_tool("承知しました。生成を開始します。完成までお待ちください。", schemas)      # 待たせるだけの文は宣言


async def test_auto_mode_runs_without_approval_and_leaves_a_notice(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    store.set_auto(chat, True)
    agent.submit(chat, "画像")
    await agent.tasks[chat]
    assert [(n, a["prompt"]) for n, a in mcp.calls] == [("generate_image", "cat")]
    assert not store.snapshot(chat)["approvals"]
    assert store.db.execute("SELECT state FROM approvals").fetchone() is None          # 承認カードは作られない
    events = store.snapshot(chat)["events"]
    assert any(e["kind"] == "notice" and e["text"].startswith("おまかせで実行: generate_image") for e in events)
    assert store.auto_runs(chat, 0) == 1
    store.db.close()


async def test_auto_mode_still_asks_for_destructive_calls(config):
    agent, store, mcp, llm, chat = setup(config, call("delete_media", {"media_id": "m1"}))
    mcp.tools["delete_media"] = tool("delete_media", {"media_id": {"type": "string"}}, ["media_id"])
    store.set_auto(chat, True)
    agent.submit(chat, "消して")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)                                              # 削除は必ず承認カード
    assert a["name"] == "delete_media"
    agent.decide(chat, a["id"], False)
    await task
    assert mcp.calls == []
    store.db.close()


async def test_auto_mode_falls_back_to_approval_after_hourly_limit(config):
    from yuzu_agent.agent import AUTO_LIMIT_PER_HOUR
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "cat"}))
    store.set_auto(chat, True)
    for _ in range(AUTO_LIMIT_PER_HOUR):
        store.record_auto_run(chat, "generate_image")
    agent.submit(chat, "画像")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a["name"] == "generate_image"
    assert any(e["kind"] == "notice" and "承認カードで確認" in e["text"] for e in store.snapshot(chat)["events"])
    agent.decide(chat, a["id"], True)
    await task
    assert len(mcp.calls) == 1
    store.db.close()


async def test_api_auto_toggle_and_default_from_config(config):
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            h = {"X-Yuzu-Request": "1"}
            chat = (await c.post("/api/chats", headers=h)).json()["id"]
            assert (await c.get(f"/api/chats/{chat}", headers=h)).json()["auto"] == 0                 # 既定は OFF
            assert (await c.post(f"/api/chats/{chat}/auto", headers=h, json={"enabled": True})).json() == {"auto": True}
            snap = (await c.get(f"/api/chats/{chat}", headers=h)).json()
            assert snap["auto"] == 1 and any(e["kind"] == "notice" and "ON" in e["text"] for e in snap["events"])
            assert (await c.post(f"/api/chats/{chat}/auto", headers=h, json={"enabled": False})).status_code == 200
            assert (await c.get(f"/api/chats/{chat}", headers=h)).json()["auto"] == 0
            assert (await c.post(f"/api/chats/{chat}/auto", json={"enabled": True})).status_code == 403   # 画面の操作だけ(CSRF の印が要る)
    app.state.store.db.close()


async def test_japanese_image_prompt_is_rewritten_before_approval(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "雨に濡れた秋の落ち葉"}))
    agent.submit(chat, "絵を作って")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a["args"]["prompt"].startswith("Wet autumn leaves")                          # 承認カードには英語の prompt
    assert mcp.calls[0][0] == "enhance_prompt" and mcp.calls[0][1]["tab"] == "image"
    agent.decide(chat, a["id"], True)
    await task
    assert [n for n, _ in mcp.calls] == ["enhance_prompt", "generate_image"]
    assert mcp.calls[1][1]["prompt"].startswith("Wet autumn leaves")
    assert any(e["kind"] == "notice" and "英語" in e["text"] for e in store.snapshot(chat)["events"])
    store.db.close()


async def test_english_image_prompt_is_left_alone(config):
    from yuzu_agent.agent import needs_english
    assert needs_english("雨に濡れた秋の落ち葉") and not needs_english("wet autumn leaves, rain") and not needs_english("")
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a cat on a sofa"}))
    agent.submit(chat, "絵")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a["args"]["prompt"] == "a cat on a sofa"
    agent.decide(chat, a["id"], True)
    await task
    assert [n for n, _ in mcp.calls] == ["generate_image"]
    store.db.close()


async def test_narrated_generation_is_forced_into_a_call(config):
    """「生成を開始します。」とだけ返してツールを呼ばない応答は、1 回だけ tool_choice = required で聞き直す。"""
    narrated = {"role": "assistant", "content": "承知いたしました。「桜の木」の画像を生成します。\n\n生成を開始します。"}
    agent, store, mcp, llm, chat = setup(config, narrated, call("generate_image", {"prompt": "a cherry tree in full bloom"}))
    store.set_auto(chat, True)
    agent.submit(chat, "桜の木を描いて")
    await agent.tasks[chat]
    assert [n for n, _ in mcp.calls] == ["generate_image"]
    assert len(llm.requests) >= 2 and llm.requests[1][-1]["role"] == "user" and "実行されません" in llm.requests[1][-1]["content"]
    store.db.close()


async def test_narration_is_nudged_again_after_a_real_call(config):
    """「確認します」→ 言い直し → get_job → 「生成を開始します」(また書くだけ)でも、もう一度言い直して呼ばせる(2026-12-04 の実例)。"""
    check = {"role": "assistant", "content": "まず、ジョブ job-1 の現在の実行ステータスを確認します。"}
    start = {"role": "assistant", "content": "画像ID 3ef6 が確認できました。generate_video で動画を作ります。\n\n生成を開始します。"}
    agent, store, mcp, llm, chat = setup(config, check, call("get_job", {"job_id": "job-1"}), start, call("generate_image", {"prompt": "a town"}))
    store.set_auto(chat, True)
    agent.submit(chat, "この街を人が歩く5秒の動画を作成")
    await agent.tasks[chat]
    assert [n for n, _ in mcp.calls] == ["get_job", "generate_image"]
    assert len(llm.requests) == 4          # 本文 → 言い直し → 本文 → 言い直し(MockLLM は messages を参照で持つので末尾の比較はしない)
    store.db.close()


async def test_static_scripts_are_served_as_javascript(config, monkeypatch):
    """Windows ではレジストリの .js が text/plain のことがあり、module script が読み込まれない。起動時に固定する。"""
    import mimetypes
    from yuzu_agent.server import register_mimetypes
    mimetypes.init()
    monkeypatch.setitem(mimetypes.types_map, ".js", "text/plain")
    monkeypatch.setitem(mimetypes.types_map, ".mjs", "text/plain")
    register_mimetypes()
    assert mimetypes.guess_type("app.js")[0] == "text/javascript" and mimetypes.guess_type("x.mjs")[0] == "text/javascript"
    monkeypatch.setattr(mimetypes, "guess_type", lambda *a, **k: ("text/plain", None))      # mimetypes が後から壊れても画面のファイルは正しい型
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            for path in ("/static/app.js", "/static/chat-heading.mjs"):
                r = await c.get(path)
                assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript"), (path, r.headers.get("content-type"))
            assert (await c.get("/static/style.css")).headers["content-type"].startswith("text/css")
            assert (await c.get("/", headers={"X-Yuzu-Request": "1"})).headers["content-type"].startswith("text/html")
    app.state.store.db.close()


def test_weak_eye_follows_the_studio_model_and_the_setting(config):
    """E4B の画像の判定は参考扱い(weak)。12B・26B A4B・自分の LLM は信じる。[llm] vision_trust で固定できる。"""
    import dataclasses
    agent, store, mcp, llm, chat = setup(config)
    assert not agent.weak_eye()                                         # provider = openai(自分の LLM)
    agent.config = dataclasses.replace(config, provider="studio")
    llm.model_key = "e4b"
    assert agent.weak_eye()
    llm.model_key = "12b"
    assert not agent.weak_eye()
    agent.config = dataclasses.replace(config, provider="studio", vision_trust="low")
    assert agent.weak_eye()
    agent.config = dataclasses.replace(config, provider="studio", vision_trust="high")
    llm.model_key = "e4b"
    assert not agent.weak_eye()
    store.db.close()


def test_weak_verdicts_never_regenerate_automatically(config):
    """小さい LLM の「要修正」では、許可された回数(budgets)でも、おまかせの自動確認の中でも、自動で作り直さない。"""
    import dataclasses
    agent, store, mcp, llm, chat = setup(config)
    agent.config = dataclasses.replace(config, provider="studio"); llm.model_key = "e4b"
    store.execute("INSERT INTO scene_checks(chat,project,kind,idx,evidence,verdict,data) VALUES (?,?,?,?,?,?,?)",
                  (chat, "p1", "mv", 4, 1, "revise", json.dumps({"weak": True})))
    agent.budgets.grant(chat, "p1", "mv", 2, 0)
    assert not agent.budgets.consume(chat, "retry_scene", {"project_id": "p1", "kind": "mv", "index": 4})
    store.execute("UPDATE scene_checks SET data=? WHERE chat=?", (json.dumps({}), chat))
    assert agent.budgets.consume(chat, "retry_scene", {"project_id": "p1", "kind": "mv", "index": 4})     # 信じられる判定なら今までどおり
    store.set_auto(chat, True)
    args = {"project_id": "p1", "kind": "mv", "index": 4, "direction": "wide shot"}
    agent.reviewing.add(chat)
    assert not agent.auto_approved(chat, "retry_scene", args)                                           # 自動確認の中は承認カード
    agent.reviewing.discard(chat)
    assert agent.auto_approved(chat, "retry_scene", args)                                               # ユーザーの依頼なら、おまかせで実行
    store.db.close()


async def test_second_production_while_one_is_running_always_asks(config):
    """同じ会話で MV がまだ進行中なら、create_music_video はおまかせでも承認カードで確かめる(二重発注の歯止め)。"""
    agent, store, mcp, llm, chat = setup(config, call("create_music_video", {"song_id": "s1", "image_id": "i1"}))
    mcp.tools["create_music_video"] = tool("create_music_video", {"song_id": {"type": "string"}, "image_id": {"type": "string"}}, ["song_id", "image_id"])
    store.execute("INSERT INTO watches VALUES (?,?,?,?,?,?)", (chat, "project", "mv-running", "mv", json.dumps({"project_id": "mv-running", "state": "rendering"}), 1))
    store.set_auto(chat, True)
    agent.submit(chat, "create_music_video を呼んで")
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a["name"] == "create_music_video"
    assert any(e["kind"] == "notice" and "mv-running" in e["text"] for e in store.snapshot(chat)["events"])
    agent.decide(chat, a["id"], False)
    await task
    assert mcp.calls == []
    store.execute("UPDATE watches SET active=0 WHERE chat=?", (chat,))
    assert agent.running_project(chat, "create_music_video") is None and agent.running_project(chat, "generate_image") is None
    store.db.close()


async def test_api_review_mode(config):
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            h = {"X-Yuzu-Request": "1"}
            chat = (await c.post("/api/chats", headers=h)).json()["id"]
            assert (await c.get(f"/api/chats/{chat}", headers=h)).json()["review"] == "auto"
            assert (await c.post(f"/api/chats/{chat}/review", headers=h, json={"mode": "off"})).json() == {"review": "off"}
            assert (await c.get(f"/api/chats/{chat}", headers=h)).json()["review"] == "off"
            assert (await c.post(f"/api/chats/{chat}/review", headers=h, json={"mode": "nope"})).status_code == 422


async def test_api_rename_and_delete_chat(config):
    """会話の名前変更と削除。削除は処理中・承認待ち・監視中なら断る。消すのは会話の記録だけ(素材の登録 assets は残す)。"""
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        store = app.state.store
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            h = {"X-Yuzu-Request": "1"}
            chat = (await c.post("/api/chats", headers=h)).json()["id"]
            assert (await c.post(f"/api/chats/{chat}/rename", headers=h, json={"title": "  林檎の  試作 "})).json() == {"title": "林檎の 試作"}
            assert (await c.post(f"/api/chats/{chat}/rename", headers=h, json={"title": ""})).status_code == 422
            store.event(chat, "user", {"text": "hello"}); store.message(chat, {"role": "user", "content": "hello"})
            store.save_production(chat, {"stage": "planning"})
            store.execute("INSERT INTO assets VALUES (?,?,?)", ("a1", "/x.png", "image/png"))
            store.execute("INSERT INTO watches VALUES (?,?,?,?,?,?)", (chat, "job", "j1", "", "{}", 1))
            assert (await c.delete(f"/api/chats/{chat}", headers=h)).status_code == 409        # 生成が進行中
            store.execute("UPDATE watches SET active=0 WHERE chat=?", (chat,))
            store.status(chat, "thinking")
            assert (await c.delete(f"/api/chats/{chat}", headers=h)).status_code == 409        # 処理中
            store.status(chat, "idle")
            assert (await c.delete(f"/api/chats/{chat}", headers=h)).json() == {"deleted": chat}
            assert (await c.get(f"/api/chats/{chat}", headers=h)).status_code == 404
            for table in store.CHAT_TABLES:
                assert store.db.execute(f"SELECT count(*) FROM {table} WHERE chat=?", (chat,)).fetchone()[0] == 0, table
            assert store.db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
            assert (await c.delete(f"/api/chats/{chat}")).status_code == 403                    # 画面の操作だけ


async def test_turn_ends_without_another_llm_call_once_a_generation_is_accepted(config):
    """生成を受け付けたら、LLM をもう一度呼ばずに定型の返事でターンを終える(生成中は LLM が CPU で遅く、入力欄が使えなかった)。"""
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a red apple"}))
    store.set_auto(chat, True)
    agent.submit(chat, "林檎を描いて")
    await agent.tasks[chat]
    assert len(llm.requests) == 1                                                       # 「始めました」の報告に LLM を使わない
    reply = [e for e in store.snapshot(chat)["events"] if e["kind"] == "assistant"][-1]["text"]
    assert reply.startswith("画像の生成を始めました(ID: job-1)。") and "指示: a red apple" in reply and "次の依頼はすぐ入力できます" in reply
    assert store.messages(chat)[-1] == {"role": "assistant", "content": reply}
    assert store.chat(chat)["status"] == "idle"
    store.db.close()


async def test_started_message_follows_the_chat_language_and_review_mode(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a red apple"}))
    store.set_auto(chat, True); store.set_lang(chat, "en"); store.set_review_mode(chat, "on")
    agent.submit(chat, "Draw an apple")
    await agent.tasks[chat]
    reply = [e for e in store.snapshot(chat)["events"] if e["kind"] == "assistant"][-1]["text"]
    assert reply.startswith("Started image generation (ID: job-1).") and "reviewed automatically" in reply
    store.db.close()


async def test_finished_or_non_generating_results_still_go_back_to_the_llm(config):
    from yuzu_agent.agent import started_job
    assert started_job("generate_image", {}, [{"job_id": "j", "status": "completed"}]) is None      # もう終わっていれば LLM が結果を見る
    assert started_job("retry_scene", {"render": False, "index": 2}, [{"project_id": "p", "state": "rendering"}]) is None
    assert started_job("studio_status", {}, [{"job_id": "j", "status": "running"}]) is None
    assert started_job("create_music_video", {}, [{"project_id": "p", "state": "analyzing"}]) == ("create_music_video", {}, "p")
    agent, store, mcp, llm, chat = setup(config, call("studio_status", {}))
    agent.submit(chat, "状態は?")
    await agent.tasks[chat]
    assert len(llm.requests) == 2                                                       # 生成でなければ今までどおり LLM が続ける
    store.db.close()


async def test_dropped_history_is_announced_once(config):
    """文脈に収まらず古いターンを落とし始めたら、一度だけ知らせる(新しい会話を勧める)。"""
    from yuzu_agent.agent import trim_history
    groups = [[{"role": "user", "content": "x" * 1000}, call("studio_status", {}, str(i)), {"role": "tool", "tool_call_id": str(i), "content": "ok"}] for i in range(6)]
    kept, dropped = trim_history([m for g in groups for m in g], budget=2400)
    assert dropped >= 1 and len(kept) // 3 + dropped == 6 and kept[0]["role"] == "user"
    agent, store, mcp, llm, chat = setup(config, {"role": "assistant", "content": "了解"}, {"role": "assistant", "content": "了解"})
    llm.context_tokens = 3000                                          # 固定部分でほぼ埋まる小さい文脈
    for i in range(3):
        store.message(chat, {"role": "user", "content": "古い依頼 " + "あ" * 1500}); store.message(chat, {"role": "assistant", "content": "はい"})
    agent.submit(chat, "次の依頼"); await agent.tasks[chat]
    agent.submit(chat, "その次"); await agent.tasks[chat]
    notices = [e for e in store.snapshot(chat)["events"] if e["kind"] == "notice" and "古いやりとり" in e["text"]]
    assert len(notices) == 1
    store.db.close()


def jobs_per_tool(mcp):
    async def call(name, args):
        mcp.calls.append((name, args))
        return {"content": [{"type": "text", "text": json.dumps({"job_id": f"job-{name}", "status": "running"})}]}
    mcp.call = call
    mcp.tools["generate_music"] = tool("generate_music", {"caption": {"type": "string"}, "wait": {"type": "boolean"}}, ["caption"])


async def test_second_generation_of_one_request_is_started_too(config):
    """「画像と音楽を作って」で 1 つ目だけ呼んだら、1 回だけ LLM に続けさせて 2 つ目も始める(2026-12-21: Q4_0 は 3 回とも片方だけ)。"""
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a joyful Christmas scene"}),
                                         call("generate_music", {"caption": "joyful Christmas pop"}, "call2"))
    jobs_per_tool(mcp)
    store.set_auto(chat, True)
    agent.submit(chat, "クリスマスは楽しい、から画像と音楽を作って")
    await agent.tasks[chat]
    assert [n for n, _ in mcp.calls if n.startswith("generate_")] == ["generate_image", "generate_music"]
    assert len(llm.requests) == 2
    assert "音楽の生成がまだ始まっていません" in json.dumps(llm.requests[1], ensure_ascii=False)
    replies = [e["text"] for e in store.snapshot(chat)["events"] if e["kind"] == "assistant"]
    assert replies[0].startswith("画像の生成を始めました") and replies[1].startswith("曲の生成を始めました")
    assert store.chat(chat)["status"] == "idle"
    store.db.close()


async def test_second_generation_is_asked_only_once(config):
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a joyful Christmas scene"}),
                                         call("generate_image", {"prompt": "another one"}, "call2"))
    jobs_per_tool(mcp)
    store.set_auto(chat, True)
    agent.submit(chat, "クリスマスの画像と音楽を作って")
    await agent.tasks[chat]
    assert len(llm.requests) == 2                                   # 2 回目も音楽を呼ばなかったら、そこで終える
    store.db.close()


async def test_materials_named_in_an_mv_request_are_not_generated(config):
    """「その画像と曲 04f6… で MV」の画像・曲は素材。画像を作った後に音楽を作らせない(MV の続きは完了後の follow-up が進める)。"""
    agent, store, mcp, llm, chat = setup(config, call("generate_image", {"prompt": "a woman with long black hair"}))
    jobs_per_tool(mcp)
    store.set_auto(chat, True)
    agent.submit(chat, "女性の画像を生成して、その画像と曲 04f6d272b3fe で MV を作って")
    await agent.tasks[chat]
    assert len(llm.requests) == 1
    store.db.close()


async def test_asking_to_confirm_the_start_is_nudged_to_call_the_tools(config):
    """本文で「生成を開始してもよろしいでしょうか?」と聞いたら、承認カードが確認すると伝えて呼ばせる(2026-12-21: UD-Q4_K_XL が 3 回とも止まった)。"""
    agent, store, mcp, llm, chat = setup(config, {"role": "assistant", "content": "案です。この設定で画像の生成を開始してもよろしいでしょうか？"},
                                         call("generate_image", {"prompt": "a joyful Christmas scene"}))
    jobs_per_tool(mcp)
    store.set_auto(chat, True)
    agent.submit(chat, "クリスマスの画像を作って")
    await agent.tasks[chat]
    assert [n for n, _ in mcp.calls] == ["generate_image"]
    assert "承認カード" in json.dumps(llm.requests[1], ensure_ascii=False)
    store.db.close()


async def test_image_and_song_for_a_music_video_are_both_started(config):
    """「画像と音楽を作って、それで MV」でも、音楽だけで終えず画像も始める(2026-12-21: 音楽だけ作り、続きで「画像がありません」と止まった)。"""
    agent, store, mcp, llm, chat = setup(config, call("generate_music", {"caption": "joyful Christmas pop"}),
                                         call("generate_image", {"prompt": "a joyful Christmas scene"}, "call2"))
    jobs_per_tool(mcp)
    store.set_auto(chat, True)
    agent.submit(chat, "クリスマスは楽しい、をテーマに画像と音楽を作って、それで16:9のMVを作ってください。")
    await agent.tasks[chat]
    assert [n for n, _ in mcp.calls if n.startswith("generate_")] == ["generate_music", "generate_image"]
    store.db.close()


def test_materials_pointed_at_are_not_generated(config):
    agent, store, mcp, llm, chat = setup(config)
    available = {"generate_image", "generate_music"}
    for text, expected in [("その画像と曲で MV を作って", []), ("この画像で、曲を作って MV にして", ["generate_music"]),
                           ("画像と音楽を作って、それで MV", ["generate_image", "generate_music"])]:
        store.event(chat, "user", {"text": text, "attachments": []})
        memo = store.production(chat); memo["requests"] = [text]; store.save_production(chat, memo)
        assert agent.remaining_generations(chat, set(), available) == expected, text
    store.db.close()


async def test_a_waiting_chat_knows_how_many_are_ahead(config):
    """画面の「LLM が混み合っています」: まだ何も届いていない会話だけが、先にいる依頼を数える。長く考えているだけなら出さない。"""
    agent, store, mcp, llm, first = setup(config)
    llm.kind = "bundled"
    second, third = store.new_chat(), store.new_chat()
    a, b = agent.drafter(first), agent.drafter(second)
    agent.drafts[second]["started"] = agent.drafts[first]["started"] + 1
    assert (agent.queue_ahead(first), agent.queue_ahead(second), agent.queue_ahead(third)) == (0, 1, 0)      # third は LLM に何も頼んでいない
    a("start", ""); a("reasoning", "長く考えている")
    assert (agent.queue_ahead(first), agent.queue_ahead(second)) == (0, 1)
    b("ahead", 1)                                                                  # Studio の曲の企画なども先にいる
    assert agent.queue_ahead(second) == 2
    agent.drafts.pop(first); b("start", "")                                        # 順番が来た
    assert agent.queue_ahead(second) == 0
    llm.kind = "api"
    agent.drafter(third)
    assert agent.queue_ahead(third) == 0                                           # API は並行に答えることがある


async def test_the_draft_api_tells_that_the_llm_is_busy(config):
    mcp, llm = MockMCP(), MockLLM()
    app = create_app(config, mcp, llm)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1:8710", headers={"X-Yuzu-Request": "1"}) as c:
            chat = (await c.post("/api/chats")).json()["id"]
            assert (await c.get(f"/api/chats/{chat}/draft")).json() == {"text": "", "reasoning": 0, "queue": 0, "busy": False}
            on_delta = app.state.agent.drafter(chat)
            on_delta("reset", ""); on_delta("busy", "")
            assert (await c.get(f"/api/chats/{chat}/draft")).json()["busy"] is True
            on_delta("start", ""); on_delta("content", "はい")
            assert (await c.get(f"/api/chats/{chat}/draft")).json() == {"text": "はい", "reasoning": 0, "queue": 0, "busy": False}
