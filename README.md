# Phasyn Studio 1.2

**English** | [繁體中文](README.zh-Hant.md) | [日本語](README.ja.md) · [Website](https://phasyn.dev/en/) · [Install](#install)

Make animated shorts with sound on your own GPU. Use a storyboard to plan a shot, let MiniMax-H3 generate picture and sound together, then cut the takes on one timeline. Image Studio and Video Studio share the project and its assets.

**New in 1.2** · [Faster H3 attention](#h3-attention-on-an-rtx-5080) · [Blocking across cuts](#plan-the-reverse-angle) · [Sound trials and pose timing](#move-a-footfall-two-frames-earlier) · [Reusable encodings](#what-runs-when-you-render)

## H3 attention on an RTX 5080

We wrote a [CUDA kernel for H3](runtimes/h3/src/phasyn_h3/recipe/runtime/native_sparse/) that lets each attention head choose which parts of the picture to examine in detail. Against dense Flash SDPA, it delivered a **1.83× median speedup** in our latest replay. It ran faster on **all 41 input sets**, with a median time saving of **45.38%** per set.

![RTX 5080 attention benchmark. Median time fell from 54.44 ms for dense attention to 29.76 ms for Phasyn sparse attention.](docs/images/attention-1.2.svg)

We replayed the same 41 BF16 input sets from three H3 calibration cases, each set covering eight heads in one layer. After warm-up, we alternated the two implementations for three timed pairs per set. For each set, we divided the median dense time by the median sparse time, then took the median of the 41 ratios. Across sets, median time fell from **54.44 ms to 29.76 ms**.

The first run measured 1.80× (53.94 ms to 30.05 ms) in a different environment, so the difference between runs cannot be attributed to a software change. Both runs produced the same numerical errors, with a maximum relative L2 error of 4.56% for video attention outputs. These measurements cover attention alone. They do not establish a speedup for a full shot or measure perceived image quality.

[Explore the benchmark](https://phasyn.dev/en/showcase/#attention) · [Latest replay (CSV)](https://phasyn.dev/data/attention-1.2-replay.csv) · [First run (CSV)](https://phasyn.dev/data/attention-1.2.csv)

<details>
<summary>How sparse attention works and when Studio uses it</summary>

- **What changes.** The kernel groups video tokens into tiles of 64. Each head ranks tiles by content, computes attention in detail for selected tiles and uses weighted summaries for the rest. This approximation applies only to queries from the video being generated. Text, sound and reference queries still see every valid key.
- **What stays dense.** The [schedule](runtimes/h3/src/phasyn_h3/recipe/runtime/sparse_attention.py) keeps all layers dense for the first two denoising steps and layer 0 dense throughout. On an eight-step, 50-layer run, 294 of 400 calls use the sparse kernel.
- **How to use it.** Start with the [FP8 PAI eight-step preset](examples/components/dit-ref2va-fp8-pai8.json). In approximate mode, [eligible runs](runtimes/h3/src/phasyn_h3/attention_plan.py) use the built-in kernel automatically when you omit `ext_attn`. It requires a local `nvcc` compiler. Set `ext_attn` to `false` to compare against dense attention. FP8 refers to selected model weights. Attention uses BF16.

</details>

**Denoising a shot on one H200.** All 11 takes of [Night Signal](https://phasyn.dev/en/showcase/#timings) used the kernel. Median joint denoising time was 44.53 seconds per 107-frame take at 1344 × 768. We edited seven of those takes into 23 seconds at 24 fps. This production used a different GPU and had no dense comparison run.

## Direct the shot before you commit to a take

![Four shots, a take in the monitor, its prompt and the film timeline in Video Studio](docs/images/shot-workspace.webp)

*The six screenshots use the English interface in v1.2.0. The sample project uses still images as clips. Its prompts and settings illustrate the controls.*

### Plan the reverse angle

Open **Shot → Notes → Shot previsualization**. In **Blocking**, place up to eight actors on the overhead map and set their facing directions. On the next shot, use **Continue previous blocking** and try **Reverse angle**. Compare the two sides of the cut to catch a character jumping across the room.

Blocking marks help you check continuity. The drawings supply the visual guidance for the render. In **Layers & camera**, arrange drawings, images and 3D puppets. Key their positions and scale independently of the camera. To hold a pose two frames longer while the camera keeps moving, shift only the next drawing.

![Drawing holds, layer keys and camera controls in Shot previsualization](docs/images/shot-previs.webp)

### Move a footfall two frames earlier

1. **Try the motion with sound.** With a compatible [H3 trial pipeline](examples/pipelines/previs-fl2va-local.json), select 22, 39 or 56 frames of a color storyboard at 24 fps. Run a **Sound trial** using the shot prompt. Try the endpoints alone, or enable **Storyboard guidance** to guide the movement between them. Your current take stays selected.
2. **Check the landing.** Choose the landing pose on the board and draw a box around the foot. Studio [estimates the matching frame](apps/frontend/src/features/studio/previs/beatMatch.ts) using visual similarity. Step through the trial to verify contact.
3. **Change the timing.** Under **Extract drawings from trial**, choose **Time the action** and extract the frames. If the foot lands on frame 16, [pin that pose to frame 14](apps/frontend/src/features/studio/previs/TrialCadence.tsx) in a shorter drawing sequence. Preview the new spacing before saving. The original clip and its sound stay intact.

The canvas width and height must each be multiples of 32, up to 4096 pixels. Studio takes a snapshot of the board at submission, so the endpoints and motion guide use the same frames.

### Turn an image into a shot

In **Image Studio**, generate a picture from text with Qwen-Image 2.1 or mask a region to edit it. Send the image to Video Studio as the first frame or a reference. Keep the character or setting in the asset library for the next shot.

![A neon bookshop in Image Studio with three takes and the generation settings](docs/images/image-studio.webp)

### Compare the same moment across takes

In **Video Studio**, describe the subject, action, camera move and ambient sound. Start with text, set first and last frames or attach image, video and audio references. Render up to eight variants at once. With two or more playable takes, open **Compare view** to synchronize up to six views, including an optional reference clip.

![Island and meadow takes linked to a single playhead in Compare view](docs/images/shot-takes-compare.webp)

Press Space to play or pause. Step one frame with the left and right arrows, or hold Shift to move half a second. With the relevant pipelines installed, **Fix** can restore detail, interpolate frames, replace audio, redo part of a shot or extend it.

### Cut and export

Switch to **Edit** to continue on the same timeline. Pick material in the Source monitor on the left and watch the cut in the Program monitor on the right. Trim clips, add transitions, grade color, mix sound and add captions or graphics. With speech models installed, you can also transcribe dialogue or dub one line.

![A temple clip in Source, the island shot in Program and the multitrack timeline below](docs/images/edit-workspace.webp)

In **Export**, choose the whole sequence or the range between In and Out, then set the size and quality of the MP4. Exchange cuts via OpenTimelineIO (OTIO), or take the project and its media to another Studio installation in a portable archive.

![Export range, output size, quality, interchange and portable archive controls](docs/images/export-dialog.webp)

## What runs when you render

| Stage | What Studio does |
| --- | --- |
| Route selection | Automatic mode looks for a ready eight-step H3 PAI pipeline matching the inputs. Choose [text](examples/pipelines/t2va-local.json), [first and last frames](examples/pipelines/fl2va-local.json) or [media references](examples/pipelines/ref2va-local.json). You can also select another configured route manually. |
| Scheduling | The Controller serves the UI and API, freezes step settings on submission and schedules work by dependency and available resource group. Each compute host runs a Node that isolates components in separate processes. Open **Render** to inspect progress, stage timings and the inference recipe. |
| Changing the prompt | The [video encoder](runtimes/h3/src/phasyn_h3/recipe/runtime/board_cache.py) can reuse storyboard encodings when the pixels and encoder settings match. |
| Changing the seed | The [output cache](packages/controller/src/phasyn_controller/runner/output_cache.py) can reuse the same prompt encoding. For eligible steps it checks inputs, parameters, loaded model, runtime and source files, then records the original call. The default limits are 256 entries and 64 GiB. |
| Picture and sound | H3 denoises video and audio latents together, decodes them separately and combines the streams. |
| Delivery | Edit with proxies if needed. Export composites frames from the original media, mixes audio at 48 kHz and checks picture and sound duration for the H.264/AAC MP4. |

## Optional tools and models

The installer checks video, image generation, vision and upscaling separately. Advanced tools need their own components or weights. See the [pipeline examples](examples/pipelines/).

- **Reference detail** can be set independently of the output size. The Ref2VA examples set the short edge of reference images to [736 px](examples/pipelines/ref2va-local-ref736.json) (recommended) or [1024 px](examples/pipelines/ref2va-local-ref1024.json).
- **Finishing** includes SeedVR2 restoration, RIFE interpolation, Anime4K 2× upscaling and Wan retakes or extensions. The optional [face preservation pipeline](examples/pipelines/finish-take-facekeep-local.json) is off by default and blends the original face back into the restored frames. It rejects shots with multiple characters or faces that are too small. Send artwork to Krita and bring hand-painted changes back into Studio.
- **Character sources** can be folders or novel-studio collections. Under `phasyn-studio sources`, `sync` adds entries and images to a local mirror and `cast` writes selected material to the Studio project. Both leave the external source untouched.
- **Inference Studio → LoRA training** needs H3 weights, training components and a GPU with ample memory. Add footage you have the right to train on and describe the style. Studio splits, filters and captions clips, masks subtitles and watermarks, holds out evaluation clips and saves checkpoints for resuming training. With an H3 render route, compare strengths using the same prompt and seed before keeping a LoRA. A video model accepts up to four LoRAs, including at most one accelerator.

## Install

Use Linux with an NVIDIA driver that supports CUDA 13.0 (R580 or newer). Without a GPU, only the interface is available. Allow about 200 GB for video weights, 31 GB for image generation and 8 GB for vision. Qwen-Image generation requires x86_64.

Previously tested hardware includes the RTX 3060, RTX 5080 and DGX Spark (GB10). Check the install plan for the features available on your machine.

Start with uv and Git. The dry run prepares a project virtual environment and shows GPU assignments, disk space, missing weights and licenses. The next command installs and starts the services after you accept the plan.

```sh
git clone https://github.com/phasyn/phasyn-studio.git
cd phasyn-studio
./install.sh --dry-run
./install.sh
```

Open <http://127.0.0.1:8080>. See [hardware and installer options](INSTALL.md), [manual setup](docs/install.md) or the [AI agent installation guide](docs/agent-install.md).

<details>
<summary>Copy an installation request for your AI agent</summary>

```text
Install Phasyn Studio for me by following https://github.com/phasyn/phasyn-studio/blob/main/docs/agent-install.md
```

</details>

## License

- Phasyn Studio is open source under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for name and logo restrictions.
- The AI models are not included. Each has its own license. MiniMax-H3
  and the videos it makes may not be used or shown in the EU, the UK, South Korea or the US, and Qwen-Image 2.1 is for non-commercial use only.
- Videos made with MiniMax-H3 may not be used to train other AI models.
- Only use pictures, clips and voices you have the rights to, and do not pass off AI-made content as real or as someone
  else. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- The demo characters are fan designs from the online community by ZipZipPipe and 上善無形 (溟月). All rights remain with the original creators, and they appear here only as a non-commercial demo.
