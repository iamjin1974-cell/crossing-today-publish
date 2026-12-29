import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import publish as P
import reply as R


def test_topic_by_content(monkeypatch):
    monkeypatch.delenv("THREADS_TOPIC_STOCK", raising=False)
    assert P.pick_topic("손절 28개 조합 모두 손실\n(백테스트 기록)") == "주식"
    assert P.pick_topic("AI 규칙 3주 성적표. 27번 사고팔았다. 가상 장부 기록") == "주식"
    assert P.pick_topic("미국 소울 가수를 만들었다. 목소리는 수노가 낸다. AI로.") == "음악"
    assert P.pick_topic("AI한테 맡길 일 하나") == "AI"
    assert P.pick_topic("쉬는 날의 산책") == "일상"
    assert P.th_text_params("영웅문 수식 세 줄")["topic_tag"] == "주식"


def test_stock_topic_can_change(monkeypatch):
    monkeypatch.setenv("THREADS_TOPIC_STOCK", "주식투자")
    assert P.pick_topic("백테스트") == "주식투자"


def _row(log):
    t = lambda s: {"rich_text": [{"plain_text": s}]}
    return {"id": "r", "properties": {"답글": t("결과입니다"), "댓글ID": t("c1"), "로그": t(log),
                                      "플랫폼": {"select": {"name": "TH"}}, "게시물": {"url": "u"}}}


def _run(monkeypatch, log, mine):
    posted, upd = [], []
    monkeypatch.setattr(R, "q_query", lambda *a, **k: [_row(log)])
    monkeypatch.setattr(R, "q_update", lambda i, s, m: upd.append((s, m)))
    monkeypatch.setattr(R, "_mine_strict", lambda p, c, need=1: mine >= need)
    monkeypatch.setattr(R, "post_reply", lambda p, c, t: posted.append(t) or "url")
    R.post_ready()
    return posted, upd


def test_result_reply_once(monkeypatch):
    assert len(_run(monkeypatch, "시험 결과 답글 · 출처 F22 · 보충 답글", 2)[0]) == 1
    posted, upd = _run(monkeypatch, "시험 결과 답글 · 출처 F22", 3)
    assert not posted and upd[0][0] == "완료"
    assert not _run(monkeypatch, "보충 답글", 2)[0]
    assert not _run(monkeypatch, "", 1)[0]
