"""임베딩 모델 비교: 같은 문서·같은 질문으로 검색 적중률과 '자료에 없는 질문'을 가르는 정도를 잰다.

  python evals/compare_embeddings.py [--models bge-m3 qwen3-embedding:0.6b] [--data-dir data-test] [-n 100] [--seed 7]

운영 인덱스는 바꾸지 않는다(읽기 전용). 인덱스에 이미 있는 문서(청크 본문)를 후보 모델로 메모리에서 다시 임베딩해 코사인으로 순위를 매긴다.
현재 모델(.env의 EMBED_MODEL)은 저장된 임베딩을 그대로 쓰고 질문만 임베딩한다. 결과는 evals/results/ 에 JSON으로 저장한다.

질문 종류(공모전은 모든 청크를 대상으로 검색):
  A. 제목을 대충 기억하고 묻기 — "{앞 4단어} 공모전" → 그 공고의 청크가 상위 5건에 있는가
  B. 항목을 묻기 — "{앞 4단어} 시상 내역" → 그 공고의 *시상 청크*가 상위 5건에 있는가 ("… 참가 자격"은 참가 대상 청크)
  C. 소식 — 제목 앞 60% → 그 기사가 상위 6건에 있는가
  (모델 이름 뒤에 @instruct 를 붙이면 질문 앞에 qwen3-embedding 권장 지시문을 붙여 비교한다. 문서 쪽은 그대로.)
  D. 자료에 없는 질문 — 공모전과 무관한 질문의 '가장 가까운 청크와의 거리'가 A의 질문보다 큰가(임계값으로 거를 수 있는 정도)
"""
import argparse
import json
import os
import random
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT_OF_SCOPE = ["로봇 요리 경진대회 있어?", "생물학 논문 공모전 있어?", "양자 컴퓨팅 해커톤 알려줘", "축구 선수 이적 소식 알려줘", "오늘 점심 메뉴 추천해줘",
                "주식 투자 대회 있어?", "요가 수업 일정 알려줘", "부동산 청약 공고 알려줘", "날씨가 어때?", "자동차 정비 자격증 시험 일정"]


def _norm(m):
    import numpy as np
    return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-9)


def embed_texts(model: str, texts: list[str], batch: int = 32, label: str = ""):
    import numpy as np
    from langchain_ollama import OllamaEmbeddings
    from src import config
    emb = OllamaEmbeddings(model=model, base_url=config.OLLAMA_HOST)
    out, t0 = [], time.monotonic()
    for i in range(0, len(texts), batch):
        out += emb.embed_documents(texts[i:i + batch])
        if (i // batch) % 10 == 0:
            print(f"  [{model}] {label} {min(i + batch, len(texts))}/{len(texts)} ({time.monotonic() - t0:.0f}s)", flush=True)
    return np.array(out), time.monotonic() - t0


INSTRUCT = "Instruct: 공모전·소식 채널 자료에서 질문과 관련된 내용을 찾아라\nQuery:"


def query_cost(model: str, texts: list[str], n: int = 20):
    """질문 1개를 임베딩하는 데 드는 시간(ms, 적재 후 n개 평균)과 ollama가 쓰는 메모리(MB)."""
    import requests
    from langchain_ollama import OllamaEmbeddings
    from src import config
    emb = OllamaEmbeddings(model=model, base_url=config.OLLAMA_HOST)
    emb.embed_query(texts[0])
    t0 = time.monotonic()
    for t in texts[1:n + 1]:
        emb.embed_query(t)
    ms = (time.monotonic() - t0) / n * 1000
    try:
        mem = {m["name"]: round(m["size"] / 1048576) for m in requests.get(f"{config.OLLAMA_HOST}/api/ps").json().get("models", [])}
        mb = next((v for k, v in mem.items() if k.startswith(model)), None)
    except Exception:
        mb = None
    return round(ms, 1), mb


def topk(qv, D, k):
    import numpy as np
    sims = D @ qv
    idx = np.argpartition(-sims, min(k, len(sims) - 1))[:k]
    idx = idx[np.argsort(-sims[idx])]
    return idx, 1 - sims[idx]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["bge-m3", "qwen3-embedding:0.6b"])
    ap.add_argument("--data-dir", default="data-test")
    ap.add_argument("-n", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    os.environ["BOT_DATA_DIR"] = args.data_dir
    os.environ["LANGSMITH_TRACING"] = "false"
    import numpy as np
    from evals import metrics as M
    from src import config
    from src.rag.store import get_store

    cur = config.EMBED_MODEL
    c = get_store("contest").get(include=["documents", "metadatas", "embeddings"])
    n = get_store("news").get(include=["documents", "metadatas", "embeddings"])
    cm, cd, cids = c["metadatas"], c["documents"], c["ids"]
    nm, nd = n["metadatas"], n["documents"]
    print(f"문서: 공모전 청크 {len(cd)}개, 소식 {len(nd)}개 | 현재 모델 {cur}")

    rnd = random.Random(args.seed)
    ov = [m for m in cm if m["section"] == "overview"]
    sample = []
    for m in rnd.sample(ov, len(ov)):
        short = M.shorten_title(m["title"])
        if len(short.split()) >= 2:
            sample.append((m["activity_id"], short))
        if len(sample) >= args.n:
            break
    sections = {}
    for i, m in enumerate(cm):
        sections.setdefault((m["activity_id"], m["section"]), []).append(i)
    by_act = {}
    for i, m in enumerate(cm):
        by_act.setdefault(m["activity_id"], []).append(i)
    qa = [(f"{s} 공모전", by_act[a], None) for a, s in sample]
    qb = [(f"{s} 시상 내역", sections[(a, "prize")], None) for a, s in sample if (a, "prize") in sections]
    qb += [(f"{s} 참가 자격", sections[(a, "eligibility")], None) for a, s in sample if (a, "eligibility") in sections]
    nsample = []
    for i in rnd.sample(range(len(nm)), len(nm)):
        toks = re.findall(r"[0-9A-Za-z가-힣]+", nm[i]["title"])
        if len(toks) >= 4:
            nsample.append((" ".join(toks[: max(3, int(len(toks) * 0.6))]), [i]))
        if len(nsample) >= args.n:
            break
    ov_idx = [i for i, m in enumerate(cm) if m["section"] == "overview"]

    results = {}
    doc_cache = {}
    for spec in args.models:
        model, _, variant = spec.partition("@")
        prefix = INSTRUCT if variant == "instruct" else ""
        print(f"\n=== {spec} ===", flush=True)
        if model == cur:
            Dc, tc = np.array(c["embeddings"]), 0.0
            Dn, tn = np.array(n["embeddings"]), 0.0
        elif model in doc_cache:
            (Dc, tc), (Dn, tn) = doc_cache[model]
        else:
            Dc, tc = embed_texts(model, cd, label="공모전")
            Dn, tn = embed_texts(model, nd, label="소식")
            doc_cache[model] = ((Dc, tc), (Dn, tn))
        Dc, Dn = _norm(Dc), _norm(Dn)
        dim = Dc.shape[1]

        def qvec(texts):
            Q, _ = embed_texts(model, [prefix + t for t in texts], batch=16, label="질문")
            return _norm(Q)

        QA, QB = qvec([q for q, _, _ in qa]), qvec([q for q, _, _ in qb])
        QN, QO = qvec([q for q, _ in nsample]), qvec(OUT_OF_SCOPE)
        a_all = sum(any(i in set(t) for i in topk(QA[k], Dc, 5)[0]) for k, (_, t, _) in enumerate(qa))
        Dov = Dc[ov_idx]
        a_ov = sum(any(ov_idx[i] in set(t) for i in topk(QA[k], Dov, 5)[0]) for k, (_, t, _) in enumerate(qa))
        b_hit = sum(any(i in set(t) for i in topk(QB[k], Dc, 5)[0]) for k, (_, t, _) in enumerate(qb))
        mrr_b = np.mean([next((1 / (r + 1) for r, i in enumerate(topk(QB[k], Dc, 20)[0]) if i in set(t)), 0.0) for k, (_, t, _) in enumerate(qb)])
        c_hit = sum(nsample[k][1][0] in set(topk(QN[k], Dn, 6)[0]) for k in range(len(nsample)))
        din = np.array([topk(QA[k], Dc, 1)[1][0] for k in range(len(qa))])
        dout = np.array([topk(QO[k], Dc, 1)[1][0] for k in range(len(OUT_OF_SCOPE))])
        auc = float(np.mean([(a < b) + 0.5 * (a == b) for a in din for b in dout]))
        ts = sorted(set(np.round(np.concatenate([din, dout]), 4)))
        best = max(((np.mean(din <= t) + np.mean(dout > t)) / 2, t) for t in ts)
        qms, qmb = query_cost(model, [q for q, _, _ in qa])
        results[spec] = {
            "query_ms": qms, "ollama_ps_mb": qmb, "dim": int(dim), "embed_sec_contest": round(tc, 1), "embed_sec_news": round(tn, 1),
            "A_title_recall@5_all_chunks_pct": M.pct(a_all, len(qa)), "A_title_recall@5_overview_only_pct": M.pct(a_ov, len(qa)),
            "B_section_recall@5_pct": M.pct(b_hit, len(qb)), "B_section_mrr@20": round(float(mrr_b), 3),
            "C_news_recall@6_pct": M.pct(c_hit, len(nsample)),
            "D_mean_nearest_dist_in_scope": round(float(din.mean()), 3), "D_mean_nearest_dist_out_of_scope": round(float(dout.mean()), 3),
            "D_auc_in_vs_out": round(auc, 3), "D_best_threshold": round(float(best[1]), 3), "D_best_balanced_acc_pct": round(100 * best[0], 1),
            "n": {"A": len(qa), "B": len(qb), "C": len(nsample), "D_out": len(OUT_OF_SCOPE)},
        }
        print(json.dumps(results[spec], ensure_ascii=False, indent=1), flush=True)

    out = ROOT / "evals" / "results" / f"embeddings-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"seed": args.seed, "models": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n결과 저장:", out)


if __name__ == "__main__":
    main()
