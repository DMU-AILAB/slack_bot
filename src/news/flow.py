"""인공지능-소식 답변 (상세구현명세서 8.2): 이슈 요약형(군집화)과 주제 검색형."""
import logging
import re
import time
from collections import Counter
from datetime import date, datetime

from types import SimpleNamespace as NS

import numpy as np
from bs4 import BeautifulSoup

from src import config, llm
from src.common.text import KST, escape_slack, kst_today
from src.news import cluster as cl
from src.news.window import NewsQuery, analyze
from src.rag import indexer, state
from src.rag.store import get_store
from src.sources import feeds, web

log = logging.getLogger(__name__)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _fmt_day(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, KST).strftime("%m/%d") if epoch else "?"


def library_info(min_per_day: int = 5) -> NS:
    """저장된 기사 전체를 한 번 읽어 답변 보조 정보를 만든다. 질문 하나에 한 번만 부른다.
    first: 수집이 본격적으로 시작된 날(하루 min_per_day건 이상 쌓인 첫날)의 0시. 처음에 섞여 든 오래된 기사 몇 건은 기준으로 삼지 않는다.
    last_by_source: 매체별 마지막 기사 시각(수집이 멈춘 매체가 보이도록). last: 전체 마지막 기사 시각."""
    metas = get_store("news").get(include=["metadatas"])["metadatas"] or []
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
    key = re.sub(r"\W+", "_", url)[-80:]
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


# ---------------------------------------------------------------- 이슈 요약형
SUMMARY_MIN_SUPPORT = 0.7      # 모델 요약의 낱말 중 이 비율 이상이 기사에 있어야 쓴다
TITLE_MIN_SUPPORT = 0.85       # 제목은 짧아 낱말 하나만 지어내도 눈에 띄므로 더 엄격하게


def is_press(item: dict) -> bool:
    """언론 기사인가(대체 문장을 먼저 고르고, 정기 게시 링크도 언론 기사로만). GeekNews 같은 커뮤니티 글은 링크하지 않는다."""
    return item.get("source_name") not in feeds.COMMUNITY_SOURCES

_TITLE_RE = re.compile(r"제목\s*[:：]\s*(.+)")
_SUM_RE = re.compile(r"요약\s*[:：]\s*(.+)", re.S)


def cluster_prompt(items: list[dict]) -> str:
    """같은 사건 이슈 요약용 프롬프트(모델 비교 평가와 실제 요약이 같은 문구를 쓰도록 분리)."""
    lines = [f"[{i}] {it['title']} ({it['source_name']}, {_fmt_day(it['published_epoch'])}) {it['excerpt']}".strip()
             for i, it in enumerate(items, 1)]
    return ("<자료>\n" + "\n".join(lines) + "\n</자료>\n위 기사들은 같은 사건을 다룬다. 무슨 일이 있었는지 1~2문장으로 요약하고, 주제를 20자 안팎의 제목으로 써라.\n"
            "규칙: 기사에 적힌 사실과 표현만 써라. 기사에 없는 원인·결과·이유·전망·평가는 절대 덧붙이지 마라. 숫자와 이름은 기사에 나온 그대로 써라.\n"
            "문장은 모두 '~했다', '~한다', '~됐다'처럼 한다체(신문 기사 말투)로 끝내라. '~습니다', '~입니다'는 쓰지 마라.\n"
            "출력: 제목: ...\n요약: ...")      # 1~2문장+표현 제한: 근거 밖 낱말 24%→17%, 30% 초과 50%→17%. 말투 지정: 한다체(신문 기사 말투)로 끝내게 함(evals/compare_prompts.py)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[0-9A-Za-z가-힣]+", (text or "").lower()) if len(w) >= 2}


def _balance_quotes(text: str) -> str:
    """잘린 제목에 짝 없이 남은 여는 따옴표('“AI 기술 주권 확보와 …')를 지운다."""
    for o, c in (("“", "”"), ("‘", "’"), ("「", "」")):
        if text.count(o) > text.count(c):
            text = text.replace(o, "", text.count(o) - text.count(c))
    for q in ('"', "'"):                                  # 원본 제목부터 짝이 안 맞는 경우("AI 브라우저' 어사이드")도 정리
        if text.count(q) % 2:
            text = text.replace(q, "", 1)
    return re.sub(r"\s{2,}", " ", text).strip()


def short_headline(title: str, limit: int = 46) -> str:
    """기사 제목에서 앞부분 한 토막('...' 뒤 부연은 뺌). 길면 단어 경계에서 자른다."""
    head = _balance_quotes(re.split(r"\.{2,}|…|\s\|\s|\s-\s", title or "")[0].strip(" \"'“”‘’"))
    if len(head) <= limit:
        return head
    cut = head[:limit].rsplit(" ", 1)[0].rstrip(" ,\"'“”‘’")
    return cut + "…"


_GENERIC_TITLE_WORDS = {"ai", "인공지능", "모델", "기술", "성능", "향상", "공개", "확대", "강화", "출시", "발표", "개발", "공급", "통합", "중요성", "필요", "방안", "관련", "대한", "위한"}


def _stem(w: str) -> str:
    return re.sub(r"(에서|으로|에게|에는|와의|과의|[은는이가을를의에도와과로])$", "", w) if len(w) >= 3 else w


def grounded_title(model_title: str, items: list[dict]) -> str:
    """모델이 지은 제목(1B)은 '인공지능 모델 공급 중단 및 통합'처럼 뭉뚱그리거나 '청문회에 연설'처럼 틀리는 일이 있다.
    기사들이 함께 다루는 구체적인 낱말(기사 둘 이상의 제목에 나오는 이름·개념)이 제목에 하나도 없으면 대표 기사의 제목으로 바꾼다.
    기사가 하나뿐인 이슈는 그 기사 제목의 낱말이 들어 있으면 된다."""
    if not items:
        return model_title
    sets = [{_stem(w) for w in _words(it["title"])} - _GENERIC_TITLE_WORDS for it in items]
    cnt = Counter(w for st in sets for w in st)
    shared = {w for w, c in cnt.items() if c >= (2 if len(items) >= 2 else 1)}
    mine = {_stem(w) for w in _words(model_title)} - _GENERIC_TITLE_WORDS
    # 제목은 짧아 낱말 하나만 지어내도(예: '투자 심기찬감') 눈에 띈다. 공통 낱말이 있고, 제목 낱말의 85% 이상이 기사에 있고, 오타가 없어야 쓴다.
    if mine & shared and summary_support(model_title, items) >= TITLE_MIN_SUPPORT and not find_typos(model_title, items):
        return model_title
    return short_headline(items[0]["title"])


def summary_support(summary: str, items: list[dict]) -> float:
    """요약의 낱말 중 기사들(제목+설명)에 실제로 나오는 비율. 1B 모델이 없는 내용을 지어낼수록 낮다.
    조사·어미가 달라도('정체되어'↔'정체') 앞부분이 같으면 같은 낱말로 본다."""
    pool = set().union(*(_words(f"{it['title']} {it.get('excerpt', '')}") for it in items)) if items else set()
    mine = {w for w in _words(summary) if w not in _GENERIC_TITLE_WORDS}
    if not mine:
        return 1.0
    def seen(w: str) -> bool:
        key = w[: max(2, len(w) - 1)] if len(w) >= 3 else w
        return w in pool or any(p.startswith(key) or (len(p) >= 3 and w.startswith(p[: max(2, len(p) - 1)])) for p in pool if len(p) >= 2)
    return sum(seen(w) for w in mine) / len(mine)


def plain_tone(text: str) -> str:
    """문장 끝의 합니다체를 한다체(신문 기사 말투)로 바꾼다: 했습니다→했다, 합니다→한다, 됩니다→된다, 입니다→이다.
    1B 모델은 '한다체로 써라'는 지시를 절반쯤만 지켜서, 문장 끝만 코드로 맞춘다(내용은 바꾸지 않음)."""
    def conv(m: re.Match) -> str:
        ch = m[1]
        if ch == "습":                                   # 했습니다·있습니다·됐습니다 → 했다·있다·됐다
            return "다"
        code = ord(ch) - 0xAC00
        if 0 <= code < 11172 and code % 28 == 17:        # 받침 ㅂ: 합니다·됩니다·갑니다 → 한다·된다·간다, 입니다 → 이다
            return "이다" if ch == "입" else chr(0xAC00 + code - 17 + 4) + "다"
        return m[0]
    return re.sub(r"([가-힣])니다(?=[.!?,]|\s|$)", conv, text or "")


def cap_summary(text: str, max_sentences: int = 2, limit: int = 180) -> str:
    """요약이 기사 설명을 통째로 베낀 긴 글이 되지 않도록 최대 2문장·약 180자로 자른다(문장 경계에서)."""
    text = re.sub(r"\s+", " ", space_sentences(text)).strip()
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", text)[:max_sentences]:          # 문장 끝은 마침표·물음표·느낌표로만 본다('모델보다 단어…'의 '다'에서 자르지 않게)
        if out and len(out) + len(sent) + 1 > limit:
            break
        out = f"{out} {sent}".strip()
    if len(out) > limit:                                   # 한 문장이 너무 길면 단어 경계에서 자른다
        out = out[:limit].rsplit(" ", 1)[0].rstrip(" ,") + "…"
    return out


_TYPO_HANGUL_LATIN = re.compile(r"[가-힣]+[a-z]{2,}[A-Za-z]*")          # '미스트ral'처럼 한글 바로 뒤에 영어 소문자가 붙은 낱말('OpenAI가'처럼 영어 뒤 조사는 정상)
_TYPO_FOREIGN = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]+")          # 한자·일본어 문자


def find_typos(text: str, items: list[dict]) -> list[str]:
    """1B 모델이 자주 내는 오타를 찾는다. 기사(제목·설명)에 같은 표기가 있으면 오타로 보지 않는다."""
    source = " ".join(f"{it.get('title', '')} {it.get('excerpt', '')}" for it in items)
    found = [m for m in _TYPO_HANGUL_LATIN.findall(text or "") + _TYPO_FOREIGN.findall(text or "") if m not in source]
    if "\ufffd" in (text or ""):
        found.append("\ufffd")
    return found


_BYLINE = re.compile(r"^\s*(?:[\[(【<][^\]\)】>]{1,40}?(?:기자|특파원|에디터|리포터|=)[^\]\)】>]{0,20}[\]\)】>]\s*"
                     r"|[가-힣]{2,4}\s*(?:기자|특파원)\s*=\s*)+")


def strip_byline(text: str) -> str:
    """기사 설명 맨 앞의 기자 표기('[디지털투데이 홍길동 기자]', '(서울=연합뉴스) 홍길동 기자 =')를 떼고 문장 사이 띄어쓰기를 맞춘다."""
    return space_sentences(_BYLINE.sub("", text or "", count=1))


_GLUED_SENTENCE = re.compile(r"(?<=[가-힣][.!?])(?=[가-힣A-Za-z\"'“‘(\[])")


def space_sentences(text: str) -> str:
    """'밝혔다.양사는'처럼 마침표 뒤에 띄어쓰기가 없는 설명(일부 매체 피드)을 '밝혔다. 양사는'으로. 문장 경계를 찾을 수 있게 한다.
    한글 뒤의 마침표만 본다(3.5, U.S. 같은 숫자·영문 약어는 그대로)."""
    return _GLUED_SENTENCE.sub(" ", text or "")


def first_sentence(text: str, limit: int = 180) -> str:
    """완결된 첫 문장('…다.' 등)이 limit 이하이면 그 문장, 아니면 빈 문자열. 중간에서 잘라 말줄임을 붙이지 않는다."""
    text = re.sub(r"\s+", " ", re.sub(r"[*`_]+", "", text or "")).strip()
    m = re.match(r"(.+?[.!?])(?:\s|$)", text)
    sent = m[1].strip() if m else ""
    return sent if 10 <= len(sent) <= limit and not sent.endswith(("...", "…")) else ""


def summary_ok(summary: str, items: list[dict]) -> bool:
    """요약을 그대로 써도 되는가: 기사로 뒷받침되고(낱말 70% 이상) 오타가 없어야 한다."""
    return summary_support(summary, items) >= SUMMARY_MIN_SUPPORT and not find_typos(summary, items)


def article_sentence(items: list[dict]) -> str:
    """모델 없이 쓰는 요약: 언론 기사 설명의 완결된 첫 문장 → 없으면 GeekNews 설명 → 없으면 기사 제목. 중간에서 자르지 않는다."""
    ordered = sorted(items, key=lambda it: not is_press(it))        # 언론 기사 설명을 먼저
    for it in ordered:
        sent = first_sentence(it.get("excerpt") or "")
        if sent:
            return sent
    return short_headline(ordered[0]["title"]) if items else ""


def grounded_summary(summary: str, items: list[dict]) -> str:
    """요약이 기사로 뒷받침되지 않거나(낱말의 30% 넘게 기사에 없음) 오타가 있으면 모델 문장을 버리고 기사 문장(article_sentence)을 쓴다."""
    if summary_ok(summary, items):
        return cap_summary(summary)
    return article_sentence(items) or summary


def parse_cluster_output(out: str, items: list[dict]) -> tuple[str, str]:
    """모델 출력에서 (제목, 요약)을 뽑는다. 형식이 깨지면 대표 기사 제목·설명으로 대체한다."""
    fallback_title = items[0]["title"]
    fallback_sum = items[0]["excerpt"] or " / ".join(it["title"] for it in items[:2])
    t, s = _TITLE_RE.search(out), _SUM_RE.search(out)
    title = t[1].strip() if t else fallback_title
    summary = s[1].strip() if s else (out.strip() or fallback_sum)
    summary = re.sub(r"(?m)^\s*(제목|요약)\s*[:：].*$\n?", "", summary).strip()     # 모델이 형식 줄을 요약 안에 되풀이하는 경우 제거
    summary = re.sub(r"^(제목|요약|주제)\s*[:：]\s*", "", summary).strip() or fallback_sum
    summary = re.sub(r"^\*{2}\s*", "", summary)                       # exaone이 요약을 **로 시작하는 경우(마크다운 굵게)
    title = re.sub(r"^\*{2}\s*|\s*\*{2}$", "", title)
    return title[:60], summary[:500]


def _summarize_cluster(items: list[dict]) -> tuple[str, str]:
    try:
        out = llm.generate(cluster_prompt(items), run_name="news-cluster-summary", num_predict=300)
    except llm.LLMUnavailable:
        raise
    except Exception:
        log.exception("군집 요약 실패, 기사 제목·문장으로 대체")
        return short_headline(items[0]["title"]), plain_tone(article_sentence(items))
    title, summary = parse_cluster_output(out, items)
    if not summary_ok(summary, items):                                  # 근거가 약하거나 오타가 있으면 한 번 더 요약시켜 본다(1B는 실행마다 출력이 달라 두 번째에 통과하는 일이 많다)
        try:
            out2 = llm.generate(cluster_prompt(items), run_name="news-cluster-summary-retry", num_predict=300, temperature=0.5)
            t2, s2 = parse_cluster_output(out2, items)
            score = lambda x: (not find_typos(x, items), summary_support(x, items))      # 오타 없는 쪽이 먼저, 그다음 근거 비율
            if score(s2) > score(summary):
                title, summary = t2, s2
        except llm.LLMUnavailable:
            raise
        except Exception:
            log.exception("요약 재시도 실패")
    return grounded_title(title, items), plain_tone(grounded_summary(summary, items))


_SAME_EVENT_FEW = (
    "예시 1\n기사 A 제목: 카카오, 오디오 인코더 2종 오픈소스 공개\n기사 B 제목: 카카오, '카나나-2 오디오 인코더' 2종 공개\n답: 같음\n\n"
    "예시 2\n기사 A 제목: 오픈AI, 매출 목표치 20% 미달\n기사 B 제목: 오픈AI, 외부 안전성 평가기관 접근 제한 논란\n답: 다름\n\n"
    "예시 3\n기사 A 제목: 구글, 제미나이 4 라이브 공개\n기사 B 제목: 제미나이 4 네온 흥행에 구글 AI 사용량 최고\n답: 다름\n\n")


def same_event_prompt(a: dict, b: dict) -> str:
    """예시 3개를 붙인 판정 프롬프트(2026-12-08 측정: 예시 없이는 소형 모델이 '네'만 답하거나 형식을 따르지 않았다)."""
    def art(m):
        desc = strip_byline(m.get("summary", ""))
        return f"제목: {m.get('title', '')}\n설명: {first_sentence(desc) or desc[:150]}"
    return ("두 기사가 같은 사건(같은 발표·같은 사고·같은 보고서·같은 계약)을 다루면 '같음', "
            "주제만 비슷하거나 같은 회사의 다른 소식이면 '다름'이라고 답한다.\n\n" + _SAME_EVENT_FEW +
            f"문제\n기사 A {art(a)}\n기사 B {art(b)}\n답:")


def same_event(a: dict, b: dict) -> bool | None:
    """모델에게 두 기사가 같은 사건인지 묻는다. 모델을 쓸 수 없거나 답이 애매하면 None(합치지 않음)."""
    try:
        out = llm.generate(same_event_prompt(a, b), system=False, temperature=0.0, num_predict=8,
                           run_name="news-same-event", model=config.EVENT_CHECK_MODEL)
    except Exception as e:                                    # 모델이 꺼져 있어도 정기 게시는 거리 기준만으로 계속한다
        log.warning("같은 사건 확인 실패: %s", type(e).__name__)
        return None
    out = re.sub(r"^[\s*_`\"'#]*(?:답\s*[:：])?[\s*_`\"']*", "", out)   # 채팅 모델이 '답: **같음**', '**답: 같음**'처럼 꾸며 답하는 경우
    if out.startswith("다") or "다름" in out:
        return False
    return True if out.startswith("같") else None


def newest_press_article(members: list[int], metas: list[dict]) -> dict | None:
    """이슈에 속한 기사 중 가장 최신 언론 기사. 없으면(GeekNews 글뿐) None."""
    press = [metas[i] for i in members if is_press(metas[i])]
    return max(press, key=lambda m: int(m.get("published_epoch", 0))) if press else None


def link_article(c, metas: list[dict]) -> dict | None:
    """정기 게시 링크: 묶음 중심에 가장 가까운 언론 기사(제목·요약과 같은 사건을 가리키게). 중심 순서가 없으면 가장 최신 언론 기사."""
    if c.central:
        return next((metas[i] for i in c.central if is_press(metas[i])), None)
    return newest_press_article(c.members, metas)


def render_issues(top: list, metas: list[dict], numbered: bool = True, fetch_max: int | None = None,
                  budget_sec: float | None = None, show_meta: bool = True, link_style: str = "titles",
                  max_model: int | None = None) -> tuple[list[str], list[dict]]:
    """순위가 매겨진 군집들을 (요약 + 링크) 문단으로 만든다. 소식 질의와 정기 게시(digest)가 함께 쓴다.

    link_style: 'titles' = 요약 아래 줄에 기사 제목 링크(질문 답변) / 'inline' = 요약 문장 자체가 그 이슈의 가장 최신 언론 기사(AI TIMES·인공지능신문) 링크
    (정기 게시, 기사 제목 줄 없음, GeekNews 글은 링크하지 않음).
    max_model: 앞쪽 이 개수만 모델로 요약하고 나머지는 기사 자신의 설명 첫 문장을 쓴다(모델 시간 제한). None이면 전부 모델."""
    fetch_max = config.NEWS_BODY_FETCH_MAX if fetch_max is None else fetch_max
    deadline = time.monotonic() + (config.NEWS_FETCH_BUDGET_SEC if budget_sec is None else budget_sec)
    fetched, blocks, shown = 0, [], []
    for rank, c in enumerate(top, 1):
        items = []
        for i in cl.pick_representatives(c, metas):
            m = metas[i]
            excerpt = m.get("summary", "")
            if not excerpt and fetched < fetch_max and time.monotonic() < deadline:     # 사이트의 요청 간격 때문에 시간 예산도 둔다
                excerpt, fetched = article_excerpt(m["url"]), fetched + 1
            items.append({**m, "excerpt": strip_byline(excerpt)[:600]})
        if max_model is not None and rank > max_model:
            title, summary = short_headline(items[0]["title"]), plain_tone(article_sentence(items))
        else:
            title, summary = _summarize_cluster(items)
        srcs = ", ".join(sorted({it["source_name"] for it in items}))
        prefix = f"{rank}. " if numbered else ""
        if link_style == "inline":
            text = (escape_slack(summary) or escape_slack(items[0]["title"])).replace("|", "/")
            target = link_article(c, metas)                             # 중심에 가장 가까운(없으면 가장 최신) 언론 기사로 연결. GeekNews 글뿐이면 링크 없이
            blocks.append(f"{prefix}*{escape_slack(title)}*\n   " + (f"<{target['url']}|{text}>" if target else text))
        else:
            links = " · ".join(f"<{it['url']}|{_clip(escape_slack(it['title']), 40)}>" for it in items[:3])
            meta = f"  (기사 {c.n_articles}건 · {srcs})" if show_meta else ""      # 정기 게시는 기사 수를 표시하지 않는다
            blocks.append(f"{prefix}*{escape_slack(title)}* — {escape_slack(summary)}{meta}\n   {links}")
        shown += [{"id": it["url"], "title": it["title"], "url": it["url"]} for it in items[:3]]
    return blocks, shown


_ISSUE_CACHE: dict[tuple, tuple[float, str, list[dict]]] = {}
ISSUE_CACHE_TTL_SEC = 20 * 60
ISSUE_CACHE_MAX = 16


def answer_issues(nq: NewsQuery, lib: NS | None = None) -> tuple[str, list[dict]]:
    """이슈 요약은 모델을 여러 번 불러 15~70초가 걸리고 봇은 한 번에 한 질문만 처리하므로, 같은 기간·개수의 답은 자료가 갱신되기 전까지 잠시 재사용한다."""
    t = state.last_refresh("news")
    key = (nq.since.date(), nq.until.date(), nq.top_n, t.timestamp() if t else 0)
    hit = _ISSUE_CACHE.get(key)
    if hit and time.time() - hit[0] < ISSUE_CACHE_TTL_SEC:
        return hit[1], hit[2]
    text, shown = _compute_issues(nq, lib)
    if shown:
        if len(_ISSUE_CACHE) >= ISSUE_CACHE_MAX:
            _ISSUE_CACHE.pop(min(_ISSUE_CACHE, key=lambda k: _ISSUE_CACHE[k][0]))
        _ISSUE_CACHE[key] = (time.time(), text, shown)
    return text, shown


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
    labels = cl.cluster_embeddings(emb)
    top = cl.rank_clusters(labels, metas, time.time(), nq.top_n)

    blocks, shown = render_issues(top, metas)
    head = f"*{nq.label} 중요한 이슈 {len(top)}가지*  (선정 기준: 기사 수 · 매체 수 · 최신성)"
    return "\n\n".join([head, *blocks, _footer(nq, lib)]), shown


# ---------------------------------------------------------------- 주제 검색형
def _one_line(text: str, limit: int = 110) -> str:
    """기사 설명의 첫 문장을 한 줄로(주제 검색 목록). 모델 없이 원문 그대로 쓰고, 첫 문장이 길 때만 단어 경계에서 잘라 …을 붙인다."""
    text = re.sub(r"\s+", " ", re.sub(r"[*`_]+", "", text or "")).strip()          # 원문의 마크다운 기호가 슬랙에서 서식으로 번지지 않게
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]                          # 문장 끝은 문장부호로만('모델보다 …'의 '다'에서 자르지 않게)
    return first if len(first) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,") + "…"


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
        line = f"• <{m['url']}|{_clip(escape_slack(m['title']), 70)}>  _({m['source_name']}, {m.get('date', '')[5:].replace('-', '/')})_"
        brief = _one_line(m.get("summary") or "")
        if brief and brief[:20] != m["title"][:20]:
            line += f"\n   {escape_slack(brief)}"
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
