"""공모전 검색과 답변 조립 (상세구현명세서 8.1). 목록과 링크는 코드가 조립하고 LLM은 상세 항목 요약에만 쓴다.
한 건의 표시 규칙은 render.py, 상세 항목 본문 정리는 detail.py, 질문 분석은 query.py."""
import re
from datetime import date, timedelta

from src import config
from src.common.text import date_int, dday, escape_slack, fmt_day, kst_today
from src.contest.detail import ASPECT_LABEL, drop_title_lead, overview_text, section_text
from src.contest.query import KINDS, ContestQuery, analyze, find_title, ignored_conditions, is_broad
from src.contest.render import dedupe_words, drop_same_contests, fmt_won, prize_amount, prize_text_ok, render_item, targets_label
from src.rag import state
from src.rag.store import get_store, memo
from src.sources import web

LOW_RELEVANCE_DISTANCE = 0.55  # [측정] 코사인 거리. 이보다 멀면 "정확히 맞는 공고 없음"으로 안내
LIST_MAX = 10                  # 기간·신규 질문에서 한 번에 보여 주는 최대 건수


def open_filter(today: date) -> dict:
    """모집 중: 마감일이 있고 오늘 이후, 또는 마감일 미상이지만 최근 수집된 공고."""
    cutoff = date_int(today - timedelta(days=config.ENRICH_RECENT_DAYS))
    return {"$or": [
        {"$and": [{"has_deadline": True}, {"deadline_ts": {"$gte": date_int(today)}}]},
        {"$and": [{"has_deadline": False}, {"collected_ts": {"$gte": cutoff}}]},
    ]}


def _all_titles() -> dict[str, str]:
    return {m["activity_id"]: m["title"] for m in overview_metas()}


def overview_metas(store=None) -> list[dict]:
    """공고마다 한 건(overview 청크)의 메타데이터. 색인이 바뀔 때만 다시 읽는다(store.memo). 고치지 말고 읽기만 할 것."""
    return memo(store or get_store("contest"), "contest", "overview",
                lambda st: st.get(where={"section": "overview"}, include=["metadatas"]).get("metadatas") or [])


def int_to_date(n: int) -> date | None:
    try:
        return date(n // 10000, n // 100 % 100, n % 100) if n else None
    except ValueError:
        return None


def _item(meta: dict, today: date) -> dict:
    d = web.cache_get("contests", meta["activity_id"]) or {}
    sec = d.get("sections") or {}
    deadline = int_to_date(meta.get("deadline_ts", 0)) if meta.get("has_deadline") else None
    prize = sec.get("prize", "")
    return {
        "id": meta["activity_id"], "title": meta["title"], "url": meta["url"], "deadline": deadline,
        "start": int_to_date(meta.get("start_ts", 0)), "host": meta.get("host") or d.get("host", ""),
        "eligibility": sec.get("eligibility", ""), "prize": prize,
        # 상금(원): 시트의 링커리어 '시상 규모'(만원, 총액)를 먼저, 없으면 본문 시상 항목의 금액. 정렬·'N원 이상' 조건·목록 표시가 이 숫자를 쓴다
        "prize_won": int(meta.get("sheet_prize_man") or 0) * 10000 or prize_amount(prize) or int(d.get("prize_man") or 0) * 10000,
        "sheet_prize_won": int(meta.get("sheet_prize_man") or 0) * 10000,
        "collected_ts": meta.get("collected_ts", 0), "targets": meta.get("targets", ""),
        "benefits": meta.get("benefits", ""),
    }


# ---------------------------------------------------------------- 조건(대상·종류·팀) 거르기
_AUD_OK = {"대학생": r"대학생|대학원생|재학생|청년|제한\s*없|누구나|누구든|국민|일반|전체|무관",
           "청소년": r"청소년|중학생|고등학생|초등학생|제한\s*없|누구나|누구든|국민|전체|무관",
           "일반인": r"일반인|직장인|성인|제한\s*없|누구나|누구든|국민|일반|전체|무관"}


# 링커리어 참가 대상이 모두 이 값이면 대학생이 참가할 수 없는 공고(수집 스크립트의 BELOW_COLLEGE와 같음)
BELOW_COLLEGE = {"청소년", "어린이", "초등학생", "중학생", "고등학생", "중고등학생"}


def below_college_only(targets: str) -> bool:
    """'청소년' → True, '청소년, 대학생' → False, 빈 값(모름) → False."""
    got = {t.strip() for t in (targets or "").split(",") if t.strip()}
    return bool(got) and got <= BELOW_COLLEGE


def drop_below_college(items: list[dict], facets: dict) -> tuple[list[dict], str]:
    """대상을 묻지 않은 질문이면 청소년만 참가할 수 있는 공고를 빼고 몇 건 뺐는지 알린다(동아리 회원은 대학생 기준).
    '청소년 공모전'처럼 대상을 물었으면 그대로 둔다."""
    aud = (facets or {}).get("audience")
    if aud == "청소년":                                 # 수집 스크립트는 청소년 전용 공고를 더 모으지 않는다(대학생 기준 동아리)
        return items, "동아리는 대학생 기준이라 청소년만 참가하는 공고는 새로 모으지 않습니다. 아래는 청소년도 참가할 수 있는 공고입니다."
    if aud:
        return items, ""
    kept = [i for i in items if not below_college_only(i.get("targets", ""))]
    n = len(items) - len(kept)
    return kept, (f"청소년만 참가할 수 있는 공고 {n}건은 제외했습니다(대학생 기준)." if n else "")


def apply_facets(items: list[dict], facets: dict) -> tuple[list[dict], str]:
    """대학생이 참가할 수 없는 공고를 뺀 뒤(drop_below_college) 질문 조건을 적용한다. (결과, 안내 문구)"""
    items, ynote = drop_below_college(items, facets)
    out, note = _apply_conditions(items, facets)
    return out, "\n".join(x for x in (note, ynote) if x)


def _apply_conditions(items: list[dict], facets: dict) -> tuple[list[dict], str]:
    """질문 조건에 맞는 공고만 남긴다. (결과, 안내 문구). 하나도 안 남으면 거르지 않고 그 사실을 알린다."""
    tags, out = [], list(items)
    if not items or not facets:
        return items, ""
    if aud := facets.get("audience"):
        out = [i for i in out if not i["eligibility"] or re.search(_AUD_OK[aud], i["eligibility"])]     # 대상을 모르는 공고는 남긴다
        tags.append(aud)
    if facets.get("kinds"):
        out = [i for i in out if any(re.search(KINDS[k], i["title"], re.I) for k in facets["kinds"])]
        tags += facets["kinds"]
    if facets.get("team"):
        out = [i for i in out if re.search(r"팀|단체|\d\s*인|인\s*이내|동아리", f"{i['title']} {i['eligibility']}")]
        tags.append("팀 참가")
    if floor := facets.get("prize_min"):
        out = [i for i in out if i["prize_won"] >= floor]       # 금액을 확인할 수 없는 공고(상장·미정)는 '이상'을 증명할 수 없으므로 뺀다
        tags.append(f"상금 {fmt_won(floor)} 이상")
    if not tags:
        return items, ""
    label = " · ".join(tags)
    if not out and (floor := facets.get("prize_min")) and len(tags) == 1:       # 하한만 걸었고 해당 공고가 없으면, 금액이 확인되는 공고 중 큰 순서로 알려 준다
        known = sorted((i for i in items if i["prize_won"]), key=lambda i: -i["prize_won"])[:3]
        if known:
            return known, f"모집 중인 공고 중 상금 {fmt_won(floor)} 이상으로 확인되는 공고는 없습니다. 금액이 확인되는 공고 중 큰 순서로 보여 드립니다."
    if not out:
        return items, f"'{label}' 조건에 맞는 공고를 자료에서 찾지 못해, 조건 없이 보여 드립니다."
    note = f"조건: {label}"
    if facets.get("audience") and (unknown := sum(1 for i in out if not i["eligibility"])):
        note += f" · 참가 대상을 확인하지 못한 {unknown}건 포함"
    return out, note


# ---------------------------------------------------------------- 목록 조립
def _footer() -> str:
    t = state.last_refresh("contest")
    return f"_📚 근거: 동아리 공모전 시트 · 마지막 갱신 {t.strftime('%m/%d %H:%M') if t else '확인 불가'}_"


def unique_by_activity(results: list[tuple], limit: int) -> list[tuple[dict, float]]:
    seen, out = set(), []
    for doc, dist in results:
        m = doc.metadata
        if m["activity_id"] in seen:
            continue
        seen.add(m["activity_id"])
        out.append((m, dist))
        if len(out) >= limit:
            break
    return out


def _compose_list(items: list[dict], today: date, header: str, empty_msg: str, note: str = "",
                  order: str = "deadline", more: int = 0) -> tuple[str, list[dict]]:
    """order: 'deadline' 마감 임박순 / 'past_first' 지난 공고(최근순) 뒤에 모집 중(임박순) / 'given' 받은 순서 그대로.
    마감일 미상 공고는 따로 묶어 뒤에 둔다.
    (본문, 화면에 보인 순서의 공고 목록)을 돌려준다 — "첫 번째 공모전" 같은 이어 묻기가 화면의 번호와 같은 공고를 가리키도록."""
    if not items:
        return f"{empty_msg}\n{_footer()}", []
    known = [i for i in items if i["deadline"]]
    if order == "past_first":
        past = sorted((i for i in known if i["deadline"] < today), key=lambda i: i["deadline"], reverse=True)
        known = past + sorted((i for i in known if i["deadline"] >= today), key=lambda i: i["deadline"])
    elif order == "deadline":
        known.sort(key=lambda i: i["deadline"])
    unknown = [i for i in items if not i["deadline"]]
    parts = [header]
    if note:
        parts.append(note)
    parts += [f"{k}. " + render_item(i, today) for k, i in enumerate(known, 1)]
    if unknown:
        parts.append("*마감일 확인 필요*  (모집 중인지 단정할 수 없습니다)")
        parts += [render_item(i, today) for i in unknown]
    if more > 0:
        parts.append(f"_외 {more}건이 더 있습니다. '대학생 영상 공모전', '이번 달 마감 공모전'처럼 조건을 좁혀 물어보세요._")
    parts.append(_footer())
    return "\n\n".join(parts), known + unknown


# ---------------------------------------------------------------- 질문 종류별 답변
def _answer_deadline(cq: ContestQuery, today: date) -> tuple[str, list[dict]]:
    """'다음 주에 마감되는', '11월에 마감된' 같은 기간 질문."""
    store, since = get_store("contest"), cq.since or today
    flt = {"$and": [{"has_deadline": True}, {"deadline_ts": {"$gte": date_int(since)}}, {"deadline_ts": {"$lte": date_int(cq.until)}}]}
    if cq.topic:
        res = store.similarity_search_with_score(cq.topic, k=40, filter={"$and": [flt, {"section": "overview"}]})
        metas = [m for m, _ in unique_by_activity(res, 30)]
    else:
        metas = store.get(where={"$and": [flt, {"section": "overview"}]}, include=["metadatas"])["metadatas"]
    items, fnote = apply_facets(drop_same_contests([_item(m, today) for m in metas]), cq.facets)
    span = fmt_day(since, today) if since == cq.until else f"{fmt_day(since, today)} ~ {fmt_day(cq.until, today)}"
    empty = f"{span}에 마감되는 공모전을 자료에서 찾지 못했습니다."
    if not items:
        nxt = store.get(where={"$and": [{"has_deadline": True}, {"deadline_ts": {"$gt": date_int(cq.until)}}, {"section": "overview"}]},
                        include=["metadatas"])["metadatas"]
        if nxt:
            m0 = min(nxt, key=lambda m: m["deadline_ts"])
            d0 = int_to_date(m0["deadline_ts"])
            empty += f"\n가장 가까운 마감은 {fmt_day(d0, today)} *<{m0['url']}|{escape_slack(dedupe_words(m0['title']))}>* ({dday((d0 - today).days)})입니다."
    past = cq.until < today
    total = len(items)
    items = sorted(items, key=lambda i: i["deadline"], reverse=past)[:LIST_MAX]      # 지난 기간은 최근 마감 순
    return _compose_list(items, today, f"*{span} 마감 공모전 {total}건*", empty, fnote,
                         order="past_first" if past else "deadline", more=total - len(items))


def _answer_new(cq: ContestQuery, today: date) -> tuple[str, list[dict]]:
    flt = {"$and": [{"collected_ts": {"$gte": date_int(today - timedelta(days=cq.window_days))}}, {"section": "overview"}]}
    metas = get_store("contest").get(where=flt, include=["metadatas"])["metadatas"]
    if not cq.include_closed:
        metas = [m for m in metas if not m.get("has_deadline") or m["deadline_ts"] >= date_int(today)]
    items, ynote = drop_below_college(drop_same_contests([_item(m, today) for m in metas]), cq.facets)
    total = len(items)
    items = sorted(items, key=lambda i: -i["collected_ts"])[:LIST_MAX]             # 가장 최근에 올라온 것부터 LIST_MAX건
    shown_n = f" 중 {len(items)}건" if total > len(items) else ""
    return _compose_list(items, today, f"*최근 {cq.window_days}일 새로 올라온 공모전 {total}건{shown_n}*",
                         "최근 새로 올라온 공모전을 자료에서 찾지 못했습니다.", ynote, more=total - len(items))


def _answer_search(cq: ContestQuery, question: str, today: date) -> tuple[str, list[dict]]:
    """주제·조건 검색. 상금순 정렬, 지난 공고 먼저 같은 정렬 요청도 여기서 처리한다."""
    store = get_store("contest")
    by_prize = bool(cq.facets.get("prize_sort"))
    browse = is_broad(cq.topic) and not cq.include_closed
    if browse:
        # 주제 없이 '모집 중인 공모전'만 물었으면 검색 순위가 아니라 모집 중 전체에서 마감이 가까운 순으로 고른다
        # (검색 상위 몇 건을 먼저 자르면 D-1 공고가 빠지고 한 달 뒤 마감 공고가 들어갔다)
        metas = store.get(where={"$and": [{"section": "overview"}, open_filter(today)]}, include=["metadatas"])["metadatas"]
        uniq = [(m, 0.0) for m in metas]
    else:
        res = store.similarity_search_with_score(
            cq.topic or question, k=config.TOP_K_CONTEST * 6, filter=None if cq.include_closed else open_filter(today))
        uniq = unique_by_activity(res, 40)
    pool, note = apply_facets(drop_same_contests([_item(m, today) for m, _ in uniq]), cq.facets)
    if browse and not by_prize:
        pool.sort(key=lambda i: (i["deadline"] is None, i["deadline"] or date.max))
    if by_prize:
        pool.sort(key=lambda i: (-i["prize_won"], i["deadline"] or date.max))
    elif cq.include_closed:                          # 지난 공고를 물었으면 최근에 마감된 것부터 채운다
        past = sorted((i for i in pool if i["deadline"] and i["deadline"] < today), key=lambda i: i["deadline"], reverse=True)
        pool = past + [i for i in pool if i not in past]
    items, more = pool[:config.TOP_K_CONTEST], max(len(pool) - config.TOP_K_CONTEST, 0)

    if cq.aspects and "period" not in cq.aspects and cq.topic and not cq.facets:
        note = "질문에 맞는 공모전 이름을 찾지 못해 모집 중인 공고를 보여 드립니다. 공모전 이름을 함께 알려 주세요."
    elif uniq and cq.topic and uniq[0][1] > LOW_RELEVANCE_DISTANCE and not cq.facets:
        note = "정확히 맞는 공고는 자료에서 찾지 못했습니다. 가장 가까운 공고를 아래에 보여 드립니다."
    if by_prize:
        n_amt = sum(1 for i in items if i["prize_won"])
        extra = ("상금 금액이 확인되는 공고가 없어 마감 임박순으로 보여 드립니다." if not n_amt else
                 f"상금 금액이 확인되는 공고는 {n_amt}건이고, 나머지는 상장·미정이라 뒤에 두었습니다." if n_amt < len(items) else "")
        note = "\n".join(x for x in (note, extra) if x)
        by_prize = bool(n_amt)

    if skipped := ignored_conditions(question):
        note = "\n".join(x for x in (note, f"※ {' · '.join(skipped)} 조건은 자료에서 확인할 수 없어 걸러내지 못했습니다. 공고마다 대상을 확인해 주세요.") if x)
    order_label = "상금 높은순" if by_prize else "지난 공고 먼저(최근순)" if cq.include_closed else "마감 임박순"
    order = "given" if by_prize else "past_first" if cq.include_closed else "deadline"
    shown_n = f" 중 {len(items)}건" if more else ""                  # '5건'만 보이면 전체가 5건인 줄 안다(외 N건과 함께 전체 수를 먼저)
    return _compose_list(items, today, f"*{'공모전' if cq.include_closed else '모집 중인 공모전'} {len(items) + more}건{shown_n}*  · {order_label}",
                         "조건에 맞는 모집 중 공모전을 자료에서 찾지 못했습니다.", note, order=order, more=more)


def answer(question: str, today: date | None = None) -> tuple[str, list[dict]]:
    """(슬랙 답변, 이번에 보여 준 공고 목록[{id,title,url}])  — 목록은 후속 질문 해석에 쓴다."""
    today = today or kst_today()
    cq = analyze(question, today)
    titles = _all_titles()
    # 개별 상세: 질문에 공모전 이름이 들어 있을 때
    aid = find_title(question, titles, allow_single=bool(cq.aspects)) if (cq.aspects or cq.intent == "search") else None
    if aid and (cq.aspects or cq.intent == "search"):          # 공고 이름이 확인되면 '알려줘'가 없어도('선봄 박람회 어디서 해?') 그 공고를 보여 준다
        return _answer_detail(cq, aid, titles[aid], today)
    if cq.intent == "deadline_soon":
        txt, items = _answer_deadline(cq, today)
    elif cq.intent == "new":
        txt, items = _answer_new(cq, today)
    else:
        txt, items = _answer_search(cq, question, today)
    return txt, [{"id": i["id"], "title": i["title"], "url": i["url"]} for i in items]


def _first_chunks(got: dict) -> dict[str, str]:
    """항목별 첫 청크. 항목이 500자를 넘어 청크가 둘 이상이면 마지막 것이 덮어써서 엉뚱한 뒷부분이 나오던 것을 막는다(id 끝의 순번이 가장 작은 것)."""
    best: dict[str, tuple[int, str]] = {}
    for i, m, d in zip(got["ids"], got["metadatas"], got["documents"]):
        n = int(i.rsplit(":", 1)[-1]) if i.rsplit(":", 1)[-1].isdigit() else 0
        if m["section"] not in best or n < best[m["section"]][0]:
            best[m["section"]] = (n, d)
    return {k: v[1] for k, v in best.items()}


def sheet_prize_text(it: dict) -> str:
    """본문에 시상 항목이 없을 때 링커리어 공고 정보(시상 규모·혜택)로 만든 답. 둘 다 없으면 빈 문자열."""
    if it.get("benefits"):
        return f"혜택: {escape_slack(it['benefits'])}\n_(링커리어 공고 정보 기준. 자세한 시상 내역은 상세 페이지에서 확인해 주세요)_"
    if it.get("prize_won"):                             # 총 상금은 위 카드에 이미 있으므로 되풀이하지 않고 부문별 내역이 없음을 알린다
        return "공고 정보에는 위의 총 상금만 있고 부문별 시상 내역은 없습니다. 상세 페이지에서 확인해 주세요."
    return ""


def _answer_detail(cq: ContestQuery, aid: str, title: str, today: date) -> tuple[str, list[dict]]:
    """질문에 든 항목(시상, 참가 자격 등)을 모두 보여 준다. 마감·접수 기간 질문은 맨 위 카드의 마감 표시가 답이다."""
    got = get_store("contest").get(where={"activity_id": aid}, include=["metadatas", "documents"])
    docs = _first_chunks(got)
    # 목록·카드는 시트 값으로 답하고, 세부 항목(주제·심사 기준·시상 내역 등)은 상세 페이지 본문으로 답한다.
    # 본문을 아직 읽지 않은 공고(마감됐거나 색인 때 읽기 한도를 넘음)는 이때 한 번 읽어 저장한다.
    cached = web.cache_get("contests", aid) or web.contest_detail(aid, got["metadatas"][0]["url"]) or {}
    full = cached.get("sections") or {}        # 항목 원문 전체(청크 하나가 500자로 잘리기 전)
    it = _item(got["metadatas"][0], today)
    keys = [k for k in cq.aspects if k != "period"] or ([] if "period" in cq.aspects else ["overview"])
    blocks = []
    for k in keys:
        body = f"{title}\n{ASPECT_LABEL.get(k, '')}: {full[k]}" if full.get(k) else docs.get(k) or ""
        if k == "host":
            text = escape_slack(it["host"])
        elif k == "overview" and cached.get("overview"):         # 개요는 카드와 겹치는 머리말(주최·분야·접수 기간)을 빼고 완결된 문장까지만
            text, cut = overview_text(cached["overview"], title)
            text = escape_slack(text) + ("\n_(이어지는 내용은 위 제목의 상세 페이지에서 볼 수 있습니다)_" if cut else "")
        elif k == "eligibility" and not body and it.get("targets"):
            text = targets_label(it["targets"]) + "\n_(링커리어 공고 분류 기준. 자세한 자격은 상세 페이지에서 확인해 주세요)_"
        elif k == "prize" and (not body or not prize_text_ok(body.split("\n", 1)[-1])):
            text = sheet_prize_text(it)                           # 본문에 시상 항목이 없으면 링커리어 공고 정보(시트 H·I열)
        elif not body or (k == "overview" and len(body) < 20):
            text = ""
        else:
            text = escape_slack(drop_title_lead(section_text(k, body), title))
        label = ASPECT_LABEL.get(k, "개요")
        if not text:
            blocks.append(f"*{label}*: 자료에서 찾지 못했습니다. 상세 페이지에서 확인해 주세요.")
        elif k == "host":
            blocks.append(f"*{label}*: {text}")
        else:
            blocks.append(f"*{label}*\n{text}" if k in ASPECT_LABEL and len(keys) > 1 else text)
    return "\n\n".join([render_item(it, today), *blocks, _footer()]), [{"id": aid, "title": title, "url": it["url"]}]
