from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any
import uuid

from youtube.db import DEFAULT_DB_PATH, YouTubeDatabase
from youtube.exporter import build_report_data, export_bundle
from youtube.get_data import (
    CacheMissError,
    QuotaExceededError,
    QuotaTracker,
    ResourceNotFoundError,
    fetch_channel,
    fetch_playlist,
    fetch_video_comments,
    fetch_video_metadata,
)
from youtube.helpers import resolve_video_id, sanitize_filename, strip_url
from youtube.planner import build_retrieval_plan, format_plan_summary

_VALID_FORMATS = {"parquet", "csv", "jsonl"}


def _parse_formats(raw: str) -> list[str]:
    parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ValueError("At least one export format must be specified.")
    invalid = [p for p in parts if p not in _VALID_FORMATS]
    if invalid:
        raise ValueError(f"Invalid format(s): {', '.join(invalid)}. Choose from parquet, csv, jsonl.")
    return list(dict.fromkeys(parts))


def _parse_excluded_videos(raw_values: list[str] | None) -> list[str]:
    if not raw_values:
        return []
    parsed = [resolve_video_id(val) for val in raw_values]
    return list(dict.fromkeys(parsed))


def _default_out_dir(target_type: str, target_id: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path("exports") / f"{target_type}_{sanitize_filename(target_id)}_{stamp}"


def _add_common_args(
    parser: argparse.ArgumentParser,
    *,
    include_fetch_flags: bool = True,
    include_exclude_video: bool = False,
) -> None:
    parser.add_argument(
        "--formats",
        default="parquet",
        help="Comma-separated comment export formats: parquet,csv,jsonl (default: parquet).",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Output directory for exported datasets and reports (default: exports/<target>_<timestamp>/).",
    )
    parser.add_argument(
        "--db-path",
        default=str(DEFAULT_DB_PATH),
        help=f"SQLite cache database path (default: {DEFAULT_DB_PATH}).",
    )
    if include_exclude_video:
        parser.add_argument(
            "--exclude-video",
            action="append",
            default=[],
            dest="exclude_videos",
            metavar="URL_OR_ID",
            help="YouTube video URL or ID to exclude from planning, fetching, exports, and reports (repeatable).",
        )
    if include_fetch_flags:
        parser.add_argument(
            "--sample",
            action="store_true",
            help="Safe sample mode: pre-scan comment counts and fetch top relevance comments within quota budget.",
        )
        parser.add_argument(
            "--sample-max",
            type=int,
            default=500,
            help="Target max comments per video in --sample mode (default: 500).",
        )
        parser.add_argument(
            "--quota-budget",
            type=int,
            default=None,
            help="Quota unit budget used by --sample planner (default: 1500 when --sample is set).",
        )
        parser.add_argument(
            "--max-comments",
            type=int,
            default=None,
            help="Explicit max comments cap per video.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Pre-scan metadata and print the retrieval/quota plan without fetching comments.",
        )
        parser.add_argument(
            "--skip-comments",
            action="store_true",
            help="Fetch metadata and generate reports without downloading comments.",
        )
        parser.add_argument(
            "--refresh",
            action="store_true",
            help="Bypass cache TTL and completed comment status to re-fetch from the API.",
        )
        parser.add_argument(
            "--cache-only",
            action="store_true",
            help="Do not call YouTube API; export strictly from local SQLite cache.",
        )
        parser.add_argument(
            "--metadata-ttl-hours",
            type=float,
            default=24.0,
            help="Metadata cache TTL in hours (default: 24.0).",
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytfetch",
        description="Channel-agnostic YouTube bulk comment collector, SQLite cache, and text-analysis exporter.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pl = sub.add_parser("playlist", help="Collect playlist metadata, video stats, and comments.")
    p_pl.add_argument("target", help="YouTube playlist URL or playlist ID.")
    _add_common_args(p_pl, include_exclude_video=True)

    p_vid = sub.add_parser("video", help="Collect single video metadata and comments.")
    p_vid.add_argument("target", help="YouTube video URL or video ID.")
    _add_common_args(p_vid)

    p_ch = sub.add_parser("channel", help="Collect channel metadata (and optionally uploads playlist).")
    p_ch.add_argument("target", help="YouTube channel URL, @handle, or channel ID.")
    p_ch.add_argument(
        "--include-uploads",
        action="store_true",
        help="Also traverse the channel's uploads playlist and fetch video comments.",
    )
    _add_common_args(p_ch, include_exclude_video=True)

    p_exp = sub.add_parser("export", help="Export cached data and reports offline from SQLite.")
    p_exp.add_argument(
        "target_type",
        choices=["playlist", "video", "channel"],
        help="Entity type to export from cache.",
    )
    p_exp.add_argument("target", help="YouTube URL, @handle, or ID.")
    _add_common_args(p_exp, include_fetch_flags=False, include_exclude_video=True)

    return parser


def _run_comment_pipeline(
    db: YouTubeDatabase,
    *,
    target_type: str,
    target_id: str,
    videos: list[dict[str, Any]],
    channel: dict[str, Any] | None,
    playlist: dict[str, Any] | None,
    args: argparse.Namespace,
    formats: list[str],
    tracker: QuotaTracker,
    youtube: Any = None,
    excluded_video_ids: list[str] | None = None,
) -> int:
    sample_mode = bool(getattr(args, "sample", False))
    cache_only = bool(getattr(args, "cache_only", False))
    skip_comments = bool(getattr(args, "skip_comments", False))
    dry_run = bool(getattr(args, "dry_run", False))
    refresh = bool(getattr(args, "refresh", False))
    mode_label = "cache_only" if cache_only else ("sample" if sample_mode else "full")
    excluded_ids = list(excluded_video_ids or ())
    excluded_set = set(excluded_ids)

    plan = build_retrieval_plan(
        videos,
        sample=sample_mode,
        sample_max=getattr(args, "sample_max", 500),
        quota_budget=getattr(args, "quota_budget", None),
        max_comments=getattr(args, "max_comments", None),
        refresh=refresh,
        exclude_video_ids=excluded_ids,
    )

    if dry_run:
        print(format_plan_summary(plan))
        return 0

    run_id = uuid.uuid4().hex[:12]
    db.start_run(run_id, target_type, target_id, mode_label)
    status = "completed"
    notes: list[str] = list(plan.warnings)
    comments_written = 0
    videos_processed = 0

    if not cache_only and not skip_comments:
        plan_by_id = {item.video_id: item for item in plan.items}
        try:
            for video in videos:
                vid = video["video_id"]
                if vid in excluded_set:
                    continue
                plan_item = plan_by_id.get(vid)
                if plan_item is None or plan_item.action == "skip":
                    continue
                written = fetch_video_comments(
                    db,
                    youtube,
                    vid,
                    mode=("sample" if sample_mode else "full"),
                    max_comments=plan_item.target_cap,
                    refresh=refresh,
                    tracker=tracker,
                )
                comments_written += written
                videos_processed += 1
        except QuotaExceededError as err:
            status = "quota_paused"
            notes.append(f"{err} Progress checkpointed in SQLite; re-run to resume.")

    # Reload latest video rows after comment fetching
    if target_type == "playlist":
        latest_videos = db.get_playlist_videos(target_id, exclude_video_ids=excluded_ids)
    elif target_type == "channel":
        latest_videos = db.get_channel_videos(target_id, exclude_video_ids=excluded_ids)
    else:
        v_row = db.get_video(target_id)
        latest_videos = [v_row] if (v_row and v_row["video_id"] not in excluded_set) else []

    db.finish_run(
        run_id,
        status=status,
        quota_units_estimated=tracker.units_used,
        videos_processed=videos_processed,
        comments_written=comments_written,
        notes="; ".join(notes) if notes else None,
    )

    report = build_report_data(
        db,
        target_type=target_type,
        target_id=target_id,
        mode=mode_label,
        status=status,
        quota_units_used=tracker.units_used,
        api_calls=tracker.api_calls,
        cache_hits=tracker.cache_hits,
        channel=channel,
        playlist=playlist,
        videos=latest_videos,
        plan_summary=plan.to_dict(),
        notes=notes,
        excluded_video_ids=excluded_ids,
    )

    out_dir = Path(args.out_dir) if args.out_dir else _default_out_dir(target_type, target_id)
    export_comments = not skip_comments or bool(
        db.query_export_rows(target_type, target_id, exclude_video_ids=excluded_ids)
    )
    written_files = export_bundle(
        db,
        out_dir=out_dir,
        target_type=target_type,
        target_id=target_id,
        formats=formats,
        report=report,
        export_comments=export_comments,
        exclude_video_ids=excluded_ids,
    )

    print(f"Status: {status} | Mode: {mode_label}")
    excluded_suffix = f" (excluded: {len(excluded_ids)})" if excluded_ids else ""
    print(
        f"Videos: {len(latest_videos)}{excluded_suffix} | New comments written: {comments_written} | "
        f"Quota units: {tracker.units_used} (cache hits: {tracker.cache_hits})"
    )
    for label, path in written_files.items():
        print(f"  {label}: {path}")

    return 1 if status == "quota_paused" else 0


def main(argv: list[str] | None = None, youtube: Any = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        formats = _parse_formats(args.formats)
        excluded_video_ids = _parse_excluded_videos(getattr(args, "exclude_videos", None))
    except ValueError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 2

    command = args.command
    if command == "export":
        args.cache_only = True
        args.sample = False
        args.skip_comments = False
        args.dry_run = False
        args.refresh = False
        args.metadata_ttl_hours = 24.0
        target_type = args.target_type
    else:
        target_type = command

    tracker = QuotaTracker()
    try:
        with YouTubeDatabase(args.db_path) as db:
            if target_type == "playlist":
                playlist, videos, channel = fetch_playlist(
                    db,
                    youtube,
                    args.target,
                    ttl_hours=args.metadata_ttl_hours,
                    refresh=args.refresh,
                    cache_only=args.cache_only,
                    exclude_video_ids=excluded_video_ids,
                    tracker=tracker,
                )
                return _run_comment_pipeline(
                    db,
                    target_type="playlist",
                    target_id=playlist["playlist_id"],
                    videos=videos,
                    channel=channel,
                    playlist=playlist,
                    args=args,
                    formats=formats,
                    tracker=tracker,
                    youtube=youtube,
                    excluded_video_ids=excluded_video_ids,
                )

            if target_type == "video":
                video, channel = fetch_video_metadata(
                    db,
                    youtube,
                    args.target,
                    ttl_hours=args.metadata_ttl_hours,
                    refresh=args.refresh,
                    cache_only=args.cache_only,
                    tracker=tracker,
                )
                excluded_set = set(excluded_video_ids)
                videos = [] if video["video_id"] in excluded_set else [video]
                return _run_comment_pipeline(
                    db,
                    target_type="video",
                    target_id=video["video_id"],
                    videos=videos,
                    channel=channel,
                    playlist=None,
                    args=args,
                    formats=formats,
                    tracker=tracker,
                    youtube=youtube,
                    excluded_video_ids=excluded_video_ids,
                )

            if target_type == "channel":
                channel = fetch_channel(
                    db,
                    youtube,
                    args.target,
                    ttl_hours=args.metadata_ttl_hours,
                    refresh=args.refresh,
                    cache_only=args.cache_only,
                    tracker=tracker,
                )
                include_uploads = bool(getattr(args, "include_uploads", False))
                if include_uploads and channel.get("uploads_playlist_id"):
                    playlist, videos, _ = fetch_playlist(
                        db,
                        youtube,
                        channel["uploads_playlist_id"],
                        ttl_hours=args.metadata_ttl_hours,
                        refresh=args.refresh,
                        cache_only=args.cache_only,
                        exclude_video_ids=excluded_video_ids,
                        tracker=tracker,
                    )
                    return _run_comment_pipeline(
                        db,
                        target_type="playlist",
                        target_id=playlist["playlist_id"],
                        videos=videos,
                        channel=channel,
                        playlist=playlist,
                        args=args,
                        formats=formats,
                        tracker=tracker,
                        youtube=youtube,
                        excluded_video_ids=excluded_video_ids,
                    )

                videos = db.get_channel_videos(
                    channel["channel_id"], exclude_video_ids=excluded_video_ids
                )
                if not include_uploads and command == "channel":
                    args.skip_comments = True
                return _run_comment_pipeline(
                    db,
                    target_type="channel",
                    target_id=channel["channel_id"],
                    videos=videos,
                    channel=channel,
                    playlist=None,
                    args=args,
                    formats=formats,
                    tracker=tracker,
                    youtube=youtube,
                    excluded_video_ids=excluded_video_ids,
                )

    except (CacheMissError, ResourceNotFoundError, ValueError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 2
    except QuotaExceededError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
