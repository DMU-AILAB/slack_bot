"""공모전 상세 항목(시상·참가 대상·주제·심사 기준) 본문 정리. 400자까지는 원문, 더 길면 모델 요약(검증 통과 시)."""
import logging
import re

from src import llm
from src.common.text import norm_text

log = logging.getLogger(__name__)
SHORT_SECTION_CHARS = 400      # 이보다 짧은 항목은 모델 요약 없이 원문을 정리해 보여 준다(모델이 지어낼 여지를 없앤다)
ASPECT_LABEL = {"host": "주최", "prize": "시상 내역", "eligibility": "참가 대상", "theme": "공모 주제", "criteria": "심사 기준"}
_OTHER_TOPIC = {"eligibility": re.compile(r"접수|규격|시상|심사|첨부|제출|필수사항|유의|문의"),
                "prize": re.compile(r"접수|규격|첨부|제출|필수사항|유의|문의")}


def plain_section(doc: str) -> str:
    """'제목\n시상 내역: ...' 형태의 청크에서 제목 줄과 항목 이름을 떼어 본문만 남긴다."""
    lines = [l for l in doc.splitlines() if l.strip()]
    body = "\n".join(lines[1:]) if len(lines) > 1 else (lines[0] if lines else "")
    return re.sub(r"^[^:：\n]{2,10}[:：]\s*", "", body, count=1).strip()


def drop_title_lead(out: str, title: str) -> str:
    """모델이 '○○ 공모전의 참가 대상은 …'처럼 이름으로 시작하면 이름 부분을 걷어 낸다."""
    t = norm_text(title)
    if t and out.startswith(t):
        rest = re.sub(r"^(?:의|은|는|이|가)?\s*", "", out[len(t):])
        if len(rest) >= 8:
            return rest[0].upper() + rest[1:] if rest[0].isascii() else rest
    return out


OVERVIEW_STORED_CHARS = 500          # 수집할 때 개요를 이 길이에서 잘라 저장한다(그 길이면 끝이 끊겨 있을 수 있음)


def overview_text(raw: str, title: str) -> tuple[str, bool]:
    """공고 개요를 보여 줄 글로 다듬는다: 첫 줄의 공고 이름을 빼고, 저장하며 잘린 끝조각은 마지막 완결된 문장·줄에서 자른다.
    (본문, 잘렸는지). 개요가 저장 길이보다 짧으면 끝까지 온전한 글이므로 그대로 둔다."""
    lines = [l.strip() for l in (raw or "").splitlines()]
    if lines and norm_text(lines[0]) == norm_text(title):
        lines = lines[1:]
    text = "\n".join(l for l in lines if l).strip()
    if len(raw or "") < OVERVIEW_STORED_CHARS:
        return text, False
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", text)]              # 'seonbom.kr' 같은 URL 안의 점은 문장 끝이 아니다
    end = max([text.rfind("\n"), *ends])
    text = text[:end].rstrip() if end > 40 else text
    lines = text.split("\n")
    if len(lines) > 1 and "http" in lines[-1]:                                  # 저장하며 잘린 끝줄의 URL은 깨져 있을 수 있어 줄째 뺀다
        text = "\n".join(lines[:-1]).rstrip()
    tail = text.rsplit("\n", 1)
    if len(tail) == 2 and re.match(r"^[■▶●◆▣\[]", tail[1]) and len(tail[1]) < 25:        # 내용 없이 소제목만 남은 끝줄
        text = tail[0].rstrip()
    return text, True


def focus(key: str, text: str) -> str:
    """항목과 상관없는 줄(외부 링크, 접수·규격 같은 다른 항목의 줄)을 뺀다. 다 빠지면 원문."""
    other = _OTHER_TOPIC.get(key)
    keep = [l for l in text.splitlines() if l.strip() and not re.search(r"https?://", l) and not (other and other.search(l))]
    return "\n".join(keep) if keep else text


def is_tabular(text: str) -> bool:
    """표를 복사하면 칸마다 한 줄씩 나뉜다: 짧은 줄이 절반 넘게 6줄 이상이면 표로 본다."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return len(lines) >= 6 and sum(len(l) <= 10 for l in lines) * 2 >= len(lines)


def compact_table(text: str) -> str:
    """표에서 칸 조각(짧은 줄)을 버리고 문장 줄만 중복 없이 남긴다. 표의 세부 내용은 원문으로 안내한다."""
    seen, keep = set(), []
    for l in text.splitlines():
        l = l.strip().lstrip("-·• ").strip()
        if len(l) > 10 and l not in seen:
            seen.add(l)
            keep.append(l)
    return "\n".join(keep) + "\n_세부 시상표는 공고 원문에서 확인해 주세요._" if keep else text


def trim(text: str, n: int) -> str:
    """n자를 넘으면 줄·문장·낱말 경계에서 자르고 ' …'를 붙인다."""
    if len(text) <= n:
        return text
    cut = text[:n]
    for sep in ("\n", "다. ", ". ", " "):
        pos = cut.rfind(sep)
        if pos > n // 2:
            return cut[:pos].rstrip() + " …"
    return cut.rstrip() + " …"


def grounded(out: str, src: str) -> bool:
    """모델 요약이 원문에 없는 내용을 만들어 내지 않았는지: 숫자는 모두 원문에 있고, 글자 쌍의 40% 이상이 원문에 있어야 한다(조사 때문에 낮게 잡음)."""
    flat = re.sub(r"\s+", "", src).replace(",", "")
    if any(n.replace(",", "").rstrip(".") not in flat for n in re.findall(r"\d[\d,.]*", out)):
        return False
    o = re.sub(r"[\s\W]+", "", out)
    pairs = {o[i:i + 2] for i in range(len(o) - 1)}
    return not pairs or sum(p in flat for p in pairs) / len(pairs) >= 0.4


def summary_prompt(key: str, body: str) -> str:
    """상세 항목을 모델에게 요약시키는 프롬프트(모델 비교 평가와 실제 답변이 같은 문구를 쓰도록 분리)."""
    return (f"<자료>\n{body[:1500]}\n</자료>\n질문: {ASPECT_LABEL.get(key, '내용')}을(를) 알려줘.\n"
            "자료에 적힌 내용만 정리해서 2문장 이내로 답해라. 공모전 이름을 되풀이하지 말고 바로 내용부터 써라.")


def section_text(key: str, body: str) -> str:
    """항목 하나의 본문. 표는 모델 없이 정리하고, 400자까지는 원문 그대로, 더 길면 모델 요약(원문에 없는 내용이 섞이면 원문을 줄여서 쓴다)."""
    text = focus(key, plain_section(body))
    if is_tabular(text):
        return trim(compact_table(text), SHORT_SECTION_CHARS)       # 모델이 칸을 섞어 버리므로 요약하지 않는다
    if len(text) <= SHORT_SECTION_CHARS:
        return text
    try:
        out = llm.generate(summary_prompt(key, body), run_name="contest-detail")
        if out and "찾지 못했습니다" not in out and grounded(out, text):
            return out
    except llm.LLMUnavailable:
        raise
    except Exception:
        log.exception("상세 요약 실패, 원문 사용")
    return trim(text, SHORT_SECTION_CHARS)
