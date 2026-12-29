"""답글·링크 첫 답글 게시 시험 — 네트워크 없음. th_publish 는 진짜를 쓰고 publish.call 만 가짜로 바꾼다."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pytest
import publish as P
import reply
import th_link


@pytest.fixture(autouse=True)
def net(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("네트워크 호출 시도됨")
    for m in ("get", "post", "patch"):
        monkeypatch.setattr(P.requests, m, boom)
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    monkeypatch.setattr(P, "DRY", False)
    monkeypatch.setenv("TH_USER_ID", "U"); monkeypatch.setenv("TH_ACCESS_TOKEN", "T")
    calls = []

    def fake(method, url, **p):
        calls.append((method, url, p))
        if url.endswith("/threads") and method == "POST": return {"id": "C1"}
        if url.endswith("/C1"): return {"status": "FINISHED"}
        if url.endswith("/threads_publish"): return {"id": "P1"}
        if url.endswith("/P1"): return {"permalink": "https://www.threads.com/@x/post/P1"}
        return {"data": []}
    monkeypatch.setattr(P, "call", fake)
    return calls


def row(status="답글 준비", text="답글", cid="111"):
    rt = lambda s: {"rich_text": [{"plain_text": s, "text": {"content": s}}] if s else []}
    return {"id": "pg" + cid, "properties": {"답글": rt(text), "댓글ID": rt(cid), "플랫폼": {"select": {"name": "TH"}},
            "상태": {"select": {"name": status}}, "게시물": {"url": "L"}}}


def test_post_reply_threads(net):
    assert reply.post_reply("TH", "111", "안녕하세요").endswith("/P1")
    made = [c for c in net if c[0] == "POST" and c[1].endswith("/threads")]
    assert len(made) == 1 and made[0][2]["reply_to_id"] == "111"


def test_link_first_reply(net):
    assert th_link.add_reply("U", "T", "222", "키움 이야기").endswith("/P1")


def test_failed_rows_are_retried_and_no_duplicate(monkeypatch, net):
    ups = []
    monkeypatch.setattr(reply, "q_query", lambda *a, **k: [row("실패", cid="1"), row(cid="2")])
    monkeypatch.setattr(reply, "q_update", lambda pid, st, log: ups.append((pid, st)))
    monkeypatch.setattr(reply, "_mine_strict", lambda plat, cid: cid == "2")
    assert reply.post_ready() == 1
    assert sorted(ups) == [("pg1", "완료"), ("pg2", "완료")]
    assert sum(c[1].endswith("/threads_publish") for c in net) == 1


def test_lookup_failure_does_not_post(monkeypatch, net):
    ups = []
    def bad(*a): raise P.ApiError("x")
    monkeypatch.setattr(reply, "q_query", lambda *a, **k: [row()])
    monkeypatch.setattr(reply, "q_update", lambda pid, st, log: ups.append(st))
    monkeypatch.setattr(reply, "_mine_strict", bad)
    reply.post_ready()
    assert ups == ["실패"] and not any(c[0] == "POST" for c in net)


def test_unanswered_th():
    i = lambda id, u, to: {"id": id, "username": u, "replied_to": {"id": to}, "text": id}
    items = [i("a", "x", "R"), i("m", "me", "a"), i("b", "x", "m"), i("c", "y", "a"), i("d", "y", "R")]
    assert [c["id"] for c in reply.unanswered_th(items, "R", "me")] == ["b", "d"]


def test_unanswered_ig():
    r = lambda id, u, t: {"id": id, "username": u, "timestamp": t, "text": id}
    cs = [{**r("a", "x", "1"), "replies": {"data": [r("m", "me", "2"), r("b", "x", "3")]}}, r("c", "y", "1"), r("d", "me", "1")]
    assert [c["id"] for c in reply.unanswered_ig(cs, "me")] == ["b", "c"]


def test_banned_reply_goes_back(monkeypatch, net):
    ups = []
    monkeypatch.setattr(reply, "q_query", lambda *a, **k: [row(text="저도 아직 공부를 계속하고 있습니다.")])
    monkeypatch.setattr(reply, "q_update", lambda pid, st, log: ups.append(st))
    reply.post_ready()
    assert ups == ["대기"] and not net


def test_supplement_posts_once_more(monkeypatch, net):
    ups = []
    r = row(cid="9"); r["properties"]["로그"] = {"rich_text": [{"plain_text": "[12/29] 보충 답글 · 근거 F1"}]}
    monkeypatch.setattr(reply, "q_query", lambda *a, **k: [r])
    monkeypatch.setattr(reply, "q_update", lambda pid, st, log: ups.append((st, log)))
    mine = [{"username": "crossing_today"}]
    monkeypatch.setattr(reply, "_paged", lambda *a, **k: mine)
    assert reply.post_ready() == 1 and "근거 F1" in ups[0][1]
    mine.append({"username": "crossing_today"})
    assert reply.post_ready() == 0 and ups[-1][0] == "완료"


def test_source_kept_in_log(monkeypatch, net):
    ups = []
    r = row(cid="8"); r["properties"]["로그"] = {"rich_text": [{"plain_text": "[12/29 17:00] 답글 작성 · 출처: F6"}]}
    monkeypatch.setattr(reply, "q_query", lambda *a, **k: [r])
    monkeypatch.setattr(reply, "q_update", lambda pid, st, log: ups.append(log))
    monkeypatch.setattr(reply, "_paged", lambda *a, **k: [])
    assert reply.post_ready() == 1 and "출처: F6" in ups[0] and ups[0].startswith("게시 ")
