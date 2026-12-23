"""이슈 요약: 같은 사건 기사 묶음 → (제목, 1~2문장 요약). 소식 질문 답과 정기 게시가 함께 쓴다.

흐름(summarize_cluster): 모델 요약 → 형식 파싱 → 근거 확인(낱말이 기사에 있는가·오타) → 약하면 한 번 더 →
그래도 약하면 기사 자신의 첫 문장으로 대체 → 제목도 기사 낱말로 확인 → 문장 끝을 한다체로.
근거 확인은 1B 모델 때 만들었지만 qwen3:1.7b도 근거 밖 표현이 22%(12/6 사흘치)라 그대로 둔다.
같은 사건인지 묻는 판정(same_event)도 여기 둔다(모델 프롬프트와 답 해석).
"""
import hashlib
import logging
import re
import time
from collections import Counter
from datetime import datetime

from src import config, llm
from src.common.text import KST, tidy_punct
from src.sources import feeds, web

log = logging.getLogger(__name__)


def day_label(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, KST).strftime("%m/%d") if epoch else "?"


SUMMARY_MIN_SUPPORT = 0.7      # 모델 요약의 낱말 중 이 비율 이상이 기사에 있어야 쓴다
TITLE_MIN_SUPPORT = 0.85       # 제목은 짧아 낱말 하나만 지어내도 눈에 띄므로 더 엄격하게


def is_press(item: dict) -> bool:
    """언론 기사인가(대체 문장을 먼저 고르고, 정기 게시 링크도 언론 기사로만). GeekNews 같은 커뮤니티 글은 링크하지 않는다."""
    return item.get("source_name") not in feeds.COMMUNITY_SOURCES

_TITLE_RE = re.compile(r"제목\s*[:：]\s*(.+)")
_SUM_RE = re.compile(r"요약\s*[:：]\s*(.+)", re.S)


def cluster_prompt(items: list[dict]) -> str:
    """같은 사건 이슈 요약용 프롬프트(모델 비교 평가와 실제 요약이 같은 문구를 쓰도록 분리)."""
    lines = [f"[{i}] {it['title']} ({it['source_name']}, {day_label(it['published_epoch'])}) {it['excerpt']}".strip()
             for i, it in enumerate(items, 1)]
    return ("<자료>\n" + "\n".join(lines) + "\n</자료>\n위 기사들은 같은 사건을 다룬다. 무슨 일이 있었는지 1~2문장으로 요약하고, 주제를 20자 안팎의 제목으로 써라.\n"
            "규칙: 기사에 적힌 사실과 표현만 써라. 기사에 없는 원인·결과·이유·전망·평가는 절대 덧붙이지 마라. 숫자와 이름은 기사에 나온 그대로 써라.\n"
            "문장은 모두 '~했다', '~한다', '~됐다'처럼 한다체(신문 기사 말투)로 끝내라. '~습니다', '~입니다'는 쓰지 마라.\n"
            "출력: 제목: ...\n요약: ...")      # 1~2문장+표현 제한: 근거 밖 낱말 24%→17%, 30% 초과 50%→17%. 말투 지정: 한다체(신문 기사 말투)로 끝내게 함(docs/최종보고서.md, 측정 스크립트는 git 기록의 evals/compare_prompts.py)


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


_HANGUL_RUN = re.compile(r"[가-힣]{4,}")
_VERB_END = ("다", "고", "며", "서", "요", "니", "면", "게", "지")


def _one_off(a: str, b: str) -> bool:
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def fix_name_typos(text: str, items: list[dict]) -> str:
    """기사 제목의 고유명사를 한 글자만 틀리게 쓴 것('퀀텀에이아이' → '퀴텀에이아이', 12/16 정기 게시)을 기사 표기로 되돌린다.
    제목에 나온 네 글자 이상 한글 낱말만 기준으로 삼고, '발표한다' 같은 활용형(어미로 끝나는 말)은 기준에서 뺀다.
    요약 쪽 낱말이 기사 어딘가에 그대로 있으면 오타가 아니므로 두지 않는다."""
    source = " ".join(f"{it.get('title', '')} {it.get('excerpt', '')}" for it in items)
    names = sorted({w for it in items for w in _HANGUL_RUN.findall(it.get("title", "")) if not w.endswith(_VERB_END)},
                   key=len, reverse=True)
    if not names:
        return text

    def repl(m: re.Match) -> str:
        tok = m[0]
        for w in names:
            head = tok[:len(w)]
            if len(w) <= len(tok) and head not in source and _one_off(head, w):
                return w + tok[len(w):]
        return tok
    return _HANGUL_RUN.sub(repl, text or "")


def grounded_summary(summary: str, items: list[dict]) -> str:
    """요약이 기사로 뒷받침되지 않거나(낱말의 30% 넘게 기사에 없음) 오타가 있으면 모델 문장을 버리고 기사 문장(article_sentence)을 쓴다.
    전체는 통과해도 둘째 문장만 따로 약하면 그 문장은 뺀다(qwen3가 첫 문장은 기사대로 쓰고 둘째 문장에 해석을 덧붙이는 일이 있었다:
    '이 취약점은 … 불안을 유발하지 않아야 한다고 설명했다' — 전체 0.81, 둘째 문장 0.67, 12/07 사흘치)."""
    summary = fix_name_typos(summary, items)
    if not summary_ok(summary, items):
        return article_sentence(items) or summary
    capped = cap_summary(summary)
    sents = re.split(r"(?<=[.!?])\s+", capped)
    kept = sents[:1] + [x for x in sents[1:] if summary_ok(x, items)]
    return " ".join(kept)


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


def summarize_cluster(items: list[dict]) -> tuple[str, str]:
    """이슈(기사 묶음) 요약. 같은 기사·같은 발췌로 만든 프롬프트면 저장해 둔 요약을 다시 쓴다(매시간 색인을 갱신해도
    묶음이 그대로인 이슈는 모델을 부르지 않는다. 질문 답·미리 만들기·정기 게시가 함께 쓴다)."""
    if hit := cached_summary(items):
        return hit
    prompt = cluster_prompt(items)
    started = time.monotonic()
    title, summary, ok = _summarize_cluster(items, prompt)
    if ok:                                                  # 모델 실패로 만든 대체 문장은 저장하지 않는다(다음에 다시 시도)
        _record_duration(time.monotonic() - started)
        web.cache_put("summaries", _prompt_key(prompt), {"title": title, "summary": summary})
        remember_by_articles(items, title, summary)
    return title, summary


def _prompt_key(prompt: str) -> str:
    return hashlib.sha1(f"{SUMMARY_CACHE_VERSION}\n{config.GEN_MODEL}\n{prompt}".encode()).hexdigest()


def cached_summary(items: list[dict]) -> tuple[str, str] | None:
    """모델 없이 낼 수 있는 요약(같은 프롬프트의 저장분, 없으면 같은 기사들이 든 묶음의 요약). 없으면 None."""
    if hit := web.cache_get("summaries", _prompt_key(cluster_prompt(items)), max_age_hours=SUMMARY_CACHE_DAYS * 24):
        return hit["title"], hit["summary"]
    return reuse_by_articles(items)


_avg_sec: float | None = None


def _record_duration(sec: float) -> None:
    """실제로 걸린 요약 시간의 이동 평균(예상 시간 안내용). 재시도까지 포함한 한 이슈의 시간."""
    global _avg_sec
    _avg_sec = sec if _avg_sec is None else 0.7 * _avg_sec + 0.3 * sec


def seconds_per_summary() -> float:
    """이슈 하나를 새로 요약하는 데 걸릴 것으로 보는 시간. 이 실행에서 잰 값이 없으면 설정값(NAS 실측 기준)."""
    return _avg_sec if _avg_sec is not None else float(config.NEWS_SUMMARY_EST_SEC)


SUMMARY_CACHE_VERSION = 1      # 요약 규칙(후처리)을 바꾸면 올려서 예전 저장분을 쓰지 않게 한다
SUMMARY_CACHE_DAYS = 30
REUSE_MIN_SHARED = 2           # 대표 기사 중 이만큼(대표가 이보다 적으면 전부) 겹치면 같은 사건으로 보고 저장된 요약을 다시 쓴다


def _article_key(url: str) -> str:
    return hashlib.sha1(f"{SUMMARY_CACHE_VERSION}\n{config.GEN_MODEL}\n{url}".encode()).hexdigest()


def remember_by_articles(items: list[dict], title: str, summary: str) -> None:
    """기사 주소마다 '이 기사가 들어간 묶음의 요약'을 적어 둔다. 기간이 다른 질문·한 시간 뒤 다시 묶은 이슈·아침 정기 게시가
    대표 기사가 조금 달라 프롬프트가 바뀌어도, 같은 기사들이면 모델을 다시 부르지 않고 이 요약을 쓴다(NAS에서 이슈당 약 42초)."""
    urls = [it["url"] for it in items if it.get("url")]
    for u in urls:
        web.cache_put("summary_by_url", _article_key(u), {"urls": urls, "title": title, "summary": summary})


def reuse_by_articles(items: list[dict]) -> tuple[str, str] | None:
    """대표 기사 중 REUSE_MIN_SHARED개(대표가 그보다 적으면 전부)가 함께 들어 있던 묶음의 요약. 여러 개면 가장 많이 겹치는 것."""
    urls = {it["url"] for it in items if it.get("url")}
    if not urls or len(urls) < len(items):                  # 주소 없는 기사가 섞이면 같은 묶음인지 알 수 없다
        return None
    need = min(REUSE_MIN_SHARED, len(urls))
    best, best_n = None, 0
    for u in urls:
        hit = web.cache_get("summary_by_url", _article_key(u), max_age_hours=SUMMARY_CACHE_DAYS * 24)
        if not hit or not hit.get("summary"):
            continue
        n = len(urls & set(hit.get("urls", [])))
        if n >= need and n > best_n:
            best, best_n = hit, n
    return (best["title"], best["summary"]) if best else None


def _summarize_cluster(items: list[dict], prompt: str) -> tuple[str, str, bool]:
    try:
        out = llm.generate(prompt, run_name="news-cluster-summary", num_predict=300)
    except llm.LLMUnavailable:
        raise
    except Exception:
        log.exception("군집 요약 실패, 기사 제목·문장으로 대체")
        return short_headline(items[0]["title"]), plain_tone(article_sentence(items)), False
    title, summary = parse_cluster_output(out, items)
    if not summary_ok(summary, items):                                  # 근거가 약하거나 오타가 있으면 한 번 더 요약시켜 본다(1B는 실행마다 출력이 달라 두 번째에 통과하는 일이 많다)
        try:
            out2 = llm.generate(prompt, run_name="news-cluster-summary-retry", num_predict=300, temperature=0.5)
            t2, s2 = parse_cluster_output(out2, items)
            score = lambda x: (not find_typos(x, items), summary_support(x, items))      # 오타 없는 쪽이 먼저, 그다음 근거 비율
            if score(s2) > score(summary):
                title, summary = t2, s2
        except llm.LLMUnavailable:
            raise
        except Exception:
            log.exception("요약 재시도 실패")
    return grounded_title(title, items), plain_tone(grounded_summary(summary, items)), True


_SAME_EVENT_FEW = (
    "예시 1\n기사 A 제목: 카카오, 오디오 인코더 2종 오픈소스 공개\n기사 B 제목: 카카오, '카나나-2 오디오 인코더' 2종 공개\n답: 같음\n\n"
    "예시 2\n기사 A 제목: 오픈AI, 매출 목표치 20% 미달\n기사 B 제목: 오픈AI, 외부 안전성 평가기관 접근 제한 논란\n답: 다름\n\n"
    "예시 3\n기사 A 제목: 구글, 제미나이 4 라이브 공개\n기사 B 제목: 제미나이 4 네온 흥행에 구글 AI 사용량 최고\n답: 다름\n\n")


def same_event_prompt(a: dict, b: dict) -> str:
    """예시 3개를 붙인 판정 프롬프트(2026-12-08 측정: 예시 없이는 소형 모델이 '네'만 답하거나 형식을 따르지 않았다)."""
    def art(m):
        desc = strip_byline(tidy_punct(m.get("summary", "")))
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
