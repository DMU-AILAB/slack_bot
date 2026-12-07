"""코딩 풀이 모델 비교: 같은 문제를 후보 모델마다 봇과 같은 규칙(예시 실행 검증, 실패 피드백으로 최대 MAX_REGEN회 재시도)으로 풀게 한다.

  python evals/compare_coding.py [--models gemma3:1b qwen2.5-coder:1.5b ...] [--data-dir data-test] [--n-prog 8] [--n-swea 4] [--seed 7]

문제: 프로그래머스 함수형 중 쉬운 것(정답률 높은 순)과 중간 난도를 섞고, SWEA 표준입출력 문제를 포함한다(캐시에 있거나 읽을 수 있는 것만).
모델마다 별도 프로세스로 실행하고 운영 데이터는 읽기만 한다. 측정: 검증 통과율(종류별), 첫 시도 통과율, 시도 횟수, 문제당 시간,
첫 호출(모델 적재 포함)에 걸린 시간, ollama ps 메모리. 결과는 evals/results/ 에 JSON으로 저장.
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))
HOST = "http://localhost:11434"
DEFAULT_MODELS = ["gemma3:1b", "qwen2.5-coder:1.5b", "deepseek-coder:1.3b"]


def pick_problems(n_prog: int, n_swea: int, seed: int):
    from src.coding import problems as P
    from src.rag import indexer
    idx = indexer.load_coding_index()["problems"]
    rnd = random.Random(seed)
    out = []
    prog = [r for r in idx["programmers"] if r.get("problem_id")]
    easy = sorted(prog, key=lambda r: (-r.get("rate", 0), r["problem_id"]))[:60]
    mid = [r for r in prog if 35 <= r.get("rate", 0) <= 75 and r.get("tier", "").endswith(("1", "2"))]
    pools = [rnd.sample(easy, min(len(easy), n_prog))[: (n_prog + 1) // 2], rnd.sample(mid, min(len(mid), n_prog))]
    seen = set()
    for pool in pools:
        for r in pool:
            if len([o for o in out if o[0] == "programmers"]) >= n_prog or r["problem_id"] in seen:
                continue
            p = P.load_problem("programmers", r["problem_id"], r.get("title", ""), r["url"])
            if p.kind == "function" and not p.error and p.examples:
                seen.add(r["problem_id"])
                out.append(("programmers", p, r.get("tier", "")))
    swea = [r for r in idx["swea"] if r.get("problem_id")]
    rnd.shuffle(swea)
    got = 0
    for r in swea:
        if got >= n_swea:
            break
        p = P.load_problem("swea", r["problem_id"], r.get("title", ""), r["url"])
        if p.kind == "stdio" and not p.error and p.examples:
            out.append(("swea", p, r.get("tier", "")))
            got += 1
    return out


def solve_like_bot(p, deadline_s: float = 240.0):
    """flow의 재시도 규칙과 같다: 실패하면 실패 케이스를 알려 주고 다시 풀게 한다."""
    from src import config
    from src.coding import generate, sandbox
    feedback, prev, attempts, t0 = None, "", 0, time.monotonic()
    res = []
    for attempts in range(1, config.MAX_REGEN + 1):
        approach, code = generate.solve(p, feedback, prev)
        if not code:
            feedback, prev = "코드블록이 없었다. ```python 코드블록 하나로 답하라.", ""
            continue
        res = sandbox.run_examples(p.kind, code, p.examples)
        if res and all(r.passed for r in res):
            return True, attempts, time.monotonic() - t0, code
        bad = next((i for i, r in enumerate(res) if not r.passed), 0)
        feedback, prev = (generate.feedback_block(res[bad], p.examples[bad], p.kind) if res else "실행하지 못했다."), code
        if time.monotonic() - t0 > deadline_s:
            break
    return False, attempts, time.monotonic() - t0, prev


def worker(model: str, n_prog: int, n_swea: int, seed: int) -> dict:
    import requests
    from src import config, llm
    assert config.GEN_MODEL == model, (config.GEN_MODEL, model)
    probs = pick_problems(n_prog, n_swea, seed)
    t0 = time.monotonic()
    llm.generate("안녕이라고만 답해.", num_predict=8)
    load_s = time.monotonic() - t0                                        # 이미 올라와 있지 않았다면 적재 시간이 여기에 들어간다
    rows = []
    for plat, p, tier in probs:
        ok, att, sec, code = solve_like_bot(p)
        rows.append({"platform": plat, "id": p.problem_id, "tier": tier, "kind": p.kind, "pass": ok, "attempts": att, "sec": round(sec, 1)})
        print(f"    {model} {plat} {p.problem_id} {'통과' if ok else '실패'} 시도 {att} {sec:.0f}s", file=sys.stderr, flush=True)
    try:
        ps = {m["name"]: round(m["size"] / 1048576) for m in requests.get(f"{HOST}/api/ps").json().get("models", [])}
        mb = next((v for k, v in ps.items() if k.startswith(model.split(":")[0])), None)
        requests.post(f"{HOST}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)
    except Exception:
        mb = None

    def agg(sub):
        return {"n": len(sub), "pass": sum(r["pass"] for r in sub), "first_try": sum(r["pass"] and r["attempts"] == 1 for r in sub),
                "avg_sec": round(statistics.mean(r["sec"] for r in sub), 1) if sub else 0,
                "avg_attempts": round(statistics.mean(r["attempts"] for r in sub), 2) if sub else 0}
    return {"model": model, "load_sec": round(load_s, 1), "ollama_ps_mb": mb, "programmers": agg([r for r in rows if r["platform"] == "programmers"]),
            "swea": agg([r for r in rows if r["platform"] == "swea"]), "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--data-dir", default="data-test")
    ap.add_argument("--n-prog", type=int, default=8)
    ap.add_argument("--n-swea", type=int, default=4)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--worker", help=argparse.SUPPRESS)
    args = ap.parse_args()
    os.environ["BOT_DATA_DIR"] = args.data_dir
    os.environ["LANGSMITH_TRACING"] = "false"
    if args.worker:
        os.environ["GEN_MODEL"] = args.worker
        print("RESULT " + json.dumps(worker(args.worker, args.n_prog, args.n_swea, args.seed), ensure_ascii=False))
        return
    results = []
    for m in args.models:
        print(f"\n=== {m} ===", flush=True)
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, __file__, "--worker", m, "--data-dir", args.data_dir, "--n-prog", str(args.n_prog),
                            "--n-swea", str(args.n_swea), "--seed", str(args.seed)], capture_output=True, text=True, cwd=ROOT, timeout=7200)
        line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
        if not line:
            print("  실패:", (p.stderr or p.stdout)[-400:])
            results.append({"model": m, "error": (p.stderr or p.stdout)[-400:]})
            continue
        r = json.loads(line[7:])
        results.append(r)
        pr, sw = r["programmers"], r["swea"]
        print(f"  프로그래머스 {pr['pass']}/{pr['n']} (첫 시도 {pr['first_try']}, 평균 {pr['avg_sec']}s) | SWEA {sw['pass']}/{sw['n']} (첫 시도 {sw['first_try']}, 평균 {sw['avg_sec']}s)"
              f" | 적재 {r['load_sec']}s · 메모리 {r['ollama_ps_mb']}MB | 총 {time.monotonic() - t0:.0f}s", flush=True)
    out = ROOT / "evals" / "results" / f"coding-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n결과 저장:", out)


if __name__ == "__main__":
    main()
