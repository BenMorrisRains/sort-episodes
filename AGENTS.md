# Instructions for AI agents

## Setting up or using sort-episodes for a user

Follow [`plugin/skills/sort-episodes/SKILL.md`](plugin/skills/sort-episodes/SKILL.md)
(raw: https://raw.githubusercontent.com/BenMorrisRains/sort-episodes/main/plugin/skills/sort-episodes/SKILL.md).
In short: install with pipx, run `sort-episodes --check` and fix whatever it reports, ask the user which
vision model to use, then always `--dry-run` and show the plan before renaming anything.

## Working on this repository

- The tool is the single file `sort_episodes.py`; keep it that way so people can copy it onto their PATH.
- Run tests with `python3 -m pytest -q tests`.
- No machine-specific paths, names or keys belong in the repo; settings come from flags and
  `SORT_EPISODES_*` environment variables.
- Vision-model backends live under the "vision model backends" section. Each takes
  `(prompt_args, workdir, model)` and returns a dict matching `SCHEMA`.
- If you change setup steps, update the README, `SKILL.md` and `--check` together.
