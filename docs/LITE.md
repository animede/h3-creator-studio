# ライト版(設計)

> 2026-11-30 の設計。同日に実装(版 / sdcpp / acecpp / setup --lite / H3_PROFILE=lite。開発機で画像・音楽・動画の生成を確認)。
> 同日、Windows・RTX 4060 Laptop 8GB・CPU メモリ 16GB のクリーンインストールで通し: setup --lite(Kijai の変換・VAE の変換は Windows でも可、
> VAE 58 秒)→ 画像 1024² 42 秒、音楽 30 秒の曲 15 秒、動画 512² 5 秒 2 分 47 秒(初回、投影 TE のキャッシュ作り込み)。
> MV(歌わせる、5 シーン、768×448)も通し: 合計 24 分(1 シーン 4〜5 分)、口の動きは歌に合う。共有メモリへの退避が少し(1.6GB)あり、
> 8GB では VRAM の縁(設定で詰める余地: H3_FF_CHUNK を細かく / H3_ATTN_Q_CHUNK)。未: 別配布 zip の実機確認。決めたこと: リポジトリは分けない(同じコード、部品の足し引き)/ 初心者がオプションを打たなくて済むように
> setup が PC を見て既定を決める / ライト → フルは `setup` の追加実行だけ / 別配布は同じタグから zip を 2 つ作る。
> 実測の記録は minimax-h3 の `docs/w4a8-file-streaming-20261130.md`、`~/flux3-gguf-bench/RESULTS.md`、`~/acestep-bench/RESULTS.md`。

## 目的

フル版はモデルの重みが約 160GB、Python の環境を含めると約 190GB で、「試してみる」人のディスクと回線に合わない。
同じスタジオの中で、**小さな重みと小さなエンジン**に差し替えた組み合わせを用意し、ダウンロード約 55GB・VRAM 6GB 級・RAM 16GB で
MV とショート動画まで作れるようにする。フル版の機能(画質・音質・大きな GPU 向けの速さ)が欲しくなったら、部品を足すだけで上げられる。

## 組み合わせ(実測に基づく)

| 用途 | フル版 | ライト版 | ライト版の実測(RTX A4000 16GB) |
|---|---|---|---|
| 画像 | MiniMax-H3-Image(Python、重み 33GB + venv 5GB) | **stable-diffusion.cpp + FLUX 3 Klein**(GGUF Q4_K_M 3.7GB + Qwen3-VL-4B Q4 2.5GB + VAE 0.3GB、エンジン 0.2GB) | 1024²・16 step 20.5 秒、VRAM 6.8GB(`--max-vram 6`)。画質は今の INT8 版と同等(文字・手も崩れない)。参照画像も可 |
| 音楽 | ACE-Step-1.5-fast(Python、重み 8GB + venv 9GB) | **acestep.cpp**(turbo Q4 1.5GB + LM 0.6B Q8 0.7GB + TE Q8 0.8GB + VAE 0.3GB、エンジン 0.1GB) | 60 秒の曲 6.9 秒、VRAM 5.6GB。歌詞の聞き取りやすさは今の版と同等(18 曲ずつの CER) |
| 動画(通常・参照・リップシンク) | MiniMax-H3(int8 キャッシュ 32GB × 2、VAE キャッシュ 4.8GB、投影 TE 3GB) | **同じ MiniMax-H3** を枝刈り W4A8(12.55GB × 2)+ fp16 VAE 5.2GB + VAE のデコーダの int8 2.3GB(最初の起動でエンジンが作る)+ 投影 TE 3GB + LoRA 2.8GB で | 512²・5 秒: t2va 87 秒 / ref2va 137 秒、VRAM 5.1〜5.3GB。RAM 16GB 制限で匿名メモリ 7〜8GB、8GB 制限でも完走(4.9GB)。出力は従来と同一 |
| 読み上げ・同梱 LLM・MV の道具 | AivisSpeech、gemma-4-E4B、Demucs | 同じ | — |
| AI アップスケール | Real-ESRGAN / SeedVR2(12GB) | 入れない(`setup --only upscale` で足せる) | — |

ダウンロードの合計: **約 55GB**(動画の参照モードを省けば約 43GB、動画を省けば約 18GB)。どの重みも **同意・トークン無し**で取れる
(FLUX 3 は unsloth の GGUF、Qwen3-VL は公式、H3 は Kijai の W4A8 と unsloth の fp16 VAE、ACE-Step は Serveurperso の GGUF)。

ライト版で変わるもの: 画像と音楽は別のモデルなので、フル版で作り直しても同じ絵・同じ曲にはならない。動画は同じ H3 だが 4bit なので、
フル版の int8 とは細部が変わる(構図・動き・口の動きは同じ)。CUDA のライブラリ(約 0.6GB)は 2 つの C++ エンジンで共有する。

## 決めたこと

- **リポジトリは分けない。** スタジオ本体(画面・ジョブ・台帳・MV / ショート動画の流れ)は共通。ライト版は「入っている部品の組」でしかない。
- **オプションを打たなくて済む。** `setup` は VRAM・RAM・ディスクの空きを見て(今もやっている)、ライトかフルかを既定にして 1 問だけ聞く。
  目安: VRAM 16GB 未満、RAM 32GB 未満、空き 250GB 未満のどれかならライト。`--lite` / `--full` は上書き用。
- **目印ファイル。** リポジトリ直下の `LITE`(空ファイル)があれば、setup はライトを既定にし、管理役は「ライト版」として動く(名前の表示、
  エンジンの選択)。別配布の zip はこの目印入り。
- **ライト → フル** は `setup --full`(Windows は `setup.bat --full`、Linux は `./setup.sh --full`)か `setup --only h3image,ace`(+ 必要なら `--only upscale`)。
  どちらも、画像・音楽のエンジンが入ったあとに LITE の目印と setup が書いた `[edition]`・`H3_PROFILE` を外して、名前と既定のエンジンが戻る。
  フル版が入っている PC には、更新の setup はライト版を聞かない(版は今のまま。ライト版にするなら `--lite`)。
  ギャラリー・台帳・設定はそのまま。
- **外付け SSD(docs/STORAGE.md)とは同時に使わない。** ライト版は内蔵だけ(毎回読む重みは H3 の 12.5GB だけなので足りる)。

## 仕組み

### 1. 版(edition)

- `studio/edition.py`: `LITE` の有無と `studio.local.toml` の `[edition]` から `"lite"` / `"full"` を返す。
- `[edition]`(setup が書く): `image = "sdcpp" | "h3image"`、`music = "acecpp" | "ace"`。両方の部品が入っていれば切り替えられる。
  無ければ目印から決める(ライト: sdcpp / acecpp、フル: h3image / ace)。
- 名前: `<title>` と画面の見出しは `document.title` を `/api/status` の `edition` で差し替える(`YUZU Creator Studio Lite`)。
  FastAPI の `title`、「既に動いています」の文も同じ判定。

### 2. 部品(components.py / setup)

| 名前 | 中身 | 起動 | 確認 | 止め方 |
|---|---|---|---|---|
| `sdcpp` | stable-diffusion.cpp の `sd-server`(CUDA ビルド)+ GGUF | `sd-server --models <dir> --port 8643 --max-vram <利用枠>` 相当。モデルは recipe `flux3-klein` | `/health` | プロセス終了。使わないときの重みの解放は sd-server の idle 機能 |
| `acecpp` | acestep.cpp の `ace-server` + GGUF | `ace-server --models <dir> --port 8653`(VRAM 節約の既定。16GB 以上なら `--keep-loaded`) | `/health` | プロセス終了 |
| `h3` | 今のエンジン。venv に `comfy-kitchen==0.2.37` を足す | `H3_PROFILE=lite`(エンジン側に足す級。中身は下) | 今と同じ | 今と同じ |

`H3_PROFILE=lite` の中身(今日の試験の組): `H3_LOWVRAM=group H3_PRUNED=1 H3_PRUNED_QUANT=ck-w4a8 H3_TRANSFORMER_QUANT=ck-w4a8
H3_W4A8_GROUP_EXPERIMENT=1 H3_GROUP_STREAM=own H3_GROUP_STREAM_HOST=file H3_GROUP_STREAM_UNITS=block H3_LEAN_BLOCK=0 H3_FF_CHUNK=1024
H3_TE_PROJ=NicoLab28/ClipProj-MiniMax-H3 H3_TE_STREAM=1 H3_TE_DIET=1 H3_VIDEO_VAE_FP16=1 H3_VIDEO_VAE_DIR=<fp16 VAE> H3_TURBO_LORA=1
H3_TURBO_LORA_FILE_BASE=<fl2v 4step> H3_TURBO_LORA_FILE=<ref2v 4step>`。実験用の名前(`H3_W4A8_GROUP_EXPERIMENT`)は級に入れるときに正式名にする。

エンジンの実行ファイルの入手(`studio/lite_setup.py`):
- Windows: ビルド済みを取得して `bin/` に置く。stable-diffusion.cpp は上流のリリース `master-1158-b3319c0`(開発機で試した版)の
  CUDA 12 版 + CUDA 12 ランタイムの zip。acestep.cpp は GitHub にリリースが無く、作者の配布(serveurperso.com、2026-11-17 のビルド)から
  exe と dll を取り、要求される CUDA 13 の cuBLAS は NVIDIA の PyPI の wheel(`nvidia-cublas` 13.10、zip)から dll を取り出す。
  作者の配布には版の印が無いので取得日を `bin/source.txt` に残す(将来: このリポジトリの workflow で自前ビルドを添付する)。
  ドライバが CUDA 13 に満たない PC では acestep.cpp は `ggml-vulkan.dll` に落ちる(遅いが動く)。Windows の実機では未確認。
- Linux: `cmake` でソースからビルドする(git・cmake・CUDA Toolkit の nvcc が要る。`-DSD_CUDA=ON` / `-DGGML_CUDA=ON`、10 分前後)。

### 3. ジョブの変換役(handlers)

画面と MV・ショート動画の流れは、今の仕事の種類(`h3image.t2i` / `h3image.edit` / `ace.simple` / `ace.omakase`)をそのまま使う。
版によって、同じ種類の仕事を別の部品に送る変換役を足す。

| 仕事 | フル版 | ライト版の変換役 |
|---|---|---|
| 画像を作る(`t2i`、参照画像つき) | H3-Image の `/api/jobs` | `sdcpp.py`: sd-server の生成 API(txt2img / 参照画像は `-r` 相当)。大きさ・step(16)・seed・参照画像(最大 10)を対応させる。H3 の公式プロンプト形式は使わない(プロンプト強化は FLUX 向けのキャプション。下の「プロンプト強化」) |
| 画像を直す(`edit`) | H3-Image | 同じ sd-server(参照画像 + 指示文。FLUX 3 Klein の編集) |
| 曲を作る(`simple` / `omakase`) | ACE-Step の `/release_task` → `/query_result` | `acecpp.py`: `/lm`(`lm_mode`: generate = thinking / inspire = おまかせ / format = BPM の事前推定)→ `/synth` → `/job`。中止は `/job` の cancel。複数曲は `synth_batch_size`。モデル名は `.gguf` まで書く。結果の multipart から音声を取り出す |
| 動画(通常・参照・リップシンク) | H3 | **同じ**(エンジン内の級が違うだけ) |

#### プロンプト強化(画像タブ。`studio/fluxprompt.py`、2026-12-13)

FLUX 3 Klein は 200 語ほどの情景のキャプションで学習されていて、短い指示のままだと平凡な絵になる(モデルカードもアップサンプラーを求める)。
ライト版の画像タブの「プロンプト強化」は、エンジン(scheduler)に触れず、**同梱 LLM だけ**で書き直す(`enhance.py` が、画像の部品が `sdcpp` のときに分岐する)。

- システムプロンプトは Black Forest Labs が外部の視覚言語モデル向けに公開しているもの(`flux-3-image-klein` の `src/flux3/pup_prompts_external_vlm.json`、Apache-2.0、
  固定したコミット)の `t2i` / `i2i`。リポジトリには入れず、初回に 1 回取得して `<LLM の tools_dir>/flux3/` に写す(既定は `components/llm/flux3/`、git の管理外)。
  取得できなければ短い内蔵の指示で書き直し、応答の `note` で画面に知らせる(黙って変えない)。
- t2i は文のみ(画像タブの幅・高さが分かれば先頭に `TARGET CANVAS: 幅:高さ`)。参照画像があれば i2i で、`User request: …` の文のあとに画像を並べる
  (公式の大きさの枠に縮めた JPEG。1 枚 1MP、2 枚 724²、3 枚以上 512² ずつ。投影ファイルが要る)。
- 復号は公式に合わせる: 温度 0、top_p 0.95、top_k 20、presence_penalty は t2i 1.5 / i2i 0.0、最大 3584 トークン。8000 文字を超える答え(ハンドラの上限)は失敗にする。
- 長いシステムプロンプト(約 46KB。N_CTX 32768 に収まる)を読むので、CPU の LLM では初回に数分。

VRAM の取り合い(scheduler): 2 つの C++ エンジンは `uses_gpu=True` の部品として今の仕組みに乗せる(`vram_need_mib`: sdcpp 7000、acecpp 6000)。
sd-server は `--max-vram` に利用枠を渡せる。acestep.cpp は VRAM 節約の既定(使う部品だけ GPU に置く)で 5.6GB。

### 4. setup

`setup`(オプション無し)の流れ: PC を調べる → 「この PC にはライト版(約 55GB)をおすすめします [Y/n]」→ 目印を置く → 部品を入れる。
`--lite` / `--full` / `--no-ref`(動画の参照モードを省く。−12.5GB)/ `--only <部品>` は今までどおり。

ライト版で入れるもの(順に。すべて同意なし):

1. `sdcpp`: 実行ファイル → GGUF(unsloth/flux-3-image-klein-GGUF の Q4_K_M、Qwen/Qwen3-VL-4B-Instruct-GGUF の Q4_K_M、VAE は
   unsloth/flux-3-image-klein-FP8 の `vae/`。sha256 を記録)。**FLUX Kommunity License を表示して同意を聞く**(非商用。年商 500 万ドル未満の
   生成物の商用利用は可。配布元が unsloth でもライセンスは BFL のもの)。VRAM 12GB 以上なら Q8_0(+4.4GB)を選べる。
2. `acecpp`: 実行ファイル → GGUF(Serveurperso/ACE-Step-1.5-GGUF: `acestep-v15-turbo-Q4_K_M`、`acestep-5Hz-lm-0.6B-Q8_0`、
   `Qwen3-Embedding-0.6B-Q8_0`、`vae-BF16`。MIT)。VRAM 12GB 以上なら Q8 と LM 1.7B。
3. `h3`: エンジンのクローンと venv(comfy-kitchen 込み)→ 小物(config・tokenizer・音声 VAE・投影 TE の元・turbo LoRA 2 つ。
   `prepare_lowvram.py --skip-transformer --skip-vae` 相当)→ Kijai/MiniMax-H3-experimental の `minimax_h3_fl2va_pruned_w4a8_mixed`
   (12.54GB)と `minimax_h3_ref2va_pruned_w4a8_mixed`(11.77GB)を落として `scripts/convert_kijai_w4a8.py` で `models/prequant/` に変換
   (各 5〜8 秒、変換後に元を消す)→ unsloth/MiniMax-H3-GGUF の `vae/minimax_h3_video_vae_fp16.safetensors`(5.21GB)を
   `scripts/convert_comfy_vae_fp16.py` で `models/vae_fp16/` に変換(元を消す)。投影 TE の NF4 キャッシュは初回起動時にエンジンが作る(今と同じ)。
4. `llm`、`aivis`、`mvtools`: 今と同じ。`upscale` は入れない。

ディスクの空き: 約 64GB(参照モードなしなら約 51GB)。内訳は、入れ終わった後の大きさ(約 61GB / 約 48GB)と、最初の起動で動画のエンジンが作る
映像 VAE のデコーダの int8 の写し(約 2.3GB。2026-12-25 のエンジンから。空きが足りなければ作らずに、今までの fp16 で動く)。Kijai の本体は早い段階で 1 つずつ
「取得 → 変換 → 元を消す」ので、作業中の使用量の山(参照用の変換中、約 56GB)は入れ終わった後とほぼ同じで、一時領域は実質要らない
(画像・音楽の約 12GB がそのあとに来て、消した元ファイルの分と入れ替わる。画像・音楽を先にすると山が約 68GB になる)。

### 5. ライト → フル

- `setup --full` か `setup --only h3image,ace`: H3-Image と ACE-Step(Python)を足す(入っているエンジンと重みは使い、無いものだけ入れる)。
  終わりに、LITE の目印を消し、`[edition]` の `lite` を false にして `image = 'sdcpp'` / `music = 'acecpp'` の行を外し、
  `--full` は `[components.h3.env]` の `H3_PROFILE = 'lite'` も外す(利用者が自分で書いた別の値は残す)。`--only h3image,ace` は画像・音楽だけで、
  動画は `H3_PROFILE = 'lite'` のまま。`--no-models` の実行や、両方のエンジンが揃わなかった実行では、ライト版のまま。
  `--full` の実行の間は、読み込んだ設定をフル版として扱う(ファイルは終わりに変える)。ライト版の級のままだと、動画の重みが 4bit で足りていると見えて
  フル版の重み(int8)を確かめないため。
  `--full` は始める前に、足りないものと取得の量・ディスクに残る量・空きを見せて聞く(Enter は「いいえ」。`--yes` なら見せて進み、端末でなく `--yes` も無ければ始めない)。
  最初からライト版だった PC では大きなダウンロードになる(画像 約 123GB・音楽 約 15GB・動画の int8 約 152GB。`--no-ref` は動画 約 85GB。28GiB 以上の PC は動画の取得なし)。
  終わると管理役が設定を読み直し、名前が「YUZU Creator Studio」に戻る。ライト版の部品は残る(消すなら `setup --remove sdcpp,acecpp`。要検討)。
- 動画は上げる必要がない(小さな GPU では W4A8 のほうが速くて小さい)。動画もフル版の構成(int8)にしたいとき、もとがフル版だった PC を戻すときは
  `setup --full`(int8 が入っていればそのまま使い、無ければ取得する)。
- 画面の「エンジン」の欄に、版と「フル版に上げる(`setup --only h3image,ace`。取得 約 140GB、残るのは約 47GB。動画も戻すなら `setup --full`)」の案内を出す。

### 6. 別配布(zip)

`scripts/make_release.py`: `git archive` でタグの中身を書き出し、`yuzu-creator-studio-<版>.zip` と、`LITE` と `README-LITE.md` を足した
`yuzu-creator-studio-lite-<版>.zip` を作る。GitHub Actions でタグの push 時に両方をリリースに添付する(要: Linux 用の C++ エンジンの
ビルドも同じ workflow で作って添付)。zip から展開しても動く(スタジオ本体は git の checkout を要しない。エンジンの取得に git は要る)。

### 7. API・画面

- `/api/status`: `edition`("lite" / "full")、`components.sdcpp` / `components.acecpp`(今の部品と同じ形)。
- `/api/setup/...`(画面から部品を足す仕組みがあればそれに乗せる。無ければ案内の文だけ)。
- 画像タブ: 版で変わる項目(FLUX は step 固定 16、ガイダンス無し、H3 の公式プロンプト形式の説明は出さない)。
- 音楽タブ: モデルの一覧は acestep.cpp の `/props` から(GGUF の名前)。XL は無い。

## 残っていること(実装の前に決める・確かめる)

- エンジン側: `H3_PROFILE=lite` の級(minimax-h3 の `core/profile.py`)、comfy-kitchen を正式な依存に、`H3_LEAN_BLOCK=0` の影響
  (省メモリ版のブロック処理が枝刈り版に未対応。6GB の実機で大きな解像度を試す)。
- 実機: 8GB / 6GB の GPU(今日の試験は割り当て上限 5GB の模擬)、Windows(C++ エンジンのビルド済みの入手、H3 の file モードは実績あり)。
- sd-server / ace-server の API の細部(ジョブの待ち行列、中止、進み具合の取り方)と、使わないときの重みの解放。
- MV の絵の一貫性(同じ人物を場面ごとに描くときの参照画像の渡し方)。
- 音楽の BPM の事前推定(`lm_mode: format`)が今の `/format_input` と同じ使い方でよいか。

## 範囲外(今回はしない)

- 外付け SSD(倉庫・作業場)との併用
- AI アップスケール、ACE-Step の XL、LoRA の学習
- フル版からライト版への切り替え(部品を消す。必要なら `setup --remove`)
