# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import contextlib
import io
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs

import httpx
from PIL import Image

from studio import fluxprompt
from studio.config import Settings
from studio.enhance import EnhanceError, enhance_prompt
from studio.i18n import tr
from studio.jobs import Ctx
from studio.ledger import Ledger
from studio.llm import LlmError
from studio.scheduler import SwitchError


FULL_CFG = Settings({"edition": {"lite": False}}, Path("."))       # この PC の studio.local.toml に左右されないよう、版を決めて渡す


class FakeLlm:
    def __init__(self, error=None):
        self.error, self.events = error, []
        self.cfg = FULL_CFG

    @contextlib.asynccontextmanager
    async def session(self):
        self.events.append("session+")
        yield
        self.events.append("session-")

    async def ensure_running(self):
        self.events.append("llm")
        if self.error:
            raise self.error

    async def release_before_gpu(self):
        self.events.append("release")
        return False


class FakeSched:
    def __init__(self, llm, error=None):
        self.llm, self.error = llm, error
        self.comps = {"h3": types.SimpleNamespace(spec=types.SimpleNamespace(base_url="http://h3.test", label="MiniMax-H3")),
                      "h3image": types.SimpleNamespace(spec=types.SimpleNamespace(base_url="http://h3image.test", label="MiniMax-H3-Image"))}

    async def ensure(self, name, op=None):
        self.llm.events.append(f"ensure {name}")
        if self.error:
            raise self.error


class PlanSched(FakeSched):
    """載せる見通し(plan)を持つ scheduler。action が wait なら、blockers が生成中で載せられない。"""

    def __init__(self, llm, action="ready", blockers=()):
        super().__init__(llm)
        self.action, self.blockers = action, list(blockers)

    def plan(self, name):
        return types.SimpleNamespace(action=self.action, blockers=self.blockers)


class MarkingSched(PlanSched):
    """mark_busy / mark_idle を持つ scheduler: 強化の間だけ、エンジンに仕事中の印が付く。"""

    def __init__(self, llm, error=None):
        super().__init__(llm)
        self.error, self.marks = error, []

    def mark_busy(self, name):
        self.marks.append(("busy", name))

    def mark_idle(self, name):
        self.marks.append(("idle", name))


class EnhanceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ledger = Ledger(Path(tmp.name))
        self.addCleanup(self.ledger.close)
        self.requests = []

    def runner(self, handler, llm=None, sched_error=None, busy=False, sched=None):
        llm = llm or FakeLlm()

        def record(req: httpx.Request) -> httpx.Response:
            self.requests.append(req)
            return handler(req)
        ctx = Ctx(sched(llm) if sched else FakeSched(llm, sched_error), self.ledger, Path("."), transport=httpx.MockTransport(record), llm=llm)
        return types.SimpleNamespace(ctx=ctx, gpu_busy=lambda: busy), llm

    async def test_video_calls_h3_enhance_after_ensure_then_llm(self):
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "強化された動画プロンプト", "mode": "h3-official"}))
        out = await enhance_prompt(runner, "video", " 猫が走る ", seconds=8, task="ref2va")
        self.assertEqual(out, {"text": "強化された動画プロンプト"})
        # LLM の VRAM を返してからエンジンを載せ、その後で LLM を起こす(LLM は載った後の空きに合わせて GPU に載る)
        self.assertEqual(llm.events, ["release", "session+", "ensure h3", "llm", "session-"])
        req = self.requests[0]
        self.assertEqual((req.method, req.url.path), ("POST", "/api/prompt/enhance"))
        form = parse_qs(req.content.decode())
        self.assertEqual({k: v[0] for k, v in form.items()},
                         {"text": "猫が走る", "mode": "h3-official", "task": "ref2va", "lang": "en", "seconds": "8"})

    async def test_video_fetches_the_official_skill_reference_first(self):
        """エンジンの h3-official モードが読む公式スキルの参照(skills_cache)が無い PC では、強化を頼む前に取る。取れなければ、手で取る案内で断る。"""
        from studio import h3skill
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = Path(tmp.name)
        (engine / "scripts").mkdir()
        (engine / "scripts" / "fetch_h3_skill.py").write_text("# stub")
        order = []

        def fake_run(argv, cwd=None, **kw):
            order.append("fetch")
            h3skill.cache_dir(engine).mkdir(parents=True)
            for n in h3skill.FILES:
                (h3skill.cache_dir(engine) / n).write_text("x")
            import subprocess
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        def handler(r):
            order.append("post")
            return httpx.Response(200, json={"result": "ok", "mode": "h3-official"})
        runner, _ = self.runner(handler)
        runner.ctx.sched.comps["h3"].spec.dir = engine
        with mock.patch.object(h3skill.subprocess, "run", fake_run):
            out = await enhance_prompt(runner, "video", "猫が走る")
        self.assertEqual((out["text"], order), ("ok", ["fetch", "post"]))
        with mock.patch.object(h3skill.subprocess, "run", fake_run):          # そろっていれば取らない
            await enhance_prompt(runner, "video", "猫が走る")
        self.assertEqual(order, ["fetch", "post", "post"])
        # 取れない(ネットワークが無い): 強化は頼まず、手で取るコマンドを添えて断る
        for n in h3skill.FILES:
            (h3skill.cache_dir(engine) / n).unlink()
        import subprocess
        runner, _ = self.runner(handler)
        runner.ctx.sched.comps["h3"].spec.dir = engine
        with mock.patch.object(h3skill.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout="", stderr="[FAIL] URLError")):
            with self.assertRaises(EnhanceError) as cm:
                await enhance_prompt(runner, "video", "猫が走る")
        self.assertEqual(cm.exception.status, 503)
        self.assertIn("fetch_h3_skill.py", cm.exception.message)
        self.assertEqual(order, ["fetch", "post", "post"])

    async def test_image_t2i(self):
        runner, _ = self.runner(lambda r: httpx.Response(200, json={"prompt": "A cat.", "aspect_ratio": "16:9", "suggested_width": 1344, "suggested_height": 768}))
        out = await enhance_prompt(runner, "image", "猫")
        self.assertEqual(out["text"], "A cat.")
        self.assertEqual((out["suggested_width"], out["suggested_height"]), (1344, 768))
        self.assertEqual(json.loads(self.requests[0].content), {"prompt": "猫", "mode": "t2i", "conditions": []})

    async def test_image_edit_uploads_and_deletes_references(self):
        p = Path(self.ledger.root) / "uploads" / "r.png"
        p.parent.mkdir()
        buf = io.BytesIO()
        Image.new("RGB", (8, 8)).save(buf, "PNG")
        p.write_bytes(buf.getvalue())
        rec = self.ledger.add_output("image", p, "upload")

        def handler(req):
            if req.url.path == "/api/assets" and req.method == "POST":
                return httpx.Response(201, json={"id": "a" * 32})
            if req.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={"prompt": "Make it red."})
        runner, _ = self.runner(handler)
        out = await enhance_prompt(runner, "image", "赤くして", references=[rec["id"]])
        self.assertEqual(out["text"], "Make it red.")
        self.assertEqual(json.loads(self.requests[1].content), {"prompt": "赤くして", "mode": "edit", "conditions": [{"asset_id": "a" * 32}]})
        self.assertEqual([(r.method, r.url.path) for r in self.requests][-1], ("DELETE", "/api/assets/" + "a" * 32))
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "image", "x", references=["nope"])
        self.assertEqual(cm.exception.status, 400)

    async def test_gpu_work_does_not_refuse(self):
        """生成中でも強化できる(管理役の LLM は CPU 専用で動く)。「GPU で生成中」と断らない。"""
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"prompt": "A cat."}), busy=True)
        out = await enhance_prompt(runner, "image", "猫")
        self.assertEqual(out["text"], "A cat.")
        self.assertEqual(llm.events, ["release", "session+", "ensure h3image", "llm", "session-"])

    async def test_refuses_only_when_loading_would_evict_a_busy_component(self):
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "x"}),
                                  sched=lambda l: PlanSched(l, "wait", ["h3image"]))
        with self.assertRaises(EnhanceError) as cm:       # 載っていなくて、載せるには生成中の H3-Image を降ろす必要がある
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("MiniMax-H3-Image", cm.exception.message)
        self.assertIn("生成中", cm.exception.message)
        self.assertEqual((llm.events, self.requests), ([], []))       # LLM もエンジンも起こさない
        for action in ("ready", "fit", "evict"):                      # 載っている・待たずに載せられるなら、いつもどおり
            runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "強化"}), sched=lambda l, a=action: PlanSched(l, a))
            self.assertEqual((await enhance_prompt(runner, "video", "猫"))["text"], "強化")
            # 載せるとき(fit / evict)だけ、先に LLM の VRAM を返す。載っていれば(ready)VRAM は要らない
            self.assertEqual(llm.events[:3], ["session+", "ensure h3", "llm"] if action == "ready" else ["release", "session+", "ensure h3"], action)

    async def test_refuses_while_an_upscale_holds_the_gpu(self):
        def held(llm):
            sched = PlanSched(llm, "wait")
            sched.gpu_holds = {"up1": "AI 拡大(SeedVR2)が GPU を使っています"}
            sched.plan = lambda name: types.SimpleNamespace(action="wait", blockers=[], reason="AI 拡大(SeedVR2)が GPU を使っています")
            return sched
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "x"}), sched=held)
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual((cm.exception.status, cm.exception.message),
                         (409, "MiniMax-H3 を GPU に載せられません(AI 拡大(SeedVR2)が GPU を使っています)。終わってからもう一度押してください"))
        self.assertEqual(tr(cm.exception.message, "en"),
                         "Cannot load MiniMax-H3 onto the GPU (AI upscaling (SeedVR2) is using the GPU). Press again when it is done")
        self.assertEqual((llm.events, self.requests), ([], []))
        # LLM の VRAM を返して待つ間に拡大が GPU を押さえた: 載せずに断る
        made = []

        def held_later(llm):
            sched = MarkingSched(llm)
            sched.action = "fit"
            made.append(sched)

            async def release():
                llm.events.append("release")
                sched.gpu_holds = {"up2": "AI 拡大(Real-ESRGAN)が GPU を使っています"}
            llm.release_before_gpu = release
            return sched
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "x"}), sched=held_later)
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual(cm.exception.message, "MiniMax-H3 を GPU に載せられません(AI 拡大(Real-ESRGAN)が GPU を使っています)。終わってからもう一度押してください")
        self.assertEqual((llm.events, made[0].marks, self.requests), (["release"], [], []))

    async def test_component_is_marked_busy_only_while_enhancing(self):
        """強化の最中に別の生成が、そのエンジンを GPU から降ろさないよう、仕事中の印を付ける(成功でも失敗でも外す)。"""
        made = []

        def factory(llm, error=None):
            made.append(MarkingSched(llm, error))
            return made[-1]
        runner, llm = self.runner(lambda r: httpx.Response(200, json={"result": "強化"}), sched=factory)
        await enhance_prompt(runner, "video", "猫")
        self.assertEqual(made[0].marks, [("busy", "h3"), ("idle", "h3")])
        self.assertEqual(llm.events[0:2], ["session+", "ensure h3"])
        runner, _ = self.runner(lambda r: httpx.Response(502, json={"detail": "LLM に接続できません"}), sched=factory)
        with self.assertRaises(EnhanceError):
            await enhance_prompt(runner, "image", "猫")
        self.assertEqual(made[1].marks, [("busy", "h3image"), ("idle", "h3image")])
        runner, _ = self.runner(lambda r: httpx.Response(200, json={}), llm=FakeLlm(LlmError("起動できません")), sched=factory)
        with self.assertRaises(EnhanceError):
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual(made[2].marks, [("busy", "h3"), ("idle", "h3")])
        refused = []

        def waiting(llm):
            refused.append(MarkingSched(llm))
            refused[-1].action, refused[-1].blockers = "wait", ["h3image"]
            return refused[-1]
        runner, _ = self.runner(lambda r: httpx.Response(200, json={}), sched=waiting)
        with self.assertRaises(EnhanceError):
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual(refused[0].marks, [])                       # 断ったときは、印を付けない

    async def test_errors_have_japanese_reasons(self):
        runner, _ = self.runner(lambda r: httpx.Response(200, json={}))
        for tab, text in (("music", "x"), ("image", "  ")):
            with self.assertRaises(EnhanceError) as cm:
                await enhance_prompt(runner, tab, text)
            self.assertEqual(cm.exception.status, 400)
        runner, _ = self.runner(lambda r: httpx.Response(200, json={}), sched_error=SwitchError("GPU が空きません"))
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "video", "猫")
        self.assertIn("GPU が空きません", cm.exception.message)
        runner, _ = self.runner(lambda r: httpx.Response(200, json={}), llm=FakeLlm(LlmError("起動できません")))
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "video", "猫")
        self.assertEqual(cm.exception.status, 503)

    async def test_component_without_llm_setting(self):
        runner, _ = self.runner(lambda r: httpx.Response(501, json={"detail": "プロンプト拡張には OpenAI 互換の LLM が必要です"}))
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "image", "猫")
        self.assertEqual(cm.exception.status, 409)
        self.assertIn("管理役から起動", cm.exception.message)
        runner, _ = self.runner(lambda r: httpx.Response(502, json={"detail": "LLM に接続できません"}))
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(runner, "video", "猫")
        self.assertIn("LLM に接続できません", cm.exception.message)


OFFICIAL = {"t2i": "T2I SYSTEM", "i2i": "I2I SYSTEM"}


class NoSched:
    """ライト版の画像の強化は、scheduler に一切触れない(触れたら落ちる)。"""

    def __getattr__(self, name):
        raise AssertionError(f"scheduler の {name} に触れた")


class LiteLlm:
    def __init__(self, cfg, answer="A caption.", error=None):
        self.cfg, self.answer, self.error, self.calls, self.events = cfg, answer, error, [], []

    @contextlib.asynccontextmanager
    async def session(self):
        raise AssertionError("session は fluxprompt(Llm.chat)の中で入る。ここでは使わない")
        yield

    async def release_before_gpu(self):
        raise AssertionError("エンジンを載せないので、LLM の VRAM を返さない")

    async def chat(self, system, user, max_tokens=2000, temperature=0.8, sampling=None):
        self.calls.append(("chat", system, user, sampling))
        if self.error:
            raise self.error
        return self.answer

    async def chat_parts(self, system, parts, max_tokens=2000, temperature=0.0, sampling=None):
        self.calls.append(("parts", system, parts, sampling))
        if self.error:
            raise self.error
        return self.answer


class LiteEnhanceTest(unittest.IsolatedAsyncioTestCase):
    """ライト版(画像が sdcpp)の画像タブの強化は、管理役の LLM だけで FLUX 3 向けに書き直す。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root / "outputs")
        self.addCleanup(self.ledger.close)
        self.cfg = Settings({"edition": {"lite": True}, "llm": {"tools_dir": str(self.root / "tools")}}, self.root)
        self.fetches = []

    def fetch(self, text=None):
        def f(url):
            self.fetches.append(url)
            return json.dumps(OFFICIAL) if text is None else text
        return mock.patch.object(fluxprompt, "_http_fetch", f)

    def runner(self, llm):
        ctx = Ctx(NoSched(), self.ledger, Path("."), llm=llm)
        return types.SimpleNamespace(ctx=ctx)

    def add_image(self, name="r.png"):
        p = Path(self.ledger.root) / "uploads" / name
        p.parent.mkdir(exist_ok=True)
        Image.new("RGB", (64, 48)).save(p, "PNG")
        return self.ledger.add_output("image", p, "upload")

    async def test_t2i_goes_to_the_llm_and_never_touches_the_scheduler(self):
        llm = LiteLlm(self.cfg)
        with self.fetch():
            out = await enhance_prompt(self.runner(llm), "image", " 猫 ", width=1344, height=768)
        self.assertEqual(out, {"text": "A caption."})                       # 公式のシステムプロンプトが取れたので note は無い
        (kind, system, user, sampling), = llm.calls
        self.assertEqual((kind, system, user), ("chat", "T2I SYSTEM", "TARGET CANVAS: 1344:768\n猫"))
        self.assertEqual(self.fetches, [fluxprompt.PROMPTS_URL])

    async def test_references_are_shown_to_the_llm_as_i2i(self):
        rec = self.add_image()
        llm = LiteLlm(self.cfg)
        with self.fetch():
            out = await enhance_prompt(self.runner(llm), "image", "赤くして", references=[rec["id"]])
        self.assertEqual(out["text"], "A caption.")
        (kind, system, parts, sampling), = llm.calls
        self.assertEqual((kind, system, [p["type"] for p in parts]), ("parts", "I2I SYSTEM", ["text", "image_url"]))
        self.assertEqual(parts[0]["text"], "User request: 赤くして")

    async def test_unknown_or_non_image_reference_is_400(self):
        llm = LiteLlm(self.cfg)
        with self.fetch(), self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(llm), "image", "x", references=["nope"])
        self.assertEqual(cm.exception.status, 400)
        p = Path(self.ledger.root) / "uploads" / "v.mp4"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(b"x")
        video = self.ledger.add_output("video", p, "upload")
        with self.fetch(), self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(llm), "image", "x", references=[video["id"]])
        self.assertEqual(cm.exception.status, 400)
        self.assertEqual(llm.calls, [])

    async def test_too_many_references_is_400(self):
        rec = self.add_image()
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(LiteLlm(self.cfg)), "image", "x", references=[rec["id"]] * 11)
        self.assertEqual(cm.exception.status, 400)

    async def test_llm_error_is_503(self):
        with self.fetch(), self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(LiteLlm(self.cfg, error=LlmError("起動できません"))), "image", "猫")
        self.assertEqual(cm.exception.status, 503)
        self.assertIn("起動できません", cm.exception.message)
        self.assertEqual(tr(cm.exception.message, "en").startswith("The LLM could not rewrite the prompt"), True)

    async def test_an_empty_answer_is_503_too(self):
        with self.fetch(), self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(LiteLlm(self.cfg, answer="")), "image", "猫")
        self.assertEqual(cm.exception.status, 503)

    async def test_note_when_the_official_prompts_could_not_be_fetched(self):
        with self.fetch("not json"):
            out = await enhance_prompt(self.runner(LiteLlm(self.cfg)), "image", "猫")
        self.assertEqual(out["text"], "A caption.")
        self.assertIn("公式のシステムプロンプトを取得できなかった", out["note"])
        self.assertNotEqual(tr(out["note"], "en"), out["note"])         # 英語の訳がある

    async def test_empty_prompt_is_still_400(self):
        with self.assertRaises(EnhanceError) as cm:
            await enhance_prompt(self.runner(LiteLlm(self.cfg)), "image", "  ")
        self.assertEqual(cm.exception.status, 400)

    async def test_video_in_the_lite_edition_still_goes_to_h3(self):
        llm = FakeLlm()
        llm.cfg = self.cfg
        sched = FakeSched(llm)
        ctx = Ctx(sched, self.ledger, Path("."), transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"result": "v"})), llm=llm)
        out = await enhance_prompt(types.SimpleNamespace(ctx=ctx), "video", "猫")
        self.assertEqual(out, {"text": "v"})
        self.assertIn("ensure h3", llm.events)

    async def test_full_edition_image_keeps_using_the_engine(self):
        """[edition] image = "h3image" を明示すれば、ライト版でもエンジン側の強化(これまでと同じ)。"""
        cfg = Settings({"edition": {"lite": True, "image": "h3image"}}, self.root)
        llm = FakeLlm()
        llm.cfg = cfg
        ctx = Ctx(FakeSched(llm), self.ledger, Path("."), transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"prompt": "A cat."})), llm=llm)
        out = await enhance_prompt(types.SimpleNamespace(ctx=ctx), "image", "猫", width=512, height=512)
        self.assertEqual(out, {"text": "A cat."})


if __name__ == "__main__":
    unittest.main()
