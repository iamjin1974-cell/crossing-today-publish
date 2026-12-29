#!/usr/bin/env python3
"""스레드 운영 도구 (수동 실행, 2026-12-26). 환경변수 MODE = scan | links | comments | topics
  scan  : 최근 DAYS일 내 글의 조회수·댓글수·블로그 링크 답글 유무를 로그에 JSON 한 줄씩 출력
  links : 조회수 상위 TOP_N개 글(링크 답글 없는 것)에 블로그 링크 첫 답글을 단다
"""
import datetime as dt
import json

import publish as P
import reply
import th_link

uid, tok = P.env("TH_USER_ID"), P.env("TH_ACCESS_TOKEN")
DAYS = int(P.env("DAYS", "30"))
TOP_N = int(P.env("TOP_N", "5"))


def posts():
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)
    ms = reply._paged(f"{P.TH_HOST}/{uid}/threads", limit_items=200,
                      fields="id,permalink,timestamp,is_reply,text,topic_tag", limit="50", access_token=tok)
    out = []
    for m in ms:
        if m.get("is_reply") or reply._ts(m["timestamp"]) < since:
            continue
        views = replies = None
        try:
            ins = P.call("GET", f"{P.TH_HOST}/{m['id']}/insights", metric="views,replies", access_token=tok)
            for i in ins.get("data", []):
                v = (i.get("values") or [{}])[0].get("value")
                if i["name"] == "views": views = v
                if i["name"] == "replies": replies = v
        except Exception as e:
            P.log(f"  insights 실패 {m['id']}: {P.scrub(e)}")
        try:
            linked = th_link.has_link_reply(m["id"], tok)
        except Exception:
            linked = None
        out.append({"id": m["id"], "permalink": m.get("permalink"), "ts": m["timestamp"], "views": views or 0,
                    "replies": replies, "linked": linked, "topic": m.get("topic_tag"), "text": (m.get("text") or "")})
    return out


def topics():
    """읽기 전용(올리지 않음): 지금 소개글, 주제별 최근 글 속도, 주제가 붙는지(올리지 않는 글 틀만 만들어 봄)."""
    try:
        print("BIO " + json.dumps(P.call("GET", f"{P.TH_HOST}/{uid}", fields="username,threads_biography", access_token=tok), ensure_ascii=False), flush=True)
    except Exception as e:
        print(f"BIOFAIL {P.scrub(e)}", flush=True)
    for q in ("주식", "주식투자", "자동매매"):
        for mode in ("TAG", "KEYWORD"):
            try:
                d = P.call("GET", f"{P.TH_HOST}/keyword_search", q=q, search_mode=mode, search_type="RECENT", limit="100",
                           fields="id,username,timestamp", access_token=tok).get("data", [])
                ts = sorted(x["timestamp"] for x in d)
                print("TOPIC " + json.dumps({"q": q, "mode": mode, "n": len(d), "people": len({x.get("username") for x in d}),
                                             "from": ts[0] if ts else None, "to": ts[-1] if ts else None}, ensure_ascii=False), flush=True)
            except Exception as e:
                print(f"TOPICFAIL {q} {mode} {P.scrub(e)}", flush=True)
        try:
            c = P.call("POST", f"{P.TH_HOST}/{uid}/threads", media_type="TEXT", text="주제 확인용(게시 안 함)", topic_tag=q, access_token=tok)
            print(f"TAGOK {q} {bool(c.get('id'))}", flush=True)
        except Exception as e:
            print(f"TAGFAIL {q} {P.scrub(e)}", flush=True)


def main():
    mode = P.env("MODE", "scan")
    if mode == "topics":
        return topics()
    ps = posts()
    ps.sort(key=lambda x: -x["views"])
    if mode == "scan":
        for p in ps:
            print("POST " + json.dumps({**p, "text": p["text"][:200]}, ensure_ascii=False), flush=True)
        return
    if mode == "comments":
        me = P.env("TH_USERNAME", "crossing_today")
        for p in ps:
            try:
                cs = reply._paged(f"{P.TH_HOST}/{p['id']}/replies", limit_items=100, fields="id,text,username,timestamp", limit="50", access_token=tok)
            except Exception as e:
                print(f"CFAIL {p['id']} {P.scrub(e)}", flush=True); continue
            for c in cs:
                if c.get("username") == me:
                    continue
                mine = reply.has_my_reply_th(c["id"], tok)
                print("COMMENT " + json.dumps({"post": p["permalink"], "id": c["id"], "user": c.get("username"), "ts": c["timestamp"],
                                               "text": c.get("text", ""), "answered": mine}, ensure_ascii=False), flush=True)
        return
    n = 0
    for p in ps[:TOP_N]:
        try:
            r = th_link.add_reply(uid, tok, p["id"], p["text"])
            print("LINK " + json.dumps({"id": p["id"], "permalink": p["permalink"], "views": p["views"],
                                        "url": th_link.with_utm(th_link.pick_path(p["text"])), "result": r}, ensure_ascii=False), flush=True)
            if r and r != "exists":
                n += 1
        except Exception as e:
            print(f"LINKFAIL {p['id']} {P.scrub(e)}", flush=True)
    print(f"링크 답글 새로 단 글 {n}개 (대상 {min(TOP_N, len(ps))})")


if __name__ == "__main__":
    main()
