"""생성 모델 비교: 봇에서 모델이 실제로 하는 두 가지 일을 후보 모델마다 같은 입력으로 시켜 본다.

  python evals/compare_models.py [--models gemma3:1b llama3.2:1b ...] [--data-dir data-test] [--n-news 12]

  1) 공모전 상세 항목 요약 — 항목이 400자를 넘고 표가 아닐 때만 모델이 요약한다(그 밖에는 원문). 서비스와 같은 프롬프트
     (src/contest/detail.summary_prompt)와 같은 검증(detail.grounded: 원문에 없는 숫자·내용이 섞이면 버리고 원문을 줄여 씀)을 쓴다.
     "검증 통과"가 높을수록 모델 요약이 그대로 쓰이고, 낮을수록 원문 줄이기로 되돌아간다.
  2) 소식 이슈 요약 — 같은 사건을 다룬 기사 묶음을 2~3문장 요약(src/news/summary.cluster_prompt). 근거 밖 낱말 비율(M.grounding)로 환각을 잰다.
모델마다 별도 프로세스로 실행해 설정이 섞이지 않는다. 운영 데이터는 읽기만 한다. 결과는 evals/results/ 에 JSON으로 저장.
"""
import argparse
import glob
import json
import os
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DEFAULT_MODELS = ["gemma3:270m", "qwen3:0.6b", "gemma3:1b", "llama3.2:1b", "qwen2.5:1.5b", "qwen3:1.7b", "granite3.3:2b", "exaone3.5:2.4b", "qwen2.5:3b", "llama3.2:3b"]
HOST = "http://localhost:11434"


def contest_cases():
    from src import config
    from src.contest import detail
    cases = []
    for f in sorted(glob.glob(str(config.CACHE_DIR / "contests" / "*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        v = d.get("value", d) if isinstance(d, dict) else d
        for k in ("prize", "eligibility", "theme", "criteria"):
            t = (v.get("sections") or {}).get(k) or ""
            plain = detail.focus(k, t) if t else ""
            if len(plain) > detail.SHORT_SECTION_CHARS and not detail.is_tabular(plain):
                title = "공모전"
                cases.append({"key": k, "title": title, "body": f"{title}\n{detail.ASPECT_LABEL[k]}: {t}", "text": plain})
    return cases


def news_cases(n: int, seed: int = 7):
    import numpy as np
    from src.news import cluster as cl, summary as flow
    from src.rag.store import get_store
    g = get_store("news").get(include=["embeddings", "metadatas"])
    metas, emb = list(g["metadatas"]), np.array(g["embeddings"])
    keep = [i for i, m in enumerate(metas) if m.get("ai_related", True)]
    metas, emb = [metas[i] for i in keep], emb[keep]
    labels = cl.cluster_embeddings(emb)
    groups = {}
    for i, lb in enumerate(labels):
        groups.setdefault(lb, []).append(i)
    multi = [m for m in groups.values() if len(m) >= 2]
    random.Random(seed).shuffle(multi)
    cases = []
    for mem in multi[:n]:
        c = cl.Cluster(members=mem, n_articles=len(mem), n_sources=1, newest_epoch=0)
        items = [{**metas[i], "excerpt": (metas[i].get("summary") or "")[:600]} for i in cl.pick_representatives(c, metas)]
        cases.append({"items": items, "prompt": flow.cluster_prompt(items), "evidence": " ".join(f"{it['title']} {it['excerpt']}" for it in items)})
    return cases


def worker(model: str, n_news: int) -> dict:
    import requests
    from evals import metrics as M
    from src import config, llm
    from src.contest import detail
    from src.news import summary as flow
    assert config.GEN_MODEL == model, (config.GEN_MODEL, model)
    out = {"model": model}
    llm.generate("안녕이라고만 답해.", num_predict=8)                       # 적재(로딩) 시간을 측정에서 뺀다
    rows = []
    for c in contest_cases():
        t0 = time.monotonic()
        try:
            raw = llm.generate(detail.summary_prompt(c["key"], c["body"]), run_name="cmp-contest")
        except Exception as e:
            raw = ""
        dt = time.monotonic() - t0
        nums = re.findall(r"\d[\d,.]*", raw)
        flat = re.sub(r"\s+", "", c["text"]).replace(",", "")
        rows.append({"sec": dt, "empty": not raw.strip(), "not_found": "찾지 못했습니다" in raw,
                     "pass": bool(raw.strip()) and "찾지 못했습니다" not in raw and detail.grounded(raw, c["text"]),
                     "numbers_ok": all(n.replace(",", "").rstrip(".") in flat for n in nums),
                     "le2": len(re.findall(r"[.!?。]|다\s*$|\n", raw.strip())) <= 3, "hangul": bool(re.search(r"[가-힣]", raw)), "raw": raw[:160]})
    out["contest"] = {"n": len(rows), "pass_pct": M.pct(sum(r["pass"] for r in rows), len(rows)), "numbers_ok_pct": M.pct(sum(r["numbers_ok"] for r in rows), len(rows)),
                      "no_hangul": sum(not r["hangul"] for r in rows), "avg_sec": round(statistics.mean(r["sec"] for r in rows), 1) if rows else 0,
                      "sample": [r["raw"] for r in rows[:2]]}
    nrows = []
    for c in news_cases(n_news):
        t0 = time.monotonic()
        try:
            raw = llm.generate(c["prompt"], run_name="cmp-news", num_predict=300)
        except Exception:
            raw = ""
        dt = time.monotonic() - t0
        _, summ = flow.parse_cluster_output(raw, c["items"])
        gr = M.grounding(summ, c["evidence"])
        nrows.append({"sec": dt, "ungrounded": gr["rate"], "numbers_ok": gr["numbers_ok"],
                      "leak": bool(re.search(r"(제목|요약|주제)\s*[:：]|도우미|<think>", summ)), "no_hangul": not re.search(r"[가-힣]", summ)})
    out["news"] = {"n": len(nrows), "ungrounded_avg_pct": round(100 * statistics.mean(r["ungrounded"] for r in nrows)) if nrows else None,
                   "numbers_ok_pct": M.pct(sum(r["numbers_ok"] for r in nrows), len(nrows)), "leaks": sum(r["leak"] for r in nrows),
                   "no_hangul": sum(r["no_hangul"] for r in nrows), "avg_sec": round(statistics.mean(r["sec"] for r in nrows), 1) if nrows else 0}
    try:
        ps = {m["name"]: round(m["size"] / 1048576) for m in requests.get(f"{HOST}/api/ps").json().get("models", [])}
        out["ollama_ps_mb"] = next((v for k, v in ps.items() if k.startswith(model.split(":")[0]) and (":" not in model or model in k or k == model)), None)
        requests.post(f"{HOST}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)
    except Exception:
        out["ollama_ps_mb"] = None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--data-dir", default="data-test")
    ap.add_argument("--n-news", type=int, default=12)
    ap.add_argument("--worker", help=argparse.SUPPRESS)
    args = ap.parse_args()
    os.environ["BOT_DATA_DIR"] = args.data_dir
    os.environ["LANGSMITH_TRACING"] = "false"
    if args.worker:
        os.environ["GEN_MODEL"] = args.worker               # config를 import하기 전에 정해야 한다(qwen3의 생각 모드 끄기 등이 이 값을 본다)
        print("RESULT " + json.dumps(worker(args.worker, args.n_news), ensure_ascii=False))
        return
    results = []
    for m in args.models:
        print(f"\n=== {m} ===", flush=True)
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, __file__, "--worker", m, "--data-dir", args.data_dir, "--n-news", str(args.n_news)],
                           capture_output=True, text=True, cwd=ROOT, timeout=3600)
        line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
        if not line:
            print("  실패:", (p.stderr or p.stdout)[-300:])
            results.append({"model": m, "error": (p.stderr or p.stdout)[-300:]})
            continue
        r = json.loads(line[7:])
        results.append(r)
        print(f"  공모전 요약 검증 통과 {r['contest']['pass_pct']}% ({r['contest']['n']}건, {r['contest']['avg_sec']}s) | 소식 근거 밖 {r['news']['ungrounded_avg_pct']}% "
              f"({r['news']['n']}건, {r['news']['avg_sec']}s) | ps {r['ollama_ps_mb']}MB | 총 {time.monotonic() - t0:.0f}s", flush=True)
    out = ROOT / "evals" / "results" / f"models-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n결과 저장:", out)


if __name__ == "__main__":
    main()
