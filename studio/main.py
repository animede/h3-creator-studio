# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""管理役の FastAPI アプリ。画面(web/)と JSON API を 1 オリジンで配る。"""
import argparse
import asyncio
import httpx
import contextlib
import json
import logging
import mimetypes
import re
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal, Optional

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent_llm, angles, edition, editclip, estimate, facecheck, genres, h3cache, h3config, h3imgcache, i18n, mv_audio, mvinstall, presets, procman, samples, serve, styles, upscale
from . import plan as plan_mod
from . import plancheck, plankinds, scenecheck
from . import storage as storage_mod
from .components import ComponentNotInstalled, agent_installed, all_specs
from . import __version__
from .config import REPO_ROOT, settings
from .edit import EditManager, ExportBusy
from .enhance import EnhanceError, enhance_prompt
from .genres import GenreError
from . import gpu
from .gpu import GpuMonitor
from .handlers import HANDLERS
from .jobs import TERMINAL, Ctx, JobRunner, should_free_cpu, total_ram_bytes
from .ledger import Ledger
from .llm import Llm, LlmError, model_of
from .mv import Director, concept_from_song, pick_image, pick_song, song_has_info, take_file
from .mv import description_prompt as mv_description_prompt
from .mvdescribe import describe_character, listen_song, propose_concept
from .presets import PresetError
from .samples import SampleError
from .scheduler import Scheduler
from .short import ShortDirector, propose_narration
from .handlers import ace as ace_handler
from .handlers import h3 as h3_handler
from .handlers import acecpp as acecpp_handler
from .handlers import acemusic as acemusic_handler
from .handlers import upscale as upscale_handler
from .songplan import SongPlanError, make_caption, make_plan
from .tts import Tts, TtsError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class _QuietPolling(logging.Filter):
    """画面が 1〜2 秒おきに取りに来る状態・進捗のアクセスログは出さない(端末が埋まって肝心の行が見えなくなる)。"""
    _QUIET = ("/api/status", "/i18n.js", "/api/jobs/", "/api/jobs?", "/api/operations/", "/api/gallery", "/api/llm/status",
              "/api/components/", "/api/mv", "/api/short", "/api/edit", "/api/upscale", "/api/presets", "/api/samples", "/outputs/", "/samples/", "/app.js", "/style.css", "/gallery.js", "/upscale.js", "/jobs.js", "/eta.js", "/plan.js", "/check.js",
              "/presets.js", "/samples.js", "/image.js", "/video.js", "/music.js", "/mv.js", "/short.js", "/edit.js", "/dnd.js", "/viz.js", "/help.js", "/api/help", "/docs/img/", "/favicon.ico")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ('"GET ' in msg and any(q in msg for q in self._QUIET))


logging.getLogger("uvicorn.access").addFilter(_QuietPolling())

OUTPUTS_DIR = settings.root / "outputs"
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_KINDS = {"image": "image", "video": "video", "audio": "audio"}   # MIME の大分類 -> 台帳の kind


@asynccontextmanager
async def lifespan(app: FastAPI):
    asyncio.get_running_loop().set_exception_handler(serve.quiet_connection_reset)
    app.state.sched = sched = Scheduler()
    # 外付け SSD に置いた重み(studio/storage.py)。管理役の起動時に、つながっているかを確かめて知らせる(取り直しは自動ではしない)
    app.state.storage = getattr(sched, "storage", None) or storage_mod.Storage(settings)
    if storage_mod.mode(settings) == "external":
        ok = app.state.storage.connected(refresh=True)
        (logging.getLogger("studio.main").info if ok else logging.getLogger("studio.main").warning)(
            "外付けの重みの倉庫: %s(%s)", storage_mod.external_root(settings), "つながっています" if ok else "つながっていません")
    # RAM の少ない PC では、切り替えで降ろしたエンジンのプロセスも止める([gpu] stop_on_switch。auto は free_cpu_engines と同じく 32GiB 未満)
    sched.stop_on_switch = should_free_cpu(settings.stop_on_switch, total_ram_bytes())
    if sched.stop_on_switch:
        logging.getLogger("studio.main").info("RAM が少ないので、エンジンを切り替えるときは降ろしたエンジンを止めます([gpu] stop_on_switch)")
    app.state.ledger = ledger = Ledger(OUTPUTS_DIR)
    stale = await asyncio.to_thread(ledger.remove_stale_parts)        # 前回の強制終了で残った作りかけ(*.part)。起動時はまだ何も書いていない
    if stale:
        logging.getLogger("studio.main").info("作りかけのファイル(*.part)を %d 個消しました", stale)
    # ギャラリーの拡大の作業フォルダ(outputs/upscale/<ジョブの ID>)。ジョブは再起動で消えるので、残っているのは強制終了の残り(コマの PNG)だけ
    await asyncio.to_thread(shutil.rmtree, OUTPUTS_DIR / upscale.WORK_DIRNAME, True)
    app.state.tts = Tts(sched, ledger, OUTPUTS_DIR)
    app.state.llm = llm = Llm(settings)
    app.state.jobs = runner = JobRunner(Ctx(sched, ledger, OUTPUTS_DIR, llm=llm, tts=app.state.tts,
                                                 free_cpu_engines=settings.free_cpu_engines), HANDLERS)
    app.state.mv = director = Director(runner, ledger, OUTPUTS_DIR)
    director.scene_check = scenecheck.SceneCheck(llm, director)      # 縦長のシーンの横倒しの確かめ(制作案のチェックを入れて作ったとき)
    director.restore()       # 再起動で途切れた MV の制作は、一時停止にして残す
    runner.on_finished(_record_timing)       # 動画の生成にかかった時間を残す(予想時間に使う)
    app.state.short = short_director = ShortDirector(runner, ledger, OUTPUTS_DIR)
    short_director.scene_check = scenecheck.SceneCheck(llm, short_director)
    director.completed_hooks.append(lambda pid: _auto_facecheck(director, pid))             # 完成したら顔照合して札を出す(道具があれば)
    short_director.completed_hooks.append(lambda pid: _auto_facecheck(short_director, pid))
    short_director.restore()       # ショート動画も同じ
    app.state.samples = samples.load_samples()      # 同梱のサンプル(samples/*/sample.json)。読めないものは警告を出して飛ばす
    app.state.edit = EditManager(runner, ledger, OUTPUTS_DIR, settings)      # 編集タブ(ジョブは再起動で消えるので、復元するものは無い)
    app.state.mvinstall = installer = mvinstall.ToolsInstaller()     # MV の音声処理の道具を画面から入れる(同時に 1 つ)
    app.state.installers = {mvinstall.MVTOOLS: installer}            # 画面から入れる道具の導入役(target ごと。拡大の道具は _installer が足す)
    # GPU の仕事が走っている(待っている)間と、AI 拡大の道具が GPU を押さえている間は、LLM は CUDA を隠して CPU だけで動く
    llm.busy = lambda: runner.gpu_pending() or sched.gpu_switching() or sched.gpu_held()
    # RAM の少ない PC([gpu] free_cpu_engines と同じ規則)では、GPU の仕事中のジョブ以外の LLM 呼び出しを、CPU 専用で起こさず待たせる
    llm.low_ram = should_free_cpu(settings.free_cpu_engines, total_ram_bytes())
    gpu.configure_devices(settings.gpu_devices)     # 管理する GPU(2 枚以上ある PC。監視とエンジンの CUDA_VISIBLE_DEVICES の両方)
    app.state.monitor = monitor = GpuMonitor(
        rss_provider=sched.rss_map, generating=runner.is_generating, staging=lambda: gpu.staging_mib(runner.generating_components()))
    sched.monitor = monitor
    monitor.start()
    sched.configure_gpu(settings.gpu_mode)       # exclusive / share を、総 VRAM(監視の最初の値)で決める
    await _start_resident_llm(llm, sched, monitor)   # [llm] resident: LLM を先に GPU へ載せ、エンジンには残りの VRAM を渡す(載るまで待つ)
    runner.start()
    await sched.adopt_running()
    if "agent" in sched.comps and agent_installed(settings):      # 制作エージェントは入っていれば最初から動かす(CPU だけ)
        async def _start_agent():
            try:
                await sched.ensure("agent")
            except Exception as e:        # noqa: BLE001 - 無くても管理役は動く
                logging.getLogger("studio.main").warning("制作エージェントを起動できませんでした: %s", e)
        asyncio.create_task(_start_agent())
    yield
    app.state.storage.stop()                     # 外付けから写している途中なら止める(作りかけは消す)
    for inst in list(app.state.installers.values()):
        await asyncio.to_thread(inst.stop)       # 導入の途中なら、子プロセスごと止める
    await runner.stop()
    for d in (director, short_director):
        await d.scene_check.stop()
    await llm.stop()
    monitor.stop()
    ledger.close()
    serve.guard.finishing()


async def _start_resident_llm(llm, sched, monitor) -> None:
    """[llm] resident のとき、同梱 LLM をエンジンより先に GPU へ載せて置いたままにする。LLM の分を含んだ VRAM の使用量を監視に読ませてから、
    管理役の割り当て(scheduler)に知らせる(エンジンの利用枠 = 総 VRAM − その使用量 − 余白)。できないときは理由を記録して、今までどおり動く。"""
    log_ = logging.getLogger("studio.main")
    why = llm.configure_resident(getattr(sched, "total_mib", None))
    if why:
        log_.warning("同梱 LLM を GPU に置いたままにはしません: %s", why)
        return
    if not llm.resident:
        return
    try:
        await llm.ensure_running(projector=True)       # 投影ファイルがあれば最初から付ける(後から付け直すと VRAM の使用量が変わる)
    except Exception as e:  # noqa: BLE001  LLM が無くても管理役は動く
        llm.resident_mib = None
        log_.warning("同梱 LLM を GPU に載せられなかったので、今までどおり必要なときに起動します: %s", e)
        return
    await asyncio.to_thread(monitor.poll)              # LLM が取った VRAM を、エンジンの利用枠の基準に入れる
    sched.llm_resident = True
    log_.info("同梱 LLM を GPU に置いたままにします(VRAM %.1fGiB まで)。エンジンには残りの VRAM を利用枠として渡します", llm.resident_mib / 1024)


app = FastAPI(title=edition.app_name(), version=__version__, lifespan=lifespan)


def _comp(name: str):
    c = app.state.sched.comps.get(name)
    if c is None:
        raise HTTPException(404, f"未知のエンジンです: {name}")
    return c


@app.get("/api/status")
def api_status():
    sched, snap = app.state.sched, app.state.monitor.snapshot()
    return {"components": sched.status(), "gpu": snap["gpu"], "ram": snap["ram"], "shared_gpu_mib": snap["shared_gpu_mib"],
            "shared_gpu_total_mib": snap.get("shared_gpu_total_mib"),          # 共有 GPU メモリの上限(Windows だけ。RAM の半分。他は null)
            "warning": snap["warning"], "operation": sched.current_operation(), "busy": sched.is_busy(), "ts": time.time(),
            "jobs_done_counter": app.state.jobs.done_counter,
            "gpu_mode": sched.mode, "residents": sched.resident_status(), "lanes": app.state.jobs.lane_status(),
            "llm": app.state.llm.panel() if getattr(app.state, "llm", None) is not None else None,
            "version": __version__,          # 同梱 LLM(llama-server)の状態。エンジンの欄に出す(止めるのは /api/llm/stop)
            "edition": edition.info()}       # 版(フル / ライト)と、画像・音楽を作る部品。画面の題名もこれで変わる


# ---- H3 の構成と画の傾向(設定。studio/h3config.py) ----

def _total_mib() -> Optional[int]:
    """管理する GPU の総 VRAM(MiB)。管理役が起動時に測った値、無ければ監視の値、無ければ nvidia-smi。"""
    sched = app.state.sched
    if getattr(sched, "total_mib", None):
        return sched.total_mib
    gpu_info = app.state.monitor.snapshot().get("gpu") if getattr(app.state, "monitor", None) is not None else None
    return (gpu_info or {}).get("total_mib") or h3config.total_mib(sched)


def _gpu_name() -> Optional[str]:
    monitor = getattr(app.state, "monitor", None)
    return ((monitor.snapshot().get("gpu") if monitor is not None else None) or {}).get("name")


# ---- 動画の予想時間(studio/estimate.py) ----

def _estimate_keys() -> tuple:
    """(総 VRAM, GPU の型番, 速さの違う構成の名前)。"""
    total = _total_mib()
    return total, estimate.gpu_key(_gpu_name(), total), estimate.config_key(settings, total, getattr(app.state.sched, "mode", None))


def _record_timing(job) -> None:
    row = estimate.timing_of(job, app.state.ledger)
    if row is None:
        return
    _, gpu_key, conf = _estimate_keys()
    if gpu_key:
        app.state.ledger.add_timing(job.id, gpu_key, conf, row)


class EstimateIn(BaseModel):
    mode: str                        # t2va / fl2va / ref2va(静止画は basis = none)
    width: int = Field(ge=64, le=4096)
    height: int = Field(ge=64, le=4096)
    seconds: float = Field(gt=0, le=3600)      # 音声の長さに合わせるときは、その音声の長さ
    finish: Optional[str] = None     # standard / fast(標準の構成の参照モードだけ)
    images: int = 0                  # 参照の数(多いと幅を広げる)
    videos: int = 0


@app.post("/api/estimate")
def api_estimate(body: EstimateIn):
    """動画 1 本の予想時間 {seconds, low, high, basis, samples, loaded}。basis は own / own_scaled(この PC の記録から)/ gpu(この GPU の実測から)/
    similar(近い GPU から)/ none(分からない)。待ち時間と、エンジンの起動・読み込みは含まない(loaded が false なら、その分だけ長くなる)。
    この GPU ではメモリ不足になる大きさ(生成ボタンを押すと断るもの)なら、時間の代わりに warning に理由を入れる。"""
    total, gpu_key, conf = _estimate_keys()
    comp = app.state.sched.comps.get("h3")
    if body.mode in estimate.MODES:
        try:
            h3_handler.check_vram_budget(f"h3.{body.mode}", body.model_dump(), total, settings, getattr(app.state.sched, "mode", None))
        except ValueError as e:
            return {**estimate.NONE, "warning": str(e), "loaded": bool(comp and comp.state == "ready")}
    out = estimate.estimate(gpu_name=_gpu_name(), total_mib=total, conf=conf, rows=app.state.ledger.list_timings(gpu_key, conf), **body.model_dump())
    return {**out, "loaded": bool(comp and comp.state == "ready")}


# ---- 制作案(studio/plan.py。画面は web/plan.js) ----

class PlanIn(BaseModel):
    wish: str                        # 一言の希望
    refs: bool = False               # 参照の画像・フレームなどがあるか(人物の見た目を書かせない)
    video: bool = False              # 参照に動画があるか(希望の「1コマ目を使う」を読む)
    take: int = Field(0, ge=0, le=1000)      # 「別の案」を押した回数(0 は最初の案)
    kind: Literal["video", "image", "music", "mv", "short"] = "video"      # どのタブの案か
    about: str = Field("", max_length=4000)      # MV・ショート動画: 使う曲の情報(テーマ・キャプション・ジャンル)


@app.post("/api/plan")
async def api_plan(body: PlanIn):
    """一言の希望から、動画 1 本の案 {title, scene, shape, seconds, style, note, first_frame} を管理役の LLM で作る(生成はしない)。
    希望に書かれていない shape・seconds・style は null(画面の値のままにする)。大きさと時間は /api/plan/sizes。
    kind が video 以外なら、そのタブの案 {title, text, note, …}(項目は studio/plankinds.py の make)。"""
    try:
        if body.kind != "video":
            custom = genres.custom_map(app.state.ledger) if body.kind == "music" else None
            return await plankinds.make(app.state.llm.chat, body.kind, body.wish, take=body.take, about=body.about, custom=custom)
        return await plan_mod.make_plan(app.state.llm.chat, body.wish, body.refs, body.take, body.video)
    except plan_mod.PlanError as e:
        raise HTTPException(400, str(e))
    except LlmError as e:
        raise HTTPException(503, str(e))


class PlanPromptIn(BaseModel):
    scene: str = Field(max_length=8000)
    shape: Literal["portrait", "landscape", "square"] = "square"
    refs: bool = False
    kind: Literal["video", "image"] = "video"
    style: str = Field("", max_length=40)        # 画像: 画風の id(アニメのとき、仕上がりの一言を足す)


@app.post("/api/plan/prompt")
async def api_plan_prompt(body: PlanPromptIn):
    """案の場面の文を、動画・画像の生成に渡す英語の文 {prompt} にする(日本語のまま渡すと、H3 がその文を字幕のように描くことが多い)。"""
    try:
        if body.kind == "image":
            return {"prompt": await plankinds.image_prompt(app.state.llm.chat, body.scene, body.style)}
        return {"prompt": await plan_mod.to_prompt(app.state.llm.chat, body.scene, body.shape, body.refs)}
    except plan_mod.PlanError as e:
        raise HTTPException(400, str(e))
    except LlmError as e:
        raise HTTPException(503, str(e))


class PlanCheckIn(BaseModel):
    id: str = Field(max_length=80)               # 画像か動画の生成物の id
    wish: str = Field(max_length=8000)           # 確かめる希望の文
    fetch: bool = False                          # 絵を見るためのファイルが無ければ、取得してから見る(false なら missing に大きさを返すだけ)


@app.post("/api/plan/check")
async def api_plan_check(body: PlanCheckIn):
    """できた画像・動画が希望どおりかを LLM で見る {looked, turned, wrong: [{want, seen}], missing}。知らせるだけで、何も変えない(studio/plancheck.py)。"""
    rec = app.state.ledger.get_output(body.id)
    if rec is None or rec["kind"] not in ("image", "video"):
        raise HTTPException(404, "生成物が見つかりません")
    path = app.state.ledger.abs_path(rec["path"])
    try:
        if rec["kind"] == "video":
            if not path.is_file():
                raise HTTPException(404, "生成物が見つかりません")
            return await plancheck.check_video(app.state.llm, path, rec["width"], rec["height"], body.fetch)
        data = await asyncio.to_thread(path.read_bytes)
        return await plancheck.check(app.state.llm, data, body.wish, body.fetch)
    except OSError:
        raise HTTPException(404, "生成物が見つかりません")
    except plan_mod.PlanError as e:
        raise HTTPException(400, str(e))
    except LlmError as e:
        raise HTTPException(503, str(e))


class PlanFixIn(BaseModel):
    wish: str = Field(max_length=8000)
    prompt: str = Field(max_length=8000)         # 生成に使った文
    points: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=plancheck.POINTS_MAX)      # かなえたいところ(check の wrong の want)


@app.post("/api/plan/fix")
async def api_plan_fix(body: PlanFixIn):
    """外れたところがかないやすいように書き直した、生成用の文 {prompt}。"""
    try:
        return {"prompt": await plancheck.fix_prompt(app.state.llm.chat, body.wish, body.prompt, body.points)}
    except plan_mod.PlanError as e:
        raise HTTPException(400, str(e))
    except LlmError as e:
        raise HTTPException(503, str(e))


class PlanSizesIn(BaseModel):
    kind: Literal["video", "image", "music", "mv", "short"] = "video"
    shape: Literal["portrait", "landscape", "square"] = "square"
    aspect: Literal["16:9", "9:16", "1:1", "4:5", "5:4"] = "16:9"      # MV・ショート動画
    seconds: Optional[float] = Field(None, gt=0, le=3600)      # 動画・曲・作品の長さ。MV で曲がまだ無い、曲長が自動なら null(時間は分からない)
    min_s: float = Field(5, ge=5, le=10)         # MV・ショート動画のシーンの長さ
    max_s: float = Field(10, ge=5, le=10)
    mode: Literal["t2va", "fl2va", "ref2va"] = "t2va"
    finish: Optional[str] = None
    images: int = 0
    videos: int = 0
    steps: Optional[int] = None                  # 画像・音楽: 同じステップ数・モデルの記録を優先する
    model: str = ""
    count: int = Field(1, ge=1, le=8)            # 音楽: 一度に作る曲数


def _past(kind: str, tab: str, cost, same) -> list:
    """この PC で作った画像・曲の [(cost, かかった秒)](新しい順)。same(params) が真のものがあれば、それだけを使う。参照画像つきの編集は、ずっと長くかかるので入れない。"""
    rows = []
    for rec in app.state.ledger.list_outputs(kind=kind, tab=tab, limit=60):
        p = rec.get("params") or {}
        took = (p.get("result") or {}).get("generation_seconds")
        if took and not p.get("references"):
            rows.append((same(p), (cost(rec, p), took)))
    return [x for ok, x in rows if ok] or [x for _, x in rows]


def _with_engine(name: str, est: dict) -> dict:
    comp = app.state.sched.comps.get(edition.engine(name, settings))
    return {**est, "loaded": bool(comp and comp.state == "ready")}


@app.post("/api/plan/sizes")
def api_plan_sizes(body: PlanSizesIn):
    """この GPU で作れる大きさの候補と、それぞれの予想時間 {sizes: [{key, width, height, estimate}], note}。音楽は大きさが無いので {sizes: [], estimate, note}。LLM は使わない。"""
    if body.kind == "music":
        def same_song(p: dict) -> bool:
            model = (p.get("result") or {}).get("model") or p.get("model") or ""
            return (not body.model or model == body.model) and (None in (body.steps, p.get("steps")) or p["steps"] == body.steps)
        past = _past("audio", "music", lambda rec, p: estimate.song_cost(rec.get("duration_s") or 0, p.get("batch_size") or 1), same_song)
        est = estimate.from_past(estimate.song_cost(body.seconds, body.count), past) if body.seconds else dict(estimate.NONE)
        return {"sizes": [], "estimate": _with_engine("music", est), "note": ""}
    total = _total_mib()
    if body.kind == "image":
        past = _past("image", "image", lambda rec, p: estimate.image_cost(rec.get("width") or 1024, rec.get("height") or 1024), lambda p: p.get("steps") == body.steps)
        return {"sizes": [{**s, "estimate": _with_engine("image", estimate.from_past(estimate.image_cost(s["width"], s["height"]), past))}
                          for s in plankinds.image_sizes(body.shape, total)], "note": ""}
    budget = h3_handler.size_budget(total, settings, getattr(app.state.sched, "mode", None))
    if body.kind in ("mv", "short"):
        scenes = estimate.scene_count(body.kind, body.seconds, body.min_s, body.max_s) if body.seconds else 0
        def whole(s: dict) -> dict:
            if not scenes:
                return {**estimate.NONE, "loaded": True}
            one = api_estimate(EstimateIn(mode=body.mode, width=s["width"], height=s["height"], seconds=max(estimate.MIN_SECONDS, body.seconds / scenes), finish=body.finish, images=body.images))
            return estimate.project(one, scenes)
        return {"sizes": [{**s, "estimate": whole(s)} for s in plankinds.project_sizes(body.aspect, body.max_s, budget)], "scenes": scenes, "note": ""}
    if not body.seconds or body.seconds > 60:
        raise HTTPException(422, "seconds は 60 秒までで指定してください")
    extra = body.model_dump(include={"seconds", "mode", "finish", "images", "videos"})
    rows = [{**s, "estimate": api_estimate(EstimateIn(width=s["width"], height=s["height"], **extra))} for s in plan_mod.sizes(body.shape, body.seconds, budget)]
    note = f"この GPU では、{body.seconds:g} 秒だとこの大きさまでです。短くすると、もっと大きく作れます" if plan_mod.shrunk(body.shape, body.seconds, budget) else ""
    return {"sizes": rows, "note": note}


FINAL_PROJECT_STATES = ("completed", "failed", "cancelled", "paused")


def _project_in_progress() -> bool:
    """MV・ショート動画の制作が進んでいるか(シーンのジョブの合間も含む)。進んでいる間に H3 の構成を変えると、1 つの作品の中で構成が混ざる。"""
    for director in (getattr(app.state, "mv", None), getattr(app.state, "short", None)):
        if director is not None and any(p.get("state") not in FINAL_PROJECT_STATES for p in director.list(200)):
            return True
    return False


class H3SettingsIn(BaseModel):
    config: Optional[str] = None     # standard(標準の構成)/ high48(高画質(48GB))/ best_fast(最高画質(高速))/ best(最高画質)。28GiB 未満のフル版は best(今までどおり(int8))/ light(軽くて速い(4bit))
    look: Optional[str] = None       # crisp(くっきり)/ soft(やわらか)


def _h3_view() -> dict:
    sched = app.state.sched
    comp = sched.comps.get("h3")
    return {**h3config.view(settings, _total_mib(), getattr(sched, "mode", None)), "state": comp.state if comp else None, "external": bool(comp and comp.external)}


@app.get("/api/h3/settings")
def api_h3_settings():
    """H3 の構成(標準の構成 / 高画質(48GB)/ 最高画質(高速)/ 最高画質。choices = [{key, label, available, note}])・画の傾向(くっきり / やわらか)・
    4bit の重みの有無・効いている値(書いた env が勝っているか)。available が false の PC(総 VRAM 28GiB 未満・ライト版)は、画面に出さない。
    ただし 28GiB 未満のフル版で重みが入っていれば select が true で、choices の 2 つ(今までどおり(int8)/ 軽くて速い(4bit))だけを出す。"""
    return _h3_view()


@app.put("/api/h3/settings")
async def api_h3_settings_put(body: H3SettingsIn):
    """構成・画の傾向を保存する(studio.local.toml の [h3])。H3 が載っていれば、生成中でなければ止める(次の生成で新しい設定で起動し直す。
    他のエンジンは止めない)。生成中は 409 で断る。"""
    sched, total = app.state.sched, _total_mib()
    small = h3config.small_pc(settings, total)          # 28GiB 未満のフル版: 動画のモデル(best = 今までの int8 / light = 4bit)だけを選べる
    if not (small or h3config.available(settings, total)):
        raise HTTPException(400, "この PC では設定できません(総 VRAM 28GiB 以上のフル版だけです)")
    if small and body.look is not None:
        raise HTTPException(400, "画の傾向は、総 VRAM 28GiB 以上のフル版だけで選べます")
    if body.config is not None and (small or body.config in ("high48", "best_fast", "light")):          # この PC で使えない構成は保存しない(足りないものと足し方を返す。標準の構成は 4bit が無くても保存できて、起動のとき警告する)
        why = h3config.config_unavailable(body.config, settings, total)
        if why:
            raise HTTPException(400, why)
    before = h3config.saved(settings)
    after = {"config": body.config if body.config is not None else before["config"], "look": body.look if body.look is not None else before["look"]}
    # 実効の構成・画の傾向(未設定 → 4bit があれば標準の構成、など)が変わるときだけ H3 を止める。保存の値が変わっても実効が同じなら止めない
    effective = lambda sv: (lambda r: (r["config"], r["look"]))(h3config.resolve(settings, total, saved_override=sv))
    changed = effective(after) != effective(before)
    comp = sched.comps.get("h3")
    loaded = comp is not None and comp.state in ("starting", "ready", "unloaded")
    if changed:
        lane = app.state.jobs.lane_status().get("h3") or {}
        if loaded and ("h3" in getattr(sched, "_busy", {}) or lane.get("running_jobs") or lane.get("queued") or sched.is_busy()):
            raise HTTPException(409, "H3 が生成中(または順番待ち)なので、設定は変えられません。終わってからもう一度試してください")
        if _project_in_progress():          # シーンのジョブの合間(lane が空の一瞬)でも、作品の途中で構成を変えない
            raise HTTPException(409, "MV・ショート動画の制作が進んでいるので、設定は変えられません(作品の中で構成が混ざります)。終わるか一時停止してからもう一度試してください")
    try:
        h3config.save(settings, body.config, body.look)
    except ValueError as e:
        raise HTTPException(400, str(e))
    restarting = False
    if changed and loaded and not comp.external:
        sched.launch("stop", "h3")          # H3 のエンジンだけ。次の生成のときに、新しい設定で起動し直す
        restarting = True
    return {**_h3_view(), "restarting": restarting}


@app.post("/api/components/{name}/{action}")
async def api_component_action(name: str, action: str):
    if action not in ("start", "stop", "ensure"):
        raise HTTPException(404, "start / stop / ensure のいずれかです")
    comp = _comp(name)
    if comp.spec.uses_gpu and action in ("start", "ensure") and app.state.sched.gpu_held():
        # AI 拡大の道具が GPU を押さえている(scheduler の gpu_holds): 載せると拡大か生成のどちらかが VRAM 不足になる
        raise HTTPException(409, f"{comp.spec.label} を GPU に載せられません({app.state.sched.hold_reason()})。終わってからもう一度押してください")
    if comp.spec.uses_gpu and action == "ensure":
        plan = app.state.sched.plan(name)
        if plan.action == "wait":      # 仕事中のエンジンを降ろさないと載らない: 待たせずに断る(画面の操作が、生成の終わりまで固まらないように)
            busy = "、".join(app.state.sched.comps[n].spec.label for n in plan.blockers) or "別のエンジン"
            raise HTTPException(409, f"{comp.spec.label} を GPU に載せられません({busy} が生成中のため)。生成が終わってからもう一度押してください")
    if comp.spec.uses_gpu and action in ("start", "ensure"):
        await app.state.llm.release_before_gpu()      # 管理役の LLM が VRAM を持っていたら返す
    return {"operation_id": app.state.sched.launch(action, name).id}


@app.get("/api/operations/{op_id}")
def api_operation(op_id: str):
    op = app.state.sched.operations.get(op_id)
    if op is None:
        raise HTTPException(404, "その操作は見つかりません")
    return op.to_dict()


@app.get("/api/components/{name}/log")
def api_log(name: str, lines: int = 100):
    _comp(name)
    return {"name": name, "log": procman.log_tail(name, max(1, min(lines, 1000)))}


@app.get("/api/config")
def api_config():
    comps = {}
    for name, spec in all_specs().items():
        try:
            spec.build_command(spec.dir)
            installed, hint = True, None
        except ComponentNotInstalled as e:
            installed, hint = False, e.hint
        comps[name] = {"label": spec.label, "dir": str(spec.dir), "dir_exists": spec.dir.is_dir(), "port": spec.port,
                       "installed": installed, "hint": hint, "uses_gpu": spec.uses_gpu}
    return {"host": settings.host, "port": settings.port, "repo_root": str(REPO_ROOT),
            "components_dir": settings.components_dir, "components": comps}


# ---- ジョブ ----

class JobIn(BaseModel):
    tab: Literal["image", "video", "music"]
    kind: str
    params: dict = {}


# /api/jobs から入れられるジョブの種類(画像・動画・音楽のエンジンのジョブだけ)。MV・ショート動画のジョブは Director、編集のジョブは EditManager だけが入れる
# (tab を絞っても kind は自由に書けたので、制作の外から mv.assemble や、検証していない state の edit.export を入れられた)
PUBLIC_JOB_PREFIXES = ("h3image.", "h3.", "ace.")


@app.post("/api/jobs", status_code=202)
def api_job_submit(body: JobIn):
    if not body.kind.startswith(PUBLIC_JOB_PREFIXES) or body.kind not in HANDLERS:
        raise HTTPException(400, f"このジョブの種類は受け付けていません: {body.kind}(画像・動画・音楽のジョブだけを入れられます)")
    try:
        job = app.state.jobs.submit(body.tab, body.kind, body.params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": job.id}


@app.get("/api/jobs")
def api_job_list(tab: str = None, limit: int = 50):
    return app.state.jobs.list(tab, max(1, min(limit, 200)))


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    job = app.state.jobs.get(job_id)
    if job is None:
        past = app.state.ledger.get_job(job_id)
        if past is None:
            raise HTTPException(404, "そのジョブは見つかりません")
        return past
    return job.to_dict()


@app.post("/api/jobs/{job_id}/cancel")
async def api_job_cancel(job_id: str):
    job = await app.state.jobs.cancel(job_id)
    if job is None:
        raise HTTPException(404, "そのジョブは見つかりません(完了済みで一覧から消えた可能性があります)")
    return job.to_dict()


# ---- LLM(プロンプト強化・作詞) ----

@app.post("/api/llm/stop")
async def api_llm_stop():
    """同梱 LLM(自分で起動した llama-server)を止める。次に LLM を使うときに起動し直す。使っている最中なら断る。"""
    llm = app.state.llm
    if llm.panel()["in_use"]:
        raise HTTPException(409, "同梱 LLM は使用中です。終わってからもう一度押してください")
    return {"stopped": await llm.stop()}


@app.get("/api/llm/status")
def api_llm_status():
    return app.state.llm.status()


@app.post("/api/llm/ensure")
async def api_llm_ensure():
    """同梱 LLM を使える状態にして、OpenAI 互換の口(base_url)とモデル名を返す(制作エージェントの provider = "studio" が毎回呼ぶ)。
    画像入力が要るので投影ファイルつきで起動する。"""
    try:
        return await agent_llm.ensure_bundled(app.state.llm, settings)
    except LlmError as e:
        raise HTTPException(503, e.message)


# ---- 同梱 LLM のモデル(スタジオの画面のエンジンの欄から。studio/agent_llm.py)----

class LlmModelIn(BaseModel):
    key: str


@app.get("/api/llm/models")
def api_llm_models():
    """同梱 LLM のモデルの選択肢(この PC に重みがあるか)と、いまのモデル。"""
    return agent_llm.bundled_choices(settings, app.state.llm)


@app.put("/api/llm/model")
async def api_llm_model(body: LlmModelIn):
    """同梱 LLM のモデルを替える([llm] model を書き、動いていれば止める。次に使うとき新しいモデルで起動する)。制作エージェントの API の選択には触らない。"""
    try:
        return await agent_llm.select_bundled(settings, app.state.llm, body.key)
    except agent_llm.Busy as e:
        raise HTTPException(409, e.message)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---- 制作エージェントが使う LLM の選択(studio/agent_llm.py) ----

class AgentLlmIn(BaseModel):
    id: str


@app.get("/api/agent/llms")
def api_agent_llms():
    """選べる LLM(同梱のモデル 3 つ + 登録した API)と、いま選んでいるもの。"""
    return agent_llm.choices(settings, app.state.llm)


@app.put("/api/agent/llm")
async def api_agent_llm(body: AgentLlmIn):
    try:
        return await agent_llm.select(settings, app.state.llm, body.id)
    except agent_llm.Busy as e:
        raise HTTPException(409, e.message)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/agent/llm/ensure")
async def api_agent_llm_ensure():
    """エージェントが毎回の要求の前に呼ぶ口。選んでいるのが同梱 LLM なら起動して、API ならそのまま、接続先と使い方(ツール・思考・画像の判定)を返す。"""
    try:
        return await agent_llm.resolve(settings, app.state.llm)
    except LlmError as e:
        raise HTTPException(503, e.message)


class EnhanceIn(BaseModel):
    tab: Literal["image", "video"]
    text: str
    mode: Optional[str] = None            # 動画: brief / storyboard / translate / h3-official
    seconds: Optional[float] = None       # 動画: storyboard 用の総尺
    task: Optional[str] = None            # 動画: t2va / fl2va / ref2va(h3-official)
    lang: Optional[str] = None            # 動画: en / ja(h3-official)
    references: list[str] = []            # 画像: 参照画像の生成物 ID(あれば編集用の強化)
    width: Optional[int] = None           # 画像(ライト版): 生成する大きさ(FLUX 向けのキャプションに、画角として伝える)
    height: Optional[int] = None


@app.post("/api/enhance")
async def api_enhance(body: EnhanceIn):
    """プロンプトを、そのエンジンが持つ強化の仕組み(管理役の LLM を使う)で書き直す。"""
    try:
        return await enhance_prompt(app.state.jobs, **body.model_dump())
    except EnhanceError as e:
        raise HTTPException(e.status, e.message)


class SongPlanIn(BaseModel):
    genre: str = "J-POP"
    language: str = "Japanese"
    mood: str = ""
    vocal: str = ""
    theme: str = ""
    caption: str = ""                     # 利用者が書いたキャプション(あれば、AI が作るテーマ・歌詞がその雰囲気に沿う。AI が作ったものは入れない)
    instrumental: bool = False


def _genre(text: str) -> str:
    """ジャンル(チップの名前か、自由に書いた文。1 行にして 200 文字まで)。空なら J-POP。"""
    try:
        return genres.clean_genre(text) or "J-POP"
    except ValueError as e:
        raise HTTPException(400, str(e))


def _caption(text: str) -> str:
    """利用者が書いたキャプション(テーマ・歌詞を作るときの参考。生成のジョブの caption と同じ 1000 文字まで)。空は ""。"""
    text = (text or "").strip()
    if len(text) > ace_handler.CAPTION_MAX:
        raise HTTPException(400, f"caption は {ace_handler.CAPTION_MAX} 文字以内にしてください")
    return text


@app.post("/api/songplan")
async def api_songplan(body: SongPlanIn):
    """テーマ・歌詞・キャプションを LLM で作って返す(生成はしない。「歌詞だけ作る」にも使える)。生成中は LLM が CPU 専用になり、遅くなる。
    caption(任意)は、利用者が書いたキャプション。あれば、作るテーマ・歌詞がその雰囲気に沿う。"""
    try:
        return await make_plan(app.state.llm.chat, _genre(body.genre), body.language, body.mood, body.vocal, body.theme.strip(),
                               want_lyrics=not body.instrumental, custom=genres.custom_map(app.state.ledger), user_caption=_caption(body.caption))
    except (LlmError, SongPlanError) as e:
        raise HTTPException(503, str(e))


# ---- 音楽タブの「作る」ボタン(テーマ・歌詞・キャプション。管理役の LLM を使う。生成中でも作れる) ----

class MusicIn(BaseModel):
    genre: str = "J-POP"
    language: str = "Japanese"
    theme: str = ""
    lyrics: str = ""
    caption: str = ""                     # 利用者が書いたキャプション(テーマ・歌詞を作るときだけ使う。あれば、その雰囲気に沿う。AI が作ったものは入れない)
    mood: str = ""
    vocal: str = ""
    thinking: bool = True
    instrumental: bool = False


@app.post("/api/music/theme")
async def api_music_theme(body: MusicIn):
    """ジャンルと言語から、曲のテーマを 1 つ作る。利用者が書いたキャプション(caption)があれば、その雰囲気に沿わせる。"""
    try:
        plan = await make_plan(app.state.llm.chat, _genre(body.genre), body.language, want_lyrics=False, want_caption=False,
                               custom=genres.custom_map(app.state.ledger), user_caption=_caption(body.caption))
    except (LlmError, SongPlanError) as e:
        raise HTTPException(503, str(e))
    return {"theme": plan["theme"]}


@app.post("/api/music/lyrics")
async def api_music_lyrics(body: MusicIn):
    """歌詞を作る。テーマがあればそのテーマで書き、無ければテーマも作る。利用者が書いたキャプション(caption)があれば、その雰囲気に沿わせる。"""
    try:
        plan = await make_plan(app.state.llm.chat, _genre(body.genre), body.language, body.mood, body.vocal, body.theme.strip(),
                               want_lyrics=True, want_caption=False, custom=genres.custom_map(app.state.ledger), user_caption=_caption(body.caption))
    except (LlmError, SongPlanError) as e:
        raise HTTPException(503, str(e))
    return {"theme": plan["theme"], "lyrics": plan["lyrics"], "recommended_duration": plan["recommended_duration"]}


@app.post("/api/music/caption")
async def api_music_caption(body: MusicIn):
    """テーマ・歌詞・ムード・ボーカルから、ACE-Step に渡すキャプション(英語)を作る(書いてあるキャプションは、作り直すものなので使わない)。"""
    try:
        caption = await make_caption(app.state.llm.chat, _genre(body.genre), body.theme.strip(), body.lyrics, body.mood, body.vocal,
                                     body.language, body.thinking, body.instrumental, custom=genres.custom_map(app.state.ledger))
    except (LlmError, SongPlanError) as e:
        raise HTTPException(503, str(e))
    return {"caption": caption}


@app.get("/api/music/models")
async def api_music_models():
    """ACE の DiT モデル一覧(読込済み・VRAM に載るか・既定)。ACE は起こさず、動いていなければ空の一覧を返す。"""
    name = edition.engine("music")                  # ライト版は acestep.cpp(GGUF の一覧)
    if name not in app.state.sched.comps:           # studio.toml で ACE を無効にしている: 画面が落ちないよう、空の一覧で答える
        return {"models": [], "default_model": None, "note": "音楽のエンジン(ACE-Step)は無効になっています"}
    spec = _comp(name).spec
    lister = {"acecpp": acecpp_handler.list_models, "acemusic": acemusic_handler.list_models}.get(name, ace_handler.list_models)
    return await lister(spec.base_url, app.state.jobs.ctx.transport)


# ---- 音楽タブのジャンル(同梱の 12 と、自作。自作は名前から LLM で定義を作って台帳に保存する) ----

class GenreIn(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None      # 一行の説明(任意。自由に書いた文をジャンルとして保存するときは、その文)


class GenrePatch(BaseModel):
    name: Optional[str] = None
    vibe: Optional[str] = None
    settings: Any = None                   # 場面の配列(形の検査は genres.check_seeds。日本語の 400)
    emotions: Any = None
    viz: Optional[str] = None


@contextlib.contextmanager
def _genre_errors():
    """ジャンルの操作の失敗を HTTP のエラーにする(理由は日本語)。"""
    try:
        yield
    except GenreError as e:
        raise HTTPException(e.status, e.message)


@app.get("/api/music/genres")
def api_music_genres():
    """同梱のジャンル(builtin: true)、自作のジャンル(作った順)。"""
    return genres.list_genres(app.state.ledger)


@app.post("/api/music/genres")
async def api_music_genres_create(body: GenreIn):
    """名前(と任意の説明)から、LLM でジャンルの定義(世界観・場面・感情・スペクトラムの雰囲気)を作って保存し、返す。CPU では 10〜60 秒かかる。"""
    with _genre_errors():
        return await genres.create_genre(app.state.ledger, app.state.llm.chat, body.name, body.description)


@app.put("/api/music/genres/{gid}")
def api_music_genres_update(gid: str, body: GenrePatch):
    """自作のジャンルの、渡した項目だけを書き換える(手での編集)。同梱のジャンルは 400。"""
    with _genre_errors():
        return genres.update_genre(app.state.ledger, gid, **{k: v for k, v in body.model_dump().items() if v is not None})


@app.delete("/api/music/genres/{gid}")
def api_music_genres_delete(gid: str):
    with _genre_errors():
        genres.delete_genre(app.state.ledger, gid)
    return {"ok": True}


# ---- 音声合成(AivisSpeech) ----

class TtsIn(BaseModel):
    text: str
    style_id: int
    speed: float = 1.0


@app.get("/api/angles")
def api_angles():
    """アングルの一覧(id と画面の名前 ja / en。画像タブの edit だけ)。唯一の出どころは studio/angles.py。"""
    return {"angles": angles.public_list(), "default": angles.ANGLE_NONE}


@app.get("/api/styles")
def api_styles():
    """画風の一覧(id と画面の名前 ja / en)。画面の選択肢はここから作る(唯一の出どころは studio/styles.py)。"""
    return {"styles": styles.public_list(), "default": styles.STYLE_NONE}


@app.get("/api/tts/speakers")
async def api_tts_speakers():
    try:
        return await app.state.tts.speakers()
    except TtsError as e:
        raise HTTPException(e.status, e.message)


class TtsPreviewIn(BaseModel):
    style_id: int
    speed: float = 1.0


@app.post("/api/tts/preview")
async def api_tts_preview(body: TtsPreviewIn):
    """話者の試聴: 定型文を読み上げた WAV を返す(保存しない。画面の話者の欄の ▶)。"""
    try:
        return Response(await app.state.tts.preview(body.style_id, body.speed), media_type="audio/wav",
                        headers={"Cache-Control": "no-store"})
    except TtsError as e:
        raise HTTPException(e.status, e.message)


@app.post("/api/tts")
async def api_tts(body: TtsIn):
    try:
        return _public(await app.state.tts.synthesize(body.text, body.style_id, body.speed))
    except TtsError as e:
        raise HTTPException(e.status, e.message)


# ---- MV(ミュージックビデオ。歌わせる・歌わせないの 2 通り) ----

class MvIn(BaseModel):
    song_id: str = ""
    image_id: str = ""
    character: str = ""            # 人物の説明(空なら、画像のプロンプト。それも無ければ中立の文)
    concept: str = ""              # 曲の内容・世界観(空なら、曲のテーマ・キャプション・ジャンル)
    aspect: str = "16:9"           # 16:9 / 9:16 / 1:1 / 4:5 / 5:4 / custom(手動入力: width / height)
    quality: str = "fast"          # low / fast / standard / high
    width: Optional[int] = None    # 画角が custom のときの幅・高さ(32 の倍数に丸める)
    height: Optional[int] = None
    min_s: float = 5.0             # シーンの長さ(5〜10 秒)
    max_s: float = 10.0
    seed: Optional[int] = None
    background_text: str = "auto"  # 背景の文字の扱い: auto / large / none(画面には出さない)
    style: str = "none"            # 画風(studio/styles.py の id。none は足さない)
    finish: str = "standard"       # 仕上がり: standard / fast(プレビュー向け)。標準の構成のときだけ効く(studio/h3config.py)
    lipsync: bool = True           # 歌わせる(リップシンク)か、歌わせない(イメージ MV。H3 に音声を渡さない)か
    face_check: bool = True        # 始める前に参照人物画像に顔があるか確かめる(顔照合の道具があるとき)。無ければ 409 で断る。画面は確認のうえ false で再送
    check_turned: bool = False     # できあがったら、横倒しのシーンが無いかを LLM で確かめる(縦長のときだけ。studio/scenecheck.py)


class MvRetryIn(BaseModel):
    prompt: Optional[str] = None   # 演出(H3 に渡すプロンプト全文)を書き換えるとき
    seed: Optional[int] = None
    direction: Optional[str] = None  # 演出の文(LLM が書く部分)だけを書き換えるとき。公式の形と口・構図の規則は管理役が組み立て直す
    render: bool = True            # False なら書き換えて未生成に戻すだけ(生成は resume で。エージェントが複数シーンをまとめて直す用)
    finish: Optional[str] = None   # 渡せば、作品の仕上がり(standard / fast)を変えてから作り直す


@contextlib.contextmanager
def _mv_errors():
    """制作の操作の失敗を HTTP のエラーにする(見つからない → 404、入力や状態が合わない → 400。理由はどちらも日本語)。"""
    try:
        yield
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _mv_public(view: Optional[dict]) -> Optional[dict]:
    """制作の辞書の最終の MV(台帳の行)を、ギャラリーと同じ形(url つき)にする。"""
    return {**view, "output": _public(view["output"]) if view.get("output") else None} if view else view


def _installer(target: str = mvinstall.MVTOOLS, extra_args=(), **kw) -> mvinstall.ToolsInstaller:
    """target の導入役(無ければ作る。kw は ToolsInstaller に渡す)。mvtools は前からの app.state.mvinstall を使う(テストが差し替える)。"""
    installers = getattr(app.state, "installers", None)
    if not isinstance(installers, dict):
        installers = app.state.installers = {}
    if target == mvinstall.MVTOOLS:
        inst = getattr(app.state, "mvinstall", None)
        if inst is None:
            inst = app.state.mvinstall = mvinstall.ToolsInstaller()
        installers[target] = inst
        return inst
    inst = installers.get(target)
    if inst is None:
        inst = installers[target] = mvinstall.ToolsInstaller(target, extra_args, **kw)
    return inst


@app.get("/api/mv/tools")
def api_mv_tools():
    """MV に要る道具(Demucs と librosa の入った Python、ffmpeg)があるか。無ければ、画面に出す案内(hint)つきで知らせる。
    画面から導入中なら installing と、最後の出力の行(progress_text)、失敗なら error も付ける。
    ref_cache は、参照モード(MV・参照画像のショート動画・動画タブの Ref2VA / Ref2I)に要る H3 のキャッシュの様子(_ref_cache_view)。"""
    return {**_mv_tools_check(), **_installer().status(), "ref_cache": _ref_cache_view()}


def _ref_cache_view() -> dict:
    """{needed: この PC で要るか, ready: あるか, hint: 要るのに無いときの案内(作るコマンドつき)か null}。画面はフォームの上に hint を出す。"""
    total = _total_mib()
    st = h3cache.ref_cache_state(total_mib=total)
    return {"needed": st["needed"], "ready": st["ready"], "hint": h3cache.ref_cache_hint(st)}


@app.get("/api/image/cache")
def api_image_cache():
    """MiniMax-H3-Image の本体のキャッシュが、どのステップ数にあるか(studio/h3imgcache.py)。画像タブは、選んだステップ数(サーバ既定なら
    default_steps)に無ければ、欄の下に案内を出す。量子化はエンジンが起動時に決めるので、auto ならどちらかの量子化のがあれば ready。
    エンジンのフォルダが無ければ installed=false(案内は出さない)。te_ready はテキストエンコーダがあるか(無ければ、setup を最後まで
    実行する案内を先に出す。無いまま生成すると失敗する)。"""
    d = settings.component_dir(h3imgcache.COMPONENT)
    if not d.is_dir():
        return {"installed": False, "default_steps": h3imgcache.DEFAULT_STEPS, "ready": {}, "quant": None, "command": None, "te_ready": None}
    env = h3imgcache.engine_env()
    st = h3imgcache.status(d, env)
    missing = [s for s, ok in st["ready"].items() if not ok]
    return {"installed": True, "default_steps": st["default_steps"], "quant": st["quant"], "te_ready": h3imgcache.te_ready(d, env),
            "ready": {str(k): v for k, v in st["ready"].items()},
            "command": h3imgcache.prepare_command(d, missing, env={**env, **gpu.pin_env(env)}) if missing else None}


@app.post("/api/mv/tools/install")
def api_mv_tools_install():
    """MV の音声処理の道具を、setup と同じ手順(scripts/setup.py --only mvtools --no-models)で裏で入れ始める。導入中なら 409。"""
    inst = _installer()
    try:
        inst.start()
    except mvinstall.InstallBusy as e:
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(500, inst.error or str(e))
    return {**_mv_tools_check(), **inst.status()}


class UpscaleInstallIn(BaseModel):
    method: str = ""                  # realesrgan / rtxvsr / seedvr2 / relayvsr
    accept_license: bool = False      # rtxvsr は NVIDIA の利用条件(nvidia-vfx)への同意が要る


def _upscale_installer(method: str) -> mvinstall.ToolsInstaller:
    m = upscale.METHODS[method]
    return _installer(m["target"], m["install_args"])


def _upscale_tools_view() -> dict:
    """拡大の道具の様子(studio/upscale.py の status)と、導入中の方式・進み具合・失敗、拡大後の長辺の上限。"""
    installing, progress_text, error = None, None, None
    for mid in upscale.METHODS:
        st = _upscale_installer(mid).status()
        if st["installing"]:
            installing, progress_text = mid, st.get("progress_text")
        if st.get("error") and error is None:
            error = st["error"]
    return {**upscale.status(settings), "installing": installing, "progress_text": progress_text, "error": error, "max_edge": upscale.max_edge(settings)}


@app.get("/api/upscale/tools")
def api_upscale_tools():
    """編集タブの書き出しの拡大: 方式ごとに入っているか・使えるか(使えなければ hint)、auto で選ばれる方式、導入の進み具合。"""
    return _upscale_tools_view()


@app.post("/api/upscale/tools/install", status_code=202)
def api_upscale_tools_install(body: UpscaleInstallIn):
    """拡大の道具を、setup と同じ手順(scripts/setup.py --only upscale-<方式> --no-models)で裏で入れ始める。
    rtxvsr は accept_license が true でなければ 400(nvidia-vfx は NVIDIA の利用条件に同意して入れる。同梱はしない)。どれかを導入中なら 409。"""
    method = body.method.strip().lower()
    if method not in upscale.METHODS:
        raise HTTPException(400, f"拡大の方式が不明です: {method}")
    if upscale.METHODS[method]["license_url"] and not body.accept_license:
        raise HTTPException(400, "NVIDIA の利用条件への同意が必要です")
    for mid in upscale.METHODS:
        if _upscale_installer(mid).installing:
            raise HTTPException(409, mvinstall.BUSY_TEMPLATE.format(mvinstall.label_of(upscale.METHODS[mid]["target"])))
    inst = _upscale_installer(method)
    try:
        inst.start()
    except mvinstall.InstallBusy as e:
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(500, inst.error or str(e))
    return _upscale_tools_view()


def _mv_tools_check() -> dict:
    """道具の有無。installable: 画面のボタンで入れられる(道具の Python が無く、[mv] tools_python も書いていない)。"""
    hint, installable = None, False
    try:
        mv_audio.tools_python()
    except mv_audio.MvToolsMissing as e:
        hint, installable = e.message, not mv_audio.configured_python()
    if hint is None and shutil.which("ffmpeg") is None:
        hint = "ffmpeg が見つかりません(PATH に入れてください)"
    return {"available": hint is None, "hint": hint, "installable": installable}


# ---- 外付け SSD に置いた重み(studio/storage.py、docs/STORAGE.md) ----

def _storage() -> storage_mod.Storage:
    st = getattr(app.state, "storage", None)
    if st is None:
        st = app.state.storage = getattr(getattr(app.state, "sched", None), "storage", None) or storage_mod.Storage(settings)
    return st


def _relocal_target(component: str) -> str:
    return mvinstall.STORAGE_PREFIX + component


def _relocal_installers() -> dict:
    """{エンジン: 導入役}(作ったことのあるものだけ)。"""
    installers = getattr(app.state, "installers", None) or {}
    return {c: installers[_relocal_target(c)] for c in storage_mod.COMPONENTS if _relocal_target(c) in installers}


def _after_relocalize(component: str, rc: int) -> None:
    """「ローカルに入れ直す」の setup が終わったとき(導入役のスレッドから)。成功なら setup が書いた studio.local.toml の [storage] と
    エンジンの env を読み直し、置き場所が内蔵になったエンジンを、次に使うときに内蔵から起動できるようにする。"""
    if rc != 0:
        return
    fresh = storage_mod.reload(settings)
    st, sched = _storage(), getattr(app.state, "sched", None)
    st.decisions.pop(component, None)
    st.current.pop(component, None)
    if component in settings.components:
        settings.components[component]["env"] = dict(fresh.components.get(component, {}).get("env", {}))
    comp = getattr(sched, "comps", {}).get(component) if sched is not None else None
    if comp is not None:
        comp.spec.extra_env = storage_mod.explicit_env(component, settings)
        clear = getattr(sched, "clear_error", None)
        if clear is not None:
            clear(component)
    logging.getLogger("studio.main").info("%s の重みを内蔵に入れ直しました", storage_mod.LABELS.get(component, component))


def _storage_view() -> dict:
    """GET /api/storage の形(docs/STORAGE.md の「API」)。relocalizing・progress_text・error は「ローカルに入れ直す」の導入役の様子。"""
    sched = getattr(app.state, "sched", None)
    view = _storage().status(loaded=sched.storage_loaded() if hasattr(sched, "storage_loaded") else ())
    insts = _relocal_installers()
    running = next((c for c, inst in insts.items() if inst.installing), None)
    last = getattr(app.state, "storage_last", None)
    if running:
        view["relocalizing"], view["progress_text"] = running, insts[running].progress_text
    if last in insts and insts[last].error and not running:
        view["error"] = insts[last].error
    return view


@app.get("/api/storage")
def api_storage():
    """外付けの倉庫と作業場の様子: 置き場所の方式・つながっているか・作業場の上限と使っている量・写してあるもの・外れていて使えないエンジン・
    「ローカルに入れ直す」の進み具合。"""
    return _storage_view()


@app.post("/api/storage/check")
def api_storage_check():
    """目印を読み直す(つなぎ直した後の「もう一度確かめる」)。つながっていれば、外れていたために失敗にしたエンジンの欄の失敗を消す。"""
    if _storage().connected(refresh=True):
        sched = getattr(app.state, "sched", None)
        missing = str(storage_mod.missing_job_message(settings))
        for name, c in (getattr(sched, "comps", None) or {}).items():
            if c.last_error == missing and getattr(sched, "clear_error", None) is not None:
                sched.clear_error(name)
    return _storage_view()


class RelocalizeIn(BaseModel):
    component: str = ""            # h3 / h3image / ace / llm
    confirm: bool = False          # 画面の確認(「<エンジン> の重み 約 ○○GB を内蔵に取り直します。よろしいですか?」)に答えたか


@app.post("/api/storage/relocalize", status_code=202)
def api_storage_relocalize(body: RelocalizeIn):
    """外付けに置いたエンジンの重みを内蔵に取り直す(setup.py --only <エンジン> --storage local --yes を裏で動かす。MV の道具の導入と同じ仕組み)。
    終わると setup がそのエンジンの placement を内蔵にする。confirm が無ければ 400、どれかを入れ直している最中・エンジンが動いていれば 409。"""
    comp = body.component.strip().lower()
    if comp not in storage_mod.COMPONENTS:
        raise HTTPException(400, f"エンジンの名前が不明です: {comp}(h3 / h3image / ace / llm のいずれか)")
    label = storage_mod.LABELS[comp]
    if not body.confirm:
        raise HTTPException(400, "内蔵に取り直すには確認(confirm)が必要です")
    for c, inst in _relocal_installers().items():
        if inst.installing:
            raise HTTPException(409, mvinstall.BUSY_TEMPLATE.format(inst.label))
    if not storage_mod.is_external(comp, settings):
        raise HTTPException(400, f"{label} の重みはもう内蔵に置いています")
    sched = getattr(app.state, "sched", None)
    c = (getattr(sched, "comps", None) or {}).get(comp)
    llm = getattr(app.state, "llm", None)
    if (c is not None and c.proc is not None and c.state in ("starting", "ready", "unloaded")) or \
            (comp == "llm" and llm is not None and llm.running()):
        raise HTTPException(409, f"{label} が動いています。止めてから入れ直してください")
    inst = _installer(_relocal_target(comp), ("--storage", "local", "--yes"), only=comp, models=True,
                      on_done=lambda rc, comp=comp: _after_relocalize(comp, rc))
    try:
        inst.start()
    except mvinstall.InstallBusy as e:
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(500, inst.error or str(e))
    app.state.storage_last = comp
    return _storage_view()


class DescribeImageIn(BaseModel):
    image_id: str = ""


class DescribeSongIn(BaseModel):
    song_id: str = ""
    listen: bool = False           # True なら、台帳に情報がある曲(音楽タブの曲)も聞く(エージェントが、できた曲を確かめる用)


@app.post("/api/mv/describe/image")
async def api_mv_describe_image(body: DescribeImageIn):
    """画像を管理役の LLM(Gemma 4 の画像入力)が見て、人物の説明(日本語の 1 行。見た目だけ)を作る。入力欄を埋める用で、制作は作らない。
    {text, facts(英語の特徴), source, note}。source は vision(画像を見た)/ prompt(画像を読めなかったので、画像の台帳のプロンプトから)/
    default(どちらも無く、text は空。理由は note)。生成中は LLM が CPU 専用になり、遅くなる(CPU では 10〜60 秒ほど)。"""
    with _mv_errors():
        rec = pick_image(app.state.ledger, body.image_id)
    try:
        return await describe_character(app.state.llm, app.state.ledger.abs_path(rec["path"]), mv_description_prompt(rec["params"]))
    except LlmError as e:
        raise HTTPException(503, e.message)


@app.post("/api/mv/describe/song")
async def api_mv_describe_song(body: DescribeSongIn):
    """曲の内容・世界観の案(日本語 2〜3 文)を作る。入力欄を埋める用で、制作は作らない。{text, source, listen}。
    音楽タブの曲(台帳にテーマ・キャプション・ジャンルがある)は、聞かずに、その params から書く(source = "params"、listen は無い)。
    外から持ち込んだ曲は、管理役の LLM(Gemma 4 の音声入力)が曲の 30 秒を最大 2 か所聞いて、言語・ジャンル・雰囲気・楽器・ボーカル・テンポを読み取り
    (listen。歌詞は聞き取らない)、そこから書く(source = "listen")。生成中は LLM が CPU 専用になり、遅くなる(CPU では 20〜60 秒ほど)。GPU も ACE-Step も使わない。
    listen = true なら、音楽タブの曲も聞く(MCP の listen_song が、できた曲を確かめるのに使う)。"""
    with _mv_errors():
        rec = pick_song(app.state.ledger, body.song_id)
    params = rec["params"]
    try:
        if song_has_info(params) and not body.listen:
            return {"text": await propose_concept(app.state.llm, {}, params), "source": "params", "listen": None}
        heard = await listen_song(app.state.llm, app.state.ledger.abs_path(rec["path"]), rec.get("duration_s"))
        return {"text": await propose_concept(app.state.llm, heard, params), "source": "listen", "listen": heard}
    except (LlmError, mv_audio.MvAudioError) as e:
        raise HTTPException(503, e.message)


@app.get("/api/mv")
def api_mv_list(limit: int = 100):
    """制作の一覧(新しい順。シーンの中身は含めない)。"""
    return [_mv_public(v) for v in app.state.mv.list(max(1, min(limit, 500)))]


NO_FACE_MESSAGE = "参照人物画像に顔が検出できません(アニメ調や後ろ姿では検出できないことがあります)。人物の画像で間違いなければ、確認のうえ face_check を外してもう一度"


async def _face_gate(image_id: Optional[str], enabled: bool) -> None:
    """制作を始める前の門番: 顔照合の道具があれば、参照人物画像に顔があるかを 1 枚だけ確かめ、無ければ 409 で断る(10 分の生成の前に止める。
    2026-12-02 に花の写真を参照にした MV が作られた)。道具が無い・画像が読めない・照合に失敗したときは黙って通す(今までどおり)。"""
    if not enabled or not image_id or not facecheck.available():
        return
    rec = app.state.ledger.get_output(image_id)
    if rec is None or rec.get("kind") != "image":
        return
    try:
        res = await facecheck.check_image_async(app.state.ledger.abs_path(rec["path"]))
    except RuntimeError as e:
        log.warning("顔照合の門番を飛ばします(%s): %s", image_id, e)
        return
    if not res["found"]:
        raise HTTPException(409, NO_FACE_MESSAGE)


async def _auto_facecheck(director, pid: str) -> None:
    """制作が完了したら、参照人物画像があり道具があれば、全シーンを顔照合して札(scene.face)を付ける。失敗は記録だけ。"""
    if not facecheck.available():
        return
    try:
        proj = director._get(pid)
        params = proj["params"]
        image_id = params.get("image_id") or next((im.get("id") for im in (params.get("images") or []) if im.get("role") == "person"), None)
        rec = app.state.ledger.get_output(image_id) if image_id else None
        if rec is None:
            return
        clips = [(s["index"], take_file(director.work(pid), s.get("clip"))) for s in proj["scenes"] if s.get("status") == "done" and s.get("clip")]
        clips = [(i, c) for i, c in clips if c is not None]
        if not clips:
            return
        result = await facecheck.check_scenes_async(app.state.ledger.abs_path(rec["path"]), clips, facecheck.FRAMES)
        director.set_scene_faces(pid, {s["index"]: {k: s[k] for k in ("verdict", "sim_max", "sim_mean", "found", "frames", "multi")} for s in result["scenes"]})
    except Exception as e:        # noqa: BLE001 - 完了の後処理なので、制作を失敗にしない
        log.warning("完了後の顔照合に失敗しました(%s): %s", pid, e)


class FaceImageIn(BaseModel):
    image_id: str


@app.post("/api/facecheck/image")
async def api_facecheck_image(body: FaceImageIn):
    """画像 1 枚に顔があるか(MV・ショート動画の参照人物画像の確認)。道具が無ければ available = false だけ返す。"""
    if not facecheck.available():
        return {"available": False, "found": None, "faces": 0}
    rec = app.state.ledger.get_output(body.image_id)
    if rec is None or rec.get("kind") != "image":
        raise HTTPException(404, "その画像は見つかりません")
    try:
        res = await facecheck.check_image_async(app.state.ledger.abs_path(rec["path"]))
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    return {"available": True, **res}


@app.post("/api/mv")
async def api_mv_create(body: MvIn):
    with _mv_errors():
        h3cache.check_ref_cache(total_mib=_total_mib())       # MV のシーンは全部 Ref2VA。キャッシュが要るのに無ければ、曲の分離と演出に数分かける前に断る
    await _face_gate(body.image_id, body.face_check)
    with _mv_errors():
        return _mv_public(app.state.mv.create(body.model_dump(exclude={"face_check"})))


@app.get("/api/mv/{pid}")
def api_mv_get(pid: str):
    view = app.state.mv.view(pid)
    if view is None:
        raise HTTPException(404, "その MV の制作は見つかりません(削除されたかもしれません)")
    return _mv_public(view)


@app.post("/api/mv/{pid}/pause")
async def api_mv_pause(pid: str):
    with _mv_errors():
        return _mv_public(await app.state.mv.pause(pid))


@app.post("/api/mv/{pid}/resume")
async def api_mv_resume(pid: str):
    with _mv_errors():
        return _mv_public(app.state.mv.resume(pid))


@app.post("/api/mv/{pid}/cancel")
async def api_mv_cancel(pid: str):
    with _mv_errors():
        return _mv_public(await app.state.mv.cancel(pid))


@app.post("/api/mv/{pid}/reassemble")
async def api_mv_reassemble(pid: str):
    with _mv_errors():
        return _mv_public(app.state.mv.reassemble(pid))


@app.get("/api/mv/{pid}/scenes/{index}/takes")
def api_mv_takes(pid: str, index: int):
    with _mv_errors():
        return app.state.mv.list_takes(pid, index)


class FaceCheckIn(BaseModel):
    scenes: Optional[list[int]] = None     # シーン番号(1 始まり)。省略なら完成しているシーン全部
    frames: int = facecheck.FRAMES


async def _facecheck(director, pid: str, body: Optional[FaceCheckIn]):
    """MV・ショート動画の参照人物画像と、各シーンの動画のコマの顔を照合する(studio/facecheck.py)。参照人物画像が無い制作は 400。"""
    body = body or FaceCheckIn()
    if not facecheck.available():
        raise HTTPException(503, "顔照合の道具が入っていません(setup --only facecheck で入れるか、studio.local.toml の [facecheck] python を設定してください)")
    with _mv_errors():
        proj = director._get(pid)
    params = proj["params"]
    image_id = params.get("image_id") or next((im.get("id") for im in (params.get("images") or []) if im.get("role") == "person"), None)
    if not image_id:
        raise HTTPException(400, "この制作には参照人物画像がありません")
    rec = app.state.ledger.get_output(image_id)
    if rec is None:
        raise HTTPException(404, "参照人物画像がギャラリーにありません(削除されたかもしれません)")
    wanted = set(body.scenes or [])
    clips = []
    for s in proj["scenes"]:
        if wanted and s["index"] not in wanted:
            continue
        clip = take_file(director.work(pid), s.get("clip")) if s.get("clip") else None
        if s.get("status") == "done" and clip is not None:
            clips.append((s["index"], clip))
    if not clips:
        raise HTTPException(400, "照合できる完成したシーンがありません")
    frames = max(2, min(int(body.frames), 12))
    try:
        result = await facecheck.check_scenes_async(app.state.ledger.abs_path(rec["path"]), clips, frames)
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    with _mv_errors():
        director.set_scene_faces(pid, {s["index"]: {k: s[k] for k in ("verdict", "sim_max", "sim_mean", "found", "frames", "multi")} for s in result["scenes"]})
    return {"project_id": pid, "image_id": image_id, **result}


@app.post("/api/mv/{pid}/facecheck")
async def api_mv_facecheck(pid: str, body: Optional[FaceCheckIn] = None):
    return await _facecheck(app.state.mv, pid, body)


@app.post("/api/short/{pid}/facecheck")
async def api_short_facecheck(pid: str, body: Optional[FaceCheckIn] = None):
    return await _facecheck(app.state.short, pid, body)


class TurnCheckIn(BaseModel):
    fetch: bool = False            # LLM が絵を見るためのファイルが無ければ、取得してから見る


def _turncheck(director, pid: str, fetch: bool):
    """できあがった縦長の制作の、まだ向きを確かめていないシーンを確かめ始める(studio/scenecheck.py)。待たずに制作を返す。様子は turn_check、結果はシーンの turned。"""
    with _mv_errors():
        proj = director._get(pid)
        params = proj["params"]
        if proj["state"] != "completed":
            raise ValueError("できあがった制作だけ確かめられます")
        if not (params.get("height") or 0) > (params.get("width") or 0):
            raise ValueError("横倒しを確かめられるのは、縦長の制作だけです")
        if not params.get("check_turned"):
            director.ledger.update_mv_project(pid, params_patch={"check_turned": True})
        director.scene_check.start(pid, fetch)
        return _mv_public(director.view(pid))


@app.post("/api/mv/{pid}/turncheck")
async def api_mv_turncheck(pid: str, body: Optional[TurnCheckIn] = None):
    return _turncheck(app.state.mv, pid, bool(body and body.fetch))


@app.post("/api/short/{pid}/turncheck")
async def api_short_turncheck(pid: str, body: Optional[TurnCheckIn] = None):
    return _turncheck(app.state.short, pid, bool(body and body.fetch))


@app.post("/api/mv/{pid}/scenes/{index}/takes/{take_id}/select")
async def api_mv_select_take(pid: str, index: int, take_id: str):
    with _mv_errors():
        return _mv_public(app.state.mv.select_take(pid, index, take_id))


@app.post("/api/mv/{pid}/scenes/{index}/retry")
async def api_mv_retry_scene(pid: str, index: int, body: Optional[MvRetryIn] = None):
    body = body or MvRetryIn()
    with _mv_errors():
        return _mv_public(app.state.mv.retry_scene(pid, index, body.prompt, body.seed, body.direction, body.render, body.finish))


@app.delete("/api/mv/{pid}")
async def api_mv_delete(pid: str, with_output: bool = False):
    """制作を消す(作業フォルダごと。走っていれば、ジョブを中止して)。ギャラリーの最終の MV は残る。
    with_output=1 なら、その制作の MV(結合し直す前の版も)もギャラリーから消す。まだ要るものは消さず、結果の refused に理由を入れる。"""
    with _mv_errors():
        ids = app.state.mv.output_ids(pid) if with_output else []
        await app.state.mv.delete(pid)
    return {"ok": True, **(await asyncio.to_thread(_delete_outputs, ids) if with_output else {})}


# ---- ショート動画(MV と同じ制作の管理。kind = short) ----

class ShortImageIn(BaseModel):
    id: str = ""
    role: str = ""                 # person(人物。1 枚まで)/ scenery(景色・物)
    description: str = ""          # 画面の説明(空なら、画像の台帳のプロンプト)


class ShortIn(BaseModel):
    story: str = ""                # 物語・映像のイメージ(曲もセリフも無ければ必須)
    song_id: str = ""              # 曲(BGM。あれば)
    narration: str = ""            # セリフ・ナレーション(あれば AivisSpeech で読み上げ、人物が口を合わせる)
    speaker_id: Optional[int] = None
    images: list[ShortImageIn] = Field(default_factory=list)       # 参照画像 0〜4 枚
    length_s: Optional[float] = None     # 曲もセリフも無いときの長さ(30 秒以上。空なら 60)
    aspect: str = "16:9"           # 16:9 / 9:16 / 1:1 / 4:5 / 5:4 / custom
    quality: str = "fast"          # low / fast / standard / high
    width: Optional[int] = None    # 画角が custom のときの幅・高さ
    height: Optional[int] = None
    min_s: float = 5.0
    max_s: float = 10.0
    seed: Optional[int] = None
    background_text: str = "auto"
    face_check: bool = True        # MvIn と同じ(役割「人物」の画像)
    check_turned: bool = False     # MvIn と同じ
    style: str = "none"            # 画風(studio/styles.py の id)
    finish: str = "standard"       # 仕上がり(MvIn と同じ)
    final_audio: str = "auto"      # auto / none(映像だけ)
    subtitles: bool = False        # セリフのテロップ(字幕)を焼き込む(セリフがあるときだけ意味がある)
    character: str = ""            # 人物の説明(空なら、画像のプロンプト → 画像を見て作る)


class ShortReassembleIn(BaseModel):
    final_audio: Optional[str] = None      # 渡せば、制作の設定を書き換えてから結合し直す
    subtitles: Optional[bool] = None       # 同上(セリフのテロップの焼き込み)


class DescribeNarrationIn(BaseModel):
    story: str = ""
    song_id: str = ""
    seconds: Optional[float] = Field(None, gt=0, le=3600)      # 読み上げをこの長さくらいにしたいとき(制作案)。無ければ 3〜8 文


@app.post("/api/short/describe/narration")
async def api_short_describe_narration(body: DescribeNarrationIn):
    """物語の文章(と、あれば曲の内容)から、ナレーションの案(日本語 3〜8 文)を管理役の LLM が書く。入力欄を埋める用で、制作は作らない。{text}。
    生成中は LLM が CPU 専用になり、遅くなることがある。"""
    concept = ""
    with _mv_errors():
        if body.song_id.strip():
            concept = concept_from_song(pick_song(app.state.ledger, body.song_id)["params"])
    try:
        return {"text": await propose_narration(app.state.llm, body.story, concept, body.seconds)}
    except LlmError as e:
        raise HTTPException(400 if not body.story.strip() else 503, e.message)


@app.get("/api/short")
def api_short_list(limit: int = 100):
    """制作の一覧(新しい順。シーンの中身は含めない)。ショート動画だけ(MV は /api/mv)。"""
    return [_mv_public(v) for v in app.state.short.list(max(1, min(limit, 500)))]


@app.post("/api/short")
async def api_short_create(body: ShortIn):
    with _mv_errors():
        if body.images:       # 参照画像があると、シーンを Ref2VA で作る(画像が無ければ、セリフがあっても画面の外の声なので T2VA だけ)
            h3cache.check_ref_cache(total_mib=_total_mib())
    await _face_gate(next((im.id for im in body.images if im.role == "person"), None), body.face_check)
    with _mv_errors():
        return _mv_public(app.state.short.create(body.model_dump(exclude={"face_check"})))


@app.get("/api/short/{pid}")
def api_short_get(pid: str):
    view = app.state.short.view(pid)
    if view is None:
        raise HTTPException(404, "そのショート動画の制作は見つかりません(削除されたかもしれません)")
    return _mv_public(view)


@app.post("/api/short/{pid}/pause")
async def api_short_pause(pid: str):
    with _mv_errors():
        return _mv_public(await app.state.short.pause(pid))


@app.post("/api/short/{pid}/resume")
async def api_short_resume(pid: str):
    with _mv_errors():
        return _mv_public(app.state.short.resume(pid))


@app.post("/api/short/{pid}/cancel")
async def api_short_cancel(pid: str):
    with _mv_errors():
        return _mv_public(await app.state.short.cancel(pid))


@app.post("/api/short/{pid}/reassemble")
async def api_short_reassemble(pid: str, body: Optional[ShortReassembleIn] = None):
    """結合し直す。body の final_audio(auto / none)・subtitles があれば、制作の設定を書き換えてから。前の動画はギャラリーに残る。"""
    with _mv_errors():
        return _mv_public(app.state.short.reassemble(pid, body.final_audio if body else None, body.subtitles if body else None))


@app.get("/api/short/{pid}/scenes/{index}/takes")
def api_short_takes(pid: str, index: int):
    with _mv_errors():
        return app.state.short.list_takes(pid, index)


@app.post("/api/short/{pid}/scenes/{index}/takes/{take_id}/select")
async def api_short_select_take(pid: str, index: int, take_id: str):
    with _mv_errors():
        return _mv_public(app.state.short.select_take(pid, index, take_id))


@app.post("/api/short/{pid}/scenes/{index}/retry")
async def api_short_retry_scene(pid: str, index: int, body: Optional[MvRetryIn] = None):
    body = body or MvRetryIn()
    with _mv_errors():
        return _mv_public(app.state.short.retry_scene(pid, index, body.prompt, body.seed, body.direction, body.render, body.finish))


@app.delete("/api/short/{pid}")
async def api_short_delete(pid: str, with_output: bool = False):
    """制作を消す(作業フォルダごと。走っていれば、ジョブを中止して)。ギャラリーの最終の動画は残る。with_output=1 なら、その制作の動画も消す(MV と同じ)。"""
    with _mv_errors():
        ids = app.state.short.output_ids(pid) if with_output else []
        await app.state.short.delete(pid)
    return {"ok": True, **(await asyncio.to_thread(_delete_outputs, ids) if with_output else {})}


# ---- 編集(ffmpeg だけの簡易編集。編集プロジェクトの state と履歴は台帳、プレビュー・書き出しは CPU のジョブ) ----

class EditCreateIn(BaseModel):
    name: str = ""
    state: Optional[dict] = None   # 渡せば最初の状態(検証する)。無ければ空


class EditStateIn(BaseModel):
    state: dict


class EditRenameIn(BaseModel):
    name: str = ""


class EditProbeIn(BaseModel):
    id: str = ""


@contextlib.contextmanager
def _edit_errors():
    """編集の操作の失敗を HTTP のエラーにする(見つからない → 404、書き出し中 → 409、入力や状態が合わない → 400。理由はどれも日本語)。"""
    try:
        yield
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ExportBusy as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _edit_public(view: Optional[dict]) -> Optional[dict]:
    """編集の辞書(view・一覧の行)の、書き出した動画(台帳の行)を、ギャラリーと同じ形(url つき)にする。"""
    return {**view, "output": _public(view["output"]) if view.get("output") else None} if view else view


@app.get("/api/edit")
def api_edit_list(limit: int = 200):
    """編集プロジェクトの一覧(更新が新しい順。state の中身は含めない)。"""
    return [_edit_public(v) for v in app.state.edit.list(max(1, min(limit, 500)))]


@app.post("/api/edit")
async def api_edit_create(body: EditCreateIn):
    with _edit_errors():
        return _edit_public(app.state.edit.create(body.name, body.state))


class EditJoinIn(BaseModel):
    ids: list = []                 # つなぐ動画の生成物 ID(順に、2 つ以上)
    name: str = ""


@app.post("/api/edit/join", status_code=202)
async def api_edit_join(body: EditJoinIn):
    """ギャラリーの動画を順に全長でつないで、そのまま書き出す(編集プロジェクトを作って export まで)。書き出しのジョブつきの編集の公開形。
    細かい編集(切り出し・字幕・音量)は編集タブか /api/edit の state で。"""
    with _edit_errors():
        return _edit_public(app.state.edit.join(body.ids, body.name))


@app.post("/api/edit/probe")
def api_edit_probe(body: EditProbeIn):
    """生成物の種類・長さ・寸法(画面が、ドロップした素材の長さを知る用)。"""
    with _edit_errors():
        return app.state.edit.probe(body.id)


@app.get("/api/edit/{pid}")
def api_edit_get(pid: str):
    view = app.state.edit.view(pid)
    if view is None:
        raise HTTPException(404, "その編集プロジェクトは見つかりません(削除されたかもしれません)")
    return _edit_public(view)


@app.put("/api/edit/{pid}/state")
async def api_edit_state(pid: str, body: EditStateIn):
    """state 全体を置き換える(検証して、履歴に 1 段積む)。プレビューは自動では作らない(続けて /preview を呼ぶ)。"""
    with _edit_errors():
        return _edit_public(app.state.edit.set_state(pid, body.state))


@app.post("/api/edit/{pid}/undo")
async def api_edit_undo(pid: str):
    with _edit_errors():
        return _edit_public(app.state.edit.undo(pid))


@app.post("/api/edit/{pid}/redo")
async def api_edit_redo(pid: str):
    with _edit_errors():
        return _edit_public(app.state.edit.redo(pid))


@app.post("/api/edit/{pid}/preview")
async def api_edit_preview(pid: str):
    """いまの状態のプレビューを作るジョブを入れる(走っている・順番待ちのプレビューは中止して)。"""
    with _edit_errors():
        return _edit_public(await app.state.edit.preview(pid))


class EditFrameIn(BaseModel):
    t: float = 0.0                 # プレビューの再生位置(書き出しの秒)


@app.post("/api/edit/{pid}/frame")
async def api_edit_frame(pid: str, body: EditFrameIn):
    """再生位置のコマを、元の動画から元の解像度の PNG に抜き出してギャラリーに載せる(同期)。ギャラリーの公開形を返す。"""
    with _edit_errors():
        return _public(await asyncio.to_thread(app.state.edit.extract_frame, pid, body.t))


class EditExportIn(BaseModel):
    upscale: Optional[dict] = None    # {"method": "auto" / 方式の id, "scale": 1〜4, "strength": 0〜1(relayvsr だけ)}。無い・倍率 1 なら拡大しない


@app.post("/api/edit/{pid}/export")
async def api_edit_export(pid: str, body: Optional[EditExportIn] = None):
    """書き出しのジョブを入れる。書き出しが走っていれば 409。body の upscale で AI 拡大(使えない・大きすぎれば 400)。"""
    with _edit_errors():
        return _edit_public(app.state.edit.export(pid, body.upscale if body else None))


@app.patch("/api/edit/{pid}")
async def api_edit_rename(pid: str, body: EditRenameIn):
    with _edit_errors():
        return _edit_public(app.state.edit.rename(pid, body.name))


@app.delete("/api/edit/{pid}")
async def api_edit_delete(pid: str):
    """プロジェクトとプレビューを消す(走っているジョブは中止して)。書き出した動画はギャラリーに残る。"""
    with _edit_errors():
        await app.state.edit.delete(pid)
    return {"ok": True}


# ---- プリセット(各タブの入力欄の値に名前を付けたもの) ----

class PresetIn(BaseModel):
    tab: Optional[str] = None      # image / video / music / mv / short
    name: Optional[str] = None
    values: Any = None             # 入力欄の値の辞書(文字・数・真偽値・それらの配列)。形の検査は presets.check_values(日本語の 400)


class PresetPatch(BaseModel):
    name: Optional[str] = None
    values: Any = None


@contextlib.contextmanager
def _preset_errors():
    """プリセットの操作の失敗を HTTP のエラーにする(理由は日本語)。"""
    try:
        yield
    except PresetError as e:
        raise HTTPException(e.status, e.message)


@app.get("/api/presets")
def api_presets(tab: str = None):
    """同梱のプリセット(builtin: true)、自分のプリセットの順。tab で絞る。"""
    with _preset_errors():
        return presets.list_presets(app.state.ledger, tab)


@app.post("/api/presets")
def api_presets_create(body: PresetIn):
    """自分のプリセットを作る。同じ名前があれば「名前(2)」…にして、作ったものを返す。"""
    with _preset_errors():
        return presets.create_preset(app.state.ledger, body.tab, body.name, body.values)


@app.post("/api/presets/import")
async def api_presets_import(request: Request):
    """書き出した JSON(プリセットの配列か {"presets": [...]})から、自分のプリセットを作って返す。1 件でも不正なら何も作らない。"""
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON として読めません")
    with _preset_errors():
        return await asyncio.to_thread(presets.import_presets, app.state.ledger, data)


@app.get("/api/presets/export")
def api_presets_export(tab: str = None, include_builtin: bool = False):
    """自分のプリセット(include_builtin=1 なら同梱のものも)を JSON のファイルで返す。そのまま import できる。"""
    with _preset_errors():
        data = presets.export_presets(app.state.ledger, tab, include_builtin)
    filename = f"h3-presets-{tab}.json" if tab else "h3-presets.json"       # tab は検査済み(image / video / music / mv / short)
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.put("/api/presets/{pid}")
def api_presets_update(pid: str, body: PresetPatch):
    """名前と値のうち、渡したほうだけを書き換える。同梱のプリセットは 400。"""
    with _preset_errors():
        return presets.update_preset(app.state.ledger, pid, body.name, body.values)


@app.delete("/api/presets/{pid}")
def api_presets_delete(pid: str):
    with _preset_errors():
        presets.delete_preset(app.state.ledger, pid)
    return {"ok": True}


# ---- サンプル(同梱の「作り方の見本」。入力欄の値と素材と、できあがりの動画) ----

def _samples() -> list:
    if getattr(app.state, "samples", None) is None:
        app.state.samples = samples.load_samples()
    return app.state.samples


@contextlib.contextmanager
def _sample_errors():
    """サンプルの操作の失敗を HTTP のエラーにする(理由は日本語)。"""
    try:
        yield
    except SampleError as e:
        raise HTTPException(e.status, e.message)


HELP_MD = REPO_ROOT / "docs" / "USAGE.md"      # 画面の「使い方」の窓に出す説明(テストは差し替える)
HELP_MD_EN = REPO_ROOT / "docs" / "USAGE.en.md"   # 英語の画面のとき(無ければ日本語のほうを出す)
HELP_IMG_DIR = REPO_ROOT / "docs" / "img"


@app.get("/api/help")
async def api_help(lang: str = "ja"):
    """「使い方」の窓の中身(docs/USAGE.md の Markdown。lang=en なら docs/USAGE.en.md)。毎回読む(説明を直したら、再起動なしで出る)。mtime は、窓が読み直すかの目印。"""
    path = HELP_MD_EN if lang == "en" and HELP_MD_EN.is_file() else HELP_MD
    try:
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        mtime = path.stat().st_mtime
    except OSError:
        raise HTTPException(404, "使い方の説明(docs/USAGE.md)が見つかりません")
    return {"markdown": text, "mtime": mtime}


@app.get("/api/samples")
def api_samples(tab: str = None):
    """同梱のサンプルの一覧(フォルダ名の順)。tab で絞る。ファイルの URL は /samples/<id>/<ファイル名>。"""
    with _sample_errors():
        return samples.list_samples(_samples(), tab)


@app.post("/api/samples/{sample_id}/load")
async def api_samples_load(sample_id: str):
    """サンプルの素材(画像・曲)をギャラリーに登録して返す(登録済みなら、それを使う)。入力欄の値も返す。画面が入力欄に反映する(生成はしない)。"""
    sample = next((s for s in _samples() if s["id"] == sample_id), None)
    if sample is None:
        raise HTTPException(404, samples.NOT_FOUND)
    with _sample_errors():
        added = await asyncio.to_thread(samples.register_assets, app.state.ledger, sample)
    return {"values": sample["values"], "assets": [{"role": a["role"], "output": _public(a["output"])} for a in added]}


# ---- ギャラリーとアップロード ----

def _public(rec: dict) -> dict:
    out = {k: v for k, v in rec.items() if k not in ("path", "thumb_path")}
    out["url"] = "/outputs/" + rec["path"]
    out["thumb_url"] = "/outputs/" + rec["thumb_path"] if rec["thumb_path"] else None
    return out


@app.get("/api/gallery")
def api_gallery(kind: str = "all", tab: str = None, limit: int = 200):
    if kind not in ("all", "image", "video", "audio"):
        raise HTTPException(400, "kind は all / image / video / audio のいずれかです")
    recs = app.state.ledger.list_outputs(None if kind == "all" else kind, tab, limit=max(1, min(limit, 2000)))
    return [_public(r) for r in recs]


JOB_IN_USE = "実行中・順番待ちのジョブで使っています"
EDIT_IN_USE = "編集プロジェクトで使っています。先にクリップ・曲から外すか、プロジェクトを削除してください"
DELETE_MAX = 500          # 一度に消せる数(画面のギャラリーが読む数)


def _strings(value):
    """params の中の文字列の値(入れ子のリスト・辞書の中も)。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def _project_in_use(proj: dict) -> str:
    """MV・ショート動画の制作が使っている生成物を消せない理由(どの制作かを、題か ID で示す)。"""
    noun = "ショート動画の" if proj.get("kind") == "short" else "MV の"
    title = str(proj["params"].get("title") or "").strip()
    which = f"「{title}」" if title else f"(ID {proj['id']})"
    return f"{noun}制作{which}で使っています。先に制作を削除してください"


def _in_use(ids) -> dict:
    """ids のうち、まだ要る生成物の ID -> 消せない理由。順番待ち・準備中・実行中のジョブが params で使っているもの(references・first_image・
    last_image など。入れ子の中も見る)と、MV・ショート動画の制作(状態を問わない。完成した制作もシーンのやり直し・結合し直し、中止した制作も
    再開ができるので)が曲・画像に使っているもの、編集プロジェクトの state が使っているクリップ・曲。"""
    ids, busy = set(ids), {}
    for job in list(app.state.jobs.jobs.values()):
        if job.status not in TERMINAL:
            for s in _strings(job.params):
                if s in ids:
                    busy.setdefault(s, JOB_IN_USE)
    for proj in app.state.ledger.list_mv_projects(limit=100000):
        params = proj["params"]
        for oid in (params.get("song_id"), params.get("image_id"), *(it.get("id") for it in params.get("images") or [])):       # ショート動画は参照画像(images)
            if oid in ids:
                busy.setdefault(oid, _project_in_use(proj))
    for proj in app.state.ledger.list_edit_projects(limit=100000):       # 編集プロジェクトは、いまの state のクリップと曲を使い続ける
        for oid in editclip.used_ids(proj["state"]):
            if oid in ids:
                busy.setdefault(oid, EDIT_IN_USE)
    return busy


def _delete_outputs(ids: list) -> dict:
    """生成物を消す(ファイルとサムネイルも)。同じ ID が重なっていても 1 回だけ。
    {"deleted": 消した ID, "missing": もう無かった ID, "refused": [{"id", "reason"}](まだ要るので消さなかったもの)}"""
    ledger, ids = app.state.ledger, list(dict.fromkeys(ids))
    found = {oid for oid in ids if ledger.get_output(oid) is not None}
    busy = _in_use(found)
    out = {"deleted": [], "missing": [], "refused": []}
    for oid in ids:
        if oid in busy:
            out["refused"].append({"id": oid, "reason": busy[oid]})
        elif oid in found and ledger.delete_output(oid):
            out["deleted"].append(oid)
        else:
            out["missing"].append(oid)       # 調べてから消すまでの間に、別の操作で消えたものもここ
    return out


class GalleryDeleteIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=DELETE_MAX)


@app.post("/api/gallery/delete")
def api_gallery_delete_many(body: GalleryDeleteIn):
    """生成物をまとめて消す。まだ要るもの(使っているジョブ・MV やショート動画の制作・編集プロジェクトがあるもの)は消さずに、理由を返す。"""
    return _delete_outputs(body.ids)


@app.delete("/api/gallery/{output_id}")
def api_gallery_delete(output_id: str):
    res = _delete_outputs([output_id])
    if res["refused"]:
        raise HTTPException(409, res["refused"][0]["reason"])
    if res["missing"]:
        raise HTTPException(404, "その生成物は見つかりません")
    return {"ok": True}


class GalleryFrameIn(BaseModel):
    t: Optional[float] = None        # 秒。無ければ最後のコマ


@app.post("/api/gallery/{output_id}/frame")
async def api_gallery_frame(output_id: str, body: Optional[GalleryFrameIn] = None):
    """ギャラリーの動画のコマ(t 秒。無ければ最後のコマ)を元の解像度の PNG に抜き出してギャラリーに載せる(同期)。画像ならその行。
    編集タブの「画像にする」と同じ処理で、「この動画の続き」(最後のコマ → 動画生成の最初のコマ)を画面・MCP の両方から同じ手順でできる。"""
    t = body.t if body else None
    with _edit_errors():
        return _public(await asyncio.to_thread(app.state.edit.frame_of, output_id, t))


class GalleryUpscaleIn(BaseModel):
    method: Any = upscale.AUTO          # "auto" / "realesrgan" / "rtxvsr" / "seedvr2" / "relayvsr"
    scale: Any = None                   # 2 / 3 / 4(型は検証で見る。不正は 422 でなく 400 の日本語にする)
    strength: Any = None                # 描き足す細部の強さ 0〜1(relayvsr だけ。無ければ設定の既定)
    tab: Any = None                     # ジョブを見せるタブ(image / video。ほかは生成物の種類)


@app.post("/api/gallery/{output_id}/upscale", status_code=202)
def api_gallery_upscale(output_id: str, body: Optional[GalleryUpscaleIn] = None):
    """ギャラリーの動画・画像を 1 つ AI で拡大するジョブ(upscale.output)を入れる。進み・中止は /api/jobs/{id} の口。
    使えない方式・倍率・長辺の上限超え・動画と画像以外は 400(handlers/upscale.py の plan)。"""
    body = body or GalleryUpscaleIn()
    rec = app.state.ledger.get_output(output_id)
    if rec is None:
        raise HTTPException(404, "その生成物は見つかりません")
    try:
        params = upscale_handler.plan(app.state.ledger, rec, body.method, body.scale, settings, strength=body.strength)
        tab = body.tab if body.tab in upscale_handler.KINDS else rec["kind"]
        job = app.state.jobs.submit(tab, upscale_handler.KIND, params)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": job.id, "method": params["method"], "scale": params["scale"], "width": params["width"], "height": params["height"]}


def _save_upload(f: UploadFile) -> dict:
    mime = f.content_type if (f.content_type or "").split("/")[0] in UPLOAD_KINDS else None
    mime = mime or mimetypes.guess_type(f.filename or "")[0] or ""
    kind = UPLOAD_KINDS.get(mime.split("/")[0])
    if kind is None:
        raise HTTPException(400, f"画像・動画・音声のファイルだけ取り込めます: {f.filename}")
    ext = re.sub(r"[^a-z0-9]", "", (f.filename or "").rsplit(".", 1)[-1].lower())[:5] if "." in (f.filename or "") else ""
    ext = ext or (mimetypes.guess_extension(mime) or ".bin").lstrip(".")
    dest = OUTPUTS_DIR / "uploads" / f"{uuid.uuid4().hex}.{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as out:
        shutil.copyfileobj(f.file, out)
    try:
        return app.state.ledger.add_output(kind, dest, "upload", filename=f.filename, params={"uploaded": True})
    except Exception as e:  # noqa: BLE001  壊れた画像など
        dest.unlink(missing_ok=True)
        raise HTTPException(400, f"{f.filename} を読み込めません: {type(e).__name__}")


@app.post("/api/uploads")
async def api_uploads(files: list[UploadFile]):
    """OS からドロップされたファイルを outputs/uploads/ に保存し、ギャラリーに登録する。"""
    return [_public(await asyncio.to_thread(_save_upload, f)) for f in files]


# 応答を英語にしない口(書き出したプリセットは利用者のデータそのもの)
I18N_SKIP = ("/api/presets/export",)


@app.middleware("http")
async def _server_i18n(request, call_next):
    """Accept-Language: en の画面には、/api/ の JSON 応答の文言(detail・message・error など)を英語にして返す(2026-11-25)。
    文言はコードの中では日本語のまま。訳すのは i18n.MESSAGE_KEYS の項目だけで、題・プロンプトなどのデータは触らない。"""
    lang = i18n.parse_accept_language(request.headers.get("accept-language"))
    token = i18n.LANG.set(lang)
    try:
        response = await call_next(request)
    finally:
        i18n.LANG.reset(token)
    path = request.url.path
    if (lang != "en" or not path.startswith("/api/") or path.startswith(I18N_SKIP)
            or "application/json" not in response.headers.get("content-type", "")):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    try:
        body = json.dumps(i18n.translate_payload(json.loads(body), lang), ensure_ascii=False).encode("utf-8")
    except ValueError:
        pass        # JSON でなければそのまま返す
    return Response(body, status_code=response.status_code, headers=headers)


@app.middleware("http")
async def _no_stale_web(request, call_next):
    """画面のファイル(HTML・JS・CSS)はブラウザに古い版を使わせない(更新後に、古い gallery.js が残ってギャラリーの挙動が変わらなかった。
    2026-11-25)。no-cache = 毎回サーバに確かめる(変わっていなければ 304 で速い)。生成物(/outputs/)と API はそのまま。"""
    response = await call_next(request)
    path = request.url.path
    if request.method == "GET" and not path.startswith(("/api/", "/outputs/")) and (path == "/" or path.endswith((".html", ".js", ".css"))):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.mount("/outputs", StaticFiles(directory=str(OUTPUTS_DIR)), name="outputs")
app.mount("/samples", StaticFiles(directory=str(samples.SAMPLES_DIR), check_dir=False), name="samples")      # 同梱のサンプル(読み取り専用。配るだけで、書き込む口は無い)
app.mount("/docs/img", StaticFiles(directory=str(HELP_IMG_DIR), check_dir=False), name="help-img")      # 使い方の画像(読み取り専用)
app.mount("/", StaticFiles(directory=str(REPO_ROOT / "web"), html=True), name="web")


def studio_url(host: str, port: int) -> str:
    """ブラウザで開く URL(すべてのアドレスで待ち受けるときは 127.0.0.1)。"""
    return f"http://{'127.0.0.1' if host in ('', '0.0.0.0', '::') else host}:{port}/"


def running_studio(url: str, timeout: float = 2.0) -> bool:
    """その URL で、このスタジオが既に動いているか(/api/status がエンジンの一覧を返す)。"""
    try:
        import httpx
        r = httpx.get(url + "api/status", timeout=timeout)
        return r.status_code == 200 and isinstance(r.json().get("components"), dict)
    except Exception:  # noqa: BLE001  動いていない・別のアプリ
        return False


def open_when_ready(url: str, wait_s: float = 180.0, open_browser=webbrowser.open) -> bool:
    """スタジオが応答するようになったらブラウザで開く(--open。デスクトップのアイコンから起動したとき)。開いたら True。"""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if running_studio(url, 1.0):
            open_browser(url)
            return True
        time.sleep(0.5)
    return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="YUZU Creator Studio 管理役")
    ap.add_argument("--host", default=settings.host)
    ap.add_argument("--port", type=int, default=settings.port)
    ap.add_argument("--open", action="store_true",
                    help="準備ができたらブラウザで開く。既に動いていれば、ブラウザで開くだけで終わる(デスクトップのアイコンはこれで起動する)")
    args = ap.parse_args()
    url = studio_url(args.host, args.port)
    if args.open and running_studio(url):
        print(f"{edition.app_name()} は既に動いています。ブラウザで開きます / Already running, opening the browser: {url}", flush=True)
        webbrowser.open(url)
        sys.exit(0)
    if args.open:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    serve.run(app, args.host, args.port)
