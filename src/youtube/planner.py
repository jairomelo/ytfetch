from __future__ import annotations

from collections.abc import Collection
from dataclasses import asdict, dataclass, field
import math
from typing import Any


@dataclass
class VideoPlanItem:
    video_id: str
    title: str
    reported_comments: int | None
    current_status: str
    action: str  # "fetch_sample" | "fetch_full" | "resume_full" | "upgrade_full" | "skip"
    reason: str
    target_cap: int | None
    estimated_comments: int
    estimated_quota_units: int


@dataclass
class RetrievalPlan:
    mode: str  # "sample" | "full"
    total_videos: int
    eligible_videos: int
    skipped_videos: int
    total_reported_comments: int
    requested_cap_per_video: int | None
    effective_cap_per_video: int | None
    quota_budget: int | None
    estimated_total_comments: int
    estimated_quota_units: int
    warnings: list[str]
    items: list[VideoPlanItem]
    excluded_video_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "total_videos": self.total_videos,
            "eligible_videos": self.eligible_videos,
            "skipped_videos": self.skipped_videos,
            "excluded_video_ids": self.excluded_video_ids,
            "total_reported_comments": self.total_reported_comments,
            "requested_cap_per_video": self.requested_cap_per_video,
            "effective_cap_per_video": self.effective_cap_per_video,
            "quota_budget": self.quota_budget,
            "estimated_total_comments": self.estimated_total_comments,
            "estimated_quota_units": self.estimated_quota_units,
            "warnings": self.warnings,
            "items": [asdict(item) for item in self.items],
        }


def _estimate_video_units(reported: int | None, cap: int | None, include_reply_overhead: bool) -> tuple[int, int]:
    """Return (estimated_comments, estimated_quota_units) for a single video."""
    if reported == 0:
        return 0, 1
    if reported is None:
        target = cap if cap is not None else 100
        pages = max(1, math.ceil(target / 100))
        return target, pages
    target = min(reported, cap) if cap is not None else reported
    pages = max(1, math.ceil(target / 100))
    if include_reply_overhead and cap is None and reported > 100:
        # Rough conservative allowance for paginated comments.list on threads with >5 replies
        pages += max(0, math.ceil(pages * 0.15))
    return target, pages


def _classify_video(video: dict[str, Any], mode: str, refresh: bool) -> tuple[str, str]:
    availability = video.get("availability_status", "available")
    status = video.get("comments_status", "pending")

    if availability == "unavailable":
        return "skip", "video_unavailable"
    if status == "disabled":
        return "skip", "comments_disabled"
    if refresh:
        return ("fetch_sample" if mode == "sample" else "fetch_full"), "refresh_requested"
    if status == "completed":
        return "skip", "already_completed"
    if mode == "sample":
        if status == "sampled":
            return "skip", "already_sampled"
        if status in ("in_progress", "quota_paused"):
            return "fetch_sample", "sample_partial_or_paused"
        return "fetch_sample", "pending_sample"
    # Full mode
    if status == "sampled":
        return "upgrade_full", "upgrade_from_sample"
    if status in ("in_progress", "quota_paused"):
        return "resume_full", "resume_checkpoint"
    return "fetch_full", "pending_full"


def build_retrieval_plan(
    videos: list[dict[str, Any]],
    *,
    sample: bool = False,
    sample_max: int = 500,
    quota_budget: int | None = None,
    max_comments: int | None = None,
    refresh: bool = False,
    exclude_video_ids: Collection[str] | None = None,
) -> RetrievalPlan:
    mode = "sample" if sample else "full"
    requested_cap = max_comments if max_comments is not None else (sample_max if sample else None)
    effective_budget = quota_budget if quota_budget is not None else (1500 if sample else None)

    excluded_list = list(dict.fromkeys(v for v in (exclude_video_ids or ()) if v))
    excluded_set = set(excluded_list)
    active_videos = [v for v in videos if v["video_id"] not in excluded_set]

    classifications = [(v, *_classify_video(v, mode, refresh)) for v in active_videos]
    eligible = [(v, action, reason) for v, action, reason in classifications if action != "skip"]

    warnings: list[str] = []
    effective_cap = requested_cap

    if sample and eligible and effective_budget is not None:
        base_cap = max(1, requested_cap or sample_max)
        # Try stepping down by 100s (or down to 100 minimum) so total estimated units <= effective_budget
        candidate_caps: list[int] = []
        if base_cap >= 100:
            top = (base_cap // 100) * 100
            if top != base_cap:
                candidate_caps.append(base_cap)
            candidate_caps.extend(range(top, 99, -100))
        else:
            candidate_caps.append(base_cap)

        chosen_cap = candidate_caps[-1]
        for cand in candidate_caps:
            total_units = sum(
                _estimate_video_units(v.get("comment_count"), cand, include_reply_overhead=False)[1]
                for v, _, _ in eligible
            )
            if total_units <= effective_budget:
                chosen_cap = cand
                break
        effective_cap = chosen_cap
        if effective_cap < base_cap:
            warnings.append(
                f"Scaled sample cap from {base_cap} to {effective_cap} comments/video to fit quota budget ({effective_budget} units)."
            )

    items: list[VideoPlanItem] = []
    total_reported = 0
    est_total_comments = 0
    est_total_units = 0

    for v, action, reason in classifications:
        reported = v.get("comment_count")
        if reported is not None:
            total_reported += int(reported)

        if action == "skip":
            items.append(
                VideoPlanItem(
                    video_id=v["video_id"],
                    title=v.get("title") or v["video_id"],
                    reported_comments=reported,
                    current_status=v.get("comments_status", "pending"),
                    action=action,
                    reason=reason,
                    target_cap=None,
                    estimated_comments=0,
                    estimated_quota_units=0,
                )
            )
            continue

        est_comments, est_units = _estimate_video_units(
            reported,
            effective_cap,
            include_reply_overhead=(mode == "full"),
        )
        est_total_comments += est_comments
        est_total_units += est_units
        items.append(
            VideoPlanItem(
                video_id=v["video_id"],
                title=v.get("title") or v["video_id"],
                reported_comments=reported,
                current_status=v.get("comments_status", "pending"),
                action=action,
                reason=reason,
                target_cap=effective_cap,
                estimated_comments=est_comments,
                estimated_quota_units=est_units,
            )
        )

    if effective_budget is not None and est_total_units > effective_budget:
        warnings.append(
            f"Estimated quota ({est_total_units} units) exceeds budget ({effective_budget} units); "
            f"increase --quota-budget or run in multiple passes (checkpoints will resume cleanly)."
        )

    return RetrievalPlan(
        mode=mode,
        total_videos=len(active_videos),
        eligible_videos=len(eligible),
        skipped_videos=len(active_videos) - len(eligible),
        total_reported_comments=total_reported,
        requested_cap_per_video=requested_cap,
        effective_cap_per_video=effective_cap,
        quota_budget=effective_budget,
        estimated_total_comments=est_total_comments,
        estimated_quota_units=est_total_units,
        warnings=warnings,
        items=items,
        excluded_video_ids=excluded_list,
    )


def format_plan_summary(plan: RetrievalPlan) -> str:
    lines = [
        f"Retrieval Plan ({plan.mode.upper()} mode):",
        f"  Videos: {plan.total_videos} total | {plan.eligible_videos} to fetch | {plan.skipped_videos} skipped",
    ]
    if plan.excluded_video_ids:
        lines.append(
            f"  Excluded videos: {len(plan.excluded_video_ids)} ({', '.join(plan.excluded_video_ids)})"
        )
    lines.extend(
        [
            f"  Reported comments across videos: {plan.total_reported_comments:,}",
            f"  Cap per video: {plan.effective_cap_per_video if plan.effective_cap_per_video is not None else 'unlimited'}",
            f"  Estimated comments to fetch: {plan.estimated_total_comments:,}",
            f"  Estimated quota units (comments): {plan.estimated_quota_units:,}"
            + (f" (budget: {plan.quota_budget:,})" if plan.quota_budget is not None else ""),
        ]
    )
    for w in plan.warnings:
        lines.append(f"  [WARN] {w}")
    return "\n".join(lines)
