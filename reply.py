#!/usr/bin/env python3
"""크로싱투데이 댓글 자동 답글 (v2, 2026-12-29)

replies.yml 이 실행한다(K6 MONEYOS_CrossingReplyFill 이 20분마다 부르고, 1시간 예약이 예비).
  1) 수집: 최근 COMMENT_DAYS(기본 21)일 안에 올린 글의 대화 전체(우리 답글 뒤에 다시 쓴 글 포함) + 인스타 댓글을 읽어
     노션 '크로싱투데이 댓글 큐'에 새 것만 '대기'로 넣는다 (댓글ID 로 중복 방지).
  2) 게시: 큐에서 상태 '답글 준비' 이고 '답글' 칸이 채워진 행을 실제로 답글 게시 → '완료' (실패 시 '실패' + 로그).
     '실패' 행은 다음 실행에서 자동으로 다시 시도한다. 올리기 직전에 내 답글이 이미 있는지 꼭 확인한다(2번 달지 않음).
답글 문장은 여기서 만들지 않는다. Claude 예약 작업 '크로싱투데이 댓글 답글'이 '대기' 행을 읽고 '답글'을 채운 뒤 '답글 준비'로 바꾼다.
외부 AI API·추가 비용 없음.

환경변수: NOTION_TOKEN, IG_USER_ID, FB_PAGE_TOKEN|IG_ACCESS_TOKEN, TH_USER_ID, TH_ACCESS_TOKEN,
          COMMENT_QUEUE_DS(기본 아래 값), COMMENT_DAYS, REPLIES_ENABLED(기본 true), TH_USERNAME, IG_USERNAME
"""
import concurrent.futures as cf
import datetime as dt
import json
import re
import sys
import time

import requests

import publish as P

QUEUE_DS = P.env("COMMENT_QUEUE_DS", "6e2c107b-0ab6-4bcf-90f2-6a9f3bb1895e")
MAX_POST_PER_RUN = int(P.env("REPLY_MAX", "12"))
GAP_SEC = int(P.env("REPLY_GAP_SEC", "120"))      # 답글 사이 간격
MAX_PER_THREAD = int(P.env("REPLY_PER_POST", "3"))  # 한 글에 한 번에 몰리지 않게


BANNED = re.compile(r"https?://|www\.|목표가|매수가|공부하고 있|공부를 계속하고|공부 중|공부하는 중|배우는 중|배우고 있")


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

def q_query(filter_=None, page_size=100, limit_items=None):
    """조건에 맞는 행 전부(또는 limit_items 개까지)."""
    body = {"page_size": page_size, "sorts": [{"timestamp": "created_time", "direction": "descending"}]}
    if filter_:
        body["filter"] = filter_
    out = []
    while True:
        r = requests.post(f"{P.NOTION}/data_sources/{QUEUE_DS}/query", headers=P.nh(), json=body, timeout=P.TIMEOUT)
        if r.status_code >= 400:
            raise P.ApiError(f"댓글 큐 조회 실패 {r.status_code}: {r.text[:300]}")
        d = r.json()
        out += d.get("results", [])
        if not d.get("has_more") or (limit_items and len(out) >= limit_items):
            return out[:limit_items] if limit_items else out
        body["start_cursor"] = d["next_cursor"]


def q_add(c):
    props = {
        "댓글": {"title": [{"text": {"content": (c["text"] or "(내용 없음)")[:1900]}}]},
        "댓글ID": P.txt(c["id"]),
        "플랫폼": {"select": {"name": c["platform"]}},
        "작성자": P.txt(c["user"] or ""),
        "게시물": {"url": c.get("link") or None},
        "작성시각": {"date": {"start": c["ts"].isoformat()}},
        "상태": {"select": {"name": "대기"}},
    }
    if P.DRY:
        P.log(f"[DRY] 큐 추가 {c['platform']} @{c['user']}: {c['text'][:40]}")
        return
    # 답글 쓰는 쪽(reply_fill)이 우리 글의 숫자만 쓰도록, 글 본문과 앞선 대화를 행 본문에 함께 넣는다
    ctx = [("우리 글: " + (c.get("post_text") or ""))[:1900]]
    if c.get("parent_text"):
        ctx.append(("앞선 우리 답글: " + c["parent_text"])[:1900])
    if c.get("permalink"):
        ctx.append("댓글 주소: " + c["permalink"])
    kids = [{"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"text": {"content": t}}]}} for t in ctx]
    r = requests.post(f"{P.NOTION}/pages", headers=P.nh(),
                      json={"parent": {"type": "data_source_id", "data_source_id": QUEUE_DS}, "properties": props, "children": kids}, timeout=P.TIMEOUT)
    if r.status_code >= 400:
        P.log(f"  큐 추가 실패 {r.status_code}: {r.text[:200]}")


def q_update(page_id, status, logline):
    stamp = dt.datetime.now(P.KST).strftime("%m/%d %H:%M")
    P.update_row(page_id, {"상태": {"select": {"name": status}}, "로그": P.txt(f"[{stamp}] {logline}")})


# ---------------- 수집 ----------------

CONV = "id,text,username,timestamp,permalink,replied_to,is_reply_owned_by_me"


def unanswered_th(items, post_id, me):
    """대화 목록에서 우리 답글이 없는 댓글만. 우리 글·우리 답글에 달린 것만 센다(손님끼리 나눈 대화는 제외)."""
    mine = {i["id"] for i in items if i.get("username") == me or i.get("is_reply_owned_by_me")}
    text = {i["id"]: i.get("text", "") for i in items}
    answered = {(i.get("replied_to") or {}).get("id") for i in items if i["id"] in mine}
    out = []
    for i in items:
        if i["id"] in mine or i["id"] in answered:
            continue
        parent = (i.get("replied_to") or {}).get("id")
        if parent and parent != post_id and parent not in mine:
            continue
        out.append({**i, "parent_text": text.get(parent, "") if parent in mine else ""})
    return out


def collect_threads(since):
    uid, tok = P.env("TH_USER_ID"), P.env("TH_ACCESS_TOKEN")
    if not (uid and tok):
        return []
    me = P.env("TH_USERNAME", "crossing_today")
    posts = _paged(f"{P.TH_HOST}/{uid}/threads", limit_items=1000, fields="id,permalink,timestamp,is_reply,text", limit="100", access_token=tok)
    posts = [m for m in posts if not m.get("is_reply") and _ts(m["timestamp"]) >= since]

    def one(m):
        for i in range(3):
            try:
                items = _paged(f"{P.TH_HOST}/{m['id']}/conversation", limit_items=500, fields=CONV, limit="100", access_token=tok)
                return m, unanswered_th(items, m["id"], me)
            except Exception as e:
                err = e
                time.sleep(2)
        raise P.ApiError(f"대화 조회 실패 {m.get('permalink')}: {P.scrub(err)}")

    out, bad = [], 0
    with cf.ThreadPoolExecutor(5) as ex:
        for f in [ex.submit(one, m) for m in posts]:
            try:
                m, cs = f.result()
            except Exception as e:
                bad += 1
                P.log(f"  {e}")
                continue
            out += [{"platform": "TH", "id": c["id"], "user": c.get("username"), "text": c.get("text", ""), "ts": _ts(c["timestamp"]),
                     "link": m.get("permalink"), "permalink": c.get("permalink"), "post_text": m.get("text", ""), "parent_text": c["parent_text"]} for c in cs]
    P.log(f"스레드 글 {len(posts)}개 확인 · 답글 없는 댓글 {len(out)} · 조회 실패 {bad}")
    if bad:
        STATE["errors"].append(f"스레드 글 {bad}개 조회 실패")
    return out


def _mine_strict(platform, cid, need=1):
    """댓글 cid 에 내 답글이 need 개 이상 있으면 True(보충 답글은 need=2). 조회가 안 되면 예외 — 모르는 채로 올리지 않는다."""
    if platform == "TH":
        me = P.env("TH_USERNAME", "crossing_today")
        d = _paged(f"{P.TH_HOST}/{cid}/replies", fields="id,username", limit="50", access_token=P.env("TH_ACCESS_TOKEN"))
        return sum(r.get("username") == me for r in d) >= need
    if need > 1:
        raise P.ApiError("보충 답글은 스레드만 된다")
    me = P.env("IG_USERNAME", "crossing_today")
    host, tok, _ = P.ig_credentials()
    c = _get(f"{host}/{cid}", fields="id,timestamp,parent_id,replies{username,timestamp}", access_token=tok)
    if c.get("parent_id"):  # 대댓글: 같은 묶음에서 그 뒤에 쓴 내 답글이 있는지
        top = _get(f"{host}/{c['parent_id']}", fields="id,replies{username,timestamp}", access_token=tok)
        return any(r.get("username") == me and _ts(r["timestamp"]) >= _ts(c["timestamp"]) for r in (top.get("replies") or {}).get("data", []))
    return any(r.get("username") == me for r in (c.get("replies") or {}).get("data", []))


def has_my_reply_th(cid, tok=None):
    """th_ops 용: 조회 실패는 False."""
    try:
        return _mine_strict("TH", cid)
    except Exception:
        return False


def unanswered_ig(cs, me):
    out = []
    for c in cs:
        reps = sorted((c.get("replies") or {}).get("data", []), key=lambda r: r["timestamp"])
        mine = [r for r in reps if r.get("username") == me]
        if c.get("username") != me and not mine:
            out.append({**c, "parent_text": ""})
        if mine or c.get("username") == me:  # 우리 말 뒤에 손님이 다시 쓴 글
            last = mine[-1] if mine else c
            out += [{**r, "parent_text": last.get("text", "")} for r in reps
                    if r.get("username") != me and r["timestamp"] > last["timestamp"]]
    return out


def collect_ig(since):
    uid = P.env("IG_USER_ID")
    host, tok, _ = P.ig_credentials()
    if not (uid and tok):
        return []
    me = P.env("IG_USERNAME", "crossing_today")
    media = _paged(f"{host}/{uid}/media", limit_items=1000, fields="id,permalink,timestamp,comments_count,caption", limit="50", access_token=tok)
    media = [m for m in media if _ts(m["timestamp"]) >= since]
    out = []
    for m in media:
        if not m.get("comments_count"):
            continue
        try:
            cs = _paged(f"{host}/{m['id']}/comments", limit_items=500,
                        fields="id,text,username,timestamp,replies{id,text,username,timestamp}", limit="50", access_token=tok)
        except Exception as e:
            P.log(f"  인스타 댓글 조회 실패: {P.scrub(e)}")
            STATE["errors"].append("인스타 댓글 조회 실패")
            continue
        out += [{"platform": "IG", "id": c["id"], "user": c.get("username"), "text": c.get("text", ""), "ts": _ts(c["timestamp"]),
                 "link": m.get("permalink"), "post_text": m.get("caption", ""), "parent_text": c["parent_text"]} for c in unanswered_ig(cs, me)]
    P.log(f"인스타 글 {len(media)}개 확인 · 답글 없는 댓글 {len(out)}")
    return out


# ---------------- 게시 ----------------

STATE = {"errors": []}


def post_reply(platform, cid, text):
    if platform == "TH":
        uid, tok = P.env("TH_USER_ID"), P.env("TH_ACCESS_TOKEN")
        # th_publish 는 '컨테이너를 만드는 함수'를 받는다. ID 글자를 넘기면 'str' object is not callable (12/27~12/29 장애)
        return P.th_publish(uid, tok, lambda: P.call("POST", f"{P.TH_HOST}/{uid}/threads", media_type="TEXT", text=text[:500],
                                                     reply_to_id=cid, access_token=tok)["id"], every=10)
    host, tok, _ = P.ig_credentials()
    d = P.call("POST", f"{host}/{cid}/replies", message=text[:2000], access_token=tok)
    return d.get("id")


def prop_text(p):
    return P.rich(p) if "rich_text" in p else P.title(p)


def collect(since):
    found = []
    for fn in (collect_threads, collect_ig):
        try:
            found += fn(since)
        except Exception as e:
            STATE["errors"].append(f"{fn.__name__} 실패")
            P.log(f"  댓글 수집 오류({fn.__name__}): {P.scrub(e)}")
    return found


def post_ready():
    """'답글 준비' + 지난번 '실패'(자동 재시도)를 올린다."""
    ready = q_query({"or": [{"property": "상태", "select": {"equals": s}} for s in ("답글 준비", "실패")]})
    ready.reverse()  # 오래된 것부터
    done = tried = 0
    per = {}
    for r in ready:
        pr = r["properties"]
        text = prop_text(pr.get("답글", {})).strip()
        cid = prop_text(pr.get("댓글ID", {})).strip()
        plat = ((pr.get("플랫폼", {}) or {}).get("select") or {}).get("name")
        link = (pr.get("게시물") or {}).get("url")
        if not (cid and plat):
            q_update(r["id"], "보류", "댓글ID·플랫폼 중 비어 있음")
            continue
        if not text:
            q_update(r["id"], "대기", "답글 글이 비어 있어 다시 쓰기")
            continue
        m = BANNED.search(text)
        if m:  # 누가 썼든(예약 작업·사람) 규칙에 걸리면 올리지 않고 다시 쓰게 한다
            q_update(r["id"], "대기", f"쓰면 안 되는 말({m.group(0)[:20]}) — 다시 쓰기")
            continue
        if per.get(link, 0) >= MAX_PER_THREAD or tried >= MAX_POST_PER_RUN:
            continue
        # 로그가 '보충 답글'로 시작하는 행: 물음에 답이 안 된 댓글에 한 번만 더 단다(내 답글 2개가 상한)
        # '시험 결과 답글'이면 약속한 시험 결과를 한 번 더 알리는 것(내 답글 3개가 상한)
        lg = prop_text(pr.get("로그", {}))
        extra = next((k for k in ("시험 결과 답글", "보충 답글") if k in lg), "")
        need = {"시험 결과 답글": 3, "보충 답글": 2}.get(extra, 1)
        try:
            if _mine_strict(plat, cid, need) if extra else _mine_strict(plat, cid):
                q_update(r["id"], "완료", "이미 우리 답글이 있어 다시 달지 않음")
                continue
            if tried and not P.DRY:
                time.sleep(GAP_SEC)
            tried += 1
            per[link] = per.get(link, 0) + 1
            res = post_reply(plat, cid, text)
            old = re.sub(r"^(?:\[[^]]*\] ?)+", "", prop_text(pr.get("로그", {})))[:1500]  # 숫자 출처를 남겨 둔다
            q_update(r["id"], "완료", f"게시 {res or ''}" + (f" · {old}" if old else ""))
            print("POSTED " + json.dumps({"cid": cid, "url": res}, ensure_ascii=False), flush=True)
            done += 1
        except Exception as e:
            q_update(r["id"], "실패", (f"{extra} · " if extra else "") + f"다음 실행에서 자동 재시도 — {P.scrub(e, 400)}")
            P.log(f"  답글 실패 {plat} {cid}: {P.scrub(e)}")
            STATE["errors"].append("답글 게시 실패")
    if ready:
        P.log(f"답글 게시: {done}/{len(ready)}")
    return done


def run():
    if not P.flag("REPLIES_ENABLED", "true"):
        P.log("댓글 답글: 꺼짐(REPLIES_ENABLED=false)")
        return 0
    STATE["errors"] = []
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(P.env("COMMENT_DAYS", "21")))
    try:
        found = collect(since)
        known = {prop_text(r["properties"].get("댓글ID", {})) for r in q_query()}
        new = [c for c in found if c["id"] not in known]
        for c in sorted(new, key=lambda x: x["ts"]):
            q_add(c)
        P.log(f"댓글 수집: 답글 없는 것 {len(found)} · 새로 큐에 {len(new)}")
    except Exception as e:
        STATE["errors"].append("수집 단계 실패")
        P.log(f"댓글 수집 단계 실패: {P.scrub(e)}")
    try:
        post_ready()
    except Exception as e:
        STATE["errors"].append("게시 단계 실패")
        P.log(f"답글 게시 단계 실패: {P.scrub(e)}")
    return 1 if STATE["errors"] else 0


def audit():
    """읽기 전용: 답글 없는 댓글을 글 본문과 함께 JSON 한 줄씩."""
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(P.env("COMMENT_DAYS", "3650")))
    for c in sorted(collect(since), key=lambda x: x["ts"]):
        print("UNANSWERED " + json.dumps({**c, "ts": c["ts"].isoformat()}, ensure_ascii=False), flush=True)
    return 1 if STATE["errors"] else 0


if __name__ == "__main__":
    sys.exit(audit() if P.env("MODE") == "audit" else (post_ready() and 0) if P.env("MODE") == "post" else run())
