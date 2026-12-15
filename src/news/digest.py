"""정기 소식 게시: 평일 아침 한 번, 직전 게시 이후 새로 들어온 기사를 정리해 소식 채널에 올린다.

- 본문은 '뜨거운 감자' 하나: 같은 사건을 서로 다른 언론 4곳(config.DIGEST_MIN_SOURCES) 이상이 새로 다룬 이슈만. 그중 언론 5곳(config.DIGEST_BIG_MIN_SOURCES) 이상이 다룬 것은 맨 위 '🔥🔥 엄청 뜨거운 감자'로, 나머지는 '🔥 뜨거운 감자'로. GeekNews는 개발자 커뮤니티라 매체 수에 넣지 않고 같은 이야기의 글을 '💬 개발자 커뮤니티' 링크로 붙인다(매체 수는 새 기사만으로 센다. 직전 정리 이전 24시간 기사는 함께 묶어, 같은 사건 기사가 2건 이상이면 🔄 표시에만 쓴다)(확실한 것만 보여 주므로 날마다 개수가 다르다), 함께 다룬 매체가 많은 순(매체 수 → 기사 수 → 최신)으로 최대 10개(config.DIGEST_MAX_ISSUES)
  번호를 붙여 모델이 요약한다. 겹친 이슈가 없는 날은 없다고 알린다(1건짜리로 채워 '뜨겁다'는 뜻을 흐리지 않는다).
  기사 수·매체 수는 센 값이며 객관적 중요도가 아니다.
- 나머지 기사는 올리지 않는다(스레드도 없음). 주말이 끼면 200건 가까이 되어 목록으로는 읽히지 않기 때문이다.
  대신 봇에게 묻는 방법을 안내한다. 기사는 색인과 시트에 그대로 있다.
- 수집 스크립트(Apps Script)는 시트에만 기록하고, 슬랙에 올리는 일은 이 모듈이 한다.
- 이슈 묶기·순위(src/news/cluster.py)와 요약(src/news/summary.py)은 질문에 답할 때와 같은 방식을 쓴다.
- 여러 대에서 중복 게시하지 않도록 기본은 꺼져 있다(config.DIGEST_ENABLED).
"""
import logging
import re
import threading
import time
from datetime import datetime

import numpy as np

from src import config, control, llm
from src.common import posting
from src.common.files import read_json, write_json
from src.common.posting import NotInChannel
from src.common.text import KST as day_tz, kst_now
from src.news import cluster as cl
from src.news import flow
from src.news import summary as sm
from src.rag import indexer
from src.sources import feeds
from src.rag.store import get_store

log = logging.getLogger(__name__)

WEEKDAY_KO = "월화수목금토일"
MIN_SOURCES = config.DIGEST_MIN_SOURCES  # '뜨거운 감자'로 보는 최소 매체 수(새 기사를 쓴 서로 다른 사이트). 2→3(2026-12-08, 보도자료 받아쓰기), 3→4(2026-12-15)
MAX_LOOKBACK_H = 80          # 봇이 오래 꺼져 있었어도 이 시간보다 이전 기사는 고르지 않는다(금요일 09:00 → 월요일 09:00이 72시간, 늦게 따라잡는 게시 2시간 + 여유)
RETRY_SEC = 600
CARRY_HOURS = 24             # 직전 정리 이전 이만큼의 기사도 함께 묶는다: 같은 사건의 앞선 기사가 있으면 🔄(이어지는 이슈)로 표시
# 🔄는 같은 사건의 앞선 기사(직전 정리 이전 CARRY_HOURS)가 이만큼 이상일 때만(1건은 우연히 비슷한 기사일 수 있어서).
# 지난 게시에 실제로 실렸는지는 보지 않는다(기준을 넘고도 10개 제한에 걸려 빠진 이슈가 있을 수 있다)
CARRY_MIN_EARLIER = 2
# 대형 이슈: 새 기사로 언론 DIGEST_BIG_MIN_SOURCES곳 이상이 다룬 이슈(2026-12-15: 언론 9곳 고정이라 '활발한 언론의 절반' 규칙은 늘 5곳이 되어 뺐다).
HOT2_HEADING = "*🔥🔥 엄청 뜨거운 감자*"   # 대형 이슈
HOT1_HEADING = "*🔥 뜨거운 감자*"
NO_HOT1 = "오늘은 뜨거운 감자가 없습니다."
NO_HOT2 = "오늘은 엄청 뜨거운 감자가 없습니다."
COMMUNITY_MARK = "💬"
SPACER = "\u200b"            # 빈 줄 역할(슬랙은 빈 section을 받지 않는다)


# ---------------------------------------------------------------- 상태 (중복 게시 방지)
def _state_path():
    return config.DATA_DIR / "digest_state.json"


def load_state() -> dict:
    """days: 게시를 마친 날, posted_urls: 다룬 기사, last_headline_epoch: 마지막 게시 시각."""
    st = read_json(_state_path()) or {}
    if "done" in st:                                         # 하루 여러 번 게시하던 때의 형식({날짜: [작업...]}) → 날짜 목록
        st["days"] = sorted(set(st.get("days", [])) | set(st.pop("done")))
    st.setdefault("days", [])
    st.setdefault("posted_urls", [])
    st.setdefault("last_headline_epoch", 0)
    return st


def save_state(st: dict) -> None:
    st["days"] = sorted(st.get("days", []))[-14:]                # 오래된 날짜는 정리
    st["posted_urls"] = st.get("posted_urls", [])[-1500:]       # 월요일(금~월)에는 한 번에 600건 가까이 다룬다
    write_json(_state_path(), st)


# ---------------------------------------------------------------- 게시 시각
def due(now: datetime, st: dict | None = None) -> bool:
    """오늘 올릴 때인가: 평일 DIGEST_POST_AT 이후 DIGEST_LATE_MIN분 안이고 아직 올리지 않았다."""
    st = st if st is not None else load_state()
    return (posting.in_window(now, config.DIGEST_POST_AT, config.DIGEST_WEEKDAYS, config.DIGEST_LATE_MIN)
            and now.date().isoformat() not in st["days"])


def previous_post_time(now: datetime) -> datetime:
    """직전 게시 예정 시각(월요일이면 금요일)."""
    return posting.previous_slot(now, config.DIGEST_POST_AT, config.DIGEST_WEEKDAYS)


# ---------------------------------------------------------------- 기사 읽기
def collect(since_epoch: int, until_epoch: int) -> tuple[list[dict], np.ndarray | None]:
    store = get_store("news")
    where = {"$and": [{"published_epoch": {"$gte": int(since_epoch)}}, {"published_epoch": {"$lte": int(until_epoch)}}]}
    got = store.get(where=where, include=["embeddings", "metadatas"])
    metas = got["metadatas"]
    if metas is None or len(metas) == 0:
        return [], None
    keep = [i for i, m in enumerate(metas) if indexer.is_news_title(m.get("title", ""))]
    if not keep:
        return [], None
    return [metas[i] for i in keep], np.array(got["embeddings"])[keep]


# ---------------------------------------------------------------- 메시지 만들기
FOOTER = "_※ 그 밖의 기사는 봇에게 DM으로 물어보세요. (예: `이번 주 엔비디아 소식`, `긱뉴스 최근 기사`)_"
CARRY_MARK = "🔄"
CARRY_NOTE = f"_※ {CARRY_MARK} 표시: 지난 정리에 이어 보도가 계속되는 이슈_"


def title_date(day, since_epoch: float | None) -> str:
    """제목의 날짜. 창이 하루(약 24시간)면 '12월 8일 화요일', 여러 날(월요일·쉬고 난 뒤)이면 '12월 4일(금)~7일(월)'."""
    one = f"{day.month}월 {day.day}일 {WEEKDAY_KO[day.weekday()]}요일"
    if not since_epoch:
        return one
    sd = datetime.fromtimestamp(since_epoch, day_tz).date()
    if (day - sd).days <= 1:
        return one
    end = f"{day.day}일({WEEKDAY_KO[day.weekday()]})" if sd.month == day.month else f"{day.month}월 {day.day}일({WEEKDAY_KO[day.weekday()]})"
    return f"{sd.month}월 {sd.day}일({WEEKDAY_KO[sd.weekday()]})~{end}"


def period_message(context: list[dict], emb, new_urls: set[str], day,
                   since_epoch: float | None = None) -> tuple[str | None, list[str]]:
    """그 시간대의 새 기사를 정리한다. (본문, 소화한 URL들).

    context: 오늘 기사 전체(새 기사 + 앞선 시간대 기사). 같은 사건이 시간대를 걸쳐도 한 이슈로 묶기 위해 함께 군집화한다.
    정렬은 점수가 아니라 센 값(매체 수 → 기사 수 → 최신)만 쓴다.
    """
    if not new_urls:
        return None, []
    emb = np.array(emb)
    clusters, used = [], []
    calls_left = config.DIGEST_EVENT_CHECK_MAX_CALLS
    judge = sm.same_event if config.DIGEST_EVENT_CHECK else None       # 거리로 갈라진 같은 사건을 모델 확인으로 다시 합친다(뤼튼 IPO 기사처럼)
    is_new = lambda i: context[i]["url"] in new_urls
    press = lambda i: sm.is_press(context[i])          # GeekNews(개발자 커뮤니티)는 매체 수에 넣지 않고 논평 링크로만 쓴다(2026-12-15)
    for members in cl.groups(cl.cluster_embeddings(emb)):
        new_members = [i for i in members if is_new(i)]
        if not new_members:
            continue                                    # 새 기사가 없는 이야기는 이미 앞서 다룸
        used += [context[i]["url"] for i in new_members]
        # 이야기 단위(0.35) 묶음을 사건 단위(0.25) 갈래로 나눠 갈래마다 이슈 후보로 둔다. 매체 수·요약·링크는 갈래 기준
        # (주제만 같은 다른 사건이 붙어 매체 수가 부풀거나 요약이 섞이지 않게). 앞선 기사(CARRY_HOURS)는 함께 묶기만 하고
        # 매체 수에는 넣지 않는다(2026-12-15): 새 기사만으로 매체 MIN_SOURCES곳 이상이어야 올리고, 앞선 기사가 CARRY_MIN_EARLIER건 이상이면 🔄.
        fresh_sources = lambda ms: len({context[i].get("source_name", "") for i in ms if is_new(i) and press(i)})
        parts, n = cl.event_clusters(members, context, emb, judge, calls_left, count=fresh_sources, min_sources=MIN_SOURCES)
        calls_left -= n
        for p in parts:
            fresh = [i for i in p.central if is_new(i) and press(i)]
            if not fresh:
                continue                                # 이 갈래에는 새 언론 기사가 없다
            fresh_all = [i for i in p.members if is_new(i) and press(i)]
            p.earlier = len([i for i in p.members if not is_new(i) and press(i)])
            p.n_sources = len({context[i].get("source_name", "") for i in fresh_all})   # 매체 수·기사 수·순위는 새 언론 기사만으로
            p.n_articles = len(fresh_all)
            p.newest_epoch = max(int(context[i].get("published_epoch", 0)) for i in fresh_all)
            p.central = fresh                            # 요약·링크도 새 언론 기사만(앞선 기사는 이미 지난 정리 범위)
            p.story = members                            # 같은 이야기(0.35) 묶음: 개발자 커뮤니티 글을 찾는 범위
            clusters.append(p)
    clusters.sort(key=cl.rank_key)                      # 함께 다룬 매체가 많은 이슈부터, 같으면 기사 수 → 최신
    def has_ai(c: cl.Cluster) -> bool:
        return any(context[i].get("ai_related", True) for i in c.members)

    # 뜨거운 감자: 서로 다른 매체 MIN_SOURCES곳 이상이 함께 다룬 이슈만. 한 매체 안에서만 묶인 것은 대개 '같은 사건'이 아니라 '비슷한 주제'
    # (예: GeekNews의 Qwen4 공개 글과 Qwen4 한국어 실험 글, AI TIMES의 딥시크·오픈AI 각각의 안전성 기사)라서 올리지 않는다.
    # 본문에는 앞쪽 DIGEST_MAX_ISSUES개만 싣는다(주말에 기사가 몰려도 게시물 길이가 묶이도록). AI와 무관한 글끼리의 묶음은 넣지 않는다.
    hot = [c for c in clusters if c.n_sources >= MIN_SOURCES and has_ai(c)][:config.DIGEST_MAX_ISSUES]
    n_big = sum(1 for c in hot if c.n_sources >= config.DIGEST_BIG_MIN_SOURCES)          # 매체 수 순이라 대형 이슈는 앞쪽에 모인다

    blocks, _ = flow.render_issues(hot, context, digest=True)
    carried = lambda c: c.earlier >= CARRY_MIN_EARLIER
    taken: set[int] = set()
    for k, c in enumerate(hot):
        if carried(c):
            head, _, rest = blocks[k].partition("\n")    # 앞선 정리에서도 다룬 이슈: 제목 옆에 🔄
            blocks[k] = f"{head} {CARRY_MARK}" + (f"\n{rest}" if rest else "")
        g = community_post(c, context, emb, is_new, taken)
        if g is not None:
            taken.add(g)
            m = context[g]
            blocks[k] += f"\n{COMMUNITY_MARK} 개발자 커뮤니티 · <{m['url']}|{escape_link(m.get('title', ''))}>"   # to_blocks가 기사 아래 작은 글씨(context)로

    # 제목부: '12월 8일 화요일' 한 줄(여러 날이면 '12월 4일(금)~7일(월)'). 그 아래 '🔥🔥 엄청 뜨거운 감자'(대형 이슈)와
    # '🔥 뜨거운 감자'를 차례로, 번호는 묶음마다 1부터(2026-12-15 사용자 요청).
    parts = [f"*{title_date(day, since_epoch)}*"]
    if blocks:
        if not n_big:
            parts.append(NO_HOT2)                      # 대형 이슈가 없는 날도 한 줄로 알린다(2026-12-15 사용자 요청)
        for heading, group in ((HOT2_HEADING, blocks[:n_big]), (HOT1_HEADING, blocks[n_big:])):
            if group:
                parts.append(heading)
                parts.append("\n\n".join(re.sub(r"^\d+\. ", f"{n}. ", b, count=1) for n, b in enumerate(group, 1)))
    else:
        parts.append(NO_HOT1)

    parts.append((CARRY_NOTE + "\n" if any(carried(c) for c in hot) else "") + FOOTER)   # 🔄 설명은 있을 때만, 안내 맨 윗줄에
    # used: 올리지 않은 기사(핵심 밖, 10위 밖, 1건짜리)도 '다룬 것'으로 기록해 다음 정리에서 다시 고르지 않는다
    return "\n\n".join(parts), used


def community_post(c: cl.Cluster, context: list[dict], emb, is_new, taken: set[int]) -> int | None:
    """이슈와 같은 이야기 묶음에 있는 개발자 커뮤니티(GeekNews) 글 하나. 새 글을 먼저, 그다음 이슈 중심에 가까운 순.
    한 글은 한 이슈에만 붙인다."""
    cands = [i for i in getattr(c, "story", c.members) if not sm.is_press(context[i]) and i not in taken]
    if not cands:
        return None
    v = np.asarray(emb, dtype=float)
    cen = v[c.central].mean(axis=0)
    cen = cen / max(np.linalg.norm(cen), 1e-9)
    norm = lambda i: v[i] / max(np.linalg.norm(v[i]), 1e-9)
    return max(cands, key=lambda i: (is_new(i), float(norm(i) @ cen)))


def escape_link(t: str) -> str:
    return flow.escape_slack(t).replace("|", "/")


# ---------------------------------------------------------------- 실행
SECTION_MAX_CHARS = 2900      # 슬랙 section 블록 글자 한도(3000)보다 조금 작게
MAX_BLOCKS = 48               # 메시지 하나의 블록 한도(50)보다 조금 작게


def to_blocks(text: str) -> tuple[str, list[list[dict]]]:
    """본문 텍스트를 슬랙 블록으로 바꾼다. (알림용 대체 텍스트, 메시지별 블록 목록).
    첫 줄 제목은 header 블록(크고 굵은 글씨) + 가로줄, 묶음 제목은 section 블록(묶음 사이에 빈 줄), 이슈들은 한 section 안에서 빈 줄로 띄우고,
    개발자 커뮤니티 줄이 있으면 거기서 나눠 그 이슈 아래 context 블록(작은 글씨), 맨 끝 안내(_…_)는 가로줄 아래 context 블록(작은 회색 글씨).
    일반 마크다운은 글자 크기를 바꿀 수 없어서 제목을 돋보이게 하려면 블록이 필요하다."""
    paras = [p for p in text.split("\n\n") if p.strip()]
    title = re.sub(r"\*", "", paras[0]).strip() if paras else ""
    footer = paras[-1] if len(paras) > 1 and re.fullmatch(r"_[^\n]+_(\n_[^\n]+_)*", paras[-1].strip()) else None   # 안내 줄 여러 개도 함께
    body = paras[1:-1] if footer else paras[1:]
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title[:150], "emoji": True}}, {"type": "divider"}]
    sec = lambda t: {"type": "section", "text": {"type": "mrkdwn", "text": t}}
    cur, gap = "", False                             # gap: 바로 앞이 작은 글씨 줄이면 다음 이슈 앞에 빈 줄(이슈 사이 간격을 같게)
    def flush():
        nonlocal cur
        if cur:
            blocks.append(sec(cur))
            cur = ""
    for p in body:
        if p in (HOT2_HEADING, HOT1_HEADING):        # 묶음 제목: 앞 묶음이 있으면 빈 줄 하나(모바일에서는 가로줄이 잘 안 보여서)
            flush()
            if len(blocks) > 2:
                blocks.append(sec(SPACER))
            blocks.append(sec(p))
            gap = False
            continue
        lines = p.split("\n")
        main = "\n".join(l for l in lines if not l.startswith(COMMUNITY_MARK))
        community = [l for l in lines if l.startswith(COMMUNITY_MARK)]
        if gap:
            main = f"{SPACER}\n{main}"
            gap = False
        # 이슈들은 한 section 안에서 빈 줄로 띄운다(블록마다 여백이 붙어 메시지가 길어지면 '전체 메시지 보기'로 접힌다).
        # 개발자 커뮤니티 줄이 있을 때만 거기서 나눠 그 이슈 아래 작은 글씨(context)로 붙인다.
        if cur and len(cur) + 2 + len(main) > SECTION_MAX_CHARS:
            flush()
        cur = f"{cur}\n\n{main}" if cur else main
        if community:
            flush()
            blocks += [{"type": "context", "elements": [{"type": "mrkdwn", "text": l}]} for l in community]
            gap = True
    flush()
    if footer:
        blocks.append({"type": "divider"})          # 맨 아래 안내(※)는 가로줄로 나눈다
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": line} for line in footer.strip().split("\n")]})
    messages = [blocks[i:i + MAX_BLOCKS] for i in range(0, len(blocks), MAX_BLOCKS)]
    return title, messages


class PostFailed(RuntimeError):
    """게시 도중 실패. sent는 이미 올라간 메시지 수(긴 글은 여러 메시지로 나뉜다)."""
    def __init__(self, sent: int, cause: Exception):
        super().__init__(f"{sent}개 올린 뒤 실패: {cause}")
        self.sent = sent


# 게시만 실패한 글. 다시 시도할 때 요약을 처음부터 다시 만들지 않고 이것을 올린다(같은 날만).
_pending: dict = {}


def preflight(client) -> None:
    """요약을 만들기 전에 게시할 수 있는지 확인한다(채널을 찾고, 봇이 들어가 있는지)."""
    posting.require_member(client, indexer.channel_id("news"), config.CHANNEL_NAMES["news"], "정기 게시")


def post(client, text: str, start: int = 0) -> None:
    """start번째 메시지부터 올린다(앞서 일부만 올라갔을 때 이어서). 실패하면 PostFailed(올린 수 포함)."""
    cid = indexer.channel_id("news")
    if not cid:
        raise RuntimeError("소식 채널을 찾지 못했습니다(봇이 채널에 초대되어 있는지 확인)")
    fallback, messages = to_blocks(text)
    for i, blocks in enumerate(messages[start:], start):   # text는 알림·검색에 쓰이는 대체 텍스트(블록을 못 보여 줄 때도 이것이 나온다)
        try:
            client.chat_postMessage(channel=cid, text=fallback, blocks=blocks, unfurl_links=False, unfurl_media=False)
        except Exception as e:
            raise PostFailed(i, e) from e


def build(now: datetime | None = None, state: dict | None = None) -> tuple[str | None, list[str]]:
    """(본문, 소화한 URL들). 읽기 전용(슬랙에 쓰지 않고 상태도 바꾸지 않음)."""
    now = now or kst_now()
    st = state if state is not None else load_state()
    now_epoch = now.timestamp()
    sched = previous_post_time(now).timestamp()                             # 직전 예정 시각
    last = st.get("last_headline_epoch") or 0
    # 직전 정리를 건너뛰었으면(봇이 꺼져 있었음) 마지막 게시 이후부터 따라잡는다. 이미 올린 기사는 posted로 걸러진다.
    since = max(min(sched, last) if last else sched, now_epoch - MAX_LOOKBACK_H * 3600)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    posted = set(st.get("posted_urls", []))
    context, emb = collect(min(since - CARRY_HOURS * 3600, day_start), now_epoch)
    if not context:
        return None, []
    new_urls = {m["url"] for m in context if int(m.get("published_epoch", 0)) > since and m["url"] not in posted}
    return period_message(context, emb, new_urls, now.date(), since_epoch=since)


def run_job(client=None, *, do_post: bool = True, refresh: bool = True, now: datetime | None = None,
            schedule_only: bool = False) -> str | None:
    """정기 정리를 한 번 만든다(do_post면 올리고 기록). do_post=False면 메시지만 만들어 돌려준다(상태 변경 없음)."""
    now = now or kst_now()
    day = now.date().isoformat()
    if do_post:
        preflight(client)                       # 오래 걸리는 요약 전에 게시할 수 있는지부터
        if _pending.get("day") == day:          # 게시만 실패했던 글: 다시 만들지 않고 남은 메시지부터 올린다
            log.info("정기 게시: 앞서 만든 글을 다시 올림(%d번째 메시지부터)", _pending["sent"] + 1)
            return _post_and_record(client, now, _pending["text"], _pending["used"], _pending["sent"])
    if refresh:
        if config.FEED_POLL_ENABLED:            # 봇이 RSS도 직접 읽도록 켠 경우에만: 요약 전에 모든 피드를 한 번씩 새로 읽는다
            try:
                feeds.poll_once(force=True)
            except Exception:
                log.exception("정리 직전 RSS 갱신 실패, 기존 저장분으로 진행")
        ok, msg = indexer.refresh_channel("news")
        if not ok:
            log.warning("정기 게시 전 소식 갱신 실패, 기존 인덱스로 진행: %s", msg)
    text, used = build(now, {} if schedule_only else load_state())     # 과거 시점 미리보기(--at)는 저장된 게시 기록을 무시
    if not do_post:
        return text
    return _post_and_record(client, now, text, used, 0)


def _post_and_record(client, now: datetime, text: str | None, used: list[str], start: int) -> str | None:
    day = now.date().isoformat()
    if text:
        try:
            post(client, text, start=start)
        except PostFailed as e:
            _pending.clear()
            _pending.update(day=day, text=text, used=used, sent=e.sent)
            raise
        _pending.clear()
        st = load_state()
        st["posted_urls"] = st["posted_urls"] + used
        st["last_headline_epoch"] = int(now.timestamp())
        log.info("정기 게시 완료 (%d자)", len(text))
    else:
        st = load_state()
        log.info("정기 게시 건너뜀(새 기사 없음)")
    st["days"].append(day)
    save_state(st)
    return text


def scheduler_loop(client, lock: threading.Lock, stop: threading.Event | None = None, tick: int = 30) -> None:
    """백그라운드 스레드로 돌며 게시 시각이 되면 올린다. 실패하면 RETRY_SEC 뒤에 다시 시도(늦은 허용 시간 안에서)."""
    stop = stop or threading.Event()
    last_try = -1e9
    log.info("정기 소식 게시 켜짐: 평일 %02d:%02d", *config.DIGEST_POST_AT)
    while not stop.is_set():
        try:
            if due(kst_now()) and time.monotonic() - last_try >= RETRY_SEC:
                last_try = time.monotonic()
                if not control.allows("bot_digest"):     # 제어판에서 꺼져 있으면 게시하지 않는다(늦은 허용 시간 안에 다시 켜면 그때 게시)
                    log.info("정기 게시: 제어판에서 꺼져 있어 건너뜀")
                else:
                    with lock:                  # 정기 갱신·미리 만들기와 차례로(모델 호출 자체는 model_gate가 질문과 직렬화)
                        run_job(client)
        except llm.LLMUnavailable:
            log.warning("정기 게시: 모델 서버에 연결하지 못해 %d초 뒤 다시 시도", RETRY_SEC)
        except NotInChannel as e:
            log.error("정기 게시 못 함: %s (%d초 뒤 다시 확인)", e, RETRY_SEC)
        except Exception:
            log.exception("정기 게시 실패")
        stop.wait(tick)
