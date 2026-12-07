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
    enrollment_cohort_max_p_value: float = 0.001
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


class ClaimStatement(BaseModel):
    """Numbers a claim states, each checked against the data when given."""
    group_size: Optional[int] = Field(None, description="How many accounts the claim says vote together (\"about 525\")")
    agreement_pct: Optional[float] = Field(None, description="How often the claim says they vote the same way (\"98%\")")
    helpful_ratio: Optional[float] = Field(None, description="Claimed helpful : not-helpful ratio on notes against the targets (53 for \"53-to-1\")")
    unconnected_helpful_pct: Optional[float] = Field(None, description="Claimed helpful rate of raters outside the group (\"56%\")")
    present_on: dict[str, int] = Field(default_factory=dict, description="Claimed group members per account (\"about 520 on Hasan's notes\")")


class ClaimCheckInput(BaseModel):
    group_handles: list[str] = Field(description="Accounts whose notes define the one-sided rater groups (the claim's targets)")
    test_handles: list[str] = Field(default_factory=list, description="Other accounts to measure the groups on (not used to build them)")
    comparison_sets: dict[str, list[str]] = Field(default_factory=dict, description="Named sets of other accounts to run the same group rule on")
    claim_text: str = ""
    claim: ClaimStatement = Field(default_factory=ClaimStatement)
    min_handles: int = 2
    min_ratings: int = 5
    one_sided_threshold: float = 0.9
    leave_one_out: bool = True
    batch_null_draws: int = 300
    control_sets: int = 10
    handle_source: Literal["xmd", "grok_x_search", "grok_cli", "auto"] = "xmd"
    history_scope: Literal["recent", "full"] = "full"
    lookback_days: int = 90
    max_history_posts: int = 50000
    with_replies: bool = False
    use_resolution_cache: bool = True
    index_max_age_days: int = 3
    write_summary: bool = True
    model: str = "mistral-large-latest"

    def all_handles(self) -> list[str]:
        seen: list[str] = []
        for h in [*self.group_handles, *self.test_handles, *(h for v in self.comparison_sets.values() for h in v)]:
            h = h.strip().lstrip("@")
            if h and h not in seen:
                seen.append(h)
        return seen

    def resolver_input(self) -> "AstroturfMapperInput":
        return AstroturfMapperInput(target_handles=self.all_handles(), handle_source=self.handle_source,
                                    history_scope=self.history_scope, lookback_days=self.lookback_days,
                                    max_history_posts=self.max_history_posts, with_replies=self.with_replies,
                                    use_resolution_cache=self.use_resolution_cache)


class ClaimVerdictItem(BaseModel):
    check_id: str
    verdict: Literal["consistent", "not consistent", "not tested"]


class ClaimSummary(BaseModel):
    verdicts: list[ClaimVerdictItem] = Field(description="One entry per check, copying the verdict given in the table exactly")
    summary: str = Field(description="A short plain-language summary of what the checks show, using only numbers from the table")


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
