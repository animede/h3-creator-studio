# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""人のいない縦長のシーンを「1 つの物に近づいて写す文」にする(studio/closeview.py と、ショート動画の台本・やり直しへの組み込み)。"""
import json
import types
import unittest

from studio import closeview as C, i18n, mv, shortscript as S
from studio.handlers import short as sh
from studio.llm import LlmError
from tests.test_short import ShortBase
from tests.test_short_handlers import HandlerBase


def answer(*views, camera="camera holds static", shot="close-up at eye level", light="in orange evening light", sound="soft waves"):
    return json.dumps({"views": [dict(zip(("subject", "behind", "motion"), v)) for v in views], "camera": camera, "shot": shot, "light": light, "sound": sound})


BOW = ("The bow of a fishing boat", "a weathered shed", "ropes sway gently")
LAMP = ("A lamp on a wooden post", "old stone houses", "the light flickers")
HALL = "A wide hall at dusk."
CRATE = ("A stack of crates on the quay", "a brick wall", "minimal motion")


class Chat:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    async def __call__(self, system, user, max_tokens=0, temperature=0, sampling=None):
        self.calls.append((system, user, sampling))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class RewriteTest(unittest.IsolatedAsyncioTestCase):
    async def rewrite(self, *replies, **kw):
        self.chat = Chat(*replies)
        return await C.rewrite(self.chat, kw.pop("note", "A wide harbor at dusk."), **kw)

    async def test_one_sentence_in_the_order_that_stays_upright(self):
        text, thing = await self.rewrite(answer(BOW, LAMP, CRATE), summary="船が帰る")
        self.assertEqual((text, thing), ("The bow of a fishing boat, camera holds static, ropes sway gently, close-up at eye level, "
                                         "a weathered shed right behind it in orange evening light, soft waves.", "The bow"))
        self.assertEqual(self.chat.calls[0][1], "What happens: 船が帰る\nA wide harbor at dusk.")
        self.assertEqual(self.chat.calls[0][2]["response_format"]["json_schema"]["schema"], C.SCHEMA)
        self.assertNotIn("soft waves", (await self.rewrite(answer(BOW), sound=False))[0])       # 音を差し替える制作では、音を書かない

    async def test_flat_things_and_whole_places_are_passed_over(self):
        for bad in ("Wet dark wooden dock plank", "Calm water reflecting the sky", "The harbor at dawn", "Dark boat silhouette against grey", "Moss-covered flagstone path",
                    "Patch of pale light", "Water texture showing sun glint", "Small wave breaking near the edge", "Cobblestone edge dusted with snow",
                    "Dark fishing boat hull", "Two small boats moored at the quay", "Wooden fishing boat side near the waterline", "Wet grey pebble"):
            self.assertEqual((await self.rewrite(answer((bad, "a tall wall", "x"), LAMP), note=HALL))[1], "A lamp", bad)
        flat = answer(("The sea", "", ""), ("A long road", "", ""))
        self.assertEqual((await self.rewrite(flat, answer(LAMP), note=HALL))[1], "A lamp")                    # 使える案が無ければ、もう一度だけ聞く
        self.assertEqual((await self.rewrite(flat, flat, answer(LAMP), note=HALL), len(self.chat.calls)), (("", ""), 2))
        for good in ("The bow of a boat on the water", "A lamp near the beach", "A bell hanging over the road", "Deck railing with ropes", "Street awning"):       # 名前は前置詞の前だけを見る
            self.assertEqual((await self.rewrite(answer((good, "a tall wall", "x")), note=HALL))[1], C._head(good), good)

    async def test_waterside_scenes_use_only_upright_things(self):
        net, pebble = ("A coiled fishing net", "a brick wall", "x"), ("Small beige pebble pile", "", "")
        self.assertEqual((await self.rewrite(answer(net, pebble, BOW)))[1], "The bow")               # 1 つ目の案でも、縦に立つ物が先
        self.assertEqual((await self.rewrite(answer(net, pebble), answer(LAMP)))[1], "A lamp")        # 無ければ、もう一度だけ聞く
        text, thing = await self.rewrite(answer(net), answer(pebble))
        self.assertEqual((text, thing), ("A weathered wooden mooring post, camera holds static, close-up at eye level, an old stone wall right behind it "
                                         "in orange evening light, soft waves.", "A weathered wooden mooring post"))
        self.assertEqual((await self.rewrite(answer(net), answer(pebble), used=["mooring post"]))[1], "An old iron lamp")
        self.assertEqual(await self.rewrite(answer(net, light=""), answer(net, light="")), ("", ""))       # 光の答えも無いときは、時刻が変わるので使わない
        self.assertEqual((await self.rewrite(answer(net), note=HALL))[1], "A coiled fishing net")     # 水辺でなければ、ほかの物も使う
        for thing in C.WATERSIDE:
            self.assertFalse(C.open_water(thing), thing)       # 海や岸を思わせる語は入れない
            self.assertTrue(C._TALL.search(thing) and not C.flat(thing), thing)

    async def test_something_solid_always_stands_behind_waterside_things(self):
        """後ろを書かないと、空いた所に海と水平線が描かれて倒れた。"""
        for note, behind, want in (("A wide harbor at dusk.", "the sea", "an old stone wall"), ("A lake at dawn.", "", "a dense wall of tall dark trees"),
                                   ("Mist over the river.", "distant ships", "a dense wall of tall dark trees"), ("A wide harbor at dusk.", "a weathered shed", "a weathered shed")):
            text, _ = await self.rewrite(answer((BOW[0], behind, "water laps against it")), note=note)
            self.assertIn(f", {want} right behind it in orange evening light, ", text)
            self.assertNotIn("water", text)       # 水の動きも書かない(音は残す)
        self.assertNotIn("wall", (await self.rewrite(answer((BOW[0], "", "")), note=HALL))[0])

    def test_waterside_scenes_are_found(self):
        for text in ("Calm misty seawater below the sky.", "The lake is still.", "Fishing boats leave the harbour.", "Stalls along the river.", "The wooden pier at dawn.", "light on the water's surface"):
            self.assertTrue(C.open_water(text), text)
        for text in ("Paper lanterns glow along the shrine path.", "Snow falls on the platform.", "Steam rises from a coffee cup.", "Water drips from the eaves.", "A season of rain.", "", None):
            self.assertFalse(C.open_water(text), text)

    async def test_water_or_far_things_behind_are_dropped(self):
        for behind in ("the sea", "a distant lighthouse", "calm water under the sky", "another fishing boat"):
            text, _ = await self.rewrite(answer((BOW[0], behind, "")), note=HALL)
            self.assertEqual(text, "The bow of a fishing boat, camera holds static, close-up at eye level, in orange evening light, soft waves.", behind)
        self.assertEqual((await self.rewrite(answer((BOW[0], "the sea", ""), LAMP)))[1], "A lamp")       # 後ろまで使える案を先に

    async def test_things_of_other_scenes_are_not_repeated(self):
        self.assertEqual((await self.rewrite(answer(BOW, LAMP, CRATE), used=["a red lamp", "", "The bow"]))[1], "A stack")
        self.assertEqual((await self.rewrite(answer(BOW, LAMP), used=["bow", "lamp"]))[1], "The bow")       # 全部使っていれば、いちばんの案
        self.assertNotIn("lamp", self.chat.calls[0][1])       # LLM には見せない(見せると、同じ物ばかり選んだ)

    async def test_camera_and_shot_stay_safe(self):
        text, _ = await self.rewrite(answer(BOW, camera="camera tracks smoothly alongside", shot="wide shot"))
        self.assertIn("camera holds static, ropes sway gently, close-up at eye level", text)
        self.assertIn("camera pushes in slowly", (await self.rewrite(answer(BOW, camera="slow dolly forward")))[0])

    async def test_missing_words_and_broken_answers(self):
        text, _ = await self.rewrite(answer((BOW[0], "a weathered shed behind the bow", "no motion"), sound="silence"))
        self.assertEqual(text, "The bow of a fishing boat, camera holds static, close-up at eye level, a weathered shed right behind it in orange evening light.")
        for bad in ("", "not json", "[]", "{}", '{"views": 3}', '{"views": [1, null]}'):
            self.assertEqual(await self.rewrite(bad, bad), ("", ""), bad)


def item(i, prompt="A wide view of the harbor", **kw):
    return {"index": i, "emotion": "", "place": "", "refs": [], "shot": "", "camera": "", "prompt": f"{prompt} {i}", **kw}


class ScenarioTest(unittest.IsolatedAsyncioTestCase):
    async def gen(self, *replies, frame="portrait", timeline="free", roles=(), n=1):
        self.chat = Chat(*replies)
        scenes = [{"index": i, "start": (i - 1) * 8.0, "end": i * 8.0, "duration": 8.0, "summary": f"要約{i}"} for i in range(1, n + 1)]
        return (await S.generate_scenario(self.chat, scenes, {}, {}, ["x"] * len(roles), timeline=timeline, frame=frame, background_text="auto", roles=list(roles)))["scenes"]

    async def test_portrait_waterside_scenes_become_close_views(self):
        one, two = await self.gen(json.dumps([item(1), item(2)]), answer(BOW, LAMP), answer(BOW, LAMP), n=2)
        self.assertEqual((one["focus"], two["focus"]), ("The bow", "A lamp"))       # 前のシーンの物は選ばない
        self.assertEqual(one["wide_direction"], "A wide view of the harbor 1")
        self.assertTrue(one["direction"].startswith("The bow of a fishing boat, camera holds static"))
        self.assertIn(one["direction"], one["prompt"])
        self.assertNotIn("wide view", one["prompt"])
        self.assertIn(S.NO_PEOPLE_TEXT, one["prompt"])
        self.assertIn("要約2", self.chat.calls[2][1])

    async def test_scenes_away_from_water_keep_the_wide_view(self):
        one, two = await self.gen(json.dumps([item(1, "Fireworks open over a shrine"), item(2)]), answer(BOW), n=2)       # LLM に聞くのは水辺の 1 つだけ
        self.assertNotIn("focus", one)
        self.assertIn("Fireworks open over a shrine 1", one["prompt"])
        self.assertEqual((two["focus"], len(self.chat.calls)), ("The bow", 2))

    async def test_other_scenes_are_left_alone(self):
        for kw in ({"frame": "landscape"}, {"frame": "square"}, {"roles": ["person"], "timeline": "music"}):
            (s,) = await self.gen(json.dumps([item(1)]), **kw)
            self.assertNotIn("focus", s)
            self.assertIn("A wide view of the harbor 1", s["prompt"])
        (s,) = await self.gen(json.dumps([item(1, refs=[0])]), roles=["scenery"])       # 景色の参照画像を使うシーンは、その場所を写す
        self.assertNotIn("focus", s)
        (s,) = await self.gen(json.dumps([item(1, no_person=True)]), answer(BOW), roles=["person"], timeline="music")       # 人物のいる作品の、景色だけのシーン
        self.assertEqual(s["focus"], "The bow")
        self.assertNotIn("soft waves", s["prompt"])

    async def test_a_failure_keeps_the_first_text(self):
        for replies in ((LlmError("だめ"),), ("{}", "{}")):
            (s,) = await self.gen(json.dumps([item(1)]), *replies)
            self.assertNotIn("focus", s)
            self.assertIn("A wide view of the harbor 1", s["prompt"])


class RetryTest(ShortBase):
    async def done(self, turned=(1,), refs=(), direction="A wide harbor.", **kw):
        self.start()
        self.director.scene_check = types.SimpleNamespace(start=lambda pid: None, view=lambda pid: {"running": False, "missing": "", "error": ""})
        pid = self.create("free", **{"aspect": "9:16", "check_turned": True, **kw})["id"]
        await self.until_state(pid, "completed")
        self.ledger.update_mv_project(pid, scene_patches={i: {"direction": direction, "refs": list(refs), "turned": i in turned} for i in (1, 2, 3)})
        return pid

    def scene(self, pid, i=1):
        return self.ledger.get_mv_project(pid)["scenes"][i - 1]

    async def test_a_turned_scene_is_rewritten_when_retried(self):
        pid = await self.done()
        self.assertTrue(self.director.view(pid)["turn_check"]["reclose"])
        self.director.retry_scene(pid, 1, render=False)
        self.assertTrue(self.scene(pid)["reclose"])
        self.assertFalse(self.director.view(pid)["turn_check"]["reclose"])       # もう横倒しの札は無い
        self.director.retry_scene(pid, 2, render=False)                          # 横倒しでないシーンは、いままでどおりシードだけ
        self.assertFalse(self.scene(pid, 2)["reclose"])

    async def test_the_text_is_rewritten_before_the_engine_is_used(self):
        pid = await self.done(turned=(1, 2))
        before = len(self.jobs())
        self.director.retry_scene(pid, 1)                                        # すぐ書き直しが始まる
        self.director.retry_scene(pid, 2)
        self.director.retry_scene(pid, 2)                                        # 待っている間にもう一度押しても、書き直しは残る
        await self.until_state(pid, "completed")
        self.assertEqual([(j.kind, j.params.get("scene")) for j in self.jobs()[before:]],
                         [("short.close", 1), ("short.close", 2), ("short.scene", 1), ("short.scene", 2), ("short.assemble", None)])
        self.assertEqual([self.scene(pid, i)["direction"] for i in (1, 2, 3)], ["close 1", "close 2", "A wide harbor."])

    async def test_what_the_person_wrote_is_kept(self):
        pid = await self.done(turned=(1, 2, 3))
        self.ledger.update_mv_project(pid, scene_patches={i: {"wide_direction": "old", "focus": "The bow"} for i in (1, 2, 3)})
        self.director.retry_scene(pid, 1, prompt="my own prompt", render=False)
        self.director.retry_scene(pid, 2, direction="A lamp swings.", render=False)
        self.director.retry_scene(pid, 3, seed=7, render=False)                  # シードを決めたら、その文のまま
        self.assertEqual([self.scene(pid, i)["reclose"] for i in (1, 2, 3)], [False] * 3)
        self.assertEqual([(self.scene(pid, i)["wide_direction"], self.scene(pid, i)["focus"]) for i in (1, 2, 3)], [("", ""), ("", ""), ("old", "The bow")])

    async def test_not_for_people_pictures_or_other_shapes(self):
        for kw in ({"refs": (0,)}, {"direction": ""}, {"aspect": "16:9"}):
            pid = await self.done(**kw)
            self.director.retry_scene(pid, 1, render=False)
            self.assertFalse(self.scene(pid)["reclose"], kw)
        self.assertFalse(self.mv_director.recloses({"params": {"width": 9, "height": 16}}, {"turned": True, "direction": "x"}))

    async def test_an_old_take_brings_its_own_text_back(self):
        pid = await self.done()
        (self.director.work(pid) / mv.scene_clip_name(1)).write_bytes(b"clip")
        self.director.retry_scene(pid, 1, render=False)
        self.ledger.update_mv_project(pid, scene_patches={1: {"direction": "The bow, close-up.", "focus": "The bow", "wide_direction": "A wide harbor."}})
        self.director.select_take(pid, 1, self.scene(pid)["takes"][0]["id"])
        s = self.scene(pid)
        self.assertEqual((s["direction"], s["focus"], s["reclose"], s["turned"]), ("A wide harbor.", None, False, None))


class CloseJobTest(HandlerBase):
    async def run_close(self, reply, **scene):
        self.project("free", aspect="9:16")
        scenes = self.scenes("free")
        for s in scenes:
            s.update(direction=f"A wide harbor {s['index']}.", focus="A lamp" if s["index"] == 3 else "")
        scenes[1].update({"reclose": True, **scene})
        self.ledger.update_mv_project("proj1", scenes=scenes)
        self.work().mkdir(parents=True, exist_ok=True)
        self.chat = reply if callable(reply) else Chat(reply)
        await sh.run_close(self.job("short.close", scene=2), self.ctx())
        self.assertEqual(self.h3.posts, [])
        return self.proj()["scenes"][1]

    async def test_the_text_is_rewritten(self):
        s = await self.run_close(answer(LAMP, BOW))
        self.assertEqual((s["focus"], s["wide_direction"], s["reclose"], s["status"]), ("The bow", "A wide harbor 2.", False, "pending"))       # シーン 3 のランプは選ばない
        self.assertIn("The bow of a fishing boat, camera holds static", s["prompt"])
        self.assertIn("A wide harbor 2.", self.chat.calls[0][1])

    async def test_the_second_time_starts_from_the_first_text_and_another_thing(self):
        s = await self.run_close(answer(BOW, CRATE), direction="The bow, close-up.", focus="The bow", wide_direction="The first harbor.")
        self.assertIn("The first harbor.", self.chat.calls[0][1])
        self.assertEqual((s["focus"], s["wide_direction"]), ("A stack", "The first harbor."))

    async def test_without_an_answer_only_the_seed_changes(self):
        s = await self.run_close(LlmError("だめ"))
        self.assertEqual((s["prompt"], s["reclose"], s["direction"], s["status"]), ("prompt 2", False, "A wide harbor 2.", "pending"))

    async def test_a_text_written_meanwhile_is_not_overwritten(self):
        async def slow(*a, **kw):
            self.ledger.update_mv_project("proj1", scene_patches={2: {"reclose": False, "direction": "my own", "prompt": "my own prompt"}})
            return answer(BOW)
        s = await self.run_close(slow)
        self.assertEqual((s["direction"], s["prompt"], s.get("focus")), ("my own", "my own prompt", ""))

    def test_the_message_has_english(self):
        for ja, en in (("シーン 2 / 3: 倒れにくい文に書き直しています", "Scene 2 / 3: Rewriting the prompt so that it stays upright"),
                       ("文の書き直しに失敗しました", "rewriting the prompt failed"), ("横倒しだったシーンの文を書き直します", "Rewriting the prompt of the scene that was on its side")):
            self.assertEqual(i18n.tr(ja, "en"), en)


if __name__ == "__main__":
    unittest.main()
