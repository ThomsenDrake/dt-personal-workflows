"""Workflow inputs and LLM output schemas."""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

VECTOR_NAMES = (
    "cross_handle_rater_map",
    "direction_lockstep",
    "enrollment_cohorts",
    "note_author_coordination",
    "synchronized_bursts",
    "baseline_null_model",
    "rater_concentration",
    "tag_lockstep",
    "viewpoint_adjustment",
    "global_clusters",
    "synchronized_corating",
)
DEFAULT_VECTORS = {name: True for name in VECTOR_NAMES}

SEVERITY_ORDER = ("none", "low", "medium", "high", "critical")


class AstroturfMapperInput(BaseModel):
    target_handles: list[str] = Field(description="X handles (with or without @) to treat as potential astroturfing targets")
    lookback_days: int = 90
    max_tweets_per_handle: int = 500
    with_replies: bool = False
    with_reposts: bool = False
    handle_source: Literal["xmd", "grok_x_search", "grok_cli", "auto"] = "xmd"
    history_scope: Literal["recent", "full"] = "full"
    max_history_posts: int = 50000
    use_resolution_cache: bool = True
    min_notes_for_rater: int = 3
    min_co_rating_overlap: float = 0.5
    min_cluster_size: int = 5
    co_rating_window_minutes: int = 30
    min_sync_overlap: float = 0.3
    min_sync_shared_notes: int = 3
    sync_null_permutations: int = 10
    burst_window_minutes: int = 30
    burst_min_ratings: int = 8
    burst_one_sided_ratio: float = 0.8
    burst_max_p_value: float = 0.001
    post_display_hours: float = 6.0
    detect_flips: bool = True
    model: str = "mistral-large-latest"
    vectors: dict[str, bool] = Field(default_factory=lambda: dict(DEFAULT_VECTORS))
    cross_handle_min_handles: int = 2
    direction_min_ratings: int = 5
    direction_one_sided_threshold: float = 0.9
    enrollment_cohort_min_size: int = 10
    sync_burst_min_shared_raters: int = 5
    baseline_sample_per_rater: int = 200
    max_raters_history: int = 3000
    concentration_threshold: float = 0.5
    concentration_min_ratings: int = 3
    null_permutations: int = 200
    control_sets: int = 20
    max_calibration_posts: int = 300
    min_notes_for_calibration: int = 5
    index_max_age_days: int = 3
    max_vector_rows_in_result: int = 200
    omit_tweet_ids_from_result: bool = False


class IndexIngestInput(BaseModel):
    force: bool = False
    max_age_days: int = 0
    global_clusters: bool = True


class WatchInput(BaseModel):
    watchlist: list[str] = Field(description="X handles to re-audit on every scheduled run")
    params: dict = Field(default_factory=dict, description="Extra AstroturfMapperInput fields applied to every run")
    alert_min_severity: Literal["low", "medium", "high", "critical"] = "medium"
    alert_on_new_clusters: bool = True


class GrokDeviceLoginInput(BaseModel):
    user_code: str = Field(description="The device code you entered at the verification URL")


class EvidenceItem(BaseModel):
    claim: str
    finding_ids: list[str] = Field(description="IDs of the detector findings that support this claim, copied exactly")


class HandleAssessment(BaseModel):
    handle: str
    targeted: bool
    summary: str
    evidence: list[EvidenceItem]
    recommended_actions: list[str]


class VectorAssessment(BaseModel):
    assessment: str
    evidence: list[EvidenceItem] = Field(default_factory=list)


class CampaignAssessment(BaseModel):
    overall_summary: str
    per_handle: list[HandleAssessment]
    methodology_caveats: list[str]
    vectors: dict[str, VectorAssessment] = Field(default_factory=dict)


def vector_enabled(p, name: str) -> bool:
    v = getattr(p, "vectors", None) or {}
    return bool(v.get(name, DEFAULT_VECTORS.get(name, True)))


def severity_at_least(severity: Optional[str], floor: str) -> bool:
    if severity not in SEVERITY_ORDER:
        return False
    return SEVERITY_ORDER.index(severity) >= SEVERITY_ORDER.index(floor)
