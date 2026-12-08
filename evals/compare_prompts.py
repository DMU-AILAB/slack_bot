"""소식 이슈 요약 프롬프트 비교: 같은 이슈 묶음·같은 모델로 프롬프트만 바꿔 근거 밖 낱말 비율(M.grounding)을 잰다.

  python evals/compare_prompts.py [--data-dir data-test] [--n 12]
"""
import argparse
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))


def _lines(items):
    from src.news.summary import day_label as _fmt_day
    return [f"[{i}] {it['title']} ({it['source_name']}, {_fmt_day(it['published_epoch'])}) {it['excerpt']}".strip() for i, it in enumerate(items, 1)]


def prompt_a(items):          # 현재 서비스 프롬프트
    from src.news.summary import cluster_prompt
    return cluster_prompt(items)


def prompt_b(items):          # 1~2문장, 기사에 적힌 표현만
    return ("<자료>\n" + "\n".join(_lines(items)) + "\n</자료>\n위 기사들은 같은 사건을 다룬다. 무슨 일이 있었는지 1~2문장으로 요약하고, 주제를 20자 안팎의 제목으로 써라.\n"
            "규칙: 기사에 적힌 사실과 표현만 써라. 기사에 없는 원인·결과·이유·전망·평가는 절대 덧붙이지 마라. 숫자와 이름은 기사에 나온 그대로 써라.\n출력: 제목: ...\n요약: ...")


def prompt_c(items):          # 제목에서 공통 사건만 한 문장
    return ("<자료>\n" + "\n".join(f"[{i}] {it['title']}" for i, it in enumerate(items, 1)) + "\n</자료>\n위 기사 제목들에 공통으로 나오는 사건을 제목에 있는 낱말만 써서 한 문장으로 써라. "
            "제목에 없는 내용은 쓰지 마라. 주제는 20자 안팎의 제목으로 써라.\n출력: 제목: ...\n요약: ...")


def prompt_d(items):          # B + 합니다체 통일
    return prompt_b(items).replace("출력: 제목", "문장은 모두 '~했습니다', '~입니다'처럼 합니다체로 끝내라.\n출력: 제목")


VARIANTS = {"A_현재": prompt_a, "B_1~2문장+표현제한": prompt_b, "C_제목만": prompt_c, "D_B+합니다체": prompt_d}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="data-test")
    ap.add_argument("--n", type=int, default=12)
    args = ap.parse_args()
    os.environ["BOT_DATA_DIR"] = args.data_dir
    os.environ["LANGSMITH_TRACING"] = "false"
    from evals import metrics as M
    from evals.compare_models import news_cases
    from src import llm
    from src.news import summary as flow
    cases = news_cases(args.n)
    only = [v for v in os.environ.get("ONLY_VARIANTS", "").split(",") if v]
    res = {}
    for name, fn in VARIANTS.items():
        if only and not any(name.startswith(o) for o in only):
            continue
        rows = []
        for c in cases:
            t0 = time.monotonic()
            raw = llm.generate(fn(c["items"]), run_name="cmp-prompt", num_predict=300)
            _, summ = flow.parse_cluster_output(raw, c["items"])
            gr = M.grounding(summ, c["evidence"])
            rows.append({"ungrounded": gr["rate"], "numbers_ok": gr["numbers_ok"], "chars": len(summ), "sec": time.monotonic() - t0, "summary": summ[:140]})
        res[name] = {"n": len(rows), "ungrounded_avg_pct": round(100 * statistics.mean(r["ungrounded"] for r in rows)),
                     "ungrounded_gt30_pct": M.pct(sum(r["ungrounded"] > 0.3 for r in rows), len(rows)),
                     "numbers_ok_pct": M.pct(sum(r["numbers_ok"] for r in rows), len(rows)), "avg_chars": round(statistics.mean(r["chars"] for r in rows)),
                     "avg_sec": round(statistics.mean(r["sec"] for r in rows), 1), "samples": [r["summary"] for r in rows[:3]],
                     "polite_end_pct": M.pct(sum(bool(re.search(r"(습니다|입니다|했습니다|됩니다)[.\s]*$", r["summary"])) for r in rows), len(rows))}
        print(f"{name}: 근거 밖 평균 {res[name]['ungrounded_avg_pct']}% · 30% 초과 {res[name]['ungrounded_gt30_pct']}% · 숫자 일치 {res[name]['numbers_ok_pct']}% · {res[name]['avg_chars']}자 · {res[name]['avg_sec']}s · 합니다체 종결 {res[name]['polite_end_pct']}%", flush=True)
    out = ROOT / "evals" / "results" / f"prompts-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print("결과 저장:", out)


if __name__ == "__main__":
    main()
