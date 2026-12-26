# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""MCP サーバ(agent/server.py): 道具の一覧、スタジオの API への呼び方、断られたときの文、ファイルの場所。スタジオは偽物(MockTransport)。
MCP の部品(mcp)は MCP を使う人だけが入れる(agent/requirements.txt)ので、入っていなければ全部飛ばす。"""
import asyncio
import base64
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import importlib.util

import httpx

if importlib.util.find_spec("mcp") is None:
    raise unittest.SkipTest("mcp が入っていない(MCP を使う人だけが agent/requirements.txt から入れる)")

import mcp  # noqa: E402

from agent import server as ms  # noqa: E402
from studio import mvscript  # noqa: E402


class FakeStudio:
    """呼ばれた (method, path, body) を覚え、routes の値(関数なら呼んだ結果)を返す。"""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content
        if request.headers.get("content-type", "").startswith("application/json") and body:
            body = json.loads(body)
        self.calls.append((request.method, request.url.path, body, dict(request.url.params)))
        r = self.routes.get((request.method, request.url.path))
        if r is None:
            return httpx.Response(404, json={"detail": "Not Found"})
        r = r(request) if callable(r) else r
        return r if isinstance(r, httpx.Response) else httpx.Response(200, json=r)


class McpServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        patches = [mock.patch.object(ms, "OUTPUTS_DIR", self.tmp), mock.patch.object(ms, "POLL_S", 0)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def use(self, routes=None, transport=None):
        self.studio = FakeStudio(routes or {})
        c = ms.StudioClient(base_url="http://studio:8700/", lang="en", transport=transport or httpx.MockTransport(self.studio))
        p = mock.patch.object(ms, "client", c)
        p.start()
        self.addCleanup(p.stop)
        return c

    def run_tool(self, name, args):
        async def go():
            async with mcp.Client(ms.build_server()) as c:
                return await c.call_tool(name, args)
        return asyncio.run(go())

    def test_tools_listed_with_instructions(self):
        server = ms.build_server()
        tools = asyncio.run(server.list_tools())
        self.assertEqual([t.name for t in tools], [f.__name__ for f in ms.TOOLS])
        self.assertEqual(len(tools), 31)
        self.assertTrue(all(t.description for t in tools))
        self.assertIn("retry_scene", server.instructions)
        gen = next(t for t in tools if t.name == "generate_image")
        self.assertEqual(gen.input_schema["required"], ["prompt"])

    def test_style_is_limited_to_the_studio_styles(self):
        # 2026-12-21: 自由な文字列だったので、Gemma 4 E4B が style="photorealistic" を書き、studio が 400 で断った
        from studio import styles
        tools = asyncio.run(ms.build_server().list_tools())
        with_style = {t.name: t.input_schema["properties"]["style"] for t in tools if "style" in t.input_schema.get("properties", {})}
        self.assertEqual(sorted(with_style), ["create_music_video", "create_short_video", "generate_image", "generate_video"])
        for name, schema in with_style.items():
            self.assertEqual(schema["enum"], list(styles.STYLES), name)
            self.assertEqual(schema["default"], styles.STYLE_NONE, name)

    def test_not_running_message_reaches_agent(self):
        def refuse(request):
            raise httpx.ConnectError("refused")
        self.use(transport=httpx.MockTransport(refuse))
        r = self.run_tool("studio_status", {})
        self.assertTrue(r.is_error)
        self.assertIn("not running at http://studio:8700", r.content[0].text)

    def test_refusal_detail_reaches_agent(self):
        self.use({("POST", "/api/mv"): httpx.Response(400, json={"detail": "Song not found"})})
        r = self.run_tool("create_music_video", {"song_id": "nope", "image_id": "img"})
        self.assertTrue(r.is_error)
        self.assertIn("The studio refused (400): Song not found", r.content[0].text)

    def test_bad_arguments_explained(self):
        self.use()
        r = self.run_tool("control_project", {"project_id": "p1", "action": "explode"})
        self.assertTrue(r.is_error)
        self.assertIn('action must be "pause"', r.content[0].text)
        r = self.run_tool("get_project", {"project_id": "p1", "kind": "movie"})
        self.assertIn('kind must be "mv"', r.content[0].text)
        self.assertEqual(self.studio.calls, [])

    def test_generate_image_waits_and_returns_file_and_picture(self):
        from PIL import Image
        (self.tmp / "images").mkdir()
        Image.new("RGB", (1536, 1024), (200, 120, 40)).save(self.tmp / "images" / "a.png")
        polls = iter([{"id": "j1", "status": "running", "progress": 0.5},
                      {"id": "j1", "kind": "h3image.t2i", "status": "completed", "outputs": ["m1"]}])
        self.use({("POST", "/api/jobs"): {"id": "j1", "status": "queued"},
                  ("GET", "/api/jobs/j1"): lambda req: next(polls),
                  ("GET", "/api/gallery"): [{"id": "m1", "kind": "image", "url": "/outputs/images/a.png", "width": 768,
                                             "height": 768, "params": {"prompt": "a cafe"}}, {"id": "other", "url": "/x"}]})
        text, picture = asyncio.run(ms.generate_image("a cafe", width=768, height=768, seed=7))
        method, path, body, _ = self.studio.calls[0]
        self.assertEqual((method, path), ("POST", "/api/jobs"))
        self.assertEqual(body, {"tab": "image", "kind": "h3image.t2i",
                                "params": {"prompt": "a cafe", "width": 768, "height": 768, "style": "none", "seed": 7}})
        out = json.loads(text)
        self.assertEqual(out["status"], "completed")
        self.assertIsInstance(picture, ms.Image)                               # できた画像そのもの(縮小)も返す
        self.assertEqual(Image.open(io.BytesIO(picture.data)).size, (768, 512))
        self.assertEqual(out["outputs"], [{"id": "m1", "kind": "image", "width": 768, "height": 768, "prompt": "a cafe",
                                           "url": "http://studio:8700/outputs/images/a.png",
                                           "file": str(self.tmp / "images" / "a.png")}])

    def test_generate_image_with_references_edits(self):
        self.use({("POST", "/api/jobs"): {"id": "j2"}, ("GET", "/api/jobs/j2"): {"id": "j2", "status": "queued"}})
        out = asyncio.run(ms.generate_image("same person in rain", reference_ids=["i1", "i2"], steps=3, wait=False))
        body = self.studio.calls[0][2]
        self.assertEqual(body["kind"], "h3image.edit")
        self.assertEqual(body["params"]["references"], ["i1", "i2"])
        self.assertEqual(body["params"]["steps"], 3)
        self.assertEqual([json.loads(t) for t in out], [{"job_id": "j2", "status": "queued"}])      # wait=False は 1 回見るだけ

    def test_generate_video_modes(self):
        self.use({("POST", "/api/jobs"): {"id": "v1"}, ("GET", "/api/jobs/v1"): {"id": "v1", "status": "queued"},
                  ("GET", "/api/status"): {"gpu": {"total_mib": 48935}}, ("GET", "/api/gallery"): []})
        asyncio.run(ms.generate_video("A lighthouse at dawn", wait=False))
        asyncio.run(ms.generate_video("It ends at dusk", mode="fl2va", first_image_id="f1", seconds=8, resolution="1344x768", wait=False))
        asyncio.run(ms.generate_video("<Picture 1> sings with <Audio 1>", mode="REF2VA", reference_ids=["i1", "a1"], vocal_lock=True,
                                      seconds=0, seed=3, wait=False))
        posts = [c[2] for c in self.studio.calls if c[0] == "POST"]
        self.assertEqual(posts[0], {"tab": "video", "kind": "h3.t2va", "params": {"prompt": "A lighthouse at dawn", "seconds": 5, "style": "none"}})
        self.assertEqual(posts[1]["kind"], "h3.fl2va")
        self.assertEqual(posts[1]["params"], {"prompt": "It ends at dusk", "seconds": 8, "style": "none", "resolution": "1344x768",
                                              "first_image": "f1", "last_image": None})
        self.assertEqual(posts[2]["kind"], "h3.ref2va")
        self.assertEqual(posts[2]["params"], {"prompt": "<Picture 1> sings with <Audio 1>", "seconds": 0, "style": "none", "seed": 3,
                                              "references": ["i1", "a1"], "vocal_lock": True})

    def test_video_mode_is_inferred_from_the_images_given(self):
        """first_image_id だけ渡して mode を省いても fl2va に、reference_ids なら ref2va に(2026-12-05: 既定の t2va で最後のコマが捨てられた)。"""
        self.use({("POST", "/api/jobs"): {"id": "v1"}, ("GET", "/api/jobs/v1"): {"id": "v1", "status": "queued"},
                  ("GET", "/api/status"): {"gpu": {"total_mib": 48935}}, ("GET", "/api/gallery"): []})
        asyncio.run(ms.generate_video("walk on", first_image_id="f1", wait=False))
        asyncio.run(ms.generate_video("<Picture 1> walks", reference_ids=["i1"], wait=False))
        asyncio.run(ms.generate_video("rain", wait=False))
        kinds = [c[2]["kind"] for c in self.studio.calls if c[0] == "POST"]
        self.assertEqual(kinds, ["h3.fl2va", "h3.ref2va", "h3.t2va"])
        self.assertEqual([c[2] for c in self.studio.calls if c[0] == "POST"][0]["params"]["first_image"], "f1")

    def test_join_videos_posts_ids_in_order_and_returns_the_export_job(self):
        self.use({("POST", "/api/edit/join"): {"id": "e1", "state": {"clips": [{"id": "a"}, {"id": "b"}]}, "job": {"id": "j9", "kind": "edit.export", "status": "queued"}}})
        out = asyncio.run(ms.join_videos(["a", "b"], "つなぐ"))
        self.assertEqual(out, {"edit_id": "e1", "job_id": "j9", "status": "queued", "clips": 2})
        body = [c[2] for c in self.studio.calls if c[0] == "POST"][-1]
        self.assertEqual((body["ids"], body["name"]), (["a", "b"], "つなぐ"))

    def test_upscale_passes_the_method_and_the_strength_only_when_given(self):
        self.use({("POST", "/api/gallery/v9/upscale"): {"id": "u1", "method": "relayvsr", "scale": 2}})
        out = asyncio.run(ms.upscale_media("v9"))
        self.assertEqual((out["job_id"], out["status"]), ("u1", "queued"))
        asyncio.run(ms.upscale_media("v9", method="relayvsr", strength=0.0))
        self.assertEqual([c[2] for c in self.studio.calls if c[0] == "POST"],
                         [{"scale": 2, "method": "auto"}, {"scale": 2, "method": "relayvsr", "strength": 0.0}])
        from studio import upscale
        for method in upscale.METHODS:                      # 方式が増えたら、道具の説明にも足す
            self.assertIn(f'"{method}"', ms.upscale_media.__doc__)

    def test_extract_frame_posts_to_the_gallery_frame_endpoint(self):
        self.use({("POST", "/api/gallery/v9/frame"): {"id": "f1", "kind": "image", "tab": "video", "filename": "v9_4.96s.png", "width": 1344, "height": 768,
                                                      "url": "/outputs/image/frame_x.png", "params": {"source_id": "v9", "source_s": 4.958, "frame": True}}})
        out = asyncio.run(ms.extract_frame("v9"))
        self.assertEqual((out["id"], out["kind"]), ("f1", "image"))
        self.assertEqual([c[2] for c in self.studio.calls if c[0] == "POST"][-1], {})          # t 無し = 最後のコマ
        asyncio.run(ms.extract_frame("v9", t=2.5))
        self.assertEqual([c[2] for c in self.studio.calls if c[0] == "POST"][-1], {"t": 2.5})

    def test_video_resolution_follows_the_image_aspect_and_the_gpu(self):
        gallery = [{"id": "wide", "kind": "image", "width": 1920, "height": 1024}, {"id": "tall", "kind": "image", "width": 512, "height": 896},
                   {"id": "sq", "kind": "image", "width": 1000, "height": 900}]
        gpu = {"gpu": {"total_mib": 48935}}
        self.use({("POST", "/api/jobs"): {"id": "v1"}, ("GET", "/api/jobs/v1"): {"id": "v1", "status": "queued"}, ("GET", "/api/gallery"): gallery,
                  ("GET", "/api/status"): lambda r: gpu})
        def last():
            return [c[2] for c in self.studio.calls if c[0] == "POST"][-1]["params"].get("resolution")
        for image, expect in (("wide", "1024x576"), ("tall", "576x1024"), ("sq", "768x768")):
            asyncio.run(ms.generate_video("walk", mode="fl2va", first_image_id=image, wait=False))
            self.assertEqual(last(), expect, image)
        asyncio.run(ms.generate_video("<Picture 1> walks", mode="ref2va", reference_ids=["a1", "wide"], wait=False))
        self.assertEqual(last(), "1024x576")                                   # 参照でも画像の縦横比に合わせる
        asyncio.run(ms.generate_video("walk", mode="fl2va", first_image_id="wide", resolution="1920x1088", wait=False))
        self.assertEqual(last(), "1920x1088")                                  # 指定はそのまま(ユーザーの意思)
        gpu["gpu"]["total_mib"] = 12000
        asyncio.run(ms.generate_video("walk", mode="fl2va", first_image_id="wide", wait=False))
        self.assertEqual(last(), "768x448")                                    # 小さい GPU は fast
        asyncio.run(ms.generate_video("walk", mode="fl2va", first_image_id="missing", wait=False))
        self.assertIsNone(last())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg が要る")
    def test_finished_video_comes_back_as_frames(self):
        from PIL import Image
        self.make_clip(self.tmp / "video" / "v1.mp4")
        self.use({("POST", "/api/jobs"): {"id": "v1"},
                  ("GET", "/api/jobs/v1"): {"id": "v1", "kind": "h3.t2va", "status": "completed", "outputs": ["o1"]},
                  ("GET", "/api/gallery"): [{"id": "o1", "kind": "video", "url": "/outputs/video/v1.mp4", "duration_s": 2.0}]})
        r = self.run_tool("generate_video", {"prompt": "A lighthouse at dawn"})
        self.assertEqual([c.type for c in r.content], ["text", "image"])
        sheet = Image.open(io.BytesIO(base64.b64decode(r.content[1].data)))
        self.assertEqual(sheet.size, (4 * 288, ms.PREVIEW_LABEL_PX + 162))

    def test_preview_failures_do_not_fail_the_job(self):
        self.use({("GET", "/api/jobs/j1"): {"id": "j1", "status": "completed", "outputs": ["m1"]},
                  ("GET", "/api/gallery"): [{"id": "m1", "kind": "image", "url": "/outputs/gone.png"}]})     # この PC に無く、取ってきても 404
        out = asyncio.run(ms.get_job("j1"))
        self.assertEqual(len(out), 1)
        self.assertEqual(json.loads(out[0])["status"], "completed")

    def test_music_result_lists_the_lyrics_used(self):
        rec = {"id": "s1", "kind": "audio", "url": "/outputs/audio/s1.mp3", "duration_s": 50.0,
               "params": {"theme": "冬の灯り", "caption": "warm j-pop ballad", "lyrics": "[verse]\n木枯らしが吹く帰り道", "bpm": 88,
                          "key_scale": "C major", "time_signature": "4"}}
        self.use({("POST", "/api/jobs"): {"id": "m1"},
                  ("GET", "/api/jobs/m1"): {"id": "m1", "kind": "ace.simple", "status": "completed", "outputs": ["s1"]},
                  ("GET", "/api/gallery"): [rec]})
        (text,) = asyncio.run(ms.generate_music(theme="冬の灯り", duration=50))
        song = json.loads(text)["outputs"][0]
        self.assertEqual((song["lyrics"], song["bpm"], song["key_scale"]), ("[verse]\n木枯らしが吹く帰り道", 88, "C major"))
        self.assertIn("冬の灯り", text)                                          # 日本語のまま(\u エスケープしない)
        self.assertNotIn("lyrics", ms.media_view(rec))                           # 一覧では歌詞を出さない

    def test_enhance_prompt(self):
        self.use({("POST", "/api/enhance"): lambda req: {"text": "An expanded prompt.", "aspect_ratio": "16:9", "suggested_width": 1344,
                                                         "suggested_height": 768} if json.loads(req.content)["tab"] == "image" else
                                                        {"text": "integrated_multimodal_description: [Shot 1] ..."}})
        v = asyncio.run(ms.enhance_prompt("夜明けの灯台", reference_ids=["i1"]))
        self.assertEqual(v, {"prompt": "An expanded prompt.", "aspect_ratio": "16:9", "suggested_width": 1344, "suggested_height": 768})
        self.assertEqual(self.studio.calls[0][2], {"tab": "image", "text": "夜明けの灯台", "references": ["i1"]})
        v = asyncio.run(ms.enhance_prompt("夜明けの灯台", tab="video", task="ref2va", seconds=8))
        self.assertEqual(v, {"prompt": "integrated_multimodal_description: [Shot 1] ..."})
        self.assertEqual(self.studio.calls[1][2], {"tab": "video", "text": "夜明けの灯台", "mode": "h3-official", "task": "ref2va",
                                                   "lang": "en", "seconds": 8})
        for args, word in (({"text": "x", "tab": "music"}, 'tab must be "image" or "video"'),
                           ({"text": "x", "tab": "video", "task": "t2i"}, "task must be one of")):
            r = self.run_tool("enhance_prompt", args)
            self.assertIn(word, r.content[0].text)

    def test_listen_song(self):
        heard = {"language": "Japanese", "genre": "J-Pop", "vocal": "female", "tempo": "slow"}
        self.use({("POST", "/api/mv/describe/song"): {"text": "冬の街の歌", "source": "listen", "listen": heard}})
        self.assertEqual(asyncio.run(ms.listen_song("s1")), {"heard": heard, "description": "冬の街の歌"})
        self.assertEqual(self.studio.calls[0][2], {"song_id": "s1", "listen": True})

    def test_project_view_scene_files_and_prompts(self):
        (self.tmp / "work" / "p1").mkdir(parents=True)
        (self.tmp / "work" / "p1" / "scene_02.mp4").write_bytes(b"mp4")
        (self.tmp / "video").mkdir()
        (self.tmp / "video" / "mv_p1.mp4").write_bytes(b"mp4")
        p = {"id": "p1", "state": "completed", "scenes": [
            {"index": 1, "status": "failed", "error": "OOM", "prompt": "first", "clip_url": None},
            {"index": 2, "status": "done", "prompt": "second", "clip_url": "/outputs/work/p1/scene_02.mp4?v=1764000000"}],
            "output": {"id": "o1", "url": "/outputs/video/mv_p1.mp4", "duration_s": 30.0}}
        self.use({("GET", "/api/mv/p1"): p})
        v = asyncio.run(ms.get_project("p1"))
        self.assertEqual(v["scenes"][0], {"index": 1, "status": "failed", "error": "OOM"})
        self.assertEqual(v["scenes"][1]["clip_file"], str(self.tmp / "work" / "p1" / "scene_02.mp4"))   # ?v= を外して探す
        self.assertNotIn("prompt", v["scenes"][1])
        self.assertEqual(v["output"]["file"], str(self.tmp / "video" / "mv_p1.mp4"))
        v = asyncio.run(ms.get_project("p1", include_prompts=True))
        self.assertEqual([s["prompt"] for s in v["scenes"]], ["first", "second"])
        self.assertIsNone(ms.local_file("/outputs/work/p1/missing.mp4"))
        self.assertIsNone(ms.local_file("https://elsewhere/outputs/x.mp4"))

    def test_retry_scene_and_controls_paths(self):
        self.use({("POST", "/api/short/s1/scenes/3/retry"): {"id": "s1", "state": "running"},
                  ("POST", "/api/mv/p1/reassemble"): {"id": "p1", "state": "running"}})
        v = asyncio.run(ms.retry_scene("s1", 3, kind="short_video", direction="slower camera"))
        self.assertEqual(v, {"project_id": "s1", "state": "running", "params": {}})
        self.assertEqual(self.studio.calls[0][2], {"direction": "slower camera", "prompt": None, "seed": None, "render": True})
        asyncio.run(ms.control_project("p1", " Reassemble "))
        self.assertEqual(self.studio.calls[1][:2], ("POST", "/api/mv/p1/reassemble"))
        asyncio.run(ms.retry_scene("s1", 3, kind="short", direction="closer", render=False))      # 直すだけ(生成は resume で)
        self.assertEqual(self.studio.calls[2][2]["render"], False)

    def test_cancel_job_and_delete_media(self):
        self.use({("POST", "/api/jobs/j1/cancel"): {"id": "j1", "kind": "h3.t2va", "status": "cancelled", "message": "中止しました"},
                  ("POST", "/api/gallery/delete"): {"deleted": ["a"], "missing": ["b"], "refused": [{"id": "c", "reason": "MV が使っています"}]}})
        self.assertEqual(asyncio.run(ms.cancel_job("j1"))["status"], "cancelled")
        v = asyncio.run(ms.delete_media(["a", "b", "c"]))
        self.assertEqual((v["deleted"], v["refused"][0]["id"]), (["a"], "c"))
        self.assertEqual(self.studio.calls[1][2], {"ids": ["a", "b", "c"]})
        with self.assertRaises(ms.StudioError):
            asyncio.run(ms.delete_media([]))
        with self.assertRaises(ms.StudioError):
            asyncio.run(ms.delete_media(["x"] * (ms.DELETE_MAX + 1)))

    def test_create_tools_send_the_face_gate_flag(self):
        self.use({("POST", "/api/mv"): {"id": "p9", "state": "analyzing"}, ("POST", "/api/short"): {"id": "s9", "state": "analyzing"}})
        asyncio.run(ms.create_music_video("song", "img"))
        self.assertTrue(self.studio.calls[0][2]["face_check"])
        asyncio.run(ms.create_music_video("song", "img", ignore_face_check=True))
        self.assertFalse(self.studio.calls[1][2]["face_check"])
        asyncio.run(ms.create_short_video(story="x", images=[{"id": "img", "role": "person"}]))
        self.assertTrue(self.studio.calls[2][2]["face_check"])

    def test_check_character_summarises_face_check(self):
        self.use({("POST", "/api/mv/p1/facecheck"): {"project_id": "p1", "image_id": "img", "reference": {"found": True, "faces": 1},
                  "thresholds": {"same": 0.45, "different": 0.25},
                  "scenes": [{"index": 1, "frames": 6, "found": 6, "multi": 0, "sim_max": 0.61, "sim_mean": 0.5, "sims": [0.5, 0.61], "verdict": "same"},
                             {"index": 2, "frames": 6, "found": 5, "multi": 1, "sim_max": 0.12, "sim_mean": 0.1, "sims": [0.1], "verdict": "different"}]}})
        v = asyncio.run(ms.check_character("p1", scenes=[1, 2]))
        self.assertEqual(self.studio.calls[0][2], {"scenes": [1, 2], "frames": 6})
        self.assertEqual([(s["index"], s["verdict"]) for s in v["scenes"]], [(1, "same"), (2, "different")])
        self.assertNotIn("sims", v["scenes"][0])
        self.assertTrue(v["reference_face_found"])
        self.use({("POST", "/api/short/s1/facecheck"): {"project_id": "s1", "reference": {"found": False, "faces": 0}, "scenes": []}})
        v = asyncio.run(ms.check_character("s1", kind="short"))
        self.assertFalse(v["reference_face_found"])
        self.assertIn("no detectable face", v["note"])

    def test_generate_speech_picks_the_voice(self):
        voices = [{"style_id": 888753760, "label": "Anneli / ノーマル"}, {"style_id": 888753761, "label": "Anneli / 通常"},
                  {"style_id": 1, "label": "Mori / 元気"}]
        rec = {"id": "t1", "kind": "audio", "tab": "video", "filename": "こんにちは.wav", "url": "/outputs/audio/t1.wav",
               "duration_s": 1.2, "params": {"text": "こんにちは"}}
        self.use({("GET", "/api/tts/speakers"): voices, ("POST", "/api/tts"): rec})
        self.assertEqual(asyncio.run(ms.list_speakers()), voices)
        v = asyncio.run(ms.generate_speech("こんにちは"))
        self.assertEqual((v["id"], v["speaker"], v["text"]), ("t1", "Anneli / ノーマル", "こんにちは"))
        self.assertEqual(self.studio.calls[-1][2], {"text": "こんにちは", "style_id": 888753760, "speed": 1.0})
        asyncio.run(ms.generate_speech("やあ", speaker="mori", speed=1.2))
        self.assertEqual(self.studio.calls[-1][2]["style_id"], 1)
        asyncio.run(ms.generate_speech("やあ", speaker="888753761"))
        self.assertEqual(self.studio.calls[-1][2]["style_id"], 888753761)
        with self.assertRaises(ms.StudioError) as cm:
            asyncio.run(ms.generate_speech("やあ", speaker="nobody"))
        self.assertIn("Mori / 元気", str(cm.exception))

    def test_whole_prompt_edits_are_checked_against_the_official_form(self):
        original = ("subject_definitions:\n<Subject 1> is the exact character shown in <Picture 1>: a girl.\n<Audio 1> is the vocal.\n\n"
                    "summary:\n[reference generation + audio reuse] ...\n\nretention_analysis:\n...\n\ndetailed_description:\n"
                    "Style. [Shot 1] She sings.\n\noverall_soundscape:\nNone.\n\nnon_diegetic_music:\nN/A")
        self.use({("GET", "/api/mv/p1"): {"id": "p1", "scenes": [{"index": 1, "prompt": original}]},
                  ("POST", "/api/mv/p1/scenes/1/retry"): {"id": "p1", "state": "running"}})
        broken = original.replace("<Audio 1> is the vocal.\n", "").replace("[Shot 1] She sings.", "[Shot 1] At 00:01 she sings. [Shot 1] again")
        r = self.run_tool("retry_scene", {"project_id": "p1", "index": 1, "prompt": broken})
        self.assertTrue(r.is_error)
        for word in ("exactly one [Shot 1]", "must not have a timestamp", "reference labels must stay", "direction=..."):
            self.assertIn(word, r.content[0].text)
        self.assertEqual([c[:2] for c in self.studio.calls], [("GET", "/api/mv/p1")])          # 送らない
        ok = original.replace("She sings.", "She sings softly under the lanterns.")
        asyncio.run(ms.retry_scene("p1", 1, prompt=ok))
        self.assertEqual(self.studio.calls[-1][:3], ("POST", "/api/mv/p1/scenes/1/retry", {"direction": None, "prompt": ok, "seed": None, "render": True}))
        r = self.run_tool("retry_scene", {"project_id": "p1", "index": 1, "prompt": ok, "direction": "x"})
        self.assertIn("either direction or prompt", r.content[0].text)

    def test_prompt_problems(self):
        original = mvscript.scene_prompt({"index": 1, "start": 0.0, "end": 8.0, "duration": 8.0, "vocal_ratio": 0.9}, "She sings", {"subject": "a woman"})
        self.assertEqual(ms.prompt_problems(original, original.replace("She sings", "She sings softly")), [])
        no_audio = original.replace("<Audio 1>", "the audio")
        self.assertIn("reference labels must stay", " ".join(ms.prompt_problems(original, no_audio)))
        no_summary = original.replace("summary:\n", "")
        self.assertIn("sections must stay", " ".join(ms.prompt_problems(original, no_summary)))
        two_shots = original.replace("[Shot 1] ", "[Shot 1] At 00:02.000, ") + "\n[Shot 1] more"
        problems = " ".join(ms.prompt_problems(original, two_shots))
        self.assertIn("exactly one [Shot 1]", problems)
        self.assertIn("must not have a timestamp", problems)

    def test_include_prompts_shows_the_direction(self):
        self.use({("GET", "/api/mv/p1"): {"id": "p1", "scenes": [{"index": 1, "prompt": "LONG", "direction": "She walks"},
                                                                 {"index": 2, "prompt": "EDITED WHOLE", "direction": ""}]}})
        v = asyncio.run(ms.get_project("p1", include_prompts=True))
        self.assertEqual(v["scenes"], [{"index": 1, "direction": "She walks"}, {"index": 2, "prompt": "EDITED WHOLE"}])

    def test_wait_for_project_stops_at_timeout(self):
        self.use({("GET", "/api/mv/p1"): {"id": "p1", "state": "running", "progress": 0.4}})
        v = asyncio.run(ms.wait_for_project("p1", timeout_s=0))
        self.assertEqual(v["state"], "running")
        self.assertEqual(len(self.studio.calls), 1)

    def test_create_tools_send_finish(self):
        self.use({("POST", "/api/mv"): {"id": "p9", "state": "analyzing"}, ("POST", "/api/short"): {"id": "s9", "state": "analyzing"}})
        asyncio.run(ms.create_music_video("song", "img"))
        asyncio.run(ms.create_music_video("song", "img", finish="fast"))
        asyncio.run(ms.create_short_video(story="x", finish="FAST"))
        self.assertEqual([c[2]["finish"] for c in self.studio.calls], ["standard", "fast", "fast"])
        with self.assertRaises(ms.StudioError):
            asyncio.run(ms.create_music_video("song", "img", finish="draft"))

    def test_retry_scene_sends_finish_only_when_given(self):
        self.use({("POST", "/api/mv/p1/scenes/2/retry"): {"id": "p1", "state": "running"}})
        asyncio.run(ms.retry_scene("p1", 2, direction="x"))
        asyncio.run(ms.retry_scene("p1", 2, direction="x", finish="fast"))
        self.assertNotIn("finish", self.studio.calls[0][2])
        self.assertEqual(self.studio.calls[1][2]["finish"], "fast")

    def test_generate_video_finish_is_ref2va_only_and_checked_in_every_mode(self):
        self.use({("POST", "/api/jobs"): {"id": "v1"}, ("GET", "/api/jobs/v1"): {"id": "v1", "status": "queued"},
                  ("GET", "/api/status"): {"gpu": {"total_mib": 48935}}, ("GET", "/api/gallery"): []})
        asyncio.run(ms.generate_video("<Picture 1> walks", mode="ref2va", reference_ids=["i1"], finish="fast", wait=False))
        asyncio.run(ms.generate_video("<Picture 1> walks", mode="ref2va", reference_ids=["i1"], wait=False))
        asyncio.run(ms.generate_video("rain", finish="fast", wait=False))
        posts = [c[2] for c in self.studio.calls if c[0] == "POST"]
        self.assertEqual(posts[0]["params"]["finish"], "fast")
        self.assertNotIn("finish", posts[1]["params"])
        self.assertNotIn("finish", posts[2]["params"])               # ref2va 以外には送らない
        with self.assertRaises(ms.StudioError):
            asyncio.run(ms.generate_video("rain", mode="t2va", finish="draft", wait=False))
        self.assertEqual(len(self.studio.calls) and len([c for c in self.studio.calls if c[0] == "POST"]), 3)       # 断ったときは送っていない

    def test_project_view_shows_finish_config_look_and_warnings(self):
        p = {"id": "p1", "state": "completed", "scenes": [], "warnings": ["作ったときと設定が違います"],
             "params": {"finish": "fast", "h3_config": "standard", "h3_look": "crisp", "aspect": "16:9"}}
        self.use({("GET", "/api/mv/p1"): p})
        v = asyncio.run(ms.get_project("p1"))
        self.assertEqual({k: v["params"][k] for k in ("finish", "h3_config", "h3_look")}, {"finish": "fast", "h3_config": "standard", "h3_look": "crisp"})
        self.assertEqual(v["warnings"], ["作ったときと設定が違います"])

    def test_status_carries_the_h3_setup_when_the_api_has_it(self):
        status = {"version": "1.0.0", "gpu": {"name": "RTX", "total_mib": 32607}, "components": {}}
        h3s = {"available": True, "config": "standard", "look": "crisp", "look_applies": True, "finish_choices": ["standard", "fast"],
               "size_cap": 15_500_000, "saved": True, "warning": ""}
        self.use({("GET", "/api/status"): status, ("GET", "/api/jobs"): [], ("GET", "/api/h3/settings"): h3s})
        s = asyncio.run(ms.studio_status())
        self.assertEqual({k: s["h3"][k] for k in ("config", "look", "look_applies", "finish_choices", "size_cap")},
                         {k: h3s[k] for k in ("config", "look", "look_applies", "finish_choices", "size_cap")})
        self.assertIn("1344x768", s["h3"]["size_cap_note"])
        self.assertNotIn("saved", s["h3"])
        self.use({("GET", "/api/status"): status, ("GET", "/api/jobs"): []})          # 古いスタジオ(404)でも落ちない
        self.assertNotIn("h3", asyncio.run(ms.studio_status()))

    def test_status_carries_the_new_configs_and_their_warnings(self):
        status = {"version": "1.0.0", "gpu": {"name": "RTX", "total_mib": 98304}, "components": {}}
        h3s = {"available": True, "config": "best", "look": "crisp", "look_applies": False, "finish_choices": False, "size_cap": None,
               "saved": {"config": "best_fast"}, "warning": "最高画質(高速)は…。最高画質で起動します", "budget_warning": None,
               "choices": [{"key": "best_fast", "label": "最高画質(高速)", "available": False, "note": "x"}]}
        self.use({("GET", "/api/status"): status, ("GET", "/api/jobs"): [], ("GET", "/api/h3/settings"): h3s})
        s = asyncio.run(ms.studio_status())["h3"]
        self.assertEqual(s["config"], "best")
        self.assertIn("最高画質で起動します", s["warning"])
        self.assertNotIn("budget_warning", s)
        self.assertNotIn("choices", s)

    def test_status_summarises(self):
        self.use({("GET", "/api/status"): {"version": "1.0.0", "gpu_mode": "share", "ram": {"used_mib": 1},
                                           "gpu": {"name": "RTX", "used_mib": 100, "total_mib": 8192, "temp": 50},
                                           "components": {"h3": {"state": "ready", "pid": 1}, "ace": {"state": "stopped"}}},
                  ("GET", "/api/jobs"): [{"id": "a", "status": "running", "kind": "ace.simple"}, {"id": "b", "status": "completed"}]})
        s = asyncio.run(ms.studio_status())
        self.assertEqual(s["engines"], {"h3": "ready", "ace": "stopped"})
        self.assertEqual(s["gpu"], {"name": "RTX", "used_mib": 100, "total_mib": 8192, "mode": "share"})
        self.assertEqual(s["active_jobs"], [{"job_id": "a", "kind": "ace.simple", "status": "running"}])
        self.assertEqual(self.studio.calls[0], ("GET", "/api/status", b"", {}))

    def make_clip(self, path: Path, seconds: float = 2.0) -> bytes:
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=8:duration={seconds}",
                        "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True)
        return path.read_bytes()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg が要る")
    def test_preview_scenes_returns_one_contact_sheet(self):
        from PIL import Image
        self.make_clip(self.tmp / "mv" / "p1" / "scene_001.mp4")
        remote = self.make_clip(self.tmp / "elsewhere" / "scene_002.mp4")          # この PC の outputs に無い(HTTP で取る)
        scenes = [{"index": 1, "kind": "instrumental", "start": 0.0, "end": 2.0, "status": "done", "clip_url": "/outputs/mv/p1/scene_001.mp4?v=1"},
                  {"index": 2, "kind": "vocal", "start": 2.0, "end": 4.0, "status": "done", "clip_url": "/outputs/other/scene_002.mp4?v=2"},
                  {"index": 3, "kind": "vocal", "start": 4.0, "end": 6.0, "status": "pending", "clip_url": None}]
        self.use({("GET", "/api/mv/p1"): {"id": "p1", "scenes": scenes},
                  ("GET", "/outputs/other/scene_002.mp4"): httpx.Response(200, content=remote)})
        r = self.run_tool("preview_scenes", {"project_id": "p1"})
        self.assertFalse(r.is_error, r.content)
        text, image = r.content
        self.assertIn("rows top to bottom are scenes [1, 2], 4 frames each", text.text)
        self.assertIn("Not rendered yet: [3]", text.text)
        self.assertEqual(image.mime_type, "image/jpeg")
        sheet = Image.open(io.BytesIO(base64.b64decode(image.data)))
        self.assertEqual(sheet.size, (4 * 288, 2 * (ms.PREVIEW_LABEL_PX + 162)))      # 320x180 → 288x162 のコマが 4 つ、2 行
        self.assertIn(("GET", "/outputs/other/scene_002.mp4"), [c[:2] for c in self.studio.calls])
        r = self.run_tool("preview_scenes", {"project_id": "p1", "scenes": [1], "frames": 8})          # 乗り物・動きの大きいシーンは 8 コマ
        self.assertIn("8 frames each", r.content[0].text)
        sheet8 = Image.open(io.BytesIO(base64.b64decode(r.content[1].data)))
        self.assertEqual(sheet8.size, (8 * 200, ms.PREVIEW_LABEL_PX + 113))           # 横幅 1600 に収めるので 1 コマ 200px(320x180 → 200x113)
        for bad in (1, 9):
            r = self.run_tool("preview_scenes", {"project_id": "p1", "frames": bad})
            self.assertTrue(r.is_error)
            self.assertIn("frames must be 2-8", r.content[0].text)
        with mock.patch.object(ms, "PREVIEW_MAX_SCENES", 1):
            r = self.run_tool("preview_scenes", {"project_id": "p1", "scenes": [1, 2]})
        self.assertIn("More scenes: call again with scenes=[2]", r.content[0].text)
        r = self.run_tool("preview_scenes", {"project_id": "p1", "scenes": [3]})
        self.assertTrue(r.is_error)
        self.assertIn("No finished scenes to show yet (not rendered: [3])", r.content[0].text)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg が要る")
    def test_a_scene_being_redone_is_not_finished(self):
        # やり直し中・やり直しに失敗したシーンは、画面用に前のテイクの clip_url を持つ。それを新しい結果として見せない
        self.make_clip(self.tmp / "mv" / "p1" / "scene_001.mp4")
        self.make_clip(self.tmp / "mv" / "p1" / "scene_002.mp4")
        scenes = [{"index": 1, "kind": "vocal", "start": 0.0, "end": 2.0, "status": "done", "clip_url": "/outputs/mv/p1/scene_001.mp4?v=1"},
                  {"index": 2, "kind": "vocal", "start": 2.0, "end": 4.0, "status": "running", "clip_url": "/outputs/mv/p1/scene_002.mp4?v=1"},
                  {"index": 3, "kind": "vocal", "start": 4.0, "end": 6.0, "status": "failed", "clip_url": "/outputs/mv/p1/scene_002.mp4?v=1"}]
        self.use({("GET", "/api/mv/p1"): {"id": "p1", "state": "running", "scenes": scenes}})
        r = self.run_tool("preview_scenes", {"project_id": "p1"})
        self.assertFalse(r.is_error, r.content)
        self.assertIn("rows top to bottom are scenes [1]", r.content[0].text)
        self.assertIn("Not rendered yet: [2, 3]", r.content[0].text)
        r = self.run_tool("preview_scenes", {"project_id": "p1", "scenes": [2, 3]})
        self.assertTrue(r.is_error)
        self.assertIn("No finished scenes to show yet (not rendered: [2, 3])", r.content[0].text)
        v = asyncio.run(ms.get_project("p1"))
        self.assertEqual(["clip_file" in s for s in v["scenes"]], [True, False, False])

    def test_preview_scenes_needs_ffmpeg(self):
        self.use()
        with mock.patch.object(ms.shutil, "which", return_value=None):
            r = self.run_tool("preview_scenes", {"project_id": "p1"})
        self.assertTrue(r.is_error)
        self.assertIn("ffmpeg is not installed", r.content[0].text)
        self.assertEqual(self.studio.calls, [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg が要る")
    def test_compare_takes_and_select_via_mcp(self):
        self.make_clip(self.tmp / "short" / "p1" / "original.mp4")
        self.make_clip(self.tmp / "short" / "p1" / "retry.mp4")
        takes = {"active_take_id": "retry", "duration": 2.0, "takes": [
            {"id": "original", "clip_url": "/outputs/short/p1/original.mp4"},
            {"id": "retry", "clip_url": "/outputs/short/p1/retry.mp4"},
        ]}
        self.use({("GET", "/api/short/p1/scenes/1/takes"): takes,
                  ("POST", "/api/short/p1/scenes/1/takes/original/select"): {"id": "p1", "state": "assembling"}})
        args = {"project_id": "p1", "kind": "short", "index": 1}
        result = self.run_tool("list_scene_takes", {**args, "preview_ids": ["original", "retry"]})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(json.loads(result.content[0].text), takes)
        self.assertEqual(result.content[1].mime_type, "image/jpeg")
        bad = self.run_tool("list_scene_takes", {**args, "preview_ids": ["missing"]})
        self.assertTrue(bad.is_error)
        result = self.run_tool("select_scene_take", {**args, "take_id": "original"})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(self.studio.calls[-1][:2], ("POST", "/api/short/p1/scenes/1/takes/original/select"))

    def test_upload_media(self):
        f = self.tmp / "song.mp3"
        f.write_bytes(b"ID3")
        self.use({("POST", "/api/uploads"): [{"id": "u1", "kind": "audio", "filename": "song.mp3", "url": "/outputs/uploads/song.mp3"}]})
        v = asyncio.run(ms.upload_media(str(f)))
        self.assertEqual(v["id"], "u1")
        self.assertIn(b'filename="song.mp3"', self.studio.calls[0][2])
        with self.assertRaises(ms.StudioError):
            asyncio.run(ms.upload_media(str(self.tmp / "none.png")))


if __name__ == "__main__":
    unittest.main()
