# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import asyncio
import httpx
import mimetypes
import random
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import Agent
from .config import Config
from .llm import LLM
from .mcp_client import StudioMCP
from .media import Media
from .store import Store, uid
from .production import tool_summary


class ChatInput(BaseModel):
    text: str = Field(min_length=1, max_length=12000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=12)
    lang: str | None = Field(default=None, pattern="^(ja|en)$")      # 画面の言語。en なら LLM は英語で返事をする


STATIC_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html", ".json": "application/json",
                ".svg": "image/svg+xml", ".ico": "image/x-icon", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


class WebFiles(StaticFiles):
    """画面のファイルは拡張子から Content-Type を決める(Python の mimetypes に頼らない)。Windows はレジストリの .js が text/plain のことがあり、
    module script が読み込まれず画面が何も反応しなかった(2026-12-03。register_mimetypes だけでは、後から mimetypes.init() が呼ばれると戻る)。"""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        from starlette.datastructures import Headers
        from starlette.staticfiles import NotModifiedResponse
        media_type = STATIC_TYPES.get(Path(str(full_path)).suffix.lower())
        response = FileResponse(full_path, status_code=status_code, stat_result=stat_result, media_type=media_type)
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            return NotModifiedResponse(response.headers)
        return response


def register_mimetypes():
    """画面の JS / CSS の Content-Type を固定する。Windows はレジストリの .js が text/plain になっていることがあり、
    app.js(type="module")が「Strict MIME type checking」で読み込まれず、送信しても何も起きなかった(2026-12-03)。"""
    for ext, mime in STATIC_TYPES.items():
        mimetypes.add_type(mime, ext)


class RenameInput(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ReviewInput(BaseModel):
    mode: str = Field(pattern="^(auto|on|off)$")


class AutoInput(BaseModel):
    enabled: bool


class LlmChoice(BaseModel):
    id: str = Field(min_length=1, max_length=80)


class Decision(BaseModel):
    approved: bool


class BudgetInput(BaseModel):
    project_id: str = Field(pattern='^[a-zA-Z0-9_-]+$',max_length=128)
    kind: str = Field(default='mv',pattern='^(mv|short)$')
    retries: int = Field(default=0,ge=0,le=3)
    recoveries: int = Field(default=0,ge=0,le=2)


def create_app(config=None, mcp=None, llm=None):
    config = config or Config.load()
    store = Store(config.data_dir)
    mcp, llm = mcp or StudioMCP(config), llm or LLM(config)
    media = Media(config, store)
    agent = Agent(config, store, mcp, llm, media)

    @asynccontextmanager
    async def lifespan(app):
        try:
            await mcp.start()
        except RuntimeError:
            pass  # UI still opens and displays disconnected status.
        agent.poll_task = asyncio.create_task(agent.poll())
        async def probe():
            try:
                if hasattr(llm, 'check_connection'):
                    await llm.check_connection()
            except Exception:
                pass
        probe_task = asyncio.create_task(probe())
        yield
        probe_task.cancel()
        await asyncio.gather(probe_task, return_exceptions=True)
        await agent.close()
        await mcp.close()
        store.db.close()

    app = FastAPI(title="YUZU Creator Agent", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.agent, app.state.store = agent, store
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin != f'{request.url.scheme}://{request.headers.get("host")}':
            return JSONResponse({"detail": "別サイトからのリクエストは禁止されています。"}, status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Cross-site request denied"}, status_code=403)
        if request.url.path.startswith("/api/") and request.headers.get("x-yuzu-request") != "1":
            return JSONResponse({"detail": "専用画面からアクセスしてください。"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self'; media-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        return response

    def require_chat(chat):
        if not store.chat(chat):
            raise HTTPException(404, "会話がありません。")

    llm_choice = {"id": ""}      # 管理役で選んでいる LLM の id(/api/llms と PUT /api/llm で更新。/api/status が返す)
    redact = getattr(llm, "redact", config.redact)

    @app.get("/api/status")
    async def status():
        return {"model": config.model, "base_url": config.base_url, "studio_url": config.studio_url,
                "provider": config.provider, "model_label": getattr(llm, "model_label", "") or config.model,
                "kind": getattr(llm, "kind", ""), "llm_choice": llm_choice["id"],
                "busy_chats": store.db.execute("SELECT COUNT(*) FROM chats WHERE status != 'idle'").fetchone()[0],      # 返事を作っている会話の数(0 のときだけ LLM を替えられる)
                "context_tokens": getattr(llm, "context_tokens", 0), "thinking": getattr(llm, "wants_thinking", config.wants_thinking)(),
                "tools_mode": getattr(llm, "tools_mode", None) or config.tools,
                "vision_weak": agent.weak_eye(),
                "mcp_connected": bool(mcp.task and not mcp.task.done()), "tools": len(agent.schemas()),
                "mcp_error": mcp.error, **getattr(llm, 'capabilities', {"vision":None,"vision_status":"未確認"})}

    @app.post("/api/connection-test")
    async def connection_test():
        try:
            if hasattr(llm, 'check_connection'):
                return await llm.check_connection()
            models = await llm.models()
            return {"ok": config.model in models, "models": models, "model": config.model}
        except RuntimeError as exc:
            raise HTTPException(502, redact(str(exc))) from None

    def studio_client():
        return httpx.AsyncClient(base_url=config.studio_url, trust_env=False, timeout=30)

    def studio_error(r):
        try:
            return str(r.json().get("detail") or "")
        except (ValueError, AttributeError):
            return ""

    @app.get("/api/llms")
    async def llms():
        """使う LLM の選択肢。管理役(provider = studio)の GET /api/agent/llms を中継する。自分の LLM(provider = openai)や古い管理役は、いまの 1 つだけ(fixed)。"""
        def only():
            label = getattr(llm, "model_label", "") or config.model
            return {"selected": "config", "fixed": True, "choices": [
                {"id": "config", "label": label, "kind": "bundled" if config.provider == "studio" else "api", "available": True, "note": ""}]}
        if config.provider != "studio":
            return only()
        try:
            async with studio_client() as c:
                r = await c.get("/api/agent/llms")
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Studioに接続できません ({type(exc).__name__})。") from None
        if r.status_code == 404:        # 古い管理役
            return only()
        if r.status_code >= 300:
            raise HTTPException(502, studio_error(r) or f"StudioがLLMの一覧を返せません (HTTP {r.status_code})。")
        data = r.json()
        llm_choice["id"] = str(data.get("selected") or "")
        return {**data, "fixed": False}

    @app.put("/api/llm")
    async def set_llm(body: LlmChoice):
        """使う LLM を替える。管理役の PUT /api/agent/llm を中継し、成功したら口を聞き直して画像入力を確認し直す。返事を作っている間は替えない。"""
        if config.provider != "studio":
            raise HTTPException(400, "この設定では画面から LLM を替えられません。")
        if agent.tasks or store.db.execute("SELECT 1 FROM chats WHERE status != 'idle' LIMIT 1").fetchone():
            raise HTTPException(409, "返事を作っている会話か、承認を待っている会話があるので替えられません。終わるか止めてから替えてください。")
        try:
            async with studio_client() as c:
                r = await c.put("/api/agent/llm", json={"id": body.id})
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"Studioに接続できません ({type(exc).__name__})。") from None
        if r.status_code >= 300:
            raise HTTPException(r.status_code if r.status_code in (400, 404, 409) else 502,
                                studio_error(r) or f"StudioがLLMを替えられません (HTTP {r.status_code})。")
        data = r.json()
        llm_choice["id"] = str(data.get("selected") or "")
        if hasattr(llm, "forget_studio"):
            llm.forget_studio()
            if hasattr(llm, "check_connection"):      # 起動時と同じく、背景で口を聞き直して画像入力を確かめる(画面の名前と画像認識の表示がすぐ更新される)
                async def probe():
                    try:
                        await llm.check_connection()
                    except Exception:
                        pass
                app.state.llm_probe = asyncio.create_task(probe())
        return {**data, "fixed": False}

    @app.get("/api/chats")
    async def chats():
        return store.chats()

    @app.post("/api/chats")
    async def new_chat():
        return {"id": store.new_chat(auto=config.auto_approve)}

    @app.get("/api/chats/{chat}/draft")
    async def draft(chat: str):
        """返事の下書き(stream で届いた分)。画面が処理中だけ短い間隔で読む。思考は文字数だけ。
        queue = 先に LLM を使っている依頼の数、busy = 混み合って断られたので待って送り直すところ。"""
        require_chat(chat)
        d = agent.drafts.get(chat)
        return {"text": d["text"] if d else "", "reasoning": d["reasoning"] if d else 0,
                "queue": agent.queue_ahead(chat), "busy": bool(d and d["busy"])}

    @app.post("/api/chats/{chat}/rename")
    async def rename(chat: str, body: RenameInput):
        require_chat(chat)
        title = " ".join(body.title.split())
        if not title:
            raise HTTPException(422, "名前が空です。")
        store.rename_chat(chat, title)
        return {"title": title}

    @app.delete("/api/chats/{chat}")
    async def delete_chat(chat: str):
        """会話を削除する(元に戻せない)。処理中・承認待ち・監視中の生成がある会話は断る。Studio のギャラリーの素材は消さない。"""
        require_chat(chat)
        snapshot = store.snapshot(chat)
        if snapshot["status"] != "idle" or agent.tasks.get(chat) or snapshot["approvals"]:
            raise HTTPException(409, "この会話は処理中か承認待ちです。終わってから削除してください。")
        if any(w["active"] for w in snapshot["watches"]):
            raise HTTPException(409, "この会話で生成が進行中です。完了してから削除してください(Studio 側の生成は消えません)。")
        store.delete_chat(chat)
        return {"deleted": chat}

    @app.post("/api/chats/{chat}/review")
    async def set_review(chat: str, body: ReviewInput):
        """自動確認: auto(標準)/ on(すべて)/ off(しない)。"""
        require_chat(chat)
        store.set_review_mode(chat, body.mode)
        label = {"auto": "標準(MV・ショートは確認。単発は LLM の目が信じられるときだけ)", "on": "すべて確認", "off": "自動では確認しない"}[body.mode]
        store.event(chat, "notice", {"text": f"自動確認を「{label}」にしました。"})
        return {"review": body.mode}

    @app.post("/api/chats/{chat}/auto")
    async def set_auto(chat: str, body: AutoInput):
        """おまかせ(自動実行)の ON / OFF。OFF にした瞬間から承認カードに戻る(進行中の生成は続く)。"""
        require_chat(chat)
        store.set_auto(chat, body.enabled)
        store.event(chat, "notice", {"text": "おまかせ(自動実行)を ON にしました。削除・中止は聞きます。生成の開始は 1 時間に 6 回まで。" if body.enabled
                                     else "おまかせ(自動実行)を OFF にしました。操作は承認カードで確認します。"})
        return {"auto": body.enabled}

    @app.get("/api/chats/{chat}")
    async def get_chat(chat: str):
        require_chat(chat)
        snapshot = store.snapshot(chat)
        since = getattr(llm, "ensuring_since", None)
        snapshot["llm_ensuring_s"] = int(time.time() - since) if since else 0      # Studio の LLM 起動(RAM の少ない PC では生成の終了)を待っている秒数
        for approval in snapshot['approvals']:
            approval['summary'] = tool_summary(approval['name'],approval['args'],snapshot['production'])
            running = agent.running_project(chat, approval['name'])
            if running and isinstance(approval['summary'], dict):
                approval['summary']['text'] = (f'⚠ この会話で制作 {running} がまだ進行中です。承認すると、もう 1 本作ります(GPU を 10〜20 分使います)。\n'
                                               + str(approval['summary'].get('text') or ''))
        snapshot['finished'] = media.finished(snapshot)
        return snapshot

    @app.post("/api/chats/{chat}/messages", status_code=202)
    async def message(chat: str, body: ChatInput):
        require_chat(chat)
        if not body.text.strip():
            raise HTTPException(422, "メッセージが空です。")
        if not mcp.task or mcp.task.done():
            raise HTTPException(503, "MCPが未接続です。設定を確認して再起動してください。")
        try:
            attachments = []
            for id_ in dict.fromkeys(body.attachment_ids):
                row = store.db.execute("SELECT data FROM attachments WHERE id=? AND chat=?", (id_, chat)).fetchone()
                if not row:
                    raise HTTPException(422, "この会話の添付ファイルが見つかりません。")
                attachments.append(json.loads(row[0]))
            if body.lang:
                store.set_lang(chat, body.lang)
            agent.submit(chat, body.text.strip(), attachments)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"accepted": True}

    @app.post('/api/chats/{chat}/budget')
    async def budget(chat: str, body: BudgetInput):
        require_chat(chat)
        if store.chat(chat)['status']!='idle':
            raise HTTPException(409,'会話処理が終わってから設定してください。')
        watched=store.db.execute("SELECT * FROM watches WHERE chat=? AND type='project' AND id=? AND kind=?",(chat,body.project_id,body.kind)).fetchone()
        if not watched: raise HTTPException(422,'この会話で使用している制作を選んでください。')
        agent.budgets.grant(chat,body.project_id,body.kind,body.retries,body.recoveries)
        store.event(chat,'notice',{'text':f'{body.project_id}: 24時間以内にシーン再生成を最大{body.retries}回、失敗時の復旧を最大{body.recoveries}回まで許可しました。'})
        data=json.loads(watched['data'])
        if body.recoveries and data.get('state')=='failed':
            agent.queue_review(watched,{'objects':[data],'text':json.dumps(data,ensure_ascii=False),'assets':[]})
            agent.start_reviews()
        return {'ok':True}

    @app.post("/api/chats/{chat}/attachments")
    async def upload(chat: str, file: UploadFile):
        require_chat(chat)
        name = Path((file.filename or "file").replace("\\", "/")).name
        allowed = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                   ".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".ogg": "audio/ogg", ".m4a": "audio/mp4"}
        mime = allowed.get(Path(name).suffix.lower())
        try:
            if not mime:
                raise HTTPException(415, "PNG・JPEG・WebP、MP3・WAV・FLAC・OGG・M4Aに対応しています。")
            size = 0
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > 100 * 1024 * 1024:
                    raise HTTPException(413, "1ファイル100MB以内にしてください。")
            if not size:
                raise HTTPException(422, "空のファイルは添付できません。")
            await file.seek(0)
            # Studio へは MCP の upload_media で渡す(2026-12-04: 内蔵エージェントだけが使う HTTP の抜け道を無くす)。
            # ブラウザから来たファイルを一度エージェントの data_dir に置き、その場所を Studio に読ませる。
            inbox = config.data_dir / "inbox"
            inbox.mkdir(parents=True, exist_ok=True)
            staged = inbox / f"{uid()}-{name}"
            with staged.open("wb") as out:
                while chunk := await file.read(1024 * 1024):
                    out.write(chunk)
            try:
                rec = await agent.production.mcp_json("upload_media", {"path": str(staged)})
            except RuntimeError:
                raise HTTPException(502, "Studioでファイルを読み込めませんでした。形式やファイルの破損、Studioの接続を確認してください。") from None
            finally:
                staged.unlink(missing_ok=True)
            asset = None
            if rec.get("file"):
                asset = media.register(Path(rec["file"]), mime)
            data = {"attachment_id": uid(), "media_id": rec["id"], "kind": rec["kind"], "name": name,
                    "size": size, "asset": asset}
            store.execute("INSERT INTO attachments VALUES (?,?,?)", (data["attachment_id"], chat, json.dumps(data, ensure_ascii=False)))
            return data
        finally:
            await file.close()

    @app.post("/api/chats/{chat}/approvals/{id_}")
    async def decide(chat: str, id_: str, body: Decision):
        require_chat(chat)
        try:
            agent.decide(chat, id_, body.approved)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"accepted": True}

    @app.post("/api/chats/{chat}/stop")
    async def stop(chat: str):
        require_chat(chat)
        task = agent.tasks.get(chat)
        if task:
            task.cancel()
        return {"message": "会話を中断します。送信済みのStudio生成は継続します。"}

    @app.get("/media/{id_}")
    async def asset(id_: str):
        resolved = media.resolve(id_)
        if not resolved:
            raise HTTPException(404)
        return FileResponse(resolved[0], media_type=resolved[1],
            filename=Path(resolved[0]).name if resolved[1]=='application/json' else None)

    web = Path(__file__).parent / "web"
    register_mimetypes()
    app.mount("/static", WebFiles(directory=web), name="static")

    @app.get("/")
    async def index():
        return FileResponse(web / "index.html", media_type="text/html")

    return app
