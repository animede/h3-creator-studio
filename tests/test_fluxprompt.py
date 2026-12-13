# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ライト版の画像タブのプロンプト強化(studio/fluxprompt.py): 要求の組み立て・システムプロンプトの取得と写し・書き直しの結果の検査。
ネットワークも LLM も使わない(取得は差し替え、LLM は偽物)。"""
import base64
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from studio import fluxprompt
from studio.config import REPO_ROOT, Settings
from studio.llm import LlmError

GOOD = {"t2i": "T2I SYSTEM", "i2i": "I2I SYSTEM", "t2i_bbox": "x", "i2i_bbox": "y"}


def png(path: Path, size=(64, 48), mode="RGB") -> Path:
    Image.new(mode, size, (200, 30, 30) if mode == "RGB" else (200, 30, 30, 0)).save(path, "PNG")
    return path


def decode(part: dict) -> Image.Image:
    url = part["image_url"]["url"]
    head, _, b64 = url.partition(",")
    assert head == "data:image/jpeg;base64"
    return Image.open(io.BytesIO(base64.b64decode(b64)))


class BuildMessagesTest(unittest.TestCase):
    def test_t2i_is_plain_text_with_the_canvas_line(self):
        system, user = fluxprompt.build_messages("t2i", " 猫 ", width=1344, height=768, prompts=GOOD)
        self.assertEqual((system, user), ("T2I SYSTEM", "TARGET CANVAS: 1344:768\n猫"))

    def test_t2i_without_a_size_has_no_canvas_line(self):
        for w, h in ((None, None), (1024, None), (0, 0)):
            self.assertEqual(fluxprompt.build_messages("t2i", "猫", width=w, height=h, prompts=GOOD)[1], "猫")

    def test_i2i_puts_the_text_before_the_images(self):
        imgs = [Image.new("RGB", (100, 80)), Image.new("RGB", (100, 80))]
        system, user = fluxprompt.build_messages("i2i", "赤くして", imgs, width=1024, height=1024, prompts=GOOD)
        self.assertEqual(system, "I2I SYSTEM")
        self.assertEqual([p["type"] for p in user], ["text", "image_url", "image_url"])
        self.assertEqual(user[0]["text"], "User request: 赤くして")        # i2i には CANVAS の行を付けない

    def test_reference_size_budget_by_count(self):
        # 1 枚 1MP、2 枚 724² 以内、3 枚以上 512² 以内。32 の倍数。小さな画像は(32 の倍数に丸めるだけで)大きくしない
        for n, cap in ((1, 1024 * 1024), (2, 724 * 724), (3, 512 * 512), (5, 512 * 512)):
            w, h = fluxprompt.reference_size(2000, 1500, n)
            self.assertLessEqual(w * h, cap)
            self.assertEqual((w % 32, h % 32), (0, 0))
            self.assertGreater(w * h, cap * 0.8)
        self.assertEqual(fluxprompt.reference_size(64, 48, 1), (64, 64))      # 小さな画像は 32 の倍数に丸めるだけ
        self.assertEqual(fluxprompt.reference_size(100, 100, 3), (96, 96))

    def test_image_parts_follow_the_budget_and_are_jpeg(self):
        big = Image.new("RGB", (2000, 1500))
        for n, cap in ((1, 1024 * 1024), (2, 724 * 724), (3, 512 * 512)):
            _, user = fluxprompt.build_messages("i2i", "x", [big] * n, prompts=GOOD)
            self.assertEqual(len(user), n + 1)
            for part in user[1:]:
                im = decode(part)
                self.assertEqual(im.format, "JPEG")
                self.assertLessEqual(im.width * im.height, cap)

    def test_transparent_images_are_flattened_onto_white(self):
        part = fluxprompt.image_part(Image.new("RGBA", (64, 64), (255, 0, 0, 0)))
        px = decode(part).convert("RGB").getpixel((10, 10))
        self.assertTrue(all(v > 240 for v in px), px)

    def test_bytes_are_accepted(self):
        buf = io.BytesIO()
        Image.new("RGB", (40, 40)).save(buf, "PNG")
        self.assertEqual(decode(fluxprompt.image_part(buf.getvalue())).format, "JPEG")

    def test_missing_official_prompt_falls_back_to_the_builtin_one(self):
        self.assertEqual(fluxprompt.build_messages("t2i", "猫", prompts={})[0], fluxprompt.FALLBACK_SYSTEM)
        self.assertEqual(fluxprompt.build_messages("t2i", "猫", prompts={"t2i": "  "})[0], fluxprompt.FALLBACK_SYSTEM)
        system, user = fluxprompt.build_messages("i2i", "猫", [Image.new("RGB", (32, 32))])
        self.assertEqual((system, user[0]), (fluxprompt.FALLBACK_SYSTEM, {"type": "text", "text": "User request: 猫"}))

    def test_unknown_mode(self):
        with self.assertRaises(ValueError):
            fluxprompt.build_messages("t2i_bbox", "x")


class SystemPromptsTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.cfg = Settings({"llm": {"tools_dir": str(self.root / "tools")}}, self.root)
        self.urls = []

    def fetch_ok(self, url):
        self.urls.append(url)
        return json.dumps(GOOD)

    def test_cache_path_is_under_the_llm_tools_dir(self):
        self.assertEqual(fluxprompt.cache_path(self.cfg), self.root / "tools" / "flux3" / "pup_prompts_external_vlm.json")

    def test_fetch_once_then_read_the_cache(self):
        self.assertEqual(fluxprompt.system_prompts(self.cfg, self.fetch_ok), GOOD)
        self.assertEqual(self.urls, [fluxprompt.PROMPTS_URL])
        self.assertEqual(json.loads(fluxprompt.cache_path(self.cfg).read_text(encoding="utf-8")), GOOD)
        self.assertEqual([p.name for p in fluxprompt.cache_path(self.cfg).parent.iterdir()], ["pup_prompts_external_vlm.json"])   # 作りかけは残らない
        self.assertEqual(fluxprompt.system_prompts(self.cfg, self.fail), GOOD)         # 2 回目は取りに行かない

    def fail(self, url):
        self.urls.append(url)
        raise AssertionError("取りに行かないはず")

    def test_pinned_url(self):
        self.assertRegex(fluxprompt.PROMPTS_URL, r"^https://raw\.githubusercontent\.com/black-forest-labs/flux-3-image-klein/[0-9a-f]{40}/src/flux3/pup_prompts_external_vlm\.json$")

    def test_bad_answers_give_empty_and_leave_nothing_then_retry(self):
        bads = ["not json", "[]", json.dumps({"t2i": "x"}), json.dumps({"t2i": "x", "i2i": ""}), json.dumps({"t2i": 1, "i2i": "y"})]
        for text in bads:
            self.assertEqual(fluxprompt.system_prompts(self.cfg, lambda url, text=text: text), {}, text)
            self.assertFalse(fluxprompt.cache_path(self.cfg).exists(), text)
        import httpx

        def boom(url):
            raise httpx.ConnectError("offline")
        self.assertEqual(fluxprompt.system_prompts(self.cfg, boom), {})
        self.assertFalse(fluxprompt.cache_path(self.cfg).parent.exists() and any(fluxprompt.cache_path(self.cfg).parent.iterdir()))
        self.assertEqual(fluxprompt.system_prompts(self.cfg, self.fetch_ok), GOOD)     # 次の呼び出しで取り直す

    def test_a_broken_cache_is_fetched_again(self):
        p = fluxprompt.cache_path(self.cfg)
        p.parent.mkdir(parents=True)
        p.write_text("{broken", encoding="utf-8")
        self.assertEqual(fluxprompt.system_prompts(self.cfg, self.fetch_ok), GOOD)
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")), GOOD)


class FakeLlm:
    def __init__(self, answer="A detailed caption.", error=None):
        self.answer, self.error, self.calls = answer, error, []

    async def chat(self, system, user, max_tokens=2000, temperature=0.8, sampling=None):
        self.calls.append(("chat", system, user, max_tokens, temperature, sampling))
        if self.error:
            raise self.error
        return self.answer

    async def chat_parts(self, system, parts, max_tokens=2000, temperature=0.0, sampling=None):
        self.calls.append(("parts", system, parts, max_tokens, temperature, sampling))
        if self.error:
            raise self.error
        return self.answer


class EnhanceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.root = Path(self._t.name)
        self.cfg = Settings({"llm": {"tools_dir": str(self.root / "tools")}}, self.root)

    async def test_t2i_uses_plain_chat_with_the_official_sampling(self):
        llm = FakeLlm()
        out = await fluxprompt.enhance(llm, self.cfg, "猫", [], 1024, 768, fetch=lambda u: json.dumps(GOOD))
        self.assertEqual(out, {"text": "A detailed caption.", "fallback": False})
        (kind, system, user, max_tokens, temperature, sampling), = llm.calls
        self.assertEqual((kind, system, user, max_tokens, temperature), ("chat", "T2I SYSTEM", "TARGET CANVAS: 1024:768\n猫", 3584, 0.0))
        self.assertEqual(sampling, {"top_k": 20, "repeat_penalty": 1.0, "presence_penalty": 1.5})

    async def test_i2i_sends_images_through_chat_parts(self):
        llm = FakeLlm()
        paths = [png(self.root / "a.png"), png(self.root / "b.png", mode="RGBA")]
        out = await fluxprompt.enhance(llm, self.cfg, "赤くして", paths, 1024, 1024, fetch=lambda u: json.dumps(GOOD))
        self.assertFalse(out["fallback"])
        (kind, system, parts, max_tokens, temperature, sampling), = llm.calls
        self.assertEqual((kind, system, max_tokens, temperature), ("parts", "I2I SYSTEM", 3584, 0.0))
        self.assertEqual([p["type"] for p in parts], ["text", "image_url", "image_url"])
        self.assertEqual(sampling["presence_penalty"], 0.0)

    async def test_fallback_flag_when_the_official_prompts_are_unavailable(self):
        llm = FakeLlm()
        out = await fluxprompt.enhance(llm, self.cfg, "猫", [], None, None, fetch=lambda u: "nope")
        self.assertEqual(out, {"text": "A detailed caption.", "fallback": True})
        self.assertEqual(llm.calls[0][1], fluxprompt.FALLBACK_SYSTEM)

    async def test_empty_and_oversized_answers_fail_with_a_reason(self):
        for answer in ("", "  \n"):
            with self.assertRaises(LlmError) as cm:
                await fluxprompt.enhance(FakeLlm(answer), self.cfg, "猫", [], None, None, fetch=lambda u: json.dumps(GOOD))
            self.assertIn("空", cm.exception.message)
        ok = "x" * fluxprompt.MAX_CHARS
        self.assertEqual((await fluxprompt.enhance(FakeLlm(ok), self.cfg, "猫", [], None, None, fetch=lambda u: json.dumps(GOOD)))["text"], ok)
        with self.assertRaises(LlmError) as cm:
            await fluxprompt.enhance(FakeLlm(ok + "x"), self.cfg, "猫", [], None, None, fetch=lambda u: json.dumps(GOOD))
        self.assertIn("長すぎ", cm.exception.message)
        self.assertIn(str(fluxprompt.MAX_CHARS), cm.exception.message)

    async def test_unreadable_reference_is_an_llm_error(self):
        bad = self.root / "bad.png"
        bad.write_bytes(b"not an image")
        with self.assertRaises(LlmError):
            await fluxprompt.enhance(FakeLlm(), self.cfg, "x", [bad], None, None, fetch=lambda u: json.dumps(GOOD))
        with self.assertRaises(LlmError):
            await fluxprompt.enhance(FakeLlm(), self.cfg, "x", [self.root / "missing.png"], None, None, fetch=lambda u: json.dumps(GOOD))

    async def test_llm_errors_pass_through(self):
        with self.assertRaises(LlmError) as cm:
            await fluxprompt.enhance(FakeLlm(error=LlmError("起動できません")), self.cfg, "猫", [], None, None, fetch=lambda u: json.dumps(GOOD))
        self.assertEqual(cm.exception.message, "起動できません")


class CachePathIgnoredTest(unittest.TestCase):
    def test_default_cache_path_is_inside_a_git_ignored_folder(self):
        cfg = Settings({}, REPO_ROOT)
        rel = fluxprompt.cache_path(cfg).relative_to(REPO_ROOT)
        ignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(rel.parts[0] + "/", ignore)             # components/ は git の管理外


class WebTest(unittest.TestCase):
    """画面側(node を使わず、ソースの約束だけを見る)。"""

    def read(self, name):
        return (REPO_ROOT / "web" / name).read_text(encoding="utf-8")

    def test_image_tab_sends_its_size_with_the_enhance_request(self):
        m = re.search(r'wireEnhance\(\{ tab: "image".*?body: \(\) => \(\{(.*?)\}\)', self.read("image.js"), re.S)
        self.assertIsNotNone(m)
        self.assertIn('width: Math.round(+im("w").value) || null', m.group(1))      # 整数か null(小数や空欄で 422 にしない)
        self.assertIn('height: Math.round(+im("h").value) || null', m.group(1))

    def test_note_from_the_server_is_shown_next_to_the_suggested_size(self):
        js = self.read("jobs.js")
        self.assertIn("js.note", js)
        self.assertIn("推奨サイズ", js)

    def test_flux_tooltip_is_applied_for_sdcpp_and_translated(self):
        tip = "FLUX 3 向けの詳しいキャプションに書き直します(管理役の LLM を使います。初回は公式のシステムプロンプトを取得します)"
        app = self.read("app.js")
        self.assertIn('engines.image === "sdcpp"', app)
        self.assertIn(tip, app)
        self.assertIn(f'"{tip}":', self.read("i18n.js"))


if __name__ == "__main__":
    unittest.main()
