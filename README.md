# Phasyn Studio

**English** | [繁體中文](README.zh-Hant.md) | [日本語](README.ja.md) · [Website](https://phasyn.dev/en/) · [Install](#install)

Make short films with sound on your own computer. Block a scene, plan the camera move, then let MiniMax-H3 generate picture and sound together. Keep alternate takes for each shot as you cut the film. Image Studio and Video Studio share a project and an asset library.

![Four shots, a take in the monitor, its prompt and the film timeline in Video Studio](docs/images/shot-workspace.webp)

*These screenshots show the English interface in v1.2.0. The sample project uses stills from the [Phasyn showcase](https://phasyn.dev/en/showcase/) as clips. The prompts and settings illustrate the controls.*

## From storyboard to finished film

### Block the scene and try a short render

Open **Shot → Notes → Shot previsualization**. Under **Layers & camera**, arrange drawings, images and 3D puppets. Set keys for position, scale and camera movement. To hold a pose for two more frames, move the next drawing two frames later and keep the camera keys in place. **Blocking** lets you place up to eight actors and compare their positions with the end of the previous shot to catch jumps across the cut.

![Drawing holds, layer keys and camera controls in Shot previsualization](docs/images/shot-previs.webp)

With a compatible [H3 trial pipeline](examples/pipelines/previs-fl2va-local.json), select 22, 39 or 56 frames of a color board at 24 fps and use the shot prompt for a **sound trial**. Set just the first and last frames to let H3 fill in the action, or use storyboard guidance to follow the beats in between. Compare the trial frame by frame and bring drawings back for another pass. The trial leaves your chosen take in place.

<details>
<summary>What guides a trial, and how do you check the timing?</summary>

- The canvas width and height must each be multiples of 32, up to 4096 pixels. Studio freezes the board for the trial, so the endpoints and motion guide come from the same frames. The [video encoder](runtimes/h3/src/phasyn_h3/recipe/runtime/board_cache.py) can reuse encoded drawings when the pixels and encoder settings match, even if the prompt changes.
- To check when a foot lands, select its pose and mark the foot in the picture. Studio [estimates the timing](apps/frontend/src/features/studio/previs/beatMatch.ts) from visual similarity. Check the frames yourself if the match is ambiguous. You can pin poses to new frames in a shorter cut while preserving the original footage and sound.

</details>

### Start a shot from a picture

Use **Image Studio** to generate a picture from text with Qwen-Image 2.1 or edit part of an existing picture with a mask. Send the result to Video Studio as a reference or the first frame. Reuse characters and scenes across shots.

![A neon bookshop in Image Studio with three takes and the generation settings](docs/images/image-studio.webp)

### Compare the same instant across takes

In **Video Studio**, describe the subject, action, camera and ambient sound. Start with text, give the shot a first and last frame, or supply image, video and audio references. Render up to eight variants at once. With two or more playable takes, open **Compare view** to watch up to six synchronized views, including the optional reference clip.

![Island and meadow takes linked to a single playhead in Compare view](docs/images/shot-takes-compare.webp)

Press Space to play or pause. Step one frame with the left and right arrows, or hold Shift to move half a second. After picking a take, use **Fix** to restore detail, interpolate frames, replace audio, redo part of the shot or extend it, depending on the pipelines installed.

### Edit and deliver

Switch to **Edit**. Pick material in the Source monitor on the left and see the cut in the Program monitor on the right. The timeline carries over from Shot. Trim clips, add transitions, grade color, mix sound and add captions or graphics. With speech models installed, you can also transcribe dialogue or dub an individual line.

![A temple clip in Source, the island shot in Program and the multitrack timeline below](docs/images/edit-workspace.webp)

In **Export**, choose the entire sequence or the range between In and Out, then set size and quality for an MP4. Exchange cuts with another editor via OpenTimelineIO (OTIO), or take the project and its media to another Studio installation in a portable archive.

![Export range, output size, quality, interchange and portable archive controls](docs/images/export-dialog.webp)

## How a shot renders

| Stage | What Studio does |
| --- | --- |
| Route selection | Automatic mode looks for a ready eight-step H3 PAI pipeline that matches the inputs. Choose [text](examples/pipelines/t2va-local.json), [first and last frames](examples/pipelines/fl2va-local.json) or [media references](examples/pipelines/ref2va-local.json). You can also select another configured route manually. |
| Scheduling | The Controller serves the UI and API, freezes step settings at submission and schedules work by dependencies and available resource groups. A Node on each compute host runs components in separate processes. Open **Render** for job status, stage timings and the inference recipe. |
| Reuse | Only steps that declare reusable outputs can use the [output cache](packages/controller/src/phasyn_controller/runner/output_cache.py). Studio matches input content, parameters and the loaded model and runtime, checks the original files and records which call produced them. Changing only the seed can reuse the prompt encoding. The default limits are 256 entries and 64 GiB. |
| Picture and sound | H3 denoises video and audio latents together, decodes them separately and combines the streams. Eligible eight-step FP8 PAI runs in approximate mode use [native sparse attention](runtimes/h3/src/phasyn_h3/attention_plan.py) by default and need a local nvcc compiler. The first two steps and the first block stay dense. Set `ext_attn` to `false` for dense attention. |
| Delivery | The editor can preview proxies. Export composites frames from the original media, mixes audio at 48 kHz and checks picture and sound duration for the H.264/AAC MP4. |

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

- Phasyn Studio is open source under the [Apache License 2.0](LICENSE). The names and logos are not; see [NOTICE](NOTICE).
- The AI models are not included. Each has its own license, and they limit where and how you may use them: MiniMax-H3
  and the videos it makes may not be used or shown in the EU, the UK, South Korea or the US, and Qwen-Image 2.1 is for non-commercial use only.
- Videos made with MiniMax-H3 may not be used to train other AI models.
- Only use pictures, clips and voices you have the rights to, and do not pass off AI-made content as real or as someone
  else. Details: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- The demo characters are fan designs from the online community by ZipZipPipe and 上善無形 (溟月); all rights remain with the original creators, and they appear here only as a non-commercial demo.
