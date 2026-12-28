# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""画像・音楽・MV・ショート動画の制作案(studio/plankinds.py・POST /api/plan の kind・大きさと予想時間)。ポップアップの動きは test_plan.py。"""
import asyncio
import json
import re
import types
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from studio import estimate as E
from studio import genres, main, mv, short, songplan
from studio import plan as P
from studio import plankinds as K
from studio.config import REPO_ROOT
from studio.handlers import h3
from studio.ledger import Ledger
from tests.test_estimate import Base, make_cfg
from tests.test_plan import FakeChat

JA = r"[぀-ヿ一-鿿]"
BLANK = {"shape_words": "", "shape": "unspecified", "style_words": "", "style": "none", "title": "題"}
ANSWERS = {"image": {**BLANK, "scene": "猫が窓辺にいる。"}, "mv": {**BLANK, "concept": "雨の夜の街。"},
           "music": {"theme": "夏祭りの夜道を歩く", "genre": "J-POP", "mood": "calm and gentle", "vocal_words": "", "vocal": "none", "seconds_words": "", "seconds": 0},
           "short": {**BLANK, "seconds_words": "", "seconds": 0, "story": "港町の朝。"}}


def answer(kind, **kw):
    return json.dumps({**ANSWERS[kind], **kw}, ensure_ascii=False)


def make(kind, wish, reply=None, custom=None, take=0, about="", **kw):
    chat = FakeChat(answer(kind, **kw) if reply is None else reply)
    return asyncio.run(K.make(chat, kind, wish, take=take, about=about, custom=custom)), chat.calls[0]


class MakeTest(unittest.TestCase):
    def test_words_not_in_the_wish_are_dropped(self):
        """LLM が推測で埋めた設定は使わない。希望にある言葉から読んだものだけを使う。"""
        for kind in ("image", "mv", "short"):
            with self.subTest(kind=kind):
                js, _ = make(kind, "海辺の犬", shape_words="縦長", shape="portrait", style_words="アニメ風", style="anime")
                self.assertEqual((js["shape"], js["style"]), (None, None))
                js, _ = make(kind, "海辺の犬を縦長で、アニメ風", shape_words="縦長", shape="portrait", style_words="アニメ風", style="anime")
                self.assertEqual((js["shape"], js["style"], js["title"], js["text"]), ("portrait", "anime", "題", ANSWERS[kind][K.TEXT[kind]]))
        self.assertIsNone(make("music", "冬の歌", vocal_words="女性", vocal="female vocal")[0]["vocal"])
        self.assertEqual(make("music", "女性の声で冬の歌", vocal_words="女性の声", vocal="female vocal")[0]["vocal"], "female vocal")

    def test_vertical_writing_is_not_a_shape(self):
        for wish in ("縦書きの手紙を読む老人", "縦縞の着物の人", "横断歩道を渡る犬", "横顔の少女"):
            self.assertIsNone(make("image", wish, shape_words=wish[0], shape="portrait")[0]["shape"], wish)
        self.assertEqual(make("image", "縦書きの看板を縦長で", shape_words="縦長", shape="portrait")[0]["shape"], "portrait")

    def test_song_fixed_phrases(self):
        """言い方が決まっている希望は、LLM が見落としても効く。"""
        inst = lambda w: make("music", w)[0]["instrumental"]
        for w in ("歌なしのジャズ", "インストの曲", "カフェのBGM", "ボーカルなしで", "an instrumental waltz", "カラオケ音源"):
            self.assertTrue(inst(w), w)
        for w in ("カラオケで盛り上がる曲", "インストールの歌", "歌いたくなる曲"):
            self.assertIsNone(inst(w), w)
        lang = lambda w: make("music", w)[0]["language"]
        self.assertEqual([lang(w) for w in ("韓国語のK-POP", "a love song in Spanish", "英語で歌うロック", "英語の先生に贈る曲", "母に贈る曲")], ["Korean", "Spanish", "English", None, None])
        self.assertIsNone(make("music", "女性の声、歌なし", vocal_words="女性の声", vocal="female vocal")[0]["vocal"])

    def test_song_genre(self):
        js, call = make("music", "踊れる曲", genre="ローカル盆踊り", custom={"ローカル盆踊り": {}})
        self.assertEqual((js["genre"], js["free"]), ("ローカル盆踊り", False))
        self.assertIn("ローカル盆踊り", call.system)
        self.assertEqual(make("music", "踊れる曲", genre="無いジャンル")[0]["genre"], "J-POP")
        # チップに無い音の指定は、その言葉のまま自由入力へ。歌の中の出来事としての楽器・地名は違う
        for w, want in (("三味線を混ぜたシティポップ、2分", "三味線を混ぜたシティポップ"), ("夜の歌、80年代風のシンセポップ", "80年代風のシンセポップ"), ("a lo-fi song about rain", "a lo-fi song about rain")):
            js, _ = make("music", w)
            self.assertEqual((js["genre"], js["free"]), (want, True), w)
        for w in ("ピアノを習う女の子の歌", "ギターを弾く少年の曲", "ソウルの街を歩く歌", "昭和の商店街の歌", "心の琴線にふれる歌", "a song about my old house", "テクノロジーの歌", "ベースボールの歌"):
            self.assertFalse(make("music", w)[0]["free"], w)
        self.assertLessEqual(len(make("music", "ピアノ" * 200)[0]["genre"]), genres.GENRE_MAX)

    def test_song_length_is_one_of_the_choices(self):
        for words, sec, want, note in (("60秒", 60, 60, False), ("5分", 300, 240, True), ("45秒", 45, 60, True), ("100秒", 100, 90, True)):
            js, _ = make("music", f"{words}の歌", seconds_words=words, seconds=sec)
            self.assertEqual((js["seconds"], bool(js["note"])), (want, note), words)
        self.assertIsNone(make("music", "冬の歌", seconds_words="1分", seconds=60)[0]["seconds"])

    def test_mv_and_short(self):
        sing = lambda w: make("mv", w)[0]["lipsync"]
        self.assertEqual([sing(w) for w in ("屋上で熱唱する", "歌わせないで、風景中心", "口は動かさず歩く", "桜並木と自転車")], [True, False, False, None])
        voice = lambda w: make("short", w)[0]["voice"]
        self.assertEqual([voice(w) for w in ("ナレーション付きで港町", "語りを入れて", "ナレーションなしで", "ナレーションは要らない", "ナレーターを目指す人", "港町")], [True, True, False, False, False, False])
        length = lambda words, sec: make("short", f"{words}の港町", seconds_words=words, seconds=sec)[0]
        self.assertEqual([(length(w, s)["seconds"], bool(length(w, s)["note"])) for w, s in (("90秒", 90), ("20秒", 20))], [(90, False), (30, True)])
        self.assertIsNone(make("short", "港町")[0]["seconds"])

    def test_language_song_and_another_plan(self):
        for kind in K.KINDS:
            with self.subTest(kind=kind):
                ja, en = make(kind, "海辺")[1], make(kind, "a beach at dawn")[1]
                self.assertIn(P.language("海辺"), ja.system)
                self.assertIn(P.language("a beach at dawn"), en.system)
                self.assertNotRegex(ja.system + en.system, r"\{(?:lang|extra|genres|about|field|how|where|what|one|example_\w+)\}")
                if kind == "music":                                              # 見本も、希望と同じ言語で見せる
                    self.assertIn("卒業式のあと", ja.system)
                    self.assertNotIn("卒業式のあと", en.system)
                self.assertEqual(ja.user, "海辺")
                again = {make(kind, "海辺", take=i)[1].system for i in range(1, len(K.TAKES[kind]) + 1)}
                self.assertEqual(len(again | {ja.system}), len(K.TAKES[kind]) + 1)       # 押すたびに違う頼み方
                self.assertGreater(make(kind, "海辺", take=1)[1].temperature, ja.temperature)
                self.assertEqual("雨の曲" in make(kind, "海辺", about="雨の曲")[1].system, kind in ("mv", "short"))
        self.assertLess(len(make("mv", "海辺", about="長" * 4000)[1].system), len(make("mv", "海辺")[1].system) + K.ABOUT_MAX + 100)

    def test_bad_answers(self):
        for kind in K.KINDS:
            for reply in ("だめ", "", answer(kind, **{K.TEXT[kind]: ""})):
                with self.assertRaises(P.PlanError):
                    make(kind, "海", reply)
            with self.assertRaises(P.PlanError):
                make(kind, "  ")

    def test_image_prompt(self):
        ask = lambda scene, *replies: asyncio.run(K.image_prompt(FakeChat(*replies), scene))
        self.assertEqual(ask("a cat"), "a cat")                                          # 英語なら LLM を使わない
        self.assertEqual(ask("猫", "A cat."), "A cat.")
        with self.assertRaises(P.PlanError):
            ask("猫", "")

    def test_anime_picture_asks_for_light_and_detail(self):
        ask = lambda scene, style, *replies: asyncio.run(K.image_prompt(FakeChat(*replies), scene, style))
        vivid, pale = K.ANIME_FINISH[False], K.ANIME_FINISH[True]
        self.assertEqual(ask("夕焼けの屋上", "anime", "A rooftop at sunset."), f"A rooftop at sunset. {vivid}")
        self.assertEqual(ask("a rooftop", "anime"), f"a rooftop {vivid}")
        self.assertEqual(ask(f"a rooftop {vivid}", "anime"), f"a rooftop {vivid}")        # 二重に足さない
        self.assertEqual(ask("パステルカラーの部屋", "anime", "A room."), f"A room. {pale}")
        for style in ("none", "real", "watercolor", "anime_flat", ""):
            self.assertEqual(ask("a rooftop", style), "a rooftop")
        for scene in ("白い背景に女の子の顔", "背景は無地で、猫", "猫のアイコン", "背景なしの剣", "a cat on a plain white background", "a cat, simple background", "a cat icon"):
            self.assertEqual(ask(scene, "anime", "A cat."), scene if scene.isascii() else "A cat.", scene)
        self.assertEqual(ask("女の子の顔", "anime", "A face against a white background."), "A face against a white background.")
        for scene in ("無地のシャツの男", "背景に白い雲", "白い犬と背景の山", "a white dog in the background"):
            self.assertIn(vivid, ask(scene, "anime", "A picture."), scene)


class SameAsTheScreenTest(unittest.TestCase):
    """LLM に選ばせる値が、音楽タブ・ショート動画の値と同じ(ずれると、案を入れても欄が変わらない)。"""

    def test_values(self):
        js, html = ((REPO_ROOT / "web" / f).read_text(encoding="utf-8") for f in ("music.js", "index.html"))
        chips = lambda name: tuple(re.findall(r'\["([a-z ]+)", t\(', re.search(rf"const {name} = \[(.*?)\];", js, re.S).group(1)))
        options = lambda i: tuple(re.findall(r'<option value="([^"]*)"', re.search(rf'<select id="{i}">(.*?)</select>', html, re.S).group(1)))
        self.assertEqual((K.MOODS, K.VOCALS), (chips("MOODS"), chips("VOCALS")))
        self.assertEqual(K.LANGUAGES, options("mu-lang"))
        self.assertEqual(set(K._LANGUAGE), set(K.LANGUAGES))
        self.assertEqual(("-1", *map(str, K.SONG_SECONDS)), options("mu-dur"))
        self.assertEqual(set(re.findall(r'"([^"]+)"', re.search(r"const GENRES = \[(.*?)\];", js).group(1))), set(songplan.GENRES))
        self.assertEqual((K.SHORT_MIN_S, K.SHORT_MAX_S), (short.LENGTH_MIN_S, short.LENGTH_MAX_S))


class SizeTest(unittest.TestCase):
    def test_image_sizes(self):
        for shape in P.SHAPES:
            small, big = K.image_sizes(shape, 12288), K.image_sizes(shape, 16380)
            self.assertEqual([s["key"] for s in small], ["fast", "standard"])
            self.assertEqual([s["key"] for s in big], ["fast", "standard", "high"])
            for s in big:
                self.assertFalse(s["width"] % 64 or s["height"] % 64)
                self.assertLess(s["width"] * s["height"], 1.9e6)          # これより大きいと、アニメの絵が平らになる
                self.assertEqual(shape, "square" if s["width"] == s["height"] else "landscape" if s["width"] > s["height"] else "portrait")

    def test_project_sizes_are_accepted(self):
        """標準ときれいは、いちばん長い場面でも GPU の上限に入るときだけ出る。どれも MV・ショートのタブの画質と同じ大きさ。"""
        for total in (6144, 8188, 12288, 16380, 24564, 98304):
            budget = h3.video_budget(total)
            for aspect in mv.SIZES:
                rows = K.project_sizes(aspect, 10, budget)
                self.assertEqual([r["key"] for r in rows][:2], ["low", "fast"])
                for r in rows:
                    self.assertEqual((r["width"], r["height"]), mv.SIZES[aspect][r["key"]])
                    if r["key"] in ("standard", "high") and budget:
                        self.assertLessEqual(r["width"] * r["height"] * 10, budget)
        self.assertEqual(len(K.project_sizes("16:9", 10, h3.video_budget(98304))), len(mv.SIZES["16:9"]))


class ForecastTest(unittest.TestCase):
    def test_scene_count(self):
        # 開発機の過去の作品: MV 51 秒 = 8 場面、ショート 60 秒 = 8、30 秒 = 4、133 秒 = 18
        self.assertEqual([E.scene_count("mv", 51), *[E.scene_count("short", s) for s in (60, 30, 133, 3)]], [8, 8, 4, 18, 1])
        for sec in range(5, 400, 7):
            for lo, hi in ((5, 10), (5, 5), (8, 10), (10, 5)):
                self.assertGreaterEqual(E.scene_count("mv", sec, lo, hi) * max(lo, hi), sec - 1e-6)

    def test_project(self):
        one = {"seconds": 40, "low": 34, "high": 48, "basis": "gpu", "loaded": True}
        e = E.project(one, 8)
        self.assertEqual((e["low"], e["high"], e["basis"], e["loaded"]), (34 * 8 + E.PROJECT_EXTRA[0], 48 * 8 + E.PROJECT_EXTRA[1], "gpu", True))
        self.assertLess(e["low"], e["seconds"])
        self.assertLess(e["seconds"], e["high"])
        self.assertEqual(E.project(dict(E.NONE), 8)["basis"], "none")

    def test_from_past(self):
        self.assertEqual(E.from_past(10, [])["basis"], "none")
        e = E.from_past(E.song_cost(120), [(E.song_cost(60), 25.2), (E.song_cost(30), 0), (0, 5)])
        self.assertEqual((e["basis"], e["samples"], e["seconds"]), ("own_scaled", 1, round(2 * E.song_cost(120), 1)))
        self.assertTrue(e["low"] < e["seconds"] < e["high"])


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.ledger = Ledger(self.root / "out")
        self.addCleanup(self.ledger.close)
        self.chat = FakeChat()
        comp = lambda s: types.SimpleNamespace(state=s, external=False)
        state = {"ledger": self.ledger, "llm": types.SimpleNamespace(chat=self.chat),
                 "sched": types.SimpleNamespace(total_mib=8188, mode="exclusive", comps={"h3": comp("ready"), "h3image": comp("stopped"), "ace": comp("ready")}),
                 "monitor": types.SimpleNamespace(snapshot=lambda: {"gpu": {"name": "NVIDIA GeForce RTX 4060 Laptop GPU", "total_mib": 8188}})}
        for k, v in state.items():
            old = getattr(main.app.state, k, None)
            setattr(main.app.state, k, v)
            self.addCleanup(setattr, main.app.state, k, old)
        for name, value in (("settings", make_cfg(self.root)), ("edition", mock.Mock(wraps=main.edition, engine=lambda kind, cfg=None: {"image": "h3image", "music": "ace"}[kind]))):
            p = mock.patch.object(main, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def sizes(self, **body):
        r = self.client.post("/api/plan/sizes", json=body, headers={"Accept-Language": "en"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotRegex(json.dumps(r.json(), ensure_ascii=False), JA)
        return r.json()

    def past(self, kind, tab, took, params=None, **rec):
        """できあがった 1 本の記録を足す(新しい順)。"""
        if not hasattr(self, "rows"):
            self.rows = []
            p = mock.patch.object(self.ledger, "list_outputs", lambda kind=None, tab=None, limit=60: [r for r in self.rows if (r["kind"], r["tab"]) == (kind, tab)][:limit])
            p.start()
            self.addCleanup(p.stop)
        self.rows.insert(0, {"kind": kind, "tab": tab, **rec, "params": {**(params or {}), "result": {"generation_seconds": took}}})

    def test_plan(self):
        for kind in K.KINDS:
            self.chat.replies[:] = [answer(kind), "だめ"]
            ask = lambda: self.client.post("/api/plan", json={"kind": kind, "wish": "海"}, headers={"Accept-Language": "en"})
            self.assertEqual(ask().json()["text"], ANSWERS[kind][K.TEXT[kind]])
            r = ask()
            self.assertEqual(r.status_code, 400)
            self.assertNotRegex(r.json()["detail"], JA)
        self.assertEqual(self.client.post("/api/plan", json={"kind": "podcast", "wish": "海"}).status_code, 422)
        self.chat.replies[:] = [answer("short", seconds_words="20秒", seconds=20), answer("music", seconds_words="20秒", seconds=20)]
        for kind in ("short", "music"):
            note = self.client.post("/api/plan", json={"kind": kind, "wish": "20秒の海"}, headers={"Accept-Language": "en"}).json()["note"]
            self.assertTrue(note)
            self.assertNotRegex(note, JA)

    def test_image_prompt(self):
        self.chat.replies[:] = ["A cat."]
        self.assertEqual(self.client.post("/api/plan/prompt", json={"kind": "image", "scene": "猫"}).json(), {"prompt": "A cat."})
        self.assertIs(self.chat.calls[0].system, K.IMAGE_PROMPT_SYSTEM)

    def test_image_and_song_times_come_from_this_pc(self):
        self.assertEqual({s["estimate"]["basis"] for s in self.sizes(kind="image", shape="portrait")["sizes"]}, {"none"})
        self.assertEqual(self.sizes(kind="music", seconds=60)["estimate"]["basis"], "none")
        self.past("image", "image", 20.0, {"references": ["a"]}, width=1024, height=1024)          # 編集は混ぜない
        self.assertEqual(self.sizes(kind="image")["sizes"][1]["estimate"]["basis"], "none")
        self.past("image", "image", 12.0, width=1024, height=1024)
        s = self.sizes(kind="image")["sizes"][1]
        self.assertEqual((s["width"], s["estimate"]["seconds"], s["estimate"]["loaded"]), (1024, 12.0, False))
        self.past("audio", "music", 100.0, {"steps": 50}, duration_s=60)
        self.past("audio", "music", 30.0, {"steps": 8}, duration_s=60)
        for steps, want in ((50, 100.0), (8, 30.0)):
            e = self.sizes(kind="music", seconds=60, steps=steps)["estimate"]
            self.assertEqual((e["seconds"], e["loaded"]), (want, True))
        self.assertGreater(self.sizes(kind="music", seconds=60, steps=8, count=4)["estimate"]["seconds"], 40)
        self.assertEqual(self.sizes(kind="music")["estimate"]["basis"], "none")                   # 曲長が自動

    def test_project_times(self):
        for kind, mode, images in (("mv", "ref2va", 1), ("short", "t2va", 0)):
            js = self.sizes(kind=kind, aspect="9:16", seconds=60, mode=mode, images=images)
            self.assertEqual(js["scenes"], E.scene_count(kind, 60))
            for s in js["sizes"]:
                one = self.client.post("/api/estimate", json={"mode": mode, "width": s["width"], "height": s["height"], "seconds": max(E.MIN_SECONDS, 60 / js["scenes"]), "images": images}).json()
                self.assertEqual(s["estimate"], E.project(one, js["scenes"]))
            js = self.sizes(kind=kind, aspect="9:16")
            self.assertEqual((js["scenes"], {s["estimate"]["basis"] for s in js["sizes"]}), (0, {"none"}))
        for bad in ({"aspect": "2:1"}, {"seconds": 4000}, {"min_s": 2}):
            self.assertEqual(self.client.post("/api/plan/sizes", json={"kind": "mv", **bad}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
