# 外付け SSD に重みを置く(設計)

> 2026-11-29 の設計。実装は v1.5.0 の予定。決めたこと: 外付けが外れたときの「ローカルに入れ直す」は確認してから / 作業場の上限は小さめ(自動)/ この文書を設計書として残す。

## 目的

内蔵 SSD の小さな PC(ノート PC など)で、モデルの重み(合計 100〜200GB)を外付け SSD に置けるようにする。
ただし、生成のたびに重みをディスクから読む構成(低 VRAM・低 RAM の MiniMax-H3 / H3-Image)は、外付け(USB 10Gbps で実効 約 0.9GB/s)から直接読むと
デノイズがディスク待ちになる。そこで外付けを **倉庫**、内蔵 SSD の一部を **作業場** にする 2 段の置き方にする。

- ダウンロードとキャッシュ作りは、すべて倉庫(外付け)に行う。
- エンジンが必要になったとき(タブの切り替え・生成の前)に、毎回読む重みだけを作業場(内蔵)へ写して、そこから流す。起動時に 1 回読むだけの重みは、外付けから直接読む。
- 作業場の写しは残しておき、上限を超えたら長く使っていないものから消す(何度切り替えても、写すのは最初の 1 回)。

## 実測(この設計の前提。2026-11-29、開発機)

| | 読み込み | 書き込み |
|---|---|---|
| 外付け(JMicron JMS583、USB 3.2 Gen2 10Gbps の NVMe ケース)に新しく書いたデータ | 886〜943 MB/s | 541 MB/s |
| 同じ外付けの、2024 年から置いたままの古いデータ | 96〜140 MB/s | — |
| 内蔵 NVMe(PCIe 4.0) | 5.8 GB/s | — |

古いデータの読み出しが遅くなるのは、電源を入れずに長く置いた SSD で誤り訂正のやり直しが増えるため。書き直すと戻る。

## エンジンごとの重みと読み方

| エンジン | 重み | 置き場所を変える環境変数・設定 | 生成のたびに読む(作業場に写す)条件 |
|---|---|---|---|
| MiniMax-H3 | `H3_TRANSFORMER_PREQUANT_DIR` の中: `transformer_int8`(本体 32GB)、`transformer_ref_int8`(参照モード用 32GB)、`vae_decoder_fp16`(4.6GB)、`vae_decoder_int8`(2.3GB。VRAM およそ 20GB までの PC で、最初の起動のときにエンジンが作る。2026-12-25 から)、大きな GPU 向けの版 / `H3_TE_PREQUANT_DIR` の中: `te_proj_<モデル>_bnb-4bit`(投影 TE 2.9GB。初回起動時にエンジンが作る)、`te_bnb-4bit_prune1`(32B の TE、大きな GPU 向け)/ `HF_HUB_CACHE`(Qwen3-VL-4B、VAE、LoRA など) | 低 VRAM の段(group。VRAM 32GB 級以下)で、ホスト RAM 48GB 未満か Windows(エンジンが `H3_GROUP_STREAM_HOST=file` を選ぶ)。本体か参照モード用のどちらか(仕事による)・VAE デコーダ(int8 の写しがあって使う設定ならそれ、無ければ fp16)・投影 TE |
| MiniMax-H3-Image | `H3IMG_CACHE_DIR`(本体のキャッシュ。ステップ数ごと 11〜19GB)、`H3IMG_TE_DIR`(TE 17GB。H3 と共有することがある)、`H3IMG_LORA_PATH`、`HF_HUB_CACHE` | TE / 本体をストリーミングする段で、ホスト RAM 48GB 未満(エンジンが `file` / `mmap` を選ぶ)。使うステップ数のキャッシュと TE |
| ACE-Step | `ACESTEP_CHECKPOINTS_DIR`(15〜61GB)、`HF_HUB_CACHE` | なし(起動時に 1 回) |
| 同梱 LLM | `[llm] tools_dir`(約 5GB) | なし |
| 拡大の道具・MV の道具・AivisSpeech・各 venv | — | 対象外(小さいか、Python の環境と結びついていて動かすと壊れやすい。内蔵のまま) |

## 設定

`studio.local.toml`(setup が書く):

```toml
[storage]
external_dir = "/media/user/ssd/yuzu-models"   # 倉庫。空なら外付けを使わない(今までどおり)
hot_dir = ""                                    # 作業場。空なら <components_dir>/.hot(既定では <リポジトリ>/components/.hot)
hot_limit_gb = "auto"                           # 作業場の上限。auto = この PC で一度に要るいちばん大きな組み合わせ + 1 割(最低 20GB)
stage = "auto"                                  # auto = 毎回読む構成のときだけ写す / always / never

[storage.placement]                             # エンジンごとの置き場所(setup が入れたときに書く)。無いエンジンは内蔵(今までどおり)
h3 = "external"
h3image = "external"
ace = "external"
llm = "external"
```

倉庫の中の並び:

```
<external_dir>/
  .yuzu-storage          目印(id と作成日時の JSON)。つながっているかの判定に使う
  hf-hub/                HF_HUB_CACHE
  h3/prequant/           H3_TRANSFORMER_PREQUANT_DIR と H3_TE_PREQUANT_DIR(同じ場所)
  h3image/cache/  h3image/te/  h3image/lora/
  ace/checkpoints/       ACESTEP_CHECKPOINTS_DIR
  llm/                   [llm] tools_dir
```

`hot_limit_gb = "auto"` の目安: H3 の本体(または参照モード用)32GB + VAE デコーダ 4.6GB + 投影 TE 2.9GB ≈ 40GB → 上限 約 44GB。
通常の動画と MV(参照モード)を行き来すると、そのたびに 32GB を写し直す(約 35 秒)。行き来が多いなら `hot_limit_gb = 80` にすると両方を残せる。

## 仕組み

### 1. setup のオプション

- `setup --storage <フォルダ>`: 倉庫を決める。確かめること: 書き込めるか / フォーマット(exFAT は警告。NTFS か ext4 をすすめる)/ 空き(入れるエンジンの合計と比べる)/
  速さ(1GB を書いて読む。読み込みが 300MB/s 未満なら警告)。目印を置き、`[storage]` を書く。この実行で入れるエンジンは `placement = "external"` になり、
  ダウンロード・キャッシュ作りの環境変数(上の表)を倉庫に向けて走らせる。
  `--only` を書かないときは、すでに内蔵に重みのあるエンジンは内蔵のまま(倉庫に移すには `--only <エンジン> --storage <フォルダ>` で入れ直す)。
  `--only` には `llm`(同梱 LLM)も書ける。
- `setup --storage local`: 以後は内蔵に入れる。`--only <エンジン>` と組み合わせて、そのエンジンだけ内蔵に入れ直す(画面の「ローカルに入れ直す」が使う)。
  placement を内蔵に書き換えるのは、最後まで成功したときだけ(途中で失敗したら倉庫のまま)。
- `setup --refresh-storage`: 倉庫の重みを書き直して、古いデータの読み出しの遅さを戻す(ファイルごとに一時的な名前へ写して置き換える)。
- すでに内蔵に入っている重みは動かさない(`--storage` のあとに入れるもの・入れ直すものから倉庫に行く)。

### 2. エンジンの環境変数

管理役がエンジンを起動するとき(`components.py`)、`placement = "external"` のエンジンには上の表の環境変数を足す。
毎回読む重みの場所は **作業場の中の写し場(農場)** を指す。農場は倉庫と同じ並びのフォルダで、写したものは実体、まだ写していないものは倉庫への近道
(Linux はシンボリックリンク、Windows はジャンクション。管理者権限は要らない)。こうするとエンジン側は何も変えずに済む。

```
<hot_dir>/h3/prequant/
  transformer_int8/          実体(写した)
  transformer_ref_int8   ->  <external>/h3/prequant/transformer_ref_int8(近道)
  vae_decoder_int8/          実体(無い PC では vae_decoder_fp16/)
  te_proj_..._bnb-4bit/      実体
  te_bnb-4bit_prune1     ->  近道
```

エンジンが農場に新しく作ったフォルダ(初回起動時の投影 TE のキャッシュ、デコーダの int8 の写しなど)は、次に写すとき(エンジンが止まっているとき)に倉庫へ写して取り込む(倉庫にも残る)。

### 3. 作業場への写し

- いつ: エンジンを載せる準備(scheduler の ensure / bring_up)の中。H3 は仕事の種類で本体か参照モード用かを決める(MV・ショート動画のシーン・動画タブの参照モードは参照モード用)。
  H3-Image は使うステップ数のキャッシュ。
- どう: 一時的な名前(`.<名前>.part`)に写してから置き換える(作りかけを残さない)。最初の 512MB で速さを測り、残り時間を出す。進み具合は Operation の段に
  「外付けから内蔵へ写しています 12/32GB(残り 約 25 秒)」と出る(エンジンの欄と仕事の文)。300MB/s 未満なら「外付けの読み出しが遅くなっています。
  `setup --refresh-storage` で戻ります」と添える。
- 上限: 写す前に、上限を超える分を長く使っていないものから消す(いま載っているエンジン・仕事中のエンジンが使っているものは消さない。Windows で開いているファイルを
  消せないときは、その写しを残して、新しく要るものは写さずに倉庫から直接流す)。内蔵の空きが足りないときも同じく直接流す(遅いと知らせて続ける)。
- 記録: `<hot_dir>/.hot.json` に {名前: 大きさ, 最後に使った時刻, 倉庫の更新時刻}。倉庫の中身が新しくなっていれば写し直す。

### 4. 外付けが外れたとき

- 確かめる時: 管理役の起動時、エンジンを載せる前、`/api/storage/check`。目印のファイルが読めなければ「外れている」。
- いま載っている(ready の)エンジンは、止めるまでそのまま使う。作業場に写した組(写さない構成なら、起動してから読んだ組)で足りる仕事は続け、
  足りない仕事は断る(H3 は参照モード用の本体を最初の参照モードの仕事で読む。H3-Image はステップ数ごとのキャッシュを読む)。
- 止まっているエンジンは、作業場に写しがあっても載せない(起動・GPU に戻す reload も断る)。エンジンは起動のたびに `HF_HUB_CACHE`(倉庫の hf-hub:
  VAE・設定のファイル)を読むので、写しだけで起動させると途中で分かりにくく落ちるため(実装の後で決めた。最初の案は「写しがあれば起動する」だった)。エンジンの欄と仕事のエラーに「外付けの SSD(<external_dir>)がつながっていません」と出し、
  - **もう一度確かめる**(つなぎ直したあと)
  - **ローカルに入れ直す**: 確認(「<エンジン> の重み 約 ○○GB を内蔵に取り直します。よろしいですか?」)のあと、`setup --only <エンジン> --storage local --yes` を
    裏で走らせる(MV の道具の導入と同じ仕組み。`--yes` は setup の「いま作りますか?」などに既定で答える。画面で確認を済ませているので)。
    終わると、そのエンジンの `placement` は内蔵になる(管理役が studio.local.toml を読み直す)。
- 自動では取り直さない(一時的に抜いただけで数十〜百 GB の取り直しが始まらないように)。

### 5. API(画面が使う)

- `GET /api/storage` → `{"mode": "local"|"external", "external_dir", "connected": bool, "hot_dir", "hot_limit_gb", "hot_used_gb",
  "staged": [{"component", "name", "size_gb", "last_used"}], "missing": [{"component", "label", "size_gb"}], "relocalizing": <component>|null,
  "progress_text", "error"}`
- `POST /api/storage/check` → 同じ形(目印を読み直す)
- `POST /api/storage/relocalize` `{"component": "h3", "confirm": true}` → 202(同じ形)。`confirm` が無い・名前が不明・もう内蔵なら 400、
  入れ直している最中・そのエンジンが動いているなら 409
- `/api/status` の `components.<名前>.storage` = `{"state": "ok"|"missing"|"staging", "message"}`(エンジンの欄に出す。内蔵のエンジンは null。
  外れていても載っているエンジンは ok で、`missing[]` にも入れない)。
  同梱 LLM は `llm.storage`(同じ形)。`missing[]` の同梱 LLM の名前は `llm`
- 写している間の進み具合は Operation の段(同じ文の段は置き換える)。`hot_limit_gb` は auto を計算した後の数

## 範囲外(今回はしない)

- すでに内蔵にある重みを倉庫へ移すこと(必要なら、エンジンを入れ直す)
- venv や拡大の道具を外付けに置くこと
- 複数の倉庫、ネットワークドライブ
