"""Environment-driven settings for the cn-astroturf-mapper worker.

Values are read at call time (not import time) where tests or operators need to
override them, through the small accessors below.
"""
from __future__ import annotations

import os
import tempfile


def env_str(name: str, default: str) -> str:
    return os.environ.get(name) or default


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        return float(raw) if raw not in (None, "") else default
    except ValueError:
        return default


def env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def index_root() -> str:
    return env_str("CN_INDEX_DIR", os.path.join(tempfile.gettempdir(), "cn-index"))


def duckdb_memory_limit() -> str:
    return env_str("CN_DUCKDB_MEMORY", "2GB")


def duckdb_threads() -> int:
    return env_int("CN_DUCKDB_THREADS", 0)


def bucket_count() -> int:
    return max(1, env_int("CN_BUCKETS", 64))


def download_concurrency() -> int:
    return max(1, env_int("CN_DOWNLOAD_CONCURRENCY", 4))


def convert_concurrency() -> int:
    return max(1, env_int("CN_CONVERT_CONCURRENCY", 1))


def global_clusters_enabled() -> bool:
    return env_bool("CN_GLOBAL_CLUSTERS", True)


def global_window_days() -> int:
    return env_int("CN_GLOBAL_WINDOW_DAYS", 180)


def global_min_ratings() -> int:
    return env_int("CN_GLOBAL_MIN_RATINGS", 10)


def global_max_ratings() -> int:
    return env_int("CN_GLOBAL_MAX_RATINGS", 20000)


def global_minhash_k() -> int:
    return env_int("CN_GLOBAL_MINHASH", 32)


def global_band_rows() -> int:
    return env_int("CN_GLOBAL_BAND_ROWS", 4)


def global_jaccard() -> float:
    return env_float("CN_GLOBAL_JACCARD", 0.5)


def global_min_cluster() -> int:
    return env_int("CN_GLOBAL_MIN_CLUSTER", 5)


def global_max_bucket() -> int:
    return env_int("CN_GLOBAL_MAX_BUCKET", 500)


def blob_config_json() -> str | None:
    return os.environ.get("CN_BLOB_CONFIG_JSON") or None


MISTRAL_CLOUD_SANDBOX_IMAGE = (
    "europe-west4-docker.pkg.dev/mistral-ci/public/agents-sdk-sandbox:2026.11.19-main-57226-8514d54"
    "@sha256:72e38105a686c562a97da27d5c95634a1997962feb25be6706a8a84c5dc85084"
)


def remote_compute() -> bool:
    return env_str("CN_COMPUTE", "local").strip().lower() == "mistral_cloud"


def compute_api_url() -> str:
    return env_str("CN_COMPUTE_API_URL", "https://api.cloud.mistral.ai").rstrip("/")


def compute_image() -> str:
    return env_str("CN_COMPUTE_IMAGE", MISTRAL_CLOUD_SANDBOX_IMAGE)


def compute_instance_type() -> str:
    return env_str("CN_COMPUTE_INSTANCE_TYPE", "3xlarge")


def compute_region() -> str:
    return env_str("CN_COMPUTE_REGION", "nl-north-1")


def compute_ttl_seconds() -> int:
    return max(3600, env_int("CN_COMPUTE_TTL_SECONDS", 13 * 3600))


def compute_requirements() -> str:
    return env_str("CN_COMPUTE_REQUIREMENTS", "/app/requirements.txt")


def compute_duckdb_memory() -> str:
    return env_str("CN_COMPUTE_DUCKDB_MEMORY", "16GB")


def compute_duckdb_threads() -> int:
    return env_int("CN_COMPUTE_DUCKDB_THREADS", 4)


def compute_poll_seconds() -> float:
    return env_float("CN_COMPUTE_POLL_SECONDS", 30.0)


def alert_webhook_url() -> str | None:
    return os.environ.get("CN_ALERT_WEBHOOK_URL") or os.environ.get("cn_alert_webhook_url") or None


X_MD_DEFAULT_BASE = "https://mdfromx.com"


def x_md_base_url() -> str:
    return env_str("X_MD_BASE_URL", X_MD_DEFAULT_BASE)


def x_md_retry_attempts() -> int:
    return max(1, env_int("CN_XMD_RETRY_ATTEMPTS", 4))


def x_md_retry_max_seconds() -> float:
    return env_float("CN_XMD_RETRY_MAX_SECONDS", 60.0)


def x_md_api_key() -> str | None:
    return os.environ.get("X_MD_API_KEY") or os.environ.get("x_md_api_key") or None


def xai_api_base() -> str:
    return env_str("XAI_API_BASE", "https://api.x.ai/v1")


def xai_xsearch_model() -> str:
    return env_str("XAI_XSEARCH_MODEL", "grok-4.7")


def grok_bin() -> str:
    return env_str("GROK_BIN", "grok")


def grok_home() -> str:
    return os.environ.get("GROK_HOME") or os.path.expanduser("~/.grok")
