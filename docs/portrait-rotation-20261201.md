# 縦長の生成で絵が 90° 回る件の調査(2026-12-01)

**症状**: 縦長(9:16)の MV・ショート動画で、街並み・港のような広い場面のシーンが、縦のキャンバスに横長の絵を 90° 回して詰め込んだ形で出る。

**実験**(RTX PRO 6000、t2va / ref2va、448×768、5 秒、seed 7 と 8、各 1 コマを目視):

| 条件 | 結果 |
|---|---|
| 「Wide establishing shot of a rainy neon city street…」だけ(前置きなし) | 直立 |
| 同じ文に「… never rotated or turned sideways」を足す | **回転**(否定しても回る。H3 に negative prompt は無い) |
| 従来の前置き「Vertical frame composition: the main subject … is centered horizontally, with the background arranged above and behind it.」 | **回転**(t2va・ref2va の両方、横長の参照を切り抜いても回る) |
| 「… centered horizontally.」だけ | **回転** |
| 「… arranged above and behind …」だけ | **回転** |
| MV の歌うシーンの前置き(head and shoulders in the upper-middle … above and behind) | **回転** |
| 「Portrait 9:16 frame for mobile viewing.」 | 直立 |
| 「Tall vertical frame: the woman stands in the middle of the picture, the street rising behind her.」 | 直立 |
| 横長の参照画像(1344×768 の港)を前置きなしで ref2va | 直立(参照の向きは原因でない) |
| panoramic / pans across / skyline / horizon の語を前置きなしで | 直立(語は原因でない) |

**結論**: 原因は studio が [Shot 1] の頭に置いていた縦長の構図文の **位置関係の語**(centered horizontally、arranged above and behind)。
前置きを「Portrait 9:16 frame for mobile viewing: <Subject 1> is in the middle of the picture, … the scene rising behind …」に替えると、
広い場面でも直立し、歌うシーン(寄り)でも中央に収まる(前置きを無くすと被写体が端に寄る)。参照画像の切り抜きや語の書き換えは要らない。

**人のいない景色だけのシーン**(追試。港・街路、t2va と ref2va、seed 7 と 8):

| 条件 | 結果 |
|---|---|
| 「Wide view of a small fishing village harbor …」+ 新しい前置き(the main subject is in the middle …) | t2va 回転、ref2va 回転 / 直立(seed で割れる) |
| 同じ文、前置きなし | t2va 回転、ref2va 直立 |
| 公式の勧めどおり縦の構図で書く(「Looking down a narrow pier toward the sea: planks and boats in the foreground, houses stacked up the hillside, sky filling the upper half」)、前置きなし | t2va 直立 ×2、ref2va 直立 ×2 |
| 同じ縦の文 + 新しい前置き | t2va 直立 ×2、**ref2va 回転 ×2** |
| 街路(人なし)+ 新しい前置き | 直立 ×2 |

景色だけのシーンには、どんな構図の前置きも付けないのがよい(景色の参照を使う ref2va で回る)。縦の構図は演出の文で書く。
人物の参照を使う ref2va(縦長の人物画像、広い街路の場面)は、新しい前置き(歌う / 歌わない)でも前置きなしでも直立 ×5。

**公式の文書**(github.com/MiniMax-AI/MiniMax-H3 の README と skills/h3-prompt-writing、HF のモデルカード、Runware の手引き):
回転や縦横の偏りの記述は無い。9:16 を含む画角に対応とあるのみ。構図の指示は「format を先に決めて、縦なら縦の場面として書く
('walks through the atrium' は縦枠と横枠で読み方が変わる)」(Runware)。これが今回の「景色は演出の文で縦に書く」の根拠。

**変更**:
- studio/mvscript.py `FRAME_SHOT_PREFIX["portrait"]`(歌う)→「Portrait 9:16 frame for mobile viewing: <Subject 1> is in the middle of the picture, facing the camera, the scene rising behind the subject.」
- 同 `FRAME_SHOT_PREFIX_NON_SINGING["portrait"]` →「… in the middle of the picture, the scene rising behind and around the subject.」
- studio/shortscript.py `FRAME_SHOT_PREFIX_NO_PERSON["portrait"]` → 空(前置きなし)
- studio/mvscript.py `FRAME_LLM_GUIDANCE["portrait"]` に、景色を縦の構図で書く規則(手前 → 立ち上がるもの → 上部の空、通りや桟橋の奥行き、wide view / panorama / skyline は書かない)

**追記(2026-12-27)**: 動画タブの制作案でも同じことが起きた。海辺の縦長で「The sand fills the bottom of the picture. … The sky fills the upper part …」のように**位置の文を並べると横倒しが増え**、
抜くと直った(位置関係の語が原因、という上の結論と同じ)。「だれが何をする、camera holds static、動き、medium shot at eye level、背景、音」の順の 1 文にすると、同じ seed で倒れなかった。本数は [SPEC.md](SPEC.md) の「動画の制作案」。
その文を続けて **プロンプト強化** で詳しくしても、416×704・10 秒の 8 本(海辺 6・砂漠のバイク 1・玄関 1)は 1 本も倒れなかった(実測、PRO 5000)。

**追記(2026-12-28)**: ショート動画の、人のいない縦長でも測った。港や湖のような水辺は、縦の構図で書いた文(手前 → 立ち上がるもの → 空)でも 12 シーン中 11 が横倒しになり、シードを変えても、位置の文を抜いても、ほとんど直らなかった。
1 つの物(杭、帆柱、葦など)に近づいて写す文にすると、同じ 12 シーンは 1 つも倒れなかった(1 本は背景だけ横倒し)。ただし別のシードでは、後ろに何も書かない文の 13 本中 11 本がまた倒れた。空いた所に海と水平線が描かれるためで、主役のすぐ後ろを石の壁や木立でふさぐと、12 本とも倒れなかった。お祭り・雪の町・カフェの 12 シーンは、広い絵のままで倒れなかった。本数と作りは [SPEC.md](SPEC.md) の「近づいて写す文への書き直し」。
