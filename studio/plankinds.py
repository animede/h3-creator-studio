# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""動画以外の制作案: 画像・音楽・MV・ショート動画。一言から、そのタブの欄に入れる値を作る(動画 1 本の案と、共通の部品は plan.py)。

分担は動画と同じ。言葉と、希望に書いてある設定の読み取りは管理役の LLM、大きさと時間はアプリの計算。設定は、先に利用者の言葉を
抜き出させ(*_words)、その言葉が希望の文に無ければ捨てる。「歌なし」「韓国語」「ナレーション付き」のように言い方が決まっているものは、LLM に聞かず、
ここの正規表現で見つける(E4B は見落とすことがあった)。音楽のジャンルとムードだけは、書かれていなければ LLM が合うものを選ぶ(案として見せて、直せる)。
"""
import re
from typing import Mapping, Optional

from . import genres, mv, plan, songplan
from .plan import NO_SHAPE, SHAPES, Chat
from .styles import STYLES

KINDS = ("image", "music", "mv", "short")
ABOUT_MAX = 600                             # 曲の情報(テーマ・キャプション・ジャンル)を LLM に見せる長さ
SHORT_MIN_S, SHORT_MAX_S = 30, 3600         # ショート動画の長さ(short.py の LENGTH_MIN_S / LENGTH_MAX_S)

# 画像の大きさ。標準は画像タブの一覧と同じ。きれいは VRAM 14GB 以上(12GB 級までは 1024×1024 前後が無難。docs/USAGE.md)。
# これより大きいと(1152×2048 など)、アニメの絵が平らな塗りになる(docs/SPEC.md)
IMAGE_SIZES = {"portrait": {"fast": (576, 1024), "standard": (768, 1344), "high": (1024, 1792)},
               "landscape": {"fast": (1024, 576), "standard": (1344, 768), "high": (1792, 1024)},
               "square": {"fast": (768, 768), "standard": (1024, 1024), "high": (1344, 1344)}}
IMAGE_HIGH_MIB = 14000

# 音楽タブのチップ・欄と同じ値(web/music.js の GENRES・MOODS・VOCALS、index.html の mu-lang・mu-dur。tests/test_plankinds.py が照らし合わせる)
MOODS = ("bright and happy", "bittersweet and sad", "intense and powerful", "calm and gentle", "mysterious and fantastical", "romantic and tender",
         "playful and fun", "melancholic and dark", "epic and grand", "cool and stylish")
VOCALS = ("female vocal", "male vocal", "powerful vocal", "breathy whisper vocal", "falsetto vocal", "vocal harmonies")
LANGUAGES = ("Japanese", "English", "Chinese", "Korean", "Spanish", "French", "German", "Italian", "Portuguese", "Russian")
SONG_SECONDS = (30, 60, 90, 120, 180, 240)
CUSTOM_GENRES_MAX = 30                      # LLM に選ばせる自作のジャンルの数の上限

# 言い方が決まっている希望
_NO_VOCAL = re.compile(r"歌(?:は|が|の)?(?:なし|無し|ない|無い|抜き)|ボーカル(?:は|が)?(?:なし|無し)|インスト(?!ール)|歌(?:は|を)?入れな|BGM|伴奏|カラオケ(?:音源|版|トラック)|\binstrumental\b|\bno vocals?\b", re.I)
# 「英語の先生に贈る曲」の英語は、歌の言語ではない
_LANGUAGE = {"Japanese": r"日本語|\bJapanese\b", "English": r"英語|\bEnglish\b", "Chinese": r"中国語|\bChinese\b", "Korean": r"韓国語|\bKorean\b", "Spanish": r"スペイン語|\bSpanish\b",
             "French": r"フランス語|\bFrench\b", "German": r"ドイツ語|\bGerman\b", "Italian": r"イタリア語|\bItalian\b", "Portuguese": r"ポルトガル語|\bPortuguese\b", "Russian": r"ロシア語|\bRussian\b"}
_NO_SING = re.compile(r"歌わせな|歌わな|歌わず|口(?:は|を|が)?動かさ|口パク(?:は)?(?:なし|無し)|イメージ(?:MV|映像|ビデオ|動画)|\b(?:no|without) lip.?sync|\bnot singing\b", re.I)
_SING = re.compile(r"歌(?:う|っ|い|わせ)|熱唱|リップシンク|\bsing(?:s|ing)?\b|\blip.?sync", re.I)
_VOICE = re.compile(r"(?:ナレーション|語り|読み上げ|朗読)(?!合|手|(?:は|が)?(?:なし|無し|いらない|要らない|不要))|\bnarrat(?:ion|ed)\b|\bvoice.?over\b", re.I)
# チップに無いジャンルや、楽器・年代の指定。あれば、その言葉のまま「自由に書く」に入れる(チップの名前だけにすると、頼んだ音が消える)
_SOUND = re.compile(r"\d0 ?年代|(?:昭和|平成)(?:歌謡|レトロ|ポップ|風|っぽ)|三味線|琴(?!線)|尺八|和太鼓|太鼓|和楽器|ピアノ|ギター|アコギ|(?<!タ)ベース(?!ボール|キャンプ)|ドラム(?!缶)|ストリングス|弦楽|オーケストラ|サックス|トランペット|バイオリン|ヴァイオリン|チェロ|フルート|シンセ|オルゴール"
                    r"|ウクレレ|ハープ|アコーディオン|オルガン|アコースティック|アカペラ|8 ?bit|チップチューン|ローファイ|ボサノ[バヴ]|レゲエ|ファンク|フォーク|メタル|パンク|クラシック|テクノ(?!ロ)|(?:ハウス|トランス|ソウル)(?:ミュージック|系|調|風)|ディープハウス|ゴスペル|ブルース|カントリー"
                    r"|民謡|童謡|子守[唄歌]|行進曲|ワルツ|タンゴ|サンバ|ラテン|ディスコ|アンビエント|ケルト|\d0s\b|\blo-?fi\b|\b(?:piano|guitar|acoustic|orchestra\w*|strings|synth\w*|bossa nova|reggae|funk|folk|metal|punk|classical|techno|(?:house|soul|country) (?:music|song)|deep house|neo.?soul|trance|gospel|blues|disco|ambient|waltz)\b", re.I)
# 「ピアノを習う子の歌」の楽器は、歌の中の出来事で、曲の音の指定ではない
_NOT_SOUND = re.compile(r"[ァ-ヶー一-鿿]+(?:を(?:弾|ひ[いく]|習|練習|吹|叩|たた|始|買)|の(?:先生|発表会|教室|練習|レッスン)|教室|部の)|\b(?:play(?:s|ing)?|learn(?:s|ing)?) (?:the )?\w+", re.I)

HEAD = """あなたは{what}の相談相手です。利用者の短い希望から、{one}の案を JSON で作ります。
*_words には、利用者の文からそのまま抜き出した言葉だけを入れます。その言葉が無ければ "" にします。推測して埋めてはいけません。

"""
SHAPE_RULE = """- shape_words: 画面の向きか使い道を言った言葉(例: 縦長、スマホ用、YouTube、正方形)。無ければ ""。
- shape: shape_words が "" なら unspecified。スマホ・TikTok・ショート・リール・縦 = portrait。YouTube・テレビ・PC・横 = landscape。正方形・インスタの投稿・アイコン = square。
"""
STYLE_RULE = """- style_words: 画風を言った言葉(例: アニメ風、実写で、水彩画みたいな)。無ければ ""。物や場所の言葉は画風ではない。
- style: style_words が "" なら none。real=実写・リアル・写真、cinema=映画、drama=ドラマ、anime=アニメ、illust=イラスト、sketch=スケッチ・鉛筆、watercolor=水彩、oil=油絵、cg3d=3DCG。
"""
NOT_WORDS = """
{where}に映る物の言葉は、向きや画風ではない。「縦書きの看板」の縦、「四角い窓」の四角、「映画館」の映画、「油絵を描く人」の油絵は、*_words に入れない。
"""

IMAGE_SYSTEM = HEAD.format(what="画像づくり", one="1 枚の画像") + SHAPE_RULE + STYLE_RULE + """- title: 何の画像かを、{lang}で 20 文字くらいで。
- scene: 画像の内容を、{lang}で 2〜3 文。だれ・何が、どこで、どんな姿勢や表情か、構図(寄り・全身・見下ろしなど)、光、背景を具体的に書く。1 枚の止まった絵なので、カメラの動き・音・時間の流れは書かない。利用者が書いた物・人・文字は必ず入れ、変えない。絵の中に書く文字は、利用者が言ったときだけ「」で囲んで入れる。画面の向き・使い道・画風は書かない。
{extra}""" + NOT_WORDS.format(where="画像の中") + """
例: 希望「夜の港の船」→ {"shape_words":"","shape":"unspecified","style_words":"","style":"none","title":"夜の港にとまる船","scene":"…"}"""

MUSIC_SYSTEM = HEAD.format(what="曲づくり", one="1 曲") + """- theme: 曲のテーマ(何を歌うか)を、{lang}で 10〜30 文字の 1 文で、場面が目に浮かぶように具体的に。利用者が書いた出来事・人・場所・気持ちは必ず入れる。何を歌うかが書かれていなければ、曲調に合う場面を考えて書く("" にしない)。ジャンル・楽器・長さは書かない。
- genre: 次の中から、希望にいちばん合うものを 1 つ選ぶ: {genres}。
- mood: 曲の気分に合うものを 1 つ選ぶ。bright and happy=明るい、bittersweet and sad=切ない、intense and powerful=激しい、calm and gentle=穏やか、mysterious and fantastical=神秘的、romantic and tender=ロマンチック、playful and fun=楽しい、melancholic and dark=暗い、epic and grand=壮大、cool and stylish=クール。
- vocal_words: 歌声を言った言葉(例: 女性ボーカル、男の人の声、ささやくような声、力強い歌声)。無ければ ""。歌に出てくる人物は歌声ではない。
- vocal: vocal_words が "" なら none。female vocal=女性、male vocal=男性、powerful vocal=力強い、breathy whisper vocal=ささやき、falsetto vocal=裏声、vocal harmonies=ハーモニー・合唱。
- seconds_words: 曲の長さを言った言葉(例: 1分、90秒)。無ければ ""。
- seconds: その秒数(1分=60、1分半=90、2分=120)。seconds_words が "" なら 0。
{extra}
例: 希望「{example_wish}」→ {"theme":"{example_theme}","genre":"J-POP","mood":"bittersweet and sad","vocal_words":"","vocal":"none","seconds_words":"","seconds":0}"""
# 曲の見本。英語の希望に日本語の見本を見せると、E4B はテーマを日本語で書く(2026-12-28)
MUSIC_EXAMPLE = {True: ("卒業する友だちに贈る曲", "卒業式のあと、校門で友だちに手を振る"), False: ("a song for a friend who is graduating", "waving goodbye to a friend at the school gate")}

MV_SYSTEM = HEAD.format(what="ミュージックビデオ(MV)づくり", one="1 本の MV") + SHAPE_RULE + STYLE_RULE + """- title: どんな MV かを、{lang}で 20 文字くらいで。
- concept: MV の世界観を、{lang}で 3〜4 文。場所(2〜3 か所)、時間と光、色あい、出てくる物、始まりから終わりへの変わり方を具体的に書く。利用者が書いた物・場所・出来事は必ず入れ、変えない。主役は「主人公」と書き、顔・髪・服は書かない(画像を別に渡している)。画面の向き・使い道・画風・秒数は書かない。
{extra}""" + NOT_WORDS.format(where="MV の中") + """
例: 希望「夜の港で歌う MV」→ {"shape_words":"","shape":"unspecified","style_words":"","style":"none","title":"夜の港で歌う","concept":"…"}"""

SHORT_SYSTEM = HEAD.format(what="短い物語の動画づくり", one="何場面かでできた 1 本のショート動画") + SHAPE_RULE.replace("ショート・", "") + """- seconds_words: 長さを言った言葉(例: 1分、90秒)。無ければ ""。
- seconds: その秒数(1分=60、1分半=90、2分=120)。seconds_words が "" なら 0。
""" + STYLE_RULE + """- title: 何の動画かを、{lang}で 20 文字くらいで。
- story: 物語を、{lang}で 4〜6 文。始まり・途中・終わりがあり、場面ごとに、場所・だれが何をするか・光や天気が目に浮かぶように書く。利用者が書いた物・人・出来事・セリフは必ず入れ、変えない。画面の向き・使い道・画風・秒数・ナレーションのことは書かない。
{extra}""" + NOT_WORDS.format(where="動画の中") + """
例: 希望「灯台守のおじいさんの話」→ {"shape_words":"","shape":"unspecified","seconds_words":"","seconds":0,"style_words":"","style":"none","title":"灯台守のおじいさん","story":"…"}"""

ABOUT_LINE = "- 使う曲の情報: {about}\n  この曲の内容と気分に合わせる。\n"
TAKE_LINE = "- 今回の{field}は、{how}にする(希望に書いてあることと合わないときは、希望を優先する)。いちばん普通の場所や出来事は避ける。\n"
# 「別の案」の変え方。前の案は見せず、変える向きをこちらで順に決める(plan.TAKES と同じ理由)
TAKES = {
    "image": tuple(f"{camera}で、{light}" for camera, light in (("低い位置から見上げる構図", "夕方のやわらかい光"), ("顔や手元に寄った構図", "静かな雰囲気"),
                                                          ("広い景色の中に小さく置く構図", "朝のすんだ光"), ("真上から見下ろす構図", "強い光と影"), ("真横から見た構図", "夜の明かり"))),
    "music": ("朝の場面で、これから始まる気持ち", "夜の場面で、一人で思い返す気持ち", "旅の途中の場面", "だれかに話しかける言い方", "小さな物(手紙・切符・傘など)が中心の場面"),
    "mv": ("夕方から夜へ変わっていく流れ", "朝の光から始まる流れ", "ずっと同じ場所で、光と天気だけが変わる流れ", "旅をして場所が次々に変わる流れ", "現実と夢の中を行き来する流れ"),
    "short": ("静かで、最後に小さな驚きのある話", "明るくて、少し笑える話", "思い出をたどる話", "冒険の話", "雨や雪など、天気が大事な役をする話"),
}
SYSTEMS = {"image": IMAGE_SYSTEM, "music": MUSIC_SYSTEM, "mv": MV_SYSTEM, "short": SHORT_SYSTEM}
TEXT = {"image": "scene", "music": "theme", "mv": "concept", "short": "story"}      # 案の本文の欄
TEXT_MIN = 6                                # 短い希望だと、本文を空で返すことがある
TEXT_MAX = {"image": 400, "music": 80, "mv": 500, "short": 700}


def _words(n: int, least: int = 0) -> dict:
    return {"type": "string", "maxLength": n, **({"minLength": least} if least else {})}


_SHAPE = {"shape_words": _words(30), "shape": {"type": "string", "enum": [NO_SHAPE, *SHAPES]}}
_STYLE = {"style_words": _words(30), "style": {"type": "string", "enum": list(STYLES)}}
_SECONDS = {"seconds_words": _words(20), "seconds": {"type": "integer", "minimum": 0, "maximum": SHORT_MAX_S}}


def schema(kind: str, genre_names: list = ()) -> dict:
    enum = lambda values: {"type": "string", "enum": list(values)}
    fields = {
        "image": lambda: {**_SHAPE, **_STYLE, "title": _words(40), "scene": _words(TEXT_MAX["image"], TEXT_MIN)},
        "music": lambda: {"theme": _words(TEXT_MAX["music"], TEXT_MIN), "genre": enum(genre_names), "mood": enum(MOODS),
                          "vocal_words": _words(30), "vocal": enum(["none", *VOCALS]), **_SECONDS},
        "mv": lambda: {**_SHAPE, **_STYLE, "title": _words(40), "concept": _words(TEXT_MAX["mv"], TEXT_MIN)},
        "short": lambda: {**_SHAPE, **_SECONDS, **_STYLE, "title": _words(40), "story": _words(TEXT_MAX["short"], TEXT_MIN)},
    }[kind]()
    return {"type": "object", "properties": fields, "required": list(fields)}


def _song_seconds(asked: int) -> tuple:
    """(音楽タブの曲長の選択肢, 知らせ)。いちばん近いもの(同じ近さなら長いほう)。"""
    if asked <= 0:
        return None, ""
    best = min(SONG_SECONDS, key=lambda s: (abs(s - asked), -s))
    return best, "" if best == asked else f"曲の長さは、選べる中でいちばん近い {best} 秒にしました"


def _song_language(wish: str) -> Optional[str]:
    wish = re.sub(r"語の(?:先生|教師|授業|勉強|テスト|試験|宿題|教科書)", " ", wish)
    return next((name for name, rx in _LANGUAGE.items() if re.search(rx, wish, re.I)), None)


def _free_genre(wish: str) -> str:
    """チップでは言い表せない音の指定(「三味線を混ぜたシティポップ」)があれば、その言葉を含むひと区切り。無ければ ""。"""
    clauses = [c.strip() for c in re.split(r"[、。,.\n]", wish) if _SOUND.search(_NOT_SOUND.sub(" ", c))]
    return re.sub(r"\s+", " ", "、".join(clauses))[:genres.GENRE_MAX]


async def make(chat: Chat, kind: str, wish: str, *, take: int = 0, about: str = "", custom: Optional[Mapping] = None) -> dict:
    """そのタブの案。どれも title と text(本文)と note、ほかは kind ごと(希望に書かれていない項目は None = 画面の値のまま)。
    image: shape, style。music: genre, free(ジャンルを文で書くか), mood, vocal, language, instrumental, seconds。mv: shape, style, lipsync。short: shape, style, seconds, voice。
    about は使う曲の情報(MV・ショート動画)、custom は自作のジャンル {名前: 定義}。"""
    wish = plan.check_wish(wish)
    names = [*songplan.GENRES, *[n for n in (custom or {}) if n not in songplan.GENRES][:CUSTOM_GENRES_MAX]] if kind == "music" else []
    about = re.sub(r"\s+", " ", about or "").strip()[:ABOUT_MAX]
    extra = (ABOUT_LINE.format(about=about) if about and kind in ("mv", "short") else "") + (
        TAKE_LINE.format(field=TEXT[kind], how=TAKES[kind][(take - 1) % len(TAKES[kind])]) if take > 0 else "")
    system = SYSTEMS[kind].replace("{lang}", plan.language(wish)).replace("{extra}", extra).replace("{genres}", "、".join(names))
    if kind == "music":
        for name, value in zip(("{example_wish}", "{example_theme}"), MUSIC_EXAMPLE[plan.language(wish) == "日本語"]):
            system = system.replace(name, value)
    js = plan.parse(await chat(system, wish, 1000, 0.8 if take > 0 else 0.3, plan.sampling(kind, schema(kind, names))), TEXT[kind])
    text = str(js[TEXT[kind]]).strip()
    out = {"title": re.sub(r"\s+", " ", str(js.get("title") or (text if kind == "music" else ""))).strip()[:40], "text": text, "note": ""}
    if kind != "music":
        out.update(shape=plan.read_shape(js, wish), style=plan.read_style(js, wish))
    asked = plan.read_seconds(js, wish)
    if kind == "music":
        free = _free_genre(wish)
        seconds, note = _song_seconds(asked)
        instrumental = bool(_NO_VOCAL.search(wish))
        out.update(genre=free or (js.get("genre") if js.get("genre") in names else "J-POP"), free=bool(free), mood=js.get("mood") if js.get("mood") in MOODS else "",
                   vocal=js["vocal"] if js.get("vocal") in VOCALS and plan.said(wish, js.get("vocal_words")) and not instrumental else None,
                   language=_song_language(wish), instrumental=True if instrumental else None, seconds=seconds, note=note)
    elif kind == "mv":
        out["lipsync"] = False if _NO_SING.search(wish) else True if _SING.search(wish) else None
    elif kind == "short":
        out.update(seconds=min(SHORT_MAX_S, max(SHORT_MIN_S, asked)) if asked > 0 else None, voice=bool(_VOICE.search(wish)))
        if 0 < asked < SHORT_MIN_S:
            out["note"] = f"ショート動画の長さは {SHORT_MIN_S} 秒からです。もっと短いものは、動画タブで 15 秒まで作れます"
    return out


IMAGE_PROMPT_SYSTEM = """You turn a short note into one English prompt for an image model.
Output only the prompt: 2 to 4 plain sentences describing one still picture, no headings, no markdown.
- Keep every person, animal, object, place, pose, framing, light and color in the note. Do not add people or objects. No sounds and no camera movement.
- Words to be written in the picture stay in their original language, inside double quotes. If the note has none, do not mention text, signs or logos.
"""


# アニメの画風(平らな塗りの指示が付く)は、内容だけの短い文だと、影も背景も省いた絵になりやすい。光と背景の細かさを頼む一言を足す(2026-12-28、docs/SPEC.md)
ANIME_FINISH = {False: "Anime key visual with rich light and shadow, glowing rim light, vivid colors and a highly detailed background.",
                True: "Anime key visual with soft light and shadow and a highly detailed background."}      # True: 淡い色・白黒の希望
# 背景を描かない絵には足さない(アイコンでは、顔つきまで変わった)
_PLAIN = re.compile(r"(?:白い?|黒い?|無地の|単色の|透明な?|シンプルな|何もない)背景|背景(?:は|が|を)?(?:白|黒|無地|単色|透明|シンプル|なし|無し)|背景の(?:ない|無い)|アイコン|ロゴ|線画|塗り絵|スタンプ|ステッカー"
                    r"|\b(?:white|black|plain|solid|simple|blank|transparent|empty)(?: \w+)? background|\bbackground is (?:plain|white|black|blank)|\b(?:icon|logo|sticker|line art|coloring page)\b", re.I)
_PALE = re.compile(r"淡い|淡く|パステル|くすんだ|モノクロ|白黒|セピア|\b(?:pale|pastel|muted|monochrome|black.and.white|sepia)\b", re.I)


async def image_prompt(chat: Chat, scene: str, style: str = "") -> str:
    """画像の案の本文を、生成に渡す英語の文にする。もともと英語なら、訳さない。アニメの画風では、仕上がりの一言を足す。"""
    scene = plan.check_scene(scene)
    text = scene if scene.isascii() else await plan.to_english(chat, IMAGE_PROMPT_SYSTEM, scene)
    if style != "anime" or _PLAIN.search(scene) or _PLAIN.search(text):
        return text
    finish = ANIME_FINISH[bool(_PALE.search(scene) or _PALE.search(text))]
    return text if finish in text else f"{text.rstrip()} {finish}"


# ---- 大きさ ----

def image_sizes(shape: str, total_mib: Optional[float]) -> list:
    return [{"key": k, "width": w, "height": h} for k, (w, h) in IMAGE_SIZES[shape].items() if k != "high" or not total_mib or total_mib >= IMAGE_HIGH_MIB]


def project_sizes(aspect: str, max_s: float, budget: Optional[float]) -> list:
    """MV・ショート動画の画質の候補 [{key(low / fast / standard / high), width, height}]。標準ときれいは、いちばん長い場面でも GPU の「画素 × 秒」の上限に入るときだけ
    (low と fast は 6GB の実機でも作れているので、いつも出す)。"""
    return [{"key": k, "width": w, "height": h} for k, (w, h) in mv.SIZES[aspect].items() if k in ("low", "fast") or not budget or w * h * max_s <= budget]
