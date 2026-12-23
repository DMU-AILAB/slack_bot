"""인공지능-소식 답변 (상세구현명세서 8.2): 이슈 요약형(군집화)과 주제 검색형. 요약 본체는 src/news/summary.py."""
import hashlib
import logging
import re
import threading
import time
from collections import Counter
from datetime import date, datetime
from types import SimpleNamespace as NS

import numpy as np
from bs4 import BeautifulSoup

from src import config, model_gate, slack_io
from src.common.text import KST, brief, clip, escape_slack, kst_today, tidy_punct
from src.news import cluster as cl
from src.news import summary as sm
from src.news.window import NewsQuery, analyze
from src.rag import indexer, state
from src.rag.store import get_store, memo
from src.sources import web

log = logging.getLogger(__name__)
_fmt_day = sm.day_label


def library_info(min_per_day: int = 5) -> NS:
    """저장된 기사 전체를 한 번 읽어 답변 보조 정보를 만든다. 질문 하나에 한 번만 부른다.
    first: 수집이 본격적으로 시작된 날(하루 min_per_day건 이상 쌓인 첫날)의 0시. 처음에 섞여 든 오래된 기사 몇 건은 기준으로 삼지 않는다.
    last_by_source: 매체별 마지막 기사 시각(수집이 멈춘 매체가 보이도록). last: 전체 마지막 기사 시각."""
    return memo(get_store("news"), "news", f"library_info:{min_per_day}", lambda st: _library_info(st, min_per_day))


def _library_info(store, min_per_day: int) -> NS:
    metas = store.get(include=["metadatas"])["metadatas"] or []
    last_by_source: dict[str, int] = {}
    per_day: Counter = Counter()
    for m in metas:
        e = int(m.get("published_epoch", 0) or 0)
        src = m.get("source_name", "")
        last_by_source[src] = max(last_by_source.get(src, 0), e)
        if e:
            per_day[datetime.fromtimestamp(e, KST).date()] += 1
    days = sorted(d for d, n in per_day.items() if n >= min_per_day)
    first = int(datetime.combine(days[0], datetime.min.time(), KST).timestamp()) if days else 0
    return NS(first=first, last_by_source=last_by_source, last=max(last_by_source.values(), default=0))


STALE_DAYS = 3      # 주말(금 저녁~월 아침)에 쉬는 매체를 '끊김'으로 보지 않도록 3일


def _footer(nq: NewsQuery, lib: NS | None = None) -> str:
    """근거 기간, 매체 수, 수집이 멈춘 것으로 보이는 매체(마지막 기사가 STALE_DAYS일보다 오래됨)만 이름을 적는다."""
    lib = lib or library_info()
    t = state.last_refresh("news")
    stale = sorted((s, e) for s, e in lib.last_by_source.items() if s and e and lib.last - e > STALE_DAYS * 86400)
    tail = (" · 기사가 끊긴 매체 " + ", ".join(f"{s}({_fmt_day(e)}까지)" for s, e in stale)) if stale else ""
    return (f"_📚 근거 기간 {nq.since:%m/%d}~{nq.until:%m/%d} · 마지막 갱신 {t.strftime('%m/%d %H:%M') if t else '확인 불가'}"
            f" · 매체 {len(lib.last_by_source)}곳{tail}_")


# ---------------------------------------------------------------- 기사 본문 발췌
def article_excerpt(url: str, limit: int = 600) -> str:
    key = hashlib.sha1(url.encode()).hexdigest()       # URL 끝부분만 쓰면 끝이 같은 두 기사가 같은 캐시를 쓸 수 있다
    hit = web.cache_get("articles", key)
    if hit is not None:
        return hit.get("text", "")
    html_str = web.fetch_html(url)
    text = ""
    if html_str:
        soup = BeautifulSoup(html_str, "html.parser")
        node = soup.select_one("#article-view-content-div") or soup.find("article") or soup
        paras = [p.get_text(" ", strip=True) for p in node.find_all("p")]
        text = " ".join(p for p in paras if len(p) > 30)[:limit]
    web.cache_put("articles", key, {"text": text})
    return text


def newest_press_article(members: list[int], metas: list[dict]) -> dict | None:
    """이슈에 속한 기사 중 가장 최신 언론 기사. 없으면(GeekNews 글뿐) None."""
    press = [metas[i] for i in members if sm.is_press(metas[i])]
    return max(press, key=lambda m: int(m.get("published_epoch", 0))) if press else None


def link_article(c, metas: list[dict]) -> dict | None:
    """정기 게시 링크: 묶음 중심에 가장 가까운 언론 기사(제목·요약과 같은 사건을 가리키게). 중심 순서가 없으면 가장 최신 언론 기사."""
    if c.central:
        return next((metas[i] for i in c.central if sm.is_press(metas[i])), None)
    return newest_press_article(c.members, metas)


def eta_text(total: int, need: int, done: int) -> str:
    """'이슈 3개 중 2개를 새로 요약하는 중(1/2) · 남은 시간 약 5분' + 알림 안내."""
    left = (need - done) * sm.seconds_per_summary()
    mins = max(1, round(left / 60))
    return (f"중요한 이슈 {total}개 중 {need}개는 저장된 요약이 없어 새로 요약하는 중입니다 ({done + 1}/{need}).\n"
            f"남은 시간은 약 {mins}분으로 예상합니다. {slack_io.MSG_NOTIFY_HINT}")


def render_issues(top: list, metas: list[dict], digest: bool = False) -> tuple[list[str], list[dict]]:
    """순위가 매겨진 군집들을 (요약 + 링크) 문단으로 만든다. 소식 질문 답과 정기 게시(digest=True)가 함께 쓴다.

    질문 답: 굵은 제목 / 요약 / '기사 N건 · 매체 M곳'(묶음 전체 기준)과 기사 제목 링크 최대 3개를 줄 나눔. 본문 읽기는 NEWS_BODY_FETCH_MAX건·NEWS_FETCH_BUDGET_SEC초.
    정기 게시: 요약 문장 자체를 묶음 중심에 가까운 언론 기사 링크로(GeekNews 글뿐이면 링크 없음), 기사 수 표시 없음.
      본문 읽기는 DIGEST_BODY_FETCH_MAX건·DIGEST_FETCH_BUDGET_SEC초, 앞쪽 DIGEST_MODEL_ISSUES개만 모델로 요약하고 나머지는 기사 첫 문장."""
    fetch_max = config.DIGEST_BODY_FETCH_MAX if digest else config.NEWS_BODY_FETCH_MAX
    deadline = time.monotonic() + (config.DIGEST_FETCH_BUDGET_SEC if digest else config.NEWS_FETCH_BUDGET_SEC)
    max_model = config.DIGEST_MODEL_ISSUES if digest else None
    fetched, blocks, shown, groups = 0, [], [], []
    for c in top:
        items = []
        for i in cl.pick_representatives(c, metas):
            m = metas[i]
            excerpt = tidy_punct(m.get("summary", ""))
            if not excerpt and fetched < fetch_max and time.monotonic() < deadline:     # 사이트의 요청 간격 때문에 시간 예산도 둔다
                excerpt, fetched = article_excerpt(m["url"]), fetched + 1
            items.append({**m, "excerpt": sm.strip_byline(excerpt)[:600]})
        groups.append(items)
    # 질문 답: 저장된 요약이 없는 이슈 수로 예상 시간을 진행 표시에 건다(NAS에서 이슈 하나 2~3분). 정기 게시는 기다리는 사람이 없다
    todo = [] if digest else [r for r, items in enumerate(groups, 1) if sm.cached_summary(items) is None]
    for rank, (c, items) in enumerate(zip(top, groups), 1):
        if max_model is not None and rank > max_model:
            title, summary = sm.short_headline(items[0]["title"]), sm.plain_tone(sm.article_sentence(items))
        else:
            if rank in todo:
                model_gate.announce(eta_text(len(top), len(todo), todo.index(rank)))
            title, summary = sm.summarize_cluster(items)
        if digest:
            text = (escape_slack(summary) or escape_slack(items[0]["title"])).replace("|", "/")
            target = link_article(c, metas)
            blocks.append(f"{rank}. *{escape_slack(title)}*\n   " + (f"<{target['url']}|{text}>" if target else text))
        else:
            # 제목 / 요약 / 집계·링크를 줄을 나눠(한 줄에 모두 이으면 슬랙에서 길게 감겨 읽기 어려웠다). 매체 수는 묶음 전체 기준
            links = " · ".join(f"<{it['url']}|{escape_slack(clip(it['title'], 40))}>" for it in items[:3])
            blocks.append(f"{rank}. *{escape_slack(title)}*\n   {escape_slack(summary)}\n   _기사 {c.n_articles}건 · 매체 {c.n_sources}곳_ · {links}")
        shown += [{"id": it["url"], "title": it["title"], "url": it["url"]} for it in items[:3]]
    return blocks, shown


_ISSUE_CACHE: dict[tuple, tuple[float, str, list[dict]]] = {}
ISSUE_CACHE_TTL_SEC = 20 * 60
ISSUE_CACHE_MAX = 16


def answer_issues(nq: NewsQuery, lib: NS | None = None) -> tuple[str, list[dict]]:
    """이슈 요약은 모델을 여러 번 불러 15~70초가 걸리고 봇은 한 번에 한 질문만 처리하므로, 같은 기간·개수의 답은 자료가 갱신되기 전까지 잠시 재사용한다."""
    t = state.last_refresh("news")
    key = (nq.since.date(), nq.until.date(), nq.top_n, t.timestamp() if t else 0)
    # 미리 만들기(백그라운드)가 같은 답을 만드는 중이면 따로 또 만들지 않고 끝나기를 기다렸다가 그 답을 쓴다
    # (두 작업이 모델을 번갈아 쓰면 둘 다 두 배로 오래 걸렸다: 재시작 직후 질문이 약 5분)
    lock = _key_lock(key)
    if lock.locked():                                       # 진행 표시가 '정리하는 중…'에 몇 분씩 멈춰 보이지 않게
        model_gate.announce(f"같은 기간의 이슈 요약을 지금 만들고 있습니다. 끝나는 대로 바로 드릴게요. {slack_io.MSG_NOTIFY_HINT}")
    with lock:
        hit = _ISSUE_CACHE.get(key)
        if hit and time.time() - hit[0] < ISSUE_CACHE_TTL_SEC:
            return hit[1], hit[2]
        text, shown = _compute_issues(nq, lib)
        if shown:
            if len(_ISSUE_CACHE) >= ISSUE_CACHE_MAX:
                _ISSUE_CACHE.pop(min(_ISSUE_CACHE, key=lambda k: _ISSUE_CACHE[k][0]))
            _ISSUE_CACHE[key] = (time.time(), text, shown)
        return text, shown


_KEY_LOCKS: dict[tuple, threading.Lock] = {}
_KEY_LOCKS_GUARD = threading.Lock()


def _key_lock(key: tuple) -> threading.Lock:
    with _KEY_LOCKS_GUARD:
        if len(_KEY_LOCKS) > ISSUE_CACHE_MAX * 2:          # 쓰지 않는(잠기지 않은) 잠금은 정리
            for k in [k for k, lk in _KEY_LOCKS.items() if not lk.locked()]:
                del _KEY_LOCKS[k]
        return _KEY_LOCKS.setdefault(key, threading.Lock())


def _compute_issues(nq: NewsQuery, lib: NS | None = None) -> tuple[str, list[dict]]:
    store = get_store("news")
    where = {"$and": [{"published_epoch": {"$gte": int(nq.since.timestamp())}},
                      {"published_epoch": {"$lte": int(nq.until.timestamp())}}, {"ai_related": True}]}
    got = store.get(where=where, include=["embeddings", "metadatas", "documents"])
    metas, emb = got["metadatas"], got["embeddings"]
    if metas is None or len(metas) == 0:
        lib = lib or library_info()
        hint = f" 가장 최근 기사는 {_fmt_day(lib.last)}입니다. '최근 3일 이슈'나 '이번 주 소식'으로 물어보세요." if lib.last else ""
        return f"{nq.label} 기간({nq.since:%m/%d}~{nq.until:%m/%d})의 기사를 자료에서 찾지 못했습니다.{hint}\n{_footer(nq, lib)}", []
    keep = [i for i, m in enumerate(metas) if indexer.is_news_title(m.get("title", ""))]      # 만평·서평 같은 고정 코너는 이슈에서 뺀다
    metas, emb = [metas[i] for i in keep], np.array(emb)[keep]
    if not keep:
        return f"{nq.label} 기간의 기사를 자료에서 찾지 못했습니다.\n{_footer(nq, lib)}", []
    top = cl.ranked_events(metas, emb)[:nq.top_n]        # 정기 게시와 같은 기준: 사건 갈래별 매체 수 → 기사 수 → 최신

    blocks, shown = render_issues(top, metas)
    head = f"*{nq.label} 중요한 이슈 {len(top)}가지*  (선정 기준: 함께 다룬 매체 수 · 기사 수 · 최신)"
    return "\n\n".join([head, *blocks, _footer(nq, lib)]), shown


# ---------------------------------------------------------------- 주제 검색형
def _topic_match(topic: str, meta: dict, dist: float) -> bool:
    """의미 거리가 충분히 가까우면 통과, 애매한 구간은 주제어가 제목·요약에 실제로 있어야 통과(범위 밖 주제에 '관련 소식'이 나오는 것을 막는다)."""
    if not indexer.is_news_title(meta.get("title", "")) or dist > config.NEWS_TOPIC_LOOSE:
        return False
    if dist <= config.NEWS_TOPIC_STRICT or not topic:
        return True
    text = f"{meta.get('title', '')} {meta.get('summary', '')}".lower().replace(" ", "")
    words = [w for w in re.findall(r"[0-9A-Za-z가-힣]+", topic.lower()) if len(w) >= 2]
    return any(w in text for w in words)


def answer_topic(nq: NewsQuery, lib: NS | None = None) -> tuple[str, list[dict]]:
    """주제 관련 기사 목록. 코드가 근거 기사(제목·링크·매체·날짜·설명 첫 문장)를 그대로 늘어놓고 모델은 쓰지 않는다.
    (모델에게 정리를 맡기면 인용 번호가 어긋나고 없는 항목을 지어내는 일이 있었다.)"""
    store = get_store("news")
    conds = [{"published_epoch": {"$gte": int(nq.since.timestamp())}}, {"published_epoch": {"$lte": int(nq.until.timestamp())}}]
    if nq.source:
        conds.append({"source_name": nq.source})
    flt = {"$and": conds}
    if nq.source and not nq.topic:                                      # 매체만 말했으면 그 매체의 최근 기사(최신순)
        got = store.get(where=flt, include=["metadatas"])["metadatas"] or []
        got = [m for m in got if indexer.is_news_title(m.get("title", ""))]
        got.sort(key=lambda m: -int(m.get("published_epoch", 0)))
        res = [(NS(metadata=m, page_content=""), 0.0) for m in got[:max(nq.top_n, 5)]]
        head_topic = ""
    else:
        res = store.similarity_search_with_score(nq.topic, k=config.TOP_K_NEWS, filter=flt)
        head_topic = nq.topic
    res = [(d, s) for d, s in res if _topic_match(nq.topic, d.metadata, s)]

    if not res:
        what = f"{nq.source} " if nq.source else ""
        return f"{what}'{nq.topic}' 관련 기사를 {nq.label} 자료에서 찾지 못했습니다.\n{_footer(nq, lib)}".replace("'' ", ""), []
    lines, shown = [], []
    for d, _ in res:
        m = d.metadata
        line = f"• <{m['url']}|{escape_slack(clip(m['title'], 70))}>  _({m['source_name']}, {m.get('date', '')[5:].replace('-', '/')})_"
        first = brief(tidy_punct(m.get("summary")), 110)                # 설명 첫 문장(모델 없이 원문 그대로)
        if first and first[:20] != m["title"][:20]:
            line += f"\n   {escape_slack(first)}"
        lines.append(line)
        shown.append({"id": m["url"], "title": m["title"], "url": m["url"]})
    if head_topic:
        title = f"*{nq.source + ' ' if nq.source else ''}'{nq.topic}' 관련 소식 {len(res)}건* ({nq.label}, 관련도 순)"
    else:
        title = f"*{nq.source} 최근 기사 {len(res)}건* ({nq.label}, 최신순)"
    txt = title + "\n" + "\n".join(lines) + f"\n{_footer(nq, lib)}"
    return txt, shown


def answer(question: str, today: date | None = None) -> tuple[str, list[dict]]:
    nq = analyze(question, today or kst_today())
    lib = library_info()                                  # 저장된 기사 전체는 여기서 한 번만 읽고 아래에서 함께 쓴다
    if lib.first and nq.until.timestamp() < lib.first:    # 수집을 시작하기 전 기간이면 엉뚱한 기사를 대신 보여 주지 않는다
        return (f"{nq.label} 기사는 자료에 없습니다. 수집된 기사는 {_fmt_day(lib.first)}부터입니다.\n{_footer(nq, lib)}"), []
    return answer_topic(nq, lib) if nq.kind == "topic" else answer_issues(nq, lib)
