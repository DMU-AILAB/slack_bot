"""구글 시트 CSV 로더 (읽기 전용, 상세구현명세서 6.2). URL은 토큰처럼 취급해 로그에 찍지 않는다."""
import csv
import html
import io
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime

import requests
from urllib.parse import urlparse

from src import config
from src.common.text import norm_text, norm_url, parse_date, parse_dt, title_deadline

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- 다운로드
class SheetNotCsv(Exception):
    """CSV가 아니라 HTML(로그인·편집 화면)이 돌아온 경우. URL 값은 메시지에 넣지 않는다."""


def csv_url(url: str) -> str:
    """편집 화면 주소(/d/<id>/edit?…#gid=N)를 CSV 내보내기 주소로 바꾼다. 게시 주소(/d/e/…/pub)는 그대로 둔다."""
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]+)/(?:edit|view)", url)
    if not m or "/d/e/" in url:
        return url
    gid = re.search(r"gid=(\d+)", url)
    return f"https://docs.google.com/spreadsheets/d/{m[1]}/export?format=csv" + (f"&gid={gid[1]}" if gid else "")


def fetch_csv(url: str) -> list[dict]:
    r = requests.get(csv_url(url), timeout=config.HTTP_TIMEOUT_SEC)
    r.raise_for_status()
    r.encoding = "utf-8"
    if "html" in r.headers.get("content-type", "").lower() or r.text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        raise SheetNotCsv("시트 응답이 CSV가 아님: '웹에 게시'(CSV) 주소이거나 링크 공유가 켜져 있어야 함")
    return parse_csv_text(r.text)


def parse_csv_text(text: str) -> list[dict]:
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for raw in reader:
        # 헤더보다 칸이 많은 행은 DictReader가 키 None에 리스트로 담는다 → 버린다
        rows.append({k.strip(): (v or "").strip() for k, v in raw.items()
                     if isinstance(k, str) and not isinstance(v, list)})
    return rows


# ---------------------------------------------------------------- 공모전
@dataclass
class ContestRow:
    activity_id: str
    title: str
    url: str
    collected_at: datetime | None
    start: date | None
    deadline: date | None
    deadline_source: str  # sheet | title | none
    host: str = ""        # 시트 F열(링커리어 API의 organizationName). 비어 있으면 상세 페이지에서 보완
    targets: str = ""     # 시트 G열 '참가 대상'(링커리어 분류: 대상 제한 없음·대학생·직장인/일반인·청소년, 쉼표로 여럿)
    prize_man: int = 0    # 시트 H열 '시상 규모(만원)'
    benefits: str = ""    # 시트 I열 '혜택'(인턴/정규직채용, 기술 세미나 발표 …)
    interests: str = ""   # 시트 J열 '분야'(과학/공학/기술/IT …)
    apply_url: str = ""   # 시트 L열 '접수 링크'(링커리어 밖의 접수 페이지)
    poster: str = ""      # 시트 N열 '포스터'(이미지 주소). 2026-12-14부터 기록, 예전 행은 빈 값


def parse_contest_rows(rows: list[dict]) -> list[ContestRow]:
    out, skipped = [], 0
    for r in rows:
        url = norm_url(r.get("주소", ""))
        m = re.search(r"/activity/(\d+)", url)
        if not url.startswith("http") or not m:
            skipped += 1
            continue
        title = norm_text(r.get("공모전 제목", ""))
        collected = parse_dt(r.get("수집시간"))
        start = parse_date(r.get("시작일"))
        deadline, src = parse_date(r.get("마감일")), "sheet"
        if deadline is None:
            deadline = title_deadline(title, collected)
            src = "title" if deadline else "none"
        pm = re.sub(r"[^\d]", "", r.get("시상 규모(만원)", "") or "")
        out.append(ContestRow(m[1], title, url, collected, start, deadline, src, norm_text(r.get("주최", "")),
                              norm_text(r.get("참가 대상", "")), int(pm) if pm else 0, norm_text(r.get("혜택", "")),
                              norm_text(r.get("분야", "")), (r.get("접수 링크", "") or "").strip(), (r.get("포스터", "") or "").strip()))
    if skipped:
        log.warning("공모전 시트: 주소가 올바르지 않아 건너뛴 행 %d건", skipped)
    return out


# ---------------------------------------------------------------- 소식
@dataclass
class NewsRow:
    title: str
    url: str
    source_name: str
    collected_at: datetime | None
    summary: str = ""          # 시트의 '요약' 열(RSS 설명). 없으면 빈 문자열
    published_at: datetime | None = None   # 시트의 '발행시각' 열. 없으면 None(수집시간을 기준으로 쓴다)


def source_name_from_url(url: str) -> str:
    u = url.lower()
    if "aitimes.kr" in u:
        return "인공지능신문"
    if "aitimes.com" in u:
        return "AI TIMES"
    if "news.hada.io" in u:
        return "GeekNews"
    from src.sources.feeds import source_for_host      # 그 밖의 매체 탭: 주소의 도메인으로 매체를 안다
    return source_for_host(urlparse(u).netloc) or "기타"


def parse_news_rows(rows: list[dict]) -> list[NewsRow]:
    out, skipped = [], 0
    for r in rows:
        url = norm_url(r.get("주소", ""))
        if not url.startswith("http"):
            skipped += 1
            continue
        out.append(NewsRow(
            title=norm_text(html.unescape(r.get("기사 제목", "") or "")),            # 예전 행의 '&#8216;' 같은 남은 HTML 문자
            url=url,
            source_name=norm_text(r.get("매체", "")) or source_name_from_url(url),   # '기타 매체' 탭은 F열에 매체 이름이 있다
            collected_at=parse_dt(r.get("수집시간")),
            summary=norm_text(html.unescape(r.get("요약", "") or "")),
            published_at=parse_dt(r.get("발행시각")),
        ))
    if skipped:
        log.warning("소식 시트: 건너뛴 행 %d건", skipped)
    return out
