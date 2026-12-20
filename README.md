# utileefy

Everyday file chores (images, PDFs, Markdown, audio and video) from one
command line, from a drag-and-drop page in your browser, or from an AI
assistant over MCP. Everything runs on
your own machine: files never leave it, except for the two optional OpenAI
features you have to switch on with a key.

- **Images:** convert between formats (HEIC, SVG, WebP, ICO…), resize, remove
  backgrounds, build a favicon/app-icon bundle, combine into a PDF.
- **PDFs:** inspect, render pages to images, split, merge, convert to an
  editable Word document, detect layers, OCR.
- **Markdown:** to a styled PDF, with a table of contents and page headers.
- **Audio/video:** a speaker-labelled transcript with local Whisper, then
  rename the speakers or reshape it without transcribing again.
- **Frames from video:** stills from a video at the times you choose, per
  range (`n=…` stills or `every=…` seconds, e.g. `0:00-0:30 n=3; 5:00-5:20
  every=2`); optionally AI describes each still or answers a question (OpenAI).
- **Walkthrough report:** drop a product walkthrough recording (and optionally
  its transcript from Transcribe) and get every request, question, issue and
  comment with who said it, their exact words and screenshots, as Word, PDF,
  Markdown and JSON. Uses OpenAI (`OPENAI_API_KEY`); transcription runs locally
  first.

Run it for yourself, or as a small invite-only server for a few people:
see [SELF-HOSTING.md](SELF-HOSTING.md).

## Setup

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/gevikn/utileefy.git
cd utileefy
uv sync --all-extras                       # everything
uv sync --extra web --extra transcribe     # …or pick what you need
```

| Extra | Adds |
|---|---|
| `web` | the browser UI (Django + waitress) |
| `ocr` | `pdf ocr` (pytesseract) |
| `svg` | SVG input (cairosvg) |
| `transcribe` | `media transcribe` (faster-whisper + sherpa-onnx speaker diarization) |
| `cuda` | NVIDIA libraries so Whisper runs on the GPU; the CPU works without them, just slower |
| `mcp` | `utileefy mcp`, the operations as tools for AI assistants |

Some features need a system tool as well:

- **Tesseract** for `pdf ocr`.
- The **Cairo** library for SVG input.
- **ffmpeg** for anything audio or video.
- An **`OPENAI_API_KEY`** for `image translate` and `media transcribe --engine openai`.
  It can come from the environment or from a `.env` file.

PDF pages are rendered with PDFium, so Poppler isn't needed.

To run it as `utileefy` from anywhere, put the repo's `scripts/` folder on your
PATH. `utileefy.bat` and `utileefy.sh` run against the checkout. You can also
install a standalone copy with `uv tool install .`.

Transcription models (about 3.2 GB for `large-v3` plus the CAM++ speaker model)
download on first use. They go to `%LOCALAPPDATA%\transcriber\models` on
Windows and `~/.cache/transcriber/models` elsewhere.

## CLI

```
utileefy <image|pdf|markdown|media|transcript> <operation> INPUT... [options]
```

INPUT can be files or folders; pass `-r` to include subfolders. Files of the
wrong kind are skipped with a note. Results go to `./utileefy-out` unless you
pass `-o DIR`. The exit code is 1 if any input failed.

| | Operation | What it does |
|---|---|---|
| image | `info` | dimensions, format, colour mode, DPI, transparency, camera / date / GPS metadata |
| | `convert` | to png/jpeg/gif/bmp/tiff/ico/webp/svg/pdf; `-s 256` / `-s 1200x400` resizes, `-t` removes the background, `-d` sets PDF dpi |
| | `remove-bg` | a transparent PNG with the background removed |
| | `bundle` | a zip of favicons, app icons, ICO and SVG in every common size (`-t` adds a transparent set) |
| | `to-pdf` | all inputs combined into one PDF, in order (`-n name.pdf`) |
| | `translate` | OpenAI image edit, e.g. `--prompt "Translate text to English, convert inches to mm"` |
| pdf | `info` | pages, page sizes (named: Letter, A4, ARCH D…), text layer or scanned, layers, metadata |
| | `to-images` | render pages (`-f png\|jpeg\|tiff\|webp`, `-d 300`, `-p 1-3,7`) |
| | `split` | chunks of `--every N` pages |
| | `merge` | inputs joined, in order |
| | `to-docx` | an editable Word document (`-p` for some of the pages) |
| | `layers` / `analyze` | detect OCG layers / classify content and suggest layers (JSON) |
| | `ocr` | Tesseract text boxes (JSON); `--visualize` draws them on the page images |
| markdown | `info` | title, words, headings, tables, code blocks |
| | `to-pdf` | a styled PDF (`--style`, `--toc`, `--header "title:left,pageno:right"`, …) |
| media | `info` | duration, container, audio/video streams, tags (ffprobe) |
| | `transcribe` | speaker-labelled JSON and text transcript; `-n 3` speakers (pass it if you know it), `-f turns`, `--speaker-names "1=Ana,2=Ben"`, `-m large-v3`, `--batched` |
| | `frames` | stills at the times in `--ranges` (`"0:00-0:30 n=3; 5:00-5:20 every=2"`); `--ai describe\|ask` with `--question`, `--ask-per range` (OpenAI) |
| | `walkthrough` | requests, questions and comments with who said them, quotes and screenshots, as Word, PDF, Markdown and JSON; `--speakers`, `--engine openai`, `--focus` (OpenAI; transcribes locally first) |
| transcript | `info` | source, duration, speakers and their share of the talking, shape, model |
| | `reshape` | rename speakers, or switch between segments and turns, on a finished transcript, instantly |

```bash
utileefy image convert photos/ --to jpeg -s 1600          # a folder of HEICs → JPEGs
utileefy image bundle logo.svg -t
utileefy pdf to-images drawing.pdf -d 150 -p 1
utileefy pdf merge cover.pdf body.pdf -n book.pdf
utileefy media transcribe call.mp4 -n 3 -f turns
utileefy transcript reshape utileefy-out/call.json --speaker-names "1=Ana,2=Ben,3=Chloe"
utileefy ops                                              # list every operation
utileefy image convert --help                             # options for one operation
```

`media transcribe` shows the everyday options. The full set of tuning flags
(beam size, VAD, embedding model, cluster threshold, window shift, cache
cleanup, …) is in the transcriber's own CLI:
`uv run python -m utileefy.media.transcribe.cli --help`.

## Web UI

```bash
utileefy serve            # http://127.0.0.1:8765, and opens a browser tab
```

The home page is a **tool shelf**. It lists every tool by what it's for ("HEIC
to JPG", "Merge PDFs", "Transcribe a meeting", "Name the speakers"…), with a
search box, and each tool has its own page.

- **Drop files on the home page** and it shows the tools that fit them, grouped
  by kind. Picking one carries the files over.
- **On a tool page**, each file shows its kind (judged from its bytes, not its
  name) and a summary such as `1 page · ARCH D · scanned` or
  `2,630 × 2,551 · HEIF · Apple iPhone 14 Pro`; click it for the full details.
  For merging, drag the files into order.
- **Runs happen in the background** with live progress. For a transcription
  that means diarizing, loading the model, and the percentage through the audio
  with the line being recognised. Transcriptions take turns on the GPU.
- **Results** come with previews and downloads. "Keep going with the results"
  offers the tools that fit what came out (a transcript → Name the speakers →
  Readable transcript), so the files don't have to be uploaded again.
- **History** lists past runs, who ran them and what they produced, and can run
  one again.

Each run's files live in a folder under `utileefy-jobs` in the system temp
folder (or wherever `UTILEEFY_JOBS_ROOT` points) and are deleted
after 24 hours; the record of the run stays so the history still lists it.

The UI listens on localhost only. To run it as a server for a few people,
behind a reverse proxy or tunnel with Google sign-in, see
[SELF-HOSTING.md](SELF-HOSTING.md).

### Accounts: invite-only Google sign-in

Set the Google credentials and `UTILEEFY_ADMIN_EMAIL` and the page needs a Google
sign-in. Nobody gets in without an invitation, except the admin.

- **The admin** signs in with the same Google sign-in, never a password, and has the
  **admin site at `/admin/`**: invite people (one email, valid 7 days), pick the tools
  each may use, suspend or delete them, and see usage and the audit log. The admin has
  every tool and no limits.
- **Presets** (for example Family, Client) are templates for tools, limits and space.
  They are copied to a person when applied, so editing one changes no one until you
  press "Apply to everyone on this preset".
- **Limits** are per tool: runs in a rolling 3 hours and a rolling 7 days, each
  optional. A refusal says which limit and when the next run is allowed. Only tools
  that run on the box count.
- **Keys:** a member who uses an OpenAI tool adds their own key on `/settings`. It is
  stored encrypted and unlocked only by a cookie in their own browser; the admin sees
  "set", the member sees the last 4 characters. Members never fall back to the server key.
- **Files:** uploads are kept 24 hours, results 7 days; the largest upload is 2 GB;
  each person has a space allowance from their preset, and the box refuses uploads
  below 15 GB free (with Google sign-in only; laptop mode has no floor).

| Variable | Meaning |
|---|---|
| `UTILEEFY_GOOGLE_CLIENT_ID`, `UTILEEFY_GOOGLE_CLIENT_SECRET` | an OAuth client from Google Cloud, with `http://127.0.0.1:8765/auth/callback` as a redirect URI |
| `UTILEEFY_ADMIN_EMAIL` | the admin's Google email; their first sign-in makes them the admin |
| `UTILEEFY_SECRET_KEY` | a long random string. The session is a cookie signed with it, so without a fixed key every restart signs everyone out |
| `UTILEEFY_DATA_DIR` | where the SQLite database (people, runs, audit) lives. Required with Google sign-in (the app won't start without it); laptop mode defaults to a `utileefy-data` folder next to the jobs folder, in the temp dir |
| `UTILEEFY_TIME_ZONE` | the time zone for times the server shows (e.g. `Europe/London`); defaults to this machine's own |
| `UTILEEFY_TRUST_PROXY` | `1` behind a trusted reverse proxy or tunnel: https comes from `X-Forwarded-Proto` and the client address from `CF-Connecting-IP` or the last `X-Forwarded-For` hop. Only safe when the app can't be reached any other way |
| `UTILEEFY_SITE_URL` | the public address (e.g. `https://tools.example.com`): its host is allowed, its https origin is trusted for form posts, and invitation emails point at it; blank means the address the admin is using |
| `UTILEEFY_ALLOWED_HOSTS` | more host names to answer to, comma-separated; loopback always works |
| `UTILEEFY_EMAIL_HOST`, `UTILEEFY_EMAIL_PORT` | the SMTP server and port (587 uses STARTTLS, 465 SSL; blank host prints invitations to the console) |
| `UTILEEFY_EMAIL_USER`, `UTILEEFY_EMAIL_PASSWORD` | the SMTP login |
| `UTILEEFY_EMAIL_FROM` | the From address of invitations, e.g. `utileefy@example.com` |

It fails closed. Set both Google credentials and the admin email, or none of the three
(laptop mode). Half a configuration, such as one credential or the admin email alone,
stops the app at startup. Changing `UTILEEFY_ADMIN_EMAIL` demotes the previous
admin at the next start or sign-in: they stay a member, without admin rights.

**Laptop mode is unchanged.** With none of the Google or admin settings, every visitor
is the local admin with every tool, no limits and the server key; requests through a
tunnel or proxy are refused. The one limit it keeps is the 2 GB per file; there is
no space allowance and no 15 GB disk floor.

## AI assistants (MCP)

`utileefy mcp` runs an [MCP](https://modelcontextprotocol.io) server over
stdio, so an assistant such as Claude Desktop or Claude Code can use every
operation as a tool on files on your machine. The tools are generated from the
same list as the CLI: `image_convert`, `pdf_merge`, `media_transcribe` and so on,
each with its options as a typed schema.

```bash
uv sync --extra mcp            # plus the extras for the tools you want, e.g. --extra transcribe
claude mcp add utileefy -- uv --directory /path/to/utileefy run --extra mcp utileefy mcp
```

For Claude Desktop and other clients, the same command goes in their MCP
settings:

```json
{
  "mcpServers": {
    "utileefy": {
      "command": "uv",
      "args": ["--directory", "/path/to/utileefy", "run", "--extra", "mcp", "utileefy", "mcp"]
    }
  }
}
```

- **Paths:** tools take absolute paths of files or folders. Results go to
  `output_dir`, by default a `utileefy-out` folder next to the first input, and
  each call returns the paths it wrote plus any data (sizes, page counts,
  metadata) and notes.
- **Nothing paid by default:** runs that call OpenAI cost money on your key, so
  they are off unless you add `--allow-paid` to the command. Without it,
  `image_translate` and `media_walkthrough` are not offered, the OpenAI
  options of `media_transcribe` and `media_frames` are refused, and runs see no
  key at all.
- **Long runs** (transcription) send progress messages while they work.
  Clients that don't show them simply wait.

## Always on, in Docker

The web UI also ships as a Docker image (`ghcr.io/gevikn/utileefy`) with
ffmpeg, Tesseract, Cairo and the CUDA libraries inside, so the host needs
nothing but Docker. Settings go in a `.env` next to `compose.yaml`; start from
[`.env.example`](.env.example).

```bash
docker compose pull && docker compose up -d   # the published image
docker compose up -d --build                  # ...or build it from this checkout
docker compose logs -f                        # watch it
docker compose down                           # stop it
```

The container restarts `unless-stopped`. With Docker Desktop set to start at
sign-in, the UI is at http://127.0.0.1:8765 whenever you're logged in. Don't
run `utileefy serve` on the host at the same time, because both want port 8765
(`--port` picks another).

- **GPU:** transcription runs on the CPU unless you add `compose.gpu.yaml`
  (`docker compose -f compose.yaml -f compose.gpu.yaml up -d`), which gives the
  container every NVIDIA GPU.
- **Models:** they download into the `models` volume on first use. To copy
  them from a cache you already have instead, set `UTILEEFY_MODELS` to it and
  add `compose.host-models.yaml` the same way.
- **Files:** runs live in the `utileefy_jobs` volume. The UI works on uploads,
  so the container doesn't need access to your disks.
- **Settings:** `OPENAI_API_KEY` and the sign-in variables above are read from
  the environment or from a `.env` file next to `compose.yaml`.

The CLI stays on the host, where it works on your files in place.

## Layout

```
src/utileefy/
  registry.py   Operation/Param definitions; execute() keeps one bad input from failing the rest
  ops.py        every operation: thin adapters onto the engines
  kinds.py      image / pdf / markdown / media / transcript detection (by content first)
  inspect.py    the one-line summary and details shown for every file (and `<kind> info`)
  progress.py   progress messages from inside an operation (the UI's live log)
  cli.py        argparse, generated from the registry
  mcp_server.py the MCP server, its tools generated from the registry
  image/        convert, bundle, background removal, detection, to-pdf, translate
  pdf/          render (PDFium), split/merge (pikepdf), docx (pdfplumber, via layout.py),
                layers/ (detect, analyze, OCR)
  markdown/     md → pdf
  media/        transcribe/ (ffmpeg decode, faster-whisper ASR, sherpa-onnx diarization,
                merge, document)
  tools.py      the tool shelf: user-facing tools, each mapped onto an operation
  web/          Django: settings, urls, views, auth (Google sign-in), jobs (files),
                runs (background runs + progress), history, templates + static
scripts/        the utileefy launchers
```

Adding an operation means writing one function in `ops.py` with
`@operation(...)`, and the CLI subcommand and the MCP tool appear on their own
(mark it `paid=` if it calls OpenAI). To put it on the
web shelf, add a `Tool` to `tools.py`; a test fails while any operation shown
in the UI has no tool.

## Tests

```bash
uv run pytest -q
UTILEEFY_TRANSCRIBE_TEST=talk.mp3 uv run pytest -q tests/test_media.py   # + a real transcription of two people
```

## License

MIT, see [LICENSE](LICENSE). Third-party libraries keep their own licences;
none of the Python package's dependencies are GPL or AGPL. The Docker image
also contains Debian's FFmpeg, which is GPL, and NVIDIA's CUDA libraries: see
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
