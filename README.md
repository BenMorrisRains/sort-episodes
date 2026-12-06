# sort-episodes

Identify raw TV disc rips by **looking at the video**, then rename them for Plex or Jellyfin.

When you rip a TV season with MakeMKV you get files like `B1_t00.mkv`, `B1_t01.mkv`. The track numbers
often don't follow episode order, the disc labels may not match disc order, and most episodes of a show run
within a minute of each other. Filename renamers and run-time matching can't tell which rip is which.

sort-episodes makes two contact sheets for each file and asks a vision model (Claude by default, or your own) to match them against the season's
episode list from [TVmaze](https://www.tvmaze.com/api), including guest stars, writers and directors:

- **overview**: 12 frames spread across the episode
- **credits**: one frame every 6 seconds over the first ~7 minutes

The credits sheet does most of the work. An on-screen "Guest starring Chris Mulkey" usually narrows a season
down to exactly one episode.

```
-> B1_t02.mkv  (42:04)
   grabbing frames...
   asking Claude Code...
   => E03 (high) The opening credits read "Guest starring Chris Mulkey" and "Justin Chatwin", who are
      guest stars only in "Further Instructions". The frames also match that episode's plot.

================ PLAN
RENAME  B1_t02.mkv
     -> Lost (2004)/Season 03/Lost (2004) - S03E03 - Further Instructions.mkv   [high] ...
```

It also:

- **Skips files still being copied**, including macOS Finder copies over SMB, which keep the original mtime.
- **Flags partial copies** that are much shorter than the season's other episodes.
- **Detects duplicates** of episodes you already have, by hashing frames.
- **Handles double-length files**, such as a two-hour finale, naming them `S02E23-E24`.
- **Refuses to rename** on conflicts, low confidence or an existing target, and shows you the plan first.
- **Re-checks** episodes that are already named, with `--verify`.

## Quick setup with an AI agent

**Claude Code** (2.1.275 or later). Install the plugin, then ask Claude to "set up sort-episodes":

```
/plugin install sort-episodes --marketplace BenMorrisRains/sort-episodes
```

From a shell, the same line is `claude plugin install sort-episodes --marketplace BenMorrisRains/sort-episodes`.
The plugin adds a skill that installs the tool, runs `sort-episodes --check`, fixes what's missing, asks
which vision model you want, and always shows you a dry-run plan before renaming anything.

**Any other agent** (Codex, Cursor, Gemini CLI, ...). Paste this:

```
Set up sort-episodes for me by following https://github.com/BenMorrisRains/sort-episodes/blob/main/AGENTS.md
```

The agent will still ask before installing system packages, picking a paid model or editing your shell
profile. To do it by hand instead, follow the steps below.

## Setup

These steps take about ten minutes. sort-episodes was developed on Linux and should also work on macOS.
Windows hasn't been tested.

### 1. Install Python 3.9 or newer

Check with `python3 --version`. If it's missing: on Ubuntu/Debian `sudo apt install python3 python3-pip`,
on macOS `brew install python`.

### 2. Install ffmpeg

sort-episodes uses ffmpeg to measure video lengths and grab frames.

| System | Command |
|---|---|
| Ubuntu / Debian | `sudo apt install ffmpeg` |
| Fedora | `sudo dnf install ffmpeg` |
| macOS | `brew install ffmpeg` |

Check with `ffmpeg -version`. If you can't install ffmpeg but run Plex Media Server on the same machine,
sort-episodes finds and uses Plex's bundled copy automatically. To use an ffmpeg somewhere else, set
`SORT_EPISODES_FFMPEG=/path/to/ffmpeg`.

### 3. Install sort-episodes

```
pipx install git+https://github.com/BenMorrisRains/sort-episodes
```

[pipx](https://pipx.pypa.io) puts the command on your `PATH` in its own environment (`sudo apt install pipx`
or `brew install pipx`). A plain `pip install` also works inside a virtual environment, but newer Ubuntu,
Debian and Homebrew Pythons refuse it outside one. It is also a single file: you can install Pillow and copy
`sort_episodes.py` onto your `PATH` as `sort-episodes`.

### 4. Choose a vision model

Each video file is identified by sending two contact-sheet images and the season's episode list to a model
that can read images. Pick **one** of these:

**A. Claude Code** (default; no API key needed). Install [Claude Code](https://claude.com/claude-code) and log
in once by running `claude`. sort-episodes then uses `claude -p` with your existing login.

**B. Claude API.**

```
pipx inject sort-episodes anthropic
export ANTHROPIC_API_KEY=sk-ant-...
```

**C. Any OpenAI-compatible API**, including OpenAI, OpenRouter, Gemini, or a model running on your own machine
with Ollama, LM Studio or vLLM. The model must accept images.

```
export SORT_EPISODES_BACKEND=openai
export SORT_EPISODES_API_BASE=http://localhost:11434/v1   # Ollama; OpenAI is https://api.openai.com/v1
export SORT_EPISODES_API_KEY=...                          # if your server needs one
export SORT_EPISODES_MODEL=qwen2.5vl                      # any vision model the server offers
```

**D. Your own code**, for any other model or service. Copy
[`examples/custom_backend.py`](examples/custom_backend.py), replace the body of its `ask()` function with a
call to your model, and point sort-episodes at it:

```
export SORT_EPISODES_PLUGIN=~/my_backend.py
```

`ask(prompt, images, schema, model)` gets the full prompt, the two image paths and the JSON schema the
answer must follow, and returns either a dict or the model's raw text containing the JSON. The template's
docstring explains each argument.

Put the `export` lines in your `~/.bashrc` or `~/.zshrc` so they persist. Each file costs one model request
with two images. Small local models are much less accurate than large ones at reading credits, so check
the plan carefully before you confirm.

### 5. Lay out your files

Put each season's rips in a Plex-style folder, named `Show Name (Year)` so the right show is found on
TVmaze:

```
TV/
  Lost (2004)/
    Season 03/
      B1_t00.mkv
      B1_t01.mkv
```

Optionally set `export SORT_EPISODES_LIBRARY=~/TV` (your TV folder) so you can run it on the whole library or
pass show names relative to it.

### 6. Check your setup

```
sort-episodes --check
```

This prints `OK` or `MISSING` for Python, Pillow, ffmpeg, your vision model, TVmaze and the library folder,
with the fix for each missing piece.

### 7. Try a dry run

```
sort-episodes --dry-run "TV/Lost (2004)"
```

This identifies every file and shows the plan without renaming anything.

## Usage

```
sort-episodes --dry-run "TV/Lost (2004)"     # see the plan, rename nothing
sort-episodes "TV/Lost (2004)"               # show the plan, ask, then rename
sort-episodes --yes "TV/Lost (2004)"         # rename high-confidence matches without asking
sort-episodes --verify "TV/Lost (2004)"      # re-check already-named episodes
sort-episodes --library ~/TV                 # everything in the library
```

| Option | Environment variable | Meaning |
|---|---|---|
| `--library DIR` | `SORT_EPISODES_LIBRARY` | TV library root. Lets you pass show names relative to it. |
| `--season N` | | Season for files sitting directly in the show folder |
| `--backend NAME` | `SORT_EPISODES_BACKEND` | `auto` (default), `claude-code`, `api`, `openai` or `custom`. `auto` uses the Claude API if `ANTHROPIC_API_KEY` is set, otherwise Claude Code. |
| `--model ID` | `SORT_EPISODES_MODEL` | Model name for the chosen backend |
| `--plugin FILE` | `SORT_EPISODES_PLUGIN` | Python file with your own `ask()` function (implies `custom`) |
| | `SORT_EPISODES_API_BASE`, `SORT_EPISODES_API_KEY` | OpenAI-compatible server URL and key |
| | `SORT_EPISODES_FFMPEG` | Path to a specific ffmpeg binary |
| `--check` | | Check the setup and say how to fix what's missing |

Files are renamed to `Show (Year) - SNNEMM - Title.ext`, which Plex, Jellyfin and Emby all read.
Episodes are matched only against episodes the season folder doesn't already have. After renaming, rescan
the library in your media server.

## Troubleshooting

Run `sort-episodes --check` first.

- **`sort-episodes needs ffmpeg`**: install ffmpeg (step 2) or set `SORT_EPISODES_FFMPEG`.
- **`No vision model configured`**: pick a backend in step 4.
- **`skip ...: still being copied`**: the file's size is still changing. Run again when the copy finishes.
- **`no 'Season NN' folder`**: move the files into `Season 01` etc., or pass `--season N`.
- **Permission errors when renaming**: the folder must be writable by the user running sort-episodes. Files
  copied over a network share are often owned by another user.
- **Low-confidence or wrong matches with a local model**: try a larger vision model, or the Claude backends.

## Privacy

Frames from your video files are sent to the model provider you choose (Anthropic by default; nothing leaves
your machine if you use a local model). Show names and season numbers are sent to TVmaze. Frame hashes for
duplicate checks are cached in `~/.cache/sort-episodes/`.

## Limitations

- TV only. Movies aren't supported yet.
- It relies on TVmaze's episode numbering. If your discs follow DVD order and TVmaze lists broadcast order,
  check the plan before you confirm.
- Shows without on-screen guest credits are matched on plot alone, which gives lower confidence.

## License

MIT
