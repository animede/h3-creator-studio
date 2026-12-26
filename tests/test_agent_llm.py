# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""制作エージェントが使う LLM の選択(studio/agent_llm.py): 選択肢・選ぶ・resolve の規則・設定ファイルの書き出し・3 つの API の口。"""
import asyncio
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import agent_llm, components, main
from studio import llm as llmmod
from studio.config import Settings

LOCAL_APIS = """
[agent.llms.qwen]
label = "Qwen3-VL 32B"
base_url = "http://127.0.0.1:8080/v1/"
model = "qwen3-vl-32b"
api_key_file = "{key}"
context_tokens = 65536
"""


class FakeLlm:
    """Llm の代わり: panel() / stop() / ensure_running() だけ。"""

    def __init__(self, in_use=0, state="ready-gpu", external=False, can_stop=True):
        self.p = {"in_use": in_use, "state": state, "external": external, "can_stop": can_stop}
        self.stopped = 0
        self.ensured = 0
        self.in_use = in_use

    def panel(self):
        return dict(self.p)

    async def stop(self):
        self.stopped += 1
        return True

    async def ensure_running(self, projector=False):
        self.ensured += 1
        return "http://127.0.0.1:8701"


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        agent_llm._warned.clear()
        self.addCleanup(agent_llm._warned.clear)

    def weights(self, *keys):
        d = self.root / "components" / "llm"
        d.mkdir(parents=True, exist_ok=True)
        for k in keys:
            (d / llmmod.MODELS[k]["file"]).write_bytes(b"x")

    def settings(self, data=None) -> Settings:
        return Settings(data or {}, self.root)

    def local(self) -> dict:
        p = self.root / "studio.local.toml"
        return tomllib.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    def by_id(self, ch) -> dict:
        return {c["id"]: c for c in ch["choices"]}


class ChoicesTest(Base):
    def test_bundled_models_follow_the_weights_on_this_pc(self):
        self.weights("e4b", "12b")
        with mock.patch.object(llmmod, "host_ram_gib", return_value=64):
            ch = agent_llm.choices(self.settings({"llm": {"model": "12b"}}), FakeLlm())
        self.assertEqual(ch["selected"], "studio:12b")
        c = self.by_id(ch)
        self.assertEqual([c[k]["available"] for k in ("studio:e4b", "studio:12b", "studio:26b-a4b")], [True, True, False])
        self.assertIn("setup --llm-model 26b-a4b", c["studio:26b-a4b"]["note"])
        self.assertEqual((c["studio:12b"]["kind"], c["studio:12b"]["label"]), ("bundled", "Gemma 4 12B"))

    def test_26b_needs_enough_ram(self):
        self.weights("26b-a4b")
        with mock.patch.object(llmmod, "host_ram_gib", return_value=16):
            c = self.by_id(agent_llm.choices(self.settings(), FakeLlm()))
        self.assertFalse(c["studio:26b-a4b"]["available"])
        self.assertIn("RAM 32GB 以上", c["studio:26b-a4b"]["note"])
        with mock.patch.object(llmmod, "host_ram_gib", return_value=64):
            self.assertTrue(self.by_id(agent_llm.choices(self.settings(), FakeLlm()))["studio:26b-a4b"]["available"])

    def test_gguf_override_leaves_only_the_current_model(self):
        self.weights("e4b", "12b")
        f = self.root / "my.gguf"
        f.write_bytes(b"x")
        with mock.patch.object(llmmod, "host_ram_gib", return_value=64):
            c = self.by_id(agent_llm.choices(self.settings({"llm": {"model": "12b", "gguf": str(f)}}), FakeLlm()))
        self.assertEqual([c[k]["available"] for k in ("studio:e4b", "studio:12b")], [False, True])

    def test_an_external_llama_server_cannot_be_switched(self):
        self.weights("e4b", "12b")
        with mock.patch.object(llmmod, "host_ram_gib", return_value=64):
            c = self.by_id(agent_llm.choices(self.settings({"llm": {"model": "e4b"}}), FakeLlm(external=True)))
        self.assertTrue(c["studio:e4b"]["available"])
        self.assertFalse(c["studio:12b"]["available"])
        self.assertIn("外部の llama-server", c["studio:12b"]["note"])

    def test_registered_apis_are_listed_and_bad_ones_are_dropped(self):
        cfg = self.settings({"agent": {"llm": "qwen", "llms": {
            "qwen": {"label": "Qwen3-VL", "base_url": "http://127.0.0.1:8080/v1", "model": "q"},
            "no_model": {"base_url": "http://x/v1"}, "studio": {"base_url": "http://x/v1", "model": "m"},
            "bad name": {"base_url": "http://x/v1", "model": "m"}, "notatable": "x"}}})
        with self.assertLogs("studio.agent_llm", "WARNING") as logs, mock.patch.object(llmmod, "host_ram_gib", return_value=64):
            ch = agent_llm.choices(cfg, FakeLlm())
        api = [c for c in ch["choices"] if c["kind"] == "api"]
        self.assertEqual([(c["id"], c["label"], c["available"], c["note"]) for c in api], [("api:qwen", "Qwen3-VL", True, "127.0.0.1:8080 · 鍵なし")])
        self.assertEqual(ch["selected"], "api:qwen")
        self.assertEqual(len(logs.records), 4)                              # 4 つの不正な登録それぞれに警告

    def test_key_state_is_shown_and_a_missing_key_makes_the_api_unavailable(self):
        """鍵は登録ごとに、環境変数(api_key_env)かファイル(api_key_file)。無いときは選べない(理由を注記に)。中身は出さない。"""
        key = self.root / "k.txt"
        key.write_text("sk-secret-123", encoding="utf-8")
        cfg = self.settings({"agent": {"llms": {
            "env_ok": {"base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_env": "YCS_TEST_KEY_OK"},
            "env_missing": {"base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_env": "YCS_TEST_KEY_MISSING"},
            "file_ok": {"base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_file": str(key)},
            "file_missing": {"base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_file": str(self.root / "nope.txt")},
            "bad_env": {"base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_env": "1-BAD"}}}})
        env = {"YCS_TEST_KEY_OK": "sk-env-456"}
        with mock.patch.dict(agent_llm.os.environ, env), mock.patch.object(llmmod, "host_ram_gib", return_value=64), \
                self.assertLogs("studio.agent_llm", "WARNING"):
            agent_llm.os.environ.pop("YCS_TEST_KEY_MISSING", None)
            agent_llm.os.environ.pop("YUZU_AGENT_API_KEY", None)
            got = {c["id"]: (c["available"], c["note"]) for c in agent_llm.choices(cfg, FakeLlm())["choices"] if c["kind"] == "api"}
            with self.assertRaises(ValueError):                                         # 鍵が無い API は選べない
                run(agent_llm.select(cfg, FakeLlm(), "api:env_missing"))
            cfg.agent["llm"] = "env_ok"
            out = run(agent_llm.resolve(cfg, FakeLlm()))
        self.assertEqual(got["api:env_ok"], (True, "127.0.0.1:8080 · 鍵: 環境変数 YCS_TEST_KEY_OK"))
        self.assertEqual(got["api:env_missing"], (False, "127.0.0.1:8080 · 鍵の環境変数 YCS_TEST_KEY_MISSING がありません"))
        self.assertEqual(got["api:file_ok"], (True, "127.0.0.1:8080 · 鍵: ファイル"))
        self.assertFalse(got["api:file_missing"][0])
        self.assertEqual(got["api:bad_env"], (True, "127.0.0.1:8080 · 鍵なし"))      # 名前として使えない値は警告して無視
        self.assertNotIn("sk-", repr(got))                                              # 鍵の中身は出さない
        self.assertEqual((out["api_key_env"], out["api_key_file"]), ("YCS_TEST_KEY_OK", ""))
        self.assertNotIn("sk-env-456", repr(out))

    def test_old_openai_provider_becomes_custom(self):
        cfg = self.settings({"agent": {"provider": "openai", "base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_file": "~/k"}})
        self.assertEqual(agent_llm.selected_id(cfg), "api:custom")
        self.assertEqual(agent_llm.registered(cfg)["custom"]["label"], "m")
        # 同名の登録があればそちらが勝つ。[agent] llm = "studio" なら同梱
        cfg2 = self.settings({"agent": {"provider": "openai", "base_url": "http://a/v1", "model": "m", "llm": "studio",
                                        "llms": {"custom": {"base_url": "http://b/v1", "model": "n"}}}})
        self.assertEqual(agent_llm.selected_id(cfg2), "studio:e4b")
        self.assertEqual(agent_llm.registered(cfg2)["custom"]["base_url"], "http://b/v1")
        # provider = openai でも base_url / model が空なら登録しない(警告して同梱)
        with self.assertLogs("studio.agent_llm", "WARNING"):
            self.assertEqual(agent_llm.selected_id(self.settings({"agent": {"provider": "openai"}})), "studio:e4b")

    def test_unknown_selected_name_falls_back_to_bundled(self):
        with self.assertLogs("studio.agent_llm", "WARNING"):
            self.assertEqual(agent_llm.selected_id(self.settings({"agent": {"llm": "gone"}})), "studio:e4b")

    def test_llms_table_survives_the_settings_merge(self):
        from studio.config import load_settings
        (self.root / "studio.local.toml").write_text(LOCAL_APIS.replace("{key}", "k.txt"), encoding="utf-8")
        cfg = load_settings(self.root)
        self.assertEqual(cfg.agent["llms"]["qwen"]["model"], "qwen3-vl-32b")
        self.assertEqual((cfg.agent["llm"], cfg.agent["provider"]), ("", "studio"))


class SelectTest(Base):
    def setUp(self):
        super().setUp()
        self.weights("e4b", "12b")
        p = mock.patch.object(llmmod, "host_ram_gib", return_value=64)
        p.start()
        self.addCleanup(p.stop)

    def test_switching_the_bundled_model_writes_both_and_stops_the_server(self):
        cfg, llm = self.settings({"llm": {"model": "e4b"}}), FakeLlm()
        ch = run(agent_llm.select(cfg, llm, "studio:12b"))
        self.assertEqual(ch["selected"], "studio:12b")
        self.assertEqual((cfg.llm["model"], cfg.agent["llm"]), ("12b", "studio"))
        self.assertEqual((self.local()["llm"]["model"], self.local()["agent"]["llm"]), ("12b", "studio"))
        self.assertEqual(llm.stopped, 1)                                     # 次の ensure で新しいモデルで起動する

    def test_same_model_does_not_stop_or_touch_the_model_setting(self):
        cfg, llm = self.settings({"agent": {"llm": "qwen", "llms": {"qwen": {"base_url": "http://x/v1", "model": "q"}}}}), FakeLlm(in_use=1)
        run(agent_llm.select(cfg, llm, "studio:e4b"))                        # API → 同梱の同じモデル: 使用中でも替えられる(モデルは同じ)
        self.assertEqual((llm.stopped, cfg.agent["llm"]), (0, "studio"))
        self.assertNotIn("llm", self.local())

    def test_busy_bundled_llm_refuses_a_model_change(self):
        for llm in (FakeLlm(in_use=1), FakeLlm(state="starting")):
            cfg = self.settings({"llm": {"model": "e4b"}})
            with self.assertRaises(agent_llm.Busy) as cm:
                run(agent_llm.select(cfg, llm, "studio:12b"))
            self.assertIn("使用中", cm.exception.message)
            self.assertEqual((cfg.llm["model"], llm.stopped), ("e4b", 0))
        self.assertEqual(self.local(), {})

    def test_api_selection_does_not_touch_the_bundled_llm(self):
        cfg, llm = self.settings({"agent": {"llms": {"qwen": {"base_url": "http://x/v1", "model": "q"}}}}), FakeLlm(in_use=2)
        ch = run(agent_llm.select(cfg, llm, "api:qwen"))
        self.assertEqual((ch["selected"], cfg.agent["llm"], llm.stopped), ("api:qwen", "qwen", 0))
        self.assertEqual(self.local(), {"agent": {"llm": "qwen"}})

    def test_unknown_or_unavailable_ids_are_value_errors(self):
        cfg = self.settings()
        for bad in ("studio:nope", "api:ghost", "", "studio:26b-a4b"):
            with self.assertRaises(ValueError, msg=bad):
                run(agent_llm.select(cfg, FakeLlm(), bad))
        self.assertEqual(self.local(), {})

    def test_unwritable_settings_is_a_value_error(self):
        (self.root / "studio.local.toml").write_text("[agent]\nllm = 'x'\n", encoding="utf-8")
        with mock.patch.object(agent_llm.config_mod, "write_local_value", return_value=False):
            with self.assertRaises(ValueError):
                run(agent_llm.select(self.settings({"llm": {"model": "e4b"}}), FakeLlm(), "studio:12b"))


class BundledFromStudioTest(Base):
    """スタジオの画面(エンジンの欄)から同梱のモデルだけを替える。[agent] llm には触らない。"""

    def setUp(self):
        super().setUp()
        self.weights("e4b", "12b")
        p = mock.patch.object(llmmod, "host_ram_gib", return_value=64)
        p.start()
        self.addCleanup(p.stop)

    def test_lists_only_bundled_models_and_names_the_agent_api(self):
        cfg = self.settings({"llm": {"model": "12b"}, "agent": {"llm": "qwen", "llms": {"qwen": {"label": "Qwen", "base_url": "http://x/v1", "model": "q"}}}})
        d = agent_llm.bundled_choices(cfg, FakeLlm())
        self.assertEqual((d["selected"], d["agent"]), ("12b", "Qwen"))
        self.assertEqual([c["key"] for c in d["choices"]], ["e4b", "12b", "26b-a4b"])
        self.assertEqual([c["available"] for c in d["choices"]], [True, True, False])
        self.assertEqual(agent_llm.bundled_choices(self.settings(), FakeLlm())["agent"], "")

    def test_switch_keeps_the_agent_api_and_stops_the_server(self):
        cfg, llm = self.settings({"agent": {"llm": "qwen", "llms": {"qwen": {"base_url": "http://x/v1", "model": "q"}}}}), FakeLlm()
        d = run(agent_llm.select_bundled(cfg, llm, "12b"))
        self.assertEqual((d["selected"], cfg.llm["model"], cfg.agent["llm"], llm.stopped), ("12b", "12b", "qwen", 1))
        self.assertEqual(self.local(), {"llm": {"model": "12b"}})          # [agent] llm は書かない

    def test_same_busy_unknown_and_unavailable(self):
        cfg, llm = self.settings(), FakeLlm(in_use=1)
        run(agent_llm.select_bundled(cfg, llm, "e4b"))                       # 同じモデル: 使用中でも何もしない
        self.assertEqual((llm.stopped, self.local()), (0, {}))
        with self.assertRaises(agent_llm.Busy):
            run(agent_llm.select_bundled(cfg, llm, "12b"))
        for bad in ("nope", "26b-a4b", "studio:12b"):
            with self.assertRaises(ValueError, msg=bad):
                run(agent_llm.select_bundled(cfg, FakeLlm(), bad))
        self.assertEqual(self.local(), {})

    def test_external_llama_server_cannot_be_switched(self):
        with self.assertRaises(ValueError):
            run(agent_llm.select_bundled(self.settings(), FakeLlm(external=True), "12b"))


class ResolveTest(Base):
    def api(self, **kw):
        return self.settings({"agent": {"llm": "q", "llms": {"q": {"base_url": "http://127.0.0.1:8080/v1/", "model": "qm", "label": "Q", "api_key_file": "/k", **kw}}},
                              "llm": {"model": "e4b"}})

    def test_bundled_asks_the_server_and_never_returns_a_key(self):
        cfg, llm = self.settings({"llm": {"model": "26b-a4b"}}), FakeLlm(in_use=2)
        with mock.patch.object(agent_llm.httpx, "AsyncClient") as ac:
            ac.return_value.__aenter__.return_value.get = mock.AsyncMock(return_value=mock.Mock(
                status_code=200, json=lambda: {"data": [{"id": "gemma"}]}))
            out = run(agent_llm.resolve(cfg, llm))
        self.assertEqual(llm.ensured, 1)
        self.assertEqual(out, {"kind": "bundled", "base_url": "http://127.0.0.1:8701/v1", "model": "gemma", "context_tokens": llmmod.N_CTX,
                               "key": "26b-a4b", "label": "Gemma 4 26B A4B", "api_key_env": "", "api_key_file": "", "tools": "full", "thinking": "on", "vision_trust": "high",
                               "in_use": 2})      # 先に使っている数(エージェントの「混み合っています」)

    def test_api_does_not_touch_llama_server(self):
        llm = FakeLlm()
        out = run(agent_llm.resolve(self.api(context_tokens=32768), llm))
        self.assertEqual(llm.ensured, 0)
        self.assertEqual(out, {"kind": "api", "base_url": "http://127.0.0.1:8080/v1", "model": "qm", "label": "Q", "context_tokens": 32768, "key": "",
                               "api_key_env": "", "api_key_file": "/k", "tools": "full", "thinking": "auto", "vision_trust": "high"})

    def test_tools_rule(self):
        for model, want in (("e4b", "core"), ("12b", "core"), ("26b-a4b", "full")):
            self.assertEqual(agent_llm.tools_mode(self.settings({"llm": {"model": model}})), want, model)
        self.assertEqual(agent_llm.tools_mode(self.settings({"llm": {"model": "e4b"}, "agent": {"tools": "full"}})), "full")
        self.assertEqual(agent_llm.tools_mode(self.settings({"llm": {"model": "26b-a4b"}, "agent": {"tools": "core"}})), "core")
        self.assertEqual(agent_llm.tools_mode(self.api()), "full")                         # API: 登録が auto なら全部
        self.assertEqual(agent_llm.tools_mode(self.api(tools="core")), "core")
        cfg = self.api(tools="core")
        cfg.agent["tools"] = "full"
        self.assertEqual(agent_llm.tools_mode(cfg), "full")                               # [agent] tools の固定が勝つ

    def test_thinking_rule(self):
        self.assertEqual(agent_llm.thinking_mode(self.settings()), "on")
        self.assertEqual(agent_llm.thinking_mode(self.settings({"agent": {"thinking": "off"}})), "off")
        self.assertEqual(agent_llm.thinking_mode(self.api()), "auto")
        self.assertEqual(agent_llm.thinking_mode(self.api(thinking="on")), "on")
        self.assertEqual(agent_llm.thinking_mode(self.api(thinking="bogus")), "auto")
        cfg = self.api(thinking="on")
        cfg.agent["thinking"] = "off"
        self.assertEqual(agent_llm.thinking_mode(cfg), "off")

    def test_vision_trust_rule(self):
        for model, want in (("e4b", "low"), ("12b", "high"), ("26b-a4b", "high")):
            self.assertEqual(agent_llm.vision_trust(self.settings({"llm": {"model": model}})), want, model)
        self.assertEqual(agent_llm.vision_trust(self.settings({"agent": {"vision_trust": "high"}})), "high")
        self.assertEqual(agent_llm.vision_trust(self.api()), "high")
        self.assertEqual(agent_llm.vision_trust(self.api(vision_trust="low")), "low")


class ConfigTextTest(Base):
    def test_agent_config_always_says_studio_and_has_no_endpoint(self):
        cfg = self.settings({"agent": {"provider": "openai", "base_url": "http://127.0.0.1:8080/v1", "model": "m", "api_key_file": "~/k"}})
        text = components.agent_config_text(cfg)
        conf = tomllib.loads(text)
        self.assertEqual((conf["llm"]["provider"], conf["llm"]["tools"]), ("studio", "full"))     # custom(API)なので全部
        for k in ("base_url", "model", "api_key_file"):
            self.assertNotIn(k, conf["llm"])
        self.assertNotIn(":8080", text)
        self.assertEqual(components.agent_tools_mode(self.settings({"llm": {"model": "e4b"}})), "core")


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.weights("e4b", "12b")
        self.keyfile = self.root / "qwen.key"
        self.keyfile.write_text("sk-test\n", encoding="utf-8")
        (self.root / "studio.local.toml").write_text(LOCAL_APIS.replace("{key}", self.keyfile.as_posix()), encoding="utf-8")
        from studio.config import load_settings
        self.cfg = load_settings(self.root)
        self.llm = FakeLlm()
        for p in (mock.patch.object(main, "settings", self.cfg), mock.patch.object(llmmod, "host_ram_gib", return_value=64)):
            p.start()
            self.addCleanup(p.stop)
        self.saved = getattr(main.app.state, "llm", None)
        self.addCleanup(lambda: setattr(main.app.state, "llm", self.saved))
        main.app.state.llm = self.llm
        self.client = TestClient(main.app)

    def test_list_select_and_ensure(self):
        r = self.client.get("/api/agent/llms")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["selected"], "studio:e4b")
        self.assertIn("api:qwen", self.by_id(r.json()))
        r = self.client.put("/api/agent/llm", json={"id": "api:qwen"})
        self.assertEqual((r.status_code, r.json()["selected"]), (200, "api:qwen"))
        r = self.client.post("/api/agent/llm/ensure")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["kind"], r.json()["base_url"], r.json()["model"], r.json()["api_key_file"]), ("api", "http://127.0.0.1:8080/v1", "qwen3-vl-32b", self.keyfile.as_posix()))
        self.assertEqual(self.llm.ensured, 0)
        r = self.client.put("/api/agent/llm", json={"id": "studio:12b"})
        self.assertEqual((r.status_code, self.llm.stopped), (200, 1))

    def test_errors_are_400_409_503(self):
        self.assertEqual(self.client.put("/api/agent/llm", json={"id": "studio:26b-a4b"}).status_code, 400)
        self.assertEqual(self.client.put("/api/agent/llm", json={"id": "nope"}).status_code, 400)
        self.llm.p["in_use"] = 1
        r = self.client.put("/api/agent/llm", json={"id": "studio:12b"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("使用中", r.json()["detail"])
        self.llm.p["in_use"] = 0

        async def boom(projector=False):
            raise llmmod.LlmError("起動できません")
        self.llm.ensure_running = boom
        r = self.client.post("/api/agent/llm/ensure")
        self.assertEqual((r.status_code, r.json()["detail"]), (503, "起動できません"))

    def test_studio_model_endpoints(self):
        r = self.client.get("/api/llm/models")
        self.assertEqual((r.status_code, r.json()["selected"], r.json()["agent"]), (200, "e4b", ""))
        self.assertEqual(self.client.put("/api/llm/model", json={"key": "26b-a4b"}).status_code, 400)
        self.llm.p["in_use"] = 1
        self.assertEqual(self.client.put("/api/llm/model", json={"key": "12b"}).status_code, 409)
        self.llm.p["in_use"] = 0
        r = self.client.put("/api/llm/model", json={"key": "12b"})
        self.assertEqual((r.status_code, r.json()["selected"], self.llm.stopped), (200, "12b", 1))
        self.assertEqual(self.client.get("/api/agent/llms").json()["selected"], "studio:12b")

    def test_old_ensure_is_kept(self):
        with mock.patch.object(agent_llm.httpx, "AsyncClient") as ac:          # 実際の 8701(使っている llama-server)には聞かない
            ac.return_value.__aenter__.return_value.get = mock.AsyncMock(side_effect=agent_llm.httpx.ConnectError("x"))
            r = self.client.post("/api/llm/ensure")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.json()), {"base_url", "model", "context_tokens", "key", "label"})


if __name__ == "__main__":
    unittest.main()
