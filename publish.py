#!/usr/bin/env python3
"""
크로싱투데이 자동 게시 — GitHub Actions에서 실행 (v5.1: v4 + 스레드 텍스트 단문 슬롯 A/B/C + CDN 캐시 예열·재시도)

v4에서 바뀐 것 (2026-09-11 진단 → 0단계)
  1. 채널 분리 실행: CHANNELS=ig (아침 06:40 KST) / CHANNELS=threads (밤 21:00 KST) / CHANNELS=ig,reels,threads (한 번에)
     - 아침 실행은 인스타 캐러셀(+행에서 켠 경우 릴스)만, 밤 실행은 스레드만 올린다.
     - 상태 '완료'는 인스타 캐러셀 URL과 스레드 URL이 둘 다 있을 때만. 그 전까지는 '진행 중'.
  2. 릴스는 기본 OFF: 노션 행의 '릴스' 체크박스가 켜져 있고 POST_REELS=true 일 때만 게시 (같은 표지 중복 게시 중단).
  3. 스레드는 캐러셀 대신 표지 1장 + 본문 (THREADS_MEDIA=cover|carousel|none). 토픽 태그는 글 내용으로 고른다(pick_topic, 주식 글 = THREADS_TOPIC_STOCK).
  4. 인스타 해시태그 세트 자동 정리: 캡션 끝의 해시태그 줄을 떼고 발견용 기본 세트 + 원문 출처 태그(최대 3개)로 다시 붙인다.
     HASHTAG_SET 로 기본 세트 변경, HASHTAG_REWRITE=false 면 캡션 그대로.
  5. 릴스 음악 기본값: 검색어 없으면 트렌딩 첫 곡 (MUSIC_DEFAULT_QUERY 비움).
  6. (v4.1) POST_WINDOW_KST="20:00-23:59" — 게시 허용 시간대. GitHub cron 지연 대비: 슬롯 여러 개 + 창 안 첫 실행만 게시.
  7. (v5, 2026-09-29) CHANNELS=text — 스레드 '텍스트 전용' 단문 3개 (시트 열 '스레드 단문A/B/C').
     - 스레드는 텍스트만 올린 글이 이미지 글보다 도달이 2.5배, 100~200자가 최적, 하루 여러 개가 성장에 결정적 → 회차마다 단문 3개를 시간대별로 게시
     - 슬롯 창(KST, TEXT_SLOTS): A=07:00-09:30 / B=12:00-14:30 / C=17:30-20:00. 어느 cron이 돌든 '지금 열린 슬롯'만 본다.
     - 대상 행: 승인 체크 + 게시 예정일 = 오늘. 해당 슬롯 URL('단문A URL' 등)이 비어 있고 본문이 있으면 게시 → URL + '단문 로그' 기록. 상태는 건드리지 않음.
     - 수동 실행: mode=text (+ TEXT_SLOT=A|B|C 로 창 무시하고 강제, TEXT_DATE=YYYY-MM-DD 로 날짜 지정)

흐름
  1. 노션 '크로싱투데이 콘텐츠 시트'에서 승인=체크 & 상태≠완료 & (게시 예정일 비었거나 ≤ 오늘) 행을 가져온다
  2. 행의 '미디어 폴더'(예: 34_face) 아래 posts/<폴더>/slide_*.jpg, reel.mp4 를 공개 URL로 만든다 (jsDelivr 기본, Cloudinary 선택)
     경로의 한글은 퍼센트 인코딩 (Meta 페처가 비ASCII URL을 못 읽음)
  3. CHANNELS 에 든 채널만 게시. 이미 URL이 있는 채널은 건너뜀 (재실행 안전)
  4. 노션 행에 게시 URL·릴스 게시 URL·스레드 URL·음악·게시 로그 기록

환경변수 (GitHub Secrets / vars)
  NOTION_TOKEN, NOTION_DATA_SOURCE_ID
  IG_USER_ID, FB_PAGE_TOKEN (권장) / IG_ACCESS_TOKEN (대체), TH_USER_ID, TH_ACCESS_TOKEN
  CLD_CLOUD_NAME, CLD_API_KEY, CLD_API_SECRET (선택)
  GITHUB_REPOSITORY, DRY_RUN, CHANNELS, POST_REELS, POST_CAROUSEL(기본 false, v3), MAX_POSTS_PER_RUN, MEDIA_HOST(jsdelivr|raw)
  THREADS_MEDIA(cover|carousel|none), THREADS_TOPIC_STOCK
  HASHTAG_REWRITE, HASHTAG_SET, SOURCE_TAGS
  MUSIC_ENABLED, MUSIC_DEFAULT_QUERY, MUSIC_AUDIO_VOLUME, MUSIC_VIDEO_VOLUME, MUSIC_REQUIRED
"""
import glob, hashlib, json, os, re, sys, time, datetime as dt
from urllib.parse import quote
import requests

IG_HOST_IGLOGIN = "https://graph.instagram.com/v25.0"
IG_HOST_FBLOGIN = "https://graph.facebook.com/v25.0"
TH_HOST = "https://graph.threads.net/v1.0"
NOTION = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"
TIMEOUT = 60
KST = dt.timezone(dt.timedelta(hours=9))

DEFAULT_HASHTAGS = "#공감글귀 #글스타그램 #감성글 #좋은글귀 #옛글"
DEFAULT_SOURCE_TAGS = ("논어 채근담 장자 명심보감 맹자 노자 도덕경 대학 중용 공자 맹자 순자 세네카 마르쿠스아우렐리우스 에픽테토스 "
                       "몽테뉴 니체 톨스토이 도연명 소동파 이백 두보 정약용 이황 이이 박지원 테니슨 릴케 괴테 디오게네스 플루타르코스 "
                       "공자가어 근사록 소학 격몽요결 채근담 한비자 손자병법 사기")


def env(k, d=""):
    return os.environ.get(k, d).strip()


def flag(k, d="false"):
    return env(k, d).lower() in ("1", "true", "yes", "y")


DRY = flag("DRY_RUN", "false")
LOG = []


def log(m):
    LOG.append(m)
    print(m, flush=True)


class ApiError(Exception):
    pass


# 이번 실행의 채널별 결과 (레지스트리 '현재 상태' 기록용). ok: None=시도 안 함, True=전부 성공(permalink 받음), False=실패
RUN = {"ig": None, "th": None, "links": [], "issues": []}


def mark(chan, ok, link=None, err=None):
    if ok and not link:
        ok, err = False, err or f"{'인스타' if chan == 'ig' else '스레드'} permalink 못 받음"
    RUN[chan] = ok if RUN[chan] is None else (RUN[chan] and ok)
    if link:
        RUN["links"].append(link)
    if err:
        RUN["issues"].append(str(err)[:160])


def channels():
    raw = env("CHANNELS", "ig,reels,threads").lower()
    return {c.strip() for c in raw.split(",") if c.strip()}


# ---------------- Meta 공통 ----------------

def call(method, url, **params):
    if DRY:
        safe = {k: (v[:50] + "…" if isinstance(v, str) and len(v) > 50 else v) for k, v in params.items() if k != "access_token"}
        log(f"[DRY] {method} {url} {json.dumps(safe, ensure_ascii=False)}")
        return {"id": f"DRY_{int(time.time()*1000)}", "status_code": "FINISHED", "status": "FINISHED",
                "permalink": "https://example.invalid/dry-run", "audio": []}
    r = requests.get(url, params=params, timeout=TIMEOUT) if method == "GET" else requests.post(url, data=params, timeout=TIMEOUT)
    try:
        data = r.json()
    except ValueError:
        raise ApiError(f"{url} → HTTP {r.status_code}: {r.text[:300]}")
    if r.status_code >= 400 or "error" in data:
        e = data.get("error", {})
        raise ApiError(f"{e.get('message') or data} (code {e.get('code')}, sub {e.get('error_subcode')}) {e.get('error_user_msg', '')}".strip())
    return data


def wait_ready(url, token, fields="status_code,status", max_wait=600, every=15):
    if DRY:
        return
    t0 = time.time()
    while True:
        d = call("GET", url, fields=fields, access_token=token)
        st = d.get("status_code") or d.get("status")
        if st in ("FINISHED", "PUBLISHED"):
            return
        if st in ("ERROR", "EXPIRED"):
            raise ApiError(f"컨테이너 처리 실패: {json.dumps(d, ensure_ascii=False)}")
        if time.time() - t0 > max_wait:
            raise ApiError(f"컨테이너 처리 시간 초과, 마지막 상태 {st}")
        time.sleep(every)


def ig_credentials():
    """(host, token, 음악 가능 여부). FB_PAGE_TOKEN 이 있으면 Facebook 로그인 경로."""
    fb = env("FB_PAGE_TOKEN")
    if fb:
        return IG_HOST_FBLOGIN, fb, True
    return IG_HOST_IGLOGIN, env("IG_ACCESS_TOKEN"), False


def ig_carousel(host, uid, token, urls, caption):
    if not 2 <= len(urls) <= 10:
        raise ApiError(f"인스타 캐러셀은 2~10장 (현재 {len(urls)})")
    kids = []
    for i, u in enumerate(urls, 1):
        for attempt in range(3):
            try:
                kids.append(call("POST", f"{host}/{uid}/media", image_url=u, is_carousel_item="true", access_token=token)["id"])
                break
            except ApiError as e:
                if attempt == 2 or "2207052" not in str(e) and "9004" not in str(e):
                    raise
                log(f"  IG 슬라이드 {i} 미디어 가져오기 실패 — 15초 후 재시도 ({attempt+1}/3)")
                time.sleep(15)
        log(f"  IG 슬라이드 {i}/{len(urls)} 컨테이너 OK")
    c = call("POST", f"{host}/{uid}/media", media_type="CAROUSEL", children=",".join(kids), caption=caption, access_token=token)
    wait_ready(f"{host}/{c['id']}", token)
    p = call("POST", f"{host}/{uid}/media_publish", creation_id=c["id"], access_token=token)
    return call("GET", f"{host}/{p['id']}", fields="permalink", access_token=token).get("permalink")


# ---------------- 해시태그 ----------------

TAG_RE = re.compile(r"#([\w가-힣]+)")


MAX_HASHTAGS = 5  # 2025-12~ 인스타그램 게시물당 해시태그 5개 제한


def cap_hashtags(caption, limit=None):
    """캡션 전체에서 해시태그를 앞에서부터 최대 limit개(중복 제외)만 남기고 나머지는 지운다."""
    limit = int(env("MAX_HASHTAGS", str(MAX_HASHTAGS))) if limit is None else limit
    seen = []

    def keep(m):
        t = m.group(0)
        if t in seen:
            return ""
        if len(seen) < limit:
            seen.append(t)
            return t
        return ""

    out = re.sub(r"#[\w가-힣]+", keep, caption)
    lines = [re.sub(r"[ \t]{2,}", " ", l).rstrip() for l in out.split("\n")]
    while lines and lines[-1].strip() in ("", "."):
        lines.pop()
    return "\n".join(lines)


def rewrite_hashtags(caption):
    """캡션 끝의 해시태그 전용 줄을 떼어내고, 기본 세트 + 출처 태그로 다시 붙인다. 결과는 항상 해시태그 5개 이하."""
    return cap_hashtags(_rewrite_hashtags(caption))


def _rewrite_hashtags(caption):
    # v6 (2026-10-17): 동기부여 전환 — 기본은 캡션에 쓴 해시태그를 그대로 둔다. HASHTAG_MODE=rewrite 일 때만 예전 고정 세트로 교체
    if not flag("HASHTAG_REWRITE", "true") or env("HASHTAG_MODE", "caption").lower() != "rewrite":
        return caption
    base = env("HASHTAG_SET", DEFAULT_HASHTAGS).split()
    sources = set(env("SOURCE_TAGS", DEFAULT_SOURCE_TAGS).split())
    lines = caption.rstrip().split("\n")
    body, tail = [], []
    # 뒤에서부터: 해시태그만 있는 줄 / 빈 줄 / '.' 줄은 꼬리로
    i = len(lines) - 1
    while i >= 0:
        s = lines[i].strip()
        if s == "" or s == "." or (s.startswith("#") and all(t.startswith("#") for t in s.split())):
            tail.insert(0, lines[i]); i -= 1
        else:
            break
    body = lines[:i + 1]
    found = TAG_RE.findall(caption)
    keep = []
    for t in found:
        if t in sources and f"#{t}" not in base and f"#{t}" not in keep:
            keep.append(f"#{t}")
    keep = keep[:3]
    tags = " ".join(base + keep)
    new = "\n".join(body).rstrip() + "\n.\n.\n" + tags
    return new


# ---------------- 릴스 음악 ----------------

def search_audio(host, uid, token, query=None, limit=25):
    """Meta Audio API. query 없으면 트렌딩. 반환: [{audio_id,title,display_artist,duration_in_ms,...}]"""
    params = dict(audio_type="music", user_id=uid, limit=str(limit), access_token=token)
    if query:
        params["search_query"] = query
    d = call("GET", f"{host}/ig_audio", **params)
    return d.get("audio") or d.get("data") or []


def pick_audio(host, uid, token, keyword):
    """행의 '음악 키워드'로 곡 하나 고른다. 비어 있으면 MUSIC_DEFAULT_QUERY, 그것도 비면 트렌딩."""
    kw = (keyword or "").strip()
    if kw.lower().startswith("audio_id:"):
        aid = kw.split(":", 1)[1].strip()
        try:
            meta = call("GET", f"{host}/{aid}", user_id=uid, access_token=token)
            return {"audio_id": aid, "title": meta.get("title", ""), "display_artist": meta.get("display_artist", "")}
        except ApiError as e:
            log(f"  지정 audio_id 조회 실패({e}) — 검색으로 대체")
            kw = ""
    if kw.lower().startswith("artist:"):
        return pick_artist(host, uid, token, kw.split(":", 1)[1].strip())
    tries = [q for q in (kw, env("MUSIC_DEFAULT_QUERY", "")) if q] + [None]
    for q in tries:
        items = search_audio(host, uid, token, q)
        good = [a for a in items if a.get("audio_id") and int(a.get("duration_in_ms") or 0) >= 20000] or items
        if good:
            a = good[0]
            log(f"  음악 선택 ({'검색: ' + q if q else '트렌딩'}): {a.get('title')} — {a.get('display_artist')} [{a['audio_id']}]")
            return a
        log(f"  음악 검색 결과 없음 ({q})")
    return None


def _norm(t):
    return "".join((t or "").lower().split())


def artist_tracks(host, uid, token, name):
    """아티스트 이름으로 검색해 display_artist 가 그 이름인 곡만 (제목순, 20초 이상)."""
    seen, out = set(), []
    for q in (name, name.replace(" ", "")):
        for a in search_audio(host, uid, token, q, limit=50):
            if a.get("audio_id") and _norm(name) in _norm(a.get("display_artist")) and a["audio_id"] not in seen:
                if int(a.get("duration_in_ms") or 0) >= 20000:
                    seen.add(a["audio_id"]); out.append(a)
    return sorted(out, key=lambda a: a.get("title", ""))


def pick_artist(host, uid, token, name):
    """'음악 키워드' = artist:이름 — Kim 본인 곡(인스타 음원 라이브러리)만 쓴다. 날짜마다 돌아가며 한 곡.
    못 찾으면 None (트렌딩으로 대체하지 않음)."""
    tracks = artist_tracks(host, uid, token, name)
    if not tracks:
        log(f"  음악: '{name}' 곡을 인스타 라이브러리에서 못 찾음")
        return None
    a = tracks[dt.datetime.now(KST).timetuple().tm_yday % len(tracks)]
    log(f"  음악 선택 (아티스트 {name}, {len(tracks)}곡 중): {a.get('title')} — {a.get('display_artist')} [{a['audio_id']}]")
    return a


def audio_label(a):
    return f"{a.get('title', '')} — {a.get('display_artist', '')} (audio_id:{a.get('audio_id')})".strip()


def ig_reel(host, uid, token, video_url, caption, cover_url=None, audio=None):
    params = dict(media_type="REELS", video_url=video_url, caption=caption, share_to_feed="true", access_token=token)
    if cover_url:
        params["cover_url"] = cover_url
    if audio:
        params["audio_configuration"] = json.dumps({
            "audio_id": str(audio["audio_id"]),
            "audio_volume": int(env("MUSIC_AUDIO_VOLUME", "100")),
            "video_volume": int(env("MUSIC_VIDEO_VOLUME", "0")),
        })
    c = call("POST", f"{host}/{uid}/media", **params)
    log("  IG 릴스 컨테이너 생성" + (" (음악 첨부)" if audio else "") + ", 영상 처리 대기…")
    wait_ready(f"{host}/{c['id']}", token)
    p = call("POST", f"{host}/{uid}/media_publish", creation_id=c["id"], access_token=token)
    return call("GET", f"{host}/{p['id']}", fields="permalink", access_token=token).get("permalink")


# ---------------- Threads ----------------

LAST_TH_ID = None  # 방금 게시한 스레드 글 ID (th_link.first_reply 가 사용)


def th_publish(uid, token, make, max_wait=300, every=30):
    """make() 로 컨테이너를 만들고 status FINISHED 확인(30초 간격, 최대 5분) 뒤 게시.
    4279009(media cannot be found)는 게시 전 단계라 컨테이너를 새로 만들어 1회만 재시도한다 (12/27 07:11 단문A 실패).
    threads_publish 가 성공한 뒤에는 절대 다시 게시하지 않는다(중복 방지)."""
    global LAST_TH_ID
    for attempt in (1, 2):
        cid = make()
        publishing = False
        try:
            wait_ready(f"{TH_HOST}/{cid}", token, fields="status,error_message", max_wait=max_wait, every=every)
            publishing = True
            p = call("POST", f"{TH_HOST}/{uid}/threads_publish", creation_id=cid, access_token=token)
            break
        except Exception as e:
            if "4279009" in str(e):
                if attempt == 2:
                    raise
                log("  TH 컨테이너를 찾을 수 없음(4279009) — 30초 뒤 새 컨테이너로 1회 재시도")
                time.sleep(30)
                continue
            if publishing:
                raise ThreadsPublishUncertain(f"게시 결과 불확실(스레드 직접 확인 필요): {scrub(e)}")
            raise
    LAST_TH_ID = p.get("id")
    for i in range(3):
        try:
            return call("GET", f"{TH_HOST}/{p['id']}", fields="permalink", access_token=token).get("permalink")
        except Exception as e:
            if i == 2:
                raise ThreadsPublishUncertain(f"게시는 됐으나 주소 확인 실패: {scrub(e)}")
            time.sleep(30)


def th_find_recent(uid, token, text, hours=20):
    """같은 본문이 최근에 이미 올라가 있으면 (id, 주소) — 중복 게시 방지. 조회 실패는 무시."""
    try:
        d = call("GET", f"{TH_HOST}/{uid}/threads", fields="id,text,permalink,timestamp", limit=15, access_token=token)
        since = dt.datetime.now(KST) - dt.timedelta(hours=hours)
        for x in d.get("data", []):
            at = dt.datetime.strptime(x["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            if at >= since and (x.get("text") or "").strip() == text.strip() and x.get("permalink"):
                return x.get("id"), x["permalink"]
    except Exception as e:
        log(f"  TH 최근 글 확인 실패(무시): {scrub(e)}")
    return None


# (publish.yml 의 THREADS_TOPIC_TAG='독서' 줄은 이제 읽지 않는다. 주식 글 주제를 바꾸려면 아래 pick_topic 의 기본값을 고친다.)
# 12/29: 주제를 글 내용으로 고른다. 전에는 모든 글에 '독서'가 붙었다(옛 글귀 컨셉 설정). 위에서부터 먼저 맞는 것 하나.
TOPIC_RULES = [
    (re.compile(r"주식|종목|매매|매수|매도|손절|익절|단타|급등주|백테스트|키움|영웅문|트레이딩뷰|코스피|코스닥|ETF|투자|가상 장부|도구 실습 기록"), None),
    (re.compile(r"수노|노래|작곡|가사|음원|플레이리스트"), "음악"),
    (re.compile(r"(?<![A-Za-z])AI(?![A-Za-z])|인공지능|챗GPT|제미나이|클로드"), "AI"),
    (re.compile(r"독서|책을|책 한 권|읽은 책"), "독서"),
]


def pick_topic(text):
    """스레드 주제 1개. 주식 글은 THREADS_TOPIC_STOCK(기본 주식), 아무 데도 안 맞으면 '일상'."""
    for rx, tag in TOPIC_RULES:
        if rx.search(text or ""):
            return tag or env("THREADS_TOPIC_STOCK", "주식")
    return "일상"


def th_text_params(text):
    if len(text) > 500:
        raise ApiError(f"스레드 본문 500자 초과 ({len(text)}자)")
    p = {"text": text} if text else {}
    p["topic_tag"] = pick_topic(text)
    log(f"  TH 주제: {p['topic_tag']}")
    return p


def th_single_image(uid, token, url, text):
    def make():
        c = call("POST", f"{TH_HOST}/{uid}/threads", media_type="IMAGE", image_url=url, access_token=token, **th_text_params(text))
        log("  TH 표지 1장 컨테이너 OK")
        return c["id"]
    return th_publish(uid, token, make)


def th_text_only(uid, token, text):
    global LAST_TH_ID
    found = th_find_recent(uid, token, text)
    if found:
        LAST_TH_ID = found[0]
        log("  같은 본문이 이미 올라가 있음 — 다시 올리지 않음")
        return found[1]
    return th_publish(uid, token, lambda: call("POST", f"{TH_HOST}/{uid}/threads", media_type="TEXT",
                                               access_token=token, **th_text_params(text))["id"])


def th_carousel(uid, token, urls, text):
    if not 2 <= len(urls) <= 20:
        raise ApiError(f"스레드 캐러셀은 2~20장 (현재 {len(urls)})")
    kids = []
    for i, u in enumerate(urls, 1):
        kids.append(call("POST", f"{TH_HOST}/{uid}/threads", media_type="IMAGE", image_url=u, is_carousel_item="true", access_token=token)["id"])
        log(f"  TH 슬라이드 {i}/{len(urls)} 컨테이너 OK")
    for k in kids:
        wait_ready(f"{TH_HOST}/{k}", token, fields="status,error_message", max_wait=300, every=10)
    log("  TH 자식 컨테이너 전부 준비됨")
    return th_publish(uid, token, lambda: call("POST", f"{TH_HOST}/{uid}/threads", media_type="CAROUSEL", children=",".join(kids),
                                               access_token=token, **th_text_params(text))["id"])


# v7 (2026-11-15): 릴스 회차는 스레드 본글도 reel.mp4(VIDEO)로 게시한다.
#   Threads 공식 문서(posts, troubleshooting#상태조회: GET /{container-id}?fields=status,error_message → IN_PROGRESS/FINISHED/PUBLISHED/ERROR/EXPIRED, 권장 최대 5분): media_type=VIDEO + video_url(공개 URL), 컨테이너 처리 후(약 30초) threads_publish.
#   영상이 없거나 '게시 전' 단계(컨테이너 생성·처리 실패·시간 초과)에서 실패하면 기존 사진 경로로 대체한다.
#   단, threads_publish 호출 이후 결과가 불확실하면(타임아웃·permalink 실패) 사진으로 대체하지 않는다 — 이미 올라갔을 수 있어 중복 게시 위험.

class ThreadsPublishUncertain(ApiError):
    """threads_publish 호출 이후 성공 여부를 알 수 없음 → 사진 대체 금지(중복 게시 방지), 수동 확인 필요."""


# 삭제 규칙: 사진 게시(사진 회차 / 영상 실패 대체)에서는 노래·영상 속 음악을 말하는 '문장'을 통째로 지운다.
#  - 문장 = 줄바꿈, 또는 . ! ? … 뒤 공백 기준. 해시태그만 있는 줄은 검사하지 않고 보존.
#  - 아래 키워드가 하나라도 들어 있으면 그 문장 삭제. 관련 없는 문장은 원문 그대로 보존.
MUSIC_SENTENCE_RE = re.compile(
    r"노래|음악|음원|멜로디|선율|BGM|bgm|배경\s?음|플레이리스트|신곡|[이그한][ ]?곡(?![가-힣])|곡(?:을|이|은|도|에)\s")
# v7.1: '가사', '들려', '귀 기울', '들어보/주/봐' 는 음악 문맥 없이는 삭제 근거로 쓰지 않는다
#   ('가사 노동', '이야기를 들어봐요', '목소리에 귀 기울여요' 보존). 음악 문맥이 있으면 위 키워드(노래·음악·곡 등)로 이미 삭제된다.


def strip_music_sentences(text):
    """(정리된 본문, 삭제된 문장 목록). 사진 게시 전용."""
    removed, out_lines = [], []
    for ln in (text or "").replace("\r", "").split("\n"):
        s = ln.strip()
        if not s or (s.startswith("#") and all(w.startswith("#") for w in s.split())):
            out_lines.append(ln.rstrip()); continue
        parts = re.split(r"(?<=[.!?…。])\s+", ln.strip())
        keep = []
        for part in parts:
            if MUSIC_SENTENCE_RE.search(part):
                removed.append(part.strip())
            else:
                keep.append(part)
        if keep:
            out_lines.append(" ".join(keep))
        # 줄 전체가 삭제된 문장이면 빈 줄도 남기지 않음
    clean = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip()
    return clean, removed


SECRET_RE = re.compile(r"(access_token|token|secret|password|api[_-]?key|chat_id)=[^&\s\"']+|https?://\S+|Bearer\s+\S+|\b(?:TH|IG|EAA)[A-Za-z0-9_-]{20,}", re.I)


def scrub(msg, limit=160):
    """게시 로그에 남길 오류 문구에서 토큰·URL·키 같은 것을 가린다."""
    return SECRET_RE.sub("[가림]", str(msg))[:limit]


def th_video(uid, token, video_url, text):
    """reel.mp4 를 Threads VIDEO 로 게시. 게시 전 실패는 ApiError, 게시 호출 이후 불확실은 ThreadsPublishUncertain."""
    def make():
        c = call("POST", f"{TH_HOST}/{uid}/threads", media_type="VIDEO", video_url=video_url, access_token=token, **th_text_params(text))
        log("  TH 영상 컨테이너 생성, 영상 처리 대기…")
        return c["id"]
    return th_publish(uid, token, make,
                      max_wait=int(env("THREADS_VIDEO_MAX_WAIT", "300")), every=int(env("THREADS_VIDEO_POLL_EVERY", "30")))


def th_post(uid, token, urls, text, reel_url=None, notes=None):
    """reel_url 이 있으면 영상 우선(실패 시 사진 대체). notes: 게시 로그에 남길 메모 리스트."""
    notes = notes if notes is not None else []
    mode = env("THREADS_MEDIA", "cover").lower()
    if reel_url and mode != "none":
        try:
            return th_video(uid, token, reel_url, text)
        except ThreadsPublishUncertain:
            raise
        except Exception as e:
            log(f"  TH 영상 게시 실패 → 사진으로 대체: {scrub(e)}")
            notes.append(f"Threads 영상 실패→사진 대체({scrub(e, 100)})")
    text, removed = strip_music_sentences(text)
    if removed:
        log(f"  TH 음악 문장 {len(removed)}개 제거: " + " / ".join(scrub(r, 80) for r in removed))
        notes.append("스레드 음악 문장 제거: " + " / ".join(scrub(r, 80) for r in removed))
    if mode == "none":
        return th_text_only(uid, token, text)
    if mode == "carousel":
        return th_carousel(uid, token, urls, text)
    return th_single_image(uid, token, urls[0], text)


# ---------------- 미디어 URL ----------------

def cld_upload(path, folder, public_id, rtype):
    cloud, key, secret = env("CLD_CLOUD_NAME"), env("CLD_API_KEY"), env("CLD_API_SECRET")
    params = {"timestamp": str(int(time.time())), "folder": folder, "public_id": public_id, "overwrite": "true"}
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params))
    params["signature"] = hashlib.sha1((to_sign + secret).encode()).hexdigest()
    params["api_key"] = key
    with open(path, "rb") as f:
        r = requests.post(f"https://api.cloudinary.com/v1_1/{cloud}/{rtype}/upload", data=params,
                          files={"file": (os.path.basename(path), f)}, timeout=600)
    d = r.json()
    if r.status_code >= 400 or "error" in d:
        raise ApiError(f"Cloudinary 실패 {path}: {d}")
    return d["secure_url"]


def public_url(path):
    repo = env("GITHUB_REPOSITORY")
    sha = env("GITHUB_SHA", "main")
    rel = quote(path.replace(os.sep, "/"), safe="/")
    if env("MEDIA_HOST", "jsdelivr").lower() == "raw":
        return f"https://raw.githubusercontent.com/{repo}/{sha}/{rel}"
    return f"https://cdn.jsdelivr.net/gh/{repo}@{sha}/{rel}"


def media_urls(folder):
    base = os.path.join("posts", folder)
    slides = sorted(glob.glob(os.path.join(base, "slide_*.jpg")) + glob.glob(os.path.join(base, "slide_*.jpeg")))
    reel = next(iter(glob.glob(os.path.join(base, "reel.mp4"))), None)
    if not slides:
        raise ApiError(f"posts/{folder}/slide_*.jpg 가 없음")
    use_cld = bool(env("CLD_CLOUD_NAME") and env("CLD_API_KEY") and env("CLD_API_SECRET"))
    if use_cld:
        log("  Cloudinary 업로드")
        urls = [cld_upload(p, f"crossing_today/{folder}", f"slide_{i:02d}", "image") for i, p in enumerate(slides, 1)]
        reel_url = cld_upload(reel, f"crossing_today/{folder}", "reel", "video") if reel else None
    else:
        urls = [public_url(p) for p in slides]
        reel_url = public_url(reel) if reel else None
        log(f"  공개 URL: {urls[0]}")
        if not DRY:
            # 모든 슬라이드를 미리 한 번씩 받아 CDN 캐시를 데운다. 새 커밋 직후 jsDelivr가 아직 파일을 안 가져온 상태에서
            # Meta가 슬라이드 URL을 읽으면 "Only photo or video can be accepted"(9004/2207052)로 실패한다 — 46호 9/30 실측
            for u in urls + ([reel_url] if reel_url else []):
                ok = False
                for attempt in range(4):
                    try:
                        r = requests.get(u, timeout=60, allow_redirects=True, stream=True)
                        ct = r.headers.get("content-type", "")
                        for _ in r.iter_content(65536):
                            pass
                        r.close()
                        if r.status_code == 200 and (ct.startswith("image/") or ct.startswith("video/")):
                            ok = True; break
                        log(f"  CDN 준비 안 됨({r.status_code} {ct}) {u.rsplit('/', 1)[-1]} — {8*(attempt+1)}초 후 재시도")
                    except Exception as e:
                        log(f"  CDN 확인 오류({e}) — 재시도")
                    time.sleep(8 * (attempt + 1))
                if not ok:
                    raise ApiError(f"공개 URL 확인 실패 {u}")
            log(f"  공개 URL {len(urls)}장 CDN 캐시 확인 완료")
    return urls, reel_url


# ---------------- Notion ----------------

def nh():
    return {"Authorization": f"Bearer {env('NOTION_TOKEN')}", "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"}


def rich(p):
    return "".join(t.get("plain_text", "") for t in p.get("rich_text", []))


def title(p):
    return "".join(t.get("plain_text", "") for t in p.get("title", []))


def fetch_due_rows():
    today = dt.datetime.now(KST).date().isoformat()
    body = {"filter": {"and": [
        {"property": "승인", "checkbox": {"equals": True}},
        {"property": "상태", "status": {"does_not_equal": "완료"}},
        {"or": [{"property": "게시 예정일", "date": {"is_empty": True}},
                {"property": "게시 예정일", "date": {"on_or_before": today}}]},
    ]}, "sorts": [{"property": "게시 예정일", "direction": "ascending"}]}
    r = requests.post(f"{NOTION}/data_sources/{env('NOTION_DATA_SOURCE_ID')}/query", headers=nh(), json=body, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise ApiError(f"노션 조회 실패 {r.status_code}: {r.text[:400]}")
    rows = []
    for pg in r.json().get("results", []):
        P = pg["properties"]
        rows.append({"id": pg["id"], "title": title(P.get("후킹 제목", {})), "caption": rich(P.get("캡션", {})),
                     "threads_caption": rich(P.get("스레드 캡션", {})), "folder": rich(P.get("미디어 폴더", {})),
                     "music_kw": rich(P.get("음악 키워드", {})),
                     "reel_on": bool((P.get("릴스", {}) or {}).get("checkbox")),
                     "reel_only": rich(P.get("포맷", {})).strip().startswith("릴스"),
                     "already": (P.get("게시 URL", {}) or {}).get("url"),
                     "already_reel": (P.get("릴스 게시 URL", {}) or {}).get("url"),
                     "already_th": (P.get("스레드 URL", {}) or {}).get("url")})
    return rows


def update_row(page_id, props):
    if DRY:
        log(f"[DRY] 노션 갱신 {json.dumps(props, ensure_ascii=False)[:300]}")
        return
    r = requests.patch(f"{NOTION}/pages/{page_id}", headers=nh(), json={"properties": props}, timeout=TIMEOUT)
    if r.status_code >= 400:
        log(f"  노션 갱신 실패 {r.status_code}: {r.text[:300]}")
        if "is not a property" in r.text:
            m = re.search(r"([^\s\"]+) is not a property", r.text)
            bad = m.group(1) if m else None
            props = {k: v for k, v in props.items() if k != bad}
            requests.patch(f"{NOTION}/pages/{page_id}", headers=nh(), json={"properties": props}, timeout=TIMEOUT)


def txt(s):
    return {"rich_text": [{"text": {"content": s[:1900]}}]}


# ---------------- 메인 ----------------

def publish_row(row, ch):
    log(f"▶ {row['title']}  (폴더 {row['folder']}, 채널 {','.join(sorted(ch))})")
    errors, res, notes = [], {}, []
    if not row["folder"]:
        raise ApiError("'미디어 폴더' 비어 있음")
    if not row["caption"]:
        raise ApiError("'캡션' 비어 있음")
    urls, reel_url = media_urls(row["folder"])
    ig_host, ig_tok, music_ok = ig_credentials()
    ig_uid, th_uid, th_tok = env("IG_USER_ID"), env("TH_USER_ID"), env("TH_ACCESS_TOKEN")
    caption = rewrite_hashtags(row["caption"])
    res["ig"], res["reel"], res["th"] = row["already"], row.get("already_reel"), row.get("already_th")
    # v3 (12/18): 인스타는 회차당 릴스 1개만. POST_CAROUSEL=true 로 되돌리면 예전처럼 캐러셀도 게시.
    ig_reel_only = bool(row.get("reel_only")) or not flag("POST_CAROUSEL", "false")   # 스레드 쪽 동작은 건드리지 않음
    # 12/20 수정: 릴스 전용 모드여도 reel.mp4 가 없으면(캐러셀만 만든 회차) 캐러셀로 대신 게시 — 아무것도 안 올라가는 사고 방지
    if ig_reel_only and not reel_url and not row.get("already") and not row.get("already_reel"):
        log("  인스타: reel.mp4 없음 → 캐러셀로 대신 게시(12/20 폴백)")
        ig_reel_only = False

    # ---- 인스타 캐러셀 ----
    if "ig" in ch:
        if not (ig_uid and ig_tok):
            errors.append("IG 자격증명 없음"); mark("ig", False, err="IG 자격증명 없음")
        elif row["already"]:
            log("  IG 캐러셀 이미 게시됨 — 건너뜀")
        elif ig_reel_only:
            log("  인스타: 캐러셀 게시 OFF(POST_CAROUSEL=false 또는 포맷=릴스) — 릴스만 게시")
        else:
            try:
                res["ig"] = ig_carousel(ig_host, ig_uid, ig_tok, urls, caption); log(f"  ✅ IG 캐러셀 {res['ig']}")
                mark("ig", True, res["ig"])
            except Exception as e:
                errors.append(f"IG 캐러셀: {e}"); mark("ig", False, err=f"IG 캐러셀: {e}")

    # ---- 인스타 릴스 (행 스위치 + 전역 스위치 둘 다 켜져야) ----
    if "reels" in ch and ig_uid and ig_tok:
        if row.get("already_reel"):
            log("  IG 릴스 이미 게시됨 — 건너뜀")
        elif not flag("POST_REELS", "true"):
            log("  릴스: 전역 OFF")
        elif not (row.get("reel_on") or ig_reel_only):
            log("  릴스: 행의 '릴스' 체크 없음 — 게시 안 함")
        elif not reel_url:
            log("  릴스: reel.mp4 없음")
        else:
            audio = None
            own_audio = (row.get("music_kw") or "").strip().lower() in ("none", "원곡", "영상음원")
            if own_audio:
                log("  음악: 영상에 든 음원 그대로 (Kim 곡 합침) — 라이브러리 음악 안 붙임")
            elif music_ok and flag("MUSIC_ENABLED", "true"):
                try:
                    audio = pick_audio(ig_host, ig_uid, ig_tok, row.get("music_kw"))
                except Exception as e:
                    log(f"  음악 검색 오류: {e}")
            skip = False
            if not audio and not own_audio:
                if flag("MUSIC_REQUIRED", "false"):
                    errors.append("IG 릴스: 음악을 찾지 못해 게시 보류"); skip = True
                    mark("ig", False, err="IG 릴스: 음악을 찾지 못해 게시 보류")
                else:
                    errors.append("릴스 음악: 찾지 못해 무음 게시")
            if not skip:
                try:
                    res["reel"] = ig_reel(ig_host, ig_uid, ig_tok, reel_url, caption, urls[0], audio)
                    log(f"  ✅ IG 릴스 {res['reel']}")
                    mark("ig", True, res["reel"])
                    if audio:
                        res["music"] = audio_label(audio)
                except Exception as e:
                    if audio:
                        log(f"  음악 첨부 릴스 실패({e}) → 음악 없이 재시도")
                        try:
                            res["reel"] = ig_reel(ig_host, ig_uid, ig_tok, reel_url, caption, urls[0], None)
                            log(f"  ✅ IG 릴스(무음) {res['reel']}"); errors.append(f"릴스 음악 첨부 실패: {e}")
                            mark("ig", True, res["reel"])
                        except Exception as e2:
                            errors.append(f"IG 릴스: {e2}"); mark("ig", False, err=f"IG 릴스: {e2}")
                    else:
                        errors.append(f"IG 릴스: {e}"); mark("ig", False, err=f"IG 릴스: {e}")

    # ---- 스레드 ----
    if "threads" in ch:
        if not (th_uid and th_tok):
            errors.append("Threads 자격증명 없음"); mark("th", False, err="Threads 자격증명 없음")
        elif row.get("already_th"):
            log("  Threads 이미 게시됨 — 건너뜀")
        else:
            try:
                th_reel = reel_url if (row.get("reel_on") or row.get("reel_only")) else None  # 인스타 릴스와 같은 공개 URL
                if (row.get("reel_on") or row.get("reel_only")) and not reel_url:
                    notes.append("Threads: reel.mp4 없음 → 사진 게시")
                res["th"] = th_post(th_uid, th_tok, urls, row["threads_caption"] or row["caption"][:500], th_reel, notes); log(f"  ✅ Threads {res['th']}")
                if flag("TH_LINK_REPLY", "true"):
                    import th_link; th_link.first_reply(th_uid, th_tok, row["threads_caption"] or row["caption"][:500])
                mark("th", True, res["th"])
            except Exception as e:
                errors.append(f"Threads: {e}"); mark("th", False, err=f"Threads: {e}")

    if "ig" in ch and not (res.get("ig") or res.get("reel")) and not errors:
        errors.append("인스타 게시 안 됨(릴스·캐러셀 모두 조건 불충족)")
    stamp = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    props = {"게시 로그": txt(f"[{stamp}] {'/'.join(sorted(ch))} " + ("성공" if not errors else "일부 실패: " + " | ".join(errors)) + (" | " + " | ".join(notes) if notes else "") + (" (DRY RUN)" if DRY else ""))}
    if res.get("ig") and not row["already"]:
        props["게시 URL"] = {"url": res["ig"]}
    if res.get("reel") and not row.get("already_reel"):
        props["릴스 게시 URL"] = {"url": res["reel"]}
    if res.get("music"):
        props["음악"] = txt(res["music"])
    if res.get("th") and not row.get("already_th"):
        props["스레드 URL"] = {"url": res["th"]}
    hard = [e for e in errors if not e.startswith("릴스 음악")]
    ig_done = res.get("ig") or (ig_reel_only and res.get("reel"))
    if ig_done and res.get("th") and not hard:
        props["상태"] = {"status": {"name": "완료"}}
    elif ig_done or res.get("th"):
        props["상태"] = {"status": {"name": "진행 중"}}
    update_row(row["id"], props)
    return errors


# ---------------- 스레드 단문 (텍스트 전용, v5) ----------------

DEFAULT_TEXT_SLOTS = "A=06:30-11:30,B=12:00-16:00,C=16:30-20:00"


def text_slots():
    """TEXT_SLOTS="A=07:00-09:30,B=12:00-14:30,C=17:30-20:00" → [(슬롯, 시작분, 끝분)]"""
    out = []
    for part in env("TEXT_SLOTS", DEFAULT_TEXT_SLOTS).split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, w = part.split("=", 1)
        try:
            a, b = w.split("-")
            h1, m1 = map(int, a.split(":")); h2, m2 = map(int, b.split(":"))
        except ValueError:
            log(f"  TEXT_SLOTS 형식 오류({part}) — 무시"); continue
        out.append((name.strip().upper(), h1 * 60 + m1, h2 * 60 + m2))
    return out


def current_text_slot(now):
    forced = env("TEXT_SLOT").upper()
    if forced:
        return forced, f"슬롯 {forced} 강제"
    cur = now.hour * 60 + now.minute
    for name, a, b in text_slots():
        if a <= cur <= b:
            return name, f"슬롯 {name} 창 안 ({now:%H:%M} KST)"
    return None, f"열린 단문 슬롯 없음 ({now:%H:%M} KST)"


def fetch_text_rows(day):
    body = {"filter": {"and": [
        {"property": "승인", "checkbox": {"equals": True}},
        {"property": "게시 예정일", "date": {"equals": day}},
    ]}}
    r = requests.post(f"{NOTION}/data_sources/{env('NOTION_DATA_SOURCE_ID')}/query", headers=nh(), json=body, timeout=TIMEOUT)
    if r.status_code >= 400:
        raise ApiError(f"노션 조회 실패 {r.status_code}: {r.text[:400]}")
    rows = []
    for pg in r.json().get("results", []):
        P = pg["properties"]
        rows.append({"id": pg["id"], "title": title(P.get("후킹 제목", {})),
                     "folder": rich(P.get("미디어 폴더", {})),
                     "text": {s: rich(P.get(f"스레드 단문{s}", {})) for s in "ABC"},
                     "url": {s: (P.get(f"단문{s} URL", {}) or {}).get("url") for s in "ABC"},
                     "log": rich(P.get("단문 로그", {}))})
    return rows


def clean_short_text(t):
    """해시태그·링크 제거, 3줄 이상 연속 빈 줄 정리, 500자 상한."""
    lines = []
    for ln in (t or "").replace("\r", "").split("\n"):
        s = ln.strip()
        if s.startswith("#") and all(w.startswith("#") for w in s.split()):
            continue
        s = re.sub(r"https?://\S+", "", s).rstrip()
        lines.append(s)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out[:500]


def run_text(now):
    slot, why = current_text_slot(now)
    log("  " + why)
    if not slot:
        return 0
    th_uid, th_tok = env("TH_USER_ID"), env("TH_ACCESS_TOKEN")
    if not (th_uid and th_tok):
        log("  Threads 자격증명 없음"); mark("th", False, err="Threads 자격증명 없음"); return 1
    day = env("TEXT_DATE") or now.date().isoformat()
    rows = fetch_text_rows(day)
    if not rows:
        log(f"  {day} 게시 예정 승인 행 없음. 종료."); return 0
    failed = 0
    for row in rows:
        text = clean_short_text(row["text"].get(slot))
        if row["url"].get(slot):
            log(f"  ▶ {row['title']} 단문{slot} 이미 게시됨 — 건너뜀"); continue
        if not text:
            log(f"  ▶ {row['title']} 단문{slot} 본문 비어 있음 — 건너뜀"); continue
        log(f"  ▶ {row['title']} 단문{slot} ({len(text)}자) 게시")
        stamp = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        try:
            url = th_text_only(th_uid, th_tok, text)
            log(f"  ✅ 단문{slot} {url}")
            if flag("TH_LINK_REPLY", "true"):
                import th_link; th_link.first_reply(th_uid, th_tok, text)
            mark("th", True, url)
            props = {f"단문{slot} URL": {"url": url},
                     "단문 로그": txt((row["log"] + "\n" if row["log"] else "") + f"[{stamp}] {slot} 성공" + (" (DRY RUN)" if DRY else ""))}
        except Exception as e:
            failed += 1
            log(f"  ❌ 단문{slot}: {e}")
            mark("th", False, err=f"단문{slot}: {e}")
            props = {"단문 로그": txt((row["log"] + "\n" if row["log"] else "") + f"[{stamp}] {slot} 실패: {e}")}
        update_row(row["id"], props)
        break  # 하루 한 회차만
    return 1 if failed else 0


def in_window(now):
    """POST_WINDOW_KST="20:00-23:59" 처럼 주면 그 시간대(KST) 밖에서는 게시하지 않는다.
    GitHub 예약 실행이 1.5~4시간씩 늦게 도는 일이 잦아서(34호 스레드가 새벽 1:23에 나감), 여러 개의 cron 슬롯을 두고
    창 안에 들어온 첫 실행만 게시하게 하는 장치. 비어 있으면 항상 게시."""
    w = env("POST_WINDOW_KST")
    if not w:
        return True, ""
    try:
        a, b = w.split("-")
        h1, m1 = map(int, a.split(":")); h2, m2 = map(int, b.split(":"))
    except ValueError:
        return True, f"POST_WINDOW_KST 형식 오류({w}) — 무시"
    cur = now.hour * 60 + now.minute
    ok = h1 * 60 + m1 <= cur <= h2 * 60 + m2
    return ok, f"게시 창 {w} KST, 현재 {now:%H:%M}"


def main():
    ch = channels()
    now = dt.datetime.now(KST)
    log(f"크로싱투데이 자동 게시 시작 {now:%Y-%m-%d %H:%M} KST  채널={','.join(sorted(ch))}  DRY_RUN={DRY}")
    if "text" in ch or "replies" in ch:
        rc = run_text(now) if "text" in ch else 0
        if "text" in ch:
            report_registry(f"단문{current_text_slot(now)[0] or ''}")
        try:  # v6.1: 댓글 수집·자동 답글 (reply.py) — 실패해도 게시 결과에 영향 없음
            import reply
            reply.run()
        except Exception as e:
            log(f"댓글 단계 오류(무시): {e}")
        return rc
    ok, why = in_window(now)
    if why:
        log("  " + why)
    if not ok:
        log("게시 창 밖 — 이번 실행은 건너뜀 (다음 슬롯에서 재시도)")
        return 0
    rows = fetch_due_rows()
    # 이 실행의 채널에서 아직 할 일이 있는 행만
    todo = []
    for r in rows:
        # 12/27: 릴스만 올리는 회차는 '게시 URL'이 비어 있다. 릴스가 나갔으면 인스타는 끝 — 스레드가 실패해도 다음 날 인스타를 막지 않는다
        ig_left = not r["already"] and not (r.get("already_reel") and (r.get("reel_only") or not flag("POST_CAROUSEL", "false")))
        need = ("ig" in ch and ig_left) or ("threads" in ch and not r["already_th"]) \
               or ("reels" in ch and r["reel_on"] and not r["already_reel"])
        if need:
            todo.append(r)
    if not todo:
        log("이 채널에 게시할 승인 행 없음. 종료.")
        return 0
    limit = int(env("MAX_POSTS_PER_RUN", "1"))
    failed = 0
    for row in todo[:limit]:
        try:
            errs = publish_row(row, ch)
            failed += bool([e for e in errs if not e.startswith("릴스 음악")])
        except Exception as e:
            failed += 1
            log(f"  ❌ {e}")
            for c in ("ig", "th"):
                if (c == "ig" and ch & {"ig", "reels"}) or (c == "th" and "threads" in ch):
                    mark(c, False, err=f"{row['title'][:20]}: {e}")
            update_row(row["id"], {"게시 로그": txt(f"[{dt.datetime.now(KST):%Y-%m-%d %H:%M} KST] 실패: {e}")})
    if len(todo) > limit:
        log(f"※ 승인 대기 {len(todo)-limit}건 더 있음 — 다음 실행에서 이어서 게시")
    report_registry(slot_label(ch))
    return 1 if failed else 0


def slot_label(ch):
    if ch & {"ig", "reels"} and "threads" in ch:
        return "수동(인스타+스레드)"
    if ch & {"ig", "reels"}:
        return "아침(인스타)"
    if "threads" in ch:
        return "밤(스레드)"
    return ",".join(sorted(ch))


def report_registry(slot):
    """v6.2 (2026-11-01): 게시를 시도한 실행이면 노션 레지스트리 '현재 상태' 칸을 덮어쓴다. 실패해도 게시 결과에 영향 없음."""
    if RUN["ig"] is None and RUN["th"] is None:
        return None  # 이번 실행에서 게시 시도 없음 (창 밖·대상 없음·이미 게시됨)
    if DRY:
        log("  [DRY] 레지스트리 기록 건너뜀"); return None
    try:
        import registry
        ig_host, ig_tok, _ = ig_credentials()
        ig_uid, th_uid, th_tok = env("IG_USER_ID"), env("TH_USER_ID"), env("TH_ACCESS_TOKEN")
        ig_fn = (lambda d: registry.count_ig_today(ig_host, ig_uid, ig_tok, d)) if ig_uid and ig_tok else None
        th_fn = (lambda d: registry.count_th_today(TH_HOST, th_uid, th_tok, d)) if th_uid and th_tok else None
        return registry.report_publish(slot, RUN["ig"], RUN["th"], RUN["links"][-1] if RUN["links"] else None,
                                       RUN["issues"], ig_fn, th_fn, log=log)
    except Exception as e:
        log(f"  레지스트리 단계 오류(무시): {e}")
        return None


if __name__ == "__main__":
    sys.exit(main())
