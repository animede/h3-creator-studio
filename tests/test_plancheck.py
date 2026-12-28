# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""制作案から作った画像を確かめる(studio/plancheck.py・POST /api/plan/check・/api/plan/fix・画面の結果の欄 web/check.js)。"""
import asyncio
import base64
import io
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
from PIL import Image

from studio import main, media
from studio import plan as P
from studio import plancheck as C
from studio.config import REPO_ROOT
from studio.ledger import Ledger
from studio.llm import LlmError
from tests.test_estimate import Base
from tests.test_plan import FakeChat

NODE = shutil.which("node")
FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
JA = re.compile(r"[ぁ-んァ-ン一-鿿]")


def picture(w, h, top=(0, 0, 255)):
    """上の端だけ色の違う絵(どちらが上かが分かる)。"""
    im = Image.new("RGB", (w, h), (0, 128, 0))
    im.paste(top, (0, 0, w, h // 4))
    return im


def png(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def sent(part):
    return Image.open(io.BytesIO(base64.b64decode(part["image_url"]["url"].split(",", 1)[1])))


def points(*rows):
    return json.dumps({"checks": [{"want": w, "about": (*about, "thing")[0], "seen": s, "ok": ok} for w, s, ok, *about in rows]}, ensure_ascii=False)


class FakeEyes:
    """空(青)が上にある絵ほど「正しい向き」と答える、偽の LLM。"""
    def __init__(self, details=True, answer=None, missing=""):
        self.details, self.answer, self.missing, self.turns, self.looks = details, answer, missing, [], []

    def has_detail_model(self):
        return self.details

    async def missing_projector(self):
        return self.missing

    async def yes_no(self, parts):
        im = sent(parts[0])
        self.turns.append(im.size)
        self.asked = parts[1]["text"]
        r, _, b = im.getpixel((im.width // 2, 2))
        return 3.0 if b > 150 else -3.0

    async def reads_details(self):
        return self.details

    async def chat_parts(self, system, parts, max_tokens=2000, temperature=0.0, sampling=None):
        self.looks.append(types.SimpleNamespace(system=system, parts=parts, sampling=sampling, temperature=temperature))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def check(eyes, im, wish="りんごが5個", **kw):
    js = asyncio.run(C.check(eyes, png(im), wish, **kw))
    if not js["missing"]:
        del js["missing"]
    return js


class CheckTest(unittest.TestCase):
    def test_portrait_lying_on_its_side(self):
        for angle in (90, 270):
            eyes = FakeEyes(answer=points(("りんごが5個", "りんごが4個", False)))
            self.assertEqual(check(eyes, picture(1792, 1024).rotate(angle, expand=True)), {"looked": ["direction"], "turned": True, "wrong": []})
            self.assertEqual(eyes.looks, [])                                           # 倒れた絵の中身は見ない
            self.assertEqual({max(s) for s in eyes.turns}, {C.TURN_SIDE})
        eyes = FakeEyes(details=False)
        self.assertEqual(check(eyes, picture(1024, 1792)), {"looked": ["direction"], "turned": False, "wrong": []})
        self.assertEqual(len(eyes.turns), 3)

    def test_the_question_fits_the_model(self):
        """人や空の説明を足すのは 26B だけ(E4B は、説明があると、人のいない景色の横倒しを見落とした)。"""
        for details, hint in ((True, True), (False, False)):
            eyes = FakeEyes(details, answer=points(("りんご", "りんご", True)))
            check(eyes, picture(300, 500))
            self.assertEqual("Heads are above feet" in eyes.asked, hint)

    def test_pictures_without_up_and_down(self):
        """真上から見た料理などは、どちらに倒しても同じくらい「正しい」と言われる。横倒しは、反対に倒すと逆さまになるので、左右の差が開く。数字は E4B の実測。"""
        for scores, turned in (([5.5, 5.9, 6.2], False), ([1.2, 2.9, 0.7], False), ([3.8, 5.4, 6.5], False), ([6.0, 8.6, 0.8], True), ([-3.8, -3.2, 7.3], True), ([8.2, 4.3, 4.7], False),
                               ([5.0, 5.0 + C.TURN_GAP, -5.0], False), ([0.0, 5.0, 5.0 - C.TURN_SIDES], False)):
            eyes = FakeEyes(details=False)
            eyes.yes_no = mock.AsyncMock(side_effect=scores)
            self.assertEqual(check(eyes, picture(448, 768))["turned"], turned, scores)

    def test_landscape_and_square_are_not_tested_for_direction(self):
        for size in ((1792, 1024), (1024, 1024)):
            eyes = FakeEyes(details=False)
            self.assertEqual(check(eyes, picture(*size)), {"looked": [], "turned": False, "wrong": []})
            self.assertEqual((eyes.turns, eyes.looks), ([], []))                       # LLM を使わない

    def test_content(self):
        eyes = FakeEyes(answer=points(("りんごが5個", "りんごが 4個\n見える", False), ("バナナが1本", "バナナが1本", True), ("", "?", False)))
        self.assertEqual(check(eyes, picture(1792, 1024)), {"looked": ["content"], "turned": False, "wrong": [{"want": "りんごが5個", "seen": "りんごが 4個 見える"}]})
        (look,) = eyes.looks
        self.assertIn("in Japanese", look.system)
        self.assertNotIn("{", look.system)
        self.assertEqual(look.sampling["response_format"]["json_schema"]["schema"], C.POINTS_SCHEMA)
        self.assertEqual((max(sent(look.parts[0]).size), look.parts[1]["text"], look.temperature), (C.LOOK_SIDE, "Wish: りんごが5個", 0.0))
        eyes = FakeEyes(answer=points(("5 apples", "5 apples", True)))
        self.assertEqual(check(eyes, picture(1024, 1792), "five apples"), {"looked": ["direction", "content"], "turned": False, "wrong": []})
        self.assertNotIn("Japanese", eyes.looks[0].system)

    def test_never_downloads_unasked(self):
        """絵を見るためのファイルが無い PC では、大きさを返すだけ。押されたら(fetch)、取得して見る。見るものが無ければ、何も言わない。"""
        for size, details in (((600, 800), False), ((800, 600), True)):
            eyes = FakeEyes(details, points(("x", "x", True)), "0.56")
            self.assertEqual(check(eyes, picture(*size)), {"looked": [], "turned": False, "wrong": [], "missing": "0.56"})
            self.assertEqual((eyes.turns, eyes.looks), ([], []))
            self.assertTrue(check(eyes, picture(*size), fetch=True)["looked"])
        self.assertEqual(check(FakeEyes(False, missing="0.56"), picture(800, 600)), {"looked": [], "turned": False, "wrong": []})

    def test_settings_are_not_compared(self):
        """画風・向き・使い道は、ポップアップで選ぶ設定。違うと言われても知らせない。"""
        eyes = FakeEyes(answer=points(("アニメ風", "写真", False, "style"), ("縦長", "横長", False, "frame"), ("壁紙", "写真", False, "purpose"), ("猫", "犬", False)))
        self.assertEqual(check(eyes, picture(800, 600))["wrong"], [{"want": "猫", "seen": "犬"}])

    def test_unreadable_answers(self):
        for answer in ("だめ", "{}", '{"checks": "x"}'):
            with self.assertRaises(P.PlanError):
                check(FakeEyes(answer=answer), picture(800, 600))

    def test_long_text_is_cut(self):
        eyes = FakeEyes(answer=points(("x", "x", True)))
        check(eyes, picture(800, 600), "あ" * 3000)
        self.assertEqual(len(eyes.looks[0].parts[1]["text"]), len("Wish: ") + P.WISH_MAX)
        with self.assertRaises(P.PlanError):
            check(eyes, picture(800, 600), " ")


def check_video(eyes, im, fetch=False, frame=None, last=None):
    """見るコマが im(最後に見るコマだけは last)の動画(ffmpeg は使わない)。"""
    frames = [png(im) if frame is None else frame, png(im), png(last or im)]
    with mock.patch.object(media, "frame_at", side_effect=frames) as cut:
        return asyncio.run(C.check_video(eyes, "a.mp4", im.width, im.height, fetch)), cut


class VideoTest(unittest.TestCase):
    def test_direction_only(self):
        for im, turned in ((picture(448, 768), False), (picture(768, 448).rotate(90, expand=True), True), (picture(768, 448).rotate(270, expand=True), True)):
            eyes = FakeEyes(details=True)
            js, cut = check_video(eyes, im)
            self.assertEqual(js, {"looked": ["direction"], "turned": turned, "wrong": [], "missing": ""})
            seen = 1 if turned else 3                                                   # 倒れていると分かったら、残りのコマは見ない
            self.assertEqual([c.args for c in cut.call_args_list], [("a.mp4", at, C.TURN_SIDE) for at in C.VIDEO_AT[:seen]])
            self.assertEqual((len(eyes.turns), eyes.looks), (3 * seen, []))             # 大きい LLM でも、中身は見ない

    def test_turned_only_in_a_part(self):
        js, cut = check_video(FakeEyes(), picture(448, 768), last=picture(768, 448).rotate(90, expand=True))
        self.assertEqual((js["turned"], cut.call_count), (True, 3))

    def test_landscape_and_missing_file(self):
        eyes = FakeEyes(missing="0.56")
        for size in ((768, 448), (512, 512)):
            js, cut = check_video(eyes, picture(*size))
            self.assertEqual(js, {"looked": [], "turned": False, "wrong": [], "missing": ""})
            cut.assert_not_called()
        self.assertEqual(asyncio.run(C.check_video(eyes, "a.mp4", None, None))["looked"], [])      # 大きさの分からない動画
        self.assertEqual(check_video(eyes, picture(448, 768))[0]["missing"], "0.56")
        self.assertEqual(eyes.turns, [])
        self.assertEqual(check_video(eyes, picture(448, 768), fetch=True)[0]["looked"], ["direction"])

    def test_no_frame(self):
        with self.assertRaises(P.PlanError):
            check_video(FakeEyes(), picture(448, 768), frame=b"")

    @unittest.skipUnless(FFMPEG, "ffmpeg が無い")
    def test_frames_of_a_real_video(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"
            subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=red:size=448x768:rate=24:duration=1", "-f", "lavfi", "-i", "color=blue:size=448x768:rate=24:duration=1",
                            "-f", "lavfi", "-i", "color=red:size=448x768:rate=24:duration=1", "-filter_complex", "[0][1][2]concat=n=3", "-pix_fmt", "yuv420p", str(f)], check=True, timeout=60)
            before = sorted(Path(d).iterdir())
            im = Image.open(io.BytesIO(media.frame_at(f, 0.5, 512))).convert("RGB")
            self.assertEqual(sorted(Path(d).iterdir()), before)                          # ファイルは増やさない
            self.assertEqual(max(im.size), 512)
            r, _, b = im.getpixel((im.width // 2, im.height // 2))
            self.assertGreater(b, r)
            r, _, b = Image.open(io.BytesIO(media.frame_at(f, 0.9, 512))).convert("RGB").getpixel((100, 100))
            self.assertGreater(r, b)
            f.write_bytes(b"not a video")
            self.assertIsNone(media.frame_at(f, 0.5, 512))


class FixTest(unittest.TestCase):
    def test_asks_only_for_what_is_wanted(self):
        chat = FakeChat("Five apples in a row.")
        self.assertEqual(asyncio.run(C.fix_prompt(chat, "りんごが5個", "Apples.", ["りんごが\n5個", " "])), "Five apples in a row.")
        (call,) = chat.calls
        self.assertIs(call.system, C.FIX_SYSTEM)
        self.assertEqual(call.user, "User's wish: りんごが5個\n\nPrompt:\nApples.\n\nImportant points:\n- りんごが 5個")
        for bad in ((["", " "], "x"), (["a"], "")):
            with self.assertRaises(P.PlanError):
                asyncio.run(C.fix_prompt(chat, "りんご", bad[1], bad[0]))


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.ledger = Ledger(self.root / "out")
        self.addCleanup(self.ledger.close)
        self.eyes = FakeEyes(answer=points(("りんごが5個", "りんごが4個", False)))
        self.eyes.chat = self.chat = FakeChat()
        for k, v in {"ledger": self.ledger, "llm": self.eyes}.items():
            old = getattr(main.app.state, k, None)
            setattr(main.app.state, k, v)
            self.addCleanup(setattr, main.app.state, k, old)
        f = self.root / "out" / "image" / "a.png"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(png(picture(800, 600)))
        self.file, self.rec = f, self.ledger.add_output("image", f, "image")
        self.client = TestClient(main.app)

    def post(self, path, **body):
        return self.client.post(path, json=body, headers={"Accept-Language": "en"})

    def test_check(self):
        r = self.post("/api/plan/check", id=self.rec["id"], wish="りんごが5個")
        self.assertEqual((r.status_code, r.json()), (200, {"looked": ["content"], "turned": False, "wrong": [{"want": "りんごが5個", "seen": "りんごが4個"}], "missing": ""}))
        self.eyes.missing = "0.56"
        self.assertEqual(self.post("/api/plan/check", id=self.rec["id"], wish="x").json()["missing"], "0.56")
        self.assertEqual(self.post("/api/plan/check", id=self.rec["id"], wish="x", fetch=True).json()["looked"], ["content"])
        self.eyes.missing = ""
        for answer, code in (("だめ", 400), (LlmError("LLM の応答を読めませんでした"), 503)):
            self.eyes.answer = answer
            r = self.post("/api/plan/check", id=self.rec["id"], wish="りんご")
            self.assertEqual(r.status_code, code)
            self.assertNotRegex(r.json()["detail"], JA)
        self.assertEqual(self.post("/api/plan/check", id="nope", wish="x").status_code, 404)
        self.file.unlink()
        r = self.post("/api/plan/check", id=self.rec["id"], wish="x")
        self.assertEqual(r.status_code, 404)
        self.assertNotRegex(r.json()["detail"], JA)

    def test_check_video(self):
        f = self.root / "out" / "video" / "a.mp4"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
        with mock.patch.object(media, "probe", return_value={"duration_s": 5.0, "width": 448, "height": 768, "fps": 24.0}), mock.patch.object(media, "video_thumb", return_value=False):
            rec = self.ledger.add_output("video", f, "video")
        lying = png(picture(768, 448).rotate(90, expand=True))
        with mock.patch.object(media, "frame_at", return_value=lying) as cut:
            r = self.post("/api/plan/check", id=rec["id"], wish="")
            self.assertEqual((r.status_code, r.json()), (200, {"looked": ["direction"], "turned": True, "wrong": [], "missing": ""}))
            self.assertEqual(cut.call_args.args[0], f)
            cut.return_value = None
            r = self.post("/api/plan/check", id=rec["id"], wish="")
            self.assertEqual(r.status_code, 400)
            self.assertNotRegex(r.json()["detail"], JA)
        f.unlink()
        self.assertEqual(self.post("/api/plan/check", id=rec["id"], wish="").status_code, 404)

    def test_fix(self):
        self.chat.replies[:] = ["Five apples.", ""]
        body = {"wish": "りんごが5個", "prompt": "Apples.", "points": ["りんごが5個"]}
        self.assertEqual(self.post("/api/plan/fix", **body).json(), {"prompt": "Five apples."})
        r = self.post("/api/plan/fix", **body)
        self.assertEqual(r.status_code, 400)
        self.assertNotRegex(r.json()["detail"], JA)
        r = self.post("/api/plan/fix", **{**body, "points": [" "]})
        self.assertEqual(r.status_code, 400)
        self.assertNotRegex(r.json()["detail"], JA)
        for bad in ([], ["x"] * (C.POINTS_MAX + 1), ["x" * 201]):
            self.assertEqual(self.post("/api/plan/fix", **{**body, "points": bad}).status_code, 422)


SCREEN = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
class Node {
  constructor(tag, cls, text) { Object.assign(this, { tag, cls, textContent: text || "", hidden: false, disabled: false, children: [] }); }
  append(...n) { this.children.push(...n); } replaceChildren(...n) { this.children = n; } setAttribute() {}
  all() { return [this, ...this.children.flatMap((c) => c.all())]; }
  text() { return this.all().map((n) => n.textContent).filter(Boolean).join("|"); }
  button(label) { return this.all().find((n) => n.tag === "button" && n.textContent === label); }
}
const posts = [], waiting = [], box = new Node("div"), wait = () => new Promise((r) => setTimeout(r, 2));
const studio = { tab: "image", viewing: "o1", on: { tab: [], view: [] } };
const ctx = { console, studio, lastStatus: null, setInterval: () => 1, clearInterval() {}, llmDownloadText: (d) => "取得中 " + d.done, currentItem: () => (studio.viewing ? { id: studio.viewing } : null), el: (tag, cls, text) => new Node(tag, cls, text),
  t: (s, v = {}) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]),
  apiJson: (url, method, body) => { posts.push(JSON.parse(JSON.stringify({ url, body }))); return new Promise((ok, ng) => waiting.push({ ok, ng })); } };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(process.argv[process.argv.length - 1], "check.js"), "utf8") + "\n;globalThis.wire = wireCheck;", ctx);
const reply = async (js) => { waiting.pop().ok(js); await wait(); };
const P = { prompt: "Apples.", width: 768, height: 1344, seed: 5, style: "none" };
const done = (id, out, status = "completed") => ({ id, status, outputs: out ? [out] : [] });
(async () => {
  let blocked = "", clears = 0, next = "j2";
  const started = [], put = [];
  const c = ctx.wire({ tab: "image", box, start: async (p) => { started.push(JSON.parse(JSON.stringify(p))); return next; }, put: (x) => put.push(x), blocked: () => blocked, epoch: () => clears });
  const view = (id) => { studio.viewing = id; studio.on.view.forEach((f) => f()); };
  const make = async (js, job = "j1", out = "o1") => { view(out); c.watch(job, P, "りんごが5個"); c.onJob(done(job, out)); await reply(js); };

  // できるまでは出さない。ほかのジョブの終わりは見ない。できたら 1 回だけ確かめる
  c.watch("j1", P, "りんごが5個");
  c.onJob({ id: "j1", status: "running", outputs: [] }); c.onJob(done("other", "o9"));
  assert(box.hidden && posts.length === 0);
  c.onJob(done("j1", "o1")); c.onJob(done("j1", "o1"));
  assert.deepStrictEqual(posts, [{ url: "/api/plan/check", body: { id: "o1", wish: "りんごが5個", fetch: false } }]);
  assert(!box.hidden && box.text().includes("確かめています"));
  await reply({ looked: ["direction"], turned: false, wrong: [] });
  assert(box.text().includes("横倒しにはなっていない") && !box.button("もう一度作る"));

  // その絵を見ているときだけ出す。閉じたら、もう出さない
  view("o0"); assert(box.hidden); view("o1"); assert(!box.hidden);
  studio.tab = "video"; studio.on.tab.forEach((f) => f()); assert(box.hidden);
  studio.tab = "image"; studio.on.tab.forEach((f) => f()); assert(!box.hidden);
  box.button("×").onclick(); assert(box.hidden); view("o1"); assert(box.hidden);

  // 見るものが無かった・生成できなかったときは、何も出さない
  await make({ looked: [], turned: false, wrong: [] }); assert(box.hidden);
  c.watch("j1", P, "x"); c.onJob(done("j1", null, "failed")); assert(box.hidden && waiting.length === 0);
  c.watch(null, P, "x"); assert(box.hidden);

  // 中身に間違いが無い
  await make({ looked: ["content"], turned: false, wrong: [] }); assert(box.text().includes("見つかりませんでした") && !box.button("もう一度作る"));

  // 横倒し: 同じ文のまま、シードだけ変える。LLM には頼まない。何度でも作り直せる
  await make({ looked: ["direction"], turned: true, wrong: [] });
  assert(box.text().includes("横倒しかも"));
  blocked = "いまは作れません"; let n = posts.length;
  await box.button("もう一度作る").onclick(); assert(started.length === 0 && box.text().includes("いまは作れません"));
  blocked = ""; await box.button("もう一度作る").onclick();
  assert.deepStrictEqual(started, [{ ...P, seed: null }]); assert(posts.length === n && put.length === 0 && box.hidden);
  view("o2"); c.onJob(done("j2", "o2")); await reply({ looked: ["direction"], turned: true, wrong: [] });
  assert(box.button("もう一度作る"));

  // 中身: かなえたいところだけを伝えて文を直し、欄に入れてから作る。2 回目は、作り直しを勧めない
  const W = [{ want: "りんごが5個", seen: "りんごが4個" }];
  await make({ looked: ["content"], turned: false, wrong: W });
  assert(box.text().includes("希望: りんごが5個 → 絵: りんごが4個"));
  let click = box.button("もう一度作る").onclick();
  assert.deepStrictEqual(posts.at(-1), { url: "/api/plan/fix", body: { wish: "りんごが5個", prompt: "Apples.", points: ["りんごが5個"] } });
  assert(box.button("もう一度作る").disabled && box.text().includes("直しています"));
  await reply({ prompt: "Five apples." }); await click;
  assert.deepStrictEqual([put, started.at(-1)], [["Five apples."], { ...P, prompt: "Five apples.", seed: null }]);
  view("o3"); c.onJob(done("j2", "o3")); assert.strictEqual(posts.at(-1).body.wish, "りんごが5個");
  await reply({ looked: ["content"], turned: false, wrong: W });
  assert(!box.button("もう一度作る") && box.text().includes("苦手な希望"));

  // 直している間に、入力をクリアした・別の生成が始まった・直せなかった: 欄にも入れず、始めない
  for (const [act, answer] of [[() => { clears++; }, { prompt: "x" }], [() => { blocked = "いまは作れません"; }, { prompt: "x" }], [() => {}, null]]) {
    await make({ looked: ["content"], turned: false, wrong: W });
    const before = [put.length, started.length];
    click = box.button("もう一度作る").onclick(); act();
    if (answer) await reply(answer); else { waiting.pop().ng(new Error("だめ")); await wait(); }
    await click;
    assert.deepStrictEqual([put.length, started.length], before);
    assert(!box.button("もう一度作る").disabled);
    blocked = "";
  }
  assert(box.text().includes("文を直せませんでした: だめ"));

  // 確かめている間に次の生成を始めたら、前の答えは出さない
  view("o1"); c.watch("j1", P, "x"); c.onJob(done("j1", "o1"));
  const late = waiting.pop();
  c.watch("j5", P, "y"); late.ok({ looked: ["direction"], turned: true, wrong: [] }); await wait();
  assert(box.hidden);

  // 絵を見るためのファイルが無い: 大きさを知らせ、押されたときだけ取得する。取得の間は、進み具合を出す
  await make({ looked: [], turned: false, wrong: [], missing: "0.56" });
  assert(box.text().includes("約 0.56GB")); n = posts.length;
  box.button("取得して確かめる").onclick();
  assert(posts.length === n + 1 && posts.at(-1).body.fetch === true);
  ctx.lastStatus = { llm: { download: { done: 3 } } }; view("o1"); assert(box.text().includes("取得中 3")); ctx.lastStatus = null;
  await reply({ looked: ["direction"], turned: false, wrong: [], missing: "" });
  assert(box.text().includes("横倒しにはなっていない") && !box.button("取得して確かめる"));

  // 確かめられなかった
  c.watch("j1", P, "x"); c.onJob(done("j1", "o1")); waiting.pop().ng(new Error("LLM が無い")); await wait();
  assert(box.text().includes("確かめられませんでした: LLM が無い") && !box.button("もう一度作る"));
  // 動画タブの欄: 画像の欄とは別。言葉は動画向けで、作り直すときも同じ文のまま
  const vbox = new Node("div"), again = [];
  const v = ctx.wire({ tab: "video", box: vbox, start: async (p) => { again.push(JSON.parse(JSON.stringify(p))); return "v2"; }, put: () => { throw new Error("文は直さない"); }, blocked: () => "" });
  studio.tab = "video"; view("m1"); v.watch("v1", { ...P, seconds: 10 }, ""); v.onJob(done("v1", "m1"));
  assert.deepStrictEqual(posts.at(-1).body, { id: "m1", wish: "", fetch: false });
  await reply({ looked: ["direction"], turned: true, wrong: [], missing: "" });
  assert(!vbox.hidden && box.hidden && vbox.text().includes("動画が横倒しかも") && vbox.text().includes("もう 1 本"));
  await vbox.button("もう一度作る").onclick();
  assert.deepStrictEqual(again, [{ ...P, seconds: 10, seed: null }]);
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class ScreenTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "node が無い")
    def test_box(self):
        r = subprocess.run([NODE, "-e", SCREEN, str(REPO_ROOT / "web")], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr[-1500:])

    def test_wiring(self):
        read = lambda f: (REPO_ROOT / "web" / f).read_text(encoding="utf-8")
        html = read("index.html")
        self.assertLess(html.index('id="progress"'), html.index('id="pcheck"'))
        self.assertLess(html.index('id="pcheck"'), html.index('id="viewer"'))
        self.assertLess(html.index('id="pcheck-video"'), html.index('id="viewer"'))
        self.assertIn('box: $("pcheck")', read("image.js"))
        self.assertIn('box: $("pcheck-video")', read("video.js"))
        self.assertLess(html.index('src="jobs.js"'), html.index('src="check.js"'))
        self.assertLess(html.index('src="check.js"'), html.index('src="image.js"'))
        self.assertIn('"/check.js"', (REPO_ROOT / "studio" / "main.py").read_text(encoding="utf-8"))
        self.assertIn("view: []", read("gallery.js"))


if __name__ == "__main__":
    unittest.main()
