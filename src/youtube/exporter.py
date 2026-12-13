from __future__ import annotations

from collections.abc import Collection
import csv
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from youtube.db import YouTubeDatabase
from youtube.helpers import channel_url, dump_json, normalize_line_separators, playlist_url, utc_now_iso, video_url

COMMENT_COLUMNS: list[str] = [
    "comment_id",
    "thread_id",
    "parent_id",
    "is_reply",
    "comment_type",
    "video_id",
    "video_title",
    "video_published_at",
    "playlist_id",
    "channel_id",
    "channel_title",
    "author_display_name",
    "author_channel_id",
    "author_channel_url",
    "is_channel_owner",
    "text_original",
    "text_clean",
    "char_count",
    "word_count",
    "like_count",
    "reply_count",
    "published_at",
    "updated_at",
    "captured_at",
]

COMMENT_ARROW_SCHEMA = pa.schema(
    [
        pa.field("comment_id", pa.string()),
        pa.field("thread_id", pa.string()),
        pa.field("parent_id", pa.string()),
        pa.field("is_reply", pa.bool_()),
        pa.field("comment_type", pa.string()),
        pa.field("video_id", pa.string()),
        pa.field("video_title", pa.string()),
        pa.field("video_published_at", pa.string()),
        pa.field("playlist_id", pa.string()),
        pa.field("channel_id", pa.string()),
        pa.field("channel_title", pa.string()),
        pa.field("author_display_name", pa.string()),
        pa.field("author_channel_id", pa.string()),
        pa.field("author_channel_url", pa.string()),
        pa.field("is_channel_owner", pa.bool_()),
        pa.field("text_original", pa.string()),
        pa.field("text_clean", pa.string()),
        pa.field("char_count", pa.int64()),
        pa.field("word_count", pa.int64()),
        pa.field("like_count", pa.int64()),
        pa.field("reply_count", pa.int64()),
        pa.field("published_at", pa.string()),
        pa.field("updated_at", pa.string()),
        pa.field("captured_at", pa.string()),
    ]
)


def write_parquet(rows: list[dict[str, Any]], path: str | Path) -> Path:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    normalized_rows = [{col: row.get(col) for col in COMMENT_COLUMNS} for row in rows]
    table = pa.Table.from_pylist(normalized_rows, schema=COMMENT_ARROW_SCHEMA)
    pq.write_table(table, out_path)
    return out_path


def write_csv(rows: list[dict[str, Any]], path: str | Path) -> Path:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COMMENT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {k: normalize_line_separators(v) if isinstance(v, str) else v for k, v in row.items()}
            )
    return out_path


def write_jsonl(rows: list[dict[str, Any]], path: str | Path) -> Path:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(dump_json(row) + "\n")
    return out_path


def _format_channel_summary(ch: dict[str, Any] | None) -> dict[str, Any] | None:
    if not ch:
        return None
    cid = ch["channel_id"]
    slug = ch.get("slug")
    return {
        "channel_id": cid,
        "name": ch.get("title"),
        "slug": slug,
        "owner": ch.get("title"),
        "owner_note": "YouTube Data API v3 exposes channel title/customUrl rather than a separate legal owner field.",
        "url": channel_url(cid, slug),
        "video_count": ch.get("video_count"),
        "subscriber_count": ch.get("subscriber_count"),
        "hidden_subscriber_count": bool(ch.get("hidden_subscriber_count")),
        "view_count": ch.get("view_count"),
        "description": ch.get("description"),
        "published_at": ch.get("published_at"),
        "country": ch.get("country"),
        "uploads_playlist_id": ch.get("uploads_playlist_id"),
        "fetched_at": ch.get("fetched_at"),
    }


def build_report_data(
    db: YouTubeDatabase,
    *,
    target_type: str,
    target_id: str,
    mode: str,
    status: str,
    quota_units_used: int,
    api_calls: int,
    cache_hits: int,
    channel: dict[str, Any] | None = None,
    playlist: dict[str, Any] | None = None,
    videos: list[dict[str, Any]] | None = None,
    plan_summary: dict[str, Any] | None = None,
    notes: list[str] | None = None,
    excluded_video_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    excluded_list = list(dict.fromkeys(v for v in (excluded_video_ids or ()) if v))
    excluded_set = set(excluded_list)
    videos = [v for v in (videos or []) if v["video_id"] not in excluded_set]
    video_ids = [v["video_id"] for v in videos]
    comment_counts = db.count_comments_by_video(video_ids)

    video_reports: list[dict[str, Any]] = []
    computed_total_views = 0
    computed_total_reported_comments = 0
    fetched_total_comments = 0
    fetched_top_level_total = 0
    fetched_replies_total = 0

    distinct_channel_ids: list[str] = []
    if channel and channel.get("channel_id"):
        distinct_channel_ids.append(channel["channel_id"])

    for v in videos:
        vid = v["video_id"]
        if v.get("channel_id") and v["channel_id"] not in distinct_channel_ids:
            distinct_channel_ids.append(v["channel_id"])
        counts = comment_counts.get(vid, {"top_level": 0, "replies": 0, "total": 0})
        if v.get("view_count") is not None:
            computed_total_views += int(v["view_count"])
        if v.get("comment_count") is not None:
            computed_total_reported_comments += int(v["comment_count"])
        fetched_top_level_total += counts["top_level"]
        fetched_replies_total += counts["replies"]
        fetched_total_comments += counts["total"]

        video_reports.append(
            {
                "video_id": vid,
                "slug": vid,
                "url": video_url(vid),
                "channel_id": v.get("channel_id"),
                "title": v.get("title"),
                "description": v.get("description"),
                "duration_iso": v.get("duration_iso"),
                "duration_seconds": v.get("duration_seconds"),
                "published_at": v.get("published_at"),
                "view_count": v.get("view_count"),
                "like_count": v.get("like_count"),
                "reported_comment_count": v.get("comment_count"),
                "fetched_top_level_comments": counts["top_level"],
                "fetched_replies": counts["replies"],
                "fetched_total_comments": counts["total"],
                "availability_status": v.get("availability_status"),
                "comments_status": v.get("comments_status"),
                "comments_order": v.get("comments_order"),
                "comments_fetched_at": v.get("comments_fetched_at"),
                "error_message": v.get("error_message"),
            }
        )

    channel_summaries: list[dict[str, Any]] = []
    for cid in distinct_channel_ids:
        ch_row = channel if (channel and channel.get("channel_id") == cid) else db.get_channel(channel_id=cid)
        formatted = _format_channel_summary(ch_row)
        if formatted:
            channel_summaries.append(formatted)

    playlist_summary: dict[str, Any] | None = None
    if playlist:
        pid = playlist["playlist_id"]
        playlist_summary = {
            "playlist_id": pid,
            "name": playlist.get("title"),
            "slug": pid,
            "url": playlist_url(pid),
            "channel_id": playlist.get("channel_id"),
            "description": playlist.get("description"),
            "published_at": playlist.get("published_at"),
            "declared_video_count": playlist.get("item_count"),
            "fetched_video_count": len(videos),
            "playlist_view_count": None,
            "playlist_view_count_note": (
                "YouTube Data API v3 playlists.list does not expose a native playlist view count; "
                "use computed_total_video_views as the sum of video views."
            ),
            "computed_total_video_views": computed_total_views,
            "computed_total_reported_comments": computed_total_reported_comments,
            "fetched_top_level_comments": fetched_top_level_total,
            "fetched_replies": fetched_replies_total,
            "fetched_total_comments": fetched_total_comments,
            "fetched_at": playlist.get("fetched_at"),
        }

    return {
        "captured_at": utc_now_iso(),
        "run": {
            "target_type": target_type,
            "target_id": target_id,
            "mode": mode,
            "status": status,
            "quota_units_used": quota_units_used,
            "api_calls": api_calls,
            "cache_hits": cache_hits,
            "excluded_video_ids": excluded_list,
            "notes": notes or [],
        },
        "retrieval_plan": plan_summary,
        "channel": _format_channel_summary(channel) or (channel_summaries[0] if channel_summaries else None),
        "channels": channel_summaries,
        "playlist": playlist_summary,
        "summary": {
            "video_count": len(videos),
            "computed_total_video_views": computed_total_views,
            "computed_total_reported_comments": computed_total_reported_comments,
            "fetched_top_level_comments": fetched_top_level_total,
            "fetched_replies": fetched_replies_total,
            "fetched_total_comments": fetched_total_comments,
        },
        "videos": video_reports,
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    run = report["run"]
    lines: list[str] = [
        "# YouTube Capture Report",
        "",
        f"- **Captured At**: `{report['captured_at']}`",
        f"- **Target**: `{run['target_type']}` (`{run['target_id']}`)",
        f"- **Mode**: `{run['mode']}` | **Status**: `{run['status']}`",
        f"- **API Quota Used**: `{run['quota_units_used']}` units (`{run['api_calls']}` API calls, `{run['cache_hits']}` cache hits)",
    ]
    if run.get("excluded_video_ids"):
        excluded_formatted = ", ".join(f"`{vid}`" for vid in run["excluded_video_ids"])
        lines.append(
            f"- **Excluded Videos**: {len(run['excluded_video_ids'])} ({excluded_formatted})"
        )
    lines.append("")

    if run.get("notes"):
        lines.append("## Notes")
        for note in run["notes"]:
            lines.append(f"- {note}")
        lines.append("")

    ch = report.get("channel")
    if ch:
        lines.extend(
            [
                "## Channel",
                f"- **Name**: {ch.get('name') or 'N/A'}",
                f"- **Slug**: `{ch.get('slug') or ch['channel_id']}` (`{ch['channel_id']}`)",
                f"- **Owner**: {ch.get('owner') or 'N/A'} _({ch.get('owner_note')})_",
                f"- **Subscribers**: {ch.get('subscriber_count') if not ch.get('hidden_subscriber_count') else 'Hidden'}",
                f"- **Videos**: {ch.get('video_count')} | **Channel Views**: {ch.get('view_count')}",
                f"- **URL**: {ch.get('url')}",
                "",
            ]
        )
        if ch.get("description"):
            lines.extend(["**Description:**", "", ch["description"], ""])

    pl = report.get("playlist")
    if pl:
        lines.extend(
            [
                "## Playlist",
                f"- **Name**: {pl.get('name') or 'N/A'}",
                f"- **ID / Slug**: `{pl['playlist_id']}`",
                f"- **URL**: {pl.get('url')}",
                f"- **Videos (declared / fetched)**: {pl.get('declared_video_count')} / {pl.get('fetched_video_count')}",
                f"- **Playlist Views**: `null` _({pl.get('playlist_view_count_note')})_",
                f"- **Computed Total Video Views**: {pl.get('computed_total_video_views'):,}",
                f"- **Reported Comments Total**: {pl.get('computed_total_reported_comments'):,}",
                f"- **Fetched Comments Total**: {pl.get('fetched_total_comments'):,} ({pl.get('fetched_top_level_comments'):,} top-level, {pl.get('fetched_replies'):,} replies)",
                "",
            ]
        )

    videos = report.get("videos") or []
    if videos:
        lines.extend(
            [
                "## Videos",
                "",
                "| Video ID | Title | Duration (s) | Published | Views | Reported Comments | Fetched (Top / Replies / Total) | Status |",
                "|---|---|---:|---|---:|---:|---:|---|",
            ]
        )
        for v in videos:
            title = (v.get("title") or "Unavailable").replace("|", "\\|").replace("\n", " ")
            dur = v.get("duration_seconds")
            views = v.get("view_count")
            rep = v.get("reported_comment_count")
            fetched_str = f"{v['fetched_top_level_comments']} / {v['fetched_replies']} / {v['fetched_total_comments']}"
            lines.append(
                f"| `{v['video_id']}` | {title} | {dur if dur is not None else '-'} | "
                f"{v.get('published_at') or '-'} | {f'{views:,}' if views is not None else '-'} | "
                f"{f'{rep:,}' if rep is not None else '-'} | {fetched_str} | `{v.get('comments_status')}` |"
            )
        lines.append("")

    return normalize_line_separators("\n".join(lines))


def export_bundle(
    db: YouTubeDatabase,
    *,
    out_dir: str | Path,
    target_type: str,
    target_id: str,
    formats: list[str],
    report: dict[str, Any],
    export_comments: bool = True,
    exclude_video_ids: Collection[str] | None = None,
) -> dict[str, Path]:
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}

    if export_comments:
        rows = db.query_export_rows(
            target_type, target_id, exclude_video_ids=exclude_video_ids
        )
        for fmt in formats:
            fmt_clean = fmt.strip().lower()
            if fmt_clean == "parquet":
                written["parquet"] = write_parquet(rows, out_path / "comments.parquet")
            elif fmt_clean == "csv":
                written["csv"] = write_csv(rows, out_path / "comments.csv")
            elif fmt_clean == "jsonl":
                written["jsonl"] = write_jsonl(rows, out_path / "comments.jsonl")
            else:
                raise ValueError(f"Unsupported export format: {fmt}")

    report_json_path = out_path / "report.json"
    with open(report_json_path, "w", encoding="utf-8") as f:
        f.write(dump_json(report, indent=2))
    written["report_json"] = report_json_path

    report_md_path = out_path / "report.md"
    with open(report_md_path, "w", encoding="utf-8") as f:
        f.write(render_markdown_report(report))
    written["report_md"] = report_md_path

    return written
