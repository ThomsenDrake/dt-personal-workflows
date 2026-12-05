"""The Parquet index: shard conversion, finalize, queries, global clusters and control sampling."""
import io
import os
import zipfile

import pytest

from worker.cn import index as idx

from fakes import world_files


@pytest.fixture
def built(tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path / "index"))
    monkeypatch.setenv("CN_BUCKETS", "4")
    monkeypatch.setenv("CN_GLOBAL_MIN_RATINGS", "3")
    monkeypatch.setenv("CN_GLOBAL_WINDOW_DAYS", "100000")
    files, posts, truth, bundle = world_files(seed=2, campaign=True, ratings_shards=3)
    key = "2026-01-02"
    info = {}
    for name, blob in sorted(files.items()):
        table = {"notes": "notes", "noteRatings": "ratings", "noteStatusHistory": "status", "userEnrollment": "enrollment"}[name.split("/")[0]]
        shard = int(name[-5:])
        zpath = tmp_path / (name.replace("/", "_") + ".zip")
        zpath.write_bytes(blob)
        res = idx.convert_shard(table, str(zpath), idx.staging_path(key, table, shard))
        info.setdefault(table, 0)
        info[table] += res["rows"]
    manifest = idx.finalize(key, {"snapshot_date": "2026/01/02", "tables": {}}, info)
    return key, manifest, posts, truth, bundle


def test_finalize_writes_manifest_last_and_counts_rows(built):
    key, manifest, _, _, bundle = built
    assert idx.read_manifest(key)["rows"] == manifest["rows"]
    rbn = dict(bundle.ratings_by_note)
    for cs in bundle.controls["target0"]:
        rbn.update(cs.ratings_by_note)
    n_ratings = sum(len(v) for v in rbn.values())
    assert manifest["rows"]["ratings"] == n_ratings
    assert manifest["status_available"] and manifest["enrollment_available"]
    assert manifest["enrollment_has_creation_time"] is False
    assert not os.path.exists(os.path.join(idx.snapshot_dir(key), "_staging"))
    assert os.path.isdir(idx.data_dir(key, manifest))


def test_rebuild_swaps_build_directories_without_touching_the_live_one(built, tmp_path):
    key, manifest, _, _, bundle = built
    old = idx.data_dir(key, manifest)
    tweet = bundle.notes[0]["tweetId"]
    reader = idx.IndexReader(key)
    files, _, _, _ = world_files(seed=2, campaign=True, ratings_shards=1)
    for name, blob in sorted(files.items()):
        table = {"notes": "notes", "noteRatings": "ratings", "noteStatusHistory": "status", "userEnrollment": "enrollment"}[name.split("/")[0]]
        zpath = tmp_path / ("re_" + name.replace("/", "_") + ".zip")
        zpath.write_bytes(blob)
        idx.convert_shard(table, str(zpath), idx.staging_path(key, table, int(name[-5:])))
    rebuilt = idx.finalize(key, {"snapshot_date": "2026/01/02", "tables": {}}, {})
    assert rebuilt["data_dir"] != manifest["data_dir"]
    assert os.path.isdir(old), "the previous build stays for readers that opened it"
    assert [n["tweetId"] for n in reader.notes_for_tweets([tweet])] == [tweet]
    reader.close()
    assert idx.read_manifest(key)["data_dir"] == rebuilt["data_dir"]
    assert idx.ready_snapshots()[0]["snapshot_key"] == key


def test_queries_round_trip_ratings_tags_and_status(built):
    key, _, posts, _, bundle = built
    with idx.IndexReader(key) as r:
        notes = r.notes_for_tweets(posts["target0"])
        assert {n["noteId"] for n in notes} == {n["noteId"] for n in bundle.notes}
        rbn = r.ratings_for_notes([n["noteId"] for n in notes])
        for nid, rows in bundle.ratings_by_note.items():
            got = sorted((x["participantId"], x["createdAtMillis"], x["helpfulness"], x["tags"]) for x in rbn[nid])
            want = sorted((x["participantId"], x["createdAtMillis"], x["helpfulness"], x["tags"]) for x in rows)
            assert got == want
        status = r.status_for_notes([n["noteId"] for n in notes])
        some = next(iter(bundle.status_by_note))
        assert status[some]["currentStatus"] == bundle.status_by_note[some]["currentStatus"]


def test_rater_histories_exclude_target_notes_and_cap(built):
    key, _, posts, _, _ = built
    with idx.IndexReader(key) as r:
        notes = r.notes_for_tweets(posts["target0"])
        note_ids = [n["noteId"] for n in notes]
        rbn = r.ratings_for_notes(note_ids)
        raters = sorted({x["participantId"] for rows in rbn.values() for x in rows})[:20]
        hist = r.rater_histories(raters, note_ids, per_rater=3)
        assert hist and all(len(v) <= 3 for v in hist.values())
        assert not any(n in set(note_ids) for rows in hist.values() for n, _ in rows)
        assert r.rater_histories(raters, note_ids, per_rater=3) == hist


def test_global_clusters_isolate_the_planted_accounts(built):
    key, _, posts, truth, _ = built
    summary = idx.build_global_clusters(key)
    assert summary["clusters"] >= 1
    assert idx.read_manifest(key)["global_clusters"]["clusters"] == summary["clusters"]
    with idx.IndexReader(key) as r:
        members = r.global_membership(truth["campaign_ids"])
    assert len(members) >= 0.8 * len(truth["campaign_ids"])
    cluster_ids = {m["cluster_id"] for m in members.values()}
    assert len(cluster_ids) == 1


def test_control_sets_are_matched_disjoint_and_deterministic(built):
    key, _, posts, _, _ = built
    with idx.IndexReader(key) as r:
        sets = r.control_tweet_sets(posts["target0"], n_sets=5)
        again = r.control_tweet_sets(posts["target0"], n_sets=5)
    assert sets == again
    assert len(sets) == 5
    flat = [t for s in sets for t in s]
    assert len(flat) == len(set(flat))
    assert not set(flat) & set(posts["target0"])


def test_convert_shard_handles_quotes_tabs_and_legacy_rating_columns(tmp_path, monkeypatch):
    monkeypatch.setenv("CN_INDEX_DIR", str(tmp_path / "i"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ratings-00000.tsv", "noteId\tparticipantId\tcreatedAtMillis\thelpful\tnotHelpful\n1\tA\t5\t1\t0\n2\tB\t6\t0\t1\n")
    zp = tmp_path / "r.zip"
    zp.write_bytes(buf.getvalue())
    out = str(tmp_path / "r.parquet")
    assert idx.convert_shard("ratings", str(zp), out)["rows"] == 2
    con = idx.connect()
    rows = con.execute(f"SELECT noteId, raterId, h, tags FROM read_parquet('{out}') ORDER BY noteId").fetchall()
    assert rows == [("1", "A", "H", 0), ("2", "B", "N", 0)]
