"""Fake Community Notes snapshot server, x.md API and webhook for end-to-end tests."""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime, timezone

import httpx

from worker.cn import index as idx
from worker.cn.evaluation import CampaignSpec, WorldSpec, synth_world

CN_BASE = "https://cn.test/data"
XMD_BASE = "https://xmd.test"
HOOK_URL = "https://hooks.test/alert"


def _zip(name: str, header: list, rows: list) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name + ".tsv", buf.getvalue())
    return out.getvalue()


def world_files(seed: int = 1, campaign: bool = True, ratings_shards: int = 2, targets: int = 1):
    bundle, truth = synth_world(seed, WorldSpec(targets=targets), CampaignSpec() if campaign else None)
    controls = bundle.controls[bundle.targets[0]["handle"]]
    notes = list({n["noteId"]: n for n in list(bundle.notes) + [n for cs in controls for n in cs.notes]}.values())
    rbn = dict(bundle.ratings_by_note)
    status = dict(bundle.status_by_note)
    for cs in controls:
        rbn.update(cs.ratings_by_note)
        status.update(cs.status_by_note)
    files = {
        "notes/notes-00000": _zip("notes-00000", ["noteId", "noteAuthorParticipantId", "createdAtMillis", "tweetId", "classification", "summary"],
                                  [[n["noteId"], n["author_participant_id"], n["createdAtMillis"], n["tweetId"], n["classification"], n["summary_excerpt"]] for n in notes]),
        "noteStatusHistory/noteStatusHistory-00000": _zip(
            "noteStatusHistory-00000",
            ["noteId", "noteAuthorParticipantId", "createdAtMillis", "timestampMillisOfFirstNonNMRStatus", "firstNonNMRStatus",
             "timestampMillisOfCurrentStatus", "currentStatus", "timestampMillisOfLatestNonNMRStatus", "mostRecentNonNMRStatus"],
            [[k, "x", 0, v["timestampMillisOfFirstNonNMRStatus"], v["firstNonNMRStatus"], v["timestampMillisOfCurrentStatus"],
              v["currentStatus"], 0, v["mostRecentNonNMRStatus"]] for k, v in sorted(status.items())]),
        "userEnrollment/userEnrollment-00000": _zip(
            "userEnrollment-00000", ["participantId", "enrollmentState", "successfulRatingNeededToEarnIn", "timestampOfLastStateChange", "modelingGroup"],
            [[k, "earnedIn", 5, 1, v["modelingGroup"]] for k, v in sorted(bundle.enrollment.items())]),
    }
    rows = []
    for nid in sorted(rbn):
        for r in rbn[nid]:
            rows.append([nid, r["participantId"], r["createdAtMillis"], r["helpfulness"]]
                        + [("1" if r["tags"] >> i & 1 else "0") for i in range(len(idx.TAG_COLUMNS))])
    per = (len(rows) + ratings_shards - 1) // ratings_shards
    for i in range(ratings_shards):
        files[f"noteRatings/ratings-{i:05d}"] = _zip(f"ratings-{i:05d}", ["noteId", "raterParticipantId", "createdAtMillis", "helpfulnessLevel", *idx.TAG_COLUMNS],
                                                     rows[i * per:(i + 1) * per])
    posts = {t["handle"]: t["tweet_ids"] for t in bundle.targets}
    return files, posts, truth, bundle


class FakeNet:
    def __init__(self, files: dict, posts: dict, date_dir: str | None = None):
        self.date_dir = date_dir or datetime.now(timezone.utc).strftime("%Y/%m/%d")
        self.files = {f"{CN_BASE}/{self.date_dir}/{k}.zip": v for k, v in files.items()}
        self.posts = posts
        self.requests: list = []
        self.alerts: list = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?")[0]
        self.requests.append((request.method, url))
        if url.startswith(CN_BASE):
            body = self.files.get(url)
            if body is None:
                return httpx.Response(404)
            if request.method == "HEAD":
                return httpx.Response(200, headers={"content-length": str(len(body))})
            rng = request.headers.get("range")
            if rng:
                start = int(re.match(r"bytes=(\d+)-", rng).group(1))
                return httpx.Response(206, content=body[start:])
            return httpx.Response(200, content=body)
        if url.startswith(XMD_BASE):
            m = re.search(r"/api/v1/profiles/([^/]+)/posts", url)
            handle = m.group(1) if m else ""
            if handle not in self.posts:
                return httpx.Response(404)
            ids = self.posts[handle]
            return httpx.Response(200, json={"profile": {"id": "42"}, "posts": [{"id": i} for i in ids],
                                             "meta": {"count": len(ids), "truncated": False}})
        if url == HOOK_URL:
            self.alerts.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    def install(self, monkeypatch) -> None:
        original = httpx.AsyncClient
        transport = httpx.MockTransport(self.handler)

        class Client(original):
            def __init__(self, *a, **kw):
                kw["transport"] = transport
                super().__init__(*a, **kw)

        monkeypatch.setattr(httpx, "AsyncClient", Client)
