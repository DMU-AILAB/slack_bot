"""Chroma 벡터스토어 래퍼. 코사인 거리, 문서 ID로 upsert."""
import hashlib
import json
import logging
from functools import lru_cache

from src import config
from src.common.files import read_json, write_json, write_text

log = logging.getLogger(__name__)
HASH_FILE = config.CACHE_DIR / "index_hash.json"
EMBED_LOCK_BATCH = 8


@lru_cache(maxsize=1)
def embeddings():
    from langchain_ollama import OllamaEmbeddings

    from src.model_gate import GATE

    class _Embeddings(OllamaEmbeddings):
        def embed_query(self, text: str) -> list[float]:        # 질문에만 지시문을 붙인다(문서 임베딩은 그대로)
            with GATE.hold(urgent=True):                        # 질문 임베딩은 짧으므로 긴 생성 호출보다 먼저
                return super().embed_query(config.EMBED_QUERY_PREFIX + text)

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            # 색인 갱신의 문서 임베딩은 작은 묶음마다 잠금을 풀어, 그 사이 질문이 끼어들 수 있게 한다(파이에서 8건 약 30~40초)
            out: list[list[float]] = []
            for i in range(0, len(texts), EMBED_LOCK_BATCH):
                with GATE.hold():
                    out += super().embed_documents(texts[i:i + EMBED_LOCK_BATCH])
            return out

    extra = {"num_ctx": config.EMBED_NUM_CTX} if config.EMBED_NUM_CTX else {}
    return _Embeddings(model=config.EMBED_MODEL, base_url=config.OLLAMA_HOST, **extra)


@lru_cache(maxsize=4)
def get_store(name: str):
    from langchain_chroma import Chroma
    config.CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return Chroma(collection_name=name, embedding_function=embeddings(),
                  persist_directory=str(config.CHROMA_DIR),
                  collection_metadata={"hnsw:space": "cosine"})


def clean_meta(meta: dict) -> dict:
    """Chroma는 str/int/float/bool만 허용한다. None은 빈 값으로."""
    out = {}
    for k, v in meta.items():
        if v is None:
            out[k] = 0 if k.endswith("_ts") or k.endswith("_epoch") else ""
        elif isinstance(v, (str, int, float, bool)):
            out[k] = v
        else:
            out[k] = str(v)
    return out


def _hashes() -> dict:
    return read_json(HASH_FILE) or {}


def upsert_changed(name: str, docs: list[tuple[str, str, dict]], batch: int = 32) -> tuple[int, int]:
    """(id, text, meta) 목록 중 내용이 바뀐 것만 임베딩해서 upsert한다. (바뀐 수, 전체 수) 반환."""
    hashes = _hashes()
    changed = []
    for did, text, meta in docs:
        h = hashlib.sha1((text + json.dumps(meta, sort_keys=True, default=str)).encode()).hexdigest()
        if hashes.get(f"{name}:{did}") != h:
            changed.append((did, text, meta, h))
    if changed:
        store = get_store(name)
        # 본문은 그대로이고 메타데이터만 바뀐 문서(예: 시트에 새 칸이 채워짐)는 다시 임베딩하지 않고 메타데이터만 고친다
        old = store.get(ids=[d for d, _, _, _ in changed], include=["documents"])
        stored = dict(zip(old["ids"], old["documents"]))
        meta_only = [c for c in changed if stored.get(c[0]) is not None and stored[c[0]] == c[1]]
        same = {c[0] for c in meta_only}
        if meta_only:
            store._collection.update(ids=[d for d, _, _, _ in meta_only], metadatas=[clean_meta(m) for _, _, m, _ in meta_only])
            for d, _, _, h in meta_only:
                hashes[f"{name}:{d}"] = h
        changed_text = [c for c in changed if c[0] not in same]
        for i in range(0, len(changed_text), batch):
            part = changed_text[i:i + batch]
            store.add_texts(texts=[t for _, t, _, _ in part], metadatas=[clean_meta(m) for _, _, m, _ in part],
                            ids=[d for d, _, _, _ in part])
            for d, _, _, h in part:
                hashes[f"{name}:{d}"] = h
        write_json(HASH_FILE, hashes)
        _wrote(name)
    return len(changed), len(docs)


def delete_older(name: str, field: str, before_epoch: int) -> int:
    """field(에포크 초)가 before_epoch보다 이른 문서를 지우고 지운 수를 돌려준다. 0(시각 모름)은 지우지 않는다."""
    store = get_store(name)
    where = {"$and": [{field: {"$lt": int(before_epoch)}}, {field: {"$gt": 0}}]}
    ids = store.get(where=where, include=[])["ids"]
    if not ids:
        return 0
    for i in range(0, len(ids), 500):
        store.delete(ids=ids[i:i + 500])
    hashes = _hashes()
    for d in ids:
        hashes.pop(f"{name}:{d}", None)
    write_json(HASH_FILE, hashes)
    _wrote(name)
    return len(ids)


def _stamp_file():
    return config.CACHE_DIR / "embed_model.txt"


def stamped_embed_model() -> str | None:
    """이 인덱스를 만들 때 쓴 임베딩 모델 이름. 기록이 없으면 None."""
    try:
        return _stamp_file().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def stamp_embed_model() -> None:
    write_text(_stamp_file(), config.EMBED_MODEL)


def reset_all() -> None:
    import shutil
    shutil.rmtree(config.CHROMA_DIR, ignore_errors=True)
    HASH_FILE.unlink(missing_ok=True)
    _stamp_file().unlink(missing_ok=True)
    get_store.cache_clear()
    _MEMO.clear()
    try:                                     # 이미 열려 있던 연결이 지워진 파일을 계속 가리키지 않게 한다
        from chromadb.api.shared_system_client import SharedSystemClient
        SharedSystemClient.clear_system_cache()
    except ImportError:
        pass


# ---------------------------------------------------------------- 색인 읽기 결과 재사용
_MEMO: dict[tuple[str, str], tuple[object, tuple, object]] = {}
_WRITES: dict[str, int] = {}                          # 컬렉션마다 이 프로세스에서 쓴 횟수(memo가 바뀐 것을 알아채게)


def _wrote(name: str) -> None:
    _WRITES[name] = _WRITES.get(name, 0) + 1


def memo(store, name: str, what: str, build):
    """같은 색인 상태면 build(store) 결과를 재사용한다. 질문마다 컬렉션 전체를 읽던 것(NAS에서 소식 1.5초, 공모전 0.8초)을
    색인이 바뀔 때만 다시 읽게 한다. 상태 = (같은 스토어 객체, 이 프로세스의 쓰기 횟수, 문서 수, 마지막 갱신 시각).
    쓰기 횟수는 문서 수가 그대로인 고침(메타데이터만 바뀜)을, 문서 수·갱신 시각은 다른 프로세스(index.py)의 쓰기를 잡는다.
    값은 (name, what)마다 하나만 두고 덮어쓰므로 쌓이지 않는다. 돌려받은 값은 고치지 말 것(다음 질문과 함께 쓴다)."""
    from src.rag import state as rstate
    coll = getattr(store, "_collection", None)
    if coll is None:                                  # 테스트용 가짜 스토어 등
        return build(store)
    key = (_WRITES.get(name, 0), coll.count(), rstate.last_refresh(name))
    hit = _MEMO.get((name, what))
    if hit is not None and hit[0] is store and hit[1] == key:   # id()는 지워진 객체의 번호를 다시 쓸 수 있어 객체 자체로 비교
        return hit[2]
    val = build(store)
    _MEMO[(name, what)] = (store, key, val)
    return val
