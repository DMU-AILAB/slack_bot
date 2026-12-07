#!/usr/bin/env bash
# Apps Script 4개 프로젝트(공모전·SWEA·Programmers·뉴스)에 clasp로 코드를 올린다.
# 사용: ./deploy.sh [프로젝트...]   (생략하면 전체)   예: ./deploy.sh contest swea
# 환경: DRY=1 이면 파일 준비만 하고 push 하지 않는다.
#       PAUSED=1 이면 뉴스 스크립트를 '일시정지' 상태로 올린다(수집·게시 없이 다음 정기 실행 때 트리거를 모두 지움). 저장소의 원본은 바꾸지 않는다.
# 각 projects/<이름>/.clasp.json(스크립트 ID, 커밋 금지)이 있어야 한다.
set -euo pipefail
cd "$(dirname "$0")"

declare -A SRC=(
  [contest]="contest_linkareer.gs"
  [swea]="coding_swea.gs"
  [programmers]="coding_programmers.gs"
  [news]="news_aitimes_rss.gs"
)
# 뉴스는 프로젝트 하나(시트 한 곳)가 인공지능신문·AI타임스·GeekNews를 모두 수집한다.

targets=("$@"); [ ${#targets[@]} -eq 0 ] && targets=(contest swea programmers news)

for n in "${targets[@]}"; do
  d="projects/$n"
  [ -f "$d/.clasp.json" ] || { echo "❌ $d/.clasp.json 없음"; exit 1; }
  rm -f "$d"/*.gs
  cp "${SRC[$n]}" "$d/"
  if [ "${PAUSED:-0}" = "1" ] && [ "$n" = "news" ]; then
    sed -i 's/^var PAUSED_ = false;/var PAUSED_ = true;/' "$d/${SRC[$n]}"
    grep -q '^var PAUSED_ = true;' "$d/${SRC[$n]}" || { echo "❌ PAUSED_ 치환 실패"; exit 1; }
    echo "   ⏸ 일시정지 상태로 올립니다"
  fi
  echo "== $n: $(ls "$d" | tr '\n' ' ')"
  if [ "${DRY:-0}" != "1" ]; then (cd "$d" && clasp push --force); fi
done
