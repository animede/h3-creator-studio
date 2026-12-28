# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""「この案で生成する」で作った画像と動画が、希望どおりにできたかを確かめる(画面は web/check.js、入り口は POST /api/plan/check と /api/plan/fix)。
2 つを見る。動画は、3 コマで向きだけを見る(check_video)。どちらも知らせるだけで、作り直すかは利用者が決める(自動では作り直さない)。
- 向き: 縦長の絵が 90 度横倒しになっていないか。どの LLM でも見る。
- 中身: 希望した物・数・色・位置・文字などが絵にあるか。細かいところまで見分けられる LLM(26B が GPU で動いているとき。Llm.reads_details)だけ。
測った数字と、この作りにした理由は docs/SPEC.md の「できあがりを確かめる」。"""
import asyncio
import base64
import io
import re

from . import media, plan

# 向きの聞き方。小さい LLM に「頭は足より上、空は上」と説明を足すと、人も空も無い部屋や街の横倒しを見落とす。26B は、説明があるほうが、上下のはっきりしない絵の誤りが少ない(docs/SPEC.md)
UPRIGHT = "Is this picture the right way up? Answer with one word: yes or no."
UPRIGHT_26B = "Is this picture the right way up? Heads are above feet, the sky is at the top. Answer with one word: yes or no."
VIDEO_AT = (0.5, 0.1, 0.9)            # 動画で見るところ(長さに対する割合)。途中から倒れていく動画も、倒れて始まり途中で戻る動画もあるので、初めと終わりの近くも見る
TURN_GAP, TURN_SIDES = 1.0, 3.0       # 横倒しと見る差(is_turned)
TURN_SIDE, LOOK_SIDE = 512, 1024      # LLM に渡す絵の長辺(向きは小さくてよい)
WANT_MAX, SEEN_MAX, POINTS_MAX = 50, 80, 6

ABOUT = ("thing", "number", "color", "position", "words", "action", "place", "style", "frame", "purpose")
SETTINGS = ("style", "frame", "purpose")      # 画風・向き・使い道は、ポップアップで選ぶ設定(選び直していることもある)なので、絵とは比べない。「見るな」と書いても見るので、種類を答えさせて、こちらで外す

POINTS_SCHEMA = {
    "type": "object", "required": ["checks"],
    "properties": {"checks": {"type": "array", "minItems": 1, "maxItems": POINTS_MAX, "items": {
        "type": "object", "required": ["want", "about", "seen", "ok"],
        "properties": {"want": {"type": "string", "maxLength": WANT_MAX}, "about": {"type": "string", "enum": list(ABOUT)}, "seen": {"type": "string", "maxLength": SEEN_MAX}, "ok": {"type": "boolean"}}}}},
}
POINTS_SYSTEM = """You check whether a generated picture shows what the user asked for. Answer in JSON.
Split the wish into its concrete visible points: who or what, how many, colors, left/right position, written words, pose or action, place and weather. For each point:
- want: the point, in {lang}. Always name the thing itself (not just "5" but "five apples").
- about: style = drawing style or medium (anime, watercolor, photo, cinematic). frame = portrait, landscape, square or size. purpose = what it is for (wallpaper, thumbnail). Otherwise thing, number, color, position, words, action or place.
- seen: what the picture really shows for that point, in {lang}. Look carefully; count objects one by one.
- ok: false only when the picture clearly contradicts the point or the thing is missing. If it is hidden or unclear, true.
Do not check beauty, or things the wish does not mention."""

# 直しかた: 「失敗した絵がどう見えたか」は渡さない。渡すと、その説明(「4 羽しかいない」など)が新しい文に混ざって、かえって外れた
FIX_SYSTEM = """You rewrite an English prompt for an image model so that the important points of the user's wish come out more reliably.
Output only the new prompt: 2 to 5 plain sentences, no headings. Keep everything else in the prompt. Put the important points first and describe them in a concrete, visual way
(for a number, list the objects one by one with their places; for a clock, say where each hand points; for an amount, say exactly where it reaches; for fingers, say which are up and which are folded).
Words to be written in the picture stay in their original language, inside double quotes.
Describe only the finished picture. Never mention mistakes, earlier pictures, or what is missing."""


def _wish(text: str) -> str:
    """確かめる希望の文。案の本文を書き直したときは、その文が来る(長ければ、初めのほうだけを見る)。"""
    return plan.check_wish((text or "").strip()[:plan.WISH_MAX])


def _open(data: bytes):
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    return im.convert("RGB")


def _part(im, side: int) -> dict:
    im = im.copy()
    im.thumbnail((side, side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")}}


async def is_turned(llm, im) -> bool:
    """90 度横倒しらしいか。「横倒しですか」と直に聞くと見落とすので、そのまま・左に倒す・右に倒すの 3 つについて「正しい向きか」を聞いて比べる。
    横倒しの絵は、片方に倒すと正しく、反対に倒すと逆さまになる。だから、いまの向きより正しそう(TURN_GAP)なだけでなく、左右の差(TURN_SIDES)も見る。
    左右の差が無いのは、真上から見た料理や花の接写のような、上下のはっきりしない絵(差を見ないと、これを横倒しと言う)。"""
    parts = await asyncio.to_thread(lambda: [_part(im.rotate(a, expand=True), TURN_SIDE) for a in (0, 90, 270)])
    ask = {"type": "text", "text": UPRIGHT_26B if llm.has_detail_model() else UPRIGHT}
    now, left, right = [await llm.yes_no([p, ask]) for p in parts]
    return max(left, right) - now > TURN_GAP and abs(left - right) > TURN_SIDES


async def wrong_points(llm, im, wish: str) -> list:
    """希望と違うところ [{want, seen}]。無ければ []。"""
    part = await asyncio.to_thread(_part, im, LOOK_SIDE)
    answer = await llm.chat_parts(POINTS_SYSTEM.replace("{lang}", "Japanese" if plan.language(wish) == "日本語" else "the language of the wish"),
                                    [part, {"type": "text", "text": f"Wish: {wish}"}], 900, 0.0, plan.sampling("checks", POINTS_SCHEMA))
    checks = (plan._json(answer) or {}).get("checks")
    if not isinstance(checks, list):
        raise plan.PlanError("LLM の答えを読めませんでした")
    text = lambda c, k: re.sub(r"\s+", " ", str(c.get(k) or "")).strip()
    return [{"want": text(c, "want"), "seen": text(c, "seen")} for c in checks
            if isinstance(c, dict) and c.get("ok") is False and c.get("about") not in SETTINGS and text(c, "want")]


async def check(llm, data: bytes, wish: str, fetch: bool = False) -> dict:
    """{looked: 見たもの(direction / content)の並び, turned, wrong: [{want, seen}], missing}。見るものが無ければ looked は空(LLM も起こさない)。
    横倒しなら、中身は見ない(倒れた絵では、数も位置も正しく読めない)。
    missing: LLM が絵を見るためのファイルが無ければ、その大きさ(GB)。何も見ずに返す。fetch なら、取得してから見る。"""
    wish = _wish(wish)
    im = await asyncio.to_thread(_open, data)
    looked, wrong, portrait = [], [], im.height > im.width
    if (portrait or llm.has_detail_model()) and not fetch:
        missing = await llm.missing_projector()
        if missing:
            return {"looked": [], "turned": False, "wrong": [], "missing": missing}
    if portrait:
        looked.append("direction")
        if await is_turned(llm, im):
            return {"looked": looked, "turned": True, "wrong": [], "missing": ""}
    if await llm.reads_details():
        looked.append("content")
        wrong = await wrong_points(llm, im, wish)
    return {"looked": looked, "turned": False, "wrong": wrong, "missing": ""}


async def check_video(llm, path, width: int, height: int, fetch: bool = False) -> dict:
    """動画の向きだけを見る。答えの形は check と同じ。VIDEO_AT のどれかのコマが倒れていれば、横倒しと見る。縦長でなければ、何も見ない。"""
    out = {"looked": [], "turned": False, "wrong": [], "missing": ""}
    if not (width and height and height > width):
        return out
    if not fetch:
        out["missing"] = await llm.missing_projector()
        if out["missing"]:
            return out
    for part in VIDEO_AT:
        data = await asyncio.to_thread(media.frame_at, path, part, TURN_SIDE)
        if not data:
            raise plan.PlanError("動画のコマを取り出せませんでした(ffmpeg が要ります)")
        if await is_turned(llm, await asyncio.to_thread(_open, data)):
            return {**out, "looked": ["direction"], "turned": True}
    return {**out, "looked": ["direction"]}


async def fix_prompt(chat: plan.Chat, wish: str, prompt: str, points: list) -> str:
    """外れたところがかないやすいように、生成に使った英語の文を書き直す。points は check の wrong の want。"""
    points = [p for p in (re.sub(r"\s+", " ", str(p or "")).strip() for p in points) if p]
    if not points:
        raise plan.PlanError("直すところがありません")
    lines = "\n".join(f"- {p}" for p in points)
    return await plan.to_english(chat, FIX_SYSTEM, f"User's wish: {_wish(wish)}\n\nPrompt:\n{plan.check_scene(prompt)}\n\nImportant points:\n{lines}")
