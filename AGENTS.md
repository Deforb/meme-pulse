# Repository Guidelines

MemePulse (梗脉) turns Bilibili popular videos into a static Chinese meme leaderboard with verifiable source links.

## Project Structure

Python package in `memepulse/`:

- `__init__.py`: package metadata (`__version__`).
- `__main__.py`: CLI entry point (`collect`, `render`), preflight checks, and exit codes.
- `source.py`: fetches and validates the Bilibili public popular API (`ps=20`, up to 6 pages / 120 items, stops early on `no_more`, 1.1s interval, 20s timeout).
- `models.py`: frozen dataclasses (`Post`, `Meme`, `Candidate`, `Board`) and `PLATFORM = "bilibili"`.
- `lexicon.py` and `rules.py`: manual Chinese meme lexicon, title filtering, alias merging, conservative novel-phrase extraction, plus shared `build_candidate()` and `sort_candidates()` helpers.
- `llm.py`: loads `.env` (`encoding="utf-8-sig"`, `interpolate=False`) plus process env overrides and sends non-streaming OpenAI-compatible Chat Completions JSON-mode requests (90s timeout).
- `judge.py`: single-batch LLM judging over deduplicated posts and up to 80 recent `known` meme names, strict output validation, key alignment, and ranking via `rules.py`.
- `storage.py`: SQLite schema (`posts`, `memes`, `runs`, `heat_snapshots`), idempotent writes, legacy `runs` column migration, and `known_memes()`.
- `page.py` and `board.html`: `string.Template` renderer and single-file template (inline CSS, JS, and SVG). Edit `memepulse/board.html` and `memepulse/page.py`, never generated `index.html`.

Tests in `tests/` mirror `memepulse/`. Local probes belong in `.probe/`; runtime state lives in `data/memepulse.sqlite3` and `index.html` (all gitignored).

## Core Invariants

- **No silent fallback:** invalid or incomplete API config exits `2` before touching SQLite or Bilibili. Runtime LLM/validation errors record `failure_stage='llm'`, exit `1`, preserve the last successful board, and never fall back to `rules`.
- **Single ranking and threshold path:** both modes call `rules.build_candidate` and `rules.sort_candidates`. Confirmed entries require `confirmable=True` and either representative `likes >= 50_000` or at least 2 distinct non-empty `author_id` values with both `views >= 30_000` and `likes >= 1_000` on the representative video. Rank by confirmed tier, representative likes desc, views desc, and key asc; never sum across videos.
- **Model trust boundary:** send only post number, title, category, and up to 80 recent `known` meme names/numbers—never likes, views, author IDs, BVIDs, URLs, or historical explanations. Escape `<` and `>` inside `<DATA>`. Reject unknown/missing fields, invalid or duplicate post numbers, URLs/BVIDs, lone surrogates, oversized text (`name > 40`, `explanation > 200`), and mismatched `existing_index` names. Always backfill real engagement from input posts.
- **History and idempotency:** require timezone-aware UTC datetimes. Deduplicate runs by `(platform, observed_at)`. Only the latest successful batch may update `posts` and `memes` metadata. Failed runs write zero snapshots and never insert zero-heat rows.
- **Offline render and escaping:** `render` must stay offline without reranking or mutating runs. Escape dynamic values via `html.escape()` in `page.py`. Never render the `规则筛选` badge when `board.observed_at is None`.
- **Legacy migration:** `storage.initialize()` adds missing `runs.method` (default `rules`) and `runs.failure_stage` columns, and backfills old failed runs to `failure_stage='source'` only when adding `failure_stage`.

## Coding Style

Match existing module style: 4-space indentation, `snake_case` functions/modules, `PascalCase` classes, complete type annotations using built-in generics (`list[...]`, `tuple[...]`, `dict[...]`), and `object` instead of `Any` for untrusted JSON. Write Google-style Chinese docstrings, prefer guard clauses, and add brief Chinese comments for non-obvious logic. Run Python through `uv run python -X utf8`. No formatter or linter is configured.

## Testing

Use standard-library `unittest` (`uv run python -X utf8 -m unittest discover -v`); no third-party test runner is installed. Name files `tests/test_<module>.py` and methods `test_<behavior>`. Use fixtures, loopback HTTP servers, temporary SQLite databases, and temporary working directories—never hit live Bilibili or model endpoints in unit tests.

Keep coverage on alias merging, novel-phrase filtering, invalid/injected model output, `.env` vs. process env overrides and preflight exit `2`, duplicate observation replay (success and failure), legacy DB migration, empty-board states, and `source`/`llm` failure retention.

## Commits and Pull Requests

Use scoped Conventional Commits with concise Chinese summaries, e.g. `fix(storage): 保留历史快照`. In PRs, summarize behavior changes, link relevant issues, report test results, attach desktop and mobile screenshots for `board.html`/`page.py` layout changes, and distinguish simulated/loopback tests from live Bilibili or model validation.
