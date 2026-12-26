# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import httpx
import json
import asyncio
import base64
import struct
import os
import random
import time
import zlib
from pathlib import Path

from .config import Config


class StreamUnsupported(Exception):
    """接続先が stream の要求を受け付けなかった(HTTP のエラー)。stream なしで同じ要求を送り直す。"""


class StreamFailed(Exception):
    """返事の途中で、接続先が {"error": …} を流して終わった(HTTP は 200 のまま。読み飛ばすと「応答が空」に見える)。
    1 文字も出ないうちに文脈を超えたときは、同じ内容が HTTP 500 で届く。"""
    def __init__(self, error):
        error = error if isinstance(error, dict) else {}
        self.context_full = "context size" in str(error.get("message") or "").lower()      # llama-server: 重なった問い合わせの合計が文脈を超えた


# 管理役から得る口。kind = "bundled"(同梱 LLM)/ "api"(登録した API)/ ""(古い管理役。従来の /api/llm/ensure は同梱 LLM)。
# tools / thinking / vision_trust は管理役が選んでいる LLM から決めた値("" = 管理役が教えない = config の値を使う)
EMPTY_STUDIO = {"base_url": "", "model": "", "context_tokens": 0, "label": "", "key": "", "kind": "", "tools": "", "thinking": "",
                "vision_trust": "", "api_key_env": "", "api_key_file": "", "in_use": 0}
LEGACY_RETRY_S = 60      # 古い管理役と分かったあと、新しい口を聞き直すまで


class LLM:
    def __init__(self, config: Config):
        self.config = config
        self.capabilities = {"checked": False, "vision": None, "vision_status": "未確認"}
        self._checked_at = 0
        self.ensuring_since = None      # /api/llm/ensure を待ち始めた時刻(RAM の少ない PC では Studio が生成の終了まで LLM を待たせる。画面に出す)
        self._probe_lock = asyncio.Lock()
        self._ensure_lock = asyncio.Lock()
        self._studio = dict(EMPTY_STUDIO)      # provider = "studio" のとき、studio から得た口(毎回の要求の前に更新)
        self._legacy_until = 0                 # 古い管理役(/api/agent/llm/ensure が無い)と分かったら、この時刻(monotonic)まで従来の /api/llm/ensure だけを呼ぶ
        self._transport = None                                                  # テストで httpx.MockTransport を差す
        self._stream_ok = True                                                  # stream に対応しない接続先と分かったら False

    @property
    def base_url(self) -> str:
        return self._studio["base_url"] if self.config.provider == "studio" else self.config.base_url

    @property
    def model(self) -> str:
        return self._studio["model"] if self.config.provider == "studio" else self.config.model

    @property
    def model_label(self) -> str:
        """画面に出す LLM の名前。studio の同梱 LLM なら「Gemma 4 E4B」のような名前(studio が返す)、自分の LLM ならモデル ID。"""
        if self.config.provider == "studio":
            return self._studio["label"] or (self._studio["model"].rsplit("/", 1)[-1].rsplit("\\", 1)[-1] if self._studio["model"] else "")
        return self.config.model

    @property
    def model_key(self) -> str:
        """studio の同梱 LLM の種類(e4b / 12b / 26b-a4b)。自分の LLM なら空。"""
        return self._studio["key"] if self.config.provider == "studio" else ""

    @property
    def context_tokens(self) -> int:
        """LLM の文脈長(トークン)。0 = 不明・大きい。studio の同梱 LLM は 16384 など小さいので、履歴をこれに収める(agent.py の history_budget)。"""
        return self._studio["context_tokens"] if self.config.provider == "studio" else self.config.context_tokens

    @property
    def kind(self) -> str:
        """接続先の種類: "bundled"(管理役の同梱 LLM)/ "api"(登録した API・config の API)/ ""(管理役にまだ聞いていない、または古い管理役)。"""
        return self._studio.get("kind", "") if self.config.provider == "studio" else "api"

    @property
    def tools_mode(self) -> str:
        """LLM に出すツールの数("full" / "core")。管理役が選んでいる LLM から決めた値、無ければ config の値。"""
        if self.config.provider == "studio" and self._studio.get("tools") in ("full", "core"):
            return self._studio["tools"]
        return self.config.tools

    @property
    def vision_trust(self) -> str:
        """画像の判定の信用度("low" / "high")。管理役の値。無ければ(古い管理役)同梱の E4B なら low・それ以外は high。"""
        if self.config.provider == "studio":
            v = self._studio.get("vision_trust")
            if v in ("low", "high"):
                return v
            return "low" if self.model_key == "e4b" else "high"
        return "high"

    def wants_thinking(self) -> bool:
        """要求に enable_thinking = true を付けるか。管理役が on / off と教えればそれ。auto・無しなら、API は触らない(False)・同梱と古い管理役は config の規則。"""
        if self.config.provider != "studio":
            return self.config.wants_thinking()
        mode = self._studio.get("thinking")
        if mode == "on":
            return True
        if mode == "off":
            return False
        return False if self.kind == "api" else self.config.wants_thinking()

    def api_key(self) -> str:
        """要求に付ける鍵。provider = "openai" は config の鍵。studio の API は、登録の api_key_env(環境変数)→ api_key_file(ファイル)→
        (どちらも書いていなければ)環境変数 YUZU_AGENT_API_KEY → 鍵なし、の順。同梱は ""。"""
        if self.config.provider != "studio":
            return self.config.api_key()
        if self.kind != "api":
            return ""
        env = str(self._studio.get("api_key_env") or "").strip()
        path = str(self._studio.get("api_key_file") or "").strip()
        if env:
            key = os.environ.get(env, "").strip()
            if not key:
                raise RuntimeError(f"鍵の環境変数 {env} がありません。設定してから、スタジオを起動し直してください。")
        elif path:
            try:
                key = Path(path).expanduser().read_text().strip()
            except OSError:
                raise RuntimeError("APIキーファイルを読み取れません。studio.local.toml の [agent.llms.*] api_key_file を確認してください。") from None
        else:
            key = os.environ.get("YUZU_AGENT_API_KEY", "").strip()
        if "\n" in key or "\r" in key:
            raise RuntimeError("APIキーは1行の文字列で指定してください。")
        return key

    def redact(self, value: str) -> str:
        try:
            key = self.api_key()
        except RuntimeError:
            return value
        return value.replace(key, "[REDACTED]") if key else value      # 鍵が空のとき "" を置き換えると全文字の間に [REDACTED] が入り、JSON が壊れる(2026-12-03)

    async def resolve_studio(self):
        """管理役に、いま選んでいる LLM を使える状態にしてもらい、接続先・モデル・使い方を受け取る(provider = "studio" のときだけ)。
        POST /api/agent/llm/ensure(選んでいるのが同梱ならモデルを起動、API ならそのまま)。古い管理役は 404 なので、従来の /api/llm/ensure(同梱 LLM)に戻る。"""
        if self.config.provider != "studio":
            return
        self.ensuring_since = time.time()
        try:
            for attempt in range(4):
                async with httpx.AsyncClient(base_url=self.config.studio_url, trust_env=False, timeout=600) as client:
                    r = None
                    if time.monotonic() >= self._legacy_until:
                        r = await client.post("/api/agent/llm/ensure")
                        if r.status_code == 404:
                            self._legacy_until = time.monotonic() + LEGACY_RETRY_S
                            r = None
                    if r is None:
                        r = await client.post("/api/llm/ensure")
                if r.status_code >= 300:
                    raise RuntimeError(f"StudioのLLMを起動できません (HTTP {r.status_code})。Studioの画面でLLMの状態を確認してください。")
                js = r.json()
                if js.get("model") or attempt == 3:
                    break
                # Studio が LLM を入れ替えている瞬間(GPU の仕事の前に止めている最中)は model が空で返る(2026-12-05 の実例)。少し待って聞き直す
                await asyncio.sleep(3)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Studioに接続できません ({type(exc).__name__})。Studioを起動してください。") from None
        finally:
            self.ensuring_since = None
        new = {"base_url": str(js.get("base_url") or "").rstrip("/"), "model": str(js.get("model") or ""),
               "context_tokens": max(0, int(js.get("context_tokens") or 0)), "label": str(js.get("label") or ""),
               "key": str(js.get("key") or ""), "kind": str(js.get("kind") or ""),
               "tools": str(js.get("tools") or ""), "thinking": str(js.get("thinking") or ""),
               "vision_trust": str(js.get("vision_trust") or ""), "api_key_env": str(js.get("api_key_env") or ""),
               "api_key_file": str(js.get("api_key_file") or ""), "in_use": max(0, int(js.get("in_use") or 0))}
        before = (self._studio.get("base_url"), self._studio.get("model"))
        self._studio = new
        if not new["base_url"] or not new["model"]:
            raise RuntimeError("StudioがLLMの接続先を返しませんでした。")
        if before[0] and before[0:2] != (new["base_url"], new["model"]):
            self.reset_capabilities()      # 接続先かモデルが替わった: 画像入力の確認をやり直す

    def reset_capabilities(self):
        """LLM が替わったとき: 画像入力の確認を次の ensure_capabilities でやり直し、stream の可否の記憶も戻す。"""
        self._checked_at = 0
        self._stream_ok = True

    def forget_studio(self):
        """選んでいる LLM を替えた直後: 管理役から得た口を捨てる(次の要求の前に聞き直す)。"""
        self._studio = dict(EMPTY_STUDIO)
        self.capabilities = {"checked": False, "vision": None, "vision_status": "未確認"}
        self.reset_capabilities()

    async def check_connection(self):
        async with self._probe_lock:
            # Clear old results before querying a possibly changed server/model.
            self.capabilities = {"checked": False, "vision": None, "vision_status": "確認中"}
            self._checked_at = 0
            try:
                models = await self.request("GET", "models")
                records = models.get("data", [])
                ids = [r["id"] for r in records]
                if self.model not in ids:
                    raise RuntimeError("設定されたモデルIDがサーバーにありません。")
                record = next(r for r in records if r["id"] == self.model)
                advertised = record.get("architecture", {}).get("input_modalities", [])
                # Probe real image acceptance; model metadata alone is not sufficient.
                def chunk(kind, data):
                    return struct.pack('>I',len(data)) + kind + data + struct.pack('>I',zlib.crc32(kind+data))
                png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR',struct.pack('>IIBBBBB',32,32,8,2,0,0,0))
                png += chunk(b'IDAT',zlib.compress((b'\0'+bytes([50,180,70])*32)*32)) + chunk(b'IEND',b'')
                try:
                    probe = await self.request("POST", "chat/completions", {
                        "model": self.model, "messages": [{"role": "user", "content": [
                            {"type": "text", "text": "画像の色を日本語で一語だけ答えてください。ツールは使わないでください。"},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,"+base64.b64encode(png).decode()}}]}],
                        "tools": [{"type":"function","function":{"name":"connection_probe","description":"接続テスト用。実行不要。","parameters":{"type":"object","properties":{}}}}],
                        "tool_choice": "auto", "parallel_tool_calls": False, "max_tokens": 128, "temperature": 0})
                    answer = probe["choices"][0]["message"].get("content", "") or ""
                    verified = "緑" in answer or "green" in answer.lower()
                    self.capabilities = {"checked": True, "vision": verified,
                        "vision_status": "対応（画像入力を実測確認）" if verified else "未確認（画像テストの回答を確認できません）",
                        "image_advertised": "image" in advertised}
                except (RuntimeError, KeyError, IndexError, TypeError) as exc:
                    self.capabilities = {"checked": True, "vision": False, "vision_status": "利用不可（画像入力テスト失敗）",
                        "image_advertised": "image" in advertised,
                        "vision_error": str(exc) if isinstance(exc, RuntimeError) else "画像応答形式を確認できません。"}
                self._checked_at = time.monotonic()
                return {"ok": True, "models": ids, "model": self.model, **self.capabilities}
            except Exception:
                self.capabilities = {"checked": False, "vision": None, "vision_status": "未確認（接続確認失敗）"}
                raise

    async def ensure_capabilities(self):
        if time.monotonic() - self._checked_at > 3600:    # 画像入力の再確認は 1 時間ごと(5 分ごとだと llama-server のキャッシュを押し出していた)
            async with self._ensure_lock:              # 同時に始まった会話は、1 つの確認を待って使い回す(それぞれが確認すると、LLM の順番待ちが延びる)
                if time.monotonic() - self._checked_at > 3600:
                    await self.check_connection()
        return self.capabilities

    RETRIES = 3          # 接続が切れたときの再試行(studio は GPU の空き具合で llama-server を CPU 版 / GPU 版に入れ替えるので、その瞬間の要求が切れる。2026-12-03)

    BUSY_WAIT_S = 5      # 返事の途中のエラーのあと、送り直すまでの目安(2 回目はこの倍)。ほかの返事が終わるのを待つ

    async def request(self, method, path, payload=None):
        for attempt in range(self.RETRIES):
            await self.resolve_studio()
            key = self.api_key()      # 接続先(同梱 / API)は resolve_studio で決まるので、その後で読む
            try:
                async with httpx.AsyncClient(base_url=self.base_url + "/", trust_env=False, transport=self._transport,
                                             timeout=self.config.timeout, follow_redirects=False) as client:
                    r = await client.request(method, path, json=payload,
                                             headers={"Authorization": f"Bearer {key}"} if key else {})
                break
            except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:      # 接続の失敗だけ再試行(タイムアウトは再試行しない)
                if attempt + 1 >= self.RETRIES:
                    raise RuntimeError(f"LLMに接続できません ({type(exc).__name__})。") from None
                await asyncio.sleep(3)
            except httpx.HTTPError as exc:
                raise RuntimeError(f"LLMに接続できません ({type(exc).__name__})。") from None
        if r.status_code in (401, 403):        # 外部の API は鍵が要ることが多い。鍵の置き場所を案内する
            raise RuntimeError(f"LLM HTTP {r.status_code}。鍵が無いか、違います。studio.local.toml の api_key_env / api_key_file を確認してください。")
        if r.status_code >= 300:
            # Do not leak headers, request bodies, or untrusted error pages.
            raise RuntimeError(f"LLM HTTP {r.status_code}。接続先・キー・モデルIDを確認してください。")
        try:
            return r.json()
        except ValueError:
            raise RuntimeError("LLMがJSON以外の応答を返しました。") from None

    async def stream_chat(self, payload, on_delta):
        """chat/completions を stream で呼び、届いた分を on_delta(kind, text) で知らせながら、stream なしと同じ形の応答に組み直す。
        kind: "content"(返事の本文)/ "reasoning"(思考)/ "reset"(接続し直したので、それまでの下書きを捨てる)/
        "ahead"(送る時点で、Studio 自身が先に LLM を使っている数)/ "start"(最初の 1 つが届いた = 順番が来た)/ "busy"(混み合って断られたので、待って送り直す)。
        接続の失敗は、まだ何も届いていなければ request と同じく再試行する。HTTP の失敗は StreamUnsupported(呼び手が stream なしに戻す)。
        途中で届いたエラーは、下書きを捨てて待ってから送り直す(ツールはまだ何も実行していない)。続けば、理由の分かる RuntimeError にする。"""
        body = {**payload, "stream": True}
        for attempt in range(self.RETRIES):
            await self.resolve_studio()
            key = self.api_key()
            content, reasoning, calls, finish, usage, received = "", "", {}, None, {}, False
            if self.kind == "bundled" and self._studio["in_use"]:
                on_delta("ahead", self._studio["in_use"])
            try:
                async with httpx.AsyncClient(base_url=self.base_url + "/", trust_env=False, transport=self._transport,
                                             timeout=self.config.timeout, follow_redirects=False) as client:
                    async with client.stream("POST", "chat/completions", json=body,
                                             headers={"Authorization": f"Bearer {key}"} if key else {}) as r:
                        if r.status_code >= 300:
                            await r.aread()
                            if r.status_code >= 500:
                                try:
                                    failed = StreamFailed(r.json()["error"])
                                except (ValueError, KeyError, TypeError):
                                    failed = None
                                if failed and failed.context_full:      # stream を断られたのではない(stream なしで送り直すと、もっと重なる)
                                    raise failed
                            raise StreamUnsupported(r.status_code)
                        async for line in r.aiter_lines():
                            line = line.strip()
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                            except ValueError:
                                raise RuntimeError("LLMがJSON以外の応答を返しました。") from None
                            if chunk.get("error"):
                                raise StreamFailed(chunk["error"])
                            if not received:
                                received = True; on_delta("start", "")
                            if isinstance(chunk.get("usage"), dict):
                                usage = chunk["usage"]
                            for choice in chunk.get("choices") or []:
                                delta = choice.get("delta") or {}
                                if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
                                    reasoning += delta["reasoning_content"]; on_delta("reasoning", delta["reasoning_content"])
                                if isinstance(delta.get("content"), str) and delta["content"]:
                                    content += delta["content"]; on_delta("content", delta["content"])
                                for tc in delta.get("tool_calls") or []:
                                    slot = calls.setdefault(int(tc.get("index", 0)), {"id": None, "type": "function", "function": {"name": "", "arguments": ""}})
                                    if tc.get("id"):
                                        slot["id"] = tc["id"]
                                    fn = tc.get("function") or {}
                                    if isinstance(fn.get("name"), str):
                                        slot["function"]["name"] += fn["name"]
                                    if isinstance(fn.get("arguments"), str):
                                        slot["function"]["arguments"] += fn["arguments"]
                                if choice.get("finish_reason"):
                                    finish = choice["finish_reason"]
                break
            except StreamFailed as exc:
                if attempt + 1 >= self.RETRIES:
                    raise RuntimeError("LLMへの問い合わせが重なって、扱える量を超えました。ほかの返事や生成が終わってから、もう一度送信してください。" if exc.context_full
                                       else "LLMが返事の途中でエラーを返しました。もう一度送信してください。") from None
                on_delta("reset", "")
                if exc.context_full:
                    on_delta("busy", "")
                await asyncio.sleep(self.BUSY_WAIT_S * (attempt + 1) * random.uniform(0.5, 1.5))      # 一緒に失敗した問い合わせと、また重ならないように
            except (httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                if received or attempt + 1 >= self.RETRIES:
                    raise RuntimeError(f"LLMに接続できません ({type(exc).__name__})。") from None
                on_delta("reset", "")
                await asyncio.sleep(3)
            except httpx.HTTPError as exc:
                raise RuntimeError(f"LLMに接続できません ({type(exc).__name__})。") from None
        message = {"role": "assistant", "content": content or None}
        if calls:
            message["tool_calls"] = [{**calls[i], "id": calls[i]["id"] or f"call_{i}"} for i in sorted(calls)]
        return {"choices": [{"message": message, "finish_reason": finish}], "usage": usage}

    async def models(self):
        data = await self.request("GET", "models")
        return [m["id"] for m in data.get("data", [])]

    async def post_chat(self, payload, on_delta=None):
        """on_delta があり [llm] stream が有効なら stream で(返事が流れて出る)。stream に対応しない接続先なら、以後は stream なしに戻す。"""
        if on_delta is not None and self.config.stream and self._stream_ok:
            try:
                return await self.stream_chat(payload, on_delta)
            except StreamUnsupported:
                self._stream_ok = False
                on_delta("reset", "")
        return await self.request('POST','chat/completions',payload)

    async def complete(self, messages, tools, tool_choice="auto", on_delta=None):
        payload = {"model": self.model, "messages": messages,
            "tools": tools, "tool_choice": tool_choice, "parallel_tool_calls": False,
            "temperature": 0.2, "max_tokens": self.config.max_tokens}
        if self.wants_thinking():
            payload["chat_template_kwargs"] = {"enable_thinking": True}
        data = await self.post_chat(payload, on_delta)
        try:
            choice = data["choices"][0]
            if choice.get('finish_reason') == 'length' and self.config.retry_max_tokens > self.config.max_tokens:
                # No tool has been dispatched: discard the entire partial response and
                # retry model inference once, never replay an application operation.
                retry_messages=[dict(m) for m in messages]
                instruction='出力は簡潔に。長い評価は1〜2シーンずつツールへ保存し、残りは次の呼び出しで扱ってください。'
                if retry_messages and retry_messages[0].get('role')=='system':
                    retry_messages[0]['content']+='\n'+instruction
                else: retry_messages.insert(0,{'role':'system','content':instruction})
                payload = {**payload,'max_tokens':self.config.retry_max_tokens,'messages':retry_messages}
                if on_delta is not None:
                    on_delta('reset', '')
                data = await self.post_chat(payload, on_delta)
                choice = data['choices'][0]
            self.last_completion = {'finish_reason':choice.get('finish_reason'),'usage':data.get('usage',{}),'max_tokens':payload['max_tokens']}
            if choice.get("finish_reason") == "length":
                raise RuntimeError(f"LLMの応答が上限{payload['max_tokens']}トークンで途切れました。この応答内の新たな操作は実行していません。生成済みの作品や保存済みの判定は残っています。少数シーンずつ確認してください。")
            msg = choice["message"]
            return {k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")}
        except (KeyError, IndexError, TypeError):
            raise RuntimeError("LLM応答の形式を解釈できません。") from None
