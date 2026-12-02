"""Merge one X timeline page into data/cache/norm/{id}.json.

Usage: python3 scripts/absorb_timeline.py RAW_JSON ID HANDLE
The raw file is the get_users_posts payload. Existing posts are kept.
A timeline is done when there is no next page, the oldest post is before
2026 Pacific midnight, or 32 pages have been read.
"""
import json
import sys
from pathlib import Path

YEAR_START = "2026-01-01T08:00:00.000Z"
CAP = 32
ROOT = Path(__file__).resolve().parents[1]
NORM = ROOT / "data" / "cache" / "norm"


def is_real_link(url: dict) -> bool:
    exp = url.get("expanded_url") or ""
    if "pic.x.com" in exp or "pic.twitter.com" in exp:
        return False
    if "/status/" in exp and ("/photo/" in exp or "/video/" in exp):
        return False
    return bool(exp)


def posts_of(payload: dict) -> tuple[list, dict, str | None]:
    data = payload.get("data") or []
    inc = payload.get("includes") or {}
    users = {u["id"]: u.get("username") for u in inc.get("users") or [] if u.get("id") and isinstance(u.get("username"), str)}
    media = {m["media_key"]: m.get("type") or "photo" for m in inc.get("media") or [] if m.get("media_key")}
    posts = []
    for tweet in data:
        if not tweet.get("id") or not tweet.get("created_at"):
            continue
        note = tweet.get("note_post") or tweet.get("note_tweet") or {}
        text = note.get("text") or tweet.get("text") or ""
        metrics = tweet.get("public_metrics") or {}
        keys = (tweet.get("attachments") or {}).get("media_keys") or []
        ents = tweet.get("entities") or {}
        refs = tweet.get("referenced_tweets") or tweet.get("referenced_posts") or []
        posts.append({
            "id": tweet["id"],
            "text": text,
            "createdAt": tweet["created_at"],
            "conversationId": tweet.get("conversation_id"),
            "metrics": {
                "likes": metrics.get("like_count") or 0,
                "views": metrics.get("impression_count") or 0,
                "replies": metrics.get("reply_count") or 0,
                "reposts": metrics.get("retweet_count") or 0,
                "quotes": metrics.get("quote_count") or 0,
                "bookmarks": metrics.get("bookmark_count") or 0,
            },
            "media": [{"key": key, "type": media.get(key) or "photo"} for key in keys],
            "hashtags": [h.get("tag") for h in ents.get("hashtags") or [] if h.get("tag")],
            "mentions": [m.get("username") for m in ents.get("mentions") or [] if m.get("username")],
            "link": any(is_real_link(u) for u in ents.get("urls") or []),
            "referenced": [{"type": r.get("type"), "id": r.get("id")} for r in refs if r.get("id")],
            "inReplyToUserId": tweet.get("in_reply_to_user_id"),
            "note": None,
        })
    return posts, users, (payload.get("meta") or {}).get("next_token")


def main() -> None:
    raw_path, user_id, handle = sys.argv[1], sys.argv[2], sys.argv[3]
    payload = json.loads(Path(raw_path).read_text())
    if payload.get("status") == 429:
        print(json.dumps({"id": user_id, "handle": handle, "rateLimited": True}))
        return
    new_posts, users, nxt = posts_of(payload)
    dest = NORM / f"{user_id}.json"
    if dest.exists():
        doc = json.loads(dest.read_text())
    else:
        doc = {"id": user_id, "handle": handle, "posts": [], "users": {}, "requests": 0}
    by_id = {p["id"]: p for p in doc.get("posts") or [] if p.get("id")}
    for post in new_posts:
        by_id[post["id"]] = post
    doc["posts"] = sorted(by_id.values(), key=lambda p: p.get("createdAt") or "", reverse=True)
    doc["users"] = {**(doc.get("users") or {}), **users}
    doc["requests"] = int(doc.get("requests") or 0) + 1
    doc["handle"] = handle
    doc["id"] = user_id
    doc["skipped"] = None
    dates = [p["createdAt"] for p in doc["posts"] if p.get("createdAt")]
    oldest = min(dates) if dates else ""
    covered = (not nxt) or (oldest < YEAR_START)
    capped = doc["requests"] >= CAP and not covered
    doc["nextToken"] = None if covered or capped else nxt
    doc["complete"] = covered
    doc["done"] = covered or capped
    NORM.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(doc, ensure_ascii=False))
    print(json.dumps({
        "id": user_id,
        "handle": handle,
        "posts": len(doc["posts"]),
        "done": doc["done"],
        "complete": doc["complete"],
        "oldest": oldest,
        "requests": doc["requests"],
        "hasNext": bool(doc["nextToken"]),
    }))


if __name__ == "__main__":
    main()
