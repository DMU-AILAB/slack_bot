"""NAS(라즈베리파이)에서 실제 봇과 같은 입력으로 모델의 속도·메모리를 잰다.

  이 PC:  python evals/nas_bench.py make  [--data-dir data-test]  → evals/results/nas_inputs.json (봇이 하는 일의 실제 입력)
  NAS:    python3 nas_bench.py run --inputs nas_inputs.json --host http://127.0.0.1:11435 --out nas_result.json
          (run은 표준 라이브러리만 쓴다. 시험용 Ollama를 따로 띄워(11435) 운영 서비스와 섞이지 않게 한다)

측정: 모델 적재 시간(load_duration), 입력 처리·생성 속도(토큰/초), 총 시간, ollama ps 의 메모리, free 의 사용 가능 메모리.
입력: 소식 이슈 요약, 공모전 항목 요약, 코딩 풀이(함수형), 임베딩(문서 청크·질문).
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- make (이 PC)
def make(data_dir: str) -> None:
    import os
    os.environ["BOT_DATA_DIR"] = data_dir
    os.environ["LANGSMITH_TRACING"] = "false"
    sys.path.insert(0, str(ROOT))
    from evals.compare_models import contest_cases, news_cases
    from src.coding import generate
    from src.contest import detail
    from src.coding.problems import load_problem
    from src.rag import indexer
    from src.rag.store import get_store
    news = [c["prompt"] for c in news_cases(3)]
    contest = [detail.summary_prompt(c["key"], c["body"]) for c in contest_cases()[:3]]
    idx = indexer.load_coding_index()["problems"]["programmers"]
    coding = []
    for r in sorted((r for r in idx if r.get("problem_id")), key=lambda r: (-r.get("rate", 0), r["problem_id"]))[:30]:
        p = load_problem("programmers", r["problem_id"], r.get("title", ""), r["url"])
        if p.kind == "function" and not p.error and p.examples:
            coding.append(generate._problem_block(p) + generate._rules(p))
        if len(coding) >= 2:
            break
    docs = get_store("contest").get(include=["documents"])["documents"]
    docs = [d for d in docs if 300 <= len(d) <= 520][:12]
    out = {"news": news, "contest": contest, "coding": coding, "embed_docs": docs,
           "embed_queries": ["춘천MBC AI영상 공모전 시상 내역", "다음 주에 마감되는 공모전", "엔비디아 관련 소식", "대학생이 참가할 수 있는 영상 공모전"]}
    path = ROOT / "evals" / "results" / "nas_inputs.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print("저장:", path, {k: len(v) for k, v in out.items()})


# ---------------------------------------------------------------- run (NAS, 표준 라이브러리만)
def post(host, path, body, timeout=900):
    req = urllib.request.Request(host + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def get(host, path):
    return json.loads(urllib.request.urlopen(host + path, timeout=30).read())


def free_mb() -> int:
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return -1


def ps_mb(host) -> dict:
    return {m["name"]: round(m["size"] / 1048576) for m in get(host, "/api/ps").get("models", [])}


def unload(host, model):
    try:
        post(host, "/api/generate", {"model": model, "keep_alive": 0}, 60)
    except Exception:
        pass


def gen_case(host, model, prompt, num_predict, num_ctx=4096, think_off=False):
    body = {"model": model, "prompt": prompt, "stream": False, "keep_alive": "5m",
            "options": {"num_ctx": num_ctx, "num_predict": num_predict, "temperature": 0.2}}
    if think_off:
        body["think"] = False
    t0 = time.monotonic()
    r = post(host, "/api/generate", body)
    wall = time.monotonic() - t0
    ns = 1e9
    return {"wall_s": round(wall, 1), "load_s": round(r.get("load_duration", 0) / ns, 1),
            "prompt_tokens": r.get("prompt_eval_count"), "prompt_tok_s": round(r.get("prompt_eval_count", 0) / max(r.get("prompt_eval_duration", 1) / ns, 1e-9), 1),
            "gen_tokens": r.get("eval_count"), "gen_tok_s": round(r.get("eval_count", 0) / max(r.get("eval_duration", 1) / ns, 1e-9), 1),
            "answer_head": (r.get("response") or "")[:90]}


def run(inputs, host, out, gen_models, embed_models):
    data = json.load(open(inputs, encoding="utf-8"))
    res = {"mem_available_start_mb": free_mb(), "generation": {}, "embedding": {}, "together": {}}
    for model in gen_models:
        unload(host, model)
        tasks = [("news", p, 300) for p in data["news"][:2]] + [("contest", p, 200) for p in data["contest"][:2]] + [("coding", p, 600) for p in data["coding"][:1]]
        rows = []
        for kind, prompt, n in tasks:
            try:
                rows.append({"kind": kind, **gen_case(host, model, prompt, n, think_off=model.startswith("qwen3:"))})
            except Exception as e:
                rows.append({"kind": kind, "error": str(e)[:120]})
            print(f"  [{model}] {kind}: {rows[-1]}", flush=True)
        res["generation"][model] = {"rows": rows, "ps_mb": ps_mb(host), "mem_available_mb": free_mb()}
        unload(host, model)
    for model in embed_models:
        unload(host, model)
        opts = {"num_ctx": 1024} if model.startswith("qwen3-embedding") else {}
        def emb(texts):
            t0 = time.monotonic()
            post(host, "/api/embed", {"model": model, "input": texts, "options": opts, "keep_alive": "5m"})
            return time.monotonic() - t0
        first = emb([data["embed_queries"][0]])                        # 적재 시간 포함
        docs = [emb([d]) for d in data["embed_docs"][:8]]
        qs = [emb([q]) for q in data["embed_queries"]]
        res["embedding"][model] = {"first_call_s": round(first, 1), "doc_s_avg": round(sum(docs) / len(docs), 2), "query_s_avg": round(sum(qs) / len(qs), 2),
                                   "ps_mb": ps_mb(host), "mem_available_mb": free_mb()}
        print(f"  [{model}] 임베딩: {res['embedding'][model]}", flush=True)
        unload(host, model)
    # 봇이 실제로 쓰는 조합: 생성 모델과 임베딩 모델이 함께 올라간 상태
    g, e = (gen_models[0] if gen_models else "gemma3:1b"), (embed_models[-1] if embed_models else None)      # --gen 을 비우면(생성 시험 생략) 함께-올림 측정은 gemma3:1b로
    if g and e:
        post(host, "/api/embed", {"model": e, "input": ["워밍업"], "options": {"num_ctx": 1024} if e.startswith("qwen3-embedding") else {}, "keep_alive": "5m"})
        row = gen_case(host, g, data["news"][0], 300)
        res["together"] = {"generation_model": g, "embedding_model": e, "ps_mb": ps_mb(host), "mem_available_mb": free_mb(), "news_summary": row}
        print("  함께 올림:", res["together"], flush=True)
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("저장:", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["make", "run"])
    ap.add_argument("--data-dir", default="data-test")
    ap.add_argument("--inputs", default="nas_inputs.json")
    ap.add_argument("--host", default="http://127.0.0.1:11435")
    ap.add_argument("--out", default="nas_result.json")
    ap.add_argument("--gen", nargs="*", default=["gemma3:1b"])
    ap.add_argument("--embed", nargs="*", default=["bge-m3", "qwen3-embedding:0.6b"])
    a = ap.parse_args()
    make(a.data_dir) if a.mode == "make" else run(a.inputs, a.host, a.out, a.gen, a.embed)
