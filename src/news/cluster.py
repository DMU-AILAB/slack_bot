"""기사 군집화와 순위화 (상세구현명세서 8.2). 순수 함수라 가짜 임베딩으로 테스트할 수 있다."""
import math
from dataclasses import dataclass, field

import numpy as np

from src import config


@dataclass
class Cluster:
    members: list[int]          # 입력 인덱스
    n_articles: int
    n_sources: int
    newest_epoch: int
    score: float = 0.0
    central: list[int] = field(default_factory=list)     # 묶음 중심에 가까운 순서의 기사(있으면 대표 기사·링크를 이 순서로 고른다)
    earlier: int = 0            # 정기 게시: 앞선 정리에서 이미 다룬 같은 이야기 기사 수


def cluster_embeddings(emb: np.ndarray, threshold: float = config.CLUSTER_DISTANCE_THRESHOLD) -> list[int]:
    """코사인 거리 기준 응집 군집화. 2건 미만이면 각자 하나의 군집."""
    n = len(emb)
    if n < 2:
        return list(range(n))
    from sklearn.cluster import AgglomerativeClustering
    model = AgglomerativeClustering(n_clusters=None, distance_threshold=threshold, metric="cosine", linkage="average")
    return [int(x) for x in model.fit_predict(emb)]


def rank_clusters(labels: list[int], metas: list[dict], now_epoch: float, top_n: int) -> list[Cluster]:
    """점수 = 0.5*기사 수 + 0.3*매체 수 + 0.2*최신성. GeekNews가 수로 독식하지 않도록 기사 수는 로그로 완만하게."""
    grouped = groups(labels)
    max_n = max((len(v) for v in grouped), default=1)
    out = []
    for members in grouped:
        sources = {metas[i].get("source_name", "") for i in members}
        newest = max(int(metas[i].get("published_epoch", 0)) for i in members)
        days = max(0.0, (now_epoch - newest) / 86400)
        count_n = math.log1p(len(members)) / math.log1p(max_n)
        source_n = min(len(sources), 3) / 3
        score = 0.5 * count_n + 0.3 * source_n + 0.2 * math.exp(-days / 3)
        out.append(Cluster(members, len(members), len(sources), newest, score))
    out.sort(key=lambda c: (-c.score, -c.newest_epoch))
    return out[:top_n]


def groups(labels) -> list[list[int]]:
    """군집 번호 목록 → 번호별 입력 인덱스 묶음."""
    out: dict[int, list[int]] = {}
    for i, lb in enumerate(labels):
        out.setdefault(lb, []).append(i)
    return list(out.values())


def split_events(members: list[int], emb: np.ndarray, threshold: float = config.CLUSTER_CORE_THRESHOLD) -> list[list[int]]:
    """이야기 단위(0.35) 묶음을 사건 단위(0.25)로 다시 나눈 갈래들. 갈래마다 따로 이슈 후보가 된다.
    0.35 묶음에는 '모델 보안 수준 보고서'와 'AI가 찾은 암호 약점'처럼 주제만 같은 다른 사건이 함께 붙곤 해서,
    매체 수·요약·링크를 갈래 기준으로 정한다. 거리로 잘못 갈라진 같은 사건은 merge_same_events가 다시 합친다."""
    if len(members) < 2:
        return [list(members)]
    return [[members[j] for j in g] for g in groups(cluster_embeddings(np.asarray(emb)[members], threshold))]


def merge_same_events(parts: list[list[int]], metas: list[dict], emb: np.ndarray, judge, min_sources: int,
                      max_calls: int) -> tuple[list[list[int]], int]:
    """갈라진 갈래 중 같은 사건인 것을 다시 합친다. (합친 갈래들, 모델에게 물은 횟수)

    합쳤을 때 매체가 min_sources 이상이 되는 쌍만 묻는다(그렇지 않으면 합쳐도 게시 결과가 같다). 중심이 가까운 쌍부터 묻고
    max_calls에서 멈춘다. judge(기사 a, 기사 b) → True(같은 사건)/False/None(모름). 각 갈래는 중심에 가장 가까운 기사로 대표한다."""
    if len(parts) < 2 or max_calls <= 0:
        return parts, 0
    src = lambda ms: {metas[i].get("source_name", "") for i in ms}
    v = np.asarray(emb, dtype=float)
    cen = [v[p].mean(axis=0) / max(np.linalg.norm(v[p].mean(axis=0)), 1e-9) for p in parts]
    rep = [by_centrality(p, emb)[0] for p in parts]
    cand = sorted((1 - float(cen[a] @ cen[b]), a, b) for a in range(len(parts)) for b in range(a + 1, len(parts))
                  if len(src(parts[a]) | src(parts[b])) >= min_sources)
    root = list(range(len(parts)))
    def find(x):
        while root[x] != x:
            root[x] = root[root[x]]
            x = root[x]
        return x
    calls = 0
    for _, a, b in cand:
        if calls >= max_calls:
            break
        if find(a) == find(b):
            continue
        calls += 1
        if judge(metas[rep[a]], metas[rep[b]]):
            root[find(b)] = find(a)
    merged: dict[int, list[int]] = {}
    for k, p in enumerate(parts):
        merged.setdefault(find(k), []).extend(p)
    return list(merged.values()), calls


def by_centrality(members: list[int], emb: np.ndarray) -> list[int]:
    """묶음 중심(평균 방향)에 가까운 순서. 가장자리에 붙은 기사가 요약·링크에 쓰이지 않게 한다."""
    v = np.asarray(emb, dtype=float)[members]
    v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    c = v.mean(axis=0)
    sims = v @ (c / max(np.linalg.norm(c), 1e-9))
    return [members[j] for j in np.argsort(-sims, kind="stable")]


def pick_representatives(cluster: Cluster, metas: list[dict], k: int = config.SUMMARY_ARTICLES_PER_CLUSTER) -> list[int]:
    """서로 다른 매체를 먼저 고른다. 순서는 중심에 가까운 순(central이 있을 때), 없으면 최신순."""
    order = cluster.central or sorted(cluster.members, key=lambda i: -int(metas[i].get("published_epoch", 0)))
    picked, seen = [], set()
    for i in order:
        src = metas[i].get("source_name", "")
        if src not in seen:
            picked.append(i)
            seen.add(src)
    for i in order:
        if len(picked) >= k:
            break
        if i not in picked:
            picked.append(i)
    return picked[:k]
