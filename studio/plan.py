# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""制作案: 「雨の街を歩く人を、縦長10秒で」のような一言から、動画 1 本の案(題・場面・向き・長さ・画風・大きさ)を作る。

分担: 言葉(題・場面)と、希望に書いてある向き・長さ・画風の読み取りは管理役の LLM。大きさ(解像度)はここで計算し、時間は estimate.py が出す。
動画以外(画像・音楽・MV・ショート動画)の案は plankinds.py が、ここの部品を使って作る。
小さい LLM(E4B)は、書かれていない画風や向きを勝手に決めることがある。そこで、先に利用者の言葉を抜き出させ(*_words)、
その言葉が希望の文に無ければ捨てて「指定なし」に戻す。道具の呼び出しは使わず、JSON の形(スキーマ)で答えを縛る。
"""
import json
import re
import unicodedata
from typing import Awaitable, Callable, Optional

from .styles import STYLES

Chat = Callable[..., Awaitable[str]]        # chat(system, user, max_tokens, temperature, sampling) -> 応答の文字列(Llm.chat)

WISH_MAX = 1000
MIN_SECONDS, MAX_SECONDS = 5, 15            # H3 の 1 本の長さ(handlers/h3.py と同じ)
SHAPES = {"portrait": (9, 16), "landscape": (16, 9), "square": (1, 1)}
NO_SHAPE = "unspecified"


class PlanError(Exception):
    """利用者に見せる失敗(日本語)。"""


# ---- 大きさ ----

# 画素数の目安。MV・ショート動画の画質(448×768 / 576×1024 / 768×1344)と同じ
LEVELS = (("fast", 448 * 768), ("standard", 576 * 1024), ("high", 768 * 1344))
SNAP, MIN_SIDE, SHORT_MAX, LONG_MAX = 32, 256, 768, 1344
RATIO_SLACK = 0.05                          # 32 の倍数にそろえるための、縦横比のずれの許し


def fit(shape: str, pixels: float) -> Optional[tuple]:
    """pixels 以下で最大の (幅, 高さ)。32 の倍数で、短い辺は 768 まで。入らなければ None。"""
    a, b = sorted(SHAPES[shape])
    want, best = b / a, None
    for short in range(MIN_SIDE, SHORT_MAX + 1, SNAP):
        for long in range(short, LONG_MAX + 1, SNAP):
            if long * short > pixels or abs(long / short - want) > (want * RATIO_SLACK if a != b else 0):
                continue
            if best is None or long * short > best[0] * best[1]:
                best = (short, long)
    if best is None:
        return None
    return best if shape == "portrait" else best[::-1]


def sizes(shape: str, seconds: float, budget: Optional[float]) -> list:
    """この GPU で作れる大きさの候補 [{key, width, height}](はやい・標準・きれいの順)。budget は「画素 × 秒」の上限(None は制限なし)。
    上限のせいで標準と同じ大きさになる候補は出さない。"""
    out = {}
    for key, area in LEVELS:
        wh = fit(shape, min(area, budget / seconds) if budget else area)
        if wh:
            out[key] = wh
    return [{"key": k, "width": w, "height": h} for k, (w, h) in out.items() if k == "standard" or (w, h) != out.get("standard")]


def shrunk(shape: str, seconds: float, budget: Optional[float]) -> bool:
    """長さのせいで、標準がいつもの大きさより小さくなっているか(短くすれば大きく作れる)。"""
    return bool(budget) and fit(shape, dict(LEVELS)["standard"]) != fit(shape, min(dict(LEVELS)["standard"], budget / seconds))


# ---- 一言から案へ(LLM) ----

LLM_STYLES = [k for k in STYLES if k != "anime_flat"]      # アニメ(シンプル)は LLM に選ばせず、希望の言葉から決める(read_style)

SCHEMA = {
    "type": "object",
    "properties": {
        "shape_words": {"type": "string", "maxLength": 30}, "shape": {"type": "string", "enum": [NO_SHAPE, *SHAPES]},
        "seconds_words": {"type": "string", "maxLength": 20}, "seconds": {"type": "integer", "minimum": 0, "maximum": 600},
        "style_words": {"type": "string", "maxLength": 30}, "style": {"type": "string", "enum": LLM_STYLES},
        "title": {"type": "string", "maxLength": 40}, "scene": {"type": "string", "maxLength": 400}},
    "required": ["shape_words", "shape", "seconds_words", "seconds", "style_words", "style", "title", "scene"],
}

SYSTEM = """あなたは動画づくりの相談相手です。利用者の短い希望から、1 本の短い動画の案を JSON で作ります。
*_words には、利用者の文からそのまま抜き出した言葉だけを入れます。その言葉が無ければ "" にします。推測して埋めてはいけません。

- shape_words: 画面の向きか使い道を言った言葉(例: 縦長、スマホ用、YouTube、正方形)。無ければ ""。
- shape: shape_words が "" なら unspecified。スマホ・TikTok・ショート・リール・縦 = portrait。YouTube・テレビ・PC・横 = landscape。正方形・インスタの投稿 = square。
- seconds_words: 長さを言った言葉(例: 10秒)。無ければ ""。
- seconds: その秒数。seconds_words が "" なら 0。
- style_words: 画風を言った言葉(例: アニメ風、実写で、水彩画みたいな)。無ければ ""。物や場所の言葉は画風ではない。
- style: style_words が "" なら none。real=実写・リアル、cinema=映画、drama=ドラマ、anime=アニメ、illust=イラスト、sketch=スケッチ・鉛筆、watercolor=水彩、oil=油絵、cg3d=3DCG。
- title: 何の動画かを、{lang}で 20 文字くらいで。
- scene: 動画の場面を、{lang}で 2〜3 文。だれ・何が、どこで、どう動くか、カメラと光、聞こえる音を具体的に書く。利用者が書いた物・人・セリフは必ず入れ、変えない。秒数・画面の向き・使い道は書かない。音楽は、利用者が言ったときだけ書く。
- shape が portrait で、場所が海・湖・草原・砂漠のように広く開けているときだけ、その場所に合う背の高いもの(崖・大きな木・岩など)を奥に入れる。shape が portrait でカメラの希望が無ければ、カメラは動かさず、目の高さにする。走る・歩くものは、カメラのほうへ向かってくる。
{extra}
動画の中に映る物の言葉は、向きや画風ではない。「縦書きの看板」の縦、「四角い窓」の四角、「映画館」の映画、「油絵を描く人」の油絵は、*_words に入れない。

例: 希望「夜の港の船」→ {"shape_words":"","shape":"unspecified","seconds_words":"","seconds":0,"style_words":"","style":"none","title":"夜の港にとまる船","scene":"…"}"""

# 人でないものは、名前を残させる。前は「参照の人物」「参照の物」とだけ書かせていて、すみれの花が人物に、ひまわりが「参照の物」に変わった(2026-12-28、docs/SPEC.md)。
# ここに花や鳥の名前を例として書くと、E4B は別の花の希望にもその名前を写す
REFS_LINE = "- 利用者は、参照の画像などを別に渡している。人は、希望での呼び方(この人、彼女、さくらちゃん)がどうでも、だれのことか書いていなくても(「踊っている」だけなど)、「参照の人物」と書く。人でないもの(花・動物・乗り物・商品など)は、「参照の車」のように、希望に書いてある名前を残して書く。どちらも、顔・服・色は書かず、動き・場所・カメラ・光・音だけを書く。\n"
# 「別の案」の変え方。前の案を見せて「違うものを」と頼むと、E4B は同じ文を写して返すので、見せずに、変える向きをこちらで順に決める
TAKES = (("低い位置から見上げるカメラ", "夕方のやわらかい光"), ("顔や手元に寄ったカメラ", "静かで落ち着いた雰囲気"), ("遠くから全体を見せて、ゆっくり近づくカメラ", "朝のすんだ光"),
         ("正面で待ち受ける、動かないカメラ", "明るく楽しい雰囲気"), ("真上から見下ろすカメラ", "強い光と影"), ("後ろからついていくカメラ", "夜の明かり"))
TAKE_LINE = "- 今回の scene は、{camera}で、{mood}にする(希望に書いてあることと合わないときは、希望を優先する)。場所や動きも、いちばん普通のものは避ける。\n"

_JP = re.compile(r"[぀-ヿ一-鿿]")
_KANJI, _KATA = re.compile(r"[一-鿿々]"), re.compile(r"[ァ-ヺー]")
_STYLE_TAIL = re.compile(r"風|調|画|絵|的|系|作品|撮影|タッチ|スタイル|チック|ライク|アート|イラスト|キャラ|ムービー|ーション|ション")


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).lower()


def said(wish: str, words) -> bool:
    """その言葉が、希望の文に本当に書いてあるか。"""
    q = _norm(words)
    return bool(q) and q in _norm(wish)


def _said_style(wish: str, words: str) -> bool:
    """画風として言ったか。「油絵を描く」(物)と、「映画館」「スケッチブック」(別の言葉の一部)は、画風ではない。"""
    w, q = _norm(wish), _norm(words)
    if not q or q not in w:
        return False
    rest = w[w.index(q) + len(q):]
    if rest.startswith("を"):
        return False
    cut = any(kind.match(q[-1]) and kind.match(rest[:1]) for kind in (_KANJI, _KATA))
    return not cut or bool(_STYLE_TAIL.match(rest))


def language(wish: str) -> str:
    if _JP.search(wish):
        return "日本語"
    return "英語(English)" if wish.isascii() else "利用者の文と同じ言語"


def _json(text: str) -> Optional[dict]:
    """LLM の答えの JSON。スキーマを知らないサーバ(外部の LLM)は前後に文を付けることがあるので、{ } の中だけを読む。読めなければ None。"""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        js = json.loads(m[0]) if m else None
    except ValueError:
        return None
    return js if isinstance(js, dict) else None


def parse(text: str, field: str = "scene") -> dict:
    js = _json(text)
    if js is None or not str(js.get(field) or "").strip():
        raise PlanError("案を作れませんでした。もう一度押すか、希望を少し書き足してください")
    return js


def sampling(name: str, schema: dict) -> dict:
    return {"repeat_penalty": 1.0, "response_format": {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": True}}}


def check_wish(wish: str) -> str:
    wish = (wish or "").strip()
    if not wish:
        raise PlanError("作りたいものを一言書いてください")
    if len(wish) > WISH_MAX:
        raise PlanError(f"希望は {WISH_MAX} 文字以内にしてください")
    return wish


def check_scene(scene: str) -> str:
    scene = (scene or "").strip()
    if not scene:
        raise PlanError("場面を書いてください")
    return scene


_NOT_SHAPE = re.compile(r"[縦横](?:書|縞|じま|軸|笛|断|顔|丁|浜|綱|道|穴)")      # 「縦書きの看板」「横断歩道」は、画面の向きではない


# 希望に書いてあった設定だけを読む(書かれていなければ None・0)
def read_shape(js: dict, wish: str) -> Optional[str]:
    return js["shape"] if js.get("shape") in SHAPES and said(_NOT_SHAPE.sub(" ", wish), js.get("shape_words")) else None


# 平らな塗りのアニメを頼む言い方(_norm した文で見る)。塗り方の言葉は、それだけで。「シンプル」は、アニメか絵そのものに付いているときだけ(「シンプルな部屋で、アニメ風」は違う)
_FLAT_PAINT = re.compile(r"(?:ベタ|べた|バケツ|平)塗り(?=で|風|調|っぽ|に|の(?:アニメ|絵|画)|[、。,.]|$)|(?:平らな|フラットな|シンプルな)塗り|フラットな(?:アニメ|画風|絵|色)|flat-?(?:colou?rs?(?!ed)|anime|shading)")
_FLAT_ANIME = re.compile(r"(?:シンプル|簡単|簡素)な(?:アニメ(?!ーション)(?!を)|絵|画風|線|タッチ)|アニメ[風調絵画]?[のでは、]{0,2}(?:シンプル|簡素)(?:に|な(?:絵|画風|塗り|線|タッチ|感じ)|で|[、。]|$)|アニメ[風調]?\(シンプル\)"
                         r"|simple-?(?:flat-?)?anime|anime\(simple\)")


def read_style(js: dict, wish: str) -> Optional[str]:
    style = js["style"] if js.get("style") in STYLES and js["style"] != "none" and _said_style(wish, js.get("style_words")) else None
    text = _norm(wish)
    if (style in (None, "anime") and _FLAT_PAINT.search(text)) or (style == "anime" and _FLAT_ANIME.search(text)):
        return "anime_flat"
    return style or ("cg3d" if re.search(r"3DCG|フルCG", wish, re.I) else None)


def read_seconds(js: dict, wish: str) -> int:
    try:
        return int(js.get("seconds") or 0) if said(wish, js.get("seconds_words")) else 0
    except (TypeError, ValueError):
        return 0


# 参照の動画を、1 コマ目だけ使う頼み方(「1コマ目を使う」)。案の文には要らないので、希望から外す(画像に替えたあとの「別の案」でも外れるように、参照があればいつも)
_FIRST_FRAME = re.compile(
    r"(?:(?:参照|動画|映像|MV|元)の?)*(?:(?:最初|先頭|はじめ|始め|初め|冒頭)の(?:[1一]\s*)?(?:コマ|フレーム)|(?<![0-9一二三四五六七八九十])[1一]\s*(?:コマ|フレーム)目?)(?:の(?:画像|静止画|絵|ところ))?"
    r"(?:(?:だけ|のみ)?(?:を|で|に|から)?(?:だけ|のみ)?(?:(?:画像|静止画|参照|参考)(?:として|にして|に)?)?(?:だけ|のみ)?(?:使(?:用(?:して|する|し)?|って|った|う|い(?:たい|ます)?)|(?:参照|参考)?(?:にして|にする|する|して))(?:ください|下さい|ほしい|欲しい|作る|作って)?|(?:だけ|のみ)(?=[、。,.\s]|$))"
    r"|(?:please\s+)?(?:(?:only|just)\s+)?us(?:e|ing)\s+(?:(?:only|just)\s+)?(?:(?:the|its)\s+)?(?:first|1st)\s+frame(?:\s+only)?(?:\s+(?:of|from)\s+(?:the\s+|my\s+)?(?:reference\s+)?(?:video|clip))?"
    r"(?:\s+as\s+(?:an?\s+|the\s+)?(?:reference\s*)?(?:image|picture|still)?)?", re.I)


def read_first_frame(wish: str) -> tuple[str, bool]:
    """(その頼みを外した希望, 参照の動画の 1 コマ目だけを使うか)。"""
    text, n = _FIRST_FRAME.subn("", unicodedata.normalize("NFKC", wish))
    return (re.sub(r"^[、。,.\s]+|(?<=[、。,.])[、。,.\s]+", "", text).strip(" 、,"), True) if n else (wish, False)


async def make_plan(chat: Chat, wish: str, refs: bool = False, take: int = 0, video: bool = False) -> dict:
    """{title, scene, shape, seconds, style, note, first_frame}。希望に書かれていない shape・seconds・style は None(画面の値のままにする)。
    refs は参照の画像などがあるか、take は「別の案」を押した回数(0 は最初の案)、video は参照に動画があるか。first_frame は、その 1 コマ目だけを画像にして使う希望か(替えるのは画面)。"""
    wish, first_frame = read_first_frame(check_wish(wish)) if refs else (wish, False)
    wish = check_wish(wish)
    camera, mood = TAKES[(take - 1) % len(TAKES)]
    extra = (REFS_LINE if refs else "") + (TAKE_LINE.format(camera=camera, mood=mood) if take > 0 else "")
    system = SYSTEM.replace("{lang}", language(wish)).replace("{extra}", extra)
    js = parse(await chat(system, wish, 700, 0.8 if take > 0 else 0.3, sampling("plan", SCHEMA)))
    asked = read_seconds(js, wish)
    note = ""
    if asked > MAX_SECONDS:
        note = f"1 本で作れるのは {MAX_SECONDS} 秒までです。もっと長い動画は、ショート動画タブか MV タブで作れます"
    elif 0 < asked < MIN_SECONDS:
        note = f"1 本の長さは {MIN_SECONDS} 秒からです"
    return {"title": re.sub(r"\s+", " ", str(js.get("title") or "")).strip()[:40], "scene": str(js["scene"]).strip(), "shape": read_shape(js, wish),
            "seconds": min(MAX_SECONDS, max(MIN_SECONDS, asked)) if asked > 0 else None, "style": read_style(js, wish), "note": note, "first_frame": first_frame and video}


# ---- 案の場面を、H3 に渡す英語の文に(欄に入れるとき) ----
# 日本語の文のまま渡すと、H3 はその文を字幕のように画面へ描くことが多い(2026-12-27、t2va で確かめた)。英語にすると出ない

# 人の名前にもなる草木。平仮名の「すみれが…」を、E4B は Sumire という人にした(2026-12-28)
PLANTS = "- These Japanese words are plants, not people, unless the note calls a person (さん, ちゃん, a girl named so): すみれ violets, さくら cherry blossoms, ゆり lilies, つばき camellias, なでしこ pink dianthus, かえで and もみじ maple leaves, ふじ wisteria, らん orchids.\n"
PROMPT_SYSTEM = """You turn a short scene note into one English prompt for a video model.
Output only the prompt: 2 to 4 plain sentences in the present tense, no headings, no markdown.
- Keep every person, animal, object, place, action, camera, light and sound in the note. Do not add people or events.
- Spoken lines stay in their original language, inside double quotes, with who says them.
- Never mention subtitles, captions, titles or words shown on screen.
""" + PLANTS
# 縦長: H3 は、海辺のような広い景色を 90 度横倒しに描くことがある(docs/portrait-rotation-20261201.md)。同じ場面でも、
# 「だれが何をする、カメラ、動き、撮る大きさ、背景、音」の順に短くつないだ文にすると、ほとんど倒れない(比べた結果は docs/SPEC.md)。
# 「手前」「上のほう」のような位置の文を並べる書き方は、逆に倒れやすかった。欄に分けて答えさせ、こちらで 1 つの文にする
PORTRAIT_SYSTEM = """You turn a short scene note into the parts of one English prompt for a video model. The picture is a TALL vertical frame.
Answer in JSON. Each part is one short plain English phrase in the present tense, without a period.
- subject: who or what the video shows, what it does, and where. Name it with a concrete noun and one or two visible details. If a person, animal or vehicle moves along, it moves toward the camera (for example "A gray horse trots toward the camera on a village road"), or away from it if the note says so; never along, across or past. Keep every person, animal, object and action of the note.
- camera: one camera move, as the note says, such as "camera pans to follow". A low or high angle is not a move: put it in shot. If the note does not name a move, "camera holds static".
- motion: how the movement looks, two or three words, such as "smooth steady motion" or "minimal motion".
- shot: "close-up" or "medium shot", then "at eye level", or the angle the note gives, such as "from a low angle". Never a wide, long or full shot.
- background: one or two tall things of that place behind the subject, then the sky or ceiling and the light. If the note names nothing tall, add what fits the place: a beach has a tall cliff and palm trees (never dunes), a meadow has a big tree and a hill, a desert has tall rocks, a street has buildings, a room has shelves and a window. For example "old stone houses behind the subject under a pale morning sky".
- speech: who says which line, such as 'the old man says "Hello"'. If nobody speaks in the note, "".
- sound: the sounds in the note, such as "sound of hooves and birds". No music unless the note has music.
Rules: never write that something is missing. Do not add people. Spoken lines stay in their original language, inside double quotes. Never mention subtitles, captions, titles or words shown on screen.
Never write "wide view", "panorama", "skyline", "horizon", "foreground" or "upper part", even if the note does.
""" + PLANTS
PORTRAIT_PARTS = ("subject", "camera", "motion", "shot", "background", "speech", "sound")
PORTRAIT_SCHEMA = {"type": "object", "properties": {k: {"type": "string", "maxLength": 300} for k in PORTRAIT_PARTS}, "required": list(PORTRAIT_PARTS)}
# 「海辺に沿って走る」のような横向きの動きは、背景やカメラを変えても横倒しになった。どちらへ動くかが書かれていなければ、カメラのほうへ来る動きにする
_MOVES = re.compile(r"\b((?:runs?|walks?|jogs?|strolls?|rides?|drives?|trots?|races?|speeds?|moves?|dash(?:es)?|sprints?|gallops?|running|walking|riding|moving)(?: \w+ly)?) (along|across|past|on|through|down)\b", re.I)
_FAR = re.compile(r"\b(?:(?:extreme|very) )?(?:full|wide|long|establishing)(?:[- ](?:body|angle|view))?(?: shot)?\b", re.I)      # 引いた絵は横倒しになりやすいので、medium shot にする
_MISSING = re.compile(r"\b(nothing|none|there (is|are) no|no (tall|other|sound|sounds) ?)\b", re.I)      # 「音は無し」のような答えは入れない
# 背景に平らなもの(海・湖・空など)だけを答えたときは、場所に合う高いものに替える(平らな景色だと、横倒しになりやすい)
_FLAT = frozenset("sea ocean lake lakeside river water waves beach shore seashore shoreline sand sky clouds sunset field grass grassland meadow plain ground horizon desert rice paddy paddies farmland snowfield prairie stalks".split())
_FILLER = frozenset("a an the and of with wide vast calm blue open distant evening night clear bright orange green golden white tall high large big".split())


_DUNES = re.compile(r"\b(?:(?:tall|high|large|sandy?) )*dunes?\b(?:(?: and|,) (?:tall )?palm trees)?", re.I)
_SEASIDE = re.compile(r"\b(?:beach|seashore|seaside|shore|shoreline|sea|ocean|coast)\b", re.I)


def _tall(background: str, subject: str = "") -> str:
    if _SEASIDE.search(subject):
        background = _DUNES.sub("a tall cliff and palm trees", background, count=1)      # 砂丘と書くと、海が消えて砂漠になった
    head = re.split(r"\b(?:behind|under|below|beneath|in|at|rises?|stands?|spreads?|stretch(?:es)?|is|are)\b", background.lower())[0]
    words = set(re.findall(r"[a-z]+", head)) - _FILLER
    seen = set(re.findall(r"[a-z]+", background.lower()))
    if words - _FLAT or not seen & _FLAT or re.search(r"\b(?:tall|high|large|big)\b[a-z ]*\bwaves\b", background, re.I):      # 大波は、そのまま高いもの
        return background
    tall = ("tall rocks" if {"desert", "sand"} & seen else "a tall cliff" if {"sea", "ocean", "waves", "beach", "shore", "seashore", "shoreline"} & seen else "tall trees")
    light = re.search(r"\bunder .*", background)       # 海や空の言葉は残さない(残すと、高いものを足しても倒れた)
    return f"{tall} behind the subject" + (f" {light[0]}" if light else "")


REFS_RULE = ("- Pictures of the subject are given. Whoever the note calls the person (someone, she, さくらちゃん), write \"the referenced person\", in exactly these words, never \"a girl\" or \"a person\". "
             "Call anything else by its own name after \"the referenced\", such as \"the referenced car\" or \"the referenced cat\"; say \"the referenced object\" only if the note does not say what it is. "
             "Do not describe their face, clothes or colors.\n")


NO_ENGLISH = "英語の文にできませんでした。もう一度押してください"


async def to_english(chat: Chat, system: str, scene: str) -> str:
    out = (await chat(system, scene, 500, 0.2, {"repeat_penalty": 1.0}) or "").strip()
    if not out:
        raise PlanError(NO_ENGLISH)
    return out


async def to_prompt(chat: Chat, scene: str, shape: str = "square", refs: bool = False) -> str:
    """場面の文(日本語など)を、動画の生成に渡す英語の文にする。もともと英語なら、そのまま返す(縦長は、縦に高い絵の書き方に直すので、英語でも LLM に頼む)。"""
    scene = check_scene(scene)
    if scene.isascii() and shape != "portrait":
        return scene
    if shape == "portrait":
        js = _json(await chat(PORTRAIT_SYSTEM + (REFS_RULE if refs else ""), scene, 600, 0.2, sampling("prompt", PORTRAIT_SCHEMA))) or {}
        parts = {k: re.sub(r"\s+", " ", str(js.get(k) or "")).strip(" .,") for k in PORTRAIT_PARTS}
        parts = {k: "" if k != "subject" and _MISSING.search(v) else v for k, v in parts.items()}
        if '"' not in parts["speech"]:
            parts["speech"] = ""
        lines = re.findall(r"「([^「」]+)」", scene)
        if parts["speech"].count('"') == 2 * len(lines):       # セリフは元の言葉のまま(E4B は「ただいま」を Tadaima と書くことがある)
            spoken = iter(lines)
            parts["speech"] = re.sub(r'"[^"]*"', lambda m: f'"{next(spoken)}"', parts["speech"])
        if "camera" not in parts["camera"].lower():
            parts["camera"] = f"camera {parts['camera'] or 'holds static'}"
        if "the camera" not in parts["subject"].lower():
            parts["subject"] = _MOVES.sub(lambda m: f"{m[1]} toward the camera {'on' if m[2].lower() in ('along', 'across', 'past') else m[2]}", parts["subject"], count=1)
        parts["shot"] = _FAR.sub("medium shot", parts["shot"]) or "medium shot at eye level"
        parts["background"] = _tall(parts["background"], parts["subject"])
        out = ", ".join(v[:1].upper() + v[1:] if k == "subject" else v[:1].lower() + v[1:] for k, v in parts.items() if v) + "." if parts["subject"] else ""
        if not out:
            raise PlanError(NO_ENGLISH)
        return out
    return await to_english(chat, PROMPT_SYSTEM + (REFS_RULE if refs else ""), scene)
