"""Set-similarity graph primitives: exact pair search for small inputs, MinHash LSH beyond a pair budget."""
from __future__ import annotations

from collections import defaultdict
from typing import Callable, Hashable, Iterable, Optional

import numpy as np
from scipy import sparse

PAIR_BUDGET = 200_000_000
BLOCK_ELEMS = 4_000_000
MINHASH_K = 128
BAND_ROWS = 4
_PRIME = (1 << 31) - 1


def jaccard(a: set, b: set) -> float:
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


class UnionFind:
    def __init__(self, items: Iterable[Hashable] = ()):
        self.parent = {x: x for x in items}

    def add(self, x) -> None:
        self.parent.setdefault(x, x)

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if str(ra) <= str(rb):
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb

    def groups(self) -> dict:
        out = defaultdict(list)
        for x in list(self.parent):
            out[self.find(x)].append(x)
        return out


def _pair_count(postings: dict) -> int:
    return sum(len(v) * (len(v) - 1) // 2 for v in postings.values())


def _exact_candidates(postings: dict) -> set:
    pairs = set()
    for rs in postings.values():
        rs = sorted(rs)
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                pairs.add((rs[i], rs[j]))
    return pairs


def _minhash_signatures(sets: dict, k: int, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    a = rng.integers(1, _PRIME, size=k, dtype=np.int64)
    b = rng.integers(0, _PRIME, size=k, dtype=np.int64)
    vocab: dict = {}
    sigs = {}
    for key, items in sets.items():
        if not items:
            continue
        ids = np.fromiter((vocab.setdefault(x, len(vocab) + 1) for x in items), dtype=np.int64)
        hashed = (a[:, None] * ids[None, :] + b[:, None]) % _PRIME
        sigs[key] = hashed.min(axis=1)
    return sigs


def _lsh_candidates(sets: dict, threshold: float, seed: int, k: int = MINHASH_K, rows: int = BAND_ROWS,
                    max_bucket: int = 500) -> set:
    sigs = _minhash_signatures(sets, k, seed)
    bands = k // rows
    pairs = set()
    for band in range(bands):
        buckets = defaultdict(list)
        lo, hi = band * rows, (band + 1) * rows
        for key, sig in sigs.items():
            buckets[sig[lo:hi].tobytes()].append(key)
        for members in buckets.values():
            if len(members) < 2:
                continue
            members = sorted(members)
            if len(members) <= max_bucket:
                for i in range(len(members)):
                    for j in range(i + 1, len(members)):
                        pairs.add((members[i], members[j]))
            else:
                anchor = members[0]
                for m in members[1:]:
                    pairs.add((anchor, m))
                for i in range(len(members) - 1):
                    pairs.add((members[i], members[i + 1]))
    return pairs


def incidence(sets: dict) -> tuple[list, "sparse.csr_matrix"]:
    """Binary keys x items CSR matrix (rows follow sorted keys; empty sets are dropped)."""
    keys = sorted(k for k, v in sets.items() if v)
    vocab: dict = {}
    rows, cols = [], []
    for i, k in enumerate(keys):
        for it in sets[k]:
            rows.append(i)
            cols.append(vocab.setdefault(it, len(vocab)))
    m = sparse.csr_matrix((np.ones(len(rows), dtype=np.float32), (rows, cols)), shape=(len(keys), max(len(vocab), 1)))
    m.sum_duplicates()
    m.data[:] = 1.0
    return keys, m


def _blocks(m, block_elems: int):
    col_counts = np.asarray(m.sum(axis=0)).ravel()
    row_cost = m @ col_counts
    lo = 0
    acc = 0.0
    for i, c in enumerate(row_cost):
        acc += c
        if acc >= block_elems and i + 1 > lo:
            yield lo, i + 1
            lo, acc = i + 1, 0.0
    if lo < m.shape[0]:
        yield lo, m.shape[0]


def overlap_pairs(a, b=None, block_elems: int = BLOCK_ELEMS):
    """Yield (i, j, a_i . b_j) for i < j over row blocks, with b defaulting to a."""
    b = a if b is None else b
    bt = b.T.tocsc()
    for lo, hi in _blocks(a, block_elems):
        prod = (a[lo:hi] @ bt).tocoo()
        i = prod.row.astype(np.int64) + lo
        keep = prod.col > i
        yield i[keep], prod.col[keep].astype(np.int64), prod.data[keep]


def jaccard_pairs(sets: dict, threshold: float, block_elems: int = BLOCK_ELEMS) -> list:
    """All pairs with Jaccard >= threshold, via blocked sparse products (exact)."""
    keys, m = incidence(sets)
    if len(keys) < 2:
        return []
    size = np.asarray(m.sum(axis=1)).ravel()
    out = []
    for i, j, inter in overlap_pairs(m, block_elems=block_elems):
        jac = inter / (size[i] + size[j] - inter)
        sel = jac >= threshold - 1e-12
        out += [(keys[x], keys[y], float(v)) for x, y, v in zip(i[sel], j[sel], jac[sel])]
    out.sort()
    return out


def similar_pairs(
    sets: dict,
    threshold: float,
    postings: Optional[dict] = None,
    similarity: Optional[Callable[[Hashable, Hashable], float]] = None,
    pair_budget: int = PAIR_BUDGET,
    seed: int = 12345,
) -> tuple[list, str]:
    """Pairs (a, b, sim) with sim >= threshold. Plain Jaccard uses exact blocked sparse products
    while the candidate-pair count fits pair_budget, MinHash LSH beyond. A custom similarity is
    evaluated on candidate pairs from shared postings (or LSH beyond the budget)."""
    if postings is None:
        postings = defaultdict(list)
        for key, items in sets.items():
            for it in items:
                postings[it].append(key)
    within = _pair_count(postings) <= pair_budget
    if similarity is None and within:
        return jaccard_pairs(sets, threshold), "exact"
    sim = similarity or (lambda x, y: jaccard(sets[x], sets[y]))
    if within:
        candidates = _exact_candidates(postings)
        method = "exact"
    else:
        candidates = _lsh_candidates(sets, threshold, seed)
        method = "minhash_lsh"
    out = []
    for a, b in candidates:
        s = sim(a, b)
        if s >= threshold:
            out.append((a, b, s))
    out.sort()
    return out, method


def components(keys: Iterable[Hashable], edges: Iterable[tuple]) -> list[list]:
    uf = UnionFind(keys)
    for e in edges:
        uf.union(e[0], e[1])
    return [sorted(g) for g in uf.groups().values()]
