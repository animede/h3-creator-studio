# YUZU Creator Studio — User guide

[日本語](USAGE.md) | **English**

A guide for people who have finished installing and want to start making images, videos, songs, and music videos. Installation and update steps are in the [README](../README.en.md).

- [Getting started](#getting-started)
- [The screen](#the-screen)
- [Image tab](#image-tab)
- [Video tab](#video-tab)
- [Music tab](#music-tab)
- [Music Video tab](#music-video-tab)
- [Short Video tab](#short-video-tab)
- [Edit tab](#edit-tab)
- [Samples and presets](#samples-and-presets)
- [Engines and memory](#engines-and-memory)
- [Keeping model weights on an external SSD](#keeping-model-weights-on-an-external-ssd)
- [Troubleshooting](#troubleshooting)
- [Appendix: files and API](#appendix-files-and-api)

## Getting started

YUZU Creator Studio is a production studio in a single browser page: images, videos (with audio), music, text-to-speech, music videos, story videos, and editing. Everything runs on your PC; nothing is sent outside. There are no nodes to wire up. Pick a tab, drop in your material, and press a button.

Start it with `run.bat` (`./run.sh` on Linux), then open **http://127.0.0.1:8700** in your browser. To stop it, press `Ctrl+C` in the window where you started it.

### The six tabs

| Tab | What it does |
|---|---|
| Image | Makes images from text (T2I). Redraws based on reference images (edit) |
| Video | Makes videos with audio from text, first and last frames, or references (images, videos, audio). Can also make still images and text-to-speech voices |
| Music | Makes songs with vocals or instrumentals from a genre, a theme, or one line. The AI writes the lyrics |
| Music Video | From one character image and one song, makes a lip-synced music video or an image MV without singing |
| Short Video | Makes a short video with a story from story text, a song, narration, and reference images |
| Edit | Joins, cuts, inserts, recolors, and swaps the music of your videos, images, and songs (no GPU needed) |

### Engines

Generation is done by four "engines" running in the background, plus the bundled LLM held by the supervisor.

| Engine | Role |
|---|---|
| MiniMax-H3 (video / stills) | Video with audio, and still images. Also makes the scenes for music videos and short videos |
| MiniMax-H3-Image (image) | Images in the Image tab |
| ACE-Step (music) | Songs in the Music tab |
| AivisSpeech (speech synthesis) | Text-to-speech (runs on the CPU) |
| Bundled LLM (Gemma 4) | Prompt enhancement, lyric writing, music video direction, describing a character from an image, describing a song by listening to it |

Engines start automatically when needed and are swapped onto the GPU automatically. You don't need to start them yourself.

### H3 setup, look and finish (28GiB+ VRAM, full edition)

Under the MiniMax-H3 row of the Engines panel you can choose the **H3 setup** (Standard setup / High quality (48GB) / Best quality (fast) / Best quality) and the **Look** (Crisp / Soft). The standard setup keeps a 4-bit model resident so it runs fast and works on 32GB cards (it needs the 4-bit weights; without them H3 starts in Best quality and a warning is shown). Best quality is the setup used until now. **High quality (48GB)** swaps the music-video model for a pruned 8-bit one (44GiB of VRAM or more in total; add the 8-bit weights with `.\setup.bat --only h3 --h3-high48` (`./setup.sh --only h3 --h3-high48` on Linux), which downloads about 38GB, converts, and leaves about 20GB; the standard setup's 4-bit weights are needed first). Faces come closer to the reference in music videos, short videos and videos from references (similarity to the reference 0.534 Soft / 0.507 Crisp, against 0.46 Crisp for the standard setup); text-to-video is the same as the standard setup. **Best quality (fast)** keeps the same weights as Best quality resident on the GPU and compiles (70GB (decimal) of total VRAM or more, i.e. 80GB / 96GB cards; it needs the Best quality int8 weights and the pruned text-encoder cache). One music-video scene takes about 45% less time (83.0 s to 45.7 s on a 96GB PC with a 300W power limit). The picture is not frame-for-frame identical to Best quality (details differ slightly; face similarity is the same, 0.549 vs 0.551), and text-to-video does not get much faster. Setups that cannot be chosen are greyed out, with the reason in the tooltip. **Both are unconfirmed on Windows, and on real 80GB and 48GB cards** (they were checked on a 96GB PC with a limit applied). With these two the Finish box is not shown and the reference image short edge is always 2048. The **Look** is the kind of turbo LoRA used in reference mode (ref2v): Crisp = 8step, Soft = 4step. It applies to the standard setup, and to Best quality when the engine's tier uses the turbo LoRA by default (the 32gb / 16gb / 8gb tiers: total VRAM under 40GB (decimal) in exclusive mode, or an H3 allowance under 48GiB in shared mode). **In exclusive mode with 40GB or more of total VRAM (the 48gb / 80gb / 96gb tiers), Best quality runs without the turbo LoRA at 30 steps, so the Look has no effect** (the screen says so; see `look_applies` in `GET /api/h3/settings`). Text-to-video (fl2v) is always 4step (no 8step fl2v LoRA is published). Changing either saves it and stops only H3 (it restarts with the new setting on the next generation); it is refused while H3 is generating. Values written in `[components.h3.env]` of `studio.local.toml` (`H3_PROFILE`, `H3_TURBO_LORA_FILE`, `H3_LEAN_BLOCK`) win, and the row says so. With the standard setup, the Music Video, Short Video and Video (reference mode) tabs offer a **Finish**: Standard, or Fast (for previews; the face drifts a little from the reference). On a 32GB-class setup (H3 can use 28GiB or more but under 40GiB) a video is limited to 15.5 million pixel-seconds (1344x768 for 15 s); a larger one is refused with "switch to Best quality in the settings". The old "Quality" box of the Music Video and Short Video tabs is now called **Resolution**. A project records the setup, look and finish it was made with; if the settings differ when you rebuild or resume it, a warning is shown (settings are never switched automatically). **Best quality cannot be chosen per project** (the setup swaps the model itself and H3 has to reload, so there is one setting for the whole studio). The Video, Music Video and Short Video tabs show a line "Video H3: Standard setup / Crisp (change … in the MiniMax-H3 row of the Engines panel)" with the current setup and where to change it. Finish only changes how large the reference image is read (Standard = short edge 2048 / Fast = 1024), so it is hidden for text-to-video (T2VA) without a reference and under Best quality.

**Three levels of speed and accuracy**: the v2 setup is **Best quality**, the standard setup makes it faster, and the finish **Fast** is faster still and meant for previews. The faster it is, the more the face drifts from the reference image.

| Level | How to choose it | Accuracy | One music-video scene | Text to video |
|---|---|---|---|---|
| **Best quality** (the v2 setup, int8) | "Best quality" in the engine panel | Highest | about 60 s | about 46 s |
| **Standard setup** × finish "Standard" (default in 3.0.0) | "Standard setup" in the engine panel | Slightly lower | about 33 s (about 1.8× faster) | about 30 s (about 1.5× faster) |
| **Standard setup** × finish "Fast (for previews)" | Also choose Fast as the finish on the page where you make it | For checking | about 19 s (about 3.2× faster) | about 30 s (no reference image, so the same as Standard) |

- Measured on an RTX PRO 6000 (96GB, 600W power limit) in the studio's shared mode (H3 allowance about 50GB; Best quality then runs the 32gb tier with the turbo LoRA at 4 steps). The music-video scene is 768×448 and 6.6 s, text to video 1024×576 and 7.3 s; both are the time for one clip when making them back to back.
- A large clip (reference, 1344×768, 15 s) takes about 217 s with the standard setup and about 287 s with Best quality.
- In exclusive mode on GPUs with 40GB or more, Best quality runs without the turbo LoRA at many more steps, so it is much slower than the table (not measured). Not measured on a real 32GB GPU (RTX 5090) either; its VRAM limit was simulated.

**Installing the H3 setup with setup** (full edition, 28GiB+ VRAM): a new install gets **only the two 4-bit weights** of the standard setup (Kijai's W4A8, about 24GB to download and convert, about 25GB on disk) plus the Crisp / Soft turbo LoRAs. The bf16 transformer weights are not downloaded, so video needs about 35GB (the two 4-bit weights 25GB, turbo LoRAs 4.1GB, the fp16 video VAE 4.85GB and the audio VAE and other small files 0.6GB; the official fp32 VAE is not downloaded; about 104GB left on disk for the whole studio, and setup asks for 110GB free; about 172GB is downloaded, with the originals deleted while converting; the 32B text encoder is shared with the image engine as one copy). Best quality (the two int8 caches; +about 87GB on disk (the two int8 weights 64, the projection text encoder 9, the fp32 VAE and its copy 14), +about 150GB to download; video then takes about 122GB, the whole studio about 191GB with 195GB free required, and about 325GB is downloaded; the bf16 originals are downloaded one shard at a time, quantized and deleted; hours) is asked once ("Install the Best quality setup too?", default no) and installed only if you answer yes (the 4-bit weights are installed too, and `[h3] config = "best"` is written). `--h3-best` installs it without asking; `--h3-4bit` installs only the 4-bit weights. If you already have the int8 caches, running setup again asks once whether to add the 4-bit weights (default no; adding them makes the standard setup the default; the int8 caches are not deleted; `--h3-4bit` adds them without asking). For PCs under 28GiB of VRAM, see "Choosing the video model" below. The Lite edition doesn't get this question and works as before.

### Only one rule about GPU memory

- **GPUs with less than 40GB of VRAM**: engines are loaded onto the GPU **one at a time**. If you make an image and then a video, the image engine is unloaded and the video engine is loaded (this takes tens of seconds to a few minutes).
- **GPUs with 40GB or more**: each engine gets a **VRAM allocation** (the amount of VRAM it may use), and **several engines** are loaded **at once**. Generations on different engines run in parallel.

If you keep working in the same tab, no swapping happens. See "[Engines and memory](#engines-and-memory)" for details.

### Where your outputs go

- Everything you make is saved under `outputs/` and listed in the **Gallery** (ギャラリー) on screen.
- Anything in the gallery can be reused by dragging and dropping it onto any tab's input fields: an image from the Image tab into a music video, a song from the Music tab into a short video, and so on.
- To get a file onto your computer, use **Save** (保存) below the output.

You can also read this guide in a movable window by pressing **Help** (使い方) at the top of the screen (it opens at the section for the current tab; Esc closes it).

## The screen

![The screen (Music Video tab: controls on the left, outputs and scenes top right, history bottom right)](img/screen-mv.png)

### Top bar

- **Usage meters** (使用量表示): three bars at the top right.
  - **VRAM**: GPU memory usage (read every 2 seconds). The bar changes color above 90%.
  - **Shared GPU memory** (共有 GPU メモリ): shown on Windows only. While a video is being generated it normally rises to about 2GB, which is the engine's working buffer. If it goes well beyond that, VRAM has overflowed and is spilling into CPU memory (things become extremely slow).
  - **CPU memory**: usage of the whole PC, including the engines. As it approaches 32GB, video preparation and the LLM slow down.
- **Job status**: the line under the usage meters. It starts with the GPU mode (**GPU: one engine at a time** (GPU: エンジン 1 つずつ) or **GPU: shared (several engines loaded at once)** (GPU: 共有(複数のエンジンを同時に載せる))). Then, for each engine, the running job and its progress, and the number of queued jobs (e.g. `H3: scene 45% / queued 1`). In shared mode, it also lists the loaded engines and their VRAM allocations (e.g. `H3 allocation 24.0 GiB (busy)`).
- **Warnings**: a banner appears when VRAM overflows or the supervisor can't be reached ("VRAM overflowed and is spilling into shared GPU memory…" (VRAM があふれて共有 GPU メモリに退避しています…), "Cannot connect to the supervisor" (管理役に接続できません), and so on).

### The engine panel

The **Engines** (エンジン) heading above the tabs. Click it to open or close it (it closes automatically once the engines are ready, and a one-line status appears next to the heading). When open, it shows one row per engine.

- Name, state (**Stopped** (停止) / **Starting** (起動中) / **Ready** (準備完了) / **Offloading** (退避中) / **Stopping** (停止中) / **Error** (エラー)), a **GPU** badge if it is loaded on the GPU (with its VRAM allocation in shared mode), an **External** (外部) badge for engines started separately outside the app, the port, and memory in use (RSS).
- Buttons: **Start** (起動) (start the process) / **Stop** (停止) / **Prepare** (準備) (load it onto the GPU so it's ready to use) / **Log** (ログ) (open that engine's output).
- While swapping, the current step is shown under the row. On failure, "Failed: …" (失敗: …) and the end of the log are shown.
- External engines and busy engines cannot be **stopped**.
- When the model weights are on an external SSD, a line above the rows shows "Model weights: external … (work area …GB)" (重みの置き場所: 外付け …) with a connection badge. Rows of engines that can't be used because the external SSD is missing get **Check again** (もう一度確かめる) and **Reinstall locally** (ローカルに入れ直す) (see "[Keeping model weights on an external SSD](#keeping-model-weights-on-an-external-ssd)").

Normally you don't need to touch this. When you press generate, the supervisor starts and swaps in whatever engines are needed.

### Choosing the video model (full edition, under 28GiB of VRAM)

On a full edition with under 28GiB of total VRAM, such as a 16GB or 24GB card, you can choose between two video models. The image and music engines are the same either way. **If you do nothing, it stays on int8 as before.**

| Name on screen | Disk for video | One scene (from the second on) | Picture |
|---|---|---|---|
| **As before (int8)** (default) | about 88GB | 57.5 s | the picture so far |
| **Light and fast (4-bit)** | about 45GB | 29.4 s | fine details differ from int8; lip sync, likeness and amount of motion are about the same |

- Measured on the development PC with the GPU capped to act like a 16GB card, reference mode at 768×448 and 5 s, with the same prompts and seeds. Times are the average of 3 scenes; the picture comparison covers 8 pairs. **The two have not yet been compared on a real 12GB or 16GB card.**
- **On a real 6GB card** (RTX 3050 on Windows, Low VRAM at 288×512, 2026-12-26, one run each): a 5.4-second scene went from 3:05 with int8 to 2:00 with 4-bit, and the whole music video from 19:51 to 12:30. The pictures were not compared.
- The times above are from before the engine update that decodes in int8 (2026-12-25). On PCs with up to roughly 20GB of VRAM, a scene now takes a few seconds less with either model, and disk use grows by about 2.3GB.
- **New install**: setup asks one question, whether to use only the Light and fast (4-bit) video model. Pressing Enter keeps int8. To pick 4-bit without being asked, run `.\setup.bat --h3-4bit` (`./setup.sh --h3-4bit` on Linux).
- **Already using int8**: stop the studio and add 4-bit with `.\setup.bat --only h3 --h3-4bit` (`./setup.sh --only h3 --h3-4bit` on Linux), about 31GB. int8 is kept, and adding 4-bit does not switch to it.
- **Switching**: with both installed, choose under "H3 setup" in the MiniMax-H3 row of the engine panel. Only the video engine stops, and the next clip uses the new model. You can switch back at any time, but not while something is generating or a music video or short video is in progress.
- **Adding int8 to a 4-bit-only PC**: `.\setup.bat --only h3 --h3-best` (about 78GB more on disk, several hours).
- Each project records which model made it. If you switch models and then remake a scene, the studio tells you the look may change.

### Inside a tab: controls on the left, results on the right

- **Left: controls**. Input fields and the generate buttons (**Generate** (生成) and **Cancel** (中止); **Make music video** (MV を作る) in the Music Video tab; **Make short video** (ショート動画を作る) in the Short Video tab). Next to them, **Clear inputs** (入力をクリア) in every tab but Edit (see [Clear inputs](#clear-inputs) below).
- **Top right: outputs**. Shows the newest (or selected) output large. Below it: name, dimensions, length, generation time, **Save** / **Delete** (削除), and tab-specific buttons. Jobs in progress show their progress on top (queued, preparing, elapsed time).
- **Bottom right: history**. What you made in that tab. Click a thumbnail to show it top right.
  - In the Music Video, Short Video, and Edit tabs, history shows "project" and "edit project" cards.
- **Gallery** at the top right of the history switches the right side to the **Gallery** (all outputs, newest first). Filter with **All** (全て) / **Images** (画像) / **Videos** (動画) / **Music** (音楽). **Back** (戻る) returns to the history.
- Clicking a thumbnail in the gallery shows it in the current tab's output area (so that tab's buttons work; for example, opening an image in the Video tab gives you **Use as first frame** (最初のフレームに使う)).

Thumbnail badges: **Imported** (取込) means it was imported from your PC, ▶ and a length mean a video, 🎵 and a length mean a song.

### Buttons in the output area

| Tab | Button | What it does |
|---|---|---|
| Image | Use as reference (参照に使う) | Puts the image into the Image tab's reference images and switches to edit |
| Video | Use as first frame | (For images) puts it into the FL2VA first frame |
| Video | Use as reference | Puts it into the Ref2VA references |
| Music | Use as video reference (動画の参照に使う) | Puts the song into the Video tab's Ref2VA references (audio) |

Every tab has **Save** (to your computer) and **Delete**. While a video or image is shown, there is also **Upscale** (拡大), which makes a new output upscaled 2–4× with AI (see "[Upscaling from the gallery](#upscaling-from-the-gallery)").

### Drag and drop

You can drop **files from your PC** and **outputs from the gallery or history** onto input fields the same way. Images in the output area and material already placed in input fields can also be dragged to other fields.

| Drop target | What you can drop |
|---|---|
| Image tab (anywhere in the controls) | Images. They go into the reference images and the mode switches to edit (up to 16) |
| Video tab FL2VA **First frame** / **Last frame** | One image each |
| Video tab Ref2VA / still image **References** | Images (up to 9), videos (up to 3), audio (up to 3) |
| Music Video tab **Song** / **Character image** | One audio file / one image |
| Short Video tab **Song** / **Reference images** | One audio file / up to 4 images |
| Edit tab **Clips** / insert field / **Audio** song field | Videos and images (several at once is fine) / one video or image / one audio file |

- Files from your PC are first imported into the gallery (badge: **Imported**). If the type doesn't match (a song on an image field, for example), it's only saved to the gallery and not placed in the field.
- Dropping outside the drop areas never makes the browser open the file.

### Deleting and "Select"

- One at a time: the **×** on a thumbnail, or **Delete** in the output area.
- Several at once: press **Select** (選択) in the history or gallery, click thumbnails to tick them ✓, then **Delete**. **Select all** (すべて選択) selects everything visible; **Done** (やめる) exits.
- Deleting also removes the files and **cannot be undone** (you'll be asked to confirm).
- What can't be deleted: anything used by a running or queued job; songs and images used by a music video or short video project (even finished or cancelled ones, since retries and re-assembly need them); and videos, images, and songs used by an edit project. If a delete is refused, the reason is shown.
- When deleting a music video or short video project, tick **Also delete the finished MV** (完成した MV も削除する) in the confirmation window to delete the finished video too. Otherwise it stays in the gallery.

### The presets bar

At the top left of every tab except Edit. Save the current input values under a name, and restore them just by picking it.

- The picker (**Presets…** (プリセット…)) lists **Built-in** (同梱) and **My presets** (自分のプリセット) separately. Picking one fills the input fields (it doesn't generate).
- Buttons: **Save** / **Save as** (別名で保存) / **Rename** (名前の変更) / **Delete** / **Export** (書き出し) / **Import** (読み込み). When asked for a name, type it and press **OK** (Enter); to back out, press **Cancel** (取消) (Esc).
- See "[Samples and presets](#samples-and-presets)" for details.

### The samples button

**Samples** (サンプル), under the presets bar in the Music Video and Short Video tabs. Opens the built-in examples; **Load** (読み込む) sets the input fields and material to match the example (it doesn't generate). Tabs without samples don't show it.

### Clear inputs

The input fields keep their values after you generate (so you can change a little and make another). To make something different from scratch, press **Clear inputs** (入力をクリア) next to the generate button (Image, Video, Music, Music Video and Short Video tabs).

- Text and dropped images or songs are removed, and the other fields go back to the values they had when the page opened. The mode goes back too (T2I in Image, T2VA in Video, Simple in Music).
- It asks first only when something is entered. What you made (gallery, history, running jobs, music video and short video projects) stays.
- Kept as they are: the text-to-speech **speaker** (one choice shared by the Video and Short Video tabs), the Music tab's **model**, and the **genre contents** editor of your own genres (a saved definition).
- In the Music Video and Short Video tabs the **resolution** is picked again from your VRAM, as when the page opens.
- If you press it while the AI is still writing (prompt enhance, character description, narration draft, lyrics and so on), that answer is not put into the fields (it won't overwrite what you type after clearing).

## Image tab

Makes images with MiniMax-H3-Image. Choose the mode with the two buttons at the top.

- **T2I (from text)** (T2I(テキストから)): set a prompt and size, then **Generate**.
- **edit (edit with reference images)** (edit(参照画像で編集)): drop reference images and redraw them with a prompt.

### Image plan

In T2I mode, press **Plan it for me** above the prompt and write a short wish to get a plan for one image: a description, the shape, the style, and sizes with the expected time. It works like the [video plan](#video-plan-from-a-short-wish).

- Sizes for a portrait image are Fast 576×1024 / Standard 768×1344 / Fine 1024×1792. **Fine** is offered only on GPUs with 14GB of VRAM or more. Anime pictures made larger than this tend to come out with flat colors; to go bigger, upscale the finished image.
- With the **Anime** style, one sentence asking for light, shadow and a detailed background ("Anime key visual …") is added at the end of the description. Delete it from the prompt box if you don't want it. It is not added for wishes such as a white background, an icon, a logo or line art.
- For a clean anime look with flat colors, choose the **Anime (simple)** style. Writing "simple anime style" or "flat colors" in the wish selects it too (also in the plans of the other tabs).
- The expected time is worked out from **the images made on this PC**. Until you have made one, no time is shown.
- The description is turned into English before it goes into the prompt box. Words to be drawn in the picture (such as a shop sign) stay in their own language.
- **Check the result after generating** (on at first): after **Generate with this plan**, the LLM looks at the picture and shows anything that seems off right above it.
  - Whether a portrait picture is lying on its side. Any LLM checks this.
  - Whether the things, numbers, colors, positions and words you asked for are there. Only checked when the LLM is Gemma 4 26B running on the GPU, because smaller LLMs miss too much. With other LLMs, landscape and square pictures are not checked at all.
  - If something seems off, **Make it again** appears. A picture lying on its side is made again with the same prompt; for other differences the prompt is first rewritten to fit your wish better. The first picture stays, and the new prompt goes into the prompt box (**Undo** brings the old one back). Nothing is made again on its own.
  - It can miss things or be wrong, so take it as a hint. Some wishes, such as the time on a clock, rarely come out right however often you try.
  - If the extra file for looking at pictures (the projector file, about 0.56GB for E4B) isn't on the PC yet, its size is shown the first time. It is downloaded only when you press **Download and check**.
  - Clear the box if you don't want it (it stays cleared the next time).
- The button is hidden in edit mode.

### Prompt

- Japanese or English both work (the field's hint also says "Describe the image you want in Japanese or English" (作りたい画像を日本語や英語で書きます)).
- A rough order to write in: what (person, object) → appearance (hair, clothes, colors) → where (background) → style (anime, photo-like, watercolor) → lighting and composition.
- If you just want a style, pick a built-in preset (**Anime illustration** (アニメ調イラスト) / **Photo-like** (写真風) / **Watercolor** (水彩画)) to insert an English style sentence, then add to it.
- `Ctrl+Enter` also generates.

### Prompt enhancement

Pressing **Enhance prompt** (プロンプト強化) rewrites a short instruction into a detailed prompt that follows H3-Image's official prompting style (using the bundled LLM).

- After rewriting, an **Undo** (元に戻す) appears next to it. Press it to restore the original text.
- If a recommended size comes back, it's shown like "Recommended size: 1024×1024" (推奨サイズ: 1024×1024).
- In edit mode, it also looks at the reference images when rewriting.
- It wakes up the engine and the LLM, so it can take a few minutes.

In the **Lite edition** (images by FLUX 3 Klein) the H3-Image engine is not used: **only the bundled LLM** rewrites the instruction as a detailed FLUX 3 caption (a scene description of about 200 words), and no engine is started.

- It uses the system prompts Black Forest Labs publishes for external LLMs (Apache-2.0). The first time you press the button they are downloaded once from a pinned commit into `components/llm/flux3/pup_prompts_external_vlm.json` (under the LLM folder's `flux3/` if you moved it) and never downloaded again.
  If the download fails, the prompt is rewritten with a short built-in instruction and the screen says the official system prompt could not be fetched (check the network and press again).
- The width and height set in the Image tab are passed to the LLM as the canvas.
- In edit mode the reference images (up to 10) are shown to the LLM, which needs the projector file (mmproj, about 0.56GB; fetched on first use if missing).
- The system prompt is long (about 46KB), so on a CPU-only LLM the first call can take several minutes.

### Visual style

Choosing a **Visual style** (画風: None / Realistic / Cinematic / TV drama / Anime / Anime (simple) / Illustration / Sketch / Watercolor / Oil painting / 3D CG) appends an English style instruction to the prompt at generation. It is not written into the prompt box (a note such as "Visual style: Anime (an instruction is added at generation)" appears under it) and prompt enhancement does not include it. In edit mode the reference's look is kept and the background, lighting and materials follow the style. The sentences are in the table under "Video tab". Presets store it too.

### Camera angle (edit only)

The **Camera angle** (アングル) field appears only in edit mode. Choosing one appends an English instruction to the prompt at generation (a note such as "Camera angle: Three-quarter, facing left (an instruction is added at generation)" appears under the prompt). Every angle ends with a sentence that keeps the same person (face, hair, outfit, art style) and the same place, lighting and background, and adds no other people. With an angle selected you can generate even with an empty prompt (the angle sentence becomes the prompt). The order sent is **prompt box → angle → visual style**. Presets store it too.

| Camera angle | What you get |
|---|---|
| None | nothing added |
| Front | straight on, at eye level |
| Three-quarter, facing left | body and face turn toward the **left** edge of the picture (more of the right cheek) |
| Three-quarter, facing right | body and face turn toward the **right** edge of the picture (more of the left cheek) |
| Side profile | full profile (90 degrees to the side) |
| From behind | from the back |
| High angle (looking down) | from above the head, looking down |
| Low angle (looking up; becomes full body) | from near the floor looking up; the full body is in frame and the sky or ceiling fills the top two-thirds |

Left/right mean which way the person faces in the picture, not how the camera moves.

Tip: even without an angle, edit can convert the style or extend the picture (outpainting) by prompt alone, e.g. "Turn this picture into a watercolor" or "Extend the background on both sides to make it wide" (set a landscape output size for that).

### Size

- The picker: **1024×1024** / **1344×768** / **768×1344** / **1536×1536** / **2048×2048** / **Custom** (自由入力). You can also type the width and height directly into the two fields next to it.
- **Rounded to a multiple of 32 (256–4096)**. Go smaller if you have little VRAM. Around 12GB, 1024×1024 or 1344×768 is a safe choice.
- For portrait social media images, use the built-in preset **Portrait 9:16 for social media** (縦長 9:16 SNS 用) (768×1344).

### Steps and seed

- **Steps**: **Server default** (サーバ既定) / **2** / **3** / **6**. Server default is 6 (the model's own schedule). Fewer is faster and rougher, and 3 can leave a grid-like grain on wide areas such as landscapes. Use 2 or 3 for drafts (built-in presets **Quick draft (2 steps)** (ラフ確認用(2 ステップ)) and **Faster (3 steps)** (速め(3 ステップ))).
  Each step count uses its own main-model cache (about 11GB). Setup builds only the default, 6, so the first time you pick 2 or 3, that first run starts by building the cache (a 62GB download, over an hour). A note appears under the field, and the job shows "Building the main-model cache (first time only)". To build ahead, stop the studio and run `cd <h3image folder>; .\.venv\Scripts\python.exe scripts\prepare_models.py --build-cache 2 3` (Linux: `.venv/bin/python scripts/prepare_models.py --build-cache 2 3`).
- **Seed**: with **Random** (ランダム) ticked, it changes every time. Untick it and enter a number to get the same picture for the same prompt. Fix it when you want to keep a composition you like while tweaking only the text.

### edit (edit with reference images)

1. Drop the image you want to use as a reference anywhere in the controls (from the gallery, history, or a PC file). The mode switches to edit automatically. **Use as reference** in the output area also works.
2. Up to 16 references. The number on each slot is the number you refer to in the prompt (you can write `<Picture 1>`).
3. Write something like "Have the girl in `<Picture 1>` stand in a city at night" and press **Generate**.
4. Remove a reference with its ×.

### Making a character image for music videos and short videos

In music videos and short videos, one character image is **the basis of every scene**. The image's background, props, and lighting carry over into all scenes as they are (an image taken by a window resulted in 4 of 5 scenes being in the same room; with a night-time image or one holding a microphone, every scene tends to be at night or have a microphone).

1. In T2I, make a person with a **plain or single-color background**, **no props**, and **a clearly visible face**. Example: "Plain white background. Upper body of a girl with shoulder-length brown hair, brown eyes, white short-sleeved blouse. Facing forward. No props. Anime style."
2. Front or 3/4 view works best (singing and speaking scenes use compositions that show the mouth).
3. Make several with different seeds and pick the one you like.
4. Drop that image onto the **Character image** in the Music Video tab or **Reference images** in the Short Video tab. For images made in the Image tab, the prompt is copied into **Character description** (人物の説明) as is (only when it's empty).

Write places and mood not in the image but in the music video's **Song concept** (曲の内容・世界観) or the short video's **story**.

## Video tab

Makes videos with audio using MiniMax-H3. Choose the mode with the four buttons at the top.

| Button | Mode | What you need |
|---|---|---|
| **T2VA** from text | Makes video and audio from text | A prompt |
| **FL2VA** from first / last frames | Animates between the first image (and the last image, if any) | 1–2 images |
| **Ref2VA** from references | Makes a video using images, videos, and audio as references | At least one reference |
| **T2I / Ref2I** still image | One still image instead of a video. Ref2I if there are references, otherwise T2I | A prompt |

### Video plan (from a short wish)

**Plan it for me**, above the prompt, opens a pop-up. Write a short wish such as "someone walking through a rainy city, vertical, 10 seconds" and press **Make a plan** to get a plan for one video (uses the bundled LLM).

- What you get: a title, the scene text, the shape (portrait / landscape / square), the length, the visual style, and **the sizes this GPU can make with the expected time of each** (**Fast** / **Standard** / **Fine**). You can change any of them there.
- Shape, length and style are read only from what your wish says. Anything you didn't write keeps the current setting of the tab. Occasionally it gets one wrong, such as reading "an oil painting exhibition" as the oil painting style, so check before using the plan.
- The size is calculated so that this GPU does not run out of memory (Standard is up to 576×1024 / 1024×576 / 768×768). Longer clips get smaller. A 10-second portrait clip on an 8GB GPU is 416×704.
- **Another plan** gives a different scene with another camera and light. The shape, length and style you changed are kept.
- **If a video is among your references** (Ref2VA), the pop-up says "Your reference is a video". With a video reference, its people, scenes and music are likely to carry over. This helps when a video whose first frame looks like a photo was added by mistake.
  - To use only its first frame, add **"use the first frame"** to your wish and press **Make a plan** again. When the plan goes into the fields, the first frame is saved to the gallery as an image and takes the video's place among the references. The original video is kept.
- **Fill in the form** fills in the prompt, resolution, length and visual style. The scene is written in **English** first, which the video engine follows better (Japanese text often shows up on the picture like subtitles; spoken lines stay in their own language). It does not start generating. **Undo** brings the previous text back. You can generate right away. For more detail in the speech and sound, press **Enhance prompt** below the text box next (it is not in the pop-up).
- **Generate with this plan** fills in the form and then starts generating, the same as pressing the tab's own **Generate** button. If something is missing (a reference image, for example) or this tab is already generating, it tells you why and does not start. The image, song, music video and short video plans work the same way.
- Portrait videos of wide scenery such as a beach sometimes come out turned 90 degrees on their side (a habit of the video engine; it happens with **Enhance prompt** too). The plan writes the prompt in an order and wording that makes this much less likely. If you add to the text yourself, avoid saying where things sit in the picture ("at the bottom", "in the upper part") and sideways movement ("runs along the beach"). If it still happens, generate again (the seed changes) or try **Another plan**.
- **Check the result after generating** (shown for portrait only, on at first): after **Generate with this plan**, the LLM looks at three frames (near the start, in the middle and near the end) and tells you right above the video whether it seems to be lying on its side. Any LLM checks this.
  - If it seems to be, **Make it again** appears. It makes one more video with the same prompt and settings, and the first one stays. Nothing is made again on its own.
  - Only the direction is checked, not whether the things and numbers you asked for are there. It can miss a video where only the person is sideways, or one with no clear up and down, such as only sky.
  - If the extra file for looking at pictures isn't on the PC yet, its size is shown and it is downloaded only when you press **Download and check**, the same as for images.
  - Clear the box if you don't want it (it stays cleared the next time, separately from the image tab).
- Press **Close** (or the × at the top right, or Esc) to back out. The form stays as it was and nothing is generated, even while the English prompt is being written. The plan is still there when you open the pop-up again.
- You can close the pop-up while it is thinking. Open it again to see the result. While something is generating, the LLM runs on the CPU and takes longer.
- One clip is up to 15 seconds. For longer videos, use the Short Video or Music Video tab. The button is hidden for still images.

### Prompt

- Write the scene, motion, dialogue, and sound in Japanese or English. Japanese works fine as is.
- A rough order: scene → characters → motion → camera → sound → how it ends.
- **Enhance prompt** rewrites the text following MiniMax's official prompting style (in T2VA / FL2VA / Ref2VA). It can't be used for still images (use the Image tab's enhancement for still image prompts). **Undo** restores the original text.
- If you want dialogue spoken clearly, making a voice with "Make audio" below and using it as a reference is more reliable than writing it in the text.

### Visual style

The same **Visual style** selector as the Image tab: an English instruction is appended to the prompt at generation (the prompt box is unchanged). Ref2VA / Ref2I / FL2VA use the form that keeps the look of the references or frames.

| Visual style | Instruction added (English) |
|---|---|
| None (match the reference) | (nothing; the default) |
| Realistic | photorealistic, natural lighting, real camera, true-to-life skin and materials |
| Cinematic | cinematic film look, anamorphic framing, shallow depth of field, graded color |
| TV drama | TV drama look, naturalistic lighting, handheld-feel camera, everyday locations |
| Anime | Japanese anime style, clean line art, flat cel shading, expressive eyes |
| Anime (simple) | simple flat Japanese anime illustration, thin clean line art, solid flat color fills, minimal shading, expressive eyes |
| Illustration | digital illustration, clean shapes, bold colors, polished finish |
| Sketch | pencil sketch, hand-drawn lines, hatching, paper texture, mostly monochrome |
| Watercolor | watercolor painting, soft bleeding edges, paper texture, muted palette |
| Oil painting | oil painting, visible brush strokes, rich impasto texture |
| 3D CG | 3D CG render, stylized characters, soft global illumination |

In videos and music videos, **Anime (simple)** flattens the characters, but the background still tends to be drawn in detail (a habit of the video engine). To keep the background flat too, make an **Anime (simple)** picture in the Image tab and use it as the first image of **FL2VA**.

Without a reference, `Visual style: <instruction>.` is appended to the prompt; with one (Ref2VA / Ref2I / FL2VA, Image tab edit, music videos, short videos with images), `Keep the referenced subject exactly as in the reference image; render the scene, background, lighting and materials in <instruction>.`

### Resolution and length

- **Resolution**: **768×768** / **1344×768** / **768×1344** / **512×512** / **768×512** / **512×768**. The native short side is 768. On 6GB cards, 512² to 768×512 is realistic.
- **Length**: 5–15 seconds (slider). The actual length shifts slightly because of the frame count (17n+5 frames at 24 fps); 15 seconds becomes the largest count under the limit (345 frames = 14.4 s). Not shown for still images.
- **Expected time** (予想時間): shown above the Generate button, for example "Expected time: about 2 min 20 s to 3 min 30 s (measured on the same GPU)". It updates as soon as you change the resolution, length or mode.
  - The part in brackets says where the number comes from: **from this PC's own record** (clips and music/short video scenes made on this PC; the most accurate), **measured on the same GPU**, or **from measurements on similar GPUs** (a wider range).
  - For GPUs without measurements (RTX 20 series, GB10 and so on) and setups without measurements it says "not known yet". After you make one clip, the next ones are estimated from that record.
  - Waiting in the queue is not included. If the engine is stopped, loading adds time (the line then says to add about a minute). Not shown for still images.
  - If the size would run out of memory on this GPU, the line tells you which size or length fits instead of a time.
- **Seed**: same as the Image tab. Untick **Random** to fix it.

### FL2VA (first / last frames)

- Drop one image each onto **First frame (either one alone is fine)** (最初のフレーム(どちらか一方だけでも可)) and **Last frame** (最後のフレーム).
- With both, it moves from the first picture to the last. With only one, it moves from (or toward) that picture.
- Making two images of the same character in the Image tab and using them makes it easy to create changes in expression or pose.

### Ref2VA (from references)

- Drop images (up to 9), videos (up to 3), and audio (up to 3) onto the references field. **The order matters.** Reorder with ‹ ›, remove with ×. Counts such as "Images 1/9" appear under the field.
- In the prompt, refer to each type in the order added: `<Picture 1>` `<Picture 2>` …, `<Video 1>` …, `<Audio 1>` … (MiniMax-H3's syntax). Example: "The woman in `<Picture 1>` speaks to the camera in the voice of `<Audio 1>`."
- **Match audio length** (音声の長さに合わせる): appears only when there is exactly one audio. When ticked, the video length follows the audio instead of the length slider. If you start by adding audio, it's ticked automatically.
- **Vocal Lock (sync the mouth to the reference audio)** (Vocal Lock(参照の音声に口を合わせる)): appears when there is at least one audio. When ticked, the reference audio is used as the output audio as is, and the mouth movement is matched to it. Use it to lip-sync to singing or speech.
- The built-in preset **Singing Ref2VA + Vocal Lock** (歌唱 Ref2VA + Vocal Lock) fills in a singing-character prompt and both checkboxes.

### Make audio (text-to-speech)

Open **Make audio (text-to-speech)** (音声を作る(読み上げ)) at the bottom of the Video tab to make a voice reading your text with AivisSpeech.

1. Write the text to read (up to 2000 characters).
2. Choose a **Voice** (話者) (the list loads when you open the section; AivisSpeech is started if it's stopped). **▶ Listen** (試聴) next to it plays a sample sentence in that voice (nothing is saved). **Speed** (話速) is 0.5–2.0.
3. Press **Make audio** (音声を作る). You can listen to the result right away, and it goes into the gallery (the Video tab's history).
4. In Ref2VA mode, the new voice is added to the references automatically ("Audio created and added to the references" (音声を作って、参照に加えました)).

The chosen voice is remembered and carried over to the Short Video tab's voice (which also has a ▶ Listen button).

### Adding voices

The voice list shows only the **voice models** (`.aivmx`) installed in AivisSpeech. The distribution that setup installs comes with the standard models only, so at first there are just a few voices.
Adding voices is AivisSpeech's own mechanism and happens outside this app:

1. Find a voice on [AivisHub](https://hub.aivis-project.com/) and download its model (`.aivmx`). **Each model has its own terms** (commercial use, credit requirements and so on), so check the model's page.
2. Put it in AivisSpeech Engine's voice model folder:
   - Windows: `%LOCALAPPDATA%\AivisSpeech-Engine\Models` (paste it into Explorer's address bar)
   - Linux: `~/.local/share/AivisSpeech-Engine/Models`
3. **Stop** AivisSpeech in the **engine panel** at the top (if it is running). It restarts the next time text-to-speech is used, and the new voice appears in the list (click the voice field to reload it).

Training or building voice models is also outside this app (it belongs to the AivisSpeech project). To use any other voice without text-to-speech, put a **recorded audio file in the Video tab's references with Vocal Lock**: the mouth follows that recording without going through AivisSpeech (up to 15 seconds per clip).

### Common combinations

- **Make a character talk**: put a character image and a text-to-speech voice into Ref2VA → tick **Match audio length** and **Vocal Lock** → "The person in `<Picture 1>` speaks quietly to the camera."
- **Make a character sing along to a song**: **Use as video reference** on a song in the Music tab → add the character image too → built-in preset **Singing Ref2VA + Vocal Lock**. To sing through a song longer than 15 seconds, use the Music Video tab.
- **Animate a still image**: put the image in the FL2VA first frame and describe only the motion.

### VRAM and time

- Videos are made in 4 steps with a turbo LoRA, so even entry-level cards finish in a bearable time. They still take longer than images, and time grows with resolution and length.
- The first video you make, and any time you come from the Image or Music tab, adds tens of seconds to a few minutes for swapping engines.
- If it takes too long, or "VRAM overflowed…" appears at the top, lower the resolution to 512×512 or 768×512.

## Music tab

Makes songs with ACE-Step. Choose one of two options under **Mode** (作り方) at the top.

- **Simple (from genre)** (簡単(ジャンルから)): pick a genre; theme, lyrics, and caption are optional. **Only the empty fields** are filled in by the AI at generation time (what you wrote isn't rewritten).
- **✨ Auto (from one line)** (✨ おまかせ(一言から)): just write one line such as "a bittersweet ballad for a rainy night" in the **What kind of song?** (どんな曲?) field. ACE-Step's LM decides the caption, lyrics, BPM, and key (the supervisor's LLM isn't used).

### Song plan (from a short wish)

In Simple mode, press **Plan it for me** below the mode switch and write something like "a ballad for a friend who is graduating, female vocal, 2 minutes". You get a theme, genre, mood, vocals, vocal language, length and the expected time.

- Unlike Auto, you can look at the plan and change it before generating. **Fill in the form** puts it in the Simple mode fields. **Generate with this plan** goes straight on to make the song, and the AI writes the lyrics.
- Phrases such as "instrumental", "in Korean" or "1 minute" are followed as written. If you don't mention the language or the length, the current setting is kept.
- If you ask for a sound that has no chip, such as "city pop with shamisen", your words go into **✎ Write freely** as they are.
- The length becomes the closest one available (5 minutes → 240 seconds).
- The plan has no lyrics. The AI writes them when you press **Generate**. To see them first, press **✍️ Write lyrics**. The previous lyrics and caption belong to the old theme, so they are removed. **Undo** below the button brings everything back.
- The expected time is worked out from **the songs made on this PC**. It is not shown until you have made one, or while the length is Auto.

### Genre (Simple mode)

- 12 built-in chips: J-POP / Rock / Ballad / Anime / Hip Hop / R&B / Enka / EDM / Reggaeton / K-POP / City Pop / Jazz. Pick one.
- **+ Add** (＋ 追加): create your own genre. Enter a name (e.g. Japanese-style electro) and an optional one-line description, then **Add**. The AI writes definitions of the world, scenes, and emotions (10–60 seconds on CPU), and it becomes a chip marked ✦.
- Picking a ✦ chip shows **Genre details** (ジャンルの中身) below. Edit the name, world, scenes, emotions, and spectrum mood and press **Save**, or **Delete**. Once saved, it's used from the next song.
- **✎ Write freely** (✎ 自由に書く): describe the genre in a sentence instead of a chip (up to 200 characters). Example: "A bittersweet end-of-summer song mixing 90s city pop with shamisen." This sentence is also used when writing the theme, lyrics, and caption. **Save as genre** (ジャンルとして保存) gives it a short name and turns it into a ✦ chip.

### Shared fields

- **Lyrics language** (歌の言語): 日本語 / English / 中文 / 한국어 / Español / Français / Deutsch / Italiano / Português / Русский.
- **Length** (曲長): **Auto** (自動) / 30 s / 60 s / 90 s / 120 s / 180 s / 240 s. For a music video, trying 30–60 seconds first is quicker.
- **Instrumental (no vocals)** (楽器のみ(歌なし)): makes an instrumental. The lyrics and vocal fields are no longer used.

### Theme, lyrics, and caption (Simple mode)

| Field | Content | AI button |
|---|---|---|
| Theme / scenario | The song's subject (e.g. the sunrise seen from a night bus window). Also becomes the song title | **✨ Make theme** (✨ テーマを作る) |
| Lyrics | Tags such as `[Verse]` `[Chorus]` can be used | **✍️ Write lyrics** (✍️ 作詞する) (also makes a theme if it's empty) |
| Caption | A description of the sound (English) | **🎵 Make caption** (🎵 キャプションを作る) |

- With these three buttons you can make and edit each one before generating. Clear each field with its ✕.
- After writing lyrics, "AI's suggested length: about N seconds" (AI の推奨の長さ: 約 N 秒) appears. Use it as a guide for the length.
- **Auto caption (AI writes one at generation if empty)** (キャプション自動(空なら生成時に AI が作る)): on by default.
- A caption you write yourself is also used as a mood reference when the AI writes the theme and lyrics.
- **Mood** (ムード) (😊 Bright / 😢 Bittersweet / 🔥 Intense / 🍃 Calm / ✨ Mysterious / 💕 Romantic / 🎉 Fun / 🌙 Melancholic / 🏔️ Epic / 😎 Cool) and **Vocals** (ボーカル) (👩 Female / 👨 Male / 🎤 Powerful / 🌬️ Whisper / 🎵 Falsetto / 👥 Harmony) are optional. Press again to deselect.

### Generate and "New lyrics and generate"

- Pressing **Generate** shows the plan it made (theme, caption, start of the lyrics) under **Song plan** (曲のプラン). What the AI wrote also stays in the fields (next time it's used as is, or you can edit it).
- **✍️ New lyrics and generate** (✍️ 歌詞を新しくして生成) (shown only when there are lyrics): clears the lyrics, keeps the theme, rewrites the lyrics and caption, and generates.

### Details (collapsed)

| Field | Meaning |
|---|---|
| Model | From ACE's list. Models not yet loaded are loaded automatically before generating (tens of seconds). Models that don't fit in VRAM can't be selected |
| STEP | **8 (Turbo)** / **20 (Fast)** / **50 (Standard)** / **80 (High quality)** / **100 (Best quality)**. Set automatically when you choose a model (8 for Turbo, 50 otherwise) |
| Songs | **1 song** / **2 songs** / **4 songs**. Two or more become separate outputs (up to 2 for SFT models) |
| Thinking (higher quality using ACE-Step's LM) | On by default |
| Seed | **Random** or fixed. **Rebuild on the same skeleton (use the previous seed)** (同じ骨格で作り直す(前回のシードを使う)) lets you change only the lyrics or caption and keep the same song skeleton |
| Negative prompt | Sounds to avoid (English). A default text is filled in |
| Shift | **Auto** / 1.0 (detail-focused) to 5.0 (maximum). Lower favors sound quality, higher favors structure |
| Sampler | **Auto (ODE)** / **ODE (stable, clean)** / **SDE (organic, varied)** |

### Spectrum

While a song plays, a light visualizer moves on the song card in the output area. The picker at the top right of the card switches between Spectrum / Waveform / Ring / Particles / Pulse / Aurora / Fireworks / Matrix / Orbit / Flame / Auto (your choice is remembered). The colors come from your custom genre's mood; if there is none, the Mood; if none, words in the caption; if none, the genre. Open **Lyrics** (歌詞) on the card to see the full lyrics.

### Using songs in other tabs

- **Music video**: drop the song onto **Song** in the Music Video tab. Its theme, caption, and genre go into **Song concept** (only when it's empty).
- **Short video**: dropped onto **Song**, it becomes the background music (with no narration, the song length is the video length).
- **Video**: **Use as video reference** in the output area makes it an audio reference for Ref2VA.
- **Edit**: drop it onto the song field under **Audio** to use it for replacing the music.

### ACE Music v1 Flash (optional music engine)

The music engine can be replaced with [ACE Music](https://acemusic.ai) v1 Flash ([acemusic.cpp](https://github.com/ServeurpersoCom/acemusic.cpp) + GGUF). It can be added to the full or the lite edition, and the music engine you already have stays installed.

```
setup.bat --only acemusic        (Linux: ./setup.sh --only acemusic)
```

- **What is installed**: about 4.4GB of models (GGUF for the LM, the DiT and the audio decoder) and the executables. Windows downloads a prebuilt executable (the CUDA runtime is copied from the lite edition's music engine when that is installed). Linux builds from source (needs cmake and the CUDA toolkit; about 13 minutes).
- **Consent to the terms**: the weights are under the [ACE Music v1 Flash Community License](https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/blob/main/LICENSE). setup shows the main points and downloads only if you agree (`--accept-acemusic-license` skips the question).
- **Switching**: at the end, setup asks whether to use it in the Music tab. Yes writes `music = 'acemusic'` into `[edition]` of `studio.local.toml`. To go back, delete that line and restart the studio. There is no switch in the UI.
- **VRAM**: on GPUs under 10GB it starts in the memory-saving mode (`--low-vram`). Measured on the development PC (RTX PRO 5000): about 6.6GB normally, about 3.2GB in the memory-saving mode, a 60-second song in about 13 seconds. On a Windows RTX 4060 Laptop 8GB, dedicated GPU memory during music generation was about 3GB; making a song, a lip-synced MV from it (34 scenes, about 2 min to 2 min 10 s per scene) and another song after the MV were confirmed (2026-12-23).
- **Differences from the usual engine**: this model does not write lyrics. In **Omakase** the bundled LLM writes the lyrics and the caption (an LLM is required). **Details** has only the seed and the number of songs (no model, steps, Thinking, negative prompt, Shift or Sampler). The model decides BPM and key. Output is mp3.
- **Single user**: the studio is built for you to use on your own PC (it listens on `127.0.0.1`). If you open it on a network for other people, the obligations of the ACE Music terms apply (binding users to the terms, a way to report abuse, and so on), and offering it as a service whose main purpose is music generation needs a separate agreement with ACE Music.
- **Generated songs**: the terms prohibit imitating a real singer without consent and using the songs to train other AI. Above USD 500,000 in annual revenue, notice and a separate agreement are required. ACE Music claims no rights in the songs (you are responsible for their use).

## Music Video tab

Makes a music video from one character image and one song. The song is split into 5–10 second scenes, each scene is made as a video with MiniMax-H3, and the original song is attached at the end. It needs the vocal separation tools (installed by setup by default). Without them, a notice and an **Install tools (about 1.3GB)** button appear at the top of the tab, and **Make music video** is disabled until they are installed.

On Windows and on PCs with less than 48GB of RAM, it also needs MiniMax-H3's reference-mode cache (transformer_ref_int8, about 32GB), because every music video scene is made with Ref2VA. Without it, a notice with the command to build it on this PC appears at the top of the tab, and **Make music video** is disabled. See "The reference-mode cache is missing" under "[Troubleshooting](#troubleshooting)".

### Music video plan

Press **Plan it for me** at the top and write something like "singing in a rainy city at night, bittersweet, vertical". You get a concept, aspect ratio, singing or not, style, and quality levels with **the expected time of the whole video**.

- Add the song first and the plan follows its theme, with the expected time. You can also plan without a song (the time is unknown until the song's length is known).
- The plan does not describe the main character's face or clothes, because the character image decides them.
- Once the song and the character image are in, press **Make music video**. If they are in before you plan, **Generate with this plan** starts it right away. **Undo** below the button restores the previous settings.
- **Check the result after generating** (shown for portrait only, on at first): when a project started with **Generate with this plan** is finished, the LLM looks at its scenes one by one to see whether any is lying on its side. You can watch the video meanwhile.
  - The numbers of the scenes that seem to be on their side appear near the top of the project, and those scenes get a **Sideways?** (横倒し?) badge. To fix one, press **Retry** on it (nothing is made again on its own). The earlier video stays under **Compare takes**. When the project is finished again, only that scene is checked again.
  - Only the direction is checked, and it can miss some: scenes where only the person is sideways, or with no clear up and down, such as only sky.

### Inputs

- **Song** (曲): a song from the Music tab, the gallery, or an audio file from your PC. You can listen in the field. Remove it with ×.
- **Character image** (キャラクター画像): an image from the Image tab, the gallery, or an image file from your PC. See the end of "[Image tab](#image-tab)" for how to choose the image.
- **Character description** (optional): write only the appearance — hair, eyes, clothes, art style, and so on. If empty, the image's prompt is used; if there is none, it's made by looking at the image.
  - Dropping an image made in the Image tab fills in its prompt (only when empty).
  - **🔍 From image** (🔍 画像から作る): the bundled LLM looks at the image and writes its appearance (who, face, hair, clothes, art style) as one line. Place, lighting, and pose are left out. About 10–60 seconds on CPU (the first time, it downloads the projector file (mmproj) of about 0.56GB used to read images and audio).
- **Song concept** (optional): the song's subject, or the world you want on screen. If empty, the song's theme, caption, and genre are used; if there are none, it's made by listening to the song.
  - Dropping a song from the Music tab fills in its theme, caption, and genre (only when empty).
  - **🎧 From song** (🎧 曲から作る): the bundled LLM listens to up to two 30-second parts of the song, picks up the language, genre, mood, instruments, vocals, and tempo, and drafts a song concept. About 20–60 seconds on CPU. For songs from the Music tab, it writes from the theme and caption without listening. It doesn't transcribe lyrics.
  - What it heard is shown, collapsed, under the field as **What the song sounded like (for reference)** (曲の聞き取り(参考)) (it can mishear).
- You can check and edit text that was filled in automatically before making the video. Text you wrote yourself is never replaced without asking.
- If you bring in an image or song from outside and the fields are empty, "Left empty, these will be filled in automatically" (空のまま作ると、自動で入れます) appears. If you press **Make music video** as is, the project does the same thing automatically.

### Vocals

- **Lip-sync (music video with singing)** (歌わせる(リップシンク MV)): for each scene, the separated vocals are passed to H3 to sync the mouth (Vocal Lock). In sections without singing (intro, interludes, outro) the mouth stays closed and the framing changes (a wide shot, a side tracking shot, a low angle, a view from behind; a walk away from the camera when the song ends on such a section).
- **No singing (image MV)** (歌わせない(イメージ MV)): no vocals are passed; scenes are made using only the image as a reference. The character doesn't sing. Any composition is used — walking, gazing, scenery. The song is attached during assembly.

Even with no singing, the LLM writing the direction may pick a microphone or stage because it's a "music video" (the mouth didn't move, but a scene holding a microphone appeared). If you want only scenery or everyday life, write what you don't want in **Song concept**.

```
夜明けの駅で、旅立つ人を見送る歌。マイクやステージは出さない。歌う場面は無い。
```

(A song about seeing someone off at a station at dawn. No microphones or stages. No singing scenes.) This text goes to the direction LLM as is. When you choose No singing, the same advice also appears under the field.

### Aspect and quality

- **Aspect** (画角): **Landscape 16:9** / **Portrait 9:16** / **Square 1:1** / **Portrait 4:5** / **Landscape 5:4** / **Custom**.
- **Quality** (画質): **Low VRAM** / **Fast** / **Standard** / **High**. The actual dimensions appear next to the quality.

| Aspect | Low VRAM | Fast | Standard | High |
|---|---|---|---|---|
| Landscape 16:9 | 512×288 | 768×448 | 1024×576 | 1344×768 |
| Portrait 9:16 | 288×512 | 448×768 | 576×1024 | 768×1344 |
| Square 1:1 | 384×384 | 512×512 | 768×768 | 960×960 |
| Portrait 4:5 | 416×512 | 512×640 | 640×800 | 768×960 |
| Landscape 5:4 | 512×416 | 640×512 | 800×640 | 960×768 |

| Quality | Suited GPU |
|---|---|
| Low VRAM | 6GB or less. Small pictures, 512 on the long side. Also good for a quick first try |
| Fast | 6–12GB. The fastest |
| Standard | 16GB or more |
| High | 24GB or more. Takes time |

- The default quality is Standard with 16GB of VRAM or more, Fast below that.
- **Custom**: enter **Width (px)** (幅(px)) and **Height (px)** (高さ(px)) directly (256–1344, rounded to a multiple of 32). The quality field isn't used.
- The built-in presets include aspect and quality combinations for YouTube, TikTok, and Instagram.

### Visual style

Choosing a **Visual style** tells the direction-writing LLM to keep every scene in that style, and replaces the style sentence of each scene's final prompt (by default "cinematic music-video style") with that style's sentence. The character keeps the look of the image. None works as before.

### Other fields

- **Background text** (背景の文字): text drawn on signs and screens. **Auto** / **Large text only** / **No text**. Video can render large, short text, but small sentences tend to break up. Subtitles, captions, lyric text, titles, and logos are never drawn, whichever you choose.
- **Min scene length (s)** (シーンの最短(秒)) / **Max scene length (s)** (シーンの最長(秒)): 5–10 seconds (min no greater than max). Shorter means more cuts and a quicker pace, and also more scenes (= more time). For portrait shorts, 5–7 seconds.
- **Seed**: when fixed, the same inputs give a similar music video.

### Making it

1. Drop in the song and the character image.
2. Check the character description and song concept (empty is fine).
3. Choose the vocals, aspect, and quality.
4. **Make music video**. The project view appears at the top right.

### What happens inside, in order

| Stage | What it does | Uses |
|---|---|---|
| Separation and splitting | Separates the vocals and splits the song into 5–10 second scenes at silences, breaths, and bars | CPU (Demucs) |
| Listening to the song | Only when the song concept is empty and the song has no clues. Listens to the song and writes the concept | Bundled LLM (CPU) |
| Direction | Organizes the character's appearance and writes the direction for each scene. Singing sections get compositions that show the mouth | Bundled LLM |
| Scene generation | Makes each scene's video with Ref2VA (plus Vocal Lock for lip-sync) | MiniMax-H3 (GPU) |
| Assembly | Joins the clips and makes an MP4 with the audio replaced by the original song | CPU (ffmpeg) |

- The next scene is queued only after each scene finishes, so generations from other tabs can cut in between.
- If listening to the song fails, it doesn't stop; it continues without a song concept.

### The project view (top right)

- Title, state (**Analyzing** (分析中) / **Writing direction** (演出を作成中) / **Generating scenes** (シーンを生成中) / **Assembling** (結合中) / **Paused** (一時停止) / **Done** (完成) / **Failed** (失敗) / **Cancelled** (中止)), progress, dimensions, number of scenes, song length and BPM, elapsed time.
- If descriptions were filled in automatically, it shows which ones ("Made automatically by looking at the image" (画像を見て自動で作りました), "Made automatically by listening to the song" (曲を聞いて自動で作りました), etc.).
- Buttons: **Pause** (一時停止) (running work continues until it finishes; queued work is withdrawn) / **Resume** (再開) (continues from what's done) / **Cancel** (can be resumed later) / **Re-assemble** (結合し直す) / **Delete**.
- When finished, the final video and **Save** appear.
- Even if you restart the supervisor, unfinished projects remain as paused. **Resume** continues from where they left off.

### Production agent (optional component)

**YUZU Creator Agent** drives the studio through conversation and, since v2.5.0, ships inside the supervisor (`creator_agent/`).
Ask for a vertical music video from a song and an image, or for scene 4 to be redone as a wide shot at the window,
and it runs material analysis → production → automatic quality review (using the face-check numbers) → retries. Every generating / modifying / deleting step goes
through an approval card.

- Enabling it: setup asks "Use the creator agent?" at the end (default yes); a yes also installs the face-check tool (section below; CPU, about 280MB) since v2.5.6, because the review checks the person's identity by numbers; or `.\setup.bat --agent` / `--only agent` (`./setup.sh` on Linux); `--no-agent` skips the question.
  The answer is written as `[components.agent] enabled` in `studio.local.toml` (you can set it to `true` / `false` by hand). The code is bundled and runs as a separate process in the supervisor's own venv, so **nothing extra is downloaded** (E4B is what the supervisor already uses; a larger LLM is chosen separately with `[llm] model`).
  If a v2.4-or-earlier install exists in `components/agent/`, setup copies its `config.toml` settings into `[agent]` in `studio.local.toml`; the folder can be deleted (conversations live in `outputs/agent/` and keep working).
- Settings: the agent's config file (`outputs/agent/config.toml`) is written by the supervisor on every start. (It holds no endpoint: the agent asks the supervisor which LLM to use on every request.) To change it, use `[agent]` in `studio.local.toml`: `llm` (the LLM in use; see below), `llms` (registered APIs), `provider` (the old form: `"openai"` with `base_url` / `model` / `api_key_file` is treated as a registration named `custom`), `tools` (`auto` = all with 26B A4B, 18 in degraded mode / `full` / `core`), `thinking`, `vision_trust`, `stream`, `context_tokens`, `auto_approve`.
- Use: the agent starts together with the supervisor ("YUZU Creator Agent" in the engine panel); the **Launch the Creator Agent** button at the top right opens it in a new tab (http://127.0.0.1:8710).
- Switching the LLM: use **"LLM to use" at the bottom left** of the agent page. You can pick a bundled LLM model whose weights are on this PC (Gemma 4 E4B / 12B / 26B A4B; 26B A4B needs 32GB+ RAM) or a registered OpenAI-compatible API. The choice is saved in `studio.local.toml` and survives a restart. The bundled model can also be switched from the engine panel on the studio page (**Model** under the Bundled LLM row).
  Picking a bundled model changes `[llm] model` (it is **shared with the studio's prompt enhancement, lyrics and so on**; llama-server is reloaded, so the next reply takes tens of seconds). You cannot switch while the bundled LLM is in use or **while a reply is being made**, and the bundled model cannot be changed while an external llama-server is in use. The number of tools, thinking and how far the image verdicts are trusted follow the chosen LLM (bundled 26B A4B → all tools; E4B / 12B → 26; E4B verdicts are advisory; an API uses its registered values).
  Registering an API (the name is letters, digits, `-`, `_`; `studio` is reserved):
  ```toml
  [agent]
  llm = "studio"        # the LLM in use: "studio" = the bundled LLM / the name of a registered API

  [agent.llms.cloud]                  # an online service (needs a key)
  label = "Cloud LLM"                  # name on the page (default: model)
  base_url = "https://api.example.com/v1"
  model = "model-name"
  api_key_env = "CLOUD_LLM_API_KEY"    # name of the environment variable holding the key

  [agent.llms.qwen]                   # your own llama-server on another PC (no key)
  label = "Qwen3-VL 32B (other PC)"
  base_url = "http://127.0.0.1:8080/v1"
  model = "qwen3-vl-32b"
  # optional: context_tokens = 0 / thinking = "auto" (leave alone) | "on" | "off" / vision_trust = "auto" (high) | "low" | "high" / tools = "auto" (full) | "full" | "core"
  ```
  A registration with an empty `base_url` or `model` is left out of the list and a warning is logged. When it installs the production agent, setup appends a commented-out `[agent.llms.cloud]` template to the end of `studio.local.toml` (only if there is no registration; `studio.local.toml.example` has the same). Remove the leading `# `, edit it and restart the studio to use it.
  **API key**: online services usually need a key. Do not write the key itself into `studio.local.toml`; give it one of these ways (the key never appears on the page or in the supervisor's answers):
  - `api_key_env = "<variable name>"` (recommended): put the key in that environment variable. On Windows run `setx CLOUD_LLM_API_KEY "<key>"`, then start `run.bat` again from a newly opened window (the agent is started by the supervisor and inherits its environment). On Linux, `export CLOUD_LLM_API_KEY=<key>` in the shell that runs `run.sh`.
  - `api_key_file = "<file>"`: a file with just the key on one line (for example `~/.yuzu-keys/cloud.key`; keep it outside the studio folder).
  - With neither, `YUZU_AGENT_API_KEY` is used if set; otherwise no key is sent (fine for your own llama-server).
  If the key's environment variable or file is missing, that API is greyed out in "LLM to use" with the reason. A wrong key shows "LLM HTTP 401. The API key is missing or wrong" in the reply.
- LLM: by default it shares the supervisor's bundled LLM (`[llm]`) via `provider = "studio"` — the supervisor starts the LLM whenever the agent needs it. **The agent's baseline LLM is Gemma 4 26B A4B** (thinking on; experts live in RAM, so it runs on an 8GB-class GPU). When installing the agent, setup recommends a model from RAM and VRAM: 30GB+ RAM → 26B A4B, 8GB-class VRAM with 23GB+ RAM → 12B, otherwise E4B.
  When degraded (E4B / 12B), a request that needs several steps at once ("continue this video" = last frame to an image, then generate from it) may not be assembled. **Ask one step at a time** ("save the last frame of this video as an image" then "continue from this image") and it works; when it cannot assemble the steps, the agent says so. No phrase-specific shortcuts are added on purpose (they would make the agent usable only by its author). Finished work left in the chat can also make it treat the next, different request as "already done", so **start a different task in a new chat** (a notice says so once after a job finishes; "Send in a new chat" next to the input box carries your text over).
  With less than 30GB RAM the agent **runs degraded on Gemma 4 E4B (or 12B)**: only the 26 production tools are offered to the LLM (`[agent] tools = auto`; with all 43, E4B writes the call as prose and never makes it), the LLM's visual verdicts are advisory, single images are not reviewed automatically, and review records are coarser (4 of 8 scenes). A whole production (analysis → production → review on completion → redoing one scene → re-check) still gets through (measured 2026-12-03 on 16GB RAM). The agent's bottom-left panel says "verdicts advisory" in degraded mode.
  To use your own LLM (another llama-server, or an external OpenAI-compatible API), set `provider = "openai"` and the endpoint under `[agent]` in `studio.local.toml`.
  The review needs a model that accepts image input; Gemma 4 26B A4B (IQ3_S, 8GB-VRAM tier, thinking on) was validated (see `creator_agent/docs/`).
- Boundary with the studio: the agent drives the studio **only through the MCP tools** (`agent/server.py`, 31 tools) since v2.5.1 — the same door that external AIs such as Claude Code use, with no side channel reserved for the bundled agent. Its only direct HTTP calls to the supervisor are the LLM's door — `POST /api/agent/llm/ensure` (wakes the bundled LLM and returns the endpoint; `/api/llm/ensure` with an older supervisor) — and `GET /api/agent/llms` / `PUT /api/agent/llm` for the switch on the page (none of them is a studio operation). Even browser attachments are first saved under `outputs/agent/inbox/` and then handed to the studio with the MCP `upload_media`.
- The production memo is split into a **record** and an **LLM summary** (v2.5.1). The record is written by code from facts: the stage (planning → trial → production → review → revision), the user's requests verbatim (last 8), attached materials, the last problem. The summary is written by the LLM via `update_production`: purpose, world, character, settings, decisions, things to avoid, next step. The LLM cannot write record keys (they are silently dropped), so even when the summary drifts, the record still shows what was asked.
- To point at a gallery item, use words ("the latest image", "the cherry tree from before"), the media id, or paste the link copied from a media card's file name on the page (`/media/…`) into your message (v2.5.8): the agent resolves it to the studio media id for the LLM (a "link resolved" notice appears).
- Conversations and previews live in `outputs/agent/`. Port: `[components.agent] port` (default 8710).

### Using it from Claude Code and other AI agents (MCP)

Apart from the creator agent above, AI agents such as Claude Code and Claude Desktop can drive the studio through the same MCP tools. `setup --agent` is not needed. One-time setup:

1. Run `.venv/bin/python agent/mcp_server.py --setup` in the studio folder (Windows: `.venv\Scripts\python.exe agent\mcp_server.py --setup`). It prints the steps with this PC's paths filled in.
2. If it says the MCP package (`mcp`) is "not installed", install it with the printed command (PCs with the creator agent already have it).
3. For Claude Code, run the printed `claude mcp add -s user yuzu-studio -- …` line once; it works in conversations started after that. For Claude Desktop, put the printed config into the settings file and restart the app.

Start the studio before using it. Checking the person (`check_character`) needs the face-check tool below. More in "Using it from an AI agent (optional)" in the [README](../README.en.md) and in [agent/README.en.md](../agent/README.en.md).

### Face check (optional tool)

Checks whether each scene of a music video / short video shows the same person as the reference image, using **face-embedding distance
(insightface ArcFace)** instead of eyesight. An AI agent judging by eye is unreliable (it once called a flower photo and a woman's frames "the
same person"), so the numbers decide. With the tool installed it works in three places:

- **Gate before starting**: when you start a music video / short video and no face is detected in the reference person image, the studio asks
  "No face was detected… Use this image as the person anyway?" (stops a ten-minute render with a non-person reference). Anime styles and back views may
  not be detected, so answer yes for a real character (API: `face_check: false`, MCP: `ignore_face_check: true`).
- **Scene labels**: when a project completes, every scene is checked automatically and its row gets a **same / different / uncertain / no face /
  no face in reference** badge (hover for the maximum similarity). The **Face check** button on the project panel re-runs it at any time. A retried
  scene or a newly selected take loses its badge until the next check.
- **Agents**: `check_character` returns the same numbers (API `POST /api/mv/<project>/facecheck`, also `/api/short/...`).

- Install: `.\setup.bat --only facecheck` (Linux: `./setup.sh --only facecheck`). Puts insightface, onnxruntime and OpenCV (about 150MB) in
  `components/facecheck/.venv`; the model (buffalo_l, about 280MB) is downloaded into `components/facecheck/models` on the first check. Runs on the CPU.
  On Windows, building insightface may need the C++ build tools; if it will not install, point `[facecheck] python` in `studio.local.toml` at a Python that has insightface.
- Result per scene: `sim_max` (highest cosine similarity over the frames) and a verdict — `same` (>= 0.45) / `different` (<= 0.25) / `uncertain` /
  `no_face` (no face in the frames) / `no_reference_face` (the reference image has no face). Six frames per scene, a few seconds each.
- Measured (2026-12-02): scenes with the same person score 0.60–0.91, scenes with a different person −0.05–0.16 (below the 0.25 threshold), and a non-person reference gives `no_reference_face`. Profiles and small faces score lower, so read the maximum, not the mean.

### Retrying individual scenes

Each scene row shows the time, length, a **Vocal** (歌唱) or **Instrumental** (器楽) badge, state (**Waiting** (待機) / **Generating** (生成中) / **Done** (完了) / **Failed**), seed, generation time, and peak VRAM.

- **Retry** (やり直す): remakes it with a different seed. (In a short video, a scene without people that has the **Sideways?** badge also gets a new prompt; see the [short video plan](#short-video-plan).)
- **Compare takes**: preview an earlier result and restore it with **Use this take**. This works for both MV and short projects. Saved takes stay in the project folder.
- **Edit prompt** (プロンプトを編集): edit the direction text passed to H3 and the seed, then **Retry with this** (この内容でやり直す). **Close** (閉じる) backs out.
- When all scenes are done, it re-assembles automatically. The previous music video stays in the gallery.
- **Re-assemble**: rejoins the current clips into a new music video. Before re-assembling, the video shows "This is an old version. Re-assemble to update it." (古い版です。結合し直すと更新されます)

### Tips

- **Use a character image with a plain background and no props.** Background, props, and lighting get into every scene.
- Write the place and mood in **Song concept** ("a seaside town, a summer evening, bicycles", etc.).
- State clearly what you don't want (microphones, stages, subtitles, etc.).
- Start with a 30-second song at **Fast** or **Low VRAM**, then raise the quality if you like it.
- **Retry** only the scenes you don't like. It's faster than remaking everything.
- **If a wide scene comes out rotated 90° in a vertical (9:16, 4:5) video, change how the direction is written.** Asked for a wide view, a panorama or a skyline on a tall canvas, H3 sometimes draws a landscape picture turned sideways (experiment of 2026-12-01, [docs/portrait-rotation-20261201.md](portrait-rotation-20261201.md)).
  Write the direction as a tall composition: what is in the foreground, what rises behind and above it, and the sky or ceiling in the upper part ("looking down the street into the distance", "the sea beyond the end of the pier", "looking up").
  Do not write "not rotated" or "not sideways" (it rotates even when negated; H3 has no negative prompt), and avoid spatial phrases like "centered horizontally" or "above and behind" (the supervisor removed them from its own prefix).

### Time estimates

| GPU | Conditions | Time |
|---|---|---|
| RTX A4000 (16GB) | Landscape, Fast, 30-second song (5 scenes) | About 17 minutes (about 3–3.5 minutes per scene) |

Time grows in proportion to song length (about 1 hour 40 minutes for a 3-minute song). Standard and High take longer. On big GPUs (RTX PRO 6000 or 5090) it's a fraction of that.

## Short Video tab

Makes a short video with a story from story text. It works like the Music Video tab (preparation → direction → per-scene generation → assembly) and uses only MiniMax-H3. Song-only videos use the same vocal separation as music videos, so only in that case you need the same tools (installed by setup by default; otherwise an **Install tools** button appears).

### Short video plan

Press **Plan it for me** above the story and write something like "a lonely robot grows a flower, vertical, 1 minute". You get a story, aspect ratio, length, style, and quality levels with **the expected time of the whole video**.

- If you ask for a narration, or tick **Also write a narration**, the AI also writes one that fits the requested length after you use the plan (up to about 2 minutes; add to it for more). Pick a voice before you start. The final length is set by the reading.
- With a narration, **Generate with this plan** waits until it is written and then starts. It uses the voice selected in the voice field (your last choice, or the first in the list) and shows its name below the button. Press **Undo** while waiting to stop it from starting.
- If a song or a narration is already in place, it decides the length, so the length cannot be changed.
- The length starts at 30 seconds. For shorter clips, use the Video tab.
- **Check the result after generating** (shown for portrait only, on at first): looks for scenes lying on their side when the project is finished, as in the [music video plan](#music-video-plan). Portrait scenes of rooms and towns without people easily end up on their side.
  - For a scene without people that has the **Sideways?** badge, **Retry** also rewrites the prompt: instead of the wide scenery, it becomes a close view of one thing in that place (the bow of a boat, a street lamp, a chair). If the new one gets the badge again, press it once more to get another thing. Remaking the same wide scenery hardly ever fixes it.
  - The earlier video stays under **Compare takes**, and **Use this take** brings it back together with its prompt. You can read and change the new prompt with **Edit prompt**. When you write a prompt yourself and press **Retry with this**, it is not rewritten.

Portrait scenes without people that show the sea, a harbor, a lake, a river or another waterside are written as such a close view of one thing from the start, because wide waterside scenery in portrait nearly always ends up on its side. Other scenes keep the wide view. To show wide water, choose landscape (16:9) or square.

### Three kinds of timeline

What you put in decides the video's length and how scenes are cut.

| Input | Length | How scenes are cut | Scene audio |
|---|---|---|---|
| With narration + a person image (song optional) | Length of the speech | Grouped into 5–10 seconds at sentence breaks | The character lip-syncs to the speech. The song plays underneath as background music |
| With narration, no person image (voice-over) | Length of the speech | Same | An off-screen voice. Scenery scenes are made silent; the speech (+ the song as background music) is laid on at assembly |
| Song only | Length of the song | Same as music videos (separate vocals, cut at silences, breaths, and bars) | Made without passing audio; replaced by the song during assembly |
| Neither | The length you set | The LLM divides the story into 5–10 second scenes | The sound H3 makes (ambience, sound effects) is kept as is |

The length field appears or disappears and the hint (such as "Length: song length (1:30)" (長さ: 曲の長さ(1:30))) changes automatically to match your inputs.

### Inputs

- **Story / visual idea** (物語・映像のイメージ): what to show. Required when there's no song and no narration (the hint becomes "Required: with no song or narration, this is the basis" (必須: 曲もセリフも無いので、これが元になります)). Optional otherwise.
- **Song** (optional): a song from the Music tab, the gallery, or an audio file from your PC. With narration, "With narration, the song plays underneath as background music" (セリフがあるので、曲は BGM として下に敷きます) appears.
- **Narration** (セリフ・ナレーション) (optional): if present, it's read aloud with AivisSpeech. With a person image the character lip-syncs to it; without one it plays as an off-screen voice-over over the scenery. Left empty, the video has no narration.
  - **📝 From story** (📝 物語から作る): the bundled LLM drafts narration from the story text (it also uses the song's content if there is one). About 20–60 seconds on CPU. Check and edit it before making the video.
- **Voice**: required when there's narration. The list loads when you enter narration (AivisSpeech is started if it's stopped). It carries over the voice chosen in the Video tab's text-to-speech.
- **Burn in narration captions (subtitles)** (セリフのテロップ(字幕)を焼き込む): burns white captions at the bottom of the screen (a little higher for portrait), timed to the speech. An SRT with the same content is also saved next to the final video (for subtitles on video sites). Does nothing in projects without narration.
- **Reference images** (参照画像) (0–4): choose a **Role** (役割) for each.
  - **Scenery / object** (景色・物): a reference for scenes showing that place or object. Dropped images start with this role.
  - **Person** (人物): appears as the same person in every scene. **One at most** (multiple cast members aren't supported). Switch a person image's role to Person (so a landscape is never made to lip-sync).
- **Character description**: appears when you add a person image. As in music videos, if empty the image's prompt is used, or the image is looked at. The prompt of an image made with the Image tab edit is an edit instruction (such as "extend the surroundings"), so it is not used (the image is looked at instead); the Music Video tab does the same. **🔍 From image** works the same as in music videos.
- **Length (s)** (長さ(秒)): shown only when there's no song and no narration. 30 seconds or more, up to 3600 seconds (1 hour). Default 60 seconds.
- **Aspect** / **Quality** / **Background text** / **Min scene length (s)** / **Max scene length (s)** / **Seed**: same as music videos (see the tables in "[Music Video tab](#music-video-tab)"). Subtitles and captions are never drawn by the model (burned-in captions are separate).
- **Final audio** (最終の音声): **Auto** / **No audio (video only)** (音声なし(映像だけ)).
  - Auto: with narration, the speech (the song mixed in quietly and cut to the speech length; a short song isn't looped); with only a song, the song; with neither, H3's sound.
  - No audio: a video-only MP4. For people who want to add sound in another tool.

### Visual style

Same as the Music Video tab. A **Visual style** keeps every scene's direction in that style; if there is at least one reference image (person or scenery), the form that keeps the references' look is used. A note appears under the story box.

### Rules for the person and narration

- **Narration without a person image** becomes an **off-screen voice-over**. "There is no person image, so the narration plays as an off-screen voice over the scenery. To lip-sync, add an image with the role "Person"" (人物の画像が無いので、ナレーション(画面の外の声)として景色に載せます…) appears.
  - Length and scene cuts are the same as with lip-sync (speech length, sentence breaks).
  - Scenes use the scenery / object images as references (or none) and are made silent with the scene length given. The direction follows the narration sentences and shows no people.
  - The speech is laid on at assembly (mixed with the song as background music if there is one). Captions and SRT work the same.
- With a person image, the speech runs through the whole video, so **scenes without the person (scenery only) can't be made**.

### Length warning

- If the expected length exceeds 5 minutes, a warning appears before making it (it doesn't stop you). Example: "Over 5 minutes. At about 3.5 minutes per scene on an A4000 at Fast → about 2.3 hours." (5 分を超えます。A4000 の高速で 1 シーン約 3.5 分 → 約 2.3 時間)
- The narration length isn't known until the speech is made, so the warning is an estimate from the character count.

### Making it

1. Write the story (or add a song, narration, and reference images).
2. Choose the aspect, quality, and final audio.
3. **Make short video**. The project view appears at the top right.

To start a different video from scratch, press **Clear inputs** next to the make button (see [Clear inputs](#clear-inputs)). It removes the story, song, lines, reference images and character description, and puts the other fields back to their first values.

Inside, it runs in this order: **audio preparation** (make the speech and split it by sentence / separate and split the song) → **scene division** (only when there's neither) → **writing direction** (the plot and per-scene direction) → **scene generation** → **assembly**.

### The project view

Same as the Music Video tab. Pause / Resume / Cancel, per-scene **Retry** and **Edit prompt**, **Re-assemble**, and **Delete** are available. Short videos also have:

- At the top: "Timeline: narration / song / set length" (時間軸: セリフ / 曲 / 指定の長さ), "Final audio", and "Captions on" (テロップあり).
- Scene rows show the **Place** (場所), **Narration** (or **Scene** (場面)), and the **References** used (such as "1: Person"). Narration scenes have a **Narration** badge.
- Next to **Re-assemble** there's an **Audio: Auto** / **Audio: No audio** choice and a **Captions** (テロップ) checkbox (narration projects only). Change them and re-assemble (the previous video stays in the gallery).
- **Upscale** (拡大) under the final video makes it 2–4× larger with AI (see [Upscaling from the gallery](#upscaling-from-the-gallery)). This happens in the Video tab; **Back to Short Video** (ショート動画に戻る) there brings you back.
- With captions, an **SRT** link appears under the final video.
- The finished video is `outputs/video/short_<ID>.mp4` (`_2`, `_3`… after re-assembly).

### Tips

- Write the story as short sentences listing scenes in time order, like "A lighthouse at dawn, fishermen returning to port, a bustling market, the sun sinking into the evening sea."
- If you don't want any people, write "No people appear" in the story.
- As with music videos, a person image with a **plain background and no props** is recommended. H3 carries the image's night lighting or microphone into every scene.
- Write what you don't want in the story. Examples: "No microphones or stages", "Don't sing. Speak quietly."
- **The dialogue field decides the spoken language.** With narration text, the mouth is synced to AivisSpeech's Japanese voice, so the language and the voice are fixed.
  With an empty dialogue field and only a story, H3 picks the voice and the language itself. This is a general property of MiniMax-H3: it leans towards
  Chinese and English, which dominate its training data, and the language can change with the setting (vertical drama, school story, period piece ...).
  To get Japanese, or to keep one language throughout, write dialogue even if it is short (the same reason the Video tab says to make a voice and use it as a
  reference for clear speech). Conversely, if you want a Chinese or English drama feel, writing the story in that language pushes H3 that way.
- Longer videos take more time. Try 30–60 seconds at Fast first.
- **If a wide scenery shot comes out rotated 90° in a vertical video**, see the vertical-composition note in the Music Video tab's Tips (scenery-only scenes are the most prone; write the story and directions tall: "down the street into the distance", "the sea beyond the pier").

### Time estimates

| GPU | Conditions | Time |
|---|---|---|
| RTX A4000 (16GB) | Fast | About 3.5 minutes per scene. About 2.3 hours for a 5-minute video (about 40 scenes), about 4.7 hours for 10 minutes |
| RTX PRO 6000 (shared, H3 allocation 24GiB) | Landscape, Standard, no references | About 55 seconds per scene. About 9 minutes for 60 seconds (8 scenes) |

Time grows in proportion to the number of scenes.

## Edit tab

Simple editing of videos, images, and songs from the gallery: join, cut ranges, insert in the middle, change colors, change the cuts between clips, and replace the music.

- **The original videos are never changed** (non-destructive). An edit is just settings — "which part of which clip, in what order, with which effects" — and the result is rebuilt with ffmpeg (CPU).
- **No GPU and no engines needed.** You can use it while music videos or videos are generating.
- There are no presets or samples (every edit depends on its material).

### Edit projects

- Choose an **Edit project** (編集プロジェクト) in the picker at the top.
- **New** (新規): you're asked for a name (empty means "Untitled" (無題)).
- **Rename** / **Delete**: apply to the selected project. Deleting it leaves exported videos and the original clips in the gallery.
- The history at the bottom right shows edit project cards (length, number of clips). Click to open; × to delete.
- The last project you had open opens again next time.

### Clips

- Drop videos and images onto the **Clips** (クリップ) field (outputs from the Video, Music Video, and Short Video tabs, the gallery, or PC files). **They're added to the end.** Several at once is fine.
- You can also open the **Gallery** at the bottom right and **just click** a video or image to add it to the end (clicking a song puts it into **Audio**). The gallery stays open, so you can keep picking. In the Edit tab, the preview stays visible while the gallery is open.
- Each row:
  - Thumbnail (click to play from that position), name, length ("4.5 s (original 10 s)" (4.5 秒(元 10 秒))).
  - Videos have **in** / **out** (the part of the original video to use, in the original video's seconds). Images have **Seconds** (秒数) (3 seconds when dropped).
  - Reorder with **▲** / **▼**, remove with **×** (the original video remains).
- Output dimensions and frame rate follow **the first clip** (1024×576 at 24fps if there are only images). Videos and images of other sizes are scaled down and letterboxed with black.

### Range

The range is the span that operations apply to. **It's measured in plain joined time** (the time before crossfades shorten it). "Total N s (joined length)" (全体 N 秒(つないだだけの長さ)) appears next to the fields.

- Type seconds into **Start** (開始) / **End** (終了) (arrow keys also work; up to 3 decimal places).
- **Set start** (ここから) / **Set end** (ここまで): play the preview, stop at the position you want, and press to put that position into start or end. Positions from the preview are automatically corrected for crossfades.
- **Whole** (全体): from 0 to the end.
- **Clear** (クリア): clears start and end (no range).
- The same **Set start** / **Set end** / **Clear** buttons are also right under the preview on the right. The current range is shown as "Range a–b s" (区間 a〜b 秒) and overlaid on the timeline as a blue band.

### Buttons under the preview

- Playback position ("Position 0:12.3 / 0:30.0 (project 13.5 s)" (再生位置 0:12.3 / 0:30.0(プロジェクトの 13.5 秒))).
- **◀ 1 frame** (◀ 1 コマ) / **1 frame ▶** (1 コマ ▶): pause, then step one frame at a time.
- **Set start** / **Set end** / **Clear**: same as the range fields on the left.
- **Grab this frame** (このコマを画像に): turns the frame at the paused position into a PNG at the original resolution, taken from the original video, and adds it to the gallery (images). Looks and other effects aren't applied. You can use it directly as a reference in the Image tab or as an insert in Edit. Press it after the preview is ready.
- Clicking the timeline (one band per clip) plays from that position. Effect bands and cut markers are shown on it too.

### Operations

- **Delete range** (区間を削除): cuts out start–end and joins what's before and after. Clips overlapping the range are split at those positions and replaced.
- **Insert at position** (位置に挿入): drop a video or image onto the insert field and press **Insert at position**. It goes in at the **Start** position (a clip there is split). Images go in for **Image seconds** (画像の秒数) (0.5–60 seconds, default 3).

### Looks and Adjust

- **Looks** (色調) (pick a look): **Monochrome** (モノクロ) / **Sepia** (セピア) / **Warm** (暖色) / **Cool** (寒色) / **Faded film** (フィルム風(退色)) / **Vignette** (周辺を暗く) / **Invert colors** (色を反転) / **Blur** (ぼかし).
- **Adjust** (調整) (set a value): **Saturation** (彩度) (0–3, 1 = unchanged) / **Contrast** (コントラスト) (0–3, 1 = unchanged) / **Brightness** (明るさ) (-1 to 1, 0 = unchanged). Set the value with the slider.
- Both use **Apply to range** (区間に適用) or **Apply to all** (全体に適用). You can stack as many as you like.

### Range effects

These act from the start to the end of the range (outside the range stays as is). A range is required. Add them with **Apply to range**.

| Effect | What it does |
|---|---|
| Fade to black / Fade from black | Within the range, fades down to black / up from black |
| Black | Solid black for the range |
| Fade to white / Fade from white | To white / from white |
| Zoom in / Zoom out | Moves toward / away from the center at 1.05–2× |
| Pan right / Pan left / Pan down / Pan up | Scales up by the zoom factor and moves the visible window from one edge to the other |
| Zoom in and pan right / Zoom in and pan left | Moves sideways while zooming in |

- Zoom and pan are good for animating inserted stills (Ken Burns). The zoom slider appears only when a zoom or pan is selected.
- For stills that came in letterboxed (a square image in a landscape video, for example), set the zoom high enough to hide the black bars (1.75× or more for a square image in landscape 16:9).
- To separate with black, line up "Fade to black" → "Black" → "Fade from black".

### Applied looks, adjustments, and range effects

A list of what you've applied (type, value, and range, or "All"). Remove with **×**. When you delete a range, effect ranges shrink by the amount cut.

### Transitions

- With two or more clips, a row appears for each cut ("1 → 2"). **Cut** (カット) / **Crossfade** (クロスフェード) / **Dip to black** (黒を挟む), and a duration (0.5–2 seconds).
- The duration is reduced to at most **half the shorter of the two clips**. Both must be at least 1 second long.
- **Apply to cuts in range** (区間の境目に適用): applies the chosen transition to every cut inside the selected range, with the range's length (rounded to 0.5–2 seconds) as the duration. If the range doesn't cross a cut, "There are no cuts in the range" (区間の中に境目がありません) appears.
- Points split by deleting a range or inserting become cuts.
- Crossfade and Dip to black overlap the clips by their duration, so the export is shorter than the plain joined length.

### Fade in / out

**Fade in at start (s)** (先頭フェードイン(秒)) and **Fade out at end (s)** (末尾フェードアウト(秒)). 0 means none. Together they can be at most the export length.

### Audio

- **Original audio** (元の音) / **Replace with song** (曲に差し替え) / **Original audio + song** (元の音 + 曲) (the song is mixed at -14dB) / **No audio** (音なし).
- Drop **a song from the Music tab, the gallery, or an audio file from your PC** onto the field below. Dropping one switches Original audio or No audio to "Replace with song".
- The song is used from the start and cut to the video length. If you choose "Replace with song" without a song, you're prompted to drop one first.

### Undo / Redo

- Each operation is one step (up to 100 steps). Undo still works after restarting the supervisor.
- When you undo, if a preview of that state still exists, it's shown without rebuilding.

### Clear edit

- **Clear edit** (編集をクリア) at the bottom removes all clips, transitions, fades, effects and the song from the open edit project. It first asks whether you really want to empty it, and clears only on **OK**.
- The project and its name stay. It counts as one operation, so **Undo** brings everything back. Exported videos and the original clips stay in the gallery.
- It is disabled when the project is already empty and while exporting.

### Preview

- After every operation, the **preview** (a light MP4, 480 on the short side) is rebuilt automatically. While it builds, the video is blurred and progress is shown.
- If you keep operating, the half-built preview is cancelled and a new one starts.
- If "**The preview is out of date**" (プレビューは古い版です) appears, press **Rebuild** (作り直す).

### Export

- **Export** makes an MP4 at the original resolution: `outputs/video/edit_<ID>.mp4` (`_2`… from the second time). It appears in the gallery.
- Long videos take a few minutes (progress is shown). It runs separately from the preview.
- The exported video can be viewed under **Last exported video** (最後に書き出した動画) below the preview, and **Save** gets it onto your computer. You can also drag it to other tabs' input fields.

### Upscale (AI)

Only at export, the resolution can be raised with AI (it doesn't apply while editing or to the preview; the source videos are unchanged). At the bottom of the left pane, under **Upscale (AI)** (拡大(AI アップスケール)), pick a **Size** (original / 2× / 3× / 4×) and a **Method**, then press **Export**. The note under the fields shows the export size ("1024×576 → 2048×1152") and the method that will be used. Progress appears inside the export progress as "拡大しています(… ×2) 37%" (upscaling).

| Method | Good for | Requirements |
|---|---|---|
| **Real-ESRGAN (anime)** | Crisp lines. Best for anime and illustration styles. On realistic footage it can flatten textures | Any GPU. A few tens of seconds for a 5-second clip |
| **RTX Video Super Resolution** | Fast and faithful to the source. Good for realistic footage | NVIDIA RTX 20 series or newer with driver 570 or later. Proprietary NVIDIA software, so the studio doesn't bundle it (you agree to NVIDIA's terms and install it from PyPI) |
| **SeedVR2 (high quality, slow)** | A diffusion model that draws in fine detail (skin, hair, fur, fabric). The best-looking result, for realistic and anime styles alike. Fine patterns can shimmer slightly | An NVIDIA GPU (RTX 20 / GTX 16 series or newer, 6GB VRAM or more). Slow (see the estimate below). Downloads about 7GB and uses about 11GB of disk |
| **RelayVSR (video only, high quality, 2×)** | Draws in fine detail while looking at neighbouring frames, with a selectable strength. Not for images, and 2× only | NVIDIA RTX 30 series or newer with 8GB VRAM or more. Slow (see the estimate below). Downloads about 13GB; needs up to about 24GB of disk while installing and about 12GB afterwards |

- **Recommended (auto)** (おすすめ(自動)): picks an installed, usable method automatically (RTX Video Super Resolution when both work). The note tells you which one. SeedVR2 and RelayVSR are slow, so auto never picks them (choose them under **Method**).
- **Install** (入れる): no method is installed at first. Below the fields, each missing method is listed with an **Install** button, which starts the same install setup would do, in the background (progress shows right there; for RTX Video Super Resolution you're first asked to agree to NVIDIA's terms). From the command line: `.\setup.bat --only upscale-realesrgan` / `.\setup.bat --only upscale-rtxvsr --accept-nvidia-license` / `.\setup.bat --only upscale-seedvr2` / `.\setup.bat --only upscale-relayvsr` (Linux: `./setup.sh --only ...`). The tools live in `components/upscale/` (`[upscale] tools_dir`).
- **The long edge is limited to 3840px** (`[upscale] max_edge`). If the chosen size would exceed it, the note says so and Export is disabled (pick a smaller size).
- Both the upscaled video and **the original-size video** are added to the gallery (the upscaled one carries a tag such as "×2 Real-ESRGAN (anime)").
- While a GPU generation (image, video, music video, short video) is running, upscaling waits for the GPU; the other edit operations and the preview don't wait. While an upscale runs, GPU generation waits in turn (upscales run one at a time). SeedVR2 uses a lot of GPU memory, so before it starts, the engine on the GPU and the bundled LLM are taken off (they load again when next needed).
- **Recommended workflow**: make several versions at a small size (low VRAM / fast), compare them, join only the good takes in the Edit tab, and **upscale just that one export**. Far faster than generating everything large.
- **How long SeedVR2 takes**: a 5-second clip at 2× (512² → 1024², 124 frames) takes about 1 minute on an RTX PRO 5000 (48GB). On smaller GPUs it processes fewer frames at a time and moves parts of the model to system RAM to fit the free GPU memory, so it takes several to over ten times longer (tens of minutes for a 5-second clip on a 6GB-class GPU). Use it for the one video you want to finish, at a time you can leave it running (overnight, for example).
- **When to use RelayVSR**: it works on videos only, at 2× only. **Detail strength** (細部の強さ) sets how much detail is drawn in (subtle 0.4 / standard 0.6 / strong 0.8 / maximum 1). Stronger settings look crisper but move further from the source (lower it if skin or hair looks redrawn).
- **How long RelayVSR takes** (measured, a 5-second, 124-frame clip at 2×):

  | GPU | 768×448 | 768×768 | 1344×768 |
  |---|---|---|---|
  | RTX 4060 Laptop 8GB (16GB system RAM) | about 2 min 15 s | about 3 min 35 s | not possible |
  | RTX 3060 12GB | about 1 min 35 s | about 2 min 40 s | about 4 min 30 s |
  | RTX 4060 Ti 16GB | about 1 min 10 s | about 2 min | about 3 min 20 s |

  The time grows roughly in proportion to the length of the video. Weights that don't fit in GPU memory are kept in system RAM, so sizes that need more than is free are refused with the reason before anything starts (close other apps or use a smaller video). Upscaling 768×768 on an 8GB GPU needs about 7.5GB of free system RAM. As with SeedVR2, the engine on the GPU and the bundled LLM are taken off first.

#### Upscaling from the gallery

You can also upscale a finished video or image on its own, without joining anything in the Edit tab.

1. Show the video or image in the output area of the Image or Video tab (click it in History, or in the **Gallery**). For a **finished music video or short video**, press **Upscale** (拡大) under it: the studio moves to the Video tab and opens it there with the panel of step 2. **Back to Music Video** (MV に戻る) or **Back to Short Video** (ショート動画に戻る) above the panel returns you to the original tab (upscaling continues if you go back while it is running).
2. Press **Upscale** (拡大) below it; a small panel opens underneath. Pick a **Size** (2× / 3× / 4×) and a **Method** (the choice is shared with the Edit tab's field above and remembered). The note shows the upscaled size ("1344×768 → 2688×1536") and the method that will be used.
3. Press **Start upscaling** (拡大する). Progress appears in the panel as "拡大中: (source file name) …" (upscaling); **Cancel** (中止) stops it. If you open another output meanwhile, the upscaling keeps going and its progress stays visible.
4. When it finishes, the result is added to the gallery (and that tab's history) as a **new output** and opens in the output area: videos become MP4, images PNG. **The original video or image stays as it is.** The upscaled one carries a tag such as "×2 Real-ESRGAN (anime)".

- While an image is shown, the video-only RelayVSR is not listed under **Method**.
- Images are written as **PNG**; **transparency (alpha) is not kept**.
- The long-edge limit (3840px) and the **Install** buttons for missing methods work as above. **Start upscaling** is disabled when the size exceeds the limit or the method can't be used.
- Only videos and images can be upscaled (**Upscale** doesn't appear for songs). One upscaling runs at a time.
- If it fails, the panel shows "失敗: (reason)" (Failed) until you press **Start upscaling** again or close the panel.

### Fine print

- All times are measured in **plain joined time** (before transitions shorten it).
- **No fragments shorter than 0.1 seconds are created.** If deleting a range or inserting would leave a shorter piece, that piece is discarded. Inserts within 0.1 seconds of a cut snap to the cut.
- Videos, images, and songs used by an edit project can't be deleted from the gallery.
- Not supported: typing subtitles, speed changes, picture-in-picture, fine volume control, keyframes, a mouse-draggable timeline.

### Example: joining your videos into one

1. Make "Compilation" with **New**.
2. Open the gallery and click the finished music videos and short videos in order.
3. Set the cuts to **Crossfade**, 1 second.
4. Set **Audio** to "Replace with song" and drop in a song from the Music tab.
5. Set **Fade out at end (s)** to 2.
6. Check the preview, then **Export**.

## Samples and presets

### Samples

Pressing **Samples** in the Music Video or Short Video tab lists the built-in examples (`samples/<id>/`). Each card shows the finished video (playable on the spot), a description, and the material used.

| Sample | Tab | Contents |
|---|---|---|
| A day in the harbor town (no song, no narration) (港町の一日(曲もセリフも無し)) | Short Video | 60 seconds, 8 scenes, from story text only. No reference images; H3's ambient sound kept as is. Landscape, Standard |
| Singing on a starry night (lip-sync music video) (星降る夜に歌う(リップシンク MV)) | Music Video | From a J-POP song (30 seconds) made in the Music tab and one character image. 5 scenes, singing sections lip-synced. Landscape, Fast |

![A day in the harbor town (first 14 seconds)](img/short-harbor-day.gif)

![Singing on a starry night (first 14 seconds)](img/mv-starry-night.gif)

- **Load** sets the input fields (story, character description, song concept, aspect, quality, length, etc.) and the material (reference images, song) to match the example. **It doesn't generate.** Check it and press **Make short video** / **Make music video** to make it under the same conditions.
- Your current song, reference images, story, narration, and character description are replaced by the example's.
- The material (images, songs) is copied **into the gallery only once** when loaded (`outputs/samples/<id>/`). Loading again doesn't add more. If you delete it and load again, it's added again.
- The sample videos, images, and songs are CC0 (free to use). The sample materials were generated by the author with the engines themselves (the image with MiniMax-H3-Image, the song with ACE-Step, the videos with MiniMax-H3).

### Presets

Named saves of input values (prompt, size, seconds, STEP, model, genre, etc.). Available in the Image, Video, Music, Music Video, and Short Video tabs.

- Picking one fills the input fields (it doesn't generate). Values that can't be applied (a model that isn't loaded, a voice not on this PC, etc.) are skipped and reported as "Items left unchanged" (そのままにした項目).
- Text fields (prompt, theme, lyrics, etc.) are replaced only if the preset's text isn't empty (so a size-only preset doesn't erase text you're writing). The music caption alone is applied even when empty.
- Dropped material (reference images, frames, songs, character images) and the text-to-speech fields aren't included. For short videos, story, narration, and character description aren't included either. For music videos, the character description and song concept are included only if you wrote them yourself.

### Built-in presets

| Tab | Presets |
|---|---|
| Image | Anime illustration / Photo-like / Watercolor / Portrait 9:16 for social media / Quick draft (2 steps) / Faster (3 steps) |
| Video | Portrait short 9:16 5 s / Landscape 16:9 MV style 10 s / Square social 5 s / Light trial (for 6GB) / Singing Ref2VA + Vocal Lock |
| Music | J-POP ballad / Driving anime song (90 s) / City pop / Lo-fi instrumental for working / Auto: bittersweet ballad |
| Music Video | YouTube landscape 16:9 Standard / YouTube landscape 16:9 Fast / TikTok・Reels portrait 9:16 Fast / Instagram square 1:1 Standard / Instagram feed portrait 4:5 Standard / High quality landscape 16:9 (24GB or more) |
| Short Video | YouTube landscape 16:9 Standard / Portrait 9:16 Fast (TikTok・Reels・Shorts) / Square 1:1 Standard / Video only (no audio) landscape 16:9 / Long 3 min landscape 16:9 Fast |

Built-in presets can't be changed. To adjust one, pick it, duplicate it with **Save as**, and edit the copy.

### Making your own presets

1. Set the input fields the way you like.
2. Press **Save as**, enter a name, and press **OK**. If the name already exists, a number is added, like "Name (2)".
3. After changes, keep that preset selected and press **Save** (overwrites; you'll be asked to confirm).
4. **Rename** / **Delete** work only on your own presets.

### Export and import

- **Export**: saves that tab's own presets to a JSON file.
- **Import**: choose an exported JSON. Lets you move presets to another PC. Presets for other tabs in the file become available in those tabs. If even one entry is invalid, nothing is imported (up to 200 entries at a time).

The JSON format:

```json
{"presets": [
  {"tab": "mv", "name": "縦長 9:16 低 VRAM", "values": {"aspect": "9:16", "quality": "low", "min_s": 5, "max_s": 7}}
]}
```

### Adding your own samples

Create a folder `samples/<id>/` (`<id>` uses lowercase letters, digits, `-`, and `_`) and put `sample.json` and the files it uses there. They're read when the supervisor restarts. Samples that can't be read or are missing files are skipped with a warning at startup.

| Key | Contents |
|---|---|
| `id` | Same as the folder name |
| `tab` | `image` / `video` / `music` / `mv` / `short` |
| `title` | Title (required) |
| `description` | Description |
| `values` | Input field values (same format as presets; short videos can also include `story` / `narration` / `character`, music videos `character` / `concept`) |
| `assets` | Array of material. Each item has `role` (`person` / `scenery` / `song`), `kind` (`image` for images, `audio` for songs), `file` (file name in the folder), and optionally `description` and `params` (`prompt` for images; `theme` / `caption` / `genre` / `lyrics` etc. for songs) |
| `video` / `thumb` | File names of the finished video and thumbnail (optional) |
| `made` | Notes on how it was made (GPU, quality, etc.; optional) |
| `license` | License text (optional) |

The quickest way is to copy the built-in `samples/mv-starry-night/sample.json` and edit it.

## Engines and memory

### Reading the engine panel

- **Start**: starts that engine's process.
- **Stop**: stops it. External engines and busy engines can't be stopped.
- **Prepare**: loads it onto the GPU so it's ready to use (unloading others if needed).
- **Log**: opens the latest 100 lines. The same content is in `logs/<name>.log`.
- **Bundled LLM** row: the supervisor's LLM (llama-server). Shows its state (Stopped / Starting / Ready (GPU) / Ready (CPU)) and RAM, with a **Stop** button (disabled while in use; it restarts automatically the next time the LLM is needed).
  **Model** below the row switches between Gemma 4 E4B / 12B / 26B A4B (saved as `[llm] model`; models without weights cannot be picked, install them with `setup --llm-model <name>`). The studio (prompt enhancement, lyrics, reading media) and the creator agent share this one model, so it is the same as switching a bundled model with "LLM to use" on the agent page. Switching stops llama-server; the next use starts it with the new model (tens of seconds). It cannot be switched while in use or starting, and it is hidden when an external llama-server is used. If the creator agent uses a registered API, that API stays as it is (shown next to the selector).
- **External** badge: an engine that was already listening on its port rather than started by the supervisor. The supervisor uses it as is and doesn't stop it. Prompt enhancement may not work with external engines (it works if the supervisor restarts them).

### One engine at a time (under 40GB) vs. several at once (40GB or more)

| Mode | When | Behavior |
|---|---|---|
| One engine at a time (exclusive) | Total VRAM under 40GiB (default) | Only one on the GPU. When another engine is needed, the current one is unloaded and the new one loaded |
| Several at once (share) | Total VRAM 40GiB or more (default) | Each engine gets a VRAM allocation; nothing is unloaded while the total fits. If space runs out, idle engines are unloaded, least recently used first |

- How engines are unloaded: image and video engines are **offloaded** (the model leaves the GPU; the process stays). Music (ACE-Step) has no way to unload, so it's **stopped**.
- Default VRAM allocations: MiniMax-H3 = half of total VRAM (max 48GB), MiniMax-H3-Image = 35% (max 31GB), ACE-Step = 14GB. Change them in `studio.local.toml` (see the appendix).
- You can also force the mode with `[gpu] mode` (`exclusive` / `share` / `auto`).
- Work that doesn't use the GPU (text-to-speech, music video separation, assembly, editing) runs in parallel with GPU generation (up to 2 at once).

### Queueing and "Waiting for the GPU"

- Generations queue per engine (one at a time per engine). They're checked in the order received, and whatever can start, starts.
- Messages in the progress field:
  - "Waiting in queue" (順番を待っています): waiting for the previous job to finish.
  - "Preparing the engine" (エンジンを準備しています): the engine is starting or being swapped in.
  - "Waiting for the GPU (MiniMax-H3 is generating)" (GPU の空きを待っています(MiniMax-H3 が生成中)): another engine is generating and must be unloaded before this one fits. It starts automatically when that finishes. You can also **Cancel**.
- While the head of the queue is waiting for the GPU, later jobs aren't let into that engine (so it doesn't keep getting overtaken).

### Bundled LLM

- A single LLM (Gemma 4 E4B) held by the supervisor, used for prompt enhancement, lyric writing, music video and short video direction, character descriptions from images, and song concepts from songs.
- It loads onto the GPU only as much as fits in the free VRAM next to the engine currently on the GPU (the rest runs on CPU).
- **If asked while the GPU is generating, it answers using the CPU only** (GPU generation isn't interrupted, though the LLM is slower). So you can write lyrics while making a video.
- It's stopped just before GPU generation to give back the VRAM.
- The projector file (mmproj, about 0.56GB) for reading images and audio is downloaded the first time you use "From image" or "From song".

### PCs with 2 or more GPUs

- The supervisor counts VRAM on one GPU only (the first entry of `CUDA_VISIBLE_DEVICES` in its environment, or GPU 0). The top bar shows "GPU in use: 0 <name>" (only with 2 or more GPUs).
- By default (`[gpu] devices = "auto"`) every engine and the bundled LLM get `CUDA_VISIBLE_DEVICES=<that index>` and run on that same GPU. The model preparation in setup runs on it too.
- For another GPU write `devices = "1"` etc., to not pin write `devices = "all"`, in `[gpu]` of `studio.local.toml`. An engine with `CUDA_VISIBLE_DEVICES` in `[components.<name>.env]` keeps that setting.

### Shared GPU memory on Windows

When VRAM overflows, Windows starts using CPU memory in place of GPU memory. It doesn't stop, but it gets extremely slow. If "**VRAM overflowed and is spilling into shared GPU memory (this is extremely slow).**…" (VRAM があふれて共有 GPU メモリに退避しています(極端に遅くなります)。…) appears at the top:

1. Make the aspect, resolution, or size smaller.
2. Close other apps that use the GPU (video playback in the browser, games, other generation tools).
3. Check that **Shared GPU memory** in the usage meters goes down (while a video is being generated, about 2GB of it is the engine's working buffer and stays; that is not overflow).

### Working on small GPUs (6–12GB)

- **Make one kind at a time**: keep working in the same tab and no swapping happens. Make all your images, then the videos, and so on.
- **Set music videos and short videos to "Low VRAM" or "Fast" quality.** 6GB or less: Low VRAM (512 on the long side).
- **Use the "Light and fast (4-bit)" video model**: on a real 6GB card, a whole music video took about 40% less time ([how to choose](#choosing-the-video-model-full-edition-under-28gib-of-vram)).
- **In the Video tab, use 512×512 / 768×512 / 512×768.** Built-in preset **Light trial (for 6GB)** (軽量お試し(6GB 向け)).
- **In the Image tab, use 1024×1024 or smaller**, with 2–3 steps for drafts.
- **Music**: with under 10GB of VRAM (8GB cards, etc.), memory-saving settings are applied automatically (the 2B model profile, the language model on CPU, int8, etc.). Keep STEP at 8 (Turbo).
- **Run the bundled LLM on CPU only**: set `gpu = "off"` under `[llm]` in `studio.local.toml`. No more competing for VRAM (the LLM becomes slower).
- **Save disk space with `--no-ref`**: adding it to setup skips the reference-mode int8 cache of the Best quality setup (about 32GB; it does not apply to the two 4-bit weights of the standard setup). It doesn't reduce VRAM. In exchange, on Windows and on PCs with less than 48GB of RAM, Ref2VA, Ref2I, and Vocal Lock become unavailable, and so do music videos and short videos that use reference images. For people who don't use references.
- **CPU memory**: 32GB is assumed. With 16GB, video preparation and the LLM are tight. Close other apps.

## Keeping model weights on an external SSD

For PCs with a small internal SSD (laptops and the like), the model weights (100–200GB in total) can live on an external SSD. The design is described in [docs/STORAGE.md](STORAGE.md) (Japanese).

### How it works: a warehouse (external) and a work area (internal)

- The external SSD is the **warehouse**. All downloads and cache building go there.
- Part of the internal SSD is the **work area**. When an engine is needed (switching tabs, before a generation), **only the weights read on every generation** are copied from the warehouse and read from there. Weights read only once at startup are read straight from the external SSD.
- Copies in the work area are kept, so however often you switch, each is copied only the first time. When the limit is exceeded, the least recently used copies are removed (never those used by the loaded engine or an engine that is working).
- If the internal SSD is short on free space, nothing is copied and the weights are read straight from the external SSD (with a notice that it will be slow).

### When it is fast and when it is slow

Reading from the external SSD on every step makes generation (denoising) wait for the disk. Measured example (2026-11-29, development PC):

| Disk | Read speed |
|---|---|
| External (NVMe enclosure on USB 10Gbps), freshly written data | about 0.9 GB/s |
| The same external SSD, old data left unpowered for a long time | about 0.1 GB/s |
| Internal NVMe (PCIe 4.0) | 5.8 GB/s |

So only the configurations that read weights from disk on every generation are copied to the work area.

| Engine and configuration | How it reads | On an external SSD |
|---|---|---|
| MiniMax-H3: the low-VRAM tier (32GB-class VRAM or less) with under 48GB of RAM, or on Windows | Streams the main model (or the reference-mode model), the VAE decoder, and the projection TE from disk on every generation | Copied to the work area. Only the first copy takes time (about 35 seconds for 32GB); after that it is as fast as the internal SSD |
| MiniMax-H3-Image: the tiers that stream the TE and main model, with under 48GB of RAM | Likewise streams on every generation | The cache for the step count in use and the TE are copied to the work area |
| ACE-Step, the bundled LLM, and H3 / H3-Image on PCs with plenty of RAM | Read once at startup | Read straight from the external SSD. Only startup and swapping get a little slower |

While copying, the engine's row and the progress line show how far it has got (for example 外付けから内蔵へ写しています 12/32GB(残り 約 25 秒): copying from external to internal, 12 of 32GB, about 25 seconds left). If reads drop below 300MB/s, it adds that the external SSD has become slow to read and that `setup --refresh-storage` fixes it.

### Setting it up

Connect the external SSD and run setup with the folder to use (with the studio stopped).

```bash
./setup.sh --storage /media/<user>/ssd/yuzu-models      # Linux
.\setup.bat --storage D:\yuzu-models                    # Windows
```

What setup checks:

- That the folder is writable.
- The file system. exFAT gets a warning (NTFS or ext4 is recommended).
- Free space, compared with the total of the engines being installed.
- Speed: it writes and reads 1GB, and warns if reads are below 300MB/s.

It then places a marker file (`.yuzu-storage`) and writes `[storage]` into `studio.local.toml`. The weights of **the engines installed in that run** go to the external SSD (you can combine it with `--only`).

- Weights already on the internal SSD are not moved. Whatever you install or reinstall after `--storage` goes to the external SSD.
- `--storage local` makes later installs go to the internal SSD again.

### Settings ([storage])

setup writes these into `studio.local.toml`. Restart the supervisor after changing them.

```toml
[storage]
external_dir = "/media/user/ssd/yuzu-models"   # the warehouse; empty = no external SSD (as before)
hot_dir = ""                                    # the work area; empty = <studio folder>/components/.hot
hot_limit_gb = "auto"                           # work area limit (GB)
stage = "auto"                                  # auto / always / never
```

| Setting | Meaning |
|---|---|
| `external_dir` | The warehouse (external) folder. Empty = the external SSD is not used |
| `hot_dir` | The work area (internal) folder. Empty = `components/.hot` |
| `hot_limit_gb` | Work area limit (GB). `auto` = the largest combination this PC needs at once + 10% (at least 20GB). For H3: main model (or reference-mode model) 32GB + VAE decoder 4.6GB + projection TE 2.9GB ≈ 40GB, so about 44GB |
| `stage` | `auto` (copy only for configurations that read weights on every generation) / `always` (always copy) / `never` (never copy; read from the external SSD) |
| `[storage.placement]` | Where each engine lives (`h3 = "external"`, etc.). Written by setup when it installs an engine. Engines not listed are internal |

H3 uses a different main model for normal videos (T2VA, FL2VA, etc.) than for music video and short video scenes and the Video tab's reference modes (Ref2VA, etc.): `transformer_int8` and `transformer_ref_int8`, 32GB each. With the `auto` limit only one of them stays, so switching back and forth re-copies 32GB each time (about 35 seconds). If you switch a lot, `hot_limit_gb = 80` keeps both.

### What the engine panel shows

- While the external SSD is in use, the top of the engine panel shows "**Model weights: external <folder> (work area 37/44GB)**" (重みの置き場所: 外付け …) and a **Connected** (つながっています) / **Not connected** (つながっていません) badge. Hover over the text to see the list of copies in the work area.
- If engines can't be used because the external SSD is missing, the heading also shows "The external SSD is not connected (engines unavailable: …)" (外付けの SSD がつながっていません(使えないエンジン: …)), and the panel opens.

### When the external SSD is unplugged

- **An engine that is loaded right now** keeps working until it is stopped (it generates from the copies in the work area; a job that needs a set that was not copied — for example a music video on an H3 that was making normal videos — is refused).
- A stopped engine is not loaded, even with copies in the work area (engines also read small files — the VAE, configs — from the external SSD every time they start). Their row shows "The external SSD (<folder>) is not connected" (外付けの SSD(…)がつながっていません), and generations that use them fail with the same message. Buttons on the row:
  - **Check again** (もう一度確かめる): press after reconnecting the external SSD.
  - **Reinstall locally** (ローカルに入れ直す): first asks "Download the <engine> weights (about NN GB) again onto the internal SSD? This can take a long time depending on your connection.", then downloads that engine's weights to the internal SSD (runs `setup --only <engine> --storage local` in the background; progress shows on the row). When it finishes, that engine uses the internal SSD.
- **Nothing is re-downloaded automatically**, so unplugging the SSD for a moment never starts a download of tens to a hundred GB.

### If old data has become slow

An SSD left unpowered for a long time reads old data slowly (error correction retries more; about 0.9 → 0.1 GB/s in the example above). Rewriting the data fixes it. With the studio stopped:

```bash
./setup.sh --refresh-storage        # Linux
.\setup.bat --refresh-storage       # Windows
```

This rewrites the weights in the warehouse, copying each file to a temporary name and then replacing the original.

### Not covered (for now)

- Moving weights already on the internal SSD to the warehouse. To move them, reinstall the engine after `--storage`.
- Putting Python environments (venvs), the upscaling tools, the Music Video tools, or AivisSpeech on the external SSD (they are small, or tied to their Python environment and easy to break if moved, so they stay internal).
- More than one warehouse, or network drives.

## Troubleshooting

### Common issues

- **"Video (MiniMax-H3) had exited (possibly out of RAM). Last log lines: …"**: the engine process ended in the middle of a job (usually the OS killed it for lack of RAM). The supervisor marks it stopped and **restarts it and tries once more automatically** (Music Video / Short Video scenes, Image / Video / Music jobs). If it exits again, the job fails. Close other apps, then retry or resume.
- **PCs with little RAM (under 32GiB)**: before a GPU job starts, idle AivisSpeech (started by the supervisor, not speaking) and the bundled LLM (not in use) are stopped automatically (the job shows "Freeing memory (stopping text-to-speech and the bundled LLM)"; both restart when next needed). `[gpu] free_cpu_engines` = `"auto"` (default) / `"always"` / `"never"`.
- **Switching engines on PCs with little RAM (under 32GiB)**: when the studio switches engines (for example image → video), it not only takes the previous engine off the GPU but also stops it to give its RAM back (the engine panel shows "RAM が少ないので … を止めます"; the engine starts again when next needed, which takes a little longer). To keep it running, set `[gpu] stop_on_switch` = `"never"` (default `"auto"`; `"always"` stops it on every PC).
- **Image generation fails with "The image engine (MiniMax-H3-Image) has not finished preparing its models"**: stop the studio, then run `.\setup.bat --only h3image` to the end (preparing the text encoder downloads about 57GB; the Image tab shows the same note).
- **The first image takes over an hour / downloads keep going** (RAM fills up repeatedly): MiniMax-H3-Image's main-model cache (per step count, about 11GB) is missing, so the first generation fetches the bf16 model (about 62GB) one shard at a time and quantizes it (earlier setup did not build it). If you wait, it is fast afterwards. To build it ahead, stop the studio and run in PowerShell `cd <h3image folder>; .\.venv\Scripts\python.exe scripts\prepare_models.py --build-cache 6` (uses the GPU). `.\setup.bat --only h3image` also checks and builds it.
- **"The Python environment of ... is incomplete (module uvicorn is missing)"**: that engine's virtual environment was only partly installed (its log has `No module named ...`). Stop the studio, then run `.\setup.bat --only <name>` (Linux: `./setup.sh --only <name>`). The name (h3 / h3image / ace, etc.) is in the message.
- **"The external SSD (…) is not connected" appears** (外付けの SSD(…)がつながっていません): the external SSD holding the weights is unplugged. Reconnect it and press **Check again** (もう一度確かめる) on that engine's row in the engine panel. To carry on without it, use **Reinstall locally** (ローカルに入れ直す), which downloads the weights to the internal SSD again (it asks first). An engine that is loaded right now keeps working until it is stopped. See "[Keeping model weights on an external SSD](#keeping-model-weights-on-an-external-ssd)".
- **Reading weights from the external SSD is slow** (a notice says the external SSD has become slow to read): old data on an SSD left unpowered for a long time reads slowly. Stop the studio and rewrite it with `setup --refresh-storage` (Windows: `.\setup.bat --refresh-storage`).
- **An engine shows "Error"**: open **Log** on that engine's row in the engine panel. The same content is in `logs\<name>.log` (`logs/h3.log`, etc.). If a model or environment is missing, run setup again.
- **A port is in use**: another app is using one of 8700 (supervisor), 8701 (bundled LLM), 8611 (video), 8633 (image), 8001 (music), 10101 (text-to-speech) or 8710 (production agent). Stop that app, or change the port in `studio.local.toml`.
- **`Ctrl+C` does not stop the studio**: up to v3.8.2 it could keep running while a video was open in the browser. Close the browser tabs showing the studio and it stops. If it still does not, close the `run.bat` window (the engines stop with it). Later versions always finish within a few seconds, or about a minute at most.
- **"Cannot connect to the supervisor" appears**: check that the `run.bat` (`run.sh`) window hasn't frozen. In the Windows console, clicking inside the window pauses its output (QuickEdit mode). Press Enter to resume.
- **The production agent says "The LLM is busy: N requests are ahead…"** (since v3.8.1): the bundled LLM answers one request at a time, and another chat's reply or the studio's song planning or prompt enhancement got there first. Just wait; the reply starts when your turn comes.
- **The production agent says "Too many requests reached the LLM at once…"**: you connected your own llama-server (or similar) and several requests are sharing one context. With llama-server, start it with `-np 1` so it answers one at a time. The bundled LLM does this by itself since v3.8.1 (up to v3.8.0 the message was "The LLM returned an empty reply").
- **A video fails with "CUDA out of memory. Tried to allocate …"**: with many reference images, the video engine up to v3.8.1 had a bug that failed on 8GB Windows PCs. Stop the studio and run `update.bat` (`./update.sh` on Linux). If it still happens, lower the resolution, the length or the number of references. A reference **video** is expected to fail on 8GB at any length, so use reference images or audio.
- **A video fails with "Cannot send a request, as the client has been closed."**: the video engine up to v3.8.1 could stop when it could not reach Hugging Face, even with the weights on the PC. Stop the studio and run `update.bat` (`./update.sh` on Linux).
- **A "VRAM overflowed…" warning appears**: lower the aspect (size, resolution). Close other GPU apps.
- **Stuck on "Waiting for the GPU"**: another engine is generating. It starts automatically when that finishes. If you're in a hurry, cancel that generation.
- **"Cancel" doesn't stop right away**: cancel takes effect after the current step. For music, it may not stop during the language model stage or the final decode.
- **An external engine won't stop, or enhancement doesn't work**: the supervisor only stops engines it started itself. It doesn't stop engines started elsewhere (**External** badge). Prompt enhancement may only work with engines started by the supervisor. Stop it yourself once and let the supervisor start it.
- **An external ACE-Step is on the GPU and "cannot coexist" (同居できません) appears**: ACE-Step can't be unloaded from the GPU. Stop it yourself first, or set a different `port` under `[components.ace]` in `studio.local.toml` and let the supervisor start it.
- **The screen is still old after updating**: the browser has old JS cached. Reload with `Ctrl+F5` (`Cmd+Shift+R` on Mac).
- **ffmpeg isn't found** ("ffmpeg not found (add it to PATH)" (ffmpeg が見つかりません(PATH に入れてください)) in Music Video, Short Video, or Edit): on Windows, run `winget install --id Gyan.FFmpeg -e --source winget`, then reopen PowerShell and `run.bat`. On Linux, `sudo apt install ffmpeg`.
- **The Music Video tab says the MV audio tools were not found**: press **Install tools (about 1.3GB)** on the tab (progress appears next to the button; the log is logs/mvtools-install.log), or run `.\setup.bat --only mvtools` (`./setup.sh --only mvtools` on Linux). If you already have a Python with Demucs and librosa, set it in `[mv] tools_python` and you don't need to install them. The Short Video tab's "song only" mode uses the same tools.
- **"The 4-bit weights the MiniMax-H3 standard setup needs (transformer_base_pruned_ck_w4a8 and transformer_ref_pruned_ck_w4a8, about 25GB) are missing" appears** (only when you wrote `H3_PROFILE = "w4a8"` in `[components.h3.env]` without the 4-bit weights; if you chose the standard setup under "H3 setup" in the settings without them, H3 starts in Best quality and shows a warning): stop the studio and run `.\setup.bat --h3-4bit` (`./setup.sh --h3-4bit` on Linux). It fetches Kijai's published weights (about 24GB) and converts them (the bf16 transformer is not downloaded; the int8 caches are left alone). If you don't want them, switch to Best quality in the settings (or delete the `H3_PROFILE` line you wrote).
- **"The MiniMax-H3 cache for the reference modes (transformer_ref_int8, about 32GB) is missing" appears** (the same notice also appears at the top of the Music Video and Short Video tabs and on the Video tab for Ref2VA and stills with references; on the Music Video tab, **Make music video** is disabled): on Windows and on PCs with less than 48GB of RAM, the engine streams its weights from the quantized cache files, so the reference modes (music videos, short videos that use reference images, and the Video tab's Ref2VA / Ref2I) need this cache. Engines installed by setup have it, but an engine you already had (set in `dir`, or found by setup) may not. If you ran setup with `--no-ref`, you don't have it either (this cache is exactly what `--no-ref` skips). T2VA, FL2VA, T2I, and short videos without reference images work without it (narration alone is fine too: without a person image, the scenery is made from the text). Build it once:
  1. Stop the studio (the supervisor) with `Ctrl+C` in the `run.bat` window. This frees RAM; building it does not use the GPU.
  2. In PowerShell, run `cd <h3 folder>; .\venv\Scripts\python.exe scripts\prepare_lowvram.py --ref` (on Linux, `cd <h3 folder> && venv/bin/python scripts/prepare_lowvram.py --ref`). The h3 folder is `dir` under `[components.h3]` in `studio.local.toml`; if it isn't set, it's `components\minimax-h3` in the studio folder (for example `C:\h3-creator-studio\components\minimax-h3`). The on-screen notice and the error show the exact command for this PC.
  3. It downloads transformer_ref (66GB) one shard at a time, quantizes each shard and deletes it, and writes about 32GB to `models\prequant\transformer_ref_int8`. It needs about 37GB of free disk, takes hours depending on your connection, and works with 16GB of RAM. Caches that already exist (such as the main `transformer_int8`) are skipped. Interrupting it is safe: just run the same command again (the partly built reference-mode cache is then rebuilt from the start).
  4. When it's done, start the studio with `run.bat` and press **Resume** on the failed project. The song analysis and direction are kept; only the scenes are redone (if it was refused before it started, just make it again).
  5. Alternatively, run `.\setup.bat --only h3` (`./setup.sh --only h3` on Linux). It checks the caches, asks "いま作りますか?" (build them now?), and runs the same command.
- **No voices appear (AivisSpeech isn't working)**: if "Can't get voices" (話者を取得できません) appears, click the voice field to reload (it starts AivisSpeech if stopped). If that doesn't fix it, check **Log** on the AivisSpeech (speech synthesis) row in the engine panel. If the folder is broken, delete `components\AivisSpeech-Engine` and run setup again.
- **Captions show tofu (□) or the wrong font (Windows)**: add the following to `studio.local.toml` and restart the supervisor.

```toml
[mv]
subtitle_font = "Meiryo"
```

- **Not enough CPU memory**: if it crashes during video preparation (quantization), close other apps. Under 32GB, video and the bundled LLM are tight.
- **Every music video scene is in the same room with the same lighting**: the character image's background and lighting are carrying over. Remake it with a plain-background image (see "[Image tab](#image-tab)").
- **Subtitle-like text appears in music videos or short videos**: the model is told not to draw subtitles, but text on signs and the like can still appear. Set **Background text** to **No text** and **Retry** that scene.
- **Can't delete something**: it's used by a project, edit project, or job. Delete the project named in the reason first.

### Reporting a problem

Gathering the following makes the cause easier to track down. Report it at [GitHub Issues](https://github.com/animede/h3-creator-studio/issues).

1. What you did (tab, buttons pressed, input values; you can also attach a preset from **Export**).
2. Messages on screen ("Failed: …" in the progress field or in the engine panel).
3. Logs in the `logs/` folder (`h3.log`, `h3image.log`, `ace.log`, `llm.log`, etc.; the ones for the engine involved).
4. What was shown in the `run.bat` (`run.sh`) window.
5. GPU (name and VRAM), amount of CPU memory, and whether you're on Windows or Linux.

## Appendix: files and API

### Inside outputs/

| Location | Contents |
|---|---|
| `outputs/image/` | Images from the Image tab, stills from the Video tab, Edit's "Grab this frame" |
| `outputs/video/` | Videos from the Video tab, music videos (`mv_<ID>.mp4`), short videos (`short_<ID>.mp4` and SRT), Edit exports (`edit_<ID>.mp4`). Re-assemblies and repeat exports get `_2`, `_3`… |
| `outputs/audio/` | Songs from the Music tab, text-to-speech voices |
| `outputs/uploads/` | Files imported from your PC |
| `outputs/mv/<ID>/` | Working files for music video projects (scene clips, separated vocals, etc.) |
| `outputs/short/<ID>/` | Working files for short video projects |
| `outputs/edit/<ID>/` | Edit previews |
| `outputs/samples/<id>/` | Material from loaded samples |
| `outputs/thumbs/` | Thumbnails |
| `outputs/studio.db` | The ledger (records of outputs, jobs, projects, and presets) |

Deleting files directly makes them go out of sync with the gallery. Use the on-screen delete instead.

### Main settings in studio.local.toml

`studio.toml` holds the defaults. Put settings for your own PC in `studio.local.toml` (only the keys you write are overridden; see `studio.local.toml.example` for an example). Restart the supervisor after changing it.

| Key | Meaning |
|---|---|
| `host` / `port` | Where the supervisor listens. Default `127.0.0.1` / `8700` |
| `components_dir` | Where engines are installed. Default `components` |
| `dir` in `[components.<name>]` | Points directly to an engine's location (name is `h3` / `h3image` / `ace` / `aivis`) |
| `enabled` (same section) | `false` disables that engine |
| `port` (same section) | The engine's port |
| `vram_budget_gb` (same section) | That engine's VRAM allocation (GB) when running several at once |
| `[components.<name>.env]` | Environment variables passed to the engine |
| `mode` in `[gpu]` | `auto` (default) / `exclusive` (one at a time) / `share` (several at once) |
| `devices` in `[gpu]` | With 2 or more GPUs, which GPU the engines run on. `auto` (pin them to the one the supervisor counts) / `all` (don't pin) / an index such as `"1"` |
| `free_cpu_engines` in `[gpu]` | Whether to stop idle text-to-speech and the bundled LLM before a GPU job to free RAM. `auto` (only on PCs with under 32GiB of RAM) / `always` / `never` |
| `stop_on_switch` in `[gpu]` | Whether to also stop the engine taken off the GPU when switching engines, to give its RAM back. `auto` (only on PCs with under 32GiB of RAM) / `always` / `never` |
| `port` in `[llm]` | Port of the bundled LLM (default 8701) |
| `model` in `[llm]` | Bundled LLM model. The supervisor itself (prompt polishing, lyrics, analysis) works with any of them; **the creator agent's baseline is `"26b-a4b"`** (`"12b"` and `"e4b"` are the degraded modes for PCs without enough RAM). `"e4b"` (default, Gemma 4 E4B UD-Q4_K_XL, ~5.1GB, any PC; tool calls are steadier than with the Q4_0 used up to 3.4.1), `"12b"` (Gemma 4 12B, ~7.4GB, for **8GB+ VRAM and 24GB+ RAM**: the agent's reviews are more thorough than with E4B (measured 8/8 vs 4/8 scenes recorded); while the GPU is busy generating it runs on the CPU and takes close to 8GB of RAM, so not recommended on 16GB-RAM PCs) or `"26b-a4b"` (Gemma 4 26B A4B, ~11.3GB + 1.2GB projector; **for PCs with 32GB+ RAM** — experts live in RAM, and the VRAM tier is chosen from the free VRAM: all-GPU above 12GB, cached experts at 8 / 6 / 4GB, CPU-only otherwise; thinking mode makes tool calls reliable, so it suits the production agent. When installing the agent, setup **recommends a model from RAM and VRAM**: 26B A4B with 30GB+ RAM, 12B with 8GB-class VRAM and 23GB+ RAM, otherwise E4B as before. The prompt also states the extra download (12B ~7.4GB, 26B A4B ~12.5GB, fetched during that setup run). Answering no writes `model = "e4b"` so it is not asked again; `setup --llm-model 12b` sets it explicitly) |
| `ctx` in `[llm]` | Context length of the bundled LLM in tokens (default 32768; 16384 up to v2.4.3). The creator agent receives this value from the supervisor and keeps the conversation history within it (when older history starts being dropped, the agent says so once). Gemma 4 uses sliding-window attention in most layers, so doubling the context adds little VRAM (16k → 32k: E4B +0.27GB, 26B A4B +0.34GB; 64k adds 0.8–1.0GB) |
| `llm` in `[agent]` | The LLM the creator agent uses: `"studio"` = the bundled LLM (the `[llm] model` model) / the name of an API registered under `[agent.llms.<name>]`. Empty means `custom` with the old `provider = "openai"`, otherwise `"studio"`. Switching it with "LLM to use" on the agent page writes it here (and `[llm] model` for a bundled model) |
| `[agent.llms.<name>]` | A registered OpenAI-compatible API (one table per name): `label` (name on the page; default `model`), `base_url` and `model` (both required), `api_key_env` (name of the environment variable holding the key) or `api_key_file` (a file with just the key on one line); with neither, `YUZU_AGENT_API_KEY`, else no key; `context_tokens` (0), `thinking` (`auto` = leave alone / `on` / `off`), `vision_trust` (`auto` = high / `low` / `high`), `tools` (`auto` = full / `full` / `core`) |
| `keep_gpu` in `[llm]` | Keep the bundled LLM on the GPU while images / videos / music are generated: `auto` (default; only on PCs with 64GB+ total VRAM) / `on` / `off`. Otherwise the LLM moves to the CPU for every generation, and the creator agent's replies and reviews meanwhile are slow (84 s vs 3 s on a 96GB PC). `on` on a small-VRAM PC can leave the engines short of VRAM |
| `free_cpu_engines` in `[gpu]` (LLM wait) | On PCs with less than 32GiB RAM (`auto`), a bundled-LLM call that arrives during GPU work from outside a job (the agent's reply, prompt enhancement) is not started as a CPU-only server; it waits until the GPU work ends (up to 20 minutes). A CPU-only LLM started mid-generation (6GB+ RSS even for E4B) took the image engine's RAM and the image failed. While waiting, the agent's reply appears only after the generation ends (1-2 minutes for an image). Calls from inside a job (lyrics, script) do not wait. Visible as `waiting_gpu` in `/api/llm/status`. |
| Video size limit (automatic) | A clip whose pixels × seconds is too large for the GPU's VRAM runs out of memory mid-generation, so the studio refuses it up front and says what fits (v2.5.9; e.g. on 8GB: 768×768 up to 5 s, or about 544×544 for 10 s). Based on measurements (8GB: 768×768, 5 s peaks at 4.1GB): 3.0M pixel-seconds under 10GB, 5.0M under 14GB, 8.0M under 20GB, 12M under 30GB, no limit above. Stills and "follow the reference" sizes are not checked. |
| Engine after OOM | When a generation fails with CUDA out of memory, the studio stops that engine (H3 etc.) and restarts it with the next generation (v2.5.9). Engines may keep VRAM after an OOM, and every later generation would fail (measured on an 8GB laptop: 6.4GB held while idle). The failure message says the engine was stopped. |
| `save_kv` in `[llm]` | `on` (default): before the bundled LLM is swapped (GPU ↔ CPU-only, a different VRAM tier, a supervisor restart) the KV cache of the conversation it has read is saved, and restored once the new one is up, so the next request only reads what is new (CPU-only 26B A4B: 69 s → 0.5 s). Files go to `<tools_dir>/slots` (about 1.2GB each for 26B A4B; one per model, context length and KV type). `off` disables it |
| `gpu` in `[llm]` | `auto` (as much on the GPU as fits in free VRAM) / `off` (CPU only) / `all` / number of layers |
| `gguf` / `llama_server` / `mmproj` / `tools_dir` in `[llm]` | To point to the LLM files yourself / the download folder |
| `tools_python` in `[mv]` | Python for music video and short video audio processing (empty means `components/mvtools/.venv`) |
| `device` in `[mv]` | Device for vocal separation. Empty means CPU (`cuda` for GPU) |
| `subtitle_font` in `[mv]` | Caption font. Empty means Noto Sans CJK JP |
| `tools_dir` in `[upscale]` | Where the upscaling tools (Real-ESRGAN, RTX Video Super Resolution, SeedVR2, RelayVSR) are installed. Default `components/upscale` |
| `max_edge` in `[upscale]` | Upper limit of the long edge after upscaling (px). Default 3840 |
| `rtxvsr_quality` in `[upscale]` | Quality level of RTX Video Super Resolution. Default `ULTRA` |
| `relayvsr_strength` in `[upscale]` | Default strength of the detail RelayVSR draws in (0 to 1). Default 0.6. A strength chosen on screen takes precedence |
| `external_dir` / `hot_dir` / `hot_limit_gb` / `stage` in `[storage]` | The warehouse, work area, work area limit, and copy policy when the weights are on an external SSD (see "[Keeping model weights on an external SSD](#keeping-model-weights-on-an-external-ssd)"). Written by setup's `--storage` |

### Main API (for scripting)

The supervisor exposes a JSON API at `http://127.0.0.1:8700`, which the UI also uses. Generation works through jobs (submit one, then poll its state).

| Call | What it does |
|---|---|
| `GET /api/status` | VRAM, CPU memory, engine states, lanes |
| `POST /api/components/{name}/start` ・ `stop` ・ `ensure` | Start, stop, or prepare an engine |
| `GET /api/components/{name}/log` | Engine log |
| `POST /api/jobs` | Submit an image, video, or music job. `{"tab", "kind", "params"}` |
| `GET /api/jobs/{id}` ・ `POST /api/jobs/{id}/cancel` | Job state / cancel |
| `GET /api/gallery` ・ `POST /api/gallery/delete` | List / delete outputs (`{"ids": [...]}`) |
| `POST /api/uploads` | Import files (form field `files`) |
| `POST /api/plan` ・ `/api/plan/prompt` ・ `/api/plan/sizes` | Plan from a short wish (`{"wish", "kind"}`; `kind` is `video` (default), `image`, `music`, `mv` or `short`); the scene as an English prompt for generation (`{"scene", "shape"}`; video and image); sizes this GPU can make with the expected time (video: `{"shape", "seconds"}`; music videos and short videos: `{"kind", "aspect", "seconds"}`) |
| `POST /api/plan/check` ・ `/api/plan/fix` | Whether a finished image matches the wish, or a portrait video is lying on its side (`{"id", "wish"}` → `{"looked", "turned", "wrong": [{"want", "seen"}], "missing"}`); a prompt rewritten so that the missed points come out more reliably (`{"wish", "prompt", "points"}` → `{"prompt"}`) |
| `POST /api/mv/{id}/turncheck` ・ `/api/short/{id}/turncheck` | Starts checking a finished portrait production for scenes lying on their side (`{"fetch": true}` downloads the file for looking at pictures if it is missing). Returns the production at once; see `turn_check` for progress and `turned` on each scene for the result. Create a production with `"check_turned": true` to have this start by itself when it is finished |
| `POST /api/enhance` | Prompt enhancement (`{"tab", "text"}`) |
| `GET /api/tts/speakers` ・ `POST /api/tts` | List voices / text-to-speech (`{"text", "style_id", "speed"}`) |
| `POST /api/music/theme` ・ `lyrics` ・ `caption` | Make a theme, lyrics, or caption |
| `GET /api/mv` ・ `POST /api/mv` ・ `GET /api/mv/{id}` | List, create, and get music video projects |
| `POST /api/mv/{id}/pause` ・ `resume` ・ `cancel` ・ `reassemble` | Pause, resume, cancel, re-assemble |
| `POST /api/mv/{id}/scenes/{number}/retry` | Retry a scene (`{"prompt", "seed"}`) |
| `/api/short/...` | Short videos (same shape as MV) |
| `/api/edit/...` | Edit projects (state, undo, redo, preview, export, frame) |
| `GET /api/presets?tab=` ・ `POST /api/presets/import` ・ `GET /api/presets/export?tab=` | Presets |
| `GET /api/samples?tab=` ・ `POST /api/samples/{id}/load` | Samples |
| `GET /api/storage` ・ `POST /api/storage/check` | State of the weight storage (external SSD); re-check the connection |
| `POST /api/storage/relocalize` | Download an engine's weights to the internal SSD again (`{"component": "h3", "confirm": true}`) |

`kind` is one of `h3image.t2i` / `h3image.edit` / `h3.t2va` / `h3.fl2va` / `h3.ref2va` / `h3.t2i` / `h3.ref2i` / `ace.simple` / `ace.omakase`. Music video, short video, and edit jobs can't be submitted through `/api/jobs` (use their own APIs).

Example: make one image.

```bash
curl -s -X POST http://127.0.0.1:8700/api/jobs -H "Content-Type: application/json" \
  -d '{"tab": "image", "kind": "h3image.t2i", "params": {"prompt": "a girl on a plain white background, anime style", "width": 1024, "height": 1024}}'
# check the state with the returned id
curl -s http://127.0.0.1:8700/api/jobs/<id>
```

Finished outputs can be fetched from the `url` (`/outputs/...`) in `GET /api/gallery`.
