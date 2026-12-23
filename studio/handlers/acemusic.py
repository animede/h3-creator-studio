# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ACE Music v1 Flash を acemusic.cpp(am-server)で動かす音楽のハンドラ(`[edition] music = "acemusic"`)。

仕事の種類と params は handlers/ace.py と同じ(ace.simple / ace.omakase)。違い:
  - このモデルは歌詞を書かない(歌詞が空ならインストになる)。おまかせ(ace.omakase)でも、歌詞とキャプションは管理役の LLM が作る
    (一言を「自由に書いたジャンル」として曲のプランを作る)。
  - エンジンの API は 1 段: POST /synth(LM がプランと音楽コードを書き、DiT と音声デコーダが音にする)→ GET /job?id=N で状態 →
    GET /job?id=N&stream=0 で音声(mp3)。/job?id=N&result=1 は音声ではなく、作り直し用の要求(JSON)と潜在表現。BPM・調はそこから読む。
  - モデルは起動時に決まる 1 組(選べない)。STEP・shift・サンプラー・ネガティブプロンプト・thinking は使わない(画面でも隠す)。
  - 複数曲は 1 曲ずつ順に頼む(am-server の既定は 1 回 1 曲。シードは 1 ずつ進める)。
重みは ACE Music v1 Flash Community License(studio/acemusic_license.py)。
"""
import asyncio
import json
import logging
import time

import httpx

from .. import genres, media, songplan
from ..jobs import Ctx, Handler, Job, JobCancelled, JobFailed
from ..llm import LlmError
from . import ace
from .common import error_text as _error_text

log = logging.getLogger("studio.acemusic")

COMPONENT = "acemusic"
ENGINE_LABEL = "ACE Music(acemusic.cpp)"
POLL_S = 1.0
TOTAL_TIMEOUT_S = 30 * 60
MAX_POLL_ERRORS = 30
MODEL_NAME = "ACE-Music-V1-Flash"
MSG_GENERATE = "ACE Music で生成しています"


def normalize(kind: str, params: dict, ledger=None) -> dict:
    """項目は ACE-Step と同じに受ける(プリセットや制作エージェントがそのまま使える)。使わない詳細設定は既定に戻す。"""
    p = ace.normalize(kind, params, ledger)
    p.update(model=None, steps=None, shift=None, infer_method=None, thinking=True)
    return p


def _client(ctx: Ctx, timeout: float = 60.0) -> httpx.AsyncClient:
    spec = ctx.sched.comps[COMPONENT].spec
    return httpx.AsyncClient(base_url=spec.base_url, timeout=timeout, transport=ctx.transport)


async def list_models(base_url: str, transport=None) -> dict:
    """モデルは 1 組だけ。画面が欄を出し分けられるよう engine を添える(エンジンは起こさない)。"""
    return {"models": [], "default_model": MODEL_NAME, "engine": COMPONENT}


async def prepare(job: Job, ctx: Ctx) -> None:
    """簡単モードは ACE-Step と同じ。おまかせは、一言から歌詞とキャプションを管理役の LLM で作る(このモデルは歌詞を書かない)。"""
    if job.kind != "ace.omakase":
        return await ace.prepare(job, ctx)
    p = job.params
    inst = p["instrumental"]
    if ctx.llm is None:
        raise JobFailed("おまかせには同梱 LLM が要ります(歌詞を作るため)。簡単モードで歌詞を書くか、LLM を使えるようにしてください")
    job.message = "歌詞とキャプションを作っています"
    try:
        made = await songplan.make_plan(ctx.llm.chat, p["query"], p["language"], "", "", "", not inst, True,
                                        custom=genres.custom_map(ctx.ledger))
    except (LlmError, songplan.SongPlanError) as e:
        raise JobFailed(f"歌詞を作れませんでした: {e}")
    caption = made["caption"] or songplan.template_caption(p["query"], "", "", inst)
    job.result["plan"] = {"theme": made["theme"] or p["query"], "caption": ace._inst_caption(caption) if inst else caption,
                          "lyrics": ace.INSTRUMENTAL_LYRICS if inst else made["lyrics"]}


def build_request(p: dict, plan: dict, seed: int) -> dict:
    """/synth の本文。歌詞が空ならインスト(「[Instrumental]」の印は渡さない: 歌詞として歌ってしまう)。"""
    body = {"caption": plan["caption"], "lyrics": "" if p["instrumental"] else plan["lyrics"],
            "duration": p["duration"], "seed": seed, "lm_seed": seed, "output_format": "mp3"}
    return body


async def _submit(c: httpx.AsyncClient, body: dict) -> str:
    r = await c.post("/synth", json=body)
    if r.status_code != 200:
        raise JobFailed(f"{ENGINE_LABEL}が仕事を受け付けませんでした: {_error_text(r)}")
    try:
        return str(r.json()["id"])
    except (ValueError, KeyError, TypeError):
        raise JobFailed(f"{ENGINE_LABEL}の返事が読めません")


async def _wait(job: Job, c: httpx.AsyncClient, remote: str, label: str) -> None:
    t0, errors, cancel_sent = time.monotonic(), 0, False
    while True:
        if job.cancel_requested and not cancel_sent:
            cancel_sent = await _send_cancel(c, remote)
        try:
            r = await c.get(f"/job?id={remote}", timeout=15.0)
            r.raise_for_status()
            status, errors = str(r.json().get("status")), 0
        except (httpx.HTTPError, ValueError) as e:
            errors += 1
            if errors > MAX_POLL_ERRORS:
                raise JobFailed(f"{ENGINE_LABEL}と通信できません: {e}")
            await asyncio.sleep(POLL_S)
            continue
        if status == "done":
            return
        if status == "cancelled":
            raise JobCancelled()
        if status == "failed":
            raise JobFailed(f"{ENGINE_LABEL}が失敗を報告しました")
        job.message = label
        if time.monotonic() - t0 > TOTAL_TIMEOUT_S:
            await _send_cancel(c, remote)
            raise JobFailed("生成が 30 分以内に終わりませんでした")
        await asyncio.sleep(POLL_S)


def replay_info(data: bytes, content_type: str) -> dict:
    """/job?result=1(multipart/mixed: 作り直し用の要求の JSON と潜在表現)から、最初の JSON を読む。読めなければ {}。"""
    chunks = [data]
    if "multipart" in (content_type or "") and "boundary=" in content_type:
        boundary = content_type.split("boundary=", 1)[1].split(";")[0].strip().strip('"').encode()
        chunks = []
        for chunk in data.split(b"--" + boundary):
            sep = chunk.find(b"\r\n\r\n")
            if sep >= 0:
                chunks.append(chunk[sep + 4:].rstrip(b"\r\n"))
    for chunk in chunks:
        if chunk.lstrip()[:1] != b"{":
            continue
        try:
            got = json.loads(chunk.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(got, dict):
            return got
    return {}


def plan_meta(replay: dict) -> dict:
    """LM が決めた BPM・調・拍子。要求の項目か、plan(YAML 風の「bpm: 120」の行)から拾う。分からないものは None。"""
    lines = {}
    for line in str(replay.get("plan") or "").splitlines():
        key, sep, value = line.partition(":")
        if sep and value.strip():
            lines[key.strip().lower()] = value.strip()

    def pick(key):
        v = replay.get(key)
        return lines.get(key) if v in (None, "", -1) else v
    bpm = pick("bpm")
    try:
        bpm = int(float(bpm)) if bpm not in (None, "") else None
    except (TypeError, ValueError):
        bpm = None
    return {"bpm": bpm if bpm and bpm > 0 else None, "key_scale": pick("keyscale") or None,
            "time_signature": str(pick("timesignature")) if pick("timesignature") else None}


async def run(job: Job, ctx: Ctx) -> None:
    p, plan = job.params, job.result["plan"]
    t0 = time.monotonic()
    seed = p["seed"] if p["seed"] is not None else int(time.time() * 1000) % (2**31 - 1)
    count = p["batch_size"]
    info = {"bpm": None, "key_scale": None, "time_signature": None}
    songs = []
    async with _client(ctx, timeout=120.0) as c:
        for i in range(count):
            if job.cancel_requested:
                raise JobCancelled()
            body = build_request(p, plan, seed + i)
            sid = await _submit(c, body)
            job.remote_id = sid
            await _wait(job, c, sid, f"ACE Music で生成しています({i + 1}/{count})" if count > 1 else MSG_GENERATE)
            r = await c.get(f"/job?id={sid}&stream=0", timeout=300.0)
            if r.status_code != 200 or not r.content:
                raise JobFailed(f"{ENGINE_LABEL}の音声を取れませんでした: {_error_text(r)}")
            songs.append((seed + i, r.content))
            if i == 0:
                try:
                    rr = await c.get(f"/job?id={sid}&result=1", timeout=120.0)
                    if rr.status_code == 200:
                        info = plan_meta(replay_info(rr.content, rr.headers.get("content-type", "")))
                except httpx.HTTPError as e:         # BPM・調は飾り。取れなくても曲は取り込む
                    log.warning("BPM・調を読めませんでした: %s", e)
    job.message = "音楽を取り込んでいます"
    job.result.update(generation_seconds=round(time.monotonic() - t0, 1), seed=seed, model=MODEL_NAME, engine=COMPONENT, **info)
    for n, (song_seed, audio) in enumerate(songs, 1):
        dest = ctx.outputs_dir / "audio" / f"{job.id}{f'_{n}' if count > 1 else ''}.mp3"
        dest.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(dest.write_bytes, audio)
        seconds = (await asyncio.to_thread(media.probe, dest))["duration_s"] or (p["duration"] if p["duration"] > 0 else None)
        rec = await asyncio.to_thread(ctx.ledger.add_output, "audio", dest, job.tab, job.id, dest.name,
                                      {**p, "theme": plan["theme"], "lyrics": plan["lyrics"], "caption": plan["caption"], **info,
                                       "seed": song_seed, "model": MODEL_NAME, "kind": job.kind,
                                       "result": {k: v for k, v in job.result.items() if k != "plan"}},
                                      duration_s=seconds)
        job.outputs.append(rec["id"])


async def _send_cancel(c: httpx.AsyncClient, remote: str) -> bool:
    try:
        r = await c.post(f"/job?id={remote}&cancel=1", timeout=15.0)
        return r.status_code < 300
    except httpx.HTTPError:
        return False


async def cancel(job: Job, ctx: Ctx) -> None:
    if not job.remote_id:
        return
    async with _client(ctx, timeout=15.0) as c:
        await _send_cancel(c, job.remote_id)


HANDLER = Handler(component=COMPONENT, normalize=normalize, run=run, cancel=cancel, prepare=prepare)
HANDLERS = {"ace.simple": HANDLER, "ace.omakase": HANDLER}
