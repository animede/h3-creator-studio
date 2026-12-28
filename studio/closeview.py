# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""人のいない縦長のシーンの演出を、「1 つの物に近づいて写す文」に書き直す(ショート動画)。

H3 は、海・港・広間のような横に広がる景色を縦長で頼むと、横長の絵を 90 度倒して描くことが多い。シードを変えても、位置の文を抜いても、
ほとんど直らなかった(測った本数は docs/SPEC.md)。1 つの物(船首、ランタン、椅子など)に近づいて写す文だけが、よく効いた。
近づくと話の見どころ(広い景色、花火)は減るので、使うのは、ほとんど倒れる水辺の場面(open_water)と、横倒しになったシーンの「やり直す」だけ。
LLM には欄に分けて答えさせ、こちらで 1 つの文につなぐ(動画タブの制作案の PORTRAIT_SYSTEM と同じやり方)。
"""
import json
import re
from typing import Awaitable, Callable, Iterable

from .plan import sampling

Chat = Callable[..., Awaitable[str]]

SYSTEM = """You turn one scene note of a short video into close views of ONE thing. The picture is a TALL vertical frame.
Answer in JSON. Each value is one short plain English phrase in the present tense, without a period.
- views: three different ideas, the best one first. Each idea has:
  - subject: one solid thing you could touch, that belongs to this scene, tells its story and stands upright, such as the bow of a boat, a lamp on a post, a tree trunk, a chair, a bell, a steaming cup, a stack of crates. Name it with one or two visible details, what it does, and where it stands. If the note is about a wide place such as the sea, a harbor, a field, a hall or a street, pick upright things that stand in that place; never the place itself, water, a ripple, light, mist, a pattern, the ground, a floor, a plank, the sky, a whole boat or its hull, or a row of things. If it moves, it moves toward the camera.
  - behind: one solid tall thing of the same place that stands right behind the subject and fills the picture, such as "a weathered shed", "old stone houses", "tall pine trees", "a paneled wall with a window". Never water, waves, a beach, a boat or anything far away.
  - motion: what moves a little, in a few words, such as "steam rises gently".
  The three subjects are three different things.
- camera: "camera holds static", or "camera pushes in slowly" if the note moves the camera.
- shot: "close-up at eye level" or "close-up from a low angle".
- light: the light and the colors of the note, such as "orange evening light".
- sound: the sounds in the note.
Keep the place, the time of day and the mood of the note. Do not add people. Never write that something is missing.
Never write "wide", "view", "panorama", "skyline", "horizon", "distant", "foreground", "row", "line" or "upper part", even if the note does.
"""
VIEW, SHARED = ("subject", "behind", "motion"), ("camera", "shot", "light", "sound")
_TEXT = {"type": "string", "maxLength": 160}
SCHEMA = {"type": "object", "properties": {
    "views": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "object", "properties": {k: _TEXT for k in VIEW}, "required": list(VIEW)}},
    **{k: _TEXT for k in SHARED}}, "required": ["views", *SHARED]}

# 平らな物・広い場所そのもの・形の無いもの・横に長い物(船の全体や船体)。主役や後ろに選ぶと、近づいて写す文でも倒れた(桟橋の板、奥の海、横へ進む船体)
_FLAT = re.compile(r"\b(?:planks?|floors?|flooring|ground|pavement|cobblestones?|tiles?|road|street|deck|surface|water|seawater|sea|ocean|waves?|lake|river|beach|sand|shore|sky|clouds?|"
                   r"horizon|skyline|(?:snow)?fields?|meadow|landscape|ripples?|reflections?|expanse|edge|section|path|pathway|trail|mist|fog|layer|silhouettes?|light|sunlight|glow|glint|shimmer|texture|pattern|point|patch|spot|area|shape|droplets?|drops?|condensation|puddle|foam|steam|dust|snow|snowdrift|drift|mound|earth|soil|dirt|grass|"
                   r"flagstones?|bank|slope|stream|panel|siding|hulls?|boats?|ships?|vessels?|trawlers?|ferry|barge|sides?|corner|gunwale|pebbles?|element|definition|source|harbou?r|bay|coast|coastline|hall|room|office|interior|square|city|town|village)\b", re.I)
# 「wave breaking near …」「edge dusted with …」: 平らな物の名前のあとに、様子を言う語が続く形(手すり・日よけのような、-ing で終わる物の名前は除く)
_TRAILING = re.compile(_FLAT.pattern + r"\s+(?!(?:railing|awning|building|painting|piling|mooring|molding|paneling|lightning|stained|colou?red)s?\b)[a-z]+(?:ing|ed)\b", re.I)
_WATER = re.compile(r"\b(?:sea|seaside|seawater|ocean|harbou?rs?|bay|coasts?|coastline|shores?|shoreline|beach|lakes?|lakeside|rivers?|riverbank|riverside|ponds?|canals?|marina|"
                    r"piers?|quays?|quayside|wharf|docks?|open water|water['’]s surface|water surface)\b", re.I)
# 縦に立つ物。水辺の場面の主役は、この語のある案だけを使う(小石・船べりのような横に広い物を選ぶと、また倒れた)。ほかの場面でも、これのある案を先に
_TALL = re.compile(r"\b(?:\w*posts?|pilings?|poles?|pillars?|columns?|masts?|bow|prow|bollards?|cleat|\w*lamps?|lanterns?|lighthouse|beacon|towers?|trees?|pines?|trunks?|reeds?|stalks?|"
                   r"cattails|crates?|barrels?|stacks?|chairs?|stool|bench|bottles?|cups?|mugs?|vases?|pots?|bells?|markers?|statue|sheds?|huts?|doors?|gate|torii|windows?|stalls?|flags?|ladder|"
                   r"umbrellas?|parasol|flowers?|boulders?|buoys?|anchor|chandelier|candles?|curtains?)\b", re.I)
# 縦に立つ物の案が 1 つも無かった水辺の場面に使う物(港・湖・川・浜のどこにあってもおかしくない)
WATERSIDE = ("A weathered wooden mooring post", "An old iron lamp on a tall pole", "A rope-wrapped wooden piling")
# 水辺の場面で、後ろをふさぐ物(案に使える物が無いとき)。後ろを書かないと、空いた所に海と水平線が描かれて倒れた(13 本中 11 本)。この 2 つでふさいだ文は、12 本ともまっすぐだった。
# 「fills the frame right behind it」と強めると、かえって 12 本中 2 本が倒れた
_INLAND = re.compile(r"\b(?:lakes?|lakeside|rivers?|riverbank|riverside|ponds?)\b", re.I)
_WET = re.compile(r"\b(?:water|waves?|foam|surf|tide|ripples?|sea|spray)\b", re.I)
_FAR = re.compile(r"\b(?:distant|distance|far|faraway|boats?|ships?|vessels?|trawlers?)\b", re.I)
# 主役・後ろの物の名前は、場所や様子を言う前置詞より前にある(「a lamp on the pier」の lamp)
_HEAD = re.compile(r"\b(?:on|in|at|of|by|near|beside|against|behind|under|above|over|along|with|from|to|toward|towards|inside|outside|between|through|that|which|is|are|stands?|sits?|"
                   r"hangs?|glides?|cuts?|cutting|reflecting|rising|rises?|moves?|moving|comes?|coming|rests?|rocks?|leans?|glows?|glowing|sways?)\b", re.I)
_MISSING = re.compile(r"\b(?:nothing|none|n/a|silence|silent|no (?:sound|sounds|motion|people))\b", re.I)


def _head(text: str) -> str:
    """物の名前の部分。「the bow of a boat」は bow。"""
    return _HEAD.split(text, maxsplit=1)[0].strip() or text


def _name(text: str) -> str:
    """名前の最後の語(「wet dark dock plank」の plank)。"""
    words = re.findall(r"[A-Za-z]+", _head(text))
    return words[-1] if words else ""


def flat(text: str) -> bool:
    """平らな物か、広い場所そのものの名前か。"""
    return bool(_FLAT.fullmatch(_name(text)) or _TRAILING.search(_head(text)))


def open_water(direction: str) -> bool:
    """海・港・湖・川など、水の広がる場面の文か。縦長だと、ほとんどが横倒しになった(お祭り・雪の町・カフェは、広い絵のままでもまっすぐ描けた)。"""
    return bool(_WATER.search(direction or ""))


def backdrop(direction: str) -> str:
    return "a dense wall of tall dark trees" if _INLAND.search(direction or "") else "an old stone wall"


def _clean(value) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip(" .,")
    return "" if _MISSING.search(text) else text


def _options(js: dict) -> list:
    """答えの案のうち、使えるもの(主役が平らな物でも広い場所でもない)。後ろの物が平らか遠くのものなら、後ろだけを抜く。"""
    out = []
    for it in js.get("views") if isinstance(js.get("views"), list) else []:
        view = {k: _clean(it.get(k)) for k in VIEW} if isinstance(it, dict) else {}
        if not view.get("subject") or flat(view["subject"]):
            continue
        if flat(view["behind"]) or _FAR.search(view["behind"]):
            view["behind"] = ""
        out.append(view)
    return sorted(out, key=lambda v: (not _TALL.search(v["subject"]), not v["behind"]))      # 縦に立つ物 → 後ろの物まで使える案の順(同じなら、書かれた順)


def _same(a: str, b: str) -> bool:
    return _name(a).lower() == _name(b).lower()


def sentence(view: dict, shared: dict, sound: bool) -> str:
    """1 つの文につなぐ。何が何をする → カメラ → 動き → 撮る大きさ → 後ろの物と光 → 音。"""
    behind = re.sub(r"\s*\b(?:right )?behind\b.*$", "", view["behind"], flags=re.I).strip(" ,")
    light = re.sub(r"^(?:in|under|with|by)\s+", "", shared["light"], flags=re.I)
    back = f"{behind} right behind it" if behind else ""
    back = f"{back} in {light}" if back and light else back or (f"in {light}" if light else "")
    camera = "camera pushes in slowly" if re.search(r"\b(?:push|dolly|zoom|forward|closer)", shared["camera"], re.I) else "camera holds static"      # 横に動くカメラは倒れやすい
    shot = shared["shot"] if "close-up" in shared["shot"].lower() else "close-up at eye level"
    text = ", ".join(v for v in (view["subject"], camera, view["motion"], shot, back, shared["sound"] if sound else "") if v)
    return text[:1].upper() + text[1:] + "."


async def rewrite(chat: Chat, direction: str, *, summary: str = "", sound: bool = True, used: Iterable[str] = ()) -> tuple:
    """演出の文を、1 つの物に近づいて写す文に書き直して (文, 選んだ物) を返す。summary は場面の要約(あれば)。used は、ほかのシーンで選んだ物で、
    案の中から、まだ使っていない物を選ぶ(LLM に「使った物」を見せると、かえって同じ物を選んだ)。使える案が無ければ ("", "")。
    水辺の場面(open_water)は、縦に立つ物の案だけを使い(無ければ WATERSIDE の物)、後ろは必ず何かでふさぐ(backdrop)。"""
    water, options = open_water(direction), []
    note = (f"What happens: {summary.strip()}\n" if (summary or "").strip() else "") + str(direction or "").strip()[:2000]
    for temperature in (0.4, 0.8):       # 使える案が無ければ、もう一度だけ
        try:
            js = json.loads(await chat(SYSTEM, note, max_tokens=700, temperature=temperature, sampling=sampling("close_view", SCHEMA)) or "")
        except ValueError:
            js = {}
        js = js if isinstance(js, dict) else {}
        options = [v for v in _options(js) if not water or _TALL.search(v["subject"])]
        if options:
            break
    if not options and water and _clean(js.get("light")):       # 光まで答えが無ければ、時刻が変わってしまうので使わない
        options = [{"subject": s, "behind": "", "motion": ""} for s in WATERSIDE]
    if not options:
        return "", ""
    if water:
        options = [{**v, "behind": v["behind"] or backdrop(direction), "motion": "" if _WET.search(v["motion"]) else v["motion"]} for v in options]
    used = [u for u in used if u]
    view = next((v for v in options if not any(_same(v["subject"], u) for u in used)), options[0])
    return sentence(view, {k: _clean(js.get(k)) for k in SHARED}, sound), _head(view["subject"])
