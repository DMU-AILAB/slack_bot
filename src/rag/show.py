"""인덱스 요약 출력(index.py --show): 출처별 Document 수 · 청크 수 · 청크마다의 metadata를 보여 준다. 읽기 전용(벡터스토어만 읽는다).

Document = 공모전 공고 1건 또는 기사 1건, 청크 = 벡터스토어에 들어간 문서 조각(공고 1건이 개요·기간·참가 대상·시상 등 항목별 청크로 나뉨).
"""
import collections

from src import config
from src.rag import state
from src.rag.store import get_store, stamped_embed_model

COLLECTIONS = {"contest": "공모전", "news": "소식"}
SHOWN_META = ("source", "title", "url", "section", "deadline_ts", "host", "published_epoch", "date", "source_name")


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def _sample_indexes(name: str, metas: list[dict], ids: list[str], n: int) -> list[int]:
    """예시로 보여 줄 청크. 공모전은 상세 정보가 있는 가장 최근 공고 한 건의 항목별 청크(개요·참가 대상·시상), 소식은 최신 기사."""
    if name == "contest":
        rich = [i for i, m in enumerate(metas) if m.get("section") == "prize" and m.get("deadline_ts")]
        if rich:
            best = max(rich, key=lambda i: metas[i]["deadline_ts"])
            same = [i for i, m in enumerate(metas) if m.get("activity_id") == metas[best].get("activity_id")]
            order = {"overview": 0, "eligibility": 1, "prize": 2, "period": 3, "theme": 4, "criteria": 5}
            return sorted(same, key=lambda i: order.get(metas[i].get("section"), 9))[:max(n, 3)]
    return sorted(range(len(ids)), key=lambda i: -int(metas[i].get("published_epoch") or 0))[:n]


def summarize(name: str, samples: int = 2) -> str:
    got = get_store(name).get(include=["metadatas", "documents"])
    metas, docs, ids = got["metadatas"] or [], got["documents"] or [], got["ids"] or []
    lines = [f"■ {COLLECTIONS.get(name, name)} 인덱스 ({name})"]
    if not ids:
        return "\n".join(lines + ["  (비어 있음 — python index.py 로 먼저 만드세요)"])
    key = "activity_id" if name == "contest" else "url"
    by_source: dict[str, list[int]] = collections.defaultdict(list)
    for i, m in enumerate(metas):
        by_source[m.get("source") or m.get("source_name") or "?"].append(i)
    t = state.last_refresh(name)
    lines.append(f"  마지막 갱신 {t.strftime('%Y-%m-%d %H:%M') if t else '확인 불가'} · 임베딩 {stamped_embed_model() or config.EMBED_MODEL} · 청크 크기 {config.CHUNK_SIZE}자(겹침 {config.CHUNK_OVERLAP})")
    lines.append(f"  Document {len({m.get(key) for m in metas})}개 · 청크 {len(ids)}개")
    lines.append("  출처별:")
    for src, idx in sorted(by_source.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"    - {src}: Document {len({metas[i].get(key) for i in idx})}개 · 청크 {len(idx)}개")
    if name == "contest":
        sec = collections.Counter(m.get("section", "?") for m in metas)
        lines.append("  항목(section)별 청크: " + " · ".join(f"{k} {v}" for k, v in sec.most_common()))
    pick = _sample_indexes(name, metas, ids, samples)
    lines.append(f"  청크 예시 {len(pick)}개 (id · 본문 앞부분 · metadata):")
    for i in pick:
        meta = {k: metas[i][k] for k in SHOWN_META if metas[i].get(k) not in (None, "", 0)}
        lines += [f"    [{ids[i]}]", f"      본문: {_clip(docs[i], 90)}", f"      metadata: {meta}"]
    return "\n".join(lines)


def show(channel: str | None = None, samples: int = 2) -> str:
    return "\n\n".join(summarize(n, samples) for n in COLLECTIONS if channel in (None, n))
