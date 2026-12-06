from pathlib import Path

import sort_episodes as se


def test_safe_replaces_colons_and_strips_illegal():
    assert se.safe("Lost: Part 1") == "Lost - Part 1"
    assert se.safe('What "Kate" Did?') == "What Kate Did"


def test_safe_spells_out_all_illegal_title():
    assert se.safe("?") == "Question Mark"
    assert se.safe("") == "Untitled"


def test_range_title():
    assert se.range_title(["Exodus (2)", "Exodus (3)"]) == "Exodus (2-3)"
    assert se.range_title(["A", "B"]) == "A & B"


def test_named_re():
    m = se.NAMED_RE.search("Lost (2004) - S01E24-E25 - Exodus (2-3).mkv")
    assert (m[1], m[2], m[3]) == ("01", "24", "25")
    assert se.NAMED_RE.search("B1_t00.mkv") is None


def test_span_label():
    assert se.span_label(3, 3) == "E03"
    assert se.span_label(23, 24) == "E23-E24"


def test_show_and_season():
    assert se.show_and_season(Path("/tv/Lost (2004)/Season 03/B1_t00.mkv")) == (Path("/tv/Lost (2004)"), 3)
    assert se.show_and_season(Path("/tv/Lost (2004)/B1_t00.mkv"), 2) == (Path("/tv/Lost (2004)"), 2)
    show, reason = se.show_and_season(Path("/tv/Lost (2004)/B1_t00.mkv"))
    assert show is None and "Season" in reason


def test_collect_skips_named_and_apple_files(tmp_path):
    season = tmp_path / "Show (2001)" / "Season 01"
    season.mkdir(parents=True)
    for name in ("B1_t00.mkv", "._B1_t00.mkv", "Show (2001) - S01E01 - Pilot.mkv", "notes.txt"):
        (season / name).write_bytes(b"x")
    assert [p.name for p in se.collect([tmp_path], verify=False)] == ["B1_t00.mkv"]
    assert [p.name for p in se.collect([tmp_path], verify=True)] == ["Show (2001) - S01E01 - Pilot.mkv"]


def test_blank_frames_are_not_hashed(monkeypatch):
    import io
    import types
    from PIL import Image

    def jpeg(color):
        buf = io.BytesIO()
        im = Image.new("L", (64, 48), color)
        if color is None:
            im = Image.linear_gradient("L").resize((64, 48))
        im.save(buf, "JPEG")
        return buf.getvalue()

    monkeypatch.setattr(se, "ff", lambda *a, **k: types.SimpleNamespace(stdout=jpeg(0)))
    assert se.frame_hash(Path("x.mkv"), 300) is None
    monkeypatch.setattr(se, "ff", lambda *a, **k: types.SimpleNamespace(stdout=jpeg(None)))
    assert se.frame_hash(Path("x.mkv"), 300) is not None


def test_safe_clock_times_and_trailing_dots():
    assert se.safe("7:00 A.M.") == "7.00 A.M"
    assert se.safe("Part 2: The End") == "Part 2 - The End"


def test_range_title_single_episode_keeps_part_number():
    assert se.range_title(["Through the Looking Glass (1)"]) == "Through the Looking Glass (1)"


def test_parse_json_reply_tolerates_fences_and_chatter():
    reply = 'Sure!\n```json\n{"episode": 3, "last_episode": 3, "confidence": "high", "evidence": "x"}\n```'
    assert se.parse_json_reply(reply)["episode"] == 3


def test_plugin_backend(tmp_path):
    plugin = tmp_path / "mine.py"
    plugin.write_text(
        "def ask(prompt, images, schema, model):\n"
        "    assert [p.name for p in images] == ['overview.jpg', 'credits.jpg']\n"
        "    assert 'JSON' in prompt and schema['required']\n"
        "    return '{\"episode\": 5, \"last_episode\": 6, \"confidence\": \"medium\", \"evidence\": \"e\"}'\n")
    name, backend = se.pick_backend("custom", str(plugin))
    assert name == "plugin mine.py"
    got = se.identify(backend, "m", "Show (2000)", 1, "B1_t00.mkv", 2600, [], tmp_path, None)
    assert got == (5, 6, "medium", "e")


def test_check_setup_reports_missing_model_name(monkeypatch, capsys):
    import argparse
    monkeypatch.setattr(se, "tvmaze", lambda q: {})
    monkeypatch.setattr(se, "find_ffmpeg", lambda: ("true", {}))
    args = argparse.Namespace(backend="openai", plugin=None, model=None)
    assert se.check_setup(args, None) == 1
    assert "MISSING  model name" in capsys.readouterr().out
    args.model = "llava"
    assert se.check_setup(args, None) == 0
