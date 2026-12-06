"""Lossless compact encoding of the full findings for storage outside Temporal's event history.

pack() interns every 64-hex participant ID into one table and stores every distinct cluster dict
once (clusters are repeated across all_clusters, per-handle entries and the vectors), then gzips
canonical JSON. unpack(pack(x)) == x for any JSON value. The sha256 of the canonical JSON of the
original findings travels with the reference, so a reader can prove it got exactly what was written.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re

FORMAT = "cn-findings/1"
_PID = re.compile(r"^[0-9A-F]{64}$")
_ID_KEY = "$p"
_IDS_KEY = "$P"
_CLUSTER_KEY = "$c"
_ESCAPE_KEY = "$esc"
_MARKERS = (_ID_KEY, _IDS_KEY, _CLUSTER_KEY, _ESCAPE_KEY)


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


class _Packer:
    def __init__(self):
        self.ids: list[str] = []
        self.id_index: dict[str, int] = {}
        self.clusters: dict[str, object] = {}

    def pid(self, s: str) -> int:
        i = self.id_index.get(s)
        if i is None:
            i = self.id_index[s] = len(self.ids)
            self.ids.append(s)
        return i

    def enc(self, v):
        if isinstance(v, str):
            return {_ID_KEY: self.pid(v)} if _PID.match(v) else v
        if isinstance(v, list):
            if v and all(isinstance(x, str) and _PID.match(x) for x in v):
                return {_IDS_KEY: [self.pid(x) for x in v]}
            return [self.enc(x) for x in v]
        if isinstance(v, dict):
            body = {k: self.enc(x) for k, x in v.items()}
            if len(v) == 1 and next(iter(v)) in _MARKERS:
                body = {_ESCAPE_KEY: body}
            if "cluster_id" in v and "member_participant_ids" in v:
                key = hashlib.sha256(canonical(v)).hexdigest()[:24]
                self.clusters.setdefault(key, body)
                return {_CLUSTER_KEY: key}
            return body
        return v


def _dec(v, ids: list, clusters: dict):
    if isinstance(v, list):
        return [_dec(x, ids, clusters) for x in v]
    if isinstance(v, dict):
        if len(v) == 1:
            (k, x), = v.items()
            if k == _ID_KEY:
                return ids[x]
            if k == _IDS_KEY:
                return [ids[i] for i in x]
            if k == _CLUSTER_KEY:
                return _dec(clusters[x], ids, clusters)
            if k == _ESCAPE_KEY:
                return {kk: _dec(xx, ids, clusters) for kk, xx in x.items()}
        return {k: _dec(x, ids, clusters) for k, x in v.items()}
    return v


def pack(findings) -> bytes:
    p = _Packer()
    body = p.enc(findings)
    doc = {"format": FORMAT, "participant_ids": p.ids, "clusters": p.clusters, "body": body}
    return gzip.compress(canonical(doc), compresslevel=6, mtime=0)


def unpack(blob: bytes):
    doc = json.loads(gzip.decompress(blob))
    if doc.get("format") != FORMAT:
        raise ValueError(f"unknown findings format {doc.get('format')!r}")
    return _dec(doc["body"], doc["participant_ids"], doc["clusters"])
