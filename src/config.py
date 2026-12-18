"""환경변수와 상수 (상세구현명세서 4장). 비밀값은 .env에서만 읽고 출력하지 않는다."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


# 테스트 채널을 쓸 때 운영 데이터와 섞이지 않도록 BOT_DATA_DIR=data-test 처럼 분리한다.
_data = env("BOT_DATA_DIR")
DATA_DIR = (ROOT / _data if _data and not Path(_data).is_absolute() else Path(_data)) if _data else ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
CHROMA_DIR = DATA_DIR / "chroma"
STATE_FILE = DATA_DIR / "state.json"
CHECKPOINT_DB = DATA_DIR / "checkpoints.sqlite"
LOG_DIR = ROOT / "logs"


# --- 모델 ---
GEN_MODEL = env("GEN_MODEL", "qwen3:1.7b")   # 2026-12-08 gemma3:1b → qwen3:1.7b(근거 밖 표현 33%→22%, NAS에서 bge-m3와 함께 올라감)
EMBED_MODEL = env("EMBED_MODEL", "bge-m3")
# qwen3-embedding은 질문과 문서를 다르게 임베딩하도록 학습돼, 질문 앞에 지시문을 붙이면 항목별 찾기가 84.5% → 96%로 올랐다(docs/최종보고서.md).
# EMBED_MODEL만 바꿔도 되도록 이 모델이면 아래 두 값의 기본을 알아서 맞춘다. 다른 모델은 지시문 없음·모델 기본 컨텍스트.
_QWEN_EMBED = (EMBED_MODEL or "").startswith("qwen3-embedding")
_QWEN_INSTRUCT = "Instruct: 공모전·소식 채널 자료에서 질문과 관련된 내용을 찾아라\nQuery:"
# 질문 앞에 붙이는 지시문(문서에는 붙이지 않음). 줄바꿈은 \n 로 적는다. 빈 값이면 기본(위 규칙).
EMBED_QUERY_PREFIX = (env("EMBED_QUERY_PREFIX", _QWEN_INSTRUCT if _QWEN_EMBED else "") or "").replace("\\n", "\n")
# 임베딩 호출의 컨텍스트 길이(토큰). 0이면 모델 기본값. 청크가 500자 안팎이라 1024면 충분하다.
# qwen3-embedding은 기본(32768)이면 메모리를 2.3GB 잡고 1024면 1.0GB다(bge-m3는 1.2GB).
EMBED_NUM_CTX = env_int("EMBED_NUM_CTX", 1024 if _QWEN_EMBED else 0)
# 소식 주제 검색에서 이보다 먼 기사는 관련 없다고 본다(코사인 거리, 임베딩 모델마다 분포가 달라 따로 잰 값).
# qwen3-embedding(+지시문): 범위 안 주제는 가장 먼 기사도 0.557 이하, 범위 밖 주제('비트코인'·'주식')는 가장 가까운 기사가 0.50~0.54부터. bge-m3: 0.62.
NEWS_TOPIC_MAX_DISTANCE = float(env("NEWS_TOPIC_MAX_DISTANCE", "0.56" if _QWEN_EMBED else "0.62") or 0.62)
# 이 거리 이하는 의미만으로 관련 있다고 보고, 그보다 먼 구간은 주제어가 기사 제목·요약에 실제로 들어 있을 때만 인정한다
# (짧고 추상적인 주제어 '규제'는 맞는 기사도 0.58로 멀게 나오므로, 낱말이 실제로 있으면 NEWS_TOPIC_LOOSE까지 허용)
NEWS_TOPIC_STRICT = NEWS_TOPIC_MAX_DISTANCE - 0.09 if _QWEN_EMBED else NEWS_TOPIC_MAX_DISTANCE
NEWS_TOPIC_LOOSE = NEWS_TOPIC_MAX_DISTANCE + 0.08 if _QWEN_EMBED else NEWS_TOPIC_MAX_DISTANCE
OLLAMA_HOST = env("OLLAMA_HOST", "http://localhost:11434")
# 생각(추론) 모드: qwen3 같은 모델은 답하기 전에 길게 생각해 같은 질문이 6배(23초 vs 3.7초) 걸린다.
# auto = 모델 이름이 qwen3로 시작하면 끔 / off = 항상 끔 / on = 건드리지 않음(생각 모드가 없는 모델에 off를 주면 오류가 날 수 있음)
GEN_THINK = (env("GEN_THINK", "auto") or "auto").lower()
def think_off(model: str) -> bool:
    """이 모델을 부를 때 생각 모드를 끌지. 요약 모델과 같은 사건 확인 모델이 다를 수 있어 모델마다 따진다."""
    return GEN_THINK == "off" or (GEN_THINK == "auto" and (model or "").lower().startswith("qwen3"))

NUM_CTX = env_int("NUM_CTX", 2048)               # qwen3는 문맥 길이만큼 메모리를 더 쓴다. 요약 입력은 약 500~1050토큰(2026-12-18 NAS 실측)이라 2048로 충분(NAS 메모리 여유 확보)
GEN_TEMPERATURE = 0.2
GEN_NUM_PREDICT = env_int("GEN_NUM_PREDICT", 400)
LLM_TIMEOUT_SEC = env_int("LLM_TIMEOUT_SEC", 120)      # 느린 CPU에서는 300 정도로

# --- 검색·분할 ---
REFRESH_INTERVAL_MIN = env_int("REFRESH_INTERVAL_MIN", 60)
CHUNK_SIZE, CHUNK_OVERLAP = 500, 50
TOP_K_CONTEST, TOP_K_NEWS = 5, 6

# --- 소식 ---
NEWS_DEFAULT_DAYS = 7
NEWS_KEEP_DAYS = env_int("NEWS_KEEP_DAYS", 90)   # 이보다 오래된 기사는 색인에서 지운다(2026-12-15: 3달. 질문 기본 범위는 7일, 정기 게시는 최대 80시간)
CACHE_KEEP_DAYS = env_int("CACHE_KEEP_DAYS", 90)  # 기사 본문·검색·요약·공모전 상세 캐시 파일도 이만큼 지나면 지운다(필요하면 다시 읽음)
NEWS_TOP_N, NEWS_MAX_N = 3, 5
CLUSTER_DISTANCE_THRESHOLD = 0.35      # 이야기 단위로 묶는 기준(2026-12-08 라벨 314쌍으로 재서 유지: 0.38부터는 다른 사건이 덩어리로 뭉침)
CLUSTER_CORE_THRESHOLD = 0.25          # 정기 게시: 0.35 묶음을 이 기준으로 다시 나눠 갈래(같은 사건 단위)마다 따로 이슈 후보로
# 정기 게시: 사건 단위로 갈라진 갈래 중 합치면 뜨거운 감자 기준을 넘는 쌍만 모델에게 "같은 사건인가"를 물어 같으면 다시 합친다
# 모델이 없거나 꺼져 있으면 답이 None이라 합치지 않고 거리 기준만으로 계속한다(켜 둬도 안전)
DIGEST_EVENT_CHECK = (env("DIGEST_EVENT_CHECK", "true") or "true").lower() == "true"
# 2026-12-08 비교(라벨 60쌍·사흘치 게시): qwen3:1.7b ≈ exaone3.5:2.4b(비상업 라이선스) ≫ 1.5B 이하(전부 '다름')·gemma3:1b(전부 '같음')
EVENT_CHECK_MODEL = env("EVENT_CHECK_MODEL", "") or "qwen3:1.7b"
DIGEST_EVENT_CHECK_MAX_CALLS = env_int("DIGEST_EVENT_CHECK_MAX_CALLS", 30)    # 한 번 게시할 때 모델 확인 최대 횟수(NAS 시간 상한)
SUMMARY_ARTICLES_PER_CLUSTER = 4
# 봇은 시트만 읽는다(수집은 Apps Script). 아래 직접 읽기는 시트에 없던 예전 방식이라 기본으로 끈다.
TRACE_BACKGROUND = (env("TRACE_BACKGROUND", "false") or "false").lower() == "true"   # 백그라운드 작업의 모델 호출도 LangSmith에 추적(기본: 사용자 질문만)
NEWS_FETCH_BUDGET_SEC = 40      # 질문 답변에서 기사 본문 읽기에 쓰는 최대 시간(사이트의 Crawl-delay를 지키면 건당 수십 초가 걸릴 수 있음)
NEWS_BODY_FETCH_MAX = 12          # 질문 답변 한 번에 기사 본문을 여는 최대 건수(사용자가 기다리므로 제한)

# --- 뉴스 RSS 직접 수집 (src/sources/feeds.py) ---
# 기본은 꺼짐: 11개 매체는 Apps Script가 매시간 시트에 모으고 봇은 시트를 읽는다. 켜면(true) 봇도 피드를 직접 읽어
# data/news_feed.json 에 쌓고 색인·정기 게시에 더한다(시트 수집이 멈췄을 때의 비상용).
FEED_POLL_ENABLED = (env("FEED_POLL_ENABLED", "false") or "false").lower() == "true"
FEED_RETENTION_DAYS = env_int("FEED_RETENTION_DAYS", 60)

# --- 봇 멈춤 메일 알림 (src/heartbeat.py, app_script/watchdog.gs) ---
# 봇이 주기마다 Apps Script 웹 앱에 '살아 있음' 신호를 보내고, 신호가 끊기면 Apps Script가 메일을 보낸다. 주소가 없으면 꺼짐(테스트 모드에서도 꺼짐)
HEARTBEAT_URL = env("HEARTBEAT_URL", "") or ""
HEARTBEAT_TOKEN = env("HEARTBEAT_TOKEN", "") or ""
HEARTBEAT_INTERVAL_SEC = env_int("HEARTBEAT_INTERVAL_SEC", 300)

# --- 정기 소식 게시 (평일 아침 한 번 정리) ---
# 여러 대에서 켜 두면 중복 게시되므로 기본은 꺼짐. 상시 운영하는 한 곳에서만 .env에 DIGEST_ENABLED=true
DIGEST_ENABLED = (env("DIGEST_ENABLED", "false") or "false").lower() == "true"
# --- 공모전 게시 (수집은 Apps Script가 시트에, 게시는 봇이: src/contest/notice.py) ---
# 정기 소식처럼 여러 대에서 켜면 중복 게시되므로 기본은 꺼짐. 상시 운영하는 한 곳에서만 .env에 CONTEST_POST_ENABLED=true
CONTEST_POST_ENABLED = (env("CONTEST_POST_ENABLED", "false") or "false").lower() == "true"
CONTEST_POST_AT = (9, 0)                                    # 평일 이 시각 이후 하루 한 번, 그동안 시트에 쌓인 새 공고를 올린다(2026-12-15: 소식·코딩과 같은 09시)
CONTEST_WEEKDAYS = (0, 1, 2, 3, 4)
CONTEST_LATE_MIN = env_int("CONTEST_LATE_MIN", 480)        # 봇이 늦게 켜져도 이 시간 안이면 그날 올린다
CONTEST_POLL_MIN = env_int("CONTEST_POLL_MIN", 5)           # 올릴 때가 되었는지 확인하는 간격(시트는 올릴 때만 읽는다)
CONTEST_CATCHUP_DAYS = env_int("CONTEST_CATCHUP_DAYS", 3)   # 봇이 꺼져 있던 동안 기록된 공고도 이 기간 안이면 켜질 때 올린다
# --- 코딩테스트 오늘의 문제 (문제 목록은 시트, 게시는 봇: src/coding/notice.py) ---
# 시트는 코딩 Apps Script 웹 앱(app_script/coding_notice.gs의 doPost)을 거쳐 읽고, 보낸 문제는 NAS에 남긴 뒤 시트에도 '완료'를 적는다.
CODING_POST_ENABLED = (env("CODING_POST_ENABLED", "false") or "false").lower() == "true"
CODING_HOOK_URL = env("CODING_HOOK_URL", "") or ""          # 웹 앱 주소(로그에 남기지 않는다)
CODING_HOOK_TOKEN = env("CODING_HOOK_TOKEN", "") or ""      # 32자 이상. 웹 앱이 처음 받은 토큰을 등록한다
# 기수별 채널(2026-12-17): 기수 채널은 시작(입학) 연도에 1년 탭(입문), 다음 해 2년(초급), 그다음 해 3년(중급)을 보내고 멈춘다.
# 채널 이름은 패턴으로 해마다 계산한다: CODING_FIRST_COHORT="5=2026"(5기가 2026년 입학) → 2027년은 5기(2년 탭)·6기(1년 탭),
# 2028년은 5기·6기·7기 … 새 기수는 패턴대로 채널(#코딩테스트-7기)을 만들고 봇을 초대하기만 하면 된다. 5기보다 앞 기수에는 보내지 않는다.
def _pattern(raw: str) -> str:
    """채널 이름 패턴. {n}(기수) 말고 다른 중괄호가 있거나 {n}이 없으면 기본값(잘못된 설정으로 봇이 멈추지 않게)."""
    try:
        if "{n}" in raw and raw.format(n=1):
            return raw.strip().lstrip("#")
    except (KeyError, IndexError, ValueError):
        pass
    return "코딩테스트-{n}기"


def _first_cohort(raw: str) -> tuple[int, int]:
    """"기수=입학 연도" → (기수, 연도). 읽을 수 없으면 (5, 2026)."""
    n, _, y = raw.partition("=")
    return (int(n), int(y)) if n.strip().isdigit() and y.strip().isdigit() else (5, 2026)


CODING_CHANNEL_PATTERN = _pattern(env("CODING_CHANNEL_PATTERN", "") or "코딩테스트-{n}기")
CODING_FIRST_COHORT = _first_cohort(env("CODING_FIRST_COHORT", "") or "5=2026")   # (기수, 입학 연도)


# 패턴을 쓰지 않을 때만: "시작 연도=채널 이름"을 쉼표로 직접 적는다(적으면 패턴 대신 이것만 쓴다).
def _cohorts(raw: str) -> tuple[tuple[int, str], ...]:
    out = []
    for part in raw.split(","):
        y, _, name = part.partition("=")
        if y.strip().isdigit() and name.strip():
            out.append((int(y.strip()), name.strip().lstrip("#")))
    return tuple(sorted(out))


CODING_COHORTS = _cohorts(env("CODING_COHORTS", "") or "")
CODING_POST_AT = (9, 0)                                     # 평일 이 시각 이후 하루 한 번
CODING_WEEKDAYS = (0, 1, 2, 3, 4)
# 보내는 달(학기 중만). .env의 CODING_MONTHS="3,4,5,6,9,10,11,12"처럼 바꿀 수 있다. 방학(1·2·7·8월)에는 보내지 않고, 다음 학기에 이어서 보낸다.
CODING_START_DATE = env("CODING_START_DATE", "2027-03-01") or ""   # 이 날짜(YYYY-MM-DD)부터 보낸다. 비우면 바로. 2026-12-17: 2027학년도 1학기에 처음부터 시작
CODING_SKIP_HOLIDAYS = (env("CODING_SKIP_HOLIDAYS", "true") or "true").lower() == "true"   # 한국 공휴일(대체공휴일 포함)에는 보내지 않음
CODING_MONTHS = tuple(int(m) for m in (env("CODING_MONTHS", "3,4,5,6,9,10,11,12") or "").split(",") if m.strip().isdigit())
CODING_LATE_MIN = env_int("CODING_LATE_MIN", 480)          # 봇이 늦게 켜져도 이 시간 안이면 그날 문제를 보낸다(그 뒤면 건너뜀)
CODING_POLL_MIN = 5
# 봇 제어판 시트('제어' 탭)의 CSV 주소. 있으면 봇 답변·정기 게시를 시트 체크박스로 끄고 켠다(src/control.py). URL은 로그에 남기지 않는다
CONTROL_SHEET_CSV = env("CONTROL_SHEET_CSV", "") or ""
# 자주 묻는 이슈 요약을 시작 직후·소식 갱신 때마다 미리 만들어 둘지. 파이에서는 요약 한 번에 2분 안팎이라 한동안 껐지만,
# 같은 기사 묶음의 요약을 다시 쓰게 되면서(2026-12-18) 갱신마다 새로 요약할 이슈는 0~1개라 파이에서도 켠다.
# 그동안 모델이 필요한 질문은 예상 시간 안내를 보고 기다리고, 목록 질문은 모델 호출 사이에 끼어 답한다.
NEWS_WARM_ENABLED = (env("NEWS_WARM_ENABLED", "true") or "true").lower() == "true"
DIGEST_POST_AT = (9, 0)                                     # 평일 이 시각에 하루 한 번(2026-12-15: 공모전·코딩과 같은 09시). 게시 직전에 시트를 다시 읽으므로 그때까지 수집된 기사가 들어간다
DIGEST_WEEKDAYS = (0, 1, 2, 3, 4)
DIGEST_MIN_SOURCES = env_int("DIGEST_MIN_SOURCES", 4)   # '뜨거운 감자' 기준: 새 기사를 쓴 서로 다른 매체 수(2026-12-15 3→4. 3곳이면 평일에도 10개를 넘는 날이 잦았다)
DIGEST_BIG_MIN_SOURCES = env_int("DIGEST_BIG_MIN_SOURCES", 5)        # '엄청 뜨거운 감자'(대형 이슈) 기준: 새 기사를 쓴 서로 다른 언론 수
DIGEST_MAX_ISSUES = 10            # 정기 게시에 싣는 뜨거운 감자 최대 수(함께 다룬 매체가 많은 순). 주말에 기사가 몰려도 게시물 길이는 이것으로 묶인다
DIGEST_MODEL_ISSUES = DIGEST_MAX_ISSUES   # 그중 모델이 요약하는 수(NAS에서 건당 약 42초). 넘는 것은 기사 자신의 설명 첫 문장
# 정기 게시는 기다리는 사람이 없으므로 요약할 이슈의 대표 기사 본문을 모두 연다(이슈 수 × 이슈당 대표 기사 수). 요청 간 1초 지연과 robots.txt는 그대로 지킨다
DIGEST_BODY_FETCH_MAX = DIGEST_MODEL_ISSUES * SUMMARY_ARTICLES_PER_CLUSTER
DIGEST_FETCH_BUDGET_SEC = 300      # 정기 게시에서 기사 본문 읽기에 쓰는 최대 시간
DIGEST_LATE_MIN = 120             # 봇이 늦게 켜져도 예정 시각 이후 이 시간 안이면 게시

# --- 공모전 ---
# 상세 페이지는 시트에 없는 것을 물을 때(공모 주제·심사 기준 등)만 읽는다. 색인 때 미리 읽기는 기본으로 끈다(시트에 대상·상금·분야가 있음).
CONTEST_PREFETCH_DETAIL = (env("CONTEST_PREFETCH_DETAIL", "false") or "false").lower() == "true"
ENRICH_UNKNOWN_DEADLINE = (env("ENRICH_UNKNOWN_DEADLINE", "false") or "false").lower() == "true"   # 마감일 빈 공고의 상세 읽기(시트 백필이 채운다)
ENRICH_RECENT_DAYS = 45          # 마감일 미상 공고를 '모집 중일 수 있음'으로 보는 기간(검색 필터가 쓴다. 바꾸면 안 됨)
ENRICH_BACKFILL_DAYS = env_int("ENRICH_BACKFILL_DAYS", 45)   # 마감일이 빈 공고의 상세 페이지를 읽는 범위. 과거 행의 마감일을 한 번 채울 때만 크게(예: 400)
ENRICH_MAX_PER_RUN = 30

# --- MCP 도구 ---
MCP_ENABLED = (env("MCP_ENABLED", "true") or "true").lower() == "true"     # false면 MCP 서버 없이 같은 함수를 직접 호출한다(--no-mcp)

# --- 외부 요청 ---
HTTP_TIMEOUT_SEC = 20
HTTP_DELAY_SEC = 1.0
HTTP_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (compatible; news-feed-reader)"   # 프로젝트·사용자 정보는 넣지 않는다

# --- 수상작 분석 ---
SEARCH_PROVIDER = env("SEARCH_PROVIDER", "naver")
SEARCH_TOP_K = 8
SEARCH_MAX_QUERIES = 3
WINNERS_MAX_PAGES = 5
WINNERS_MIN_ENTRIES, WINNERS_MIN_SOURCES = 2, 2
SEARCH_CACHE_HOURS = 24

# --- 슬랙 ---
MAX_CHARS_PER_MESSAGE = 3500
PENDING_TTL_MIN = 10
CHECKPOINT_TTL_DAYS = 7                     # 이 기간 동안 쓰지 않은 스레드의 대화 기억은 지운다(src/thread_memory.py)
PROGRESS_MIN_INTERVAL_SEC = 1.0
# 이만큼 넘게 걸린 답(또는 예상 시간을 안내한 답)은 '읽는 중…' 메시지를 고쳐 쓰지 않고 새 메시지로 올린다(고쳐 쓴 메시지는 알림이 가지 않는다)
NOTIFY_AFTER_SEC = env_int("NOTIFY_AFTER_SEC", 60)
# 이슈 하나를 새로 요약하는 예상 시간(초). 2026-12-18 NAS 실측: 입력 약 1000토큰 읽기 1분 45초~2분 + 문장 쓰기 25~45초. 실행 중에는 실제 잰 값으로 바뀐다
NEWS_SUMMARY_EST_SEC = env_int("NEWS_SUMMARY_EST_SEC", 150)

# 내부 키 → 슬랙 채널 이름. 테스트 때는 환경변수로 바꾼다.
#   CHANNEL_NAME_ALL=봇-테스트            두 채널 모두 한 채널로 (파서는 형식이 맞는 메시지만 읽음)
#   CHANNEL_NAME_CONTEST / _NEWS           채널별로 따로 지정  (코딩테스트 기능은 2026-12-08 제거)
DEFAULT_CHANNEL_NAMES = {"contest": "2-공모전", "news": "인공지능-소식"}
CHANNEL_NAMES = {
    k: env(f"CHANNEL_NAME_{k.upper()}") or env("CHANNEL_NAME_ALL") or v for k, v in DEFAULT_CHANNEL_NAMES.items()
}
TEST_CHANNEL_NAME = env("TEST_CHANNEL_NAME", "봇-테스트")

SHEET_URL_VARS = {
    "contest": "SHEET_CSV_CONTEST",
    "news_inai": "SHEET_CSV_NEWS_INAI",             # 뉴스 시트 한 파일의 '인공지능신문' 탭
    "news_aitimes": "SHEET_CSV_NEWS_AITIMES",       # 같은 파일의 'AI TIMES' 탭
    "news_geeknews": "SHEET_CSV_NEWS_GEEKNEWS",     # 선택: 있으면 GeekNews를 시트에서도 읽음(수집 스크립트 'GeekNews' 탭)
    "news_extra": "SHEET_CSV_NEWS_EXTRA",           # 선택: 그 밖의 매체 탭들(AI포스트 등 8곳, 매체마다 탭)의 CSV 주소를 쉼표로 이어서. 봇이 꺼져 있던 동안의 기사도 채운다
}
OPTIONAL_SHEETS = {"news_geeknews", "news_extra"}


def sheet_url(key: str) -> str | None:
    return env(SHEET_URL_VARS[key])


def missing_env(names: list[str]) -> list[str]:
    """비어 있는 변수의 이름만 돌려준다(값은 다루지 않음)."""
    return [n for n in names if not env(n)]


APP_REQUIRED = [
    "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "LANGSMITH_API_KEY", "LANGSMITH_TRACING",
    "GEN_MODEL", "EMBED_MODEL", *[v for k, v in SHEET_URL_VARS.items() if k not in OPTIONAL_SHEETS],
]


def ensure_dirs() -> None:
    for d in (DATA_DIR, CACHE_DIR, CHROMA_DIR, LOG_DIR,
              CACHE_DIR / "articles", CACHE_DIR / "contests", CACHE_DIR / "search"):
        d.mkdir(parents=True, exist_ok=True)
