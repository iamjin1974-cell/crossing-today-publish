#!/usr/bin/env python3
"""크로싱투데이 댓글 자동 답글 (v1, 2026-10-17)

publish.py 의 텍스트 단계(30분마다 도는 schedule 실행)가 끝날 때 함께 실행된다.
  1) 수집: 최근 COMMENT_DAYS(기본 4)일 스레드 게시물의 답글 + 인스타 게시물 댓글을 읽어
     노션 '크로싱투데이 댓글 큐'에 새 것만 '대기'로 넣는다 (댓글ID 로 중복 방지).
  2) 게시: 큐에서 상태 '답글 준비' 이고 '답글' 칸이 채워진 행을 실제로 답글 게시 → '완료' (실패 시 '실패' + 로그).
답글 문장은 여기서 만들지 않는다. Claude 예약 작업 '크로싱투데이 댓글 답글'이 '대기' 행을 읽고 '답글'을 채운 뒤 '답글 준비'로 바꾼다.
외부 AI API·추가 비용 없음.

환경변수: NOTION_TOKEN, IG_USER_ID, FB_PAGE_TOKEN|IG_ACCESS_TOKEN, TH_USER_ID, TH_ACCESS_TOKEN,
          COMMENT_QUEUE_DS(기본 아래 값), COMMENT_DAYS, REPLIES_ENABLED(기본 true), TH_USERNAME, IG_USERNAME
"""
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
import requests

import publish as P

QUEUE_DS = P.env("COMMENT_QUEUE_DS", "6e2c107b-0ab6-4bcf-90f2-6a9f3bb1895e")
MAX_POST_PER_RUN = 15
KEYWORD_DAILY_LIMIT = 30
KEYWORD_MARKER = "ig-keyword-v1:"


def _ts(s):
    return dt.datetime.fromisoformat(s.replace("+0000", "+00:00"))


def _get(url, **params):
    return P.call("GET", url, **params)


def _paged(url, limit_items=100, **params):
    out, nxt = [], None
    while True:
        d = requests.get(nxt, timeout=P.TIMEOUT).json() if nxt else _get(url, **params)
        out += d.get("data", [])
        nxt = (d.get("paging") or {}).get("next")
        if not nxt or len(out) >= limit_items:
            return out[:limit_items]


# ---------------- 노션 큐 ----------------

def q_query(filter_=None, page_size=100):
    body = {"page_size": page_size, "sorts": [{"timestamp": "created_time", "direction": "descending"}]}
    if filter_:
        body["filter"] = filter_
    r = requests.post(f"{P.NOTION}/data_sources/{QUEUE_DS}/query", headers=P.nh(), json=body, timeout=P.TIMEOUT)
    if r.status_code >= 400:
        raise P.ApiError(f"댓글 큐 조회 실패 {r.status_code}: {r.text[:300]}")
    return r.json().get("results", [])


def q_add(c, reservation=None):
    props = {
        "댓글": {"title": [{"text": {"content": (c["text"] or "(내용 없음)")[:1900]}}]},
        "댓글ID": P.txt(c["id"]),
        "플랫폼": {"select": {"name": c["platform"]}},
        "작성자": P.txt(c["user"] or ""),
        "게시물": {"url": c.get("link") or None},
        "작성시각": {"date": {"start": c["ts"].isoformat()}},
        "상태": {"select": {"name": "대기"}},
    }
    if reservation:
        props["상태"] = {"select": {"name": "보류"}}
        props["로그"] = P.txt(reservation)
    if P.DRY:
        P.log(f"[DRY] 큐 추가 {c['platform']} @{c['user']}: {c['text'][:40]}")
        return
    r = requests.post(f"{P.NOTION}/pages", headers=P.nh(),
                      json={"parent": {"type": "data_source_id", "data_source_id": QUEUE_DS}, "properties": props}, timeout=P.TIMEOUT)
    if reservation and not r.ok:
        raise P.ApiError(f"키워드 답글 예약 실패 HTTP {r.status_code}")
    if r.status_code >= 400:
        P.log(f"  큐 추가 실패 {r.status_code}: {r.text[:200]}")


def q_update(page_id, status, logline):
    stamp = dt.datetime.now(P.KST).strftime("%m/%d %H:%M")
    P.update_row(page_id, {"상태": {"select": {"name": status}}, "로그": P.txt(f"[{stamp}] {logline}")})


# ---------------- 수집 ----------------

def collect_threads(since):
    uid, tok = P.env("TH_USER_ID"), P.env("TH_ACCESS_TOKEN")
    if not (uid and tok):
        return []
    me = P.env("TH_USERNAME", "crossing_today")
    posts = _paged(f"{P.TH_HOST}/{uid}/threads", limit_items=40, fields="id,permalink,timestamp,is_reply", limit="40", access_token=tok)
    out = []
    for m in posts:
        if m.get("is_reply") or _ts(m["timestamp"]) < since:
            continue
        try:
            reps = _paged(f"{P.TH_HOST}/{m['id']}/replies", limit_items=100,
                          fields="id,text,username,timestamp", limit="50", access_token=tok)
        except P.ApiError as e:
            P.log(f"  스레드 답글 조회 실패: {e}")
            continue
        for c in reps:
            if c.get("username") == me or _ts(c["timestamp"]) < since:
                continue
            out.append({"platform": "TH", "id": c["id"], "user": c.get("username"), "text": c.get("text", ""),
                        "ts": _ts(c["timestamp"]), "link": m.get("permalink")})
    return out


def collect_ig(since, *, keyword_scan=False):
    uid = P.env("IG_USER_ID")
    host, tok, _ = P.ig_credentials()
    if not (uid and tok):
        if keyword_scan:
            raise P.ApiError("인스타 댓글 읽기 인증값 누락")
        return []
    def pages(url, **params):
        if keyword_scan:
            return keyword_pages(url, **params)
        return _paged(url, **params)
    me = P.env("IG_USERNAME", "crossing_today")
    media = pages(f"{host}/{uid}/media", limit_items=20, fields="id,permalink,timestamp,comments_count", limit="20", access_token=tok)
    out = []
    for m in media:
        if _ts(m["timestamp"]) < since or not m.get("comments_count"):
            continue
        try:
            cs = pages(f"{host}/{m['id']}/comments", limit_items=100,
                        fields="id,text,username,timestamp,replies{username}", limit="50", access_token=tok)
        except P.ApiError as e:
            if keyword_scan:
                raise
            P.log(f"  인스타 댓글 조회 실패: {e}")
            continue
        for c in cs:
            if (c.get("username") or "").casefold() == me.casefold() or (not keyword_scan and _ts(c["timestamp"]) < since):
                continue
            replies = c.get("replies") or {}
            history = replies.get("data", [])
            if keyword_scan and (replies.get("paging") or {}).get("next"):
                history += keyword_pages(replies["paging"]["next"], limit_items=100)
            answered = any((r.get("username") or "").casefold() == me.casefold() for r in history)
            if answered and not keyword_scan:
                continue
            out.append({"platform": "IG", "id": c["id"], "media_id": m["id"], "answered": answered, "user": c.get("username"), "text": c.get("text", ""),
                        "ts": _ts(c["timestamp"]), "link": m.get("permalink")})
    return out


# ---------------- 게시 ----------------

def post_reply(platform, cid, text):
    if platform == "TH":
        uid, tok = P.env("TH_USER_ID"), P.env("TH_ACCESS_TOKEN")
        c = P.call("POST", f"{P.TH_HOST}/{uid}/threads", media_type="TEXT", text=text[:500], reply_to_id=cid, access_token=tok)
        return P.th_publish(uid, tok, c["id"])
    host, tok, _ = P.ig_credentials()
    d = P.call("POST", f"{host}/{cid}/replies", message=text[:2000], access_token=tok)
    return d.get("id")


def prop_text(p):
    return P.rich(p) if "rich_text" in p else P.title(p)


def keyword_pages(url, *, limit_items, **params):
    # The collector's limits apply to media only. Read every comment and reply page.
    items = []
    endpoint = url.split("?")[0].rsplit("/", 1)[-1]
    while url:
        try:
            response = requests.get(url, params=params, timeout=P.TIMEOUT)
            if not response.ok:
                raise P.ApiError(f"인스타 읽기 실패 HTTP {response.status_code}")
            payload = response.json()
        except (requests.RequestException, ValueError):
            raise P.ApiError("인스타 읽기 연결 또는 응답 오류") from None
        if "data" not in payload or "error" in payload:
            raise P.ApiError("인스타 읽기 응답 오류")
        items.extend(payload["data"])
        if endpoint == "media" and len(items) >= limit_items:
            return items[:limit_items]
        url = (payload.get("paging") or {}).get("next")
        params = {}
    return items


def keyword_config():
    config = json.loads(Path(__file__).with_name("ig_keyword_reply.json").read_text(encoding="utf-8"))
    if not config["keyword"].strip() or not 0 < len(config["message"]) <= 2000:
        raise ValueError("키워드와 답글 문구 설정을 확인하세요")
    return config


def keyword_key(comment):
    pair = comment["media_id"] + ":" + comment["user"].casefold()
    return hashlib.sha256(pair.encode("utf-8")).hexdigest()


def keyword_reservations():
    body = {"page_size": 100, "filter": {"property": "로그", "rich_text": {"starts_with": KEYWORD_MARKER}}}
    reservations = []
    while True:
        response = requests.post(f"{P.NOTION}/data_sources/{QUEUE_DS}/query",
                                 headers=P.nh(), json=body, timeout=P.TIMEOUT)
        if not response.ok:
            raise P.ApiError(f"키워드 답글 기록 조회 실패 HTTP {response.status_code}")
        result = response.json()
        for row in result["results"]:
            marker = prop_text(row["properties"]["로그"])
            _, day, key = marker.split(":")
            reservations.append((day, key))
        if not result["has_more"]:
            return reservations
        body["start_cursor"] = result["next_cursor"]


def run_keyword(since, *, dry_run):
    config = keyword_config()
    comments = collect_ig(since, keyword_scan=True)
    reservations = keyword_reservations()
    day = dt.datetime.now(P.KST).date().isoformat()
    count = sum(reserved_day == day for reserved_day, _ in reservations)
    used = {key for _, key in reservations}
    used.update(keyword_key(c) for c in comments if c["answered"] and c["user"])
    matches = [c for c in comments if c["ts"] >= since and config["keyword"] in c["text"]]
    planned = 0
    for c in sorted(matches, key=lambda comment: (comment["ts"], comment["id"])):
        if count >= KEYWORD_DAILY_LIMIT:
            break
        if not c["user"]:
            continue
        key = keyword_key(c)
        if key in used:
            continue
        if dry_run:
            P.log(f"[DRY] 댓글 {c['id']} → {config['message']}")
        else:
            if dt.datetime.now(P.KST).date().isoformat() != day:
                break
            # The publish workflow serializes runs. Persist before sending so an
            # uncertain Meta response or interrupted run cannot resend this pair.
            q_add(c, f"{KEYWORD_MARKER}{day}:{key}")
            if dt.datetime.now(P.KST).date().isoformat() != day:
                break
            try:
                post_reply("IG", c["id"], config["message"])
            except (P.ApiError, requests.RequestException):
                P.log("키워드 답글 전송 결과 미확인. 중복 방지를 위해 예약 유지.")
        used.add(key)
        count += 1
        planned += 1
    P.log(f"키워드 댓글 일치 {len(matches)}건 · {'예정' if dry_run else '시도'} {planned}건")
    return config["keyword"], {c["id"] for c in matches}


def comment_since():
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(P.env("COMMENT_DAYS", "4")))


def run():
    if not P.flag("REPLIES_ENABLED", "true"):
        P.log("댓글 답글: 꺼짐(REPLIES_ENABLED=false)")
        return
    since = comment_since()
    keyword, matching_ids = None, set()
    if P.flag("IG_KEYWORD_REPLIES_ENABLED"):
        keyword, matching_ids = run_keyword(since, dry_run=P.DRY)
    # 1) 수집
    try:
        known = {prop_text(r["properties"].get("댓글ID", {})) for r in q_query(page_size=100)}
        found = []
        for fn in (collect_threads, collect_ig):
            try:
                found += fn(since)
            except Exception as e:
                P.log(f"  댓글 수집 오류({fn.__name__}): {e}")
        new = [c for c in found if c["id"] not in known and c["id"] not in matching_ids]
        for c in sorted(new, key=lambda x: x["ts"]):
            q_add(c)
        P.log(f"댓글 수집: 발견 {len(found)} · 새로 큐에 {len(new)}")
    except Exception as e:
        P.log(f"댓글 수집 단계 실패: {e}")
    # 2) 게시
    try:
        ready = q_query({"property": "상태", "select": {"equals": "답글 준비"}}, page_size=MAX_POST_PER_RUN)
    except Exception as e:
        P.log(f"답글 큐 조회 실패: {e}")
        return
    done = 0
    for r in ready:
        pr = r["properties"]
        text = prop_text(pr.get("답글", {})).strip()
        cid = prop_text(pr.get("댓글ID", {})).strip()
        plat = ((pr.get("플랫폼", {}) or {}).get("select") or {}).get("name")
        if plat == "IG" and (
            prop_text(pr.get("로그", {})).startswith(KEYWORD_MARKER)
            or (keyword and (cid in matching_ids or keyword in prop_text(pr.get("댓글", {}))))
        ):
            continue
        if not (text and cid and plat):
            q_update(r["id"], "보류", "답글·댓글ID·플랫폼 중 비어 있음")
            continue
        try:
            res = post_reply(plat, cid, text)
            q_update(r["id"], "완료", f"게시 {res or ''}")
            done += 1
        except Exception as e:
            q_update(r["id"], "실패", str(e)[:500])
            P.log(f"  답글 실패 {plat} {cid}: {e}")
    if ready:
        P.log(f"답글 게시: {done}/{len(ready)}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--keyword-dry-run"]:
        raise SystemExit("usage: python reply.py --keyword-dry-run")
    try:
        run_keyword(comment_since(), dry_run=True)
    except P.ApiError as error:
        raise SystemExit(str(error)) from None
    except (requests.RequestException, ValueError, KeyError):
        raise SystemExit("키워드 드라이런 실패: 연결, 응답 또는 설정 확인 필요") from None
