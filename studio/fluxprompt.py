# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""FLUX 3 Klein 向けのプロンプト作り(ライト版の画像タブのプロンプト強化)。

FLUX 3 Klein は 200 語ほどの情景の説明文(キャプション)で学習されていて、短い指示をそのまま渡すと平凡な絵になる(モデルカードも
「プロンプトのアップサンプラーを使う」ことを求めている)。公式のアップサンプラーは 18.8GB あるので、同梱 LLM(Gemma 4)に、
Black Forest Labs が「外部の視覚言語モデル向け」に公開しているシステムプロンプト(t2i / i2i)を渡して書き直させる。
姉妹アプリ flux3-klein-studio の upsampler.py から、この 2 つの型(t2i / i2i)だけを移した。

- システムプロンプト: https://github.com/black-forest-labs/flux-3-image-klein の src/flux3/pup_prompts_external_vlm.json
  (Apache-2.0。固定したコミット)。このリポジトリには入れず、初めて使うときに 1 回だけ取得して、LLM の道具の置き場所
  (`<tools_dir>/flux3/`。git の管理外)に写しておく。取得できなければ短い内蔵の指示で書き直し、その旨を返す(黙って変えない)。
- 参照画像があるとき(編集)は i2i。文を先、画像を後に並べる(公式の外部向けの型)。画像は公式の大きさの枠(1 枚 1MP、2 枚は 724²、
  3 枚以上は 512² ずつ)に縮め、白地に合成した RGB の JPEG にして data URI で渡す。
- 復号は公式と同じ: 温度 0、top_p 0.95、top_k 20、presence_penalty は t2i が 1.5 で i2i が 0.0、最大 3584 トークン。
"""
import asyncio
import base64
import io
import json
import logging
import math
import os
from pathlib import Path
from typing import Callable, Optional

import httpx

from . import llm as llm_mod
from .llm import LlmError

log = logging.getLogger("studio.fluxprompt")

# BFL が外部の視覚言語モデル向けに公開しているシステムプロンプト(Apache-2.0)。2026-10-17 のコミットに固定する
PROMPTS_URL = ("https://raw.githubusercontent.com/black-forest-labs/flux-3-image-klein/"
               "458dcc00e4719f65be0d9a611d52d9cf86ba980d/src/flux3/pup_prompts_external_vlm.json")
PROMPTS_FILE = "pup_prompts_external_vlm.json"
MODES = ("t2i", "i2i")                   # このファイルの 4 つの型のうち、使うのは 2 つ(t2i_bbox / i2i_bbox は使わない)
FETCH_TIMEOUT_S = 30.0
MAX_TOKENS = 3584
MAX_CHARS = 8000                         # ライト版の画像のハンドラが受けるプロンプトの上限(sdcpp.normalize)
PRESENCE_PENALTY = {"t2i": 1.5, "i2i": 0.0}
SAMPLING = {"top_k": 20, "repeat_penalty": 1.0}     # 公式の復号に合わせる(管理役の既定は top_k 64・repeat_penalty 1.1)
MAX_PIXELS_BY_REFS = {1: 1024 * 1024, 2: 724 * 724}        # 3 枚以上は 512² ずつ

# 公式のシステムプロンプトを取得できなかったときの、短い内蔵の指示
FALLBACK_SYSTEM = (
    "You are the FLUX 3 Image Klein prompt upsampler. Rewrite the user's request as one complete "
    "visual scene caption: medium and style, scene, lighting and camera, each subject with its "
    "colors, materials and position in the frame. Preserve requested edits and references. "
    "Output only the caption, without explanations or markdown."
)


def cache_path(cfg) -> Path:
    """システムプロンプトの写しの場所: <LLM の道具の置き場所>/flux3/(既定は components/llm/flux3/。components/ は git の管理外)。"""
    return llm_mod.tools_dir_of(cfg) / "flux3" / PROMPTS_FILE


def _http_fetch(url: str) -> str:
    r = httpx.get(url, timeout=FETCH_TIMEOUT_S, follow_redirects=True)
    r.raise_for_status()
    return r.text


def _valid(data) -> bool:
    return isinstance(data, dict) and all(isinstance(data.get(m), str) and data[m].strip() for m in MODES)


def _read_cache(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if _valid(data) else None


def system_prompts(cfg, fetch: Optional[Callable[[str], str]] = None) -> dict:
    """公式のシステムプロンプト({"t2i": ..., "i2i": ..., ...})。写しがあればそれ、無ければ 1 回だけ取得して写す。
    取得できない・形が違うときは {}(何も残さない。次の呼び出しでまた取りに行く)。ブロッキングなので、スレッドから呼ぶこと。"""
    path = cache_path(cfg)
    cached = _read_cache(path)
    if cached is not None:
        return cached
    try:
        text = (fetch or _http_fetch)(PROMPTS_URL)
        data = json.loads(text)
        if not _valid(data):
            raise ValueError("t2i / i2i の文がありません")  # i18n-skip: ログにだけ出る
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return data
    except (httpx.HTTPError, ValueError, OSError) as e:
        log.warning("FLUX 3 の公式のシステムプロンプトを取得できませんでした(%s)。内蔵の簡易な指示で書き直します", e)
        return {}


def reference_size(width: int, height: int, n_refs: int, multiple: int = 32) -> tuple:
    """公式の参照画像の大きさの枠: 1 枚なら 1MP、2 枚なら 724²、3 枚以上は 512² ずつ(32 の倍数)。"""
    cap = MAX_PIXELS_BY_REFS.get(n_refs, 512 * 512)
    floor = lambda v: max(multiple, int(math.floor(v / multiple)) * multiple)  # noqa: E731
    w = max(multiple, round(width / multiple) * multiple)
    h = max(multiple, round(height / multiple) * multiple)
    if w * h > cap:
        beta = math.sqrt(width * height / cap)
        w, h = floor(width / beta), floor(height / beta)
    return w, h


def image_part(image, n_refs: int = 1) -> dict:
    """PIL 画像かバイト列 -> OpenAI 互換の image_url。公式と同じ前処理: 向きを直し、透明は白で埋めた RGB にし、枠に LANCZOS で縮め、JPEG q92。"""
    from PIL import Image, ImageOps

    if isinstance(image, (bytes, bytearray)):
        image = Image.open(io.BytesIO(image))
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba)
    image = image.convert("RGB")
    size = reference_size(image.width, image.height, n_refs)
    if image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=92)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")}}


def build_messages(mode: str, text: str, images=(), width: Optional[int] = None, height: Optional[int] = None,
                   prompts: Optional[dict] = None) -> tuple:
    """(システムプロンプト, user の content)。t2i の content は文字(大きさが分かれば先頭に `TARGET CANVAS: 幅:高さ` の行)、
    i2i は [文("User request: ..."), 画像, ...](文が先)。prompts に該当の型が無ければ、内蔵の簡易な指示。"""
    if mode not in MODES:
        raise ValueError(f"mode は {MODES} のどちらかです")  # i18n-skip: 呼び出し側の誤り(画面には出ない)
    text = (text or "").strip()
    system = ((prompts or {}).get(mode) or "").strip() or FALLBACK_SYSTEM
    if mode == "i2i":
        content = [{"type": "text", "text": f"User request: {text}"}]
        content += [image_part(img, len(images)) for img in images]
        return system, content
    if width and height:
        text = f"TARGET CANVAS: {width}:{height}\n{text}"
    return system, text


async def enhance(llm, cfg, text: str, image_paths=(), width: Optional[int] = None, height: Optional[int] = None,
                  fetch: Optional[Callable[[str], str]] = None) -> dict:
    """{"text": キャプション, "fallback": 公式のシステムプロンプトが取れず、簡易の指示で書き直したか}。
    image_paths があれば編集用(i2i。投影ファイルが要る)、無ければ t2i(テキストだけ。投影ファイルは要らない)。失敗は LlmError。"""
    prompts = await asyncio.to_thread(system_prompts, cfg, fetch)
    mode = "i2i" if image_paths else "t2i"
    fallback = not (prompts.get(mode) or "").strip()

    def _load() -> list:
        return [Path(p).read_bytes() for p in image_paths]
    try:
        images = await asyncio.to_thread(_load)
        system, content = await asyncio.to_thread(build_messages, mode, text, images, width, height, prompts)
    except (OSError, ValueError) as e:      # 参照画像を読めない・画像として読めない(PIL の UnidentifiedImageError は OSError の子)
        raise LlmError(f"参照画像を読めませんでした: {e}")
    sampling = {**SAMPLING, "presence_penalty": PRESENCE_PENALTY[mode]}
    if mode == "t2i":
        answer = await llm.chat(system, content, max_tokens=MAX_TOKENS, temperature=0.0, sampling=sampling)
    else:
        answer = await llm.chat_parts(system, content, max_tokens=MAX_TOKENS, temperature=0.0, sampling=sampling)
    answer = (answer or "").strip()
    if not answer:
        raise LlmError("LLM が空の答えを返しました。もう一度試してください")
    if len(answer) > MAX_CHARS:
        raise LlmError(f"書き直した文が長すぎます({len(answer)} 文字。上限は {MAX_CHARS} 文字)。もう一度試すか、指示を短くしてください")
    return {"text": answer, "fallback": fallback}
