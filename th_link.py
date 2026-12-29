#!/usr/bin/env python3
"""스레드 글 → wealth-engine 블로그 유입용 '첫 답글' (v1, 2026-12-26)

- 본문에는 링크를 넣지 않는다(도달 감소). 게시 직후 내 글에 첫 답글 1개로 링크를 단다.
- 링크에는 utm_source=threads&utm_medium=social&utm_campaign=crossing 을 붙여 유입을 잰다.
- 글 주제와 맞는 블로그 글을 키워드로 고르고, 없으면 첫 화면.
- publish.py 가 게시 직후 first_reply() 를 부른다(고정 절차). 실패해도 게시 결과에는 영향 없음.
"""
import time
import requests

import publish as P

BASE = "https://wealth-engine.com"
UTM = "utm_source=threads&utm_medium=social&utm_campaign=crossing"
MARK = "wealth-engine.com"
# (경로, 키워드들) — 앞에 있을수록 우선. 점수 = 본문에 들어 있는 키워드 수
ARTICLES = [
    ("/stop-loss-gap-slippage-position-sizing/", ["갭", "미끄러", "포지션 크기", "-1R", "손절이 안"]),
    ("/paper-trading-first-tally/", ["가상투자 첫", "첫 집계", "승률 41", "-85%", "장부"]),
    ("/paper-trading-pass-criteria-12-weeks/", ["통과선", "12주", "실전 전환", "통과 기준"]),
    ("/daytrading-cost-backtest/", ["단타", "수수료", "144개", "비용"]),
    ("/high-winrate-strategies-lose-money-358-backtest/", ["358", "승률 높은", "공개 매매법"]),
    ("/claude-kiwoom-tradingview-mcp-readonly/", ["MCP", "키움", "트레이딩뷰", "TradingView", "WaveTrend", "웨이브트렌드", "조건검색", "조건식"]),
    ("/trailing-stop-setting/", ["트레일링"]),
    ("/profit-factor-payoff-ratio/", ["손익비", "수익 팩터", "PF", "손익분기"]),
    ("/mdd-maximum-drawdown/", ["MDD", "최대낙폭", "낙폭"]),
    ("/position-sizing/", ["포지션 사이징", "1% 룰", "1%룰", "종목 수"]),
    ("/backtest-overfitting/", ["과최적화", "커브 피팅", "오버피팅"]),
    ("/low-volatility-anomaly/", ["저변동", "변동성 낮은"]),
    ("/walk-forward-test/", ["워크포워드", "워크 포워드"]),
    ("/atr-stop-loss-setting/", ["ATR", "손절 설정", "손절폭"]),
    ("/vwma-volume-weighted-moving-average/", ["VWMA", "거래량 가중"]),
    ("/golden-cross-was-lowvol-effect/", ["골든크로스", "골든 크로스"]),
    ("/vwma-golden-cross-real-backtest/", ["12,361", "시그널의 진짜", "성적표"]),
    ("/lowvol-exit-rule-walkforward/", ["청산 규칙", "손절을 없"]),
    ("/backtest-vs-live-cost-gap/", ["슬리피지", "백테스트가 말하지"]),
    ("/n8n-automated-trading-system-build/", ["n8n", "무인 자동매매", "자동매매"]),
    ("/gone-letter-20261224/", ["GONE", "시장 레터"]),
]


def with_utm(path):
    return f"{BASE}{path}?{UTM}" if path else f"{BASE}/?{UTM}"


def pick_path(text):
    best, score = "", 0
    for path, kws in ARTICLES:
        s = sum(1 for k in kws if k.lower() in (text or "").lower())
        if s > score:
            best, score = path, s
    return best  # "" = 첫 화면


def reply_text(post_text):
    path = pick_path(post_text)
    if not path:  # 맞는 글이 없으면 첫 화면 — 숫자·표 얘기가 없는 글에도 어색하지 않게 문구만 일반화
        return f"관련 기록은 블로그에 모아 두었습니다 → {with_utm('')}"
    return f"전체 숫자·표는 블로그에 정리해 두었습니다 → {with_utm(path)}"


def has_link_reply(post_id, tok):
    me = P.env("TH_USERNAME", "crossing_today")
    d = P.call("GET", f"{P.TH_HOST}/{post_id}/replies", fields="id,text,username", limit="50", access_token=tok)
    return any(r.get("username") == me and MARK in (r.get("text") or "") for r in d.get("data", []))


def add_reply(uid, tok, post_id, post_text):
    """내 글(post_id)에 첫 답글 1개. 이미 있으면 건너뜀. 성공 시 permalink 반환."""
    if P.DRY:
        P.log(f"  [DRY] 링크 답글: {reply_text(post_text)}")
        return None
    if has_link_reply(post_id, tok):
        return "exists"
    text = reply_text(post_text)
    last = None
    for i in range(3):
        try:
            return P.th_publish(uid, tok, lambda: P.call("POST", f"{P.TH_HOST}/{uid}/threads", media_type="TEXT", text=text,
                                                         reply_to_id=post_id, access_token=tok)["id"], every=10)
        except P.ThreadsPublishUncertain:
            raise  # 이미 올라갔을 수 있다 — 다시 올리지 않는다
        except Exception as e:
            last = e
            time.sleep(6)
    raise last


def first_reply(uid, tok, post_text):
    """publish.py 가 게시 직후 부른다. P.LAST_TH_ID = 방금 올린 글 ID."""
    pid = getattr(P, "LAST_TH_ID", None)
    if not pid:
        return
    try:
        r = add_reply(uid, tok, pid, post_text)
        P.log(f"  🔗 블로그 링크 첫 답글: {r}")
    except Exception as e:
        P.log(f"  블로그 링크 첫 답글 실패(무시): {P.scrub(e)}")
