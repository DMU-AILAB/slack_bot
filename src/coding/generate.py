"""풀이·힌트 생성 (상세구현명세서 9.5~9.7). 소형 모델에서 JSON이 깨지는 문제를 피하려고 '설명 + 코드블록' 형식으로 받는다."""
import json
import re

from src import config, llm
from src.coding.problems import Problem, STATEMENT_MAX_CHARS
from src.coding.sandbox import ALLOWED_MODULES, RunResult

_CODE_RE = re.compile(r"```(?:python|py|Python)?[ \t]*\n(.*?)```", re.S)


def _fmt_examples(p: Problem, limit: int = 3) -> str:
    rows = []
    for i, ex in enumerate(p.examples[:limit], 1):
        if p.kind == "stdio":
            rows.append(f"예시 {i}\n입력:\n{ex['input']}\n출력:\n{ex['expected']}")
        else:
            args = ", ".join(f"{n}={json.dumps(v, ensure_ascii=False)}" for n, v in zip(p.params or [f"arg{k}" for k in range(len(ex['args']))], ex["args"]))
            rows.append(f"예시 {i}: solution({args}) → {json.dumps(ex['expected'], ensure_ascii=False)}")
    return "\n".join(rows)


def _problem_block(p: Problem) -> str:
    return f"<문제>\n{p.title}\n{p.statement[:STATEMENT_MAX_CHARS]}\n{_fmt_examples(p)}\n</문제>\n"


def _rules(p: Problem, show_modules: bool = False) -> str:
    # 허용 모듈 목록을 처음부터 보여 주면 소형 모델이 불필요하게 import math 등을 쓰려 든다
    # (gemma3:1b 8문제 A/B: 검증 통과 25~38% → 63%, docs/EVALUATION.md). 금지된 import가 나온 뒤에만 알려 준다.
    mods = f"- 사용할 수 있는 모듈: {', '.join(ALLOWED_MODULES)}\n" if show_modules else ""
    if p.kind == "stdio":
        sig = "표준 입력으로 받고 표준 출력으로 낸다. 출력은 각 테스트케이스마다 \"#번호 결과\" 형식."
    else:
        sig = f"def solution({', '.join(p.params) or '...'}): 함수만 작성한다. 입출력(input, print) 코드는 쓰지 않는다."
    return (f"위 문제를 Python 3으로 풀어라.\n{mods}- {sig}\n"
            "출력 형식: 먼저 접근 방법을 3~5문장으로 쓰고, 이어서 ```python 코드블록 하나만 쓴다.\n문제 전문을 그대로 옮기지 마라.")


def parse_solution(text: str) -> tuple[str, str]:
    """(접근 설명, 코드). 코드블록이 없으면 코드는 빈 문자열."""
    m = _CODE_RE.search(text)
    if not m:
        return text.strip(), ""
    approach = (text[:m.start()] + text[m.end():]).strip()
    return re.sub(r"\n{3,}", "\n\n", approach), m[1].strip("\n")


_BOILER = re.compile(r"^\s*(다음은|아래는|이하는)[^\n]{0,60}(작성한|만든|구현한|풀이한)\s*(것|코드)?(입니다|이다)?[.:]?\s*", re.M)


def tidy(text: str) -> str:
    """소형 모델이 섞는 서식을 슬랙에 맞게 정리한다: `**굵게**`→`*굵게*`, '다음은 …코드를 작성한 것입니다' 같은 상투 문구와 겹친 빈 줄 제거."""
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text or "", flags=re.S)
    text = _BOILER.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def tidy_approach(text: str) -> str:
    """접근 설명이 문장 중간에서 끊겨 있으면(모델이 설명 도중 코드를 시작한 경우) 마지막 완결된 문장까지만 남긴다."""
    text = tidy(text)
    if not text or re.search(r"[.!?다요음함]\s*$", text) or text.rstrip().endswith(("`", ")")):
        return text
    end = max(text.rfind(c) for c in ".!?")
    return text[:end + 1].rstrip() if end > 10 else text


_HINT = re.compile(r"\*{0,2}\s*(힌트)\s*(?:는\s*)?([1-9])\s*[:：]?\s*\*{0,2}\s*[:：]?\s*(.+?)(?=\n\s*\*{0,2}\s*(?:힌트|핵심)|\Z)", re.S)
_CONCEPT = re.compile(r"\*{0,2}\s*핵심\s*개념\s*[:：]?\s*\*{0,2}\s*[:：]?\s*(.+)", re.S)


def tidy_hints(text: str) -> str:
    """'힌트 1: …' 형식으로 통일한다(`**힌트 1:**`, '힌트는 3:' 같은 변형을 바로잡음). 형식을 못 읽으면 tidy만 한다."""
    text = tidy(text)
    hs = [(int(m[2]), re.sub(r"\s+", " ", m[3]).strip()) for m in _HINT.finditer(text)]
    if not hs:
        return text
    hs = sorted({n: t for n, t in hs}.items())
    out = [f"*힌트 {n}*  {t}" for n, t in hs]
    if c := _CONCEPT.search(text):
        out.append(f"*핵심 개념*  {re.sub(r'\\s+', ' ', c[1]).strip()}")
    return "\n".join(out)


def feedback_block(failed: RunResult, example: dict, kind: str) -> str:
    inp = example.get("input") if kind == "stdio" else json.dumps(example.get("args"), ensure_ascii=False)
    return ("앞의 코드를 실행했더니 다음 케이스가 실패했다.\n"
            f"입력: {inp}\n기대 출력: {failed.expected}\n실제 출력: {failed.actual}\n오류: {failed.stderr or '없음'}\n"
            "원인을 짧게 정리하고 수정한 전체 코드를 같은 형식(설명 + ```python 코드블록)으로 출력해라.")


def solve(p: Problem, feedback: str | None = None, prev_code: str = "") -> tuple[str, str]:
    prompt = _problem_block(p) + _rules(p, show_modules=bool(feedback and "허용되지 않은 모듈" in feedback))
    if feedback:
        prompt += f"\n\n이전 코드:\n```python\n{prev_code}\n```\n{feedback}"
    out = llm.generate(prompt, system=False, temperature=0.4 if feedback else config.GEN_TEMPERATURE,
                       num_predict=config.GEN_NUM_PREDICT_CODE, run_name="coding-generate")
    return parse_solution(out)


def hints(p: Problem) -> str:
    prompt = (_problem_block(p) + "정답 코드나 정답 값은 쓰지 말고, 단계별 힌트 3개와 떠올릴 핵심 개념 1개만 써라.\n"
              "형식:\n힌트 1: ...\n힌트 2: ...\n힌트 3: ...\n핵심 개념: ...")
    return llm.generate(prompt, system=False, num_predict=500, run_name="coding-hints")


_CODE_LIKE = re.compile(r"```|^\s*(def |return |import |from \S+ import |for .+:|while .+:|if .+:)", re.M)


def hints_from_solution(p: Problem, approach: str) -> str | None:
    """검증된 풀이의 '접근 설명'을 참고해 힌트를 쓴다(코드는 주지 않음). 코드·정답이 샌 것 같으면 None."""
    prompt = (_problem_block(p) + "다음은 검증된 풀이의 접근 설명이다(사용자에게 그대로 보여 주지 마라):\n" + approach[:600] + "\n\n"
              "이 설명을 바탕으로, 정답 코드나 정답 값은 쓰지 말고 단계별 힌트 3개와 떠올릴 핵심 개념 1개만 써라.\n"
              "형식:\n힌트 1: ...\n힌트 2: ...\n힌트 3: ...\n핵심 개념: ...")
    out = llm.generate(prompt, system=False, num_predict=500, run_name="coding-hints-from-solution").strip()
    if not out or _CODE_LIKE.search(out):
        return None
    return out
