"""Claim check: one-sided groups, recurrence, authenticity, comparisons and verdicts, on planted data."""
import hashlib
import json
import random

import pytest

from worker.cn import authenticity, blocs, claimcheck, comparison
from worker.cn import detectors as d
from worker.cn.models import ClaimCheckInput, ClaimStatement

MIS = blocs.MISLEADING
NOT_MIS = "NOT_MISLEADING"
DAY = 86_400_000
HOUR = 3_600_000
T0 = 1_750_000_000_000
NOW = T0 + 200 * DAY


def pid(prefix, i):
    return hashlib.sha256(f"{prefix}:{i}".encode()).hexdigest().upper()


def against_level(cls):
    return "HELPFUL" if cls == MIS else "NOT_HELPFUL"


def for_level(cls):
    return "NOT_HELPFUL" if cls == MIS else "HELPFUL"


class World:
    """Accounts with noted posts, and raters added group by group."""

    def __init__(self, seed=1):
        self.rng = random.Random(seed)
        self.data = {}
        self.tweets = {}
        self.counter = 0

    def account(self, handle, notes=12):
        self.data[handle] = {"notes": {}, "ratings": {}}
        self.tweets[handle] = []
        for _ in range(notes):
            self.counter += 1
            nid, tid = str(10 ** 15 + self.counter), str(10 ** 17 + self.counter)
            cls = MIS if self.rng.random() < 0.8 else NOT_MIS
            self.data[handle]["notes"][nid] = {"noteId": nid, "tweetId": tid, "classification": cls,
                                               "createdAtMillis": T0 + self.counter * HOUR}
            self.data[handle]["ratings"][nid] = []
            self.tweets[handle].append(tid)

    def rate(self, raters, handles, level_fn, coverage=1.0, delay_hours=6.0):
        for h in handles:
            for nid, note in self.data[h]["notes"].items():
                for r in raters:
                    if self.rng.random() < coverage:
                        ts = note["createdAtMillis"] + int(self.rng.expovariate(1 / delay_hours) * HOUR)
                        self.data[h]["ratings"][nid].append({"noteId": nid, "participantId": r, "createdAtMillis": ts,
                                                             "helpfulness": level_fn(note["classification"])})

    def rate_random(self, raters, handles, per_note=15):
        for h in handles:
            for nid, note in self.data[h]["notes"].items():
                for r in self.rng.sample(raters, per_note):
                    level = "HELPFUL" if self.rng.random() < 0.55 else "NOT_HELPFUL"
                    ts = note["createdAtMillis"] + int(self.rng.expovariate(1 / 6.0) * HOUR)
                    self.data[h]["ratings"][nid].append({"noteId": nid, "participantId": r, "createdAtMillis": ts,
                                                         "helpfulness": level})


CORE = ["a1", "a2", "a3", "a4"]


def standard_world(anti=40, pro=15, anti_coverage=1.0):
    w = World()
    for h in CORE + ["t1"]:
        w.account(h)
    anti_ids = [pid("anti", i) for i in range(anti)]
    pro_ids = [pid("pro", i) for i in range(pro)]
    general = [pid("gen", i) for i in range(300)]
    w.rate(anti_ids, CORE + ["t1"], against_level, anti_coverage)
    w.rate(pro_ids, CORE + ["t1"], for_level, 0.6)
    w.rate_random(general, CORE + ["t1"])
    return w, set(anti_ids), set(pro_ids), general


def test_build_groups_finds_the_planted_one_sided_groups():
    w, anti, pro, _ = standard_world()
    g = blocs.build_groups(w.data, CORE)
    assert anti <= g["anti"] and len(g["anti"] - anti) <= 2
    assert pro <= g["pro"] and len(g["pro"] - pro) <= 2
    s = blocs.group_summary(w.data, CORE, g)
    assert s["anti"]["size"] == len(g["anti"])
    assert s["anti"]["agreement_with_group_majority_pct"] > 95
    assert s["anti"]["present_on"]["a1"] >= len(anti)


def test_group_thresholds_include_raters_exactly_on_the_boundary():
    w = World()
    for h in ("b1", "b2"):
        w.account(h, notes=5)
    edge = pid("edge", 0)
    rows = [(h, nid, n["classification"]) for h in ("b1", "b2") for nid, n in w.data[h]["notes"].items()]
    for i, (h, nid, cls) in enumerate(rows):
        w.data[h]["ratings"][nid].append({"noteId": nid, "participantId": edge, "createdAtMillis": T0,
                                          "helpfulness": against_level(cls) if i == 0 else for_level(cls)})
    g = blocs.build_groups(w.data, ["b1", "b2"])
    assert edge in g["pro"], "10% against with threshold 0.9 is in the for-poster group"


def test_recurrence_tells_a_fixed_group_from_a_rotating_one():
    fixed, anti, _, _ = standard_world(anti_coverage=1.0)
    r = blocs.recurrence(fixed.data["a1"], anti)
    assert r["members_on_half_plus_posts"] == r["members_present"] == len(anti)
    assert r["mean_pairwise_note_overlap"] == 1.0

    rotating, anti2, _, _ = standard_world(anti=400, anti_coverage=0.03)
    r2 = blocs.recurrence(rotating.data["a1"], anti2)
    assert r2["members_present"] > 100
    assert r2["members_on_half_plus_posts"] == 0
    assert r2["mean_pairwise_note_overlap"] < 0.1
    assert r2["against_poster_pct"] == 100.0


def test_per_account_rebuilds_groups_without_the_measured_account():
    w, anti, _, _ = standard_world()
    g = blocs.build_groups(w.data, CORE)
    out = blocs.per_account(w.data, CORE, ["t1"], g)
    assert set(out) == set(CORE + ["t1"])
    assert "anti_leave_one_out" in out["a1"] and "anti_leave_one_out" not in out["t1"]
    assert out["t1"]["role"] == "test"
    assert out["a1"]["anti_leave_one_out"]["members_present"] == len(anti)


def activity_for(raters, first_fn, n_fn, days_fn=lambda r: 300):
    return {r: {"first_ms": first_fn(r), "last_ms": NOW, "n": n_fn(r), "active_days": days_fn(r)} for r in raters}


def test_start_dates_flag_a_batch_that_started_on_one_day():
    rng = random.Random(3)
    pool = [pid("pool", i) for i in range(2000)]
    batch = set(pool[:60])
    spread = set(pool[60:120])
    start = {r: T0 - rng.randrange(0, 900) * DAY for r in pool}
    for r in batch:
        start[r] = T0 - 400 * DAY + 3 * HOUR
    activity = activity_for(pool, lambda r: start[r], lambda r: 500)
    flagged = authenticity.start_dates(batch, activity, set(pool), NOW, draws=100)
    clean = authenticity.start_dates(spread, activity, set(pool), NOW, draws=100)
    assert flagged["batch_above_chance"] is True
    assert flagged["most_members_starting_same_day"] == 60
    assert clean["batch_above_chance"] is False


def test_inauthentic_signals_fire_for_new_narrow_fast_accounts_and_not_for_veterans():
    w, anti, pro, general = standard_world()
    g = blocs.build_groups(w.data, CORE)
    everyone = g["all"]
    rng = random.Random(5)
    vet = activity_for(everyone, lambda r: T0 - rng.randrange(400, 1200) * DAY, lambda r: rng.randrange(500, 3000))
    enroll = {r: {"enrollmentState": "earnedIn", "modelingPopulation": "CORE"} for r in everyone}
    res = authenticity.assess(w.data, CORE, CORE + ["t1"], g, vet, enroll, NOW, draws=50)
    assert authenticity.inauthentic_signals(res) == []

    fake = dict(vet)
    for r in g["anti"]:
        fake[r] = {"first_ms": NOW - 20 * DAY, "last_ms": NOW, "n": 60, "active_days": 10}
    res2 = authenticity.assess(w.data, CORE, CORE + ["t1"], g, fake, enroll, NOW, draws=50)
    signals = authenticity.inauthentic_signals(res2)
    assert any("last 12 months" in s for s in signals)
    assert any("mostly the audited accounts" in s for s in signals)
    assert any("same day" in s for s in signals)


def test_speed_compares_with_other_raters_on_the_same_note():
    w = World()
    for h in CORE:
        w.account(h)
    fast = [pid("fast", i) for i in range(20)]
    slow = [pid("slow", i) for i in range(60)]
    w.rate(fast, CORE, against_level, delay_hours=0.2)
    w.rate(slow, CORE, lambda c: "HELPFUL" if random.random() < 0.5 else "NOT_HELPFUL", 0.5, delay_hours=10)
    group_of = {**{r: "anti" for r in fast}, **{r: "other_raters" for r in slow}}
    out = authenticity.speed(w.data, CORE, group_of, "other_raters", ["anti"])
    assert out["anti"]["faster_than_baseline_pct_of_notes"] == 100.0
    assert out["anti"]["median_hours"] < out["other_raters"]["median_hours"]


def test_comparison_marks_the_target_imbalance_unusual_only_when_it_exceeds_every_set():
    w, _, _, general = standard_world(anti=40, pro=10)
    for h in ("c1", "c2"):
        w.account(h)
    w.rate([pid("cpro", i) for i in range(30)], ["c1", "c2"], for_level, 0.8)
    w.rate([pid("canti", i) for i in range(10)], ["c1", "c2"], against_level, 0.8)
    w.rate_random(general, ["c1", "c2"])
    res = comparison.compare(w.data, CORE, {"peers": ["c1", "c2", "missing_handle"]})
    v = comparison.target_is_unusual(res)
    assert v["tested"] and v["unusual"]
    assert res["missing"] == {"peers": ["missing_handle"]}
    assert res["sets"]["target"]["anti"] > res["sets"]["peers"]["anti"]

    w.rate([pid("canti2", i) for i in range(200)], ["c1", "c2"], against_level, 0.8)
    v2 = comparison.target_is_unusual(comparison.compare(w.data, CORE, {"peers": ["c1", "c2"]}))
    assert v2["tested"] and not v2["unusual"]


class FakeReader:
    def __init__(self, world, activity, enrollment, status=None):
        self.world = world
        self.activity = activity
        self.enrollment = enrollment
        self.status = status or {}

    def notes_for_tweets(self, tweet_ids):
        ids = set(tweet_ids)
        return [n for hd in self.world.data.values() for n in hd["notes"].values() if n["tweetId"] in ids]

    def ratings_for_notes(self, note_ids):
        out = {}
        for hd in self.world.data.values():
            for nid in note_ids:
                if nid in hd["ratings"] and hd["ratings"][nid]:
                    out[nid] = hd["ratings"][nid]
        return out

    def rater_activity(self, ids):
        return {r: self.activity[r] for r in ids if r in self.activity}

    def enrollment_for(self, ids):
        return {r: self.enrollment[r] for r in ids if r in self.enrollment}

    def status_for_notes(self, ids):
        return {n: self.status[n] for n in ids if n in self.status}

    def control_tweet_sets(self, tweets, n, exclude=()):
        return []


def run_claim(claim=None, comparison_sets=None):
    w, anti, pro, general = standard_world(anti=600, anti_coverage=0.15)
    for h in ("c1", "c2"):
        w.account(h)
    w.rate([pid("cpro", i) for i in range(30)], ["c1", "c2"], for_level, 0.8)
    w.rate_random(general, ["c1", "c2"])
    raters = {x["participantId"] for hd in w.data.values() for rows in hd["ratings"].values() for x in rows}
    rng = random.Random(9)
    activity = activity_for(raters, lambda r: T0 - rng.randrange(400, 1200) * DAY, lambda r: rng.randrange(500, 3000))
    enroll = {r: {"enrollmentState": "earnedIn", "modelingPopulation": "CORE"} for r in raters}
    targets = [{"handle": h, "tweet_ids": t} for h, t in w.tweets.items()]
    p = ClaimCheckInput(group_handles=["@" + h for h in CORE], test_handles=["t1"],
                        comparison_sets=comparison_sets if comparison_sets is not None else {"peers": ["c1", "c2"]},
                        claim=claim or ClaimStatement(), batch_null_draws=50, control_sets=0)
    findings, seen = claimcheck.run(FakeReader(w, activity, enroll), targets, p, now_ms=NOW)
    return findings, seen, p, anti


def test_claim_check_verdicts_follow_the_numbers():
    claim = ClaimStatement(group_size=525, agreement_pct=98, helpful_ratio=53, unconnected_helpful_pct=50,
                           present_on={"@a1": 520, "a2": 5})
    findings, seen, p, anti = run_claim(claim)
    rows = {r["check_id"]: r for r in claimcheck.verdicts(findings, claim)}
    assert rows["C1"]["verdict"] == "consistent"
    assert rows["C2"]["verdict"] == "consistent"
    assert rows["C3"]["verdict"] == "consistent"
    assert rows["C4"]["verdict"] == "consistent"
    assert rows["C5:a1"]["verdict"] == "consistent"
    assert rows["C5:a2"]["verdict"] == "not consistent"
    assert rows["C6"]["verdict"] == "not consistent"
    assert rows["C7"]["verdict"] == "not consistent"
    assert rows["C8"]["verdict"] == "consistent"
    assert findings["inauthentic_signals"] == []


def test_unstated_claim_numbers_are_not_tested():
    findings, _, _, _ = run_claim(comparison_sets={})
    rows = {r["check_id"]: r for r in claimcheck.verdicts(findings, ClaimStatement())}
    for cid in ("C1", "C2", "C3", "C4", "C8"):
        assert rows[cid]["verdict"] == "not tested"
    assert not any(k.startswith("C5") for k in rows)


def test_claim_check_output_and_report_hold_no_participant_ids():
    findings, seen, p, _ = run_claim(ClaimStatement(group_size=500))
    rows = claimcheck.verdicts(findings, p.claim)
    claimcheck.assert_no_participant_ids({"findings": findings, "verdicts": rows}, seen)
    md = claimcheck.render_markdown(findings, rows, {"text": "ok", "source": "test"}, p, {"snapshot_key": "2026-12-06"})
    claimcheck.assert_no_participant_ids(md, seen)
    assert "| Size of the one-sided group" in md and "@t1" in md
    one = next(iter(seen))
    with pytest.raises(RuntimeError):
        claimcheck.assert_no_participant_ids({"x": f"member {one[:16]}"}, seen)
    with pytest.raises(RuntimeError):
        claimcheck.assert_no_participant_ids("leaked " + one, set())


def test_model_summary_must_copy_every_verdict():
    rows = [{"check_id": "C1", "verdict": "consistent"}, {"check_id": "C6", "verdict": "not consistent"}]
    ok, problems = claimcheck.validate_summary(
        {"verdicts": [{"check_id": "C1", "verdict": "consistent"}, {"check_id": "C6", "verdict": "not consistent"}],
         "summary": "The group exists but rotates."}, rows)
    assert ok and not problems
    ok, problems = claimcheck.validate_summary(
        {"verdicts": [{"check_id": "C1", "verdict": "consistent"}, {"check_id": "C6", "verdict": "consistent"}],
         "summary": "A fixed bloc."}, rows)
    assert not ok and "C6" in problems[0]
    ok, problems = claimcheck.validate_summary(
        {"verdicts": [{"check_id": "C1", "verdict": "consistent"}, {"check_id": "C6", "verdict": "not consistent"}],
         "summary": "member 0A1B2C3D4E5F6A7B"}, rows)
    assert not ok


def test_input_lists_every_handle_once_for_resolution():
    p = ClaimCheckInput(group_handles=["@a", "b"], test_handles=["b", "c"], comparison_sets={"x": ["@d", "a"]})
    assert p.all_handles() == ["a", "b", "c", "d"]
    assert p.resolver_input().target_handles == ["a", "b", "c", "d"]
    assert json.loads(p.model_dump_json())["claim"]["present_on"] == {}


def test_first_rating_cohorts_flag_only_improbable_days():
    rows = []
    base = 1_700_000_000_000
    for i in range(300):
        rows.append({"participantId": pid("u", i), "createdAtMillis": base + (i % 30) * DAY})
    for i in range(40):
        rows.append({"participantId": pid("spike", i), "createdAtMillis": base + 12 * DAY + i * 60_000})
    out = d.find_enrollment_cohorts(rows, min_cohort_size=10, day_basis="first_rating", max_p_value=0.001)
    assert out["summary"]["cohorts_flagged"] == 1
    assert out["rows"][0]["cohort_size"] == 50
    assert out["params"]["day_basis"] == "first_rating"
    assert out["rows"][0]["p_value"] < 0.001
    plain = d.find_enrollment_cohorts(rows, min_cohort_size=10)
    assert plain["summary"]["cohorts_flagged"] == 30
