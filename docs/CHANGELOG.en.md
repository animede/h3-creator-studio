# Changelog

[日本語](CHANGELOG.md) | **English**

What each version added (moved here from the top of the README). "Now", "default" and "not yet confirmed" describe the time of that release.
Detailed records such as measurement conditions are in [release-notes/](release-notes/) (Japanese), which is also the only place for versions before v3.0.0.

## v3.9.1 (2026-12-29)

[Release notes](release-notes/v3.9.1.md) (Japanese)

Fixes the song player sometimes missing from the result in the music tab.

- **Song player**: in a low browser window the player shrank to a height of 0 and disappeared, most often with the lyrics open. It no longer shrinks, and stays visible at the bottom edge when space is short. The song files were fine; nothing needs to be made again.
- **Not checked**: the Windows PC where this was reported.
- Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.9.0 (2026-12-28)

[Release notes](release-notes/v3.9.0.md) (Japanese)

Write a short wish and get a **plan** (制作案) with the description, shape, size and so on, ready to generate, in the image, video, music, Music Video and Short Video tabs. The LLM also checks that portrait pictures and videos are not lying on their side.

- **Plans**: write something like "a person walking through a rainy city, portrait, 10 seconds". Change anything you like, then either put the plan into the input boxes or choose **Generate with this plan** (この案で生成する). For videos and images it offers sizes that fit your GPU. The expected time is shown too (for images and music, once you have made one on this PC).
- **Checking the result**: after **Generate with this plan**, the LLM looks at portrait images, videos, music videos and short videos and tells you if one seems to be lying on its side. You can turn this off, and nothing is made again on its own. What is in an image (things, numbers, colors) is checked only when the LLM is Gemma 4 26B running on the GPU.
- **Waterside scenes in portrait short videos**: scenes of the sea, a harbor or a lake without reference images are now written as a close view of one thing. With wide scenery 11 of 12 scenes came out sideways; now 10 of 12 are upright. For a scene without people that has the **Sideways?** (横倒し?) badge, **Retry** (やり直す) also rewrites the prompt.
- **"Anime (simple)" style**: a clean anime look with flat colors.
- **Faint horizontal lines in videos** (video engine): the way clips were saved left a faint step every 64 rows. Fixed for new videos; videos made earlier do not change.
- **Also**: `Ctrl+C` now always stops the studio. After **Upscale** takes you to the video tab, a button leads back to the music video or short video. Narration comes out closer to the length you ask for. The top-right button is now called "Launch the Creator Agent". Mistakes and outdated parts of the README were corrected.
- **Not possible or not checked**: sideways scenes are fewer, not gone, and the check can miss some or be wrong. Not checked: how long rewriting a prompt takes on 8GB PCs, and image plans in the lite edition.
- See [docs/USAGE.en.md](USAGE.en.md#video-plan-from-a-short-wish). Upgrade with `update.bat` (`./update.sh` on Linux), which also updates the video engine.

## v3.8.2 (2026-12-27)

[Release notes](release-notes/v3.8.2.md) (Japanese)

The video tab now shows an **expected time** (予想時間) above the Generate button. Fixes failed videos and a false warning on 8GB and 6GB PCs.

- **Expected time**: for example "Expected time: about 2 min 20 s to 3 min 30 s (measured on the same GPU)". It is based on this PC's own record, on measurements of the same GPU, or on similar GPUs. For GPUs without measurements (RTX 20 series, GB10 and so on) it says "not known yet"; after you make one clip, the next ones are estimated. For a size that would run out of memory, it tells you which size and length fit. Not shown yet for still images or in the other tabs.
- **Videos with many reference images** (video engine): on 8GB Windows PCs, about 4 or more reference images failed with an error such as "CUDA out of memory. Tried to allocate 2.21 GiB". Up to 9 images now work.
- **When Hugging Face cannot be reached** (video engine): a video could fail with "Cannot send a request, as the client has been closed." even with all weights on the PC. It now uses the local weights.
- **Sizes that are too large**: with **Match audio length** (音声の長さに合わせる) too, a size such as 768×768 for 10 seconds on 8GB is now refused before it starts.
- **False "VRAM overflowed…" warning**: on 6GB GPUs it appeared although nothing had overflowed.
- **Buttons while waiting**: **Enhance prompt** (プロンプト強化) in the video tab, **Load** (読み込む) for samples and the LLM **Model** (モデル) selector became clickable again before the answer arrived.
- **Not possible or not checked**: on 8GB, reference *videos* are expected to run out of memory at any length (checked on the development PC capped to act like 8GB); use reference images or audio. 768×768 for 10 seconds does not fit 8GB. The expected time has not been checked on RTX 20, GeForce RTX 50 or GB10.
- See [docs/USAGE.en.md](USAGE.en.md#video-tab). Upgrade with `update.bat` (`./update.sh` on Linux), which also updates the video engine.

## v3.8.1 (2026-12-26)

[Release notes](release-notes/v3.8.1.md) (Japanese)

Video upscaling (AI) has a fourth method, **RelayVSR (video only, high quality, 2×)**. Finished music videos and short videos now have an **Upscale** (拡大) button too. The production agent no longer stops with "The LLM returned an empty reply."

- **How to use RelayVSR**: press **Install** (入れる) in **Upscale** (拡大) under a finished video, or in the export fields of the Edit tab, then choose RelayVSR as the method (from the command line: `setup.bat --only upscale-relayvsr`). You can pick one of four **detail strengths**. If you don't install it, upscaling works as before.
- **Requirements**: an NVIDIA RTX 30 series or newer with 8GB of VRAM or more. It downloads about 13GB and needs up to about 24GB of disk while installing, about 12GB afterwards.
- **How long it takes**: a 5-second 768×768 clip at 2× takes about 3 min 35 s on a Windows RTX 4060 Laptop 8GB, 2 min 40 s on an RTX 3060 12GB, and 2 min on an RTX 4060 Ti 16GB. On an 8GB PC, 768×768 needs about 7.5GB of free system RAM. Sizes that don't fit are refused with the reason before anything starts.
- **Production agent** (3.8.1): when several requests reached the bundled LLM (Gemma 4 E4B / 12B) at once, together they exceeded what it can handle and all of them failed. It now answers one at a time, and a waiting chat shows "The LLM is busy: N requests are ahead. The reply starts when your turn comes."
- See [docs/USAGE.en.md](USAGE.en.md#upscale-ai); measurements and what is not yet checked are in [docs/release-notes/v3.8.1.md](release-notes/v3.8.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.7.0 (2026-12-25)

[Release notes](release-notes/v3.7.0.md) (Japanese)

On PCs with up to roughly 20GB of VRAM, the final decode of a video takes 40-50% less time (5-16% off the total per clip). On the full edition with under 28GiB of total VRAM, you can now choose a **Light and fast (4-bit)** video model. Nothing changes on PCs with 28GiB or more.

- **Faster decode** (video engine update, no setting needed): one music-video scene from the second on (768×448, 5 s) went from 125 to 106 s on a Windows RTX 4060 Laptop 8GB, 190 to 172 s on an RTX 3060 12GB, and 102 to 94 s on an RTX 4060 Ti 16GB. The picture looks the same to the eye, but fine details change slightly even with the same seed. A file of about 2.3GB is written once at the first start.
- **Light and fast (4-bit)**: images and music stay on the full edition's engines; only video runs in the lite edition's 4-bit. With the development PC capped to act like a 16GB card, one scene went from 57.5 to 29.4 s with about the same lip sync and likeness (not yet compared on real 12GB / 16GB cards). Existing users add it with `setup.bat --only h3 --h3-4bit` (about 31GB) and switch in the engine panel. If you do nothing, it stays int8. See [docs/USAGE.en.md](USAGE.en.md#choosing-the-video-model-full-edition-under-28gib-of-vram).
- On PCs that keep the weights on an external SSD, the new decode file now stays on the internal SSD. Measurements and what is not yet checked are in [docs/release-notes/v3.7.0.md](release-notes/v3.7.0.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.6.1 (2026-12-25)

[Release notes](release-notes/v3.6.1.md) (Japanese)

On PCs with 2 or more GPUs, setup could stop with CUDA out of memory while preparing the image engine. Fixed ([issue #4](https://github.com/animede/h3-creator-studio/issues/4), 2x RTX 5060 Ti 16GB). Nothing changes on PCs with one GPU.

- When the image engine sees two GPUs, it puts its whole text encoder (about 17GB) on the second one. The studio kept every engine on one GPU at startup, but setup did not. The model preparation in setup now runs on that same GPU (`[gpu] devices`, GPU 0 by default).
- Checked: with the two GPUs of the development PC limited to the equivalent of 16GB, the same failure before the fix and a complete load after it. Not yet checked on a real 2x 16GB PC. Details in [docs/release-notes/v3.6.1.md](release-notes/v3.6.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.6.0 (2026-12-23)

[Release notes](release-notes/v3.6.0.md) (Japanese)

[ACE Music](https://acemusic.ai) v1 Flash can now be added as an optional music engine. Nothing changes unless you install it.

- **Install**: `setup.bat --only acemusic` (`./setup.sh --only acemusic` on Linux). About 4.4GB of models. setup shows the main points of the ACE Music v1 Flash Community License and downloads only if you agree, then asks whether to use it in the Music tab.
- **Light**: on GPUs under 10GB it runs in a memory-saving mode; on a Windows RTX 4060 Laptop 8GB, dedicated GPU memory during music generation was about 3GB. On the development PC a 60-second song takes about 13 seconds.
- **Differences**: the model does not write lyrics, so the bundled LLM writes them in Omakase. Details has only the seed and the number of songs.
- Checked on 2026-12-23 on a Windows RTX 4060 Laptop 8GB: setup, songs (English and Japanese vocals), a lip-synced MV from such a song (34 scenes) and another song after the MV. See "ACE Music v1 Flash (optional music engine)" below and [docs/release-notes/v3.6.0.md](release-notes/v3.6.0.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.5.2 (2026-12-22)

[Release notes](release-notes/v3.5.2.md) (Japanese)

The automatic quality check of a music video sometimes looked only at scene 1 and left the rest unchecked with "no frames were provided" (the bundled E4B on a laptop, 1 scene out of 10). Fixed.

- When scenes are still unchecked after a verdict, the agent fetches their frames two scenes at a time, attaches them and asks for the verdicts. A scene that was not looked at still cannot be saved. It stops after two rounds in a row that save nothing (no loop).
- Checked: a test in which every scene gets a verdict, and no regression on an 8-scene music video on the development machine (all 8 scenes in 134 s). Not yet checked on the laptop. Details in [docs/release-notes/v3.5.2.md](release-notes/v3.5.2.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.5.1 (2026-12-21)

[Release notes](release-notes/v3.5.1.md) (Japanese)

In the production agent, "make an image and a song, then a music video with them" no longer ends after the single trial clip, or stops after making only the song with "there is no character image".

- **Continues after the trial**: when the trial of a request that includes a music video finishes, the agent starts the music video (the approval card lets you look at the trial first). With the small bundled LLM the trial was not reviewed automatically, yet the reply said "It will be reviewed automatically when finished"; that line now appears only when a review really follows.
- **Waits until both the image and the song are ready**, and **counts a missing image or song even in a music-video request** (wording that points at existing material, such as "with that image", is still not counted).
- On 2026-12-21 on the development machine (bundled E4B UD-Q4_K_XL, auto approval): song → image → material analysis → trial → music video started, in 205 s. On 2026-12-22 on Windows with an RTX 4060 Laptop 8GB, the music-video card also appeared after the trial without being asked, and a 59 s, 10-scene music video finished in 26 min 7 s. The automatic quality check, however, looked only at scene 1 (to be fixed in a later version). Details in [docs/release-notes/v3.5.1.md](release-notes/v3.5.1.md) (Japanese). Upgrade with `update.bat` (`./update.sh` on Linux).

## v3.5.0 (2026-12-21)

[Release notes](release-notes/v3.5.0.md) (Japanese)

The bundled Gemma 4 E4B is now the UD-Q4_K_XL quant (unsloth), which calls tools more reliably. The production agent now carries a one-sentence request such as "make an image, then a music video with it" or "make an image and a song" through without stopping halfway.

- **E4B is now UD-Q4_K_XL (~4.4GB → ~5.1GB)**: on a request that needs two tools, the old Q4_0 called only one (5 times out of 5); the new one called both every time. The loop of recording the same verdict dozens of times during the quality check is about halved. VRAM +0.17GB (4.97GB with a 32k context and the projector). The image/audio projector is still the ggml-org one. The new E4B is downloaded the first time the LLM is used after the update (or by `setup --llm`); if it cannot be downloaded, the local Q4_0 is used.
- **Continues the request when a generation finishes**: "generate an image of a black-haired woman, then make a music video with that image and the song" stopped once the image was done. When an image or song finishes and the request goes on to a music video or video, the agent now takes one more turn with the new material (the heavy generation still asks for approval on the card).
- **Starts both the image and the song, and does not ask to start in the reply**: fixed "make an image and a song" starting only one of them, and the agent listing a plan and asking "shall I start?" and then stopping (the approval card asks that).
- **Style is one of the 10 styles**: the LLM wrote `photorealistic` as the style and the studio refused it (400). It now chooses from none / real / cinema and the other 10 styles.
- On 2026-12-21 on the development machine (bundled E4B), "generate an image, then make a music video with it and the song (no trial)" went through to the finished music video and the quality check of all 8 scenes without a hand. Runs of "make an image and a song" that started both: Q4_0 0/3 → 3/3, UD-Q4_K_XL 0/3 → 2/3 (the remaining one asked about the mood of the song). Details in [docs/release-notes/v3.5.0.md](release-notes/v3.5.0.md) (Japanese).

- To upgrade from v3.2.0 to v3.4.1, double-click `update.bat` (`./update.sh` on Linux). The new E4B (~5.1GB) is downloaded the first time the LLM is used. The old Q4_0 is not deleted automatically. No LLM change if you chose 26B A4B or 12B.
- On 2026-12-22 on Windows with an RTX 4060 Laptop 8GB / 16GB RAM: VRAM did not overflow, and the music-video quality check finished without looping. How fast it answers on the CPU during a generation was not measured.

## v3.4.1 (2026-12-20)

[Release notes](release-notes/v3.4.1.md) (Japanese)

On the lite edition with 8GB of VRAM, the music-video decode no longer varies from 41 to 142 s per scene (a video engine update). Also fixes `update.bat` sometimes skipping the engine update.

- **The decode settles at 40 to 53 s**: right before the decode, the engine looks at free VRAM to decide how many tiles to send through the decoder at once. On an 8GB card the free VRAM sits right at the boundary (3.8 to 4.2 GiB), and after the Windows headroom (2.5 GiB) the scenes split into batches of 3, 2 and 1. Fewer tiles per batch means re-reading the decoder weights (4.5 GiB) from the SSD more often (with 16GB of RAM they do not stay in RAM). The batch decision now treats the headroom as 1.0 GiB, so this free VRAM gives batches of 4. VRAM does not overflow (PyTorch peak 2.9 to 3.7GB, no growth in shared memory).
- Measured on 2026-12-19/20 (Windows RTX 4060 Laptop 8GB / 16GB RAM, lite edition, music-video scenes at 768x448 with 141 to 175 frames, GPU about 35 W): mean 184 s per scene (150 to 240 s) -> **about 125 s for 141 frames** (about 110 s for 5 s, the same as v3.4.0's 111 s measurement). Decode 41 to 142 s -> 40 to 53 s. The log showed batches of 4 in every scene.
- **`update.bat` no longer skips the engine**: the video engine's `scripts\install.bat` can look "changed locally" on Windows without any edit (it is stored in the repository with CRLF line endings), so when v3.4.0 changed that file the update said "a locally changed file overlaps a file the update changes" and skipped the engine. The engine now keeps that file as it was, and the studio no longer counts files that differ only in line endings as overlapping.
- SageAttention on RTX 40 cards (added in v3.4.0) was confirmed on a real Windows PC to arrive through `update.bat` and to be used (`check_install.py`, and `attn_backend: sage` in the engine log).

- From v3.2.0, v3.3.0 or v3.4.0, double-click `update.bat` (`./update.sh` on Linux). No extra model downloads. If you tried v3.4.0 with `H3_VAE_TILE_BATCH = '4'` under `[components.h3.env]` in `studio.local.toml`, you can remove that line (keeping it behaves the same).
- Not yet confirmed: decode times on real Windows PCs with other VRAM sizes (6GB, 12GB). The decision is unchanged on Linux (same output as before).

## v3.4.0 (2026-12-19)

[Release notes](release-notes/v3.4.0.md) (Japanese)

An update of the video engine (MiniMax-H3) makes video faster on the lite edition with 8GB of VRAM. On an RTX 4060 Laptop 8GB, a music-video scene (second scene onward) goes from about 167 s to about 111 s. The studio itself is unchanged; updating the engine with `update.bat` brings it in.

- **New lite defaults**: LoRA is fused into the weights (`H3_LORA_FUSE=2`) and the FF is computed in chunks of 4096 (`H3_FF_CHUNK=4096`). Denoising is about 9-10% shorter.
- **SageAttention (quantized attention) on RTX 40 cards too**: until now only RTX 50 (sm_120) used it, and RTX 40 cards ran PyTorch's standard attention. On RTX 40 (sm_89) the engine now runs one small attention against the standard one at startup (about 1 s) and uses SageAttention only if the results match. If they do not match, if it is not installed, or on other GPU generations, the engine runs standard attention as before. On Windows the engine's install now installs a prebuilt SageAttention wheel and triton-windows (`update.bat` re-runs the engine's install, so nothing extra to do). If that fails, it only warns and runs as before.
- Measured on 2026-12-19 (Windows RTX 4060 Laptop 8GB, GPU about 43 W, lite edition, a music-video scene at 768x448, 5 s, second scene onward): about 167 s per scene (v3.3.0) -> about 158 s (new defaults) -> **about 111 s** (+ SageAttention). Denoising about 117 -> 106 -> 62 s. Frames look the same, with no black-out or noise, and VRAM does not grow. RTX 50 and RTX PRO Blackwell cards already used SageAttention, so their speed does not change.

- From v3.2.0 or v3.3.0, double-click `update.bat` (`./update.sh` on Linux). Apart from the SageAttention and triton-windows wheels, there are no extra model downloads. From v3.1.0, run `git pull` in the studio folder once first, then `update.bat`.
- To check that it is active, run `venv\Scripts\python scripts\check_install.py` in the engine folder and look for "H3_ATTN_BACKEND=sage".
- Not yet confirmed: SageAttention arriving through `update.bat` on a real Windows PC (the 111 s above was measured with it installed by hand); Linux RTX 40 cards (there is no prebuilt Linux wheel, so the engine's `scripts/install.sh --sage` builds it); RTX 30 and older are not targeted (standard attention).

## v3.3.0 (2026-12-17)

[Release notes](release-notes/v3.3.0.md) (Japanese)

Adds `[llm] resident`, a setting that keeps the bundled LLM on the GPU. Fixes prompt enhancement in the Video tab failing on fresh installs with "the official skill reference ... was not found".

- **Keep the bundled LLM resident on the GPU** (`resident = "auto"`, or the GiB to give the LLM, under `[llm]` in `studio.local.toml`): the bundled LLM is loaded onto the GPU at startup and stays there; the video and other engines get only the remaining VRAM. The creator agent answers at once even in the middle of a generation, at the cost of somewhat slower generation (agent quality or generation time: your choice). The default is `off`, and without the setting the studio runs exactly as before. `auto` decides by total VRAM (a 12GB card runs 26B A4B without the expert cache in about 4GB, a 16GB card in about 7GB; E4B / 12B are loaded fully). Combinations that leave the engines under 6GB (an 8GB card, 12GB + E4B and so on) are refused and the studio runs as before. The engine panel shows a "Resident on GPU x GiB" tag. Dev-box emulation on 2026-12-17 (a 48GB card made to look like 16GB / 12GB, 26B A4B): at 16GB a 5-second video takes the same 32.5 s and a chat reply during generation takes 11.5 s (12 tokens/s); at 12GB a video goes from 32.5 to 36.6 s (+13%, decode 10 to 15 s). See the `resident` row in "[Configuration](../README.en.md#configuration)".
- **The official skill reference for video prompt enhancement is fetched automatically**: since August 2026 the video engine (MiniMax-H3) has needed three files of the official skill (`skills_cache\h3-prompt-writing`) to enhance prompts, but the studio's setup and update never fetched them, so on a fresh install the Video tab's enhance failed with "the official skill reference ... was not found. Fetch it first with ...". Now, when you press enhance, at the end of setup and at the end of `update.bat`, the studio fetches them with the engine's own script if they are missing (a few seconds, once). If the fetch fails, it says so with the command to run by hand. Confirmed on a Windows RTX 4060 Laptop 8GB (lite edition).

- To move up from v3.2.0, double-click `update.bat` (`./update.sh` on Linux). From v3.1.0, run `git pull` in the studio folder once first, then `update.bat`. No extra model downloads.
- Not yet confirmed: `resident` measured on real 12GB / 16GB cards (on a real 8GB card, only that the refusal warning shows and the studio runs as before).

## v3.2.0 (2026-12-17)

[Release notes](release-notes/v3.2.0.md) (Japanese)

Adds `update.bat` / `update.sh`, which update the studio and its installed engines in one go. A new version of the video engine (MiniMax-H3) also makes video faster on low-VRAM PCs.

- **Update everything with `update.bat`**: double-click `update.bat` in the studio folder (`./update.sh` on Linux) to update the studio and each installed engine (separate git clones under `components\`) in turn. Until now `git pull` in the studio folder left the engines old. Local changes are never discarded; a folder that cannot be updated is skipped with the reason and a command to fix it. See "[Updating (the Studio and the engines)](../README.en.md#updating-the-studio-and-the-engines)".
- **Faster video on low-VRAM PCs** (video engine update): the VAE decodes several tiles per pass, so decoding, which used to take 43-115 s depending on free RAM, now takes about 43-49 s. The per-scene preparation (text-encoder reload, reference-image encode) is lighter too. On a Windows RTX 4060 Laptop 8GB (GPU at about 35 W), music-video scenes after the first go from about 228 s to about 193 s each. A decode failure after unloading is also fixed. `update.bat` updates the video engine as well.
- **No more false "VRAM overflow" warning**: on Windows, the staging buffer the engine allocates when a generation starts (about 1.5GB on an 8GB PC) counts as "shared GPU memory", so the warning showed for about 40 s on every generation even with VRAM to spare. It now shows only when dedicated VRAM is nearly full.
- **Closed engines are noticed**: when an engine started outside the studio was closed, its jobs kept failing with "cannot connect". The studio now checks that it responds before use and restarts it if not.
- **Short-video scripts**: new writing rules keep wide landscapes with a horizon (a sunset sea, say) from coming out turned on their side. If the LLM returns the same direction for consecutive scenes, it is asked to rewrite once, and any left over is shown as a warning on the project.

- To move up from v3.1.0: once, run `git pull` in the studio folder, then double-click `update.bat` (on Linux, `git pull` then `./update.sh`). No extra model downloads.
- Not yet confirmed: the warning fix on a real PC; the engine speed-up on GPUs other than 8GB (16GB, 12GB and so on).

## v3.1.0 (2026-12-13)

[Release notes](release-notes/v3.1.0.md) (Japanese)

Fixes for the lite edition and setup, and two more setups for the video engine (MiniMax-H3). The "preview" label that 3.0.0 carried is gone.

**Important fixes**

- **setup no longer turns a full install into lite**: on a small PC (under 16GiB of VRAM, under 30GiB of RAM, or short on disk), running setup to update an installed full edition asked "Install the lite edition?" with Yes as the default, so pressing Enter switched it to lite. If the full edition's engines are installed, setup now keeps the full edition without asking.
- **`setup --full` really goes back to full**: until now this was only a message; nothing removed the LITE marker and settings. Run `.\setup.bat --full` (`./setup.sh --full` on Linux). On a lite PC it first lists what is missing and how much it will download (image about 123GB, music about 15GB, video int8 about 152GB) and asks (Enter = no). A PC that used to be full reuses the engines and weights it already has.
- **Prompt enhancement works in the lite edition's Image tab**: it did not work in lite before. Without starting the image engine, the bundled LLM rewrites your text as a detailed caption for FLUX 3 (using the system prompts Black Forest Labs publishes for external LLMs, downloaded once on first use). Edits with reference images are supported too. Confirmed on a Windows laptop with an RTX 4060 8GB.

**New**

- **Four H3 setups** (3.0.0's two plus High quality (48GB) and Best quality (fast); chosen in the engine panel: Standard setup / High quality (48GB) / Best quality (fast) / Best quality): High quality (48GB) swaps the music-video model for a pruned 8-bit one so faces come closer to the reference (44GiB of total VRAM or more; add the weights with `.\setup.bat --only h3 --h3-high48` (`./setup.sh --only h3 --h3-high48` on Linux)). Best quality (fast) keeps the Best quality weights resident and compiles, cutting one music-video scene by about 45% (80GB / 96GB cards; 83.0 s to 45.7 s on a 96GB PC with a 300W power limit). Neither is confirmed on Windows or on real 80GB / 48GB cards.
- **Choose the LLM the creator agent uses**: under "LLM" at the bottom left of the agent page, pick the bundled LLM (Gemma 4 E4B / 12B / 26B A4B) or an OpenAI-compatible API registered in `studio.local.toml`. The bundled LLM's model can also be changed in the engine panel (shared by the studio and the agent).
- **Clear edit**: the Edit tab has a button that empties the clips and actions (Undo brings them back).

- To move up from v3.0.0: in the studio folder, `git pull`, then `.\setup.bat --no-models` (`./setup.sh --no-models` on Linux). The video engine needs no update. The only extra download is for High quality (48GB), if you use it (about 38GB downloaded, about 20GB kept).
- Not yet confirmed: real 32GB (RTX 5090 and the like), 48GB and 80GB cards; a real run of the setup step that adds the High quality (48GB) weights; a complete run of `setup --full`.

## v3.0.0 (2026-12-12)

[Release notes](release-notes/v3.0.0.md) (Japanese)

The video engine (MiniMax-H3) gains a **standard setup**. Reference mode and music videos now run on 32GB GPUs (RTX 5090 and the like), and big GPUs get faster. A new install needs about 104GB of disk for the whole studio instead of about 157GB.

- **Video H3 now has three levels of speed and accuracy** (full edition with 28GiB+ total VRAM). The v2 setup is **Best quality**; the 3.0.0 **standard setup** makes it faster (the new default); the finish **Fast** is faster still and meant for previews. The faster it is, the more the face drifts from the reference image. The setup is chosen in the engine panel at the top (MiniMax-H3 row); the finish is chosen each time on the Video, Music Video and Short Video pages.

| Level | How to choose it | Accuracy | One music-video scene | Text to video |
|---|---|---|---|---|
| **Best quality** (the v2 setup, int8) | "Best quality" in the engine panel | Highest | about 60 s | about 46 s |
| **Standard setup** × finish "Standard" (default in 3.0.0) | "Standard setup" in the engine panel | Slightly lower | about 33 s (about 1.8× faster) | about 30 s (about 1.5× faster) |
| **Standard setup** × finish "Fast (for previews)" | Also choose Fast as the finish on the page where you make it | For checking | about 19 s (about 3.2× faster) | about 30 s (no reference image, so the same as Standard) |

- Measured on an RTX PRO 6000 (96GB, 600W power limit) in the studio's shared mode (H3 allowance about 50GB; Best quality then runs the 32gb tier with the turbo LoRA at 4 steps). The music-video scene is 768×448 and 6.6 s, text to video 1024×576 and 7.3 s; both are the time for one clip when making them back to back.
- A large clip (reference, 1344×768, 15 s) takes about 217 s with the standard setup and about 287 s with Best quality.
- In exclusive mode on GPUs with 40GB or more, Best quality runs without the turbo LoRA at many more steps, so it is much slower than the table (not measured). Not measured on a real 32GB GPU (RTX 5090) either; its VRAM limit was simulated.

- **Runs on 32GB-class GPUs**: the standard setup keeps 4-bit (W4A8) weights on the GPU, so reference mode, music videos and short videos run on an RTX 5090 and the like. A clip's pixels × seconds is capped at 15.5 million (15 s at 1344×768); a bigger request is refused with the size that fits and a note that Best quality can make it.
- **Look** (Crisp / Soft, chosen in the engine panel): which turbo LoRA generations with reference images use. When it has no effect, the page says so. The Video, Music Video and Short Video pages show the current setup in one line.
- **Each project records its setup**: music videos and short videos remember the setup they were made with, and redoing a scene with a different setup shows a warning. Projects made in v2 count as "Best quality / Soft".
- **Less disk and download**: a new install puts only the 4-bit weights in the video engine (about 104GB for the whole studio, about 172GB downloaded; v2's int8 was about 157GB and 290GB). The video VAE is the fp16 version (same output). The 32B text encoder is shared by the video and image engines (saves the 17GB duplicate and a 66.7GB download).
- **Clear inputs**: every tab except Edit has a button that puts all inputs back to their first values.
- **Creator agent**: `studio_status` returns the H3 setup and the size cap, and videos can be given a finish (`finish`).
- To move up from v2, follow "[Upgrading (v2.x to v3.0.0)](../README.en.md#upgrading-v2x-to-v300)". The only extra download is about 31GB, when you add the 4-bit weights.
