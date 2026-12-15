"""상태·캐시 JSON 파일 읽기/쓰기.

쓰기는 같은 폴더의 임시 파일에 다 쓴 뒤 바꿔치기한다(os.replace). 쓰는 도중 전원이 꺼져도(2026-12-14 NAS 재부팅)
기존 파일이 반쯤 쓰인 채로 남지 않는다. 깨진 상태 파일은 '오늘 이미 게시함' 기록을 잃어 같은 글을 다시 올리거나,
색인 해시를 잃어 기사 수천 건을 처음부터 다시 임베딩하게 만든다.
"""
import json
import os
import threading
from pathlib import Path


def read_json(path: Path, default=None):
    """없거나 깨졌으면 default."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj, indent: int | None = None) -> None:
    write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent))


def write_text(path: Path, text: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")      # 스레드·프로세스가 같은 임시 파일을 쓰지 않게
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())                              # 바꿔치기 전에 내용이 디스크에 닿게
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
