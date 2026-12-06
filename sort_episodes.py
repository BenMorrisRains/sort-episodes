#!/usr/bin/env python3
"""sort-episodes: identify raw TV disc rips (e.g. MakeMKV's B3_t00.mkv) and rename them for Plex/Jellyfin.

Disc track order rarely matches episode order, and most episodes of a show run
about the same length, so filenames and run times can't tell you which episode
a rip is. sort-episodes looks at the video instead. For every unnamed video
file inside a show folder it:

  1. waits until the file has finished copying,
  2. measures its length (flags partial copies),
  3. checks it isn't a duplicate of an episode you already have,
  4. grabs a contact sheet of frames plus a sheet of the opening credits and
     asks a vision model (Claude by default) to match them against the official episode list from TVmaze
     (guest-star and writer credits usually pin an episode down exactly),
  5. shows you the plan and, once you confirm, renames to
     "Show (Year)/Season NN/Show (Year) - SNNEMM - Title.mkv".

Folder layout expected:  <library>/Show Name (Year)/Season NN/<raw files>

Usage:
  sort-episodes "TV/Lost (2004)"              # one show folder (or any file/folder path)
  sort-episodes --library ~/TV                # the whole library
  sort-episodes --dry-run "TV/Lost (2004)"    # identify only, rename nothing
  sort-episodes --yes "TV/Lost (2004)"        # rename high-confidence matches without asking
  sort-episodes --verify "TV/Lost (2004)"     # re-check already-named episodes
  sort-episodes --season 2 "TV/Some Show"     # files sitting directly in the show folder
  sort-episodes --check                       # is everything installed and configured?

Environment:
  SORT_EPISODES_LIBRARY   default library folder (same as --library)
  SORT_EPISODES_FFMPEG    path to an ffmpeg binary to use instead of the one on PATH
  SORT_EPISODES_BACKEND   auto | claude-code | api | openai | custom (same as --backend)
  SORT_EPISODES_MODEL     model name (same as --model)
  SORT_EPISODES_PLUGIN    Python file with your own ask() function (same as --plugin)
  ANTHROPIC_API_KEY       use the Claude API directly (needs `pip install anthropic`)
  SORT_EPISODES_API_BASE  base URL of an OpenAI-compatible API, for --backend openai
  SORT_EPISODES_API_KEY   key for that API (falls back to OPENAI_API_KEY)
"""
import argparse
import base64
import glob
import importlib.util
import hashlib
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

__version__ = "0.1.0"

CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sort-episodes"
VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".ts"}
NAMED_RE = re.compile(r" - S(\d{2,})E(\d{2,})(?:-?E(\d+))? - ")  # also "S01E24-E25" multi-episode files
SHOW_DIR_RE = re.compile(r"^(?P<name>.+?)(?: \((?P<year>\d{4})\))?$")
SEASON_DIR_RE = re.compile(r"^Season (\d+)$", re.I)
HASH_POINTS = (300, 900)  # seconds; frame hashes used for duplicate detection
DEFAULT_MODEL = "claude-opus-5-5"

# Plex ships its own ffmpeg ("Plex Transcoder"). It only decodes video when
# FFMPEG_EXTERNAL_LIBS points at Plex's downloaded codec folder.
PLEX_TRANSCODERS = [
    ("/usr/lib/plexmediaserver/Plex Transcoder",
     "/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Codecs/*-linux-*"),
    ("/Applications/Plex Media Server.app/Contents/MacOS/Plex Transcoder",
     str(Path.home() / "Library/Application Support/Plex Media Server/Codecs/*-darwin-*")),
]

# ---------------------------------------------------------------- helpers


def log(msg=""):
    print(msg, flush=True)


_FFMPEG = None


def find_ffmpeg():
    """Return (binary, env). Prefers $SORT_EPISODES_FFMPEG, then ffmpeg on PATH, then Plex's bundled copy."""
    env = dict(os.environ)
    override = os.environ.get("SORT_EPISODES_FFMPEG")
    if override:
        return override, env
    system = shutil.which("ffmpeg")
    if system:
        return system, env
    for binary, codecs in PLEX_TRANSCODERS:
        if Path(binary).exists():
            dirs = sorted(glob.glob(codecs), key=os.path.getmtime)
            if dirs:
                env["FFMPEG_EXTERNAL_LIBS"] = dirs[-1] + "/"
            return binary, env
    sys.exit("sort-episodes needs ffmpeg: install it, or set SORT_EPISODES_FFMPEG to an ffmpeg binary.")


def ff(*args, capture=True):
    global _FFMPEG
    if _FFMPEG is None:
        _FFMPEG = find_ffmpeg()
    binary, env = _FFMPEG
    return subprocess.run([binary, "-hide_banner", *args], env=env,
                          capture_output=capture, stdin=subprocess.DEVNULL, timeout=600)


def duration(path):
    out = ff("-i", str(path)).stderr.decode(errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


def fmt(sec):
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def frame_hash(path, t):
    r = ff("-loglevel", "error", "-ss", str(t), "-i", str(path),
           "-vf", r"select=eq(n\,30),scale=360:270", "-frames:v", "1", "-f", "image2", "-")
    if not r.stdout:
        return None
    # A blank frame (black fade at an act break, a title card's flat background)
    # hashes the same in every episode, so it would flag unrelated files as duplicates.
    from PIL import Image
    lo, hi = Image.open(io.BytesIO(r.stdout)).convert("L").getextrema()
    if hi - lo < 24:
        return None
    return hashlib.md5(r.stdout).hexdigest()


def hashes(path, dur, cache):
    st = path.stat()
    key = f"v2|{path}|{st.st_size}|{int(st.st_mtime)}"  # v2: blank frames skipped
    if key not in cache:
        cache[key] = [frame_hash(path, t) if t < dur - 5 else None for t in HASH_POINTS]
    return cache[key]


def overview_sheet(path, dur, out, tmp):
    """12 frames spread across the episode, tiled 4x3."""
    from PIL import Image
    tiles = []
    for i in range(12):
        t = dur * (0.04 + 0.92 * i / 11)
        f = Path(tmp) / f"ov{i}.jpg"
        ff("-loglevel", "error", "-y", "-ss", f"{t:.1f}", "-i", str(path),
           "-vf", r"select=eq(n\,15),scale=480:360", "-frames:v", "1", str(f))
        if f.exists():
            tiles.append(Image.open(f))
    sheet = Image.new("RGB", (480 * 4, 360 * 3))
    for i, im in enumerate(tiles):
        sheet.paste(im, ((i % 4) * 480, (i // 4) * 360))
    sheet.save(out, quality=85)


def credits_sheet(path, dur, out):
    """One frame every 6s over the first ~7 minutes, where 'Guest starring' / 'Written by' appear."""
    span = min(420, max(60, dur - 40))
    ff("-loglevel", "error", "-y", "-ss", "20", "-t", str(span), "-i", str(path),
       "-vf", "fps=1/6,scale=320:240,tile=7x10", "-frames:v", "1", str(out))


def still_copying(path):
    st = path.stat()
    if st.st_size == 0:  # macOS Finder creates empty placeholders before copying
        return True
    # A recent ctime (Finder keeps the original mtime, but can't fake ctime) may
    # mean a copy is in progress -- but chmod/chown also bump ctime, so don't
    # trust it alone: just watch the size for longer.
    recent = time.time() - st.st_ctime < 60
    time.sleep(6 if recent else 2)
    return path.stat().st_size != st.st_size


def safe(title):
    title = re.sub(r"(\d):(\d)", r"\1.\2", title)  # clock times: "7:00" -> "7.00", not "7 -00"
    title = title.replace(":", " -")
    cleaned = re.sub(r'[\\/*?"<>|]', "", title).strip().rstrip(". ")  # avoid "A.M..mkv"
    if not cleaned:
        # A title made only of illegal characters (e.g. Lost's "?") would leave
        # an empty "Show - S02E21 - .mkv"; spell the characters out instead.
        words = {"?": "Question Mark", "*": "Asterisk", '"': "Quote", "|": "Pipe",
                 "<": "Less Than", ">": "Greater Than", "/": "Slash", "\\": "Backslash"}
        cleaned = " ".join(words.get(c, "") for c in title if not c.isspace()).strip()
    return cleaned or "Untitled"


def span_label(first, last):
    return f"E{first:02d}" + (f"-E{last:02d}" if last > first else "")


# ---------------------------------------------------------------- TVmaze


def tvmaze(path_q):
    req = urllib.request.Request("https://api.tvmaze.com" + path_q,
                                 headers={"User-Agent": f"sort-episodes/{__version__}"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:  # rate limited
                time.sleep(3)
                continue
            raise


def find_show(name, year):
    hits = tvmaze("/search/shows?q=" + urllib.parse.quote(name))
    if not hits:
        sys.exit(f"TVmaze has no show called {name!r}")
    if year:
        for h in hits:
            if (h["show"].get("premiered") or "").startswith(year):
                return h["show"]
    return hits[0]["show"]


def season_episodes(show, season):
    eps = [e for e in tvmaze(f"/shows/{show['id']}/episodes")
           if e["season"] == season and e["number"]]
    # Two-parters with identical names (e.g. "Pilot") get "(1)"/"(2)" suffixes
    counts = {}
    for e in eps:
        counts[e["name"]] = counts.get(e["name"], 0) + 1
    seen = {}
    for e in eps:
        if counts[e["name"]] > 1:
            seen[e["name"]] = seen.get(e["name"], 0) + 1
            e["title"] = f"{e['name']} ({seen[e['name']]})"
        else:
            e["title"] = e["name"]
    return {e["number"]: e for e in eps}


def episode_details(ep):
    if "details" not in ep:
        cast = tvmaze(f"/episodes/{ep['id']}/guestcast")
        crew = tvmaze(f"/episodes/{ep['id']}/guestcrew")
        ep["details"] = {
            "episode": ep["number"],
            "title": ep["title"],
            "summary": re.sub("<[^>]+>", "", ep.get("summary") or "")[:500],
            "guest_stars": [f"{c['person']['name']} as {c['character']['name']}" for c in cast[:10]],
            "crew": [f"{c.get('guestCrewType')}: {c['person']['name']}" for c in crew
                     if c.get("guestCrewType") in ("Writer", "Director")],
        }
    return ep["details"]


# ---------------------------------------------------------------- vision model backends

SCHEMA = {
    "type": "object",
    "properties": {
        "episode": {"type": "integer", "description": "matching episode number, or 0 if none match"},
        "last_episode": {"type": "integer",
                         "description": "same as episode, unless the file holds several consecutive episodes "
                                        "(e.g. a double-length finale): then the last one it covers"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "evidence": {"type": "string", "description": "one or two sentences: what you saw that decided it"},
    },
    "required": ["episode", "last_episode", "confidence", "evidence"],
    "additionalProperties": False,
}


def range_title(titles):
    """['Exodus (2)', 'Exodus (3)'] -> 'Exodus (2-3)'; otherwise join with ' & '."""
    if len(titles) == 1:  # single episode: keep "Through the Looking Glass (1)", not "(1-1)"
        return titles[0]
    m = [re.match(r"^(.*) \((\d+)\)$", t) for t in titles]
    if all(m) and len({x[1] for x in m}) == 1:
        return f"{m[0][1]} ({m[0][2]}-{m[-1][2]})"
    return " & ".join(titles)


def build_prompt(show_label, season, src_name, dur, candidates, typical, images_intro):
    length_hint = (f"Other episodes of this season run about {fmt(typical)}; "
                   f"this file is {dur / typical:.1f}x that.\n") if typical else ""
    return f"""You are identifying which episode of the TV show "{show_label}", season {season}, a video file contains.
Original filename (weak hint only; disc track numbers often don't match episode order): {src_name}
Length: {fmt(dur)}

{images_intro}
- overview.jpg: 12 frames spread evenly across the whole file (left-to-right, top-to-bottom).
- credits.jpg: one frame every 6 seconds over the first ~7 minutes. Look for on-screen text such as
  "Guest starring", "Written by", "Directed by" and match it against the guest stars and crew below.

Candidate episodes (official data from TVmaze):
{json.dumps(candidates, indent=1)}

{length_hint}
Decide which candidate this file is. Weigh distinctive evidence most: on-screen credit names, flashback
settings, guest characters, events from the summary. If it plainly matches none of the candidates, answer 0.
Some releases merge two consecutive episodes into one long file (often a premiere or finale; TVmaze may
list them separately as e.g. "Part 2" and "Part 3"). If this file contains several consecutive candidates,
set episode to the first and last_episode to the last; otherwise last_episode = episode.
Use "high" only when at least one piece of evidence is specific to that episode alone."""


def ask_claude_code(prompt_args, workdir, model):
    """Backend 1: the Claude Code CLI (`claude -p`), using whatever login it already has."""
    prompt = build_prompt(*prompt_args, images_intro=f"Read these two images in {workdir}:")
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           "--allowedTools", "Read", "--add-dir", str(workdir), "--no-session-persistence"]
    if model:
        cmd += ["--model", model]
    r = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
    try:
        out = json.loads(r.stdout)
        return out.get("structured_output") or json.loads(out["result"])
    except Exception:
        raise RuntimeError(f"claude call failed: {(r.stderr or r.stdout)[-300:].strip()}")


def ask_api(prompt_args, workdir, model):
    """Backend 2: the Claude API via the official SDK (ANTHROPIC_API_KEY or `ant auth login`)."""
    import anthropic
    content = []
    for name in ("overview.jpg", "credits.jpg"):
        data = base64.standard_b64encode((Path(workdir) / name).read_bytes()).decode()
        content.append({"type": "text", "text": name})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}})
    content.append({"type": "text", "text": build_prompt(*prompt_args, images_intro="Two images are attached:")})
    try:
        r = anthropic.Anthropic().beta.messages.create(
            model=model or DEFAULT_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # if a safety classifier declines, retry on Anthropic's recommended model
            output_config={"effort": "medium",
                           "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": content}],
        )
    except anthropic.AuthenticationError:
        raise RuntimeError("Claude API rejected the credentials: check ANTHROPIC_API_KEY")
    except anthropic.RateLimitError:
        raise RuntimeError("Claude API rate limit hit: wait a minute and run again")
    except anthropic.APIStatusError as e:
        raise RuntimeError(f"Claude API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        raise RuntimeError("could not reach the Claude API: check your network")
    if r.stop_reason == "refusal":
        raise RuntimeError("Claude declined to answer for this file")
    return json.loads(next(b.text for b in r.content if b.type == "text"))


def json_reply_instructions():
    """For backends without enforced structured output: ask for bare JSON matching SCHEMA."""
    return ("\n\nReply with ONLY a JSON object, no other text, matching this JSON schema:\n"
            + json.dumps(SCHEMA))


def parse_json_reply(text):
    """Pull the JSON object out of a model reply (tolerates ```json fences and chatter around it)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError(f"model reply had no JSON object: {text[:200]!r}")
    return json.loads(text[start:end + 1])


def ask_openai_compatible(prompt_args, workdir, model):
    """Backend 3: any OpenAI-compatible chat-completions API with vision.

    Works with OpenAI, Ollama, LM Studio, vLLM, OpenRouter, Gemini's OpenAI endpoint and others.
    Configure with SORT_EPISODES_API_BASE (e.g. http://localhost:11434/v1 for Ollama),
    SORT_EPISODES_API_KEY (if the server needs one) and --model / SORT_EPISODES_MODEL.
    """
    base = os.environ.get("SORT_EPISODES_API_BASE", "https://api.openai.com/v1").rstrip("/")
    key = os.environ.get("SORT_EPISODES_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not model:
        raise RuntimeError("--backend openai needs a vision model: pass --model or set SORT_EPISODES_MODEL")
    content = [{"type": "text", "text": build_prompt(*prompt_args, images_intro="Two images are attached:")
                + json_reply_instructions()}]
    for name in ("overview.jpg", "credits.jpg"):
        data = base64.standard_b64encode((Path(workdir) / name).read_bytes()).decode()
        content.append({"type": "text", "text": name})
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}})
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": content}]}).encode()
    headers = {"Content-Type": "application/json", "User-Agent": f"sort-episodes/{__version__}"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(f"{base}/chat/completions", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{base} returned HTTP {e.code}: {e.read()[:300].decode(errors='replace')}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"could not reach {base}: {e.reason}")
    return parse_json_reply(out["choices"][0]["message"]["content"] or "")


def load_plugin(path):
    """Backend 4: your own code. See examples/custom_backend.py for the template.

    The file must define:  ask(prompt: str, images: list[pathlib.Path], schema: dict, model: str | None) -> dict
    returning a dict with the SCHEMA keys (episode, last_episode, confidence, evidence).
    """
    path = Path(path).expanduser()
    if not path.is_file():
        sys.exit(f"--plugin: no such file {path}")
    spec = importlib.util.spec_from_file_location("sort_episodes_plugin", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not callable(getattr(mod, "ask", None)):
        sys.exit(f"--plugin: {path} must define a function ask(prompt, images, schema, model)")

    def ask_plugin(prompt_args, workdir, model):
        prompt = build_prompt(*prompt_args, images_intro="Two images are attached:") + json_reply_instructions()
        ans = mod.ask(prompt, [Path(workdir) / "overview.jpg", Path(workdir) / "credits.jpg"], SCHEMA, model)
        return parse_json_reply(ans) if isinstance(ans, str) else ans

    return f"plugin {path.name}", ask_plugin


def pick_backend(choice, plugin=None):
    if plugin:
        return load_plugin(plugin)
    if choice == "custom":
        sys.exit("--backend custom needs --plugin FILE (or SORT_EPISODES_PLUGIN); see examples/custom_backend.py")
    if choice == "openai":
        return "OpenAI-compatible API", ask_openai_compatible

    def have_sdk():
        try:
            import anthropic  # noqa: F401
            return True
        except ImportError:
            return False

    if choice == "api" or (choice == "auto" and os.environ.get("ANTHROPIC_API_KEY") and have_sdk()):
        if not have_sdk():
            sys.exit("--backend api needs the Anthropic SDK: pip install anthropic")
        return "Claude API", ask_api
    if choice == "claude-code" or (choice == "auto" and shutil.which("claude")):
        if not shutil.which("claude"):
            sys.exit("--backend claude-code needs the `claude` CLI on PATH")
        return "Claude Code", ask_claude_code
    if have_sdk():  # no key in the environment, but `ant auth login` credentials may exist
        return "Claude API", ask_api
    sys.exit("No vision model configured: install Claude Code (`claude`), or `pip install anthropic` and set "
             "ANTHROPIC_API_KEY, or use --backend openai / --plugin FILE. See the README's Setup section.")


def identify(backend, model, show_label, season, src_name, dur, candidates, workdir, typical=None):
    try:
        ans = backend((show_label, season, src_name, dur, candidates, typical), workdir, model)
        first = int(ans["episode"])
        last = max(first, int(ans.get("last_episode") or first))
        return first, last, ans["confidence"], ans["evidence"]
    except Exception as e:
        return 0, 0, "low", str(e)


# ---------------------------------------------------------------- main logic


def show_and_season(path, season_override=None):
    """Return (show_dir, season) for a file, or (None, reason)."""
    parent = path.parent
    m = SEASON_DIR_RE.match(parent.name)
    if m:                                              # Show/Season NN/file
        return parent.parent, int(m[1])
    if season_override:                                # Show/file
        return parent, season_override
    return None, "no 'Season NN' folder: move it into one or pass --season N"


def collect(targets, verify, library=None):
    files = []
    for t in targets:
        t = Path(t).expanduser()
        if library and not t.is_absolute() and not t.exists():
            t = library / t
        t = t.absolute()
        if t.is_file():
            files.append(t)
        elif t.is_dir():
            files += [p for p in t.rglob("*") if p.is_file()]
        else:
            log(f"!! not found: {t}")
    out = []
    for p in sorted(set(files)):
        if p.suffix.lower() not in VIDEO_EXT or p.name.startswith("._"):
            continue
        named = bool(NAMED_RE.search(p.name))
        if named == verify:
            out.append(p)
    return out


def check_setup(args, library):
    """--check: report what is installed and configured, with the fix for anything missing."""
    problems = 0

    def report(ok, what, fix=""):
        nonlocal problems
        problems += not ok
        log(f"{'OK     ' if ok else 'MISSING'}  {what}" + ("" if ok else f"\n         fix: {fix}"))

    report(sys.version_info >= (3, 9), f"Python {sys.version.split()[0]}", "install Python 3.9 or newer")
    try:
        import PIL
        report(True, f"Pillow {PIL.__version__}")
    except ImportError:
        report(False, "Pillow (image library)", "pip install Pillow")

    try:
        binary, env = find_ffmpeg()
        r = subprocess.run([binary, "-hide_banner", "-version"], env=env, capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=30)
        report(r.returncode == 0, f"ffmpeg: {binary}",
               "the binary didn't run; reinstall ffmpeg or set SORT_EPISODES_FFMPEG")
    except SystemExit:
        report(False, "ffmpeg", "install ffmpeg (apt install ffmpeg / brew install ffmpeg), "
                                "or set SORT_EPISODES_FFMPEG=/path/to/ffmpeg")

    try:
        name, _ = pick_backend(args.backend, args.plugin)
        detail = name
        if name == "OpenAI-compatible API":
            base = os.environ.get("SORT_EPISODES_API_BASE", "https://api.openai.com/v1").rstrip("/")
            detail += f" at {base}"
            report(bool(args.model), f"model name for {base}",
                   "set SORT_EPISODES_MODEL (or --model) to a vision model the server offers")
        if name == "Claude API" and not os.environ.get("ANTHROPIC_API_KEY"):
            detail += " (no ANTHROPIC_API_KEY set; relying on `ant auth login` credentials)"
        report(True, f"vision model backend: {detail}")
    except SystemExit as e:
        report(False, "vision model backend", str(e))

    try:
        tvmaze("/shows/1")
        report(True, "TVmaze reachable (api.tvmaze.com)")
    except Exception as e:
        report(False, f"TVmaze reachable ({e})", "check your internet connection")

    if library:
        report(library.is_dir(), f"library folder: {library}",
               "set SORT_EPISODES_LIBRARY (or --library) to your TV folder, e.g. ~/TV")
    else:
        log("note     no library folder set (optional): pass show folders directly, "
            "or set SORT_EPISODES_LIBRARY=~/TV")

    log("\nAll set. Next: sort-episodes --dry-run \"<TV folder>/Show Name (Year)\"" if not problems
        else f"\n{problems} problem(s) to fix, then run sort-episodes --check again.")
    return 1 if problems else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="show folders or files (default: the whole --library)")
    ap.add_argument("--library", help="TV library folder (default: $SORT_EPISODES_LIBRARY)")
    ap.add_argument("--dry-run", action="store_true", help="identify only; rename nothing")
    ap.add_argument("--yes", action="store_true", help="rename high-confidence matches without asking")
    ap.add_argument("--verify", action="store_true", help="re-check files that are already named")
    ap.add_argument("--season", type=int, help="season for files not in a 'Season NN' folder")
    ap.add_argument("--backend", choices=["auto", "claude-code", "api", "openai", "custom"],
                    default=os.environ.get("SORT_EPISODES_BACKEND", "auto"),
                    help="which vision model to ask (default: Claude API if ANTHROPIC_API_KEY is set, "
                         "else Claude Code). 'openai' = any OpenAI-compatible API; 'custom' = --plugin")
    ap.add_argument("--model", default=os.environ.get("SORT_EPISODES_MODEL"),
                    help=f"model name for the backend (Claude API default: {DEFAULT_MODEL})")
    ap.add_argument("--plugin", default=os.environ.get("SORT_EPISODES_PLUGIN"),
                    help="Python file with your own ask() function; see examples/custom_backend.py")
    ap.add_argument("--check", action="store_true",
                    help="check that ffmpeg, a vision model and TVmaze are set up, and say how to fix what isn't")
    ap.add_argument("--version", action="version", version=f"sort-episodes {__version__}")
    args = ap.parse_args()

    lib = args.library or os.environ.get("SORT_EPISODES_LIBRARY")
    library = Path(lib).expanduser().absolute() if lib else None
    if args.check:
        sys.exit(check_setup(args, library))
    if not args.paths and not library:
        ap.error("give a show folder, or set --library / SORT_EPISODES_LIBRARY")

    files = collect(args.paths or [library], args.verify, library)
    if not files:
        log("Nothing to do: no " + ("named" if args.verify else "unnamed") + " video files found.")
        return

    backend_name, backend = pick_backend(args.backend, args.plugin)

    CACHE.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE / "hashes.json"
    try:
        cache = json.loads(cache_file.read_text())
    except Exception:
        cache = {}

    groups = {}  # (show_dir, season) -> [files]
    for f in files:
        show_dir, season = show_and_season(f, args.season)
        if show_dir is None:
            log(f"-- skip {f.name}: {season}")
            continue
        if not args.verify and still_copying(f):
            log(f"-- skip {f.name}: still being copied, run again when it's done")
            continue
        groups.setdefault((show_dir, season), []).append(f)

    plan = []
    for (show_dir, season), group in groups.items():
        m = SHOW_DIR_RE.match(show_dir.name)
        show = find_show(m["name"], m["year"])
        year = m["year"] or (show.get("premiered") or "")[:4]
        label = f"{m['name']} ({year})" if year else m["name"]
        eps = season_episodes(show, season)
        season_dir = show_dir / f"Season {season:02d}"
        log(f"\n== {label}, season {season}: {len(group)} file(s); TVmaze lists {len(eps)} episodes")

        # What's already there
        existing = {}  # episode number -> file (a multi-episode file covers several numbers)
        single = []    # files holding exactly one episode, for the "typical length"
        for p in season_dir.glob("*") if season_dir.is_dir() else []:
            mm = NAMED_RE.search(p.name)
            if mm and p.suffix.lower() in VIDEO_EXT and not p.name.startswith("._") and p not in group:
                first, last = int(mm[2]), int(mm[3] or mm[2])
                for n in range(first, last + 1):
                    existing[n] = p
                if first == last:
                    single.append(p)
        ex_durs = {p: duration(p) for p in set(existing.values())}
        typical = statistics.median(ex_durs[p] for p in single) if len(single) >= 2 else None
        ex_hashes = {p: hashes(p, d, cache) for p, d in ex_durs.items()}
        # Named episodes in the show's other seasons too: a disc copied into the wrong
        # Season folder is otherwise "identified" against the wrong season's episode list.
        for sd in sorted(show_dir.iterdir()):
            if sd == season_dir or not sd.is_dir() or not SEASON_DIR_RE.match(sd.name):
                continue
            for p in sd.iterdir():
                if (NAMED_RE.search(p.name) and p.suffix.lower() in VIDEO_EXT
                        and not p.name.startswith("._") and p not in group):
                    ex_hashes[p] = hashes(p, duration(p), cache)

        if args.verify:
            candidates_nums = sorted(eps)
        else:
            candidates_nums = sorted(n for n in eps if n not in existing)
        candidates = [episode_details(eps[n]) for n in candidates_nums]

        seen_hashes = {}
        for f in group:
            dur = duration(f)
            log(f"\n-> {f.name}  ({fmt(dur)})")
            status = None
            # Partial copy?
            first_ep = eps[min(eps)] if eps else {}
            if typical and dur < typical * 0.85:
                status = f"PARTIAL: {fmt(dur)} vs typical {fmt(typical)}"
            elif not typical and (first_ep.get("runtime") or 0) and dur < first_ep["runtime"] * 60 * 0.55:
                status = f"PARTIAL?: only {fmt(dur)} for a {first_ep['runtime']}-min slot"
            # Duplicate?
            h = hashes(f, dur, cache)
            for ep_file, eh in ex_hashes.items():
                if any(a and a == b for a, b in zip(h, eh)):
                    where = "" if ep_file.parent == season_dir else f"{ep_file.parent.name}/"
                    status = f"DUPLICATE of existing {where}{ep_file.name}"
            for other, oh in seen_hashes.items():
                if any(a and a == b for a, b in zip(h, oh)):
                    status = f"DUPLICATE of {other}"
            seen_hashes[f.name] = h

            ep_num, last, conf, why = 0, 0, "low", ""
            if not status or args.verify:
                if not candidates:
                    status = "no missing episodes left in this season to match against"
                else:
                    with tempfile.TemporaryDirectory(prefix="sort-ep-") as tmp:
                        log("   grabbing frames...")
                        overview_sheet(f, dur, Path(tmp) / "overview.jpg", tmp)
                        credits_sheet(f, dur, Path(tmp) / "credits.jpg")
                        log(f"   asking {backend_name}...")
                        ep_num, last, conf, why = identify(backend, args.model, label, season, f.name,
                                                           dur, candidates, tmp, typical)
                    span = span_label(ep_num, last)
                    log(f"   => {span} ({conf}) {why}")
                    if ep_num not in eps or any(n not in eps for n in range(ep_num, last + 1)):
                        status = status or "UNIDENTIFIED"
                    elif typical:  # sanity-check length against how many episodes it supposedly holds
                        count = last - ep_num + 1
                        ratio = dur / typical
                        if count == 1 and ratio > 1.6:
                            status = status or f"LENGTH: {fmt(dur)} looks like 2 episodes but matched only {span}"
                        elif count > 1 and ratio < count * 0.8:
                            status = status or f"LENGTH: matched {count} episodes but only {fmt(dur)} long"
            nums = list(range(ep_num, last + 1)) if ep_num in eps else []
            item = dict(src=f, dur=dur, ep=ep_num, last=last, conf=conf, why=why, status=status,
                        label=label, season=season, season_dir=season_dir, show_dir=show_dir,
                        title=range_title([eps[n]["title"] for n in nums]) if nums else "")
            if args.verify:
                mm = NAMED_RE.search(f.name)
                item["claimed"] = (int(mm[2]), int(mm[3] or mm[2]))
            plan.append(item)

    cache_file.write_text(json.dumps(cache))

    # ------------------------------------------------ verify report
    if args.verify:
        log("\n================ VERIFY REPORT")
        for it in plan:
            ok = (it["ep"], it["last"]) == it["claimed"]
            mark = "OK " if ok else "?? "
            log(f"{mark}{it['src'].name}\n     model says {span_label(it['ep'], it['last'])} "
                f"({it['conf']}): {it['why']}" + (f"\n     {it['status']}" if it["status"] else ""))
        return

    # ------------------------------------------------ conflicts & plan
    taken = {}
    for it in plan:
        if it["status"]:
            continue
        for n in range(it["ep"], it["last"] + 1):
            key = (it["season_dir"], n)
            if key in taken and taken[key] is not it:
                it["status"] = f"CONFLICT: E{n:02d} also matched by {taken[key]['src'].name}"
                taken[key]["status"] = f"CONFLICT: E{n:02d} also matched by {it['src'].name}"
            else:
                taken[key] = it
    for it in plan:
        if not it["status"] and it["conf"] == "low":
            it["status"] = "LOW CONFIDENCE"
        if not it["status"]:
            span = span_label(it["ep"], it["last"])
            name = f"{it['label']} - S{it['season']:02d}{span} - {safe(it['title'])}{it['src'].suffix.lower()}"
            it["dst"] = it["season_dir"] / name
            if it["dst"].exists():
                it["status"] = f"TARGET EXISTS: {it['dst'].name}"

    ready = [it for it in plan if not it["status"]]
    held = [it for it in plan if it["status"]]
    log("\n================ PLAN")
    for it in ready:
        log(f"RENAME  {it['src'].name}\n     -> {it['dst'].relative_to(it['show_dir'].parent)}"
            f"   [{it['conf']}] {it['why']}")
    for it in held:
        log(f"HOLD    {it['src'].name}: {it['status']}" + (f"\n     model says {span_label(it['ep'], it['last'])}: {it['why']}" if it["why"] else ""))
    if not ready:
        log("\nNothing to rename.")
        return
    if args.dry_run:
        log("\n(dry run: nothing renamed)")
        return
    todo = ready
    if args.yes:
        todo = [it for it in ready if it["conf"] == "high"]
        for it in ready:
            if it["conf"] != "high":
                log(f"--yes skips medium-confidence {it['src'].name}; run without --yes to confirm it")
    else:
        if input(f"\nRename {len(ready)} file(s)? [y/N] ").strip().lower() != "y":
            log("Nothing renamed.")
            return

    for it in todo:
        it["season_dir"].mkdir(parents=True, exist_ok=True)
        if it["dst"].exists():
            log(f"!! {it['dst'].name} appeared meanwhile, skipping")
            continue
        os.rename(it["src"], it["dst"])
        apple = it["src"].with_name("._" + it["src"].name)  # macOS resource-fork clutter from SMB copies
        if apple.exists():
            apple.unlink()
        log(f"renamed  {it['dst'].name}")
    log("\nDone. Rescan the library in your media server to pick up the new names.")


def cli():
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\ninterrupted")


if __name__ == "__main__":
    cli()
