# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MV・ショート動画のシーンの横倒しの確かめ(studio/scenecheck.py・POST /api/{mv,short}/<id>/turncheck・画面 web/project.js)。
絵を見るところ(plancheck.check_video)は偽物にする。本物は test_plancheck.py。"""
import asyncio
import json
import re
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import main, media, mv, scenecheck, short
from studio.config import REPO_ROOT
from studio.ledger import Ledger
from studio.llm import IN_JOB, LlmError
from tests.test_mv_api import StubRunner, plan_of, png_bytes

NODE = shutil.which("node")


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root)
        self.addCleanup(self.ledger.close)
        p = mock.patch.object(media, "probe", return_value={"duration_s": None, "width": None, "height": None})
        p.start()
        self.addCleanup(p.stop)
        self.runner = StubRunner()
        self.director = self.make(mv.Director)
        self.looked, self.turned, self.missing, self.during = [], set(), "", None
        p = mock.patch.object(scenecheck.plancheck, "check_video", self.check_video)
        p.start()
        self.addCleanup(p.stop)

    def make(self, cls):
        d = cls(self.runner, self.ledger, self.root)
        d.scene_check = scenecheck.SceneCheck("LLM", d)
        return d

    async def check_video(self, llm, path, width, height, fetch=False):
        """plancheck.check_video の代わり。turned にある名前の動画を、横倒しと答える。during は、見ている間に起きること。"""
        await asyncio.sleep(0)
        self.looked.append(path.name)
        if self.during:
            self.during(path.name)
        if self.missing and not fetch:
            return {"looked": [], "turned": False, "wrong": [], "missing": self.missing}
        return {"looked": ["direction"], "turned": path.name in self.turned, "wrong": [], "missing": ""}

    def add(self, kind, name):
        p = self.root / "uploads" / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(png_bytes() if kind == "image" else b"RIFFfake")
        return self.ledger.add_output(kind, p, "upload", filename=name, params={"prompt": "a girl", "theme": "駅"}, duration_s=30.0 if kind == "audio" else None)["id"]

    def body(self, **kw):
        return {"song_id": self.add("audio", "song.mp3"), "image_id": self.add("image", "girl.png"), "aspect": "9:16", "check_turned": True, **kw}

    def project(self, state="completed", n=3, director=None, **kw):
        """シーンが全部できた制作。"""
        d = director or self.director
        pid = d.create(self.body(**kw) if d is self.director else {"story": "港町", "aspect": "9:16", "check_turned": True, **kw})["id"]
        scenes = mv.make_scenes(plan_of([6.0] * n))
        for s in scenes:
            s.update(status="done", prompt="p", seed=1, clip=mv.scene_clip_name(s["index"]))
            (d.work(pid) / s["clip"]).write_bytes(b"mp4")
        self.runner.jobs.clear()
        self.ledger.update_mv_project(pid, state=state, scenes=scenes, params_patch={"analysis": {"duration": 6.0 * n}, "assembled": True})
        return pid

    def marks(self, pid, director=None):
        return [s["turned"] for s in (director or self.director).view(pid)["scenes"]]

    async def settle(self, director=None):
        check = (director or self.director).scene_check
        while check._tasks:
            await asyncio.gather(*check._tasks.values(), return_exceptions=True)


class SceneCheckTest(Base):
    def test_only_portrait_and_only_when_asked(self):
        for kw, want in (({}, True), ({"aspect": "4:5"}, True), ({"aspect": "16:9"}, False), ({"aspect": "1:1"}, False), ({"check_turned": False}, False),
                         ({"aspect": "custom", "width": 448, "height": 768}, True)):
            v = self.director.create(self.body(**kw))
            self.assertIs(v["params"]["check_turned"], want, kw)
            self.assertEqual(v["turn_check"], {"running": False, "missing": "", "error": "", "reclose": False} if want else None, kw)
        v = self.make(short.ShortDirector).create({"story": "港町", "aspect": "9:16", "check_turned": True})
        self.assertIs(v["params"]["check_turned"], True)

    async def test_marks_the_scenes_when_the_production_is_finished(self):
        pid = self.project(state="assembling")
        self.turned = {mv.scene_clip_name(2)}
        order = []
        real = self.director._set
        self.director._set = lambda p, state, *a, **kw: (order.append((state, self.director.view(p)["turn_check"]["running"])), real(p, state, *a, **kw))
        self.director._advance(pid)
        self.assertEqual(order, [("completed", True)])          # 画面が「完成」を読んだときには、もう「確かめている」
        self.assertEqual(self.marks(pid), [None, None, None])
        await self.settle()
        self.assertEqual(self.marks(pid), [False, True, False])
        v = self.director.view(pid)
        self.assertEqual((v["state"], v["turn_check"]["running"]), ("completed", False))
        self.looked.clear()
        self.director.scene_check.start(pid)                    # 見たシーンは、もう見ない
        await self.settle()
        self.assertEqual(self.looked, [])

    async def test_nothing_is_looked_at_without_the_check(self):
        pid = self.project(state="assembling", check_turned=False)
        self.director._advance(pid)
        await self.settle()
        self.assertEqual((self.looked, self.marks(pid), self.director.view(pid)["turn_check"]), ([], [None] * 3, None))

    async def test_only_the_remade_scene_is_looked_at_again(self):
        pid = self.project()
        self.turned = {mv.scene_clip_name(2)}
        self.director.scene_check.start(pid)
        await self.settle()
        self.director.retry_scene(pid, 2)
        self.assertEqual(self.marks(pid), [False, None, False])
        (self.director.work(pid) / "scene_002_new.mp4").write_bytes(b"mp4")
        self.ledger.update_mv_project(pid, scene_patches={2: {"status": "done", "clip": "scene_002_new.mp4", "take_id": "new"}}, params_patch={"assembled": True})
        self.looked.clear()
        self.director._advance(pid)
        await self.settle()
        self.assertEqual((self.looked, self.marks(pid)), (["scene_002_new.mp4"], [False] * 3))
        self.runner.jobs.clear()
        self.director.select_take(pid, 2, "original")           # 前のテイクに戻したら、結果は消える(結合のあとに、また見る)
        self.assertEqual(self.marks(pid), [False, None, False])

    async def test_stops_when_a_scene_is_remade_meanwhile(self):
        pid = self.project()
        self.turned = {mv.scene_clip_name(i) for i in (1, 2, 3)}
        self.during = lambda name: name == mv.scene_clip_name(2) and self.director.retry_scene(pid, 2)
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual(self.marks(pid), [True, None, None])    # 見ている間に作り直したシーンには書かない。残りは、できあがってから見る
        self.assertEqual(len(self.looked), 2)

    async def test_a_scene_remade_while_looking_is_looked_at_again(self):
        """見ている間に、作り直しまで終わったシーン: 古い動画の結果は書かず、新しい動画を見る。"""
        pid = self.project(n=1)
        old, new = mv.scene_clip_name(1), "scene_001_new.mp4"
        (self.director.work(pid) / new).write_bytes(b"mp4")
        self.turned = {old}
        self.during = lambda name: name == old and self.ledger.update_mv_project(pid, scene_patches={1: {"clip": new, "take_id": "new"}})
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual((self.looked, self.marks(pid)), ([old, new], [False]))

    async def test_deleted_meanwhile(self):
        pid = self.project()
        self.during = lambda name: self.ledger.delete_mv_project(pid)
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual((len(self.looked), self.director.view(pid)), (1, None))

    async def test_never_downloads_unasked(self):
        pid = self.project()
        self.missing = "0.56"
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual(self.director.view(pid)["turn_check"], {"running": False, "missing": "0.56", "error": "", "reclose": False})
        self.assertEqual((len(self.looked), self.marks(pid)), (1, [None] * 3))
        self.director.scene_check.start(pid, fetch=True)
        self.assertEqual(self.director.view(pid)["turn_check"], {"running": True, "missing": "", "error": "", "reclose": False})
        await self.settle()
        self.assertEqual(self.marks(pid), [False] * 3)

    async def test_a_failure_is_shown_and_can_be_tried_again(self):
        pid = self.project()
        def fail(name):
            if name == mv.scene_clip_name(2):
                raise LlmError("LLM が落ちた")
        self.during = fail
        with self.assertLogs("studio.scenecheck", "WARNING"):
            self.director.scene_check.start(pid)
            await self.settle()
        v = self.director.view(pid)
        self.assertEqual((v["state"], v["turn_check"]["error"], self.marks(pid)), ("completed", "LLM が落ちた", [False, None, None]))
        self.during = None
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual((self.director.view(pid)["turn_check"]["error"], self.marks(pid)), ("", [False] * 3))

    async def test_a_missing_clip_is_skipped(self):
        pid = self.project()
        (self.director.work(pid) / mv.scene_clip_name(1)).unlink()
        self.director.scene_check.start(pid)
        await self.settle()
        self.assertEqual(self.marks(pid), [None, False, False])

    async def test_does_not_count_as_a_job(self):
        """ジョブの終わりの通知から始まっても、ジョブの中の LLM 呼び出しとは見なさない(RAM の少ない PC で、次の生成を待つ)。"""
        pid, seen = self.project(), []
        self.during = lambda name: seen.append(IN_JOB.get())
        token = IN_JOB.set(True)
        try:
            self.director.scene_check.start(pid)
            await self.settle()
            self.assertEqual((seen, IN_JOB.get()), ([False] * 3, True))
        finally:
            IN_JOB.reset(token)

    async def test_stop(self):
        pid = self.project()
        gate = asyncio.Event()
        async def forever(*a, **kw): await gate.wait()
        with mock.patch.object(scenecheck.plancheck, "check_video", forever):
            self.director.scene_check.start(pid)
            await asyncio.sleep(0)
            self.director.scene_check.start(pid)                 # 二重には始めない
            self.assertEqual(len(self.director.scene_check._tasks), 1)
            await asyncio.wait_for(self.director.scene_check.stop(), 5)
        self.assertEqual((self.director.scene_check._tasks, self.marks(pid)), ({}, [None] * 3))


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.short = self.make(short.ShortDirector)
        saved = {k: getattr(main.app.state, k, None) for k in ("mv", "short", "ledger", "jobs", "llm")}
        self.addCleanup(lambda: [setattr(main.app.state, k, v) for k, v in saved.items()])
        for k, v in {"mv": self.director, "short": self.short, "ledger": self.ledger, "jobs": self.runner, "llm": types.SimpleNamespace()}.items():
            setattr(main.app.state, k, v)

    def test_check(self):
        for kind, d in (("mv", self.director), ("short", self.short)):
            with TestClientLoop() as c:
                pid = self.project(director=d, check_turned=False)       # チェックなしで作った制作も、頼めば確かめる
                self.turned = {mv.scene_clip_name(3)}
                js = c.post(f"/api/{kind}/{pid}/turncheck").json()
                self.assertTrue(js["turn_check"]["running"])
                for _ in range(200):
                    js = c.get(f"/api/{kind}/{pid}").json()
                    if not js["turn_check"]["running"]:
                        break
                self.assertEqual([s["turned"] for s in js["scenes"]], [False, False, True], kind)

    def test_refused(self):
        with TestClientLoop() as c:
            self.assertEqual(c.post("/api/mv/none/turncheck").status_code, 404)
            for pid, word in ((self.project(aspect="16:9"), "縦長"), (self.project(state="paused"), "できあがった")):
                r = c.post(f"/api/mv/{pid}/turncheck", json={"fetch": True})
                self.assertEqual(r.status_code, 400)
                self.assertIn(word, r.json()["detail"])
                self.assertNotRegex(c.post(f"/api/mv/{pid}/turncheck", headers={"Accept-Language": "en"}).json()["detail"], r"[ぁ-んァ-ン一-鿿]")
        self.assertEqual(self.looked, [])


class TestClientLoop(TestClient):
    """要求の後もイベントループが続く TestClient(裏のタスクが進む)。管理役の起動(lifespan)はしない。"""
    def __init__(self):
        super().__init__(main.app)

    def __enter__(self):
        import anyio.from_thread
        self._cm = anyio.from_thread.start_blocking_portal(**self.async_backend)
        self.portal = self._cm.__enter__()
        return self

    def __exit__(self, *a):
        self.portal = None
        return self._cm.__exit__(*a)


SCREEN = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1], read = (f) => fs.readFileSync(path.join(dir, f), "utf8");
class Node {
  constructor(tag = "div", cls = "", text = "") { Object.assign(this, { tag, className: cls, textContent: text, hidden: false, dataset: {}, children: [], options: [], style: { setProperty() {} }, choices: [] });
    this.classList = { toggle() {}, add() {}, remove() {} }; this.parts = {}; }
  get firstChild() { return this.children[0]; }
  append(...n) { this.children.push(...n); }
  replaceChildren(...n) { this.children = n; }
  querySelector(q) { return this.parts[q] || (this.parts[q] = new Node()); }
  setAttribute() {} addEventListener() {} load() {} removeAttribute() {}
  all() { return [this, ...this.children.flatMap((c) => (c instanceof Node ? c.all() : []))]; }
  text() { return this.all().filter((n) => !n.hidden).map((n) => n.textContent).join(" "); }
}
const grid = new Node(), root = new Node(), timers = [], posts = [];
let server;
const studio = { tab: "mv", items: [], own: {}, on: { tab: [] }, select: { on: false } };
const ctx = { console, studio, LANG: "ja", lastStatus: null, setTimeout: (f) => timers.push(f), clearTimeout() { timers.length = 0; }, document: { getElementById: () => new Node() },
  $: () => grid, el: (tag, c, text) => new Node(tag, c, text), t: (s, v = {}) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]), langHeaders: (h) => h, fmtDur: String, fmtSec: String,
  keyClickable() {}, makeDraggable() {}, renderSelectBar() {}, llmDownloadText: (d) => "取得中 " + d.done,
  fetch: async (url, o = {}) => { if (o.method === "POST") posts.push([url, o.body && JSON.parse(o.body)]); const body = url.includes("limit") ? [] : JSON.parse(JSON.stringify(server)); return { ok: true, status: 200, json: async () => body }; } };
vm.createContext(ctx);
vm.runInContext(read("project.js") + "\n;globalThis.make = makeProjectPanel;", ctx);
const scene = (index, turned) => ({ index, turned, start: 0, end: 5, duration: 5, status: "done", kind: "vocal", prompt: "p", clip_url: "/c" + index, takes: [] });
const project = (marks, check, state = "completed") => ({ id: "a", title: "t", state, message: "", progress: 1, params: { width: 448, height: 768, aspect: "9:16" }, assembled: true, output: null, job_id: null,
  scenes: marks.map((m, i) => scene(i + 1, m)), turn_check: check });
const C = (o = {}) => ({ running: false, missing: "", error: "", ...o });
(async () => {
  const panel = ctx.make({ tab: "mv", base: "/api/mv", noun: "MV", root, dialog: "d", placeholder: "", scenesPlaceholder: "", historyPlaceholder: "", outName: "x", cardLabel: "MV" });
  const show = async (p) => { server = p; await panel.select("a"); return root.all().find((n) => n.className === "pcheck mvturn"); };
  const badges = () => root.all().filter((n) => n.className === "badge turned" && !n.hidden).length;
  const press = async (box, name) => { box.all().find((n) => n.tag === "button" && n.textContent === name).onclick(); await new Promise((r) => setTimeout(r, 5)); };

  let box = await show(project([null, null], null));
  assert(box.hidden && timers.length === 0, "頼んでいない制作では、何も出さない");
  box = await show(project([false, null, null], C({ running: true })));
  assert(!box.hidden && box.text().includes("(1 / 3)") && timers.length === 1, "確かめている間は、できあがったあとも読み続ける");
  ctx.lastStatus = { llm: { download: { done: 7 } } };
  box = await show(project([false, null, null], C({ running: true })));
  assert(box.text().includes("取得中 7"));
  ctx.lastStatus = null;
  box = await show(project([false, false], C()));
  assert(box.text().includes("横倒しのシーンはない") && badges() === 0 && timers.length === 0);
  box = await show(project([false, true, false, true], C()));
  assert(box.text().includes("シーン 2・4 が横倒しかも") && box.text().includes("やり直す") && badges() === 2 && !box.text().includes("はないようです"));
  assert(!box.text().includes("近づいて写す文"), "文まで書き直すのは、書き直せるシーンがあるときだけ");
  assert((await show(project([false, true], C({ reclose: true })))).text().includes("近づいて写す文に書き直して"));
  box = await show(project([true, null], C({ running: true })));
  assert(box.text().includes("シーン 1 が") && box.text().includes("(1 / 2)"), "見つかったものは、途中でも出す");
  box = await show(project([true, null], C(), "generating"));
  assert(box.hidden && badges() === 1, "作り直している間は、札だけ");
  box = await show(project([null, null], C({ missing: "0.56" })));
  assert(box.text().includes("約 0.56GB"));
  await press(box, "取得して確かめる");
  assert.deepStrictEqual(posts.pop(), ["/api/mv/a/turncheck", { fetch: true }]);
  box = await show(project([false, null], C({ error: "LLM が落ちた" })));
  assert(box.text().includes("LLM が落ちた"));
  await press(box, "確かめる");
  assert.deepStrictEqual(posts.pop(), ["/api/mv/a/turncheck", { fetch: false }]);
  box = await show(project([null, null], C()));
  assert(box.text().includes("まだ確かめていない"), "確かめている途中で管理役を止めたとき");
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class ScreenTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "node が無い")
    def test_panel(self):
        r = subprocess.run([NODE, "-e", SCREEN, str(REPO_ROOT / "web")], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr[-1500:])

    def test_only_the_plan_asks_for_it(self):
        """「作る」ボタンだけなら確かめない(ボタンのイベントを、チェックと取り違えない)。"""
        for f, prefix in (("mv.js", "mvp"), ("short.js", "sh")):
            src = (REPO_ROOT / "web" / f).read_text(encoding="utf-8")
            self.assertIn(f'{prefix}("go").onclick = () => generate();', src)
            self.assertIn("generate(p.check)", src)
            self.assertIn("check_turned: !!checkTurned", src)
        html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'data-p="check-fld" data-only="[^"]*\bmv short\b')

    def test_the_studio_uses_it(self):
        src = (REPO_ROOT / "studio" / "main.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"director\.scene_check = scenecheck\.SceneCheck", src)), 2)
        self.assertLess(src.index("await d.scene_check.stop()"), src.index("await llm.stop()"))      # 止めた LLM を、また起こさない


if __name__ == "__main__":
    unittest.main()
