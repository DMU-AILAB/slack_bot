#!/usr/bin/env bash
# Apps Script 프로젝트(공모전·코딩테스트·뉴스·봇 감시)에 clasp로 코드를 올린다.
# 사용: ./deploy.sh [프로젝트...]   (생략하면 .clasp.json이 있는 프로젝트 전체)   예: ./deploy.sh contest coding
# 환경: DRY=1 이면 파일 준비만 하고 push 하지 않는다.
#       PAUSED=1 이면 뉴스 스크립트를 '일시정지' 상태로 올린다(수집·전송 없이 다음 정기 실행 때 트리거를 모두 지움). 저장소의 원본은 바꾸지 않는다.
# 각 projects/<이름>/.clasp.json(스크립트 ID, 커밋 금지)이 있어야 한다.
set -euo pipefail
cd "$(dirname "$0")"

declare -A SRC=(
  [contest]="contest_linkareer.gs"
  [coding]="coding_notice.gs"
  [news]="news_aitimes_rss.gs"
  [watchdog]="watchdog.gs"
)
# 뉴스는 프로젝트 하나(시트 한 곳)가 인공지능신문·AI타임스·GeekNews를 모두 수집한다.
# watchdog(봇 멈춤 메일 알림)과 coding(문제 목록 웹 앱)은 웹 앱이라 push 뒤 projects/<이름>에서 clasp deploy -i <배포 ID>를 해야 doPost 변경이 반영된다(주소 유지).
# 코딩 문제의 슬랙 게시는 봇(src/coding/notice.py)이 한다.

targets=("$@")
if [ ${#targets[@]} -eq 0 ]; then
  for n in contest coding news watchdog; do
    if [ -f "projects/$n/.clasp.json" ]; then targets+=("$n"); else echo "… $n: .clasp.json 없음, 건너뜀"; fi
  done
fi

for n in "${targets[@]}"; do
  d="projects/$n"
  [ -f "$d/.clasp.json" ] || { echo "❌ $d/.clasp.json 없음"; exit 1; }
  rm -f "$d"/*.gs
  cp "${SRC[$n]}" "$d/"
  if [ "$n" != "watchdog" ]; then       # 제어판 스위치(control.gs)를 함께 올리고, 제어판 ID를 넣는다(ID 파일은 커밋하지 않음)
    cp control.gs "$d/"
    if [ -s control_sheet_id ]; then
      id=$(tr -d ' \n\r' < control_sheet_id)
      [[ "$id" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "❌ control_sheet_id 형식 오류"; exit 1; }
      sed -i "s/^var CONTROL_SHEET_ID_ = \"\";/var CONTROL_SHEET_ID_ = \"$id\";/" "$d/control.gs"
      grep -q '^var CONTROL_SHEET_ID_ = "[A-Za-z0-9_-]\+";' "$d/control.gs" || { echo "❌ 제어판 ID 넣기 실패"; exit 1; }
      echo "   🎛 제어판 스위치 연결"
    else
      echo "   … control_sheet_id 없음: 제어판 없이 올립니다(스위치 무시)"
    fi
  fi
  if [ "${PAUSED:-0}" = "1" ] && [ "$n" = "news" ]; then
    sed -i 's/^var PAUSED_ = false;/var PAUSED_ = true;/' "$d/${SRC[$n]}"
    grep -q '^var PAUSED_ = true;' "$d/${SRC[$n]}" || { echo "❌ PAUSED_ 치환 실패"; exit 1; }
    echo "   ⏸ 일시정지 상태로 올립니다"
  fi
  echo "== $n: $(ls "$d" | tr '\n' ' ')"
  if [ "${DRY:-0}" != "1" ]; then (cd "$d" && clasp push --force); fi
done
