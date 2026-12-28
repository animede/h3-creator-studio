# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""制作案(studio/plan.py・POST /api/plan・/api/plan/sizes・画面のポップアップ web/plan.js)。画像・音楽・MV・ショート動画のサーバ側は test_plankinds.py。"""
import asyncio
import json
import re
import shutil
import subprocess
import types
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from studio import main
from studio import plan as P
from studio import plankinds as K
from studio import styles
from studio.config import REPO_ROOT
from studio.handlers import h3
from studio.ledger import Ledger
from studio.llm import LlmError
from tests.test_estimate import Base, make_cfg

NODE = shutil.which("node")


def answer(**kw):
    return json.dumps({"shape_words": "", "shape": "unspecified", "seconds_words": "", "seconds": 0, "style_words": "", "style": "none",
                       "title": "題", "scene": "場面の文。", **kw}, ensure_ascii=False)


class FakeChat:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def __call__(self, system, user, max_tokens=2000, temperature=0.8, sampling=None):
        self.calls.append(types.SimpleNamespace(system=system, user=user, temperature=temperature, sampling=sampling))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def plan(wish, reply=None, **kw):
    chat = FakeChat(answer() if reply is None else reply)
    return asyncio.run(P.make_plan(chat, wish, **kw)), chat.calls[0]


class SizeTest(unittest.TestCase):
    def test_every_size_is_accepted_by_the_generator(self):
        """どの GPU・向き・長さでも標準が 1 つあり、生成のときの上限と大きさの決まりに入る。"""
        for total in (6144, 8188, 12288, 16380, 24564, 98304, None):
            budget = h3.size_budget(total, types.SimpleNamespace(), None) if total is None else h3.video_budget(total)
            for shape, (a, b) in P.SHAPES.items():
                for seconds in range(P.MIN_SECONDS, P.MAX_SECONDS + 1):
                    with self.subTest(total=total, shape=shape, seconds=seconds):
                        rows = P.sizes(shape, seconds, budget)
                        self.assertEqual([r["key"] for r in rows].count("standard"), 1)
                        areas = [r["width"] * r["height"] for r in rows]
                        self.assertEqual(areas, sorted(set(areas)))                 # はやい < 標準 < きれい
                        for r in rows:
                            w, h_ = r["width"], r["height"]
                            self.assertEqual(h3._parse_resolution(f"{w}x{h_}"), (w, h_))       # 丸められない
                            self.assertLessEqual(abs(w / h_ - a / b) / (a / b), 0.055)
                            if budget:
                                self.assertLessEqual(w * h_ * seconds, budget)

    def test_known_cards(self):
        size = lambda shape, s, budget, key="standard": next(((r["width"], r["height"]) for r in P.sizes(shape, s, budget) if r["key"] == key), None)
        self.assertEqual(size("portrait", 10, 3.0e6), (416, 704))                     # 8GB の 10 秒: 一覧の大きさは、どれも入らない
        self.assertEqual(size("portrait", 5, 3.0e6), (576, 1024))
        self.assertIsNone(size("portrait", 5, 3.0e6, "high"))                         # 標準と同じになる候補は出さない
        self.assertEqual(size("landscape", 5, None, "high"), (1344, 768))
        self.assertEqual(size("square", 5, None), (768, 768))
        self.assertTrue(P.shrunk("portrait", 10, 3.0e6))
        self.assertFalse(P.shrunk("portrait", 5, 3.0e6))
        self.assertFalse(P.shrunk("portrait", 15, None))

    def test_seconds_match_the_generator(self):
        self.assertEqual((P.MIN_SECONDS, P.MAX_SECONDS), (h3.MIN_SECONDS, h3.MAX_SECONDS))


class PlanTest(unittest.TestCase):
    def test_reads_what_was_asked(self):
        js, call = plan("雨の街を、縦長 10秒で、アニメ風に", answer(shape_words="縦長", shape="portrait", seconds_words="10秒", seconds=10, style_words="アニメ風", style="anime"))
        self.assertEqual((js["shape"], js["seconds"], js["style"], js["title"], js["scene"], js["note"]), ("portrait", 10, "anime", "題", "場面の文。", ""))
        self.assertEqual(call.sampling["response_format"]["type"], "json_schema")
        self.assertNotIn("{", call.system.split("例: 希望")[0])                       # 埋め忘れが無い

    def test_values_without_the_users_words_are_dropped(self):
        for words in ("", "縦長", "スマホ用"):
            js, _ = plan("猫があくびする", answer(shape_words=words, shape="portrait", seconds_words=words, seconds=10, style_words=words, style="real"))
            self.assertEqual((js["shape"], js["seconds"], js["style"]), (None, None, None), words)

    def test_things_in_the_picture_are_not_a_style(self):
        for wish, words in (("油絵を描く画家", "油絵"), ("映画館で泣く人", "映画"), ("スケッチブックを開く", "スケッチ"), ("アニメを見る子供", "アニメ")):
            self.assertIsNone(plan(wish, answer(style_words=words, style="oil"))[0]["style"], wish)
        for wish, words in (("油絵風のひまわり", "油絵"), ("水彩画みたいな花", "水彩"), ("アニメーションで走る犬", "アニメ"), ("映画みたいに横長で", "映画"), ("リアルに、鹿", "リアル"),
                            ("アニメキャラが踊る", "アニメ"), ("watercolor style cat", "watercolor")):
            self.assertEqual(plan(wish, answer(style_words=words, style="oil"))[0]["style"], "oil", wish)

    def test_simple_flat_anime(self):
        """アニメ(シンプル)は LLM の一覧に無い。塗り方の言葉か、アニメ・絵に付いた「シンプル」で決める。"""
        self.assertEqual([k for k in styles.STYLES if k not in P.SCHEMA["properties"]["style"]["enum"]], ["anime_flat"])
        read = lambda wish, style="anime", words="アニメ": plan(wish, answer(style_words=words, style=style))[0]["style"]
        for wish in ("シンプルなアニメ風の猫", "猫、アニメ風でシンプルに", "アニメ調のシンプルな絵で猫", "ベタ塗りのアニメで猫", "アニメ(シンプル)で猫", "シンプルな線のアニメ風で猫", "アニメ風、バケツ塗りで猫"):
            self.assertEqual(read(wish), "anime_flat", wish)
        for wish in ("ベタ塗りで猫", "猫を平塗りで", "フラットな塗りの猫", "a cat in flat colors"):          # LLM が画風を読み落としても
            self.assertEqual(read(wish, "none", ""), "anime_flat", wish)
        self.assertEqual(read("a cat, simple anime style", words="anime"), "anime_flat")
        for wish in ("アニメ風の猫", "シンプルな部屋の猫、アニメ風", "アニメ風、シンプルな服の少女", "アニメ風で、簡単な料理を作る人", "平らな石に座る猫、アニメ風"):
            self.assertEqual(read(wish), "anime", wish)
        self.assertEqual(read("ベタ塗りのイラスト風で猫", "illust", "イラスト"), "illust")
        self.assertIsNone(read("シンプルな部屋の猫", "none", ""))
        self.assertIsNone(read("シンプルなアニメを見る子供"))

    def test_length_outside_the_range_is_told(self):
        js, _ = plan("30秒の料理動画", answer(seconds_words="30秒", seconds=30))
        self.assertEqual(js["seconds"], 15)
        self.assertIn("15 秒まで", js["note"])
        js, _ = plan("3秒で花が咲く", answer(seconds_words="3秒", seconds=3))
        self.assertEqual(js["seconds"], 5)
        self.assertIn("5 秒から", js["note"])

    def test_language_references_and_another_plan(self):
        self.assertIn("英語", plan("a cat playing piano")[1].system)
        self.assertIn("日本語で 2〜3 文", plan("猫のピアノ")[1].system)
        self.assertNotIn("参照の人物", plan("踊る")[1].system)
        self.assertIn("参照の人物", plan("踊る", refs=True)[1].system)
        first, second, third = (plan("踊る", take=i)[1] for i in (0, 1, 2))
        self.assertNotIn("今回の scene", first.system)
        self.assertNotEqual(second.system, third.system)                               # 押すたびに、変える向きが違う
        self.assertGreater(second.temperature, first.temperature)
        self.assertEqual(plan("踊る", take=len(P.TAKES) + 1)[1].system, second.system)

    def test_a_flower_in_a_reference_keeps_its_name(self):
        """参照があっても、人でないものの名前を「参照の物」に替えさせない(すみれの花が人物に、ひまわりが the referenced object に変わった)。"""
        system = plan("花が揺れる", refs=True)[1].system
        self.assertIn("希望に書いてある名前を残して書く", system)
        self.assertNotIn("参照の物", system)
        for text in (P.PROMPT_SYSTEM, P.PORTRAIT_SYSTEM, K.IMAGE_PROMPT_SYSTEM):
            self.assertIn("すみれ violets", text)                                         # 人の名前にもなる草木
        for name in ("すみれ", "ゆり", "つばめ"):
            self.assertNotIn(name, P.SYSTEM + P.REFS_LINE)                                # 例に書いた名前は、別の花の希望にも写される
        self.assertIn('by its own name after "the referenced"', P.REFS_RULE)

    def test_using_only_the_first_frame_of_a_reference_video(self):
        rest = lambda wish: P.read_first_frame(wish)
        for wish, want in {"すみれの花が揺れる。横長、10秒。1コマ目を使う": "すみれの花が揺れる。横長、10秒。", "すみれが揺れる、横長、10秒、1コマ目を使う": "すみれが揺れる、横長、10秒",
                           "1コマ目を使って、花が揺れる動画": "花が揺れる動画", "花が揺れる、参照の動画の最初のコマを使って、10秒": "花が揺れる、10秒",
                           "花が揺れる 1フレーム目だけ使う": "花が揺れる", "花が揺れる。最初の1コマを画像として使う。横長": "花が揺れる。横長", "花が揺れる、1コマ目だけ": "花が揺れる",
                           "MVの1コマ目だけを参照にして、花が揺れる": "花が揺れる", "花が揺れる。先頭のフレームを使ってください": "花が揺れる。", "1コマ目を使いたい。花が揺れる": "花が揺れる",
                           "Violets sway in the wind. Use the first frame of the video as an image.": "Violets sway in the wind.", "Violets sway, using only the first frame": "Violets sway"}.items():
            self.assertEqual(rest(wish), (want, True), wish)
        for wish in ("最初のコマで人が振り向く", "最初のコマだけ白黒", "4コマ漫画を読む人", "11コマ目を使う", "コマを使う遊びをする子供", "the first frame shows a cat"):
            self.assertEqual(rest(wish), (wish, False), wish)
        js, call = plan("花が揺れる、1コマ目を使う", refs=True, video=True)
        self.assertEqual((js["first_frame"], call.user), (True, "花が揺れる"))              # LLM には見せない(場面の文に「1コマ目」と書かれる)
        js, call = plan("花が揺れる、1コマ目を使う", refs=True)                                 # 画像に替えたあとの「別の案」
        self.assertEqual((js["first_frame"], call.user), (False, "花が揺れる"))
        js, call = plan("1コマ目を使う遊び")
        self.assertEqual((js["first_frame"], call.user), (False, "1コマ目を使う遊び"))
        with self.assertRaises(P.PlanError):
            plan("1コマ目を使う", refs=True, video=True)                                      # ほかに何も書いていない

    def test_broken_answers(self):
        self.assertEqual(plan("猫", "こちらが案です。\n" + answer() + "\nどうぞ")[0]["title"], "題")      # 外部の LLM が文を付けても読む
        for bad in ("", "すみません", "{", "[1]", answer(scene=" ")):
            with self.assertRaises(P.PlanError):
                plan("猫", bad)
        self.assertIsNone(plan("猫が10秒", answer(seconds_words="10秒", seconds="長め"))[0]["seconds"])
        for wish in ("", "  ", "あ" * (P.WISH_MAX + 1)):
            with self.assertRaises(P.PlanError):
                plan(wish)


class PromptTest(unittest.TestCase):
    def prompt(self, scene, reply="A dog runs.", **kw):
        chat = FakeChat(reply)
        return asyncio.run(P.to_prompt(chat, scene, **kw)), chat.calls

    def test_japanese_becomes_english_and_english_stays(self):
        out, calls = self.prompt("犬が「ただいま」と言う。")
        self.assertEqual((out, calls[0].user), ("A dog runs.", "犬が「ただいま」と言う。"))
        self.assertIn("original language", calls[0].system)
        self.assertEqual(self.prompt("A cat plays the piano.")[0], "A cat plays the piano.")
        self.assertEqual(self.prompt("A cat plays the piano.")[1], [])                  # 英語なら LLM を呼ばない
        self.assertIn("referenced person", self.prompt("参照の人物が踊る", refs=True)[1][0].system)

    PARTS = {"subject": "a brown dog runs toward the camera on a beach.", "camera": "Camera holds static", "motion": "smooth steady motion", "shot": "Medium shot at eye level",
             "background": "A tall cliff behind the subject under a sunset sky", "speech": "", "sound": "Sound of waves."}

    def portrait(self, **kw):
        return self.prompt("犬が海辺を走る", json.dumps({**self.PARTS, **kw}, ensure_ascii=False), shape="portrait")

    def test_portrait_is_one_line_in_a_fixed_order(self):
        """縦長は、だれが何をする → カメラ → 動き → 大きさ → 背景 → 音 の順に短くつなぐ(横倒しになりにくい書き方)。"""
        out, calls = self.portrait()
        self.assertEqual(out, "A brown dog runs toward the camera on a beach, camera holds static, smooth steady motion, medium shot at eye level, "
                              "a tall cliff behind the subject under a sunset sky, sound of waves.")
        self.assertEqual(calls[0].sampling["response_format"]["json_schema"]["schema"]["required"], list(P.PORTRAIT_PARTS))
        self.assertIn('the child says "ただいま", sound', self.portrait(speech='The child says "ただいま"')[0])
        self.assertNotIn("speaks", self.portrait(speech="Nobody speaks")[0])             # セリフの無い答えは入れない
        self.assertIn(", camera pans to follow,", self.portrait(camera="pans to follow")[0])
        for subject, want in (("A dog runs powerfully along the seashore", "A dog runs powerfully toward the camera on the seashore,"),
                              ("A man walks across a bridge", "A man walks toward the camera on a bridge,"),
                              ("Two people walking on a beach", "Two people walking toward the camera on a beach,"),
                              ("A train moves through the rice paddy", "A train moves toward the camera through the rice paddy,"),
                              ("Tall grass moves in the wind", "Tall grass moves in the wind,"),
                              ("A dog runs along the beach away from the camera", "A dog runs along the beach away from the camera,"),
                              ("Cherry trees stand along the river", "Cherry trees stand along the river,")):
            self.assertTrue(self.portrait(subject=subject)[0].startswith(want), subject)     # 横向きの動きは、カメラのほうへ来る動きに
        for shot, want in (("Full shot from a low angle", "medium shot from a low angle"), ("extreme wide shot at eye level", "medium shot at eye level"),
                           ("full-body shot at eye level", "medium shot at eye level"), ("close-up at eye level", "close-up at eye level"), ("Full shot of the train at eye level", "medium shot of the train at eye level"), ("", "medium shot at eye level")):
            self.assertIn(f", {want}, a tall cliff", self.portrait(shot=shot)[0])        # 引いた絵にはしない
        self.assertIn(", camera holds static,", self.portrait(camera="")[0])             # カメラは必ず書く
        for sound in ("No sound", "none", "There is nothing"):
            self.assertTrue(self.portrait(sound=sound)[0].endswith("under a sunset sky."), sound)
        for reply in ("だめ", "{}", json.dumps({**self.PARTS, "subject": " "})):
            with self.assertRaises(P.PlanError):
                self.prompt("犬", reply, shape="portrait")
        self.assertEqual(len(self.prompt("A dog runs.", json.dumps(self.PARTS), shape="portrait")[1]), 1)       # 縦長は、英語でも書き直す

    def test_something_tall_stands_behind(self):
        """背景が海や空だけの答えは、場所に合う高いものに替える(平らな景色だけの縦長は、横倒しになりやすい)。"""
        for background, tall in (("calm lake behind the subject under a blue sky", "tall trees"), ("ocean and sky under orange light", "a tall cliff"),
                                 ("vast desert under a bright sun", "tall rocks"), ("green rice paddies behind the subject", "tall trees"), ("tall rice stalks behind the subject under a bright sky", "tall trees")):
            self.assertEqual(P._tall(background), f"{tall} behind the subject" + (" under" + background.split(" under")[1] if " under" in background else ""))
        for background in ("a tall cliff and palm trees behind her under a blue sky", "old houses behind the subject", "tall sand dunes behind the subject under a sunset sky",
                           "wooden shelves in a warm kitchen", "tall ocean waves behind the subject under a bright sun", "large rocks behind the subject", "under warm light", ""):
            self.assertEqual(P._tall(background), background)

    def test_spoken_lines_keep_their_words(self):
        def say(scene, speech):
            return self.prompt(scene, json.dumps({**self.PARTS, "speech": speech}, ensure_ascii=False), shape="portrait")[0]
        self.assertIn('the child says "ただいま",', say("子どもが「ただいま」と言う", 'The child says "Tadaima"'))
        self.assertIn('she says "おはよう" and he says "やあ",', say("「おはよう」「やあ」と言い合う二人", 'She says "Good morning" and he says "Hi"'))
        self.assertIn('he says "Hi",', say("「おはよう」「やあ」と言い合う二人", 'He says "Hi"'))        # 数が合わなければ触らない

    def test_a_beach_does_not_become_a_desert(self):
        for dunes in ("tall sand dunes", "tall dunes and palm trees", "Tall dunes"):
            self.assertEqual(P._tall(dunes + " behind the subject under a blue sky", "Two people walk on a beach"), "a tall cliff and palm trees behind the subject under a blue sky")
        self.assertEqual(P._tall("tall sand dunes behind the subject", "A motorcycle rides through the desert"), "tall sand dunes behind the subject")

    def test_nothing_to_put_in(self):
        for scene, reply in (("", "x"), ("  ", "x"), ("犬", ""), ("犬", "  ")):
            with self.assertRaises(P.PlanError):
                self.prompt(scene, reply)


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        ledger = Ledger(self.root / "out")
        self.addCleanup(ledger.close)
        self.chat = FakeChat()
        state = {"ledger": ledger, "llm": types.SimpleNamespace(chat=self.chat),
                 "sched": types.SimpleNamespace(total_mib=8188, mode="exclusive", comps={"h3": types.SimpleNamespace(state="ready", external=False)}),
                 "monitor": types.SimpleNamespace(snapshot=lambda: {"gpu": {"name": "NVIDIA GeForce RTX 4060 Laptop GPU", "total_mib": 8188}})}
        for k, v in state.items():
            old = getattr(main.app.state, k, None)
            setattr(main.app.state, k, v)
            self.addCleanup(setattr, main.app.state, k, old)
        p = mock.patch.object(main, "settings", make_cfg(self.root))
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def test_plan(self):
        self.chat.replies[:] = [answer(seconds_words="30秒", seconds=30), LlmError("LLM を起動できません"), "だめ"]
        r = self.client.post("/api/plan", json={"wish": "30秒の海"}, headers={"Accept-Language": "en"})
        self.assertEqual((r.status_code, r.json()["seconds"], r.json()["title"]), (200, 15, "題"))
        self.assertNotRegex(r.json()["note"], r"[぀-ヿ一-鿿]")
        self.assertEqual(self.client.post("/api/plan", json={"wish": "海"}).status_code, 503)
        self.assertEqual(self.client.post("/api/plan", json={"wish": "海"}).status_code, 400)
        self.assertEqual(self.client.post("/api/plan", json={"wish": ""}).status_code, 400)

    def test_prompt(self):
        self.chat.replies[:] = ["A dog runs.", LlmError("LLM を起動できません"), ""]
        ask = lambda **kw: self.client.post("/api/plan/prompt", json={"scene": "犬が走る", **kw}, headers={"Accept-Language": "en"})
        self.assertEqual(ask(shape="landscape").json(), {"prompt": "A dog runs."})
        self.assertEqual(ask().status_code, 503)
        r = ask()
        self.assertEqual(r.status_code, 400)
        self.assertNotRegex(r.json()["detail"], r"[぀-ヿ一-鿿]")
        self.assertEqual(ask(shape="round").status_code, 422)

    def test_sizes_carry_the_expected_time(self):
        js = self.client.post("/api/plan/sizes", json={"shape": "portrait", "seconds": 10}, headers={"Accept-Language": "en"}).json()
        self.assertEqual([(s["key"], s["width"], s["height"]) for s in js["sizes"]], [("standard", 416, 704)])
        self.assertNotRegex(js["note"], r"[぀-ヿ一-鿿]")
        self.assertIn("10 seconds", js["note"])
        for shape in P.SHAPES:
            js = self.client.post("/api/plan/sizes", json={"shape": shape, "seconds": 5}).json()
            self.assertEqual(js["note"], "")
            for s in js["sizes"]:
                same = self.client.post("/api/estimate", json={"mode": "t2va", "width": s["width"], "height": s["height"], "seconds": 5}).json()
                self.assertEqual(s["estimate"], same)                                  # タブに出る予想時間と同じ
                self.assertNotIn("warning", same)
        for bad in ({"shape": "round"}, {"seconds": 0}, {"mode": "t2i"}):
            self.assertEqual(self.client.post("/api/plan/sizes", json={"shape": "square", "seconds": 5, **bad}).status_code, 422, bad)


SCREEN = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1], read = (f) => fs.readFileSync(path.join(dir, f), "utf8");
class Node {
  constructor(tag = "div") { Object.assign(this, { tag, hidden: false, disabled: false, textContent: "", value: "", dataset: {}, options: [], children: [], cls: new Set(), on: {}, open: false });
    this.classList = { toggle: (c, on) => { on ? this.cls.add(c) : this.cls.delete(c); }, contains: (c) => this.cls.has(c) }; }
  append(...n) { this.children.push(...n); if (this.tag === "select") this.options.push(...n); }
  replaceChildren(...n) { this.children = n; if (this.tag === "select") this.options = n; }
  querySelectorAll(q) { return q === "[data-only]" ? [] : this.children; }
  querySelector(q) { return this.parts[/data-p="([\w-]+)"/.exec(q)[1]]; }
  setAttribute() {} focus() { this.focused = true; }
  addEventListener(k, f) { this.on[k] = f; }
  showModal() { this.open = true; } close() { this.open = false; }
}
const SELECTS = ["style", "genre", "mood", "vocal", "lang", "dur", "lipsync"];
// ひな形を写すたびに、新しい部品の組を作る(タブごとに別の状態になる)
const makeWin = () => {
  const win = new Node("dialog"), n = { win };
  for (const id of ["head", "ask", "close", "wish", "go", "wait", "msg", "card", "name", "scene", "shape", "secs", "secs-val", "free", "inst", "length", "voice", "note", "size-head", "sizes", "size-note", "check-fld", "check", "check-note", "again", "use", "make", "quit", "cancel", "ref-note", ...SELECTS]) n[id] = new Node(SELECTS.includes(id) ? "select" : "div");
  n.shape.children = ["portrait", "landscape", "square"].map((s) => Object.assign(new Node("button"), { dataset: { shape: s } }));
  n.secs.value = "5";
  n.check.checked = true;
  win.parts = n;
  return win;
};
const wins = [], body = new Node("body");
body.append = (w) => wins.push(w.parts);
const button = () => Object.assign(new Node("button"), { parentElement: new Node("div") });
const posts = [], waiting = [];
const saved = {}, localStorage = { getItem: (k) => (k in saved ? saved[k] : null), setItem: (k, v) => { saved[k] = v; } };
const ctx = { console, localStorage, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {}, lastStatus: null, document: { body }, applyI18n() {},
  $: (id) => { assert.strictEqual(id, "plan-tpl"); return { content: { firstElementChild: { cloneNode: makeWin } } }; },
  t: (s, v = {}) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]), langHeaders: (h) => h, el: (tag, c, text) => Object.assign(new Node(tag), { textContent: text }),
  apiJson: (url, method, body) => { posts.push({ url, body }); return new Promise((ok, ng) => waiting.push({ url, ok, ng })); } };
vm.createContext(ctx);
vm.runInContext(read("eta.js") + read("plan.js") + "\n;globalThis.wire = wirePlan;", ctx);
const wait = (ms = 5) => new Promise((r) => setTimeout(r, ms));
const est = { basis: "gpu", low: 152, high: 215, loaded: true };
const reply = async (js) => { waiting.pop().ok(js); await wait(); };
const size = (key, width, height) => ({ key, width, height, estimate: est });
const P1 = { title: "題", scene: "場面", shape: "portrait", seconds: 10, style: null, note: "" };
(async () => {
  let cur = { prompt: "", mode: "t2va", shape: "square", seconds: 5, locked: false, style: "none", refs: false, images: 0, videos: 0, finish: null };
  const applied = [], btn = button(), styles = { options: [{ value: "none", textContent: "なし" }, { value: "anime", textContent: "アニメ" }] };
  let blocked = "";
  const made = [], start = { blocked: () => blocked, run: (p) => { made.push(JSON.parse(JSON.stringify(p))); } };
  const win = ctx.wire({ kind: "video", btn, styles, context: () => cur, start, apply: (p, go) => { applied.push(JSON.parse(JSON.stringify(p))); if (nodes.apply) nodes.apply(p); assert.strictEqual(!!go, nodes.going); } }), nodes = wins[0];
  nodes.going = false;

  // 開くだけでは LLM を呼ばない。タブに書いた短い文は、希望の欄に写る
  cur.prompt = "雨の街、縦長10秒";
  btn.onclick();
  assert(nodes.win.open && nodes.card.hidden && nodes.wish.value === "雨の街、縦長10秒" && posts.length === 0 && nodes.style.options.length === 2);
  assert(!nodes.quit.hidden); nodes.quit.onclick(); assert(!nodes.win.open); btn.onclick();

  // 案を頼む。答えが届くまで押せない
  let done = nodes.go.onclick();
  assert(nodes.go.disabled && !nodes.wait.hidden);
  nodes.go.onclick();
  assert.deepStrictEqual(JSON.parse(JSON.stringify(posts)), [{ url: "/api/plan", body: { kind: "video", wish: "雨の街、縦長10秒", refs: false, video: false, take: 0, about: "" } }]);
  await reply(P1); await done;
  assert(!nodes.card.hidden && nodes.scene.value === "場面" && !nodes.go.disabled && nodes.wait.hidden);
  assert(nodes.use.disabled, "大きさが決まるまで、欄に入れられない");
  assert.deepStrictEqual([posts.at(-1).url, posts.at(-1).body.shape, posts.at(-1).body.seconds], ["/api/plan/sizes", "portrait", 10]);
  await reply({ sizes: [size("fast", 320, 576), size("standard", 416, 704)], note: "短くすると大きく" });
  assert(!nodes.use.disabled && nodes.sizes.children.length === 2 && nodes["size-note"].textContent.includes("短くすると大きく") && nodes["size-note"].textContent.includes("同じ GPU の実測から"));
  assert.strictEqual(nodes.sizes.children[1].children[3].textContent, "約 2 分 30 秒〜3 分 40 秒");
  assert(nodes.sizes.children[1].children[0].checked);
  assert.strictEqual(nodes.note.textContent, "");

  // 向きを変えると、大きさを読み直す。遅れて届いた前の答えは使わない
  nodes.shape.children[1].onclick(); await wait();
  const old = waiting.pop();
  nodes.shape.children[2].onclick(); await wait();
  assert.strictEqual(posts.at(-1).body.shape, "square");
  await reply({ sizes: [size("fast", 384, 384), size("standard", 544, 544)], note: "" });
  old.ok({ sizes: [size("standard", 704, 416)], note: "" }); await wait();
  assert.strictEqual(nodes.sizes.children[1].children[2].textContent, "544×544");

  // 別の案: 場面だけ替わり、直した向き・大きさの選び方は残る
  nodes.sizes.children[0].children[0].onchange();
  done = nodes.again.onclick();
  assert.strictEqual(posts.at(-1).body.take, 1);
  await reply({ ...P1, scene: "別の場面" }); await done;
  assert.deepStrictEqual([posts.at(-1).body.shape, nodes.scene.value], ["square", "別の場面"]);
  await reply({ sizes: [size("fast", 384, 384), size("standard", 544, 544)], note: "" });

  // 欄に入れて閉じる。同じ文のまま開き直すと、前の案が見える
  nodes.scene.value = "直した場面"; nodes.style.value = "anime";
  // 場面は英語にしてから入れる。できなければ理由を出して、案はそのまま残る
  done = nodes.use.onclick();
  assert(nodes.win.open && nodes.use.disabled && !nodes.wait.hidden);
  waiting.pop().ng(new Error("LLM が落ちた")); await done;
  assert(nodes.win.open && applied.length === 0 && nodes.msg.textContent.includes("LLM が落ちた") && !nodes.use.disabled && nodes.scene.value === "直した場面");
  done = nodes.use.onclick();
  assert.deepStrictEqual([posts.at(-1).url, posts.at(-1).body.scene, posts.at(-1).body.shape], ["/api/plan/prompt", "直した場面", "square"]);
  await reply({ prompt: "A scene." }); await done;
  assert(!nodes.win.open);
  assert.deepStrictEqual(applied, [{ prompt: "A scene.", width: 384, height: 384, seconds: 10, style: "anime", check: false }]);
  assert(nodes["check-fld"].hidden, "動画で確かめるのは縦長の向きだけ。縦長でなければ、チェックも出さない");
  cur.prompt = "A scene.";
  btn.onclick(); await wait();
  assert(!nodes.card.hidden && nodes.wish.value === "雨の街、縦長10秒");
  await reply({ sizes: [size("standard", 544, 544)], note: "" });
  // 作り込んだ長い文は写さない。新しい短い文なら、前の案を片づけて写す
  cur.prompt = "長".repeat(300); btn.onclick(); await wait();
  assert.strictEqual(nodes.wish.value, "雨の街、縦長10秒");
  cur.prompt = "海辺の犬"; btn.onclick();
  assert(nodes.card.hidden && nodes.wish.value === "海辺の犬");

  // 書かれていない向き・長さ・画風は、いまの設定のまま。そう知らせる
  Object.assign(cur, { shape: "landscape", seconds: 7, style: "anime" });
  done = nodes.go.onclick(); await reply({ title: "犬", scene: "犬", shape: null, seconds: null, style: null, note: "注意" }); await done;
  assert.deepStrictEqual([posts.at(-1).body.shape, posts.at(-1).body.seconds, nodes.style.value], ["landscape", 7, "anime"]);
  assert(nodes.note.textContent.startsWith("注意\n向きと長さは希望に書かれていない"));
  await reply({ sizes: [size("standard", 864, 480)], note: "" });

  // 音声の長さに合わせるときは、長さを変えない
  cur.locked = true; cur.seconds = 8.4;
  done = nodes.go.onclick(); await reply(P1); await done;
  assert(nodes.secs.disabled && nodes["secs-val"].textContent === "音声の長さ" && posts.at(-1).body.seconds === 8.4);
  await reply({ sizes: [size("standard", 448, 768)], note: "" });
  done = nodes.use.onclick(); await reply({ prompt: "B" }); await done;
  assert.strictEqual(applied.at(-1).seconds, null);
  cur.locked = false;

  // 知らせなしに閉じたときも、欄に入れない(開き直しても、案は残っている)
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  const kept = applied.length;
  done = nodes.use.onclick(); nodes.win.close(); await reply({ prompt: "遅い答え" }); await done;
  assert(applied.length === kept && !nodes.make.disabled && !nodes.card.hidden);

  // この案で生成する: 欄に入れてから、同じ値で生成を始める
  const before = applied.length;
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  assert(made.length === 0 && !nodes.make.disabled);
  // 始められないときは、理由を出すだけ。LLM も呼ばず、欄も変えない
  blocked = "参照を入れてください";
  let count = posts.length;
  await nodes.make.onclick();
  assert(nodes.win.open && nodes.msg.textContent === "参照を入れてください" && posts.length === count && applied.length === before);
  blocked = "";
  assert(nodes.quit.hidden, "案が出たら、下の「閉じる」だけにする");
  nodes.going = true;
  done = nodes.make.onclick();
  assert(nodes.make.disabled && nodes.use.disabled && nodes.msg.hidden && made.length === 0, "英語にしている間は始めない・二度押せない");
  await reply({ prompt: "C" }); await done;
  assert(!nodes.win.open && made.length === 1 && applied.length === before + 1);
  assert.deepStrictEqual(made[0], applied.at(-1));
  assert.deepStrictEqual([made[0].prompt, made[0].width, made[0].height, made[0].check], ["C", 448, 768, true]);
  assert(!nodes["check-fld"].hidden && nodes["check-note"].textContent.includes("縦長の動画が"));
  nodes.check.checked = false; nodes.check.onchange(); assert.strictEqual(saved["plan-check-video"], "0"); assert(!("plan-check" in saved));
  nodes.check.checked = true;
  // 英語にしている間に始められなくなったら、欄に入れるだけ
  nodes.going = false;
  cur.prompt = "C"; btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  done = nodes.make.onclick(); blocked = "生成中"; await reply({ prompt: "C" }); await done;
  assert(!nodes.win.open && made.length === 1 && applied.length === before + 2);
  blocked = "";
  // 英語にしている間に閉じたら(閉じる・×・Esc)、やめる: 欄に入れず、生成もしない。途中で開き直しても、前の答えは使わない。案は残る
  for (const go of ["use", "make"]) for (const shut of [() => nodes.cancel.onclick(), () => nodes.close.onclick(), () => { nodes.win.on.cancel(); nodes.win.close(); }]) {
    btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
    done = nodes[go].onclick(); const late = waiting.pop();
    shut();
    assert(!nodes.win.open);
    btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
    late.ok({ prompt: "遅い答え" }); await wait(); await done;
    assert(nodes.win.open && made.length === 1 && applied.length === before + 2 && !nodes.make.disabled && !nodes.card.hidden && nodes.wait.hidden);
    nodes.cancel.onclick();
  }
  // 英語にできなければ、始めない
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  done = nodes.make.onclick(); waiting.pop().ng(new Error("だめ")); await done;
  assert(nodes.win.open && made.length === 1 && nodes.msg.textContent.includes("だめ"));

  // 参照が動画のとき: 開いたときから知らせる。「1コマ目を使う」とあれば、欄に入れるときに、その 1 コマ目の画像に替える
  nodes.cancel.onclick();
  assert(nodes["ref-note"].hidden && nodes["ref-note"].textContent === "");
  let swaps = 0, frames = null;
  Object.assign(cur, { mode: "ref2va", refs: true, images: 1, videos: 1, firstFrames: () => new Promise((ok, ng) => { frames = { ok, ng }; }) });
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  assert(!nodes["ref-note"].hidden && nodes["ref-note"].textContent.startsWith("参照が動画です。"));
  assert.deepStrictEqual([posts.at(-1).body.images, posts.at(-1).body.videos], [1, 1]);
  done = nodes.go.onclick(); assert.strictEqual(posts.at(-1).body.video, true);
  await reply({ ...P1, first_frame: true }); await done;
  assert(nodes["ref-note"].textContent.includes("1 コマ目を画像にして使います"));
  assert.deepStrictEqual([posts.at(-1).body.images, posts.at(-1).body.videos], [2, 0], "予想時間も、画像の参照として出す");
  await reply({ sizes: [size("standard", 448, 768)], note: "" });
  // 替えられなければ理由を出して、欄も参照も変えない。途中で閉じても変えない
  done = nodes.use.onclick(); await reply({ prompt: "V" }); frames.ng(new Error("ファイルが無い")); await done;
  assert(nodes.win.open && nodes.msg.textContent.includes("ファイルが無い") && applied.length === before + 2);
  done = nodes.use.onclick(); await reply({ prompt: "V" }); nodes.cancel.onclick(); frames.ok(() => { swaps++; }); await done;
  assert(swaps === 0 && applied.length === before + 2);
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  const seen = applied.length;
  nodes.apply = (p) => p.swap();
  done = nodes.use.onclick(); await reply({ prompt: "V" }); frames.ok(() => { swaps++; }); await done;
  assert(!nodes.win.open && swaps === 1 && applied.length === seen + 1);
  nodes.apply = null;
  // 書き足していなければ、動画のまま使う
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  done = nodes.go.onclick(); await reply({ ...P1, first_frame: false }); await done; await reply({ sizes: [size("standard", 448, 768)], note: "" });
  frames = null; done = nodes.use.onclick(); await reply({ prompt: "V" }); await done;
  assert(frames === null && !nodes.win.open && !("swap" in applied.at(-1)));
  Object.assign(cur, { mode: "t2va", refs: false, images: 0, videos: 0 });
  btn.onclick(); await wait(); await reply({ sizes: [size("standard", 448, 768)], note: "" });
  assert(nodes["ref-note"].hidden);

  // 失敗したら理由を出し、もう一度押せる
  done = nodes.go.onclick(); waiting.pop().ng(new Error("LLM を起動できません")); await done;
  assert(!nodes.msg.hidden && nodes.msg.textContent.includes("LLM を起動できません") && !nodes.go.disabled);

  // 考えている間に閉じても続く。「入力をクリア」を押したら、答えは捨てる
  done = nodes.go.onclick(); nodes.close.onclick(); assert(nodes.go.disabled);
  win.reset(); await reply(P1); await done;
  assert(nodes.card.hidden && nodes.wish.value === "" && !nodes.go.disabled);
  nodes.go.onclick(); assert(nodes.msg.textContent.includes("書いてください"));

  const plain = (x) => JSON.parse(JSON.stringify(x)), names = (l) => () => l.map((x) => [x, x]);

  // 画像: 本文を英語にしてから入れる。大きさは画像の候補
  let got = null, im = { prompt: "", shape: "square", style: "none", steps: null };
  const ib = button();
  ctx.wire({ kind: "image", btn: ib, styles, context: () => im, apply: (p) => { got = plain(p); } });
  let n = wins[1];
  ib.onclick(); n.wish.value = "猫、縦長";
  done = n.go.onclick(); assert.strictEqual(posts.at(-1).body.kind, "image");
  await reply({ title: "猫", text: "猫がいる", shape: "portrait", style: null, note: "" }); await done;
  assert.deepStrictEqual(plain(posts.at(-1).body), { kind: "image", shape: "portrait", steps: null });
  const none = { basis: "none", loaded: true };
  await reply({ sizes: [{ key: "standard", width: 768, height: 1344, estimate: none }], note: "" });
  assert(n["size-note"].textContent.includes("一度作ると"));
  done = n.use.onclick(); assert.deepStrictEqual(plain(posts.at(-1).body), { kind: "image", scene: "猫がいる", shape: "portrait", refs: false, style: "none" });
  await reply({ prompt: "A cat." }); await done;
  assert.deepStrictEqual(got, { prompt: "A cat.", width: 768, height: 1344, style: "none", check: true, want: "猫、縦長" });      // 確かめるのは、最初の希望
  assert(n["check-note"].textContent.includes("26B のときだけ"));

  // 本文を書き直したら、その文を確かめる。チェックを外すと、次に開いたときも外れている
  ib.onclick(); n.scene.value = "犬がいる"; n.check.checked = false; n.check.onchange();
  await wait(); await reply({ sizes: [{ key: "standard", width: 768, height: 1344, estimate: none }], note: "" });
  done = n.use.onclick(); await reply({ prompt: "A dog." }); await done;
  assert.deepStrictEqual([got.check, got.want, saved["plan-check"]], [false, "犬がいる", "0"]);

  // 音楽: 大きさは無く、案のままの言葉で入る。書かれていない項目はタブの値
  let mu = { prompt: "", lang: "Japanese", dur: "120", inst: false, mood: "", vocal: "", model: "", steps: 8, count: 2 };
  const mb = button();
  let undone = 0;
  ctx.wire({ kind: "music", btn: mb, context: () => mu, apply: (p) => { got = plain(p); return { note: "入れました", undo: () => { undone++; } }; },
    options: { genre: names(["J-POP", "EDM", ""]), mood: names(["", "calm"]), vocal: names(["", "female vocal"]), lang: names(["Japanese", "Korean"]), dur: names(["-1", "60", "120"]) } });
  n = wins[2];
  mb.onclick(); n.wish.value = "三味線の曲、1分";
  done = n.go.onclick();
  await reply({ title: "祭り", text: "夏祭りの夜", genre: "三味線", free: true, mood: "calm", vocal: null, language: null, instrumental: null, seconds: 60, note: "" }); await done;
  assert.deepStrictEqual(plain(posts.at(-1).body), { kind: "music", seconds: 60, model: "", steps: 8, count: 2 });
  assert(n.genre.value === "" && n.free.value === "三味線" && !n.free.hidden && n.lang.value === "Japanese" && n.note.textContent.startsWith("歌の言語は希望に"));
  await reply({ sizes: [], estimate: est, note: "" });
  assert(!n.use.disabled && n["size-note"].textContent.startsWith("約 2 分 30 秒"));
  n.free.value = " "; n.use.onclick(); assert(n.win.open && n.msg.textContent.includes("ジャンル"));
  n.free.value = "三味線"; const calls = posts.length; await n.use.onclick();
  assert(!n.win.open && posts.length === calls, "音楽は英語にしない");
  assert.deepStrictEqual(got, { theme: "夏祭りの夜", free: true, genre: "三味線", mood: "calm", vocal: "", language: "Japanese", duration: 60, instrumental: false });
  // ボタンの下の知らせから、元に戻せる
  const line = mb.parentElement.children[0];
  assert.strictEqual(line.children[0], "入れました");
  line.children[1].onclick({ preventDefault() {} });
  assert(undone === 1 && line.children.length === 0);
  // 曲長が「自動」なら、時間は出さない
  mb.onclick(); n.dur.value = "-1"; n.dur.onchange(); await wait(); assert.strictEqual(posts.at(-1).body.seconds, null);
  await reply({ sizes: [], estimate: none, note: "" }); assert(n["size-note"].textContent.includes("自動"));

  // 続けて生成: 待つ仕事のあとに文を返すと、知らせが替わる。その前に「元に戻す」を押すと、始めない・知らせも出さない
  const cb = button();
  let hold = null, alive = null;
  const later = { blocked: () => "", run: (p, a) => { alive = a; return new Promise((ok) => { hold = ok; }); } };
  const third = ctx.wire({ kind: "music", btn: cb, context: () => mu, start: later, apply: (p, go) => ({ note: go ? "待っています" : "入れました", undo: () => { undone++; } }),
    options: { genre: names(["J-POP"]), mood: names([""]), vocal: names([""]), lang: names(["Japanese"]), dur: names(["60"]) } });
  const cn = wins.at(-1), cl = cb.parentElement.children[0];
  wins.pop();
  cb.onclick(); cn.wish.value = "歌";
  done = cn.go.onclick(); await reply({ title: "歌", text: "歌", genre: "J-POP", free: false, mood: null, vocal: null, language: null, instrumental: null, seconds: 60, note: "" }); await done;
  await reply({ sizes: [], estimate: est, note: "" });
  await cn.make.onclick();
  assert(!cn.win.open && cl.children[0] === "待っています" && alive());
  hold("話者は A"); await wait();
  assert(cl.children[0] === "話者は A" && cl.children.length === 2);
  for (const cancel of [() => cl.children[1].onclick({ preventDefault() {} }), () => third.reset()]) {
    await cn.make.onclick();
    assert(alive());
    cancel();
    assert(!alive() && cl.children.length === 0);
    hold("話者は B"); await wait();
    assert.strictEqual(cl.children.length, 0);
  }

  // MV: 曲の情報を LLM に渡す。向きがタブの画角と同じなら、その画角(4:5)のまま。画質はタブの値から始める
  let mv = { prompt: "", shape: "portrait", aspect: "4:5", quality: "fast", min_s: 3, max_s: 10, mode: "ref2va", images: 1, finish: "fast", style: "none", seconds: null, about: "雨の曲", lipsync: true };
  const vb = button();
  ctx.wire({ kind: "mv", btn: vb, styles, options: { lipsync: names(["true", "false"]) }, context: () => mv, apply: (p) => { got = plain(p); } });
  n = wins[3];
  vb.onclick(); n.wish.value = "雨の街";
  done = n.go.onclick(); assert.strictEqual(posts.at(-1).body.about, "雨の曲");
  await reply({ title: "雨", text: "雨の街。", shape: null, style: null, lipsync: false, note: "" }); await done;
  assert.deepStrictEqual(plain(posts.at(-1).body), { kind: "mv", aspect: "4:5", seconds: null, min_s: 5, max_s: 10, mode: "ref2va", images: 1, finish: "fast" });
  const q = [{ key: "low", width: 384, height: 480, estimate: none }, { key: "fast", width: 512, height: 640, estimate: none }, { key: "standard", width: 640, height: 800, estimate: none }];
  await reply({ sizes: q, scenes: 0, note: "" });
  assert(n["size-note"].textContent.includes("曲を入れると") && n.sizes.children[1].children[0].checked);
  assert(!n["check-fld"].hidden && n["check-note"].textContent.includes("縦長のシーンが"));
  n.shape.children[1].onclick(); assert(n["check-fld"].hidden, "横長なら、チェックも出さない"); await wait(); assert.strictEqual(posts.at(-1).body.aspect, "16:9"); await reply({ sizes: q, scenes: 0, note: "" });
  n.shape.children[0].onclick(); await wait(); await reply({ sizes: q, scenes: 0, note: "" });
  await n.use.onclick();
  assert.deepStrictEqual(got, { concept: "雨の街。", aspect: "4:5", quality: "fast", style: "none", lipsync: false, check: true });
  // チェックを外したら、次に開いたときも外れたまま(タブごとに覚える)
  n.check.checked = false; n.check.onchange();
  assert.deepStrictEqual([saved["plan-check-mv"], saved["plan-check-short"]], ["0", undefined]);

  // ショート動画: 長さ・ナレーション。曲やセリフで長さが決まるときは、長さの欄を押せない
  let sh = { prompt: "", shape: "landscape", aspect: "16:9", quality: "standard", min_s: 5, max_s: 10, mode: "t2va", images: 0, finish: null, style: "none", seconds: null, length: 60, about: "" };
  const sb = button();
  ctx.wire({ kind: "short", btn: sb, styles, context: () => sh, apply: (p) => { got = plain(p); } });
  n = wins[4];
  sb.onclick(); n.wish.value = "港町の一日をナレーション付きで、90秒";
  done = n.go.onclick(); await reply({ title: "港", text: "港町。", shape: null, style: null, seconds: 90, voice: true, note: "" }); await done;
  assert(posts.at(-1).body.seconds === 90 && n.voice.checked && !n.length.disabled);
  await reply({ sizes: q, scenes: 12, note: "" }); assert(n["size-note"].textContent.includes("12 場面"));
  await n.use.onclick();
  assert.deepStrictEqual(got, { story: "港町。", aspect: "16:9", quality: "standard", style: "none", length: 90, voice: true, check: false });
  sh.seconds = 42.5; sb.onclick(); done = n.go.onclick(); await reply({ title: "港", text: "港町。", shape: null, style: null, seconds: 90, voice: false, note: "" }); await done;
  assert(n.length.disabled && posts.at(-1).body.seconds === 42.5);
  assert(nodes.card.hidden && nodes.wish.value === "", "ほかのタブの案は混ざらない");
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class ScreenTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "node が無い")
    def test_popup(self):
        r = subprocess.run([NODE, "-e", SCREEN, str(REPO_ROOT / "web")], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr[-1500:])

    def test_template(self):
        """plan.js が使う部品が、ひな形にすべてある。どのタブにもボタンがあり、その種類の案につながっている。"""
        read = lambda f: (REPO_ROOT / "web" / f).read_text(encoding="utf-8")
        html, js = read("index.html"), read("plan.js")
        tpl = re.search(r'<template id="plan-tpl">(.*?)</template>', html, re.S).group(1)
        parts = re.findall(r'data-p="([\w-]+)"', tpl)
        self.assertEqual(len(parts), len(set(parts)))
        for i in set(re.findall(r'ui\("([\w-]+)"\)', js)):
            self.assertIn(i, parts)
        self.assertNotIn(" id=", tpl)                                                  # 写すので、id は重なってしまう
        for only in re.findall(r'data-only="([^"]+)"', tpl):
            self.assertLessEqual(set(only.split()), {"video", *K.KINDS})
        for kind, (file, prefix) in {"video": ("video.js", "vd"), "image": ("image.js", "im"), "music": ("music.js", "mu"), "mv": ("mv.js", "mv"), "short": ("short.js", "sh")}.items():
            src = read(file)
            self.assertIn(f'wirePlan({{ kind: "{kind}"', src)
            self.assertRegex(src, r"start: \{ blocked: .+, run: (generate|runPlan) \}")      # 「この案で生成する」は、そのタブの生成と同じ関数
            self.assertIn("planWin.reset()", src)                                      # 「入力をクリア」で最初に戻る
            self.assertIn(f'id="{prefix}-planbar"', html)
            self.assertLess(html.index('src="plan.js"'), html.index(f'src="{file}"'))
        self.assertLess(html.index('src="eta.js"'), html.index('src="plan.js"'))


if __name__ == "__main__":
    unittest.main()
