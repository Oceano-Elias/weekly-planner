# Cleanplate

Removes logos, date stamps, text overlays and unwanted objects from photos and videos. Runs entirely on your Mac.

Built for a MacBook Pro M4 Pro with 24 GB of memory. Works on any Apple Silicon Mac with macOS 14 or newer.

Only use it on material you own or are allowed to edit. Removing someone else's watermark to use their work without a
licence is copyright infringement in most countries.

## Start

```bash
cd watermark-studio
./setup_and_run.sh
```

The first run installs Python 3.12 and ffmpeg through Homebrew if they are missing, creates `.venv`, installs pinned
packages and opens <http://127.0.0.1:7860>. Later runs go straight to the app.

Models download the first time you use them and are cached in `~/.cache/huggingface`. To fetch everything except FLUX up
front (about 9 GB):

```bash
./setup_and_run.sh --download          # all default models
./setup_and_run.sh --download flux     # optional, another 9.6 GB
```

After that the app needs no internet connection. There are no accounts, API keys or telemetry.

## Which mode to use

| Situation | Mode |
| --- | --- |
| Logo, handle, caption or date on sky, walls, water, grass | **Fast** (LaMa) |
| Overlay across a face, hair, fabric or fine texture | **Studio Pro** (SDXL) |
| Large object in front of a complex background | **Studio Pro**, with a short description of what belongs behind it |
| Video | Fast only; the mark must stay in one place |

Start with Fast. If the result looks smeared, press **Discard**, switch to Studio Pro and run it again on the same mask.

**Presets** find the overlay, build the mask and set suitable values in one click. Always check the red mask before you
press **Remove**. The *Diagonal text grid* preset reads text in overlapping close-ups; it can miss words that are cut
off at the image edge or very faint, so touch those up with the brush.

**Click to select** uses the part of the image you can see. Zoom in on a small mark before clicking and the mask gets
correspondingly finer.

## Memory

The app limits its GPU use to 14 GB, which leaves about 2 GB for the server and image buffers inside the 16 GB target.
PyTorch enforces the limit strictly: a job that would exceed it fails with a message instead of making macOS swap. MLX
(FLUX) treats it as a target.

| Mode | Model weights in memory | Working memory | Expected peak |
| --- | --- | --- | --- |
| Fast (LaMa) | 0.2 GB | 0.9 GB for a 1024 px area, 2.0 GB for 1536 px (measured) | about 2.5 GB |
| Click to select (SAM 2) | 0.2 GB | under 1 GB | about 1 GB |
| Auto-detect (Florence-2 Large) | 3.1 GB | about 1 GB | about 4 GB |
| Studio Pro, SDXL (float16) | 7.1 GB | 2 to 4 GB | about 10 GB |
| Studio Pro, FLUX Fill (4-bit) | 9.6 GB | 2 to 3 GB | about 12.5 GB |

Weights follow from the file sizes. Unless marked as measured, working memory is an estimate: it has not been measured on
an M4 Pro. The live figure is in the top bar.

How it stays there:

- SDXL and FLUX are never loaded together, and Florence-2 is unloaded before either one loads.
- LaMa and SAM 2 are small enough to stay loaded, so repeated Pro runs do not reload the big model.
- Large images are never sent to a model whole. Only the masked area plus its surroundings is, in tiles if necessary.
- One worker thread runs all jobs, so two jobs can never add up.
- **Free memory** in the top bar unloads everything. Each unload runs `gc.collect()` and `torch.mps.empty_cache()`.

To change the limit: `STUDIO_GPU_BUDGET_GB=10 ./setup_and_run.sh`.

## Keyboard shortcuts

| Tools | | Mask | | View and output | |
| --- | --- | --- | --- | --- | --- |
| `B` | Brush | `A` | Auto-detect | `⌘Return` | Remove |
| `E` | Eraser | `⌘Z` / `⇧⌘Z` | Undo / redo | `C` | Before / after slider |
| `R` | Rectangle | `I` | Invert | Hold `\` | Show the source |
| `S` | Click to select | `⌫` | Clear | `K` | Keep result and continue |
| `H` or hold `Space` | Pan | `M` | Overlay, matte, hidden | `0` / `1` | Fit / actual pixels |
| `[` `]` | Brush size | `⌥` click | Exclude (click to select) | `+` `−` | Zoom |
| `⌥` drag | Erase | `Return` / `Esc` | Add / discard selection | `⌘O` / `⌘S` | Open / export |

Pinch or `⌘`-scroll zooms, two-finger scroll pans, `⌘V` pastes an image, `?` shows this list.

## How a removal works

1. The mask is expanded, then feathered *outwards*. Feathering inwards would blend the watermark back in.
2. Masked areas are grouped. Each group is cropped with surrounding context (256 px for Studio Pro).
3. Fast fills the crop at native resolution. Studio Pro starts from that fill and repaints it at about 1024 px. Large
   text patterns are processed in native-resolution tiles; large solid objects get one overall pass and then a detail
   pass in tiles.
4. The result is colour-matched and blended back with Poisson (`cv2.seamlessClone`) or a feathered edge.

Every pixel outside the feathered mask is copied from the original, bit for bit. The tests check this. PNG export and WebP
at quality 100 are lossless. JPG re-compresses the whole picture, and 16-bit files are reduced to 8 bits.

Videos are re-encoded to H.264 (CRF 16) because there is no way to change part of a frame without it. AAC, MP3, AC-3, ALAC
and Opus audio is copied unchanged; other formats are converted to AAC. HDR colour is kept but reduced to 8 bits.

## Licences of the models

| Model | Licence | Commercial use |
| --- | --- | --- |
| LaMa, SAM 2.1 | Apache-2.0 | Yes |
| Florence-2 | MIT | Yes |
| SDXL Inpainting | OpenRAIL++-M | Yes, within its use restrictions |
| FLUX.1 Fill [dev] | [FLUX [dev] Non-Commercial](https://bfl.ai/legal/non-commercial-license-terms) | Running the model for revenue-generating work needs a paid licence |

This is why SDXL is the default for Studio Pro.

## Where this differs from the usual recipes

- **LaMa is a native PyTorch module** (`engine/lama_net.py`), not `simple-lama-inpainting` or `iopaint`. Those need
  `torch.jit.load`, which PyTorch 2.16 no longer has, and NumPy and Pillow versions that conflict with mflux. The port
  matches the original checkpoint to within 1e-5.
- **LaMa checks itself on Metal** at first load. If your PyTorch and macOS combination computes FFTs incorrectly, only the
  FFTs move to the CPU.
- **SDXL is loaded by class**, because `AutoPipelineForInpainting` currently fails to import with PyTorch 2.16.
- **Florence-2 comes from `florence-community`**: same weights, in the format current `transformers` supports without
  running code from the model repository.
- **ffmpeg is called directly** instead of through `ffmpeg-python`, and also decodes the frames. OpenCV's reader ignores
  colour metadata and lets audio drift on variable-frame-rate phone footage.

## Project layout

```
watermark-studio/
├── setup_and_run.sh        install and start
├── app.py                  launcher, model downloads
├── requirements.txt        direct dependencies (constraints.txt pins the rest)
├── backend/
│   ├── main.py             HTTP API
│   ├── jobs.py             single-worker queue, progress, cancellation
│   ├── schemas.py          request validation
│   ├── storage.py          uploaded files and edit history
│   └── static/             built interface, so Node.js is not needed
├── engine/
│   ├── device.py           Metal selection, memory limits
│   ├── manager.py          loads and evicts models
│   ├── registry.py         pinned model versions, downloads
│   ├── pipeline.py         crop, tile, repaint, stitch
│   ├── lama.py, lama_net.py    Fast mode
│   ├── sdxl.py, flux_fill.py   Studio Pro
│   ├── florence.py, detection.py, presets.py   auto-detect
│   ├── sam2.py             click to select
│   ├── video.py            frame-by-frame removal
│   └── batch.py            folder queue and ZIP
├── utils/                  masks, blending, image files, ffmpeg
├── frontend/               React, Vite and Tailwind source
└── tests/
```

Opened files and results are kept in `workspace/` and deleted at the first start after 24 hours. Export what you want to
keep.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests

cd frontend && npm install
npm run dev      # http://localhost:5173, needs app.py running
npm run build    # writes backend/static
```

## Troubleshooting

- **"needed more memory than the app allows itself"**: use Fast, or mask a smaller area.
- **Studio Pro invents an object**: lower *Reinvention*, describe the background, or change *Variation*.
- **A faint outline remains**: raise *Expand* by a few pixels and remove again.
- **Top bar says "CPU only"**: `.venv` was built with an Intel Python. Delete `.venv` and run the script again.
- **Video is unavailable**: `brew install ffmpeg`, then restart.
