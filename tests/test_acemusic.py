# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ACE Music v1 Flash(acemusic.cpp の am-server)のハンドラ。エンジンは偽物(httpx.MockTransport)。"""
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

from studio import components
from studio.handlers import acemusic
from studio.jobs import Ctx, Job, JobCancelled, JobFailed
from studio.ledger import Ledger

MP3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 64
PLAN = "bpm: 128\ncaption: bright pop\nduration: 30\nkeyscale: G major\nlanguage: ja\ntimesignature: 4"


def multipart(parts: list) -> tuple:
    boundary = b"am-boundary"
    body = b""
    for ct, data in parts:
        body += b"--" + boundary + b"\r\nContent-Type: " + ct + b"\r\n\r\n" + data + b"\r\n"
    return body + b"--" + boundary + b"--\r\n", "multipart/mixed; boundary=am-boundary"


class FakeAmServer:
    """am-server の代わり: /synth は仕事を作り、/job で状態・音声(stream)・作り直し用の要求(result)を返す。"""

    def __init__(self, polls=("running", "done"), fail=False):
        self.polls, self.fail = list(polls), fail
        self.bodies, self.cancels, self.jobs = [], [], {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, q = req.url.path, dict(req.url.params)
        if req.method == "POST" and path == "/synth":
            body = json.loads(req.content)
            self.bodies.append(body)
            jid = str(len(self.jobs) + 1)
            self.jobs[jid] = {"polls": 0, "body": body}
            return httpx.Response(200, json={"id": jid})
        if req.method == "POST" and path == "/job" and q.get("cancel") == "1":
            self.cancels.append(q["id"])
            return httpx.Response(200, json={"status": "cancelled"})
        if req.method == "GET" and path == "/job":
            job = self.jobs[q["id"]]
            if "stream" in q:
                return httpx.Response(200, content=MP3, headers={"content-type": "audio/mpeg"})
            if q.get("result") == "1":
                data, ct = multipart([(b"application/json", json.dumps({**job["body"], "plan": PLAN}).encode()),
                                      (b"application/octet-stream", b"\x00\x01latent")])
                return httpx.Response(200, content=data, headers={"content-type": ct})
            job["polls"] += 1
            st = self.polls[min(job["polls"] - 1, len(self.polls) - 1)]
            return httpx.Response(200, json={"status": "failed" if st == "done" and self.fail else st})
        return httpx.Response(404, json={"error": path})


class FakeLlm:
    def __init__(self, response):
        self.response, self.calls = response, []

    async def chat(self, system, user, **kw):
        self.calls.append(user)
        return self.response


class AcemusicTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = Ledger(self.root)
        self.addCleanup(self.ledger.close)
        for p in (mock.patch.object(acemusic, "POLL_S", 0.01), mock.patch("studio.media.probe", lambda path: {"duration_s": 29.9})):
            p.start()
            self.addCleanup(p.stop)
        self.sched = types.SimpleNamespace(comps={"acemusic": types.SimpleNamespace(spec=types.SimpleNamespace(base_url="http://am.test"))})

    def ctx(self, server, llm=None):
        return Ctx(self.sched, self.ledger, self.root, transport=httpx.MockTransport(server), llm=llm)

    def job(self, kind="ace.simple", plan=True, **params):
        base = {"genre": "J-POP", "theme": "朝", "lyrics": "[Verse]\n朝の光が窓をたたく", "caption": "bright j-pop, female vocal",
                "language": "Japanese", "duration": 30, "seed": 5, "batch_size": 1}
        p = acemusic.normalize(kind, {**base, **params})
        job = Job(id="job123456789", tab="music", kind=kind, params=p)
        if plan:
            job.result["plan"] = {"theme": p.get("theme", ""), "lyrics": p.get("lyrics", ""), "caption": p.get("caption", "") or "x"}
        return job

    def test_normalize_drops_the_settings_the_engine_does_not_use(self):
        p = acemusic.normalize("ace.simple", {"genre": "J-POP", "model": "acestep-v15-turbo", "steps": 50, "shift": 3.0,
                                              "infer_method": "SDE", "thinking": False})
        self.assertEqual((p["model"], p["steps"], p["shift"], p["infer_method"], p["thinking"]), (None, None, None, None, True))

    async def test_one_song_synth_then_stream(self):
        server = FakeAmServer()
        job = self.job()
        await acemusic.run(job, self.ctx(server))
        self.assertEqual(server.bodies, [{"caption": "bright j-pop, female vocal", "lyrics": "[Verse]\n朝の光が窓をたたく", "duration": 30,
                                          "seed": 5, "lm_seed": 5, "output_format": "mp3"}])
        self.assertEqual((job.result["bpm"], job.result["key_scale"], job.result["time_signature"], job.result["engine"], job.result["model"]),
                         (128, "G major", "4", "acemusic", "ACE-Music-V1-Flash"))
        (rec,) = self.ledger.list_outputs(tab="music")
        self.assertEqual(job.outputs, [rec["id"]])
        self.assertEqual((self.root / rec["path"]).read_bytes(), MP3)
        self.assertEqual((rec["path"], rec["duration_s"], rec["params"]["lyrics"], rec["params"]["seed"]),
                         ("audio/job123456789.mp3", 29.9, "[Verse]\n朝の光が窓をたたく", 5))

    async def test_instrumental_sends_empty_lyrics(self):
        server = FakeAmServer()
        job = self.job(instrumental=True)
        job.result["plan"]["lyrics"] = "[Instrumental]"
        await acemusic.run(job, self.ctx(server))
        self.assertEqual(server.bodies[0]["lyrics"], "")

    async def test_batch_runs_one_song_at_a_time_with_the_next_seed(self):
        server = FakeAmServer()
        job = self.job(batch_size=2, duration=-1)
        await acemusic.run(job, self.ctx(server))
        self.assertEqual([(b["seed"], b["lm_seed"], b["duration"]) for b in server.bodies], [(5, 5, -1), (6, 6, -1)])
        self.assertEqual(len(job.outputs), 2)
        recs = {r["id"]: r for r in self.ledger.list_outputs(tab="music")}
        self.assertEqual([(recs[i]["path"], recs[i]["params"]["seed"]) for i in job.outputs],
                         [("audio/job123456789_1.mp3", 5), ("audio/job123456789_2.mp3", 6)])

    async def test_failure_and_cancel(self):
        with self.assertRaises(JobFailed):
            await acemusic.run(self.job(), self.ctx(FakeAmServer(fail=True)))
        server = FakeAmServer(polls=("running", "cancelled"))
        job = self.job()
        job.cancel_requested = True
        with self.assertRaises(JobCancelled):
            await acemusic.run(job, self.ctx(server))

    async def test_omakase_has_the_studio_llm_write_lyrics(self):
        response = ('THEME: 雨上がりの商店街\nCAPTION: A gentle Japanese ballad with a wistful mood and a soft female vocal.\n'
                    '{"recommended_duration": 90, "parts": {}}\n\n[Verse]\n濡れた道に灯りがにじむ\n[Chorus]\n歩き出す 傘を閉じて')
        llm = FakeLlm(response)
        job = self.job("ace.omakase", plan=False, query="雨の夜に聴く切ないバラード")
        await acemusic.prepare(job, self.ctx(FakeAmServer(), llm))
        plan = job.result["plan"]
        self.assertEqual(plan["theme"], "雨上がりの商店街")
        self.assertIn("[Chorus]", plan["lyrics"])
        self.assertIn("ballad", plan["caption"])
        self.assertIn("雨の夜に聴く切ないバラード", llm.calls[0])
        server = FakeAmServer()
        await acemusic.run(job, self.ctx(server))
        self.assertEqual(server.bodies[0]["lyrics"], plan["lyrics"])

    async def test_omakase_without_llm_fails_with_a_reason(self):
        job = self.job("ace.omakase", plan=False, query="夏の曲")
        with self.assertRaises(JobFailed):
            await acemusic.prepare(job, self.ctx(FakeAmServer()))

    async def test_list_models_names_the_engine(self):
        self.assertEqual((await acemusic.list_models("http://am.test"))["engine"], "acemusic")

    def test_replay_info_and_plan_meta(self):
        data, ct = multipart([(b"application/json", b'{"caption": "x", "bpm": -1, "plan": "bpm: 96\\nkeyscale: A minor"}'), (b"application/octet-stream", b"{bin")])
        self.assertEqual(acemusic.plan_meta(acemusic.replay_info(data, ct)), {"bpm": 96, "key_scale": "A minor", "time_signature": None})
        self.assertEqual(acemusic.replay_info(b"garbage", "application/octet-stream"), {})
        self.assertEqual(acemusic.plan_meta({"bpm": 110, "keyscale": "C major", "timesignature": 3}),
                         {"bpm": 110, "key_scale": "C major", "time_signature": "3"})


class CommandTest(unittest.TestCase):
    def test_vram_flags(self):
        self.assertEqual(components.acemusic_vram_flags(24 * 1024), [])
        self.assertEqual(components.acemusic_vram_flags(8188), ["--low-vram"])
        self.assertEqual(components.acemusic_vram_flags(4096), ["--low-vram", "--vae-chunk", "64", "--vae-overlap", "16"])
        self.assertEqual(components.acemusic_vram_flags(None), ["--low-vram"])

    def test_command_needs_binary_and_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with mock.patch.object(components, "_is_win", lambda: False):
                with self.assertRaises(components.ComponentNotInstalled):
                    components._acemusic_command(d, 8663, 8188)
                (d / "bin").mkdir()
                (d / "bin" / "am-server").write_bytes(b"")
                with self.assertRaises(components.ComponentNotInstalled):
                    components._acemusic_command(d, 8663, 8188)
                (d / "models").mkdir()
                for kind, q in (("lm", "Q5_K_M"), ("dit", "Q5_K_M"), ("decoder", "F32")):
                    (d / "models" / f"ACE-Music-V1-Flash-{kind}-{q}.gguf").write_bytes(b"")
                cmd = components._acemusic_command(d, 8663, 8188)
        self.assertEqual(cmd[1:5], ["--host", "127.0.0.1", "--port", "8663"])
        self.assertTrue(cmd[6].endswith("lm-Q5_K_M.gguf") and cmd[8].endswith("dit-Q5_K_M.gguf") and cmd[10].endswith("decoder-F32.gguf"))
        self.assertEqual(cmd[-1], "--low-vram")


if __name__ == "__main__":
    unittest.main()
