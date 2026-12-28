# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""YUZU Creator Studio の MCP サーバ(試作): エージェント(Claude など)から、言葉の指示でスタジオを操作する口。
MCP を使う人だけのもの(agent/ にまとめ、依存の mcp は agent/requirements.txt。スタジオ本体は mcp が無くても動く)。

動いているスタジオ(既定 http://127.0.0.1:8700)の API を呼ぶだけで、スタジオ自体は何も変えない。人が画面で直す場所(人物の説明、
シーンのプロンプト、やり直し、結合し直し、編集タブ)はそのまま残り、エージェントは下書きと面倒な繰り返しを受け持つ。

起動(MCP の利用側が子プロセスとして起こす。stdio):
  Linux:   <スタジオ>/.venv/bin/python <スタジオ>/agent/mcp_server.py
  Windows: <スタジオ>\\.venv\\Scripts\\python.exe <スタジオ>\\agent\\mcp_server.py
環境変数: YCS_URL(スタジオの URL。既定は studio.toml / studio.local.toml の host・port)、YCS_LANG(ja / en。スタジオの返す文言の言語)。
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Literal, Optional, Union

import httpx
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from studio import __version__, media, styles
from studio.config import settings

# 画風は studio/styles.py の id だけ(MCP の入力スキーマで enum になる)。2026-12-21: 自由な文字列だったので、Gemma 4 E4B が
# create_music_video / generate_trial に style="photorealistic" を書き、studio が 400 で断った
StyleId = Literal[tuple(styles.STYLES)]

DEFAULT_URL = f"http://{'127.0.0.1' if settings.host in ('', '0.0.0.0', '::') else settings.host}:{settings.port}"
OUTPUTS_DIR = settings.root / "outputs"
TERMINAL_JOB = ("completed", "failed", "cancelled")
TERMINAL_PROJECT = ("completed", "failed", "cancelled")
POLL_S = 3.0
PREVIEW_FRAMES = 4             # 1 シーンから切り出すコマの数の既定(時間の順に横に並べる)
PREVIEW_FRAMES_MIN, PREVIEW_FRAMES_MAX = 2, 8   # preview_scenes の frames で選べる範囲(動きの大きいシーン・乗り物は 8 で細かく見る)
PREVIEW_BOX = 288              # 1 コマを収める正方形の一辺(px)。横長でも縦長でも同じくらいの大きさになる
PREVIEW_SHEET_WIDTH = 1600     # コマ数が多いときは、横幅がこれに収まるよう 1 コマを小さくする(8 コマで 200px)
PREVIEW_MAX_SCENES = 8         # 1 回に見せるシーンの数(画像が大きいとエージェントの文脈を圧迫する)
PREVIEW_LABEL_PX = 24
PREVIEW_IMAGE_PX = 768         # 生成した画像を見せるときの長辺(px)
PREVIEW_MAX_OUTPUTS = 4        # 1 つのジョブで見せる生成物の数
VIDEO_MODES = ("t2va", "fl2va", "ref2va")
DELETE_MAX = 100               # delete_media で一度に消せる数(間違いの被害を抑える。画面は 500)
log = logging.getLogger("studio.mcp")
NOT_RUNNING = ("YUZU Creator Studio is not running at {url}. Start it first (Windows: the desktop icon or run.bat; Linux: ./run.sh). "
               "/ スタジオが起動していません。先に起動してください")

INSTRUCTIONS = """Operate YUZU Creator Studio, a local app that makes images (MiniMax-H3-Image), videos and lip-synced music videos (MiniMax-H3),
music (ACE-Step), narrated short videos and simple edits on the user's own GPU.

Single pieces: generate_image (MiniMax-H3-Image), generate_video (one 5-15 s MiniMax-H3 clip), generate_music (ACE-Step),
generate_speech (AivisSpeech text-to-speech). cancel_job stops one of these; delete_media removes gallery items (permanently).
enhance_prompt rewrites a short idea into MiniMax's official prompt form for images or videos (in the Lite edition, whose images are FLUX 3,
an image prompt becomes a detailed FLUX 3 caption written by the bundled LLM); show the user the result first.
Finished images and videos come back as pictures you can look at; songs cannot be heard, so use listen_song to check one.
join_videos joins clips end to end, and upscale_media makes a finished image or video larger and sharper (many users do not know
this exists). For other edits such as trimming, edit the files yourself (for example with ffmpeg) into new files, never overwriting the
studio's outputs, then add the result with upload_media so the user sees it in the gallery.
Typical flow for a music video: find or make a song (list_media kind=audio, or generate_music) and one character image (list_media kind=image,
generate_image, or upload_media), then create_music_video, then wait_for_project. Short videos: create_short_video with a story and/or narration
(spoken by text-to-speech) and up to 4 images (role "person" = the speaker, "scenery" = places and objects).
Generation is slow on small GPUs (a 30-second music video takes about 6 minutes on a 96GB GPU and about 20 minutes on an 8-12GB GPU), so
start the work, tell the user, and check back with wait_for_project / get_project instead of blocking for long.
Before calling a video done, look at it with preview_scenes (frames of every scene) and check it; for whether the person is the
same as the reference image, use check_character (face embeddings) rather than judging by eye.
The human stays in charge of taste: show the user the result (file paths are local files they can open), and when they want changes,
use retry_scene with a new direction for that scene (get_project include_prompts=true shows each scene's direction) rather than
starting over; to change several scenes, pass render=false to each and then control_project action="resume" once. The studio wraps a direction in MiniMax's official H3 prompt format (the h3-prompt-writing skill in
github.com/MiniMax-AI/MiniMax-H3) and keeps its lip-sync / closed-mouth rules, so write only what is seen, in concrete English.
Messages from the studio are in Japanese unless YCS_LANG=en."""


class StudioError(ToolError):
    """スタジオが断った・応答しない。ToolError なので、この文がそのままエージェントに返る(ほかの例外は文が隠される)。"""


class StudioClient:
    def __init__(self, base_url: str = None, lang: str = None, transport: httpx.AsyncBaseTransport = None):
        self.base_url = (base_url or os.environ.get("YCS_URL") or DEFAULT_URL).rstrip("/")
        self.lang = (lang or os.environ.get("YCS_LANG") or "ja").strip().lower()
        self.transport = transport

    def _client(self, timeout: float = 60.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=self.transport,
                                 headers={"Accept-Language": "en" if self.lang == "en" else "ja"})

    async def call(self, method: str, path: str, *, json: Any = None, params: dict = None, files: Any = None,
                   timeout: float = 60.0) -> Any:
        try:
            async with self._client(timeout) as c:
                r = await c.request(method, path, json=json, params=params, files=files)
        except httpx.ConnectError:
            raise StudioError(NOT_RUNNING.format(url=self.base_url))
        except httpx.HTTPError as e:
            raise StudioError(f"Could not reach the studio: {type(e).__name__}: {e}")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text[:300]
            raise StudioError(f"The studio refused ({r.status_code}): {detail}")
        try:
            return r.json()
        except ValueError:
            return r.text

    async def download(self, path: str, timeout: float = 120.0) -> bytes:
        """生成物(/outputs/...)の中身を取る。この PC に無いとき(別の場所のスタジオを YCS_URL で指しているとき)に使う。"""
        try:
            async with self._client(timeout) as c:
                r = await c.get(path)
        except httpx.ConnectError:
            raise StudioError(NOT_RUNNING.format(url=self.base_url))
        except httpx.HTTPError as e:
            raise StudioError(f"Could not reach the studio: {type(e).__name__}: {e}")
        if r.status_code >= 400:
            raise StudioError(f"Could not download {path.split('?', 1)[0]} ({r.status_code})")
        return r.content


client = StudioClient()


# ---- プロンプト全文の検査 ----

SECTION_NAMES = ("subject_definitions", "summary", "retention_analysis", "detailed_description", "integrated_multimodal_description",
                 "overall_soundscape", "non_diegetic_music")
_LABEL = re.compile(r"<(?:Subject|Picture|Video|Audio) \d+>")


def prompt_problems(original: str, edited: str) -> list:
    """プロンプト全文を書き換えたときに、公式の形(MiniMax H3 の Ref2VA 6 項目・t2va 3 項目)が崩れていないかを見る(retry_scene の
    prompt の検査。画面で人が直すときは使わない)。
    元と同じ項目が同じ順にあること、[Shot 1] が 1 つで時刻が付いていないこと、参照の記号(<Subject N> など)が増えも減りもしないこと。"""
    def sections(text: str) -> list:
        return re.findall(r"(?m)^(" + "|".join(SECTION_NAMES) + r"):", text)
    problems = []
    if sections(edited) != sections(original):
        problems.append(f"sections must stay {sections(original)} in this order (got {sections(edited)})")
    markers = re.findall(r"\[Shot \d+\](?![),])", edited)      # 「(appears in [Shot 1])」のような参照は数えない
    if markers != ["[Shot 1]"]:
        problems.append("there must be exactly one [Shot 1] (one continuous shot, no cuts)")
    if re.search(r"\[Shot 1\]\s*At \d", edited):
        problems.append("[Shot 1] must not have a timestamp")
    before, after = set(_LABEL.findall(original)), set(_LABEL.findall(edited))
    if before != after:
        problems.append(f"reference labels must stay {sorted(before)} (got {sorted(after)})")
    return problems


# ---- 整形(エージェントに返す形。大きなものは省く) ----

def local_file(url: Optional[str]) -> Optional[str]:
    """/outputs/<path> の URL を、この PC のファイルの場所にする(あれば)。"""
    if not url or not url.startswith("/outputs/"):
        return None
    p = OUTPUTS_DIR / url.split("?", 1)[0][len("/outputs/"):]      # シーンの URL には ?v=<更新時刻> がつく
    return str(p) if p.is_file() else None


def media_view(rec: dict, detail: bool = False) -> dict:
    """ギャラリーの 1 件。detail = True(できたばかりの生成物)なら、プロンプト・キャプションを切らず、曲は使った歌詞も入れる。"""
    params = rec.get("params") or {}
    out = {"id": rec.get("id"), "kind": rec.get("kind"), "tab": rec.get("tab"), "filename": rec.get("filename"),
           "width": rec.get("width"), "height": rec.get("height"), "duration_s": rec.get("duration_s"),
           "url": client.base_url + rec["url"] if rec.get("url") else None, "file": local_file(rec.get("url"))}
    for key in ("prompt", "theme", "title", "caption"):
        if params.get(key):
            out[key] = str(params[key]) if detail else str(params[key])[:300]
    if rec.get("kind") == "audio":
        for key in ("bpm", "key_scale", "time_signature"):
            out[key] = params.get(key)
        if detail:
            out["lyrics"] = params.get("lyrics")
    return {k: v for k, v in out.items() if v not in (None, "")}


def job_view(job: dict, outputs: list = None) -> dict:
    out = {"job_id": job.get("id"), "kind": job.get("kind"), "status": job.get("status"), "message": job.get("message"),
           "progress": job.get("progress"), "error": job.get("error")}
    if outputs:
        out["outputs"] = outputs
    return {k: v for k, v in out.items() if v not in (None, "")}


def scene_finished(s: dict) -> bool:
    """できあがったシーンか。やり直し中・やり直しに失敗したシーンも、画面用に前のテイクの clip_url を持つので、
    clip_url だけでは決めない(前のテイクを新しい結果として見せてしまう。PR #3 のテイク履歴から)。"""
    return s.get("status") == "done" and bool(s.get("clip_url"))


def project_view(p: dict, include_prompts: bool = False) -> dict:
    out = {"project_id": p.get("id"), "title": p.get("title"), "state": p.get("state"), "message": p.get("message"),
           "progress": p.get("progress"), "error": p.get("error")}
    params = p.get("params") or {}
    if isinstance(params, dict):
        out["params"] = {k: params[k] for k in ("image_id", "song_id", "aspect", "quality", "lipsync", "style", "finish", "h3_config", "h3_look") if params.get(k) not in (None, "")}
    if p.get("warnings"):
        out["warnings"] = p["warnings"]          # 作ったときの H3 の構成・画の傾向と、今の設定が違う、など
    scenes = p.get("scenes")
    if isinstance(scenes, list):
        out["scenes"] = []
        for s in scenes:
            v = {"index": s.get("index"), "start": s.get("start"), "end": s.get("end"), "kind": s.get("kind"),
                 "status": s.get("status"), "elapsed_s": s.get("elapsed_s"), "error": s.get("error")}
            if scene_finished(s):
                v["clip_file"] = local_file(s["clip_url"])
            if include_prompts:
                if s.get("direction"):
                    v["direction"] = s["direction"]
                elif s.get("prompt"):
                    v["prompt"] = s["prompt"]      # 演出が保存されていない(古い制作・全文を画面で直した)シーンは全文
            out["scenes"].append({k: x for k, x in v.items() if x not in (None, "")})
    elif scenes is not None:
        out["scenes"] = scenes          # 一覧では数だけ
    output = p.get("output")
    if output:
        out["output"] = {"id": output.get("id"), "url": client.base_url + output["url"], "file": local_file(output.get("url")),
                         "duration_s": output.get("duration_s")}
    return {k: v for k, v in out.items() if v not in (None, "")}


def _kind(kind: str) -> str:
    k = str(kind or "").strip().lower().replace("-", "_")
    if k in ("mv", "music_video"):
        return "mv"
    if k in ("short", "short_video"):
        return "short"
    raise StudioError('kind must be "mv" (music video) or "short" (short video)')


async def _job_records(job: dict) -> list:
    """ジョブの生成物の台帳の記録(ギャラリーの並び)。"""
    ids = job.get("outputs") or []
    if not ids:
        return []
    recs = await client.call("GET", "/api/gallery", params={"limit": 200})
    by_id = {r["id"]: r for r in recs}
    return [by_id[i] for i in ids if i in by_id]


async def _media_file(url: str, tmp: Path, name: str) -> Path:
    """生成物のファイル。この PC にあればその場所、無ければ(別の場所のスタジオ)HTTP で tmp に取ってくる。"""
    local = local_file(url)
    if local is not None:
        return Path(local)
    path = tmp / name
    path.write_bytes(await client.download(url))
    return path


def _image_preview(path: Path) -> bytes:
    """画像を長辺 PREVIEW_IMAGE_PX 以下の JPEG にする(エージェントが見る用)。"""
    from PIL import Image as PILImage
    with PILImage.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((PREVIEW_IMAGE_PX, PREVIEW_IMAGE_PX))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def _previews(recs: list) -> list:
    """できた画像・動画を、エージェントが見られる画像にする(画像は縮小、動画は 4 コマ)。おまけなので、作れなければ飛ばす。"""
    ffmpeg, out = shutil.which("ffmpeg"), []
    with tempfile.TemporaryDirectory(prefix="ycs_preview_") as tmp:
        for rec in [r for r in recs if r.get("kind") in ("image", "video") and r.get("url")][:PREVIEW_MAX_OUTPUTS]:
            try:
                path = await _media_file(rec["url"], Path(tmp), rec.get("filename") or f"{rec.get('id')}.bin")
                if rec["kind"] == "image":
                    out.append(Image(data=await asyncio.to_thread(_image_preview, path), format="jpeg"))
                elif ffmpeg is not None:
                    strip = await asyncio.to_thread(_scene_strip, ffmpeg, path, rec.get("duration_s") or 0)
                    label = f"{rec.get('id')}  {float(rec.get('duration_s') or 0):.1f} s"
                    out.append(Image(data=await asyncio.to_thread(_contact_sheet, [(label, strip)]), format="jpeg"))
            except (StudioError, OSError, ValueError) as e:
                log.warning("生成物 %s を見せる画像にできませんでした: %s", rec.get("id"), e)
    return out


async def _wait_job(job_id: str, timeout_s: float) -> list:
    """ジョブを待ち(timeout_s まで)、[ジョブの様子(JSON), できた画像・動画の絵...] を返す。"""
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    while True:
        job = await client.call("GET", f"/api/jobs/{job_id}")
        if job.get("status") in TERMINAL_JOB or time.monotonic() >= deadline:
            break
        await asyncio.sleep(POLL_S)
    recs = await _job_records(job) if job.get("status") == "completed" else []
    view = job_view(job, [media_view(r, detail=True) for r in recs])
    return [json.dumps(view, ensure_ascii=False, indent=2), *await _previews(recs)]


# ---- 道具(MCP の tool。説明は英語: どの言語のエージェントにも読みやすいように) ----

async def studio_status() -> dict:
    """Show the studio's state: version, GPU and memory use, engines (loaded / stopped) and the jobs that are running or waiting."""
    s = await client.call("GET", "/api/status")
    jobs = await client.call("GET", "/api/jobs", params={"limit": 30})
    jobs = jobs.get("jobs", jobs) if isinstance(jobs, dict) else jobs
    gpu = s.get("gpu") or {}
    h3 = await _h3_settings()
    out = {"version": s.get("version"), "url": client.base_url,
            "gpu": {"name": gpu.get("name"), "used_mib": gpu.get("used_mib"), "total_mib": gpu.get("total_mib"), "mode": s.get("gpu_mode")},
            "ram": s.get("ram"),
            "engines": {n: c.get("state") for n, c in (s.get("components") or {}).items()},
            "active_jobs": [job_view(j) for j in jobs if j.get("status") not in TERMINAL_JOB]}
    if h3:
        out["h3"] = h3
    return out


async def _h3_settings() -> dict:
    """H3 の構成(standard / high48 / best_fast / best)・画の傾向(GET /api/h3/settings)。取れなければ空(状態の表示を落とさない)。"""
    try:
        r = await client.call("GET", "/api/h3/settings")
    except (StudioError, TypeError, ValueError):
        return {}
    if not isinstance(r, dict) or not r.get("available", True) and not r.get("config"):
        return {}
    out = {k: r[k] for k in ("config", "look", "look_applies", "finish_choices", "size_cap") if r.get(k) is not None}
    out.update({k: r[k] for k in ("warning", "budget_warning") if r.get(k)})        # 構成を倒した理由・利用枠が小さい知らせ(あるときだけ)
    cap = r.get("size_cap")
    if isinstance(cap, (int, float)) and cap > 0:
        out["size_cap_note"] = (f"video size is capped at width x height x seconds <= {int(cap)} pixel-seconds "
                                f"(about 1344x768 for {cap / (1344 * 768):.0f} s); to lift it the user switches to Best quality in the settings")
    return out


async def list_media(kind: str = "all", limit: int = 20) -> list:
    """List recent images, videos and songs in the studio's gallery (newest first). kind: "all", "image", "video" or "audio".
    Each item has an id (use it as song_id / image_id / reference), a local file path and the prompt or theme it was made with."""
    recs = await client.call("GET", "/api/gallery", params={"kind": kind, "limit": max(1, min(int(limit), 2000))})
    return [media_view(r) for r in recs]


async def upload_media(path: str) -> dict:
    """Add a local image, song (audio) or video file to the studio's gallery and return its record (use the id in other tools).
    Also the way to hand back something you edited yourself (for example with ffmpeg), so the user sees it in the gallery."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise StudioError(f"No such file: {p}")
    mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    with p.open("rb") as f:
        recs = await client.call("POST", "/api/uploads", files=[("files", (p.name, f, mime))], timeout=300.0)
    return media_view(recs[0])


async def generate_image(prompt: str, width: int = 1024, height: int = 1024, reference_ids: Optional[list[str]] = None,
                         steps: Optional[int] = None, seed: Optional[int] = None, style: StyleId = "none",
                         wait: bool = True, timeout_s: int = 600) -> list[Union[str, Image]]:
    """Make an image with MiniMax-H3-Image. With reference_ids (gallery image ids, up to 16) it edits / combines those images
    following the prompt; without, it draws from text. width/height 256-4096 (rounded to 32). steps: 2, 3 or 6 (default 6, best quality).
    For a better prompt, run enhance_prompt tab="image" first (MiniMax's official rules; in the Lite edition the bundled LLM writes a FLUX 3 caption instead). With wait=true it waits up to
    timeout_s seconds and returns the job (JSON) and the finished image itself, so you can look at it (the first run may also
    load the engine). For a music video character, keep the face clearly visible (front or three-quarter, upper body)."""
    params = {"prompt": prompt, "width": width, "height": height, "style": style}
    if reference_ids:
        params["references"] = list(reference_ids)
    if steps is not None:
        params["steps"] = steps
    if seed is not None:
        params["seed"] = seed
    kind = "h3image.edit" if reference_ids else "h3image.t2i"
    job = await client.call("POST", "/api/jobs", json={"tab": "image", "kind": kind, "params": params})
    return await _wait_job(job["id"], timeout_s if wait else 0)


async def generate_music(theme: str = "", lyrics: str = "", caption: str = "", genre: str = "J-POP", duration: int = 60,
                         instrumental: bool = False, language: str = "Japanese", wait: bool = True,
                         timeout_s: int = 900) -> list[Union[str, Image]]:
    """Make a song with ACE-Step. Give at least a theme (one line about the song); empty lyrics and caption are written by the
    studio's LLM following ACE-Step's rules. Your own lyrics use section tags such as [verse], [chorus], [bridge] (no
    timestamps, no romanization). caption = style description in English (genre, instruments, vocal, tempo). duration 10-300
    seconds. language: Japanese, English, Chinese, Korean, ... instrumental=true makes it without vocals. The result lists
    the lyrics and caption actually used, BPM and key; you cannot hear the song, so use listen_song to check it."""
    params = {"theme": theme, "lyrics": lyrics, "caption": caption, "genre": genre, "duration": duration,
              "instrumental": instrumental, "language": language}
    job = await client.call("POST", "/api/jobs", json={"tab": "music", "kind": "ace.simple", "params": params})
    return await _wait_job(job["id"], timeout_s if wait else 0)


async def get_job(job_id: str, wait_s: int = 0) -> list[Union[str, Image]]:
    """Check a job started by generate_image / generate_video / generate_music / generate_speech (optionally waiting up to
    wait_s seconds). A finished image or video comes back as a picture too."""
    return await _wait_job(job_id, wait_s)


async def cancel_job(job_id: str) -> dict:
    """Cancel a running or waiting job started by generate_image / generate_video / generate_music (for a music video or
    short video project use control_project action="cancel"). Returns the job's state (cancelling takes a moment)."""
    return job_view(await client.call("POST", f"/api/jobs/{job_id}/cancel"))


async def delete_media(ids: list[str]) -> dict:
    """Delete gallery items (ids from list_media or from a job's outputs) permanently, with their files: there is no trash.
    Only delete what the user asked to remove or your own failed attempts the user does not want. Items still used by a
    running job, a music video / short video project or an edit project are kept, with the reason under "refused"."""
    ids = [str(i) for i in ids or [] if str(i).strip()]
    if not ids:
        raise StudioError("Pass at least one gallery id")
    if len(ids) > DELETE_MAX:
        raise StudioError(f"Delete at most {DELETE_MAX} items per call")
    return await client.call("POST", "/api/gallery/delete", json={"ids": ids})


async def list_speakers() -> list:
    """List the text-to-speech voices (AivisSpeech): style_id and label "<speaker> / <style>". Starts the engine if needed."""
    return await client.call("GET", "/api/tts/speakers", timeout=300.0)


async def generate_speech(text: str, speaker: Optional[Union[int, str]] = None, speed: float = 1.0) -> dict:
    """Read text aloud with AivisSpeech (Japanese voices) and add the audio to the gallery (kind "audio"): a narration or a
    line of dialogue to use as a reference audio in generate_video (ref2va with vocal_lock) or to hand to the user.
    speaker: a style_id or part of a label from list_speakers (default: the first voice). speed 0.5-2.0. For a whole
    narrated video use create_short_video, which speaks the narration itself."""
    voices = await client.call("GET", "/api/tts/speakers", timeout=300.0)
    if not voices:
        raise StudioError("No text-to-speech voices are installed")
    if speaker in (None, ""):
        voice = voices[0]
    elif isinstance(speaker, int) or str(speaker).strip().isdigit():
        voice = next((v for v in voices if v["style_id"] == int(speaker)), None)
    else:
        want = str(speaker).strip().lower()
        voice = next((v for v in voices if want in v["label"].lower()), None)
    if voice is None:
        raise StudioError(f"No such voice: {speaker}. Voices: " + ", ".join(f'{v["style_id"]} = {v["label"]}' for v in voices[:40]))
    rec = await client.call("POST", "/api/tts", json={"text": text, "style_id": voice["style_id"], "speed": speed}, timeout=600.0)
    return {**media_view(rec, detail=True), "speaker": voice["label"], "text": text}


async def enhance_prompt(text: str, tab: str = "image", task: str = "t2va", reference_ids: Optional[list[str]] = None,
                         seconds: Optional[float] = None, width: Optional[int] = None, height: Optional[int] = None) -> dict:
    """Rewrite a short idea (any language) into MiniMax's official prompt form, using the engine's own rules: for tab="image",
    the MiniMax-H3-Image prompt-enhancement rules (with reference_ids, the edit rules; also suggests an aspect ratio); for
    tab="video", the official h3-prompt-writing skill (task "t2va", "fl2va" or "ref2va"; seconds = clip length). Returns
    {"prompt": ...}. In the Lite edition (images are FLUX 3 Klein) an image prompt is instead rewritten as a detailed FLUX 3
    caption by the bundled LLM only (no engine is started; the first call downloads BFL's published system prompt and can take
    minutes on a CPU); width/height (the size you will generate at) are passed to it as the canvas, and a "note" is returned
    when it had to fall back to a simple built-in instruction. Show it to the user and adjust it with them before generating.
    Starts the engine if needed (can take a few minutes the first time)."""
    tab = str(tab or "").strip().lower()
    if tab not in ("image", "video"):
        raise StudioError('tab must be "image" or "video"')
    body: dict = {"tab": tab, "text": text}
    if tab == "video":
        if task not in VIDEO_MODES:
            raise StudioError(f"task must be one of {list(VIDEO_MODES)}")
        body.update(mode="h3-official", task=task, lang="en", seconds=seconds)
    else:
        body["references"] = list(reference_ids or [])
        if width and height:
            body.update(width=int(width), height=int(height))
    r = await client.call("POST", "/api/enhance", json=body, timeout=900.0)
    out = {"prompt": r.get("text")}
    for key in ("aspect_ratio", "suggested_width", "suggested_height", "note"):
        if r.get(key):
            out[key] = r[key]
    return out


# 動画 1 本の寸法。MV と同じ表(studio/mv.py SIZES)。画角 × 品質。
VIDEO_SIZES = {
    "16:9": {"low": (512, 288), "fast": (768, 448), "standard": (1024, 576), "high": (1344, 768)},
    "9:16": {"low": (288, 512), "fast": (448, 768), "standard": (576, 1024), "high": (768, 1344)},
    "1:1": {"low": (384, 384), "fast": (512, 512), "standard": (768, 768), "high": (960, 960)},
    "4:5": {"low": (416, 512), "fast": (512, 640), "standard": (640, 800), "high": (768, 960)},
    "5:4": {"low": (512, 416), "fast": (640, 512), "standard": (800, 640), "high": (960, 768)},
}
ASPECT_RATIOS = {"16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1.0, "4:5": 0.8, "5:4": 1.25}


def nearest_aspect(width: float, height: float) -> str:
    ratio = width / height
    return min(ASPECT_RATIOS, key=lambda a: abs(ASPECT_RATIOS[a] - ratio))


async def _gpu_total_mib() -> Optional[int]:
    try:
        s = await client.call("GET", "/api/status")
        return int(((s.get("gpu") or {}).get("total_mib")) or 0) or None
    except (StudioError, TypeError, ValueError):
        return None


def video_quality_for(total_mib: Optional[int]) -> tuple[str, str]:
    """(指定が無いときの品質, 目安の上限)。VRAM 24GB 以上なら standard / high、それ未満は fast / standard。
    2026-12-05: LLM が参照画像の寸法(1920x1088)をそのまま渡し、48GB の GPU でも 5 秒に 414 秒かかった。指定は縮めない(ユーザーの意思)ので、
    道具の説明で「普段は渡さない」と伝える。"""
    if total_mib and total_mib >= 24000:
        return "standard", "high"
    return "fast", "standard"


async def _image_record(image_id: str) -> Optional[dict]:
    try:
        recs = await client.call("GET", "/api/gallery", params={"kind": "image", "limit": 2000})
    except StudioError:
        return None
    return next((r for r in recs if r.get("id") == image_id), None)


async def pick_video_resolution(resolution: Optional[str], image_ids: list) -> tuple[Optional[str], str]:
    """動画 1 本の寸法を決める。指定が無ければ、画像(最初のコマ・参照)の縦横比と GPU の VRAM から。指定があればそのまま。
    戻り値は (寸法, 知らせ)。寸法が None なら指定しない(エンジンの既定)。"""
    if resolution:
        return resolution, ""          # 指定があればそのまま(2026-12-05: ユーザーの指定なら縮めない、と決めた)
    total = await _gpu_total_mib()
    default_q, _ = video_quality_for(total)
    for image_id in image_ids:
        rec = await _image_record(image_id) if image_id else None
        if rec and rec.get("width") and rec.get("height"):
            w, h = VIDEO_SIZES[nearest_aspect(rec["width"], rec["height"])][default_q]
            return f"{w}x{h}", ""
    return None, ""


async def generate_video(prompt: str, mode: str = "t2va", seconds: float = 5, resolution: Optional[str] = None,
                         reference_ids: Optional[list[str]] = None, first_image_id: Optional[str] = None,
                         last_image_id: Optional[str] = None, vocal_lock: bool = False, seed: Optional[int] = None,
                         style: StyleId = "none", finish: str = "standard", wait: bool = True, timeout_s: int = 1800) -> list[Union[str, Image]]:
    """Make one 5-15 second clip with sound with MiniMax-H3 (for a whole song use create_music_video). On 8-12GB GPUs keep
    seconds=5 unless the user asks for more. The size limit depends on the PC and on the studio's H3 setup (for example a
    32GB GPU in the standard setup allows about 1344x768 for 15 s). If the studio refuses (the message contains "switch to Best
    quality in the settings" / "最高画質に切り替えれば"), you cannot change the setup yourself: call again with a smaller
    resolution or fewer seconds. The user changes the setup on the studio's settings screen. To continue an existing
    video, first extract_frame(its id) and use that image as first_image_id (mode becomes "fl2va" automatically). mode:
    "t2va" from text; "fl2va" from a first and/or last frame (first_image_id / last_image_id, gallery image ids);
    "ref2va" from references (reference_ids: gallery images, videos and audio, up to 9 / 3 / 3; in the prompt write
    <Picture 1>, <Video 1>, <Audio 1> ... numbered per kind in the order given). vocal_lock (ref2va with audio) keeps that
    audio as the clip's sound and syncs the mouth; seconds=0 then follows the audio's length. resolution: normally omit it; the
    studio picks a size from the first/reference image's aspect and this GPU's VRAM (for example 1024x576 or 768x448). Give one
    only when the user asks for a size or shape (never copy the reference image's pixel size: 1920x1088 takes about 7 minutes
    for 5 seconds even on a 48GB GPU). finish (ref2va only): "standard" (default) or "fast". fast is for previews: it reads the
    reference images smaller, so the face drifts a little from the reference (only applies in the studio's standard H3 setup).
    For a better prompt, run enhance_prompt tab="video"
    first. With wait=true it returns the job (JSON) and 4 frames of the clip to look at. Slow on small GPUs."""
    mode = str(mode or "").strip().lower()
    if mode not in VIDEO_MODES:
        raise StudioError(f"mode must be one of {list(VIDEO_MODES)}")
    finish = _finish(finish)          # 不正な値は、モードによらず断る(送るのは ref2va のときだけ)
    # 2026-12-05: E4B が first_image_id を渡しながら mode を省いた(既定 t2va)ので、抜き出した最後のコマが使われない動画ができた。
    # 引数から mode を導く: 最初・最後のコマがあれば fl2va、参照があれば ref2va(t2va にそれらを渡す意味は無い)
    if mode == "t2va" and (first_image_id or last_image_id):
        mode = "fl2va"
    elif mode == "t2va" and reference_ids:
        mode = "ref2va"
    params: dict = {"prompt": prompt, "seconds": seconds, "style": style}
    # 2026-12-04: 画角を指定しないと正方形(768x768)になり、横長の最初のコマが縦に伸びた。2026-12-05: 参照画像の寸法をそのまま渡すと遅すぎる。
    # 画像の縦横比と GPU の VRAM から寸法を決め、大きすぎる指定は縮める
    images = [first_image_id, last_image_id] if mode == "fl2va" else list(reference_ids or []) if mode == "ref2va" else []
    resolution, note = await pick_video_resolution(resolution, [i for i in images if i])
    if resolution:
        params["resolution"] = resolution
    if seed is not None:
        params["seed"] = seed
    if mode == "fl2va":
        params.update(first_image=first_image_id, last_image=last_image_id)
    if mode == "ref2va":
        params.update(references=list(reference_ids or []), vocal_lock=bool(vocal_lock))
        if finish != "standard":
            params["finish"] = "fast"
    job = await client.call("POST", "/api/jobs", json={"tab": "video", "kind": f"h3.{mode}", "params": params})
    out = await _wait_job(job["id"], timeout_s if wait else 0)
    if note:
        out = [note] + list(out)
    return out


async def listen_song(song_id: str, listen: bool = True) -> dict:
    """Have the studio's LLM listen to a song (two 30-second excerpts) and report what it hears: language, genre, mood,
    instruments, vocal and tempo (it does not transcribe lyrics), plus a short description of the song's world. Use it to
    check a generated song before using it (for example that it has vocals and the requested genre). Runs on the CPU
    (20-60 s); the first use downloads the LLM's audio part (about 0.56GB). listen=false skips the listening and describes
    the song from its title, lyrics and tags only (fast)."""
    r = await client.call("POST", "/api/mv/describe/song", json={"song_id": song_id, "listen": bool(listen)}, timeout=600.0)
    return {"heard": r.get("listen"), "description": r.get("text")}


async def describe_image(image_id: str) -> dict:
    """Have the studio's LLM describe a gallery image as a music-video character: appearance, clothing, art style, and the
    facts it is sure of (for the character field of create_music_video). Returns {"text": ..., "facts": {...}}."""
    r = await client.call("POST", "/api/mv/describe/image", json={"image_id": image_id}, timeout=600.0)
    return {"text": r.get("text"), "facts": r.get("facts")}


async def extract_frame(media_id: str, t: Optional[float] = None) -> dict:
    """Save one frame of a gallery video as a new gallery image and return its record (use the id in other tools). t: seconds
    into the video; omit for the last frame. This is how to CONTINUE a video: extract_frame(video id) for its last frame, then
    generate_video mode "fl2va" with first_image_id=<that image id> and the same prompt (plus what happens next). Cheap (no GPU)."""
    body = {"t": float(t)} if t is not None else {}
    return media_view(await client.call("POST", f"/api/gallery/{media_id}/frame", json=body, timeout=60.0))


async def upscale_media(media_id: str, scale: int = 2, method: str = "auto", strength: Optional[float] = None) -> dict:
    """Upscale a finished image or video in the gallery (scale 2, 3 or 4). Keep method "auto" (the installed fast upscaler) unless the
    user names one: "rtxvsr", "realesrgan", "seedvr2" (slow) or "relayvsr" (slow, videos only, scale 2 only). strength (0-1, only for
    relayvsr) is how much detail it adds; leave it out for the studio's setting. If the method is not installed the call is refused with
    the reason: the user installs it with the Install button (入れる) in the studio's Upscale panel. Returns the job (JSON); follow it with
    get_job. The result is added to the gallery as a new item."""
    body = {"scale": int(scale), "method": method, **({} if strength is None else {"strength": strength})}
    r = await client.call("POST", f"/api/gallery/{media_id}/upscale", json=body, timeout=120.0)
    return {**job_view(r), "job_id": r.get("id") or r.get("job_id"), "status": r.get("status") or "queued"}


async def join_videos(media_ids: list[str], name: str = "") -> dict:
    """Join two or more gallery videos end to end, in the given order, into one new video (the studio's edit tab does the work:
    original sound kept, size follows the first video). Returns the export job: follow it with get_job; the finished video
    appears in the gallery. For trimming, subtitles or volume use the edit tab or create_edit."""
    r = await client.call("POST", "/api/edit/join", json={"ids": list(media_ids or []), "name": name}, timeout=120.0)
    job = r.get("job") or {}
    return {"edit_id": r.get("id"), "job_id": job.get("id"), "status": job.get("status"), "clips": len((r.get("state") or {}).get("clips") or [])}


async def create_edit(name: str, state: dict) -> dict:
    """Low-level: create a simple edit project (clips in order + audio) in the studio's edit tab from a state dict
    {"clips": [...], "audio": {"mode": ..., "song_id": ..., "song_db": ...}}. Used by the creator agent's finishing step;
    get_edit shows it, export_edit renders it to one video."""
    return await client.call("POST", "/api/edit", json={"name": name, "state": state}, timeout=120.0)


async def get_edit(edit_id: str) -> dict:
    """Low-level: show an edit project (clips, audio, output)."""
    return await client.call("GET", f"/api/edit/{edit_id}")


async def export_edit(edit_id: str) -> dict:
    """Low-level: render an edit project to one video (returns the job; follow it with get_job)."""
    return await client.call("POST", f"/api/edit/{edit_id}/export", json={}, timeout=120.0)


def _finish(value) -> str:
    """finish(仕上がり)は "standard" か "fast"。省略は標準。"""
    v = str(value or "standard").strip().lower()
    if v not in ("standard", "fast"):
        raise StudioError('finish must be "standard" or "fast"')
    return v


async def create_music_video(song_id: str, image_id: str, character: str = "", concept: str = "", aspect: str = "16:9",
                             quality: str = "fast", lipsync: bool = True, style: StyleId = "none", background_text: str = "auto",
                             seed: Optional[int] = None, ignore_face_check: bool = False, finish: str = "standard") -> dict:
    """Start a music video from a song (gallery audio id) and one character image (gallery image id). The studio splits the song
    into 5-10 second scenes, writes the direction with its LLM and renders each scene with MiniMax-H3; with lipsync=true the
    character sings the vocals. aspect: 16:9, 9:16, 1:1, 4:5 or 5:4. quality (= the Resolution box in the UI): low (512px), fast (768px), standard (1024px), high.
    style: none, real, cinema, drama, anime, anime_flat (simple anime with flat colors), illust, sketch, watercolor, oil, cg3d. character / concept override the
    automatic descriptions (look of the person / world of the song). If the studio's face-check tool finds no face in the image,
    the request is refused (409) so that a non-person image is not used by mistake; ask the user, and pass ignore_face_check=true
    only when they confirm the image really is the character (anime styles may not be detected). finish: "standard" (default) or
    "fast": fast is for previews, it reads the reference images smaller so the face drifts a little from the reference (only applies in
    the studio's standard H3 setup). Returns the project; follow it with wait_for_project."""
    body = {"song_id": song_id, "image_id": image_id, "character": character, "concept": concept, "aspect": aspect,
            "quality": quality, "lipsync": lipsync, "style": style, "background_text": background_text, "seed": seed,
            "finish": _finish(finish), "face_check": not ignore_face_check}
    return project_view(await client.call("POST", "/api/mv", json=body))


async def create_short_video(story: str = "", narration: str = "", song_id: str = "", images: Optional[list[dict]] = None,
                             aspect: str = "9:16", quality: str = "fast", length_s: Optional[float] = None, subtitles: bool = True,
                             style: StyleId = "none", final_audio: str = "auto", ignore_face_check: bool = False,
                             finish: str = "standard") -> dict:
    """Start a short story video of 30 seconds or more (length_s 30-3600). For ONE clip of 5-15 seconds, use generate_video
    instead (mode "ref2va" with reference_ids=[the image] and <Picture 1> in the prompt, or "fl2va" with first_image_id).
    story: what happens (any language). narration: words to be spoken by text-to-speech (the
    person image, if any, lip-syncs them; without a person it becomes an off-screen voice-over). song_id: background music.
    images: up to 4 items like {"id": "<gallery image id>", "role": "person" | "scenery", "description": "optional"}
    (one person at most). length_s: length when there is neither song nor narration (30-3600 s; never below 30). subtitles burns the
    narration in as captions. A "person" image with no detectable face is refused (409) unless ignore_face_check=true (see
    create_music_video). finish: "standard" (default) or "fast" (for previews: the reference images are read smaller, so the face
    drifts a little from the reference; only applies in the studio's standard H3 setup). Returns the project; follow it with
    wait_for_project."""
    body = {"story": story, "narration": narration, "song_id": song_id, "images": images or [], "aspect": aspect,
            "quality": quality, "length_s": length_s, "subtitles": subtitles, "style": style, "final_audio": final_audio,
            "finish": _finish(finish), "face_check": not ignore_face_check}
    return project_view(await client.call("POST", "/api/short", json=body))


async def list_projects(kind: str = "mv", limit: int = 10) -> list:
    """List music video (kind "mv") or short video (kind "short") projects, newest first."""
    items = await client.call("GET", f"/api/{_kind(kind)}")
    return [project_view(p) for p in items[:max(1, int(limit))]]


async def get_project(project_id: str, kind: str = "mv", include_prompts: bool = False) -> dict:
    """Show a music video ("mv") or short video ("short") project: state, progress, each scene and the finished file.
    include_prompts=true adds each scene's direction (the part written for that scene: composition, place and light, action,
    camera), to rewrite one and pass it to retry_scene. A scene whose prompt was edited as a whole shows the full prompt instead."""
    return project_view(await client.call("GET", f"/api/{_kind(kind)}/{project_id}"), include_prompts)


async def wait_for_project(project_id: str, kind: str = "mv", timeout_s: int = 300) -> dict:
    """Wait until the project finishes (or timeout_s seconds pass, at most 1800) and return its state. Call it again to keep waiting."""
    deadline = time.monotonic() + max(0, min(int(timeout_s), 1800))
    path = f"/api/{_kind(kind)}/{project_id}"
    while True:
        p = await client.call("GET", path)
        if p.get("state") in TERMINAL_PROJECT or time.monotonic() >= deadline:
            return project_view(p)
        await asyncio.sleep(POLL_S)


async def retry_scene(project_id: str, index: int, kind: str = "mv", direction: Optional[str] = None, prompt: Optional[str] = None,
                      seed: Optional[int] = None, render: bool = True, finish: Optional[str] = None) -> dict:
    """Re-render one scene (index starts at 1). direction (recommended) replaces only what the scene shows: start from the
    direction given by get_project include_prompts=true, change only what the user asked, and write about 120-180 words of
    concrete English (composition and where the character is, the place and its light, the action and how it changes, camera
    movement; concrete details rather than words like "cinematic"). Naming a framing (wide shot, profile, from behind ...)
    chooses it for a scene without singing; singing / speaking scenes always keep the mouth visible. The studio rebuilds the
    official H3 prompt around it. prompt replaces the whole H3 prompt instead (advanced: it must keep the same sections, one
    [Shot 1] without a timestamp and the same <Subject N> / <Picture N> / <Audio N> labels, or it is refused). With neither,
    a new seed gives a different take. When all scenes are done the video is assembled again automatically.
    render=false only saves the change and marks the scene as not rendered (the project pauses if it is not running): use it
    to edit several scenes first, then control_project action="resume" renders them all in one go. The scene uses the project's
    finish; pass finish ("standard" or "fast") to change it for the project (fast is for previews: the face drifts a little from
    the reference). If the studio's H3 settings changed since the project was made, the project shows a warning."""
    path = f"/api/{_kind(kind)}/{project_id}"
    if direction is not None and prompt is not None:
        raise StudioError("Pass either direction or prompt, not both")
    if prompt is not None:
        proj = await client.call("GET", path)
        original = next((s.get("prompt") or "" for s in proj.get("scenes") or [] if s.get("index") == int(index)), "")
        problems = prompt_problems(original, prompt) if original else []
        if problems:
            raise StudioError("The edited prompt breaks the official H3 format: " + "; ".join(problems)
                              + ". Pass only the scene's direction instead (retry_scene direction=...).")
    body = {"direction": direction, "prompt": prompt, "seed": seed, "render": bool(render)}
    if finish not in (None, ""):
        body["finish"] = _finish(finish)
    return project_view(await client.call("POST", f"{path}/scenes/{int(index)}/retry", json=body))


async def control_project(project_id: str, action: str, kind: str = "mv") -> dict:
    """pause, resume, cancel or reassemble a project. reassemble joins the finished scenes into the video again."""
    action = str(action).strip().lower()
    if action not in ("pause", "resume", "cancel", "reassemble"):
        raise StudioError('action must be "pause", "resume", "cancel" or "reassemble"')
    return project_view(await client.call("POST", f"/api/{_kind(kind)}/{project_id}/{action}"))


def preview_box(frames: int) -> int:
    """1 コマを収める正方形の一辺。4 コマまでは PREVIEW_BOX、それより多ければ横幅が PREVIEW_SHEET_WIDTH に収まる大きさ。"""
    return min(PREVIEW_BOX, PREVIEW_SHEET_WIDTH // max(1, frames))


def _scene_strip(ffmpeg: str, clip: Path, duration: float, frames: int = PREVIEW_FRAMES):
    """1 シーンの動画から frames コマを切り出し、横に並べた画像(Pillow)にする。コマは等分した区間の真ん中の時刻
    (6 秒・4 コマなら 0.75・2.25・3.75・5.25 秒)。1 コマずつ時刻を指定して取る(fps フィルタでまとめて取ると、端数でコマが 1 つ欠けた)。
    長さは ffprobe で読み、読めなければ duration(シーンの区間)を使う。"""
    from PIL import Image as PILImage
    length = media.probe(clip).get("duration_s") or max(float(duration or 0.0), 0.5)
    box, shots = preview_box(frames), []
    for i in range(frames):
        cmd = [ffmpeg, "-v", "error", "-ss", f"{length * (i + 0.5) / frames:.3f}", "-i", str(clip), "-frames:v", "1",
               "-vf", f"scale={box}:{box}:force_original_aspect_ratio=decrease", "-f", "image2pipe", "-vcodec", "png", "-"]
        out = subprocess.run(cmd, capture_output=True, timeout=60)
        if out.returncode != 0 or not out.stdout:
            raise StudioError(f"ffmpeg could not read {clip.name}: {out.stderr.decode(errors='replace').strip()[:200]}")
        shots.append(PILImage.open(io.BytesIO(out.stdout)).convert("RGB"))
    strip = PILImage.new("RGB", (sum(f.width for f in shots), max(f.height for f in shots)))
    x = 0
    for f in shots:
        strip.paste(f, (x, 0))
        x += f.width
    return strip


def _contact_sheet(rows: list) -> bytes:
    """[(見出し, 画像), ...] を縦に積み、各行の上に見出しを書いた JPEG にする。"""
    from PIL import Image as PILImage, ImageDraw, ImageFont
    font = ImageFont.load_default(size=16)
    width = max(img.width for _, img in rows)
    sheet = PILImage.new("RGB", (width, sum(PREVIEW_LABEL_PX + img.height for _, img in rows)), (24, 24, 24))
    draw, y = ImageDraw.Draw(sheet), 0
    for label, img in rows:
        draw.text((6, y + 3), label, fill=(240, 240, 240), font=font)
        sheet.paste(img, (0, y + PREVIEW_LABEL_PX))
        y += PREVIEW_LABEL_PX + img.height
    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=80)
    return buf.getvalue()


async def preview_scenes(project_id: str, kind: str = "mv", scenes: Optional[list[int]] = None,
                         frames: int = PREVIEW_FRAMES) -> list[Union[str, Image]]:
    """Look at a music video ("mv") or short video ("short"): returns one image with a row per finished scene (labelled
    "Scene N", frames left to right in time) and a short note. Use it before calling the video done and after retry_scene.
    Check the people: the same face and clothes in every scene, singing / speaking scenes move the mouth, scenes without
    singing keep it closed, no duplicated person, no garbled faces or hands. Check the world: vehicles, buildings and other
    objects keep their shape (a train must not melt or flatten into a wall), people stand only where people can be (not
    on rails, between moving trains or in mid-air), the framing is not the same in every scene, no text in the picture.
    scenes: scene numbers to show (default all finished ones, at most 8 per call). frames: 2-8 per scene (default 4);
    use 8 for scenes with vehicles or large motion, since things can change between the frames you see."""
    if not PREVIEW_FRAMES_MIN <= int(frames) <= PREVIEW_FRAMES_MAX:
        raise StudioError(f"frames must be {PREVIEW_FRAMES_MIN}-{PREVIEW_FRAMES_MAX}")
    frames = int(frames)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise StudioError("ffmpeg is not installed on this PC, so the scenes cannot be previewed")
    proj = await client.call("GET", f"/api/{_kind(kind)}/{project_id}")
    all_scenes = [s for s in proj.get("scenes") or [] if isinstance(s, dict)]
    wanted = {int(i) for i in scenes} if scenes else None
    chosen = [s for s in all_scenes if wanted is None or s.get("index") in wanted]
    ready = [s for s in chosen if scene_finished(s)]
    waiting = [s.get("index") for s in chosen if not scene_finished(s)]
    if not ready:
        raise StudioError("No finished scenes to show yet" + (f" (not rendered: {waiting})" if waiting else ""))
    shown, later = ready[:PREVIEW_MAX_SCENES], [s.get("index") for s in ready[PREVIEW_MAX_SCENES:]]
    rows = []
    with tempfile.TemporaryDirectory(prefix="ycs_preview_") as tmp:
        for s in shown:
            clip = await _media_file(s["clip_url"], Path(tmp), f"scene_{s['index']}.mp4")
            duration = float(s.get("end") or 0) - float(s.get("start") or 0)
            strip = await asyncio.to_thread(_scene_strip, ffmpeg, clip, duration, frames)
            label = f"Scene {s['index']}  {s.get('kind') or ''}  {float(s.get('start') or 0):.1f}-{float(s.get('end') or 0):.1f} s"
            rows.append((label, strip))
    note = (f"Project {project_id}: rows top to bottom are scenes {[s['index'] for s in shown]}, "
            f"{frames} frames each, left to right in time.")
    if waiting:
        note += f" Not rendered yet: {waiting}."
    if later:
        note += f" More scenes: call again with scenes={later[:PREVIEW_MAX_SCENES]}."
    return [note, Image(data=await asyncio.to_thread(_contact_sheet, rows), format="jpeg")]


async def list_scene_takes(project_id: str, index: int, kind: str = "mv",
                           preview_ids: Optional[list[str]] = None, frames: int = PREVIEW_FRAMES) -> list[Union[str, Image]]:
    """List saved takes for one MV or short scene and identify the active take.
    Set preview_ids to one or two listed IDs to compare their frames in a labelled contact sheet."""
    result = await client.call("GET", f"/api/{_kind(kind)}/{project_id}/scenes/{int(index)}/takes")
    note = json.dumps(result, ensure_ascii=False)
    if not preview_ids:
        return [note]
    if len(preview_ids) > 2 or len(set(preview_ids)) != len(preview_ids):
        raise StudioError("Choose one or two distinct take IDs to preview")
    if not PREVIEW_FRAMES_MIN <= int(frames) <= PREVIEW_FRAMES_MAX:
        raise StudioError(f"frames must be {PREVIEW_FRAMES_MIN}-{PREVIEW_FRAMES_MAX}")
    takes = {take["id"]: take for take in result["takes"]}
    if any(take_id not in takes for take_id in preview_ids):
        raise StudioError("A requested take is no longer available")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise StudioError("ffmpeg is not installed on this PC, so the takes cannot be previewed")
    rows = []
    with tempfile.TemporaryDirectory(prefix="ycs_takes_") as tmp:
        for i, take_id in enumerate(preview_ids):
            clip = await _media_file(takes[take_id]["clip_url"], Path(tmp), f"take_{i}.mp4")
            strip = await asyncio.to_thread(_scene_strip, ffmpeg, clip, result["duration"], int(frames))
            active = " (active)" if take_id == result["active_take_id"] else ""
            rows.append((f"Scene {index} - {take_id}{active}", strip))
    return [note, Image(data=await asyncio.to_thread(_contact_sheet, rows), format="jpeg")]


async def select_scene_take(project_id: str, index: int, take_id: str, kind: str = "mv") -> dict:
    """Adopt a saved take from list_scene_takes without regenerating it. A complete project reassembles automatically."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", take_id):
        raise StudioError("take_id must be an ID from list_scene_takes")
    proj = await client.call("POST", f"/api/{_kind(kind)}/{project_id}/scenes/{int(index)}/takes/{take_id}/select")
    return {**project_view(proj), "active_take_id": take_id}


async def check_character(project_id: str, kind: str = "mv", scenes: Optional[list[int]] = None, frames: int = 6) -> dict:
    """Deterministic face check of a music video / short video: compares the project's reference person image with frames of each
    finished scene using a face-embedding model (insightface ArcFace), not the LLM's eyes. Returns per scene: sim_max / sim_mean
    (cosine similarity), found (frames with a face), multi (frames with 2+ faces) and a verdict: "same" (sim_max >= 0.45),
    "different" (<= 0.25), "uncertain" (between), "no_face" (no face in the frames) or "no_reference_face" (the reference image
    has no face, e.g. it is not a person). Use these numbers as the basis for identity judgements in record_scene_check; look at
    preview_scenes only for composition and action. Needs the face-check tool installed in the studio (setup --only facecheck)."""
    body = {"scenes": [int(i) for i in scenes] if scenes else None, "frames": int(frames)}
    r = await client.call("POST", f"/api/{_kind(kind)}/{project_id}/facecheck", json=body, timeout=900.0)
    out = {"project_id": project_id, "image_id": r.get("image_id"), "reference_face_found": bool(r.get("reference", {}).get("found")),
           "thresholds": r.get("thresholds"), "scenes": [{k: v for k, v in s.items() if k != "sims"} for s in r.get("scenes", [])]}
    if not out["reference_face_found"]:
        out["note"] = "The reference image contains no detectable face, so identity cannot be checked; do not call the character consistent."
    return out


TOOLS = (studio_status, list_media, upload_media, delete_media, enhance_prompt, generate_image, generate_video, generate_music,
         list_speakers, generate_speech, get_job, cancel_job, listen_song, describe_image, extract_frame, join_videos, upscale_media, create_edit, get_edit, export_edit,
         create_music_video, create_short_video, list_projects, get_project, wait_for_project, preview_scenes, retry_scene,
         list_scene_takes, select_scene_take, control_project, check_character)


def build_server():
    from mcp.server.mcpserver import MCPServer
    server = MCPServer(name="yuzu-creator-studio", title="YUZU Creator Studio", version=__version__, instructions=INSTRUCTIONS)
    for fn in TOOLS:
        server.add_tool(fn)
    logging.getLogger("httpx").setLevel(logging.WARNING)     # MCPServer が INFO で出すようにするので、問い合わせのたびの行を止める
    return server


def main() -> None:
    build_server().run("stdio")


if __name__ == "__main__":
    main()
