"""Daily Parquet index of the public Community Notes snapshot, built and queried with DuckDB.

Layout under <root>/snapshots/<YYYY-MM-DD>/:
  _staging/<table>/<shard>.parquet  per-shard checkpoints (resumable ingest, removed after finalize)
  manifest.json                     written last; its presence marks the snapshot as ready and its
                                    data_dir names the build directory below that readers use
  build-<timestamp>/                one finalize run; a rebuild writes a new directory and swaps the
                                    manifest atomically, so readers of the old build are not disturbed
    notes.parquet                     noteId, tweetId, authorId, createdAtMillis, classification, summary
    tweet_stats.parquet             tweetId, n_notes, n_ratings, first_note_ms
    status.parquet                  one row per note, first/current/latest status columns
    enrollment.parquet              participantId, enrollment state, modelingGroup, times
    ratings_by_note/bucket=K/       ratings hash-partitioned by noteId, sorted by noteId
    ratings_by_rater/bucket=K/      the same ratings hash-partitioned and sorted by raterId
    rater_stats.parquet             raterId, n_ratings
    global_clusters.parquet         snapshot-wide co-rating clusters (MinHash LSH), optional
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

import duckdb

from . import config
from .graph import UnionFind

logger = logging.getLogger(__name__)

TAG_COLUMNS = (
    "helpfulOther", "helpfulInformative", "helpfulClear", "helpfulEmpathetic", "helpfulGoodSources",
    "helpfulUniqueContext", "helpfulAddressesClaim", "helpfulImportantContext", "helpfulUnbiasedLanguage",
    "notHelpfulOther", "notHelpfulIncorrect", "notHelpfulSourcesMissingOrUnreliable",
    "notHelpfulOpinionSpeculationOrBias", "notHelpfulMissingKeyPoints", "notHelpfulOutdated",
    "notHelpfulHardToUnderstand", "notHelpfulArgumentativeOrBiased", "notHelpfulOffTopic",
    "notHelpfulSpamHarassmentOrAbuse", "notHelpfulIrrelevantSources", "notHelpfulOpinionSpeculation",
    "notHelpfulNoteNotNeeded",
)
STATUS_TEXT = ("firstNonNMRStatus", "currentStatus", "mostRecentNonNMRStatus", "lockedStatus")
STATUS_TS = ("createdAtMillis", "timestampMillisOfFirstNonNMRStatus", "timestampMillisOfCurrentStatus",
             "timestampMillisOfLatestNonNMRStatus", "timestampMillisOfStatusLock")
MANIFEST = "manifest.json"
INDEX_VERSION = 1


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{config.duckdb_memory_limit()}'")
    threads = config.duckdb_threads()
    if threads > 0:
        con.execute(f"SET threads={threads}")
    tmp = os.path.join(config.index_root(), "_duckdb_tmp")
    os.makedirs(tmp, exist_ok=True)
    con.execute(f"SET temp_directory='{_q(tmp)}'")
    con.execute("SET preserve_insertion_order=false")
    return con


def _q(s: str) -> str:
    return s.replace("'", "''")


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def snapshot_dir(snapshot_key: str, root: Optional[str] = None) -> str:
    return os.path.join(root or config.index_root(), "snapshots", snapshot_key)


def data_dir(snapshot_key: str, manifest: Optional[dict], root: Optional[str] = None) -> str:
    return os.path.join(snapshot_dir(snapshot_key, root), (manifest or {}).get("data_dir") or "")


def staging_path(snapshot_key: str, table: str, shard_index: int, root: Optional[str] = None) -> str:
    return os.path.join(snapshot_dir(snapshot_key, root), "_staging", table, f"{shard_index:05d}.parquet")


def read_manifest(snapshot_key: str, root: Optional[str] = None) -> Optional[dict]:
    path = os.path.join(snapshot_dir(snapshot_key, root), MANIFEST)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        m = json.load(f)
    if m.get("index_version") != INDEX_VERSION or m.get("duckdb_version") != duckdb.__version__:
        return None
    return m


def ready_snapshots(root: Optional[str] = None) -> list[dict]:
    base = os.path.join(root or config.index_root(), "snapshots")
    if not os.path.isdir(base):
        return []
    out = []
    for key in sorted(os.listdir(base), reverse=True):
        m = read_manifest(key, root)
        if m:
            out.append(m)
    return out


def _extract_tsv(zip_path: str, out_dir: str) -> str:
    with zipfile.ZipFile(zip_path) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".tsv"))
        out = os.path.join(out_dir, "shard.tsv")
        with zf.open(name) as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1 << 22)
    return out


def _tsv_source(path: str) -> str:
    return (f"read_csv('{_q(path)}', delim='\\t', header=true, all_varchar=true, quote='\"', escape='\"', "
            f"max_line_size=20000000, ignore_errors=true, null_padding=true, parallel=false)")


def _columns(con, src: str) -> set:
    return {row[0] for row in con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()}


def _coalesce(cols: set, *names: str, cast: Optional[str] = None) -> str:
    present = [_ident(n) for n in names if n in cols]
    if not present:
        expr = "NULL"
    elif len(present) == 1:
        expr = present[0]
    else:
        expr = f"COALESCE({', '.join(f'NULLIF({c}, {chr(39)}{chr(39)})' for c in present)})"
    if cast:
        return f"TRY_CAST({expr} AS {cast})"
    return expr


def _select_for(table: str, cols: set) -> str:
    if table == "notes":
        return (f"SELECT {_coalesce(cols, 'noteId')} AS noteId, {_coalesce(cols, 'tweetId')} AS tweetId, "
                f"{_coalesce(cols, 'noteAuthorParticipantId', 'participantId')} AS authorId, "
                f"{_coalesce(cols, 'createdAtMillis', cast='BIGINT')} AS createdAtMillis, "
                f"{_coalesce(cols, 'classification')} AS classification, "
                f"left({_coalesce(cols, 'summary')}, 300) AS summary")
    if table == "ratings":
        level = _coalesce(cols, "helpfulnessLevel")
        legacy_h = "''"
        if "helpful" in cols or "notHelpful" in cols:
            h = _ident("helpful") if "helpful" in cols else "NULL"
            nh = _ident("notHelpful") if "notHelpful" in cols else "NULL"
            legacy_h = f"CASE WHEN {h} = '1' THEN 'H' WHEN {nh} = '1' THEN 'N' ELSE '' END"
        tag_terms = [f"(CASE WHEN {_ident(c)} = '1' THEN {1 << i} ELSE 0 END)" for i, c in enumerate(TAG_COLUMNS) if c in cols]
        tags = " + ".join(tag_terms) if tag_terms else "0"
        return (f"SELECT {_coalesce(cols, 'noteId')} AS noteId, "
                f"{_coalesce(cols, 'raterParticipantId', 'participantId')} AS raterId, "
                f"{_coalesce(cols, 'createdAtMillis', cast='BIGINT')} AS createdAtMillis, "
                f"CASE upper(coalesce({level}, '')) WHEN 'HELPFUL' THEN 'H' WHEN 'SOMEWHAT_HELPFUL' THEN 'S' "
                f"WHEN 'NOT_HELPFUL' THEN 'N' ELSE {legacy_h} END AS h, "
                f"CAST({tags} AS INTEGER) AS tags")
    if table == "status":
        parts = [f"{_coalesce(cols, 'noteId')} AS noteId"]
        parts += [f"{_coalesce(cols, c)} AS {c}" for c in STATUS_TEXT]
        parts += [f"{_coalesce(cols, c, cast='BIGINT')} AS {c}" for c in STATUS_TS]
        return "SELECT " + ", ".join(parts)
    if table == "enrollment":
        return (f"SELECT {_coalesce(cols, 'participantId', 'raterParticipantId')} AS participantId, "
                f"{_coalesce(cols, 'enrollmentState')} AS enrollmentState, "
                f"{_coalesce(cols, 'createdAtMillis', cast='BIGINT')} AS createdAtMillis, "
                f"{_coalesce(cols, 'timestampOfLastStateChange', cast='BIGINT')} AS timestampOfLastStateChange, "
                f"{_coalesce(cols, 'modelingGroup')} AS modelingGroup, "
                f"{_coalesce(cols, 'modelingPopulation')} AS modelingPopulation")
    raise ValueError(f"unknown table {table}")


def convert_shard(table: str, zip_path: str, out_path: str) -> dict:
    """Zipped TSV shard -> normalized Parquet checkpoint. Writes atomically (tmp + rename)."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    work = tempfile.mkdtemp(prefix="cn-shard-", dir=os.path.dirname(out_path))
    try:
        tsv = _extract_tsv(zip_path, work)
        con = connect()
        try:
            src = _tsv_source(tsv)
            cols = _columns(con, src)
            tmp_out = os.path.join(work, "out.parquet")
            con.execute(f"COPY ({_select_for(table, cols)} FROM {src}) TO '{_q(tmp_out)}' (FORMAT parquet, COMPRESSION zstd)")
            rows = con.execute(f"SELECT count(*) FROM read_parquet('{_q(tmp_out)}')").fetchone()[0]
        finally:
            con.close()
        os.replace(tmp_out, out_path)
        return {"rows": int(rows), "columns": sorted(cols)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _staging_glob(sdir: str, table: str) -> Optional[str]:
    d = os.path.join(sdir, "_staging", table)
    if not os.path.isdir(d) or not any(f.endswith(".parquet") for f in os.listdir(d)):
        return None
    return os.path.join(d, "*.parquet")


def finalize(snapshot_key: str, plan: dict, shard_info: dict, root: Optional[str] = None,
             keep_staging: bool = False) -> dict:
    """Build the query layout from the per-shard checkpoints into a new build directory, then point
    manifest.json at it (atomic replace). The previous build is kept for readers still using it;
    older builds are removed."""
    sdir = snapshot_dir(snapshot_key, root)
    previous = read_manifest(snapshot_key, root)
    build_name = "build-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    bdir = os.path.join(sdir, build_name)
    os.makedirs(bdir, exist_ok=True)
    buckets = config.bucket_count()
    con = connect()
    counts = {}
    try:
        notes_glob = _staging_glob(sdir, "notes")
        ratings_glob = _staging_glob(sdir, "ratings")
        if not notes_glob or not ratings_glob:
            raise RuntimeError("notes and ratings checkpoints are required to finalize the index")
        out = lambda name: os.path.join(bdir, name)  # noqa: E731
        con.execute(f"COPY (SELECT * FROM read_parquet('{_q(notes_glob)}') WHERE noteId IS NOT NULL ORDER BY tweetId) "
                    f"TO '{_q(out('notes.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
        for layout, key in (("ratings_by_note", "noteId"), ("ratings_by_rater", "raterId")):
            target = out(layout)
            con.execute(f"COPY (SELECT *, CAST(hash({key}) % {buckets} AS INTEGER) AS bucket FROM read_parquet('{_q(ratings_glob)}') "
                        f"WHERE noteId IS NOT NULL AND raterId IS NOT NULL ORDER BY bucket, {key}, createdAtMillis) TO '{_q(target)}' "
                        f"(FORMAT parquet, PARTITION_BY (bucket), COMPRESSION zstd)")
        rbn = os.path.join(out("ratings_by_note"), "*", "*.parquet")
        con.execute(f"COPY (SELECT raterId, count(*) AS n_ratings FROM read_parquet('{_q(rbn)}', hive_partitioning=true) "
                    f"GROUP BY raterId) TO '{_q(out('rater_stats.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
        con.execute(f"COPY (SELECT n.tweetId, count(DISTINCT n.noteId) AS n_notes, coalesce(sum(r.n), 0) AS n_ratings, "
                    f"min(n.createdAtMillis) AS first_note_ms FROM read_parquet('{_q(out('notes.parquet'))}') n "
                    f"LEFT JOIN (SELECT noteId, count(*) AS n FROM read_parquet('{_q(rbn)}', hive_partitioning=true) GROUP BY noteId) r "
                    f"USING (noteId) GROUP BY n.tweetId) TO '{_q(out('tweet_stats.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
        status_glob = _staging_glob(sdir, "status")
        if status_glob:
            con.execute(f"COPY (SELECT * FROM read_parquet('{_q(status_glob)}') WHERE noteId IS NOT NULL "
                        f"QUALIFY row_number() OVER (PARTITION BY noteId ORDER BY timestampMillisOfCurrentStatus DESC NULLS LAST) = 1) "
                        f"TO '{_q(out('status.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
        enrollment_glob = _staging_glob(sdir, "enrollment")
        has_creation = False
        if enrollment_glob:
            con.execute(f"COPY (SELECT * FROM read_parquet('{_q(enrollment_glob)}') WHERE participantId IS NOT NULL "
                        f"QUALIFY row_number() OVER (PARTITION BY participantId ORDER BY timestampOfLastStateChange DESC NULLS LAST) = 1) "
                        f"TO '{_q(out('enrollment.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
            has_creation = bool(con.execute(
                f"SELECT count(createdAtMillis) FROM read_parquet('{_q(out('enrollment.parquet'))}')").fetchone()[0])
        for name in ("notes", "status", "enrollment"):
            p = out(f"{name}.parquet")
            counts[name] = con.execute(f"SELECT count(*) FROM read_parquet('{_q(p)}')").fetchone()[0] if os.path.exists(p) else 0
        counts["ratings"] = con.execute(f"SELECT count(*) FROM read_parquet('{_q(rbn)}', hive_partitioning=true)").fetchone()[0]
    except BaseException:
        con.close()
        shutil.rmtree(bdir, ignore_errors=True)
        raise
    con.close()
    if not keep_staging:
        shutil.rmtree(os.path.join(sdir, "_staging"), ignore_errors=True)
    manifest = {
        "index_version": INDEX_VERSION,
        "duckdb_version": duckdb.__version__,
        "snapshot_key": snapshot_key,
        "data_dir": build_name,
        "snapshot_date": plan.get("snapshot_date"),
        "built_at": datetime.now(timezone.utc).isoformat(),
        "buckets": buckets,
        "rows": {k: int(v) for k, v in counts.items()},
        "tables": {t: {k: v for k, v in (info or {}).items() if k != "shard_urls"} for t, info in (plan.get("tables") or {}).items()},
        "shards": shard_info,
        "status_available": counts.get("status", 0) > 0,
        "enrollment_available": counts.get("enrollment", 0) > 0,
        "enrollment_has_creation_time": has_creation,
        "global_clusters": None,
        "incomplete_tables": sorted(t for t, info in (plan.get("tables") or {}).items()
                                    if info and info.get("shard_count") and not info.get("complete")),
    }
    write_manifest(snapshot_key, manifest, root)
    keep = {build_name, (previous or {}).get("data_dir")}
    for name in os.listdir(sdir):
        if name.startswith("build-") and name not in keep:
            shutil.rmtree(os.path.join(sdir, name), ignore_errors=True)
    return manifest


def write_manifest(snapshot_key: str, manifest: dict, root: Optional[str] = None) -> None:
    sdir = snapshot_dir(snapshot_key, root)
    tmp = os.path.join(sdir, MANIFEST + ".tmp")
    with open(tmp, "w") as f:
        json.dump(manifest, f, indent=2, default=str)
    os.replace(tmp, os.path.join(sdir, MANIFEST))


def build_global_clusters(snapshot_key: str, root: Optional[str] = None, now_ms: Optional[int] = None) -> dict:
    """Snapshot-wide co-rating clusters: MinHash signatures per rater over the notes they rated in
    the last CN_GLOBAL_WINDOW_DAYS, LSH banding for candidate pairs, estimated Jaccard >=
    CN_GLOBAL_JACCARD, union-find. Writes global_clusters.parquet and records a summary in the manifest."""
    manifest = read_manifest(snapshot_key, root)
    if manifest is None:
        raise RuntimeError(f"snapshot {snapshot_key} is not finalized")
    sdir = data_dir(snapshot_key, manifest, root)
    rbn = os.path.join(sdir, "ratings_by_note", "*", "*.parquet")
    k = config.global_minhash_k()
    rows_per_band = max(1, config.global_band_rows())
    bands = max(1, k // rows_per_band)
    k = bands * rows_per_band
    threshold = config.global_jaccard()
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    cutoff = now_ms - config.global_window_days() * 86_400_000
    con = connect()
    try:
        con.execute(f"CREATE TEMP TABLE rr AS SELECT raterId, hash(noteId) AS nh FROM read_parquet('{_q(rbn)}', hive_partitioning=true) "
                    f"WHERE createdAtMillis >= {cutoff}")
        con.execute(f"CREATE TEMP TABLE elig AS SELECT raterId FROM rr GROUP BY raterId "
                    f"HAVING count(*) BETWEEN {config.global_min_ratings()} AND {config.global_max_ratings()}")
        con.execute(f"CREATE TEMP TABLE sig AS SELECT rr.raterId, s.i AS k, min(hash(rr.nh + s.i)) AS h "
                    f"FROM rr SEMI JOIN elig USING (raterId) CROSS JOIN range({k}) s(i) GROUP BY rr.raterId, s.i")
        con.execute(f"CREATE TEMP TABLE bands AS SELECT raterId, k // {rows_per_band} AS band, "
                    f"hash(list(h ORDER BY k)) AS bh FROM sig GROUP BY raterId, band")
        con.execute(f"CREATE TEMP TABLE buckets AS SELECT band, bh, list(raterId ORDER BY raterId) AS members, count(*) AS n "
                    f"FROM bands GROUP BY band, bh HAVING count(*) BETWEEN 2 AND {config.global_max_bucket()}")
        con.execute("CREATE TEMP TABLE cand AS SELECT DISTINCT a.m AS a, b.m AS b FROM "
                    "(SELECT band, bh, unnest(members) AS m FROM buckets) a JOIN "
                    "(SELECT band, bh, unnest(members) AS m FROM buckets) b USING (band, bh) WHERE a.m < b.m")
        edges = con.execute(f"SELECT c.a, c.b, avg(CASE WHEN sa.h = sb.h THEN 1.0 ELSE 0.0 END) AS est FROM cand c "
                            f"JOIN sig sa ON sa.raterId = c.a JOIN sig sb ON sb.raterId = c.b AND sb.k = sa.k "
                            f"GROUP BY c.a, c.b HAVING est >= {threshold}").fetchall()
        eligible = con.execute("SELECT count(*) FROM elig").fetchone()[0]
        uf = UnionFind()
        weights = defaultdict(list)
        for a, b, est in edges:
            uf.union(a, b)
        for a, b, est in edges:
            weights[uf.find(a)].append(float(est))
        groups = [sorted(g) for g in uf.groups().values() if len(g) >= config.global_min_cluster()]
        out_rows = []
        for g in groups:
            cid = "G-" + hashlib.sha1("|".join(g).encode()).hexdigest()[:10]
            ws = weights.get(uf.find(g[0])) or []
            mean = round(sum(ws) / len(ws), 4) if ws else None
            out_rows += [(m, cid, len(g), mean) for m in g]
        con.execute("CREATE TEMP TABLE gc (raterId VARCHAR, cluster_id VARCHAR, cluster_size INTEGER, mean_estimated_jaccard DOUBLE)")
        if out_rows:
            con.executemany("INSERT INTO gc VALUES (?, ?, ?, ?)", out_rows)
        con.execute(f"COPY gc TO '{_q(os.path.join(sdir, 'global_clusters.parquet'))}' (FORMAT parquet, COMPRESSION zstd)")
    finally:
        con.close()
    summary = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "window_days": config.global_window_days(),
        "minhash_k": k,
        "band_rows": rows_per_band,
        "jaccard_threshold": threshold,
        "eligible_raters": int(eligible),
        "edges": len(edges),
        "clusters": len(groups),
        "clustered_raters": sum(len(g) for g in groups),
        "largest_cluster": max((len(g) for g in groups), default=0),
    }
    manifest = read_manifest(snapshot_key, root)
    if manifest is not None:
        manifest["global_clusters"] = summary
        write_manifest(snapshot_key, manifest, root)
    return summary


class IndexReader:
    """Read-only queries against one ready snapshot."""

    def __init__(self, snapshot_key: str, root: Optional[str] = None):
        self.key = snapshot_key
        self.manifest = read_manifest(snapshot_key, root) or {}
        self.dir = data_dir(snapshot_key, self.manifest, root)
        self.buckets = int(self.manifest.get("buckets") or config.bucket_count())
        self.con = connect()

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _path(self, name: str) -> str:
        return os.path.join(self.dir, name)

    def _has(self, name: str) -> bool:
        return os.path.exists(self._path(name))

    def _ids_table(self, name: str, ids) -> None:
        self.con.execute(f"CREATE OR REPLACE TEMP TABLE {name} AS SELECT DISTINCT unnest(?::VARCHAR[]) AS id", [sorted(set(ids))])

    def _bucket_files(self, layout: str, ids_table: str) -> list[str]:
        buckets = [r[0] for r in self.con.execute(
            f"SELECT DISTINCT CAST(hash(id) % {self.buckets} AS INTEGER) FROM {ids_table}").fetchall()]
        files = []
        for b in sorted(buckets):
            d = os.path.join(self.dir, layout, f"bucket={b}")
            if os.path.isdir(d):
                files += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(".parquet")]
        return files

    @staticmethod
    def _files_sql(files: list[str]) -> str:
        return "[" + ", ".join(f"'{_q(f)}'" for f in files) + "]"

    def notes_for_tweets(self, tweet_ids) -> list[dict]:
        if not tweet_ids:
            return []
        self._ids_table("q_tweets", tweet_ids)
        rows = self.con.execute(
            f"SELECT noteId, tweetId, authorId, createdAtMillis, classification, summary FROM read_parquet('{_q(self._path('notes.parquet'))}') "
            f"WHERE tweetId IN (SELECT id FROM q_tweets) ORDER BY noteId").fetchall()
        return [{"noteId": r[0], "tweetId": r[1], "author_participant_id": r[2], "createdAtMillis": int(r[3] or 0),
                 "classification": r[4], "summary_excerpt": r[5] or ""} for r in rows]

    def ratings_for_notes(self, note_ids) -> dict:
        out: dict = defaultdict(list)
        if not note_ids:
            return {}
        self._ids_table("q_notes", note_ids)
        files = self._bucket_files("ratings_by_note", "q_notes")
        if not files:
            return {}
        rows = self.con.execute(
            f"SELECT noteId, raterId, createdAtMillis, h, tags FROM read_parquet({self._files_sql(files)}) "
            f"WHERE noteId IN (SELECT id FROM q_notes) ORDER BY noteId, createdAtMillis, raterId").fetchall()
        full = {"H": "HELPFUL", "S": "SOMEWHAT_HELPFUL", "N": "NOT_HELPFUL"}
        for nid, rid, ts, h, tags in rows:
            out[nid].append({"noteId": nid, "participantId": rid, "createdAtMillis": int(ts or 0),
                             "helpfulness": full.get(h or "", ""), "tags": int(tags or 0)})
        return dict(out)

    def status_for_notes(self, note_ids) -> dict:
        if not note_ids or not self._has("status.parquet"):
            return {}
        self._ids_table("q_status", note_ids)
        cur = self.con.execute(f"SELECT * FROM read_parquet('{_q(self._path('status.parquet'))}') WHERE noteId IN (SELECT id FROM q_status)")
        cols = [c[0] for c in cur.description]
        return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}

    def enrollment_for(self, participant_ids) -> dict:
        if not participant_ids or not self._has("enrollment.parquet"):
            return {}
        self._ids_table("q_enroll", participant_ids)
        cur = self.con.execute(f"SELECT * FROM read_parquet('{_q(self._path('enrollment.parquet'))}') WHERE participantId IN (SELECT id FROM q_enroll)")
        cols = [c[0] for c in cur.description]
        return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}

    def rater_totals(self, participant_ids) -> Optional[dict]:
        if not self._has("rater_stats.parquet"):
            return None
        if not participant_ids:
            return {}
        self._ids_table("q_raters", participant_ids)
        rows = self.con.execute(f"SELECT raterId, n_ratings FROM read_parquet('{_q(self._path('rater_stats.parquet'))}') "
                                f"WHERE raterId IN (SELECT id FROM q_raters)").fetchall()
        return {r[0]: int(r[1]) for r in rows}

    def rater_activity(self, participant_ids) -> dict:
        """{participantId: {"first_ms", "last_ms", "n", "active_days"}} over each rater's whole rating
        history, read from the rater-bucketed layout in one pass."""
        if not participant_ids:
            return {}
        self._ids_table("q_activity", participant_ids)
        files = self._bucket_files("ratings_by_rater", "q_activity")
        if not files:
            return {}
        rows = self.con.execute(
            f"SELECT raterId, min(createdAtMillis), max(createdAtMillis), count(*), count(DISTINCT createdAtMillis // 86400000) "
            f"FROM read_parquet({self._files_sql(files)}) WHERE raterId IN (SELECT id FROM q_activity) GROUP BY raterId").fetchall()
        return {r[0]: {"first_ms": int(r[1] or 0), "last_ms": int(r[2] or 0), "n": int(r[3]), "active_days": int(r[4])}
                for r in rows}

    def rater_histories(self, participant_ids, exclude_note_ids, per_rater: int, seed: int = 12345) -> dict:
        if not participant_ids or per_rater <= 0:
            return {}
        self._ids_table("q_hist", participant_ids)
        self._ids_table("q_excl", exclude_note_ids or [])
        files = self._bucket_files("ratings_by_rater", "q_hist")
        if not files:
            return {}
        rows = self.con.execute(
            f"SELECT raterId, noteId, h FROM read_parquet({self._files_sql(files)}) "
            f"WHERE raterId IN (SELECT id FROM q_hist) AND noteId NOT IN (SELECT id FROM q_excl) "
            f"QUALIFY row_number() OVER (PARTITION BY raterId ORDER BY hash(noteId, {int(seed)})) <= {int(per_rater)} "
            f"ORDER BY raterId, noteId").fetchall()
        out: dict = defaultdict(list)
        for rid, nid, h in rows:
            out[rid].append((nid, h or ""))
        return dict(out)

    def global_membership(self, participant_ids) -> Optional[dict]:
        if not self._has("global_clusters.parquet"):
            return None
        if not participant_ids:
            return {}
        self._ids_table("q_global", participant_ids)
        rows = self.con.execute(f"SELECT raterId, cluster_id, cluster_size, mean_estimated_jaccard FROM "
                                f"read_parquet('{_q(self._path('global_clusters.parquet'))}') WHERE raterId IN (SELECT id FROM q_global)").fetchall()
        return {r[0]: {"cluster_id": r[1], "cluster_size": int(r[2]), "mean_estimated_jaccard": r[3]} for r in rows}

    def control_tweet_sets(self, target_tweet_ids, n_sets: int, seed: int = 12345, exclude=()) -> list[list[str]]:
        """n_sets lists of noted tweets, each matched to the target's noted tweets on note count
        (1 / 2 / 3+), rating volume (log2 bucket) and calendar quarter of the first note."""
        if not target_tweet_ids or n_sets <= 0 or not self._has("tweet_stats.parquet"):
            return []
        self._ids_table("q_tgt", target_tweet_ids)
        self._ids_table("q_excl_t", set(exclude) | set(target_tweet_ids))
        ts = f"read_parquet('{_q(self._path('tweet_stats.parquet'))}')"
        stratum = ("concat(least(n_notes, 3), '|', CAST(floor(log2(n_ratings + 1)) AS INTEGER), '|', "
                   "CAST(year(epoch_ms(first_note_ms)) * 4 + (month(epoch_ms(first_note_ms)) - 1) // 3 AS INTEGER))")
        self.con.execute(f"CREATE OR REPLACE TEMP TABLE tgt_strata AS SELECT {stratum} AS stratum, count(*) AS need "
                         f"FROM {ts} WHERE tweetId IN (SELECT id FROM q_tgt) GROUP BY 1")
        rows = self.con.execute(
            f"SELECT c.tweetId, c.rn FROM (SELECT tweetId, {stratum} AS stratum, "
            f"row_number() OVER (PARTITION BY {stratum} ORDER BY hash(tweetId, {int(seed)})) AS rn "
            f"FROM {ts} WHERE tweetId NOT IN (SELECT id FROM q_excl_t)) c JOIN tgt_strata s USING (stratum) "
            f"WHERE c.rn <= s.need * {int(n_sets)} ORDER BY c.stratum, c.rn").fetchall()
        sets: list = [[] for _ in range(n_sets)]
        for tid, rn in rows:
            sets[(int(rn) - 1) % n_sets].append(tid)
        return [s for s in sets if s]
