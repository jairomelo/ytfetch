# ytfetch

Channel-agnostic YouTube bulk comment collector, SQLite cache, and text-analysis exporter. Built on the YouTube Data API v3 for collecting large comment corpora (4,000–12,000+ comments per video, including replies) across playlists, channels, and individual videos.

## Features

- **SQLite cache & resumable checkpoints** (`cache/youtube.db`) — avoids duplicate API requests and resumes cleanly when YouTube's daily 10,000-unit quota is reached mid-run.
- **Safe exploratory sampling** (`--sample`) — pre-scans `commentCount` for ~1–3 quota units, budgets a per-video cap, and pulls high-signal comments (`order=relevance`) before committing to full retrieval.
- **Smart reply optimization** — fetches up to 5 replies inline per thread via `part="snippet,replies"` at zero extra quota cost; paginates `comments.list` only when `totalReplyCount` exceeds inline replies.
- **Analysis-ready exports** — denormalized flat datasets in **Parquet**, **CSV**, and **JSONL**, plus structured **JSON** and **Markdown** reports.

## Installation

```bash
uv sync
```

Create a `.env` file in the project root (gitignored) with your YouTube Data API v3 key:

```env
YOUTUBE_API_KEY=your_api_key_here
```

## Usage

```bash
uv run ytfetch --help
```

Subcommands:

| Command | Description |
| --- | --- |
| `playlist <url-or-id>` | Collect playlist metadata, video stats, and comments |
| `video <url-or-id>` | Collect a single video's metadata and comments |
| `channel <url-or-handle-or-id>` | Collect channel metadata (`--include-uploads` to traverse uploads) |
| `export <playlist\|video\|channel> <target>` | Export cached data and reports offline from SQLite |

Recommended workflow for a new playlist or channel (protects your daily quota):

```bash
# 1. Pre-scan and print the retrieval/quota plan (~1–3 units)
uv run ytfetch playlist "https://www.youtube.com/playlist?list=PL..." --sample --dry-run

# 2. Collect a safe exploratory sample
uv run ytfetch playlist "https://www.youtube.com/playlist?list=PL..." \
  --sample --sample-max 500 --formats parquet,csv

# 3. Full retrieval (sampled videos upgrade automatically; completed ones are skipped)
uv run ytfetch playlist "https://www.youtube.com/playlist?list=PL..."
```

Useful flags: `--formats parquet,csv,jsonl`, `--out-dir`, `--exclude-video` (repeatable), `--quota-budget`, `--max-comments`, `--refresh`, `--cache-only`, `--skip-comments`.

## Development

```bash
uv run pytest
```

Full documentation lives in `src/docs/` (Quarto) and is published under `docs/`.

## Context & Disclaimer

This tool was developed as an informal helper script in the context of a Digital Humanities research consultation for a student at UC Santa Barbara. It is **not** an official, endorsed, or institutionally maintained project of the UCSB Library or the Research Data Services Department.

Users are responsible for complying with the [YouTube API Services Terms of Service](https://developers.google.com/youtube/terms/api-services-terms-of-service) and any applicable institutional research ethics or IRB requirements when collecting and analyzing comment data.

## Authorship

Conceived, designed, and directed by the author, with code implementation and documentation assisted by Gemini 4 Neon.

## License

Intended for release under the **BSD-3-Clause** license (pending `LICENSE` file).
