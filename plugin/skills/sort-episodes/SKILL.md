---
name: sort-episodes
description: Install, set up and run sort-episodes, which identifies raw TV disc rips (MakeMKV files like B1_t00.mkv, or any unnamed episode files) by looking at their frames and opening credits, then renames them to "Show (Year) - S01E03 - Title.mkv" for Plex, Jellyfin, Emby or Kodi. Use when the user asks to set up sort-episodes, or to identify, check, sort or rename TV episode video files.
---

# sort-episodes

sort-episodes is a command-line tool. It sends contact sheets of each video file, together with the
season's episode list from TVmaze, to a vision model, then renames the files. It never renames
anything until the user has seen the plan.

Project page and full README: https://github.com/BenMorrisRains/sort-episodes

## Setting it up

Work through these steps in order. Ask the user before installing system packages, choosing a paid
model, or editing their shell profile.

### 1. Install the command

If `sort-episodes --version` already works, skip to step 2.

Prefer pipx: it works on systems that block a plain `pip install` (Ubuntu 23.04+, Debian 12+, Homebrew Python).

```
pipx install git+https://github.com/BenMorrisRains/sort-episodes
```

If pipx is missing, install it (`sudo apt install pipx` or `brew install pipx`, then `pipx ensurepath`).
Otherwise use a virtual environment: `python3 -m venv ~/.venvs/sort-episodes && ~/.venvs/sort-episodes/bin/pip install git+https://github.com/BenMorrisRains/sort-episodes`, and link
`~/.venvs/sort-episodes/bin/sort-episodes` onto the PATH.

### 2. Run the checker

```
sort-episodes --check
```

It prints `OK` or `MISSING` for Python, Pillow, ffmpeg, the vision-model backend, TVmaze and the library
folder. Each `MISSING` line comes with a `fix:` line. Apply the fixes and run it again until it prints
"All set". Notes on the fixes:

- **ffmpeg**: `sudo apt install ffmpeg` (Debian/Ubuntu), `sudo dnf install ffmpeg` (Fedora),
  `brew install ffmpeg` (macOS). `sudo` needs a password, so if you can't enter one, ask the user to run the
  command themselves in their terminal. If Plex Media Server is installed, sort-episodes uses its bundled
  ffmpeg automatically.

### 3. Choose the vision model with the user

Ask the user which one they want. Don't choose a paid API for them.

| Choice | What to set |
|---|---|
| Claude Code (default) | Nothing, if `claude` is on PATH and logged in |
| Claude API | `pipx inject sort-episodes anthropic` and `ANTHROPIC_API_KEY` |
| OpenAI, OpenRouter, Gemini, or a local Ollama / LM Studio / vLLM server | `SORT_EPISODES_BACKEND=openai`, `SORT_EPISODES_API_BASE` (e.g. `http://localhost:11434/v1` for Ollama), `SORT_EPISODES_MODEL` (a model that accepts images), and `SORT_EPISODES_API_KEY` if the server needs one |
| Anything else | Copy `examples/custom_backend.py` from the repo, fill in its `ask()` function, and set `SORT_EPISODES_PLUGIN` to its path |

Never write an API key into a file the user hasn't agreed to. Ask before adding `export` lines to
`~/.bashrc` or `~/.zshrc`, and tell the user to open a new terminal (or `source` the file) afterwards.

### 4. Library folder (optional)

Ask where their TV shows live, and offer to set `SORT_EPISODES_LIBRARY` to that folder.
Run `sort-episodes --check` once more to confirm.

## Using it

Files must sit in `Show Name (Year)/Season NN/`. The year is optional but helps TVmaze find the right show.
If the files are elsewhere, ask the user before moving them.

1. **Always dry-run first** and show the user the plan:
   `sort-episodes --dry-run "<TV folder>/Show Name (Year)"`
2. If the user approves the plan, rename: `sort-episodes --yes "<TV folder>/Show Name (Year)"`.
   `--yes` renames only high-confidence matches. Report anything it skipped (low confidence, duplicates,
   partial copies, name conflicts) and let the user decide about those.
3. To re-check episodes that are already named: `sort-episodes --verify "<show folder>"`.
4. Files sitting directly in the show folder: add `--season N`.

After renaming, tell the user to rescan the library in their media server.

## When something goes wrong

- `skip ...: still being copied`: the file is still growing. Wait and run again.
- Permission errors when renaming: the folder isn't writable by this user (common for files copied over
  a network share). Tell the user which folder, and let them fix the ownership or permissions.
- Wrong or low-confidence matches: a small local vision model may be too weak to read credits. Suggest a
  larger model or a Claude backend.
- sort-episodes handles TV only, not movies.
- If you find a bug in sort-episodes itself, tell the user and suggest reporting it at
  https://github.com/BenMorrisRains/sort-episodes/issues rather than patching the installed copy.
