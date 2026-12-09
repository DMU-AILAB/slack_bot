# 제출 캡처

최종 제출 안내서의 캡처 3종과 추가 확인 장면입니다. **이 그림들은 화면을 직접 캡처한 것이 아니라, 실제 실행 출력(텍스트)을 그림 파일로 옮긴 것입니다**(각 그림 아래에도 적혀 있습니다). 내용은 2026-12-10에 운영 데이터(공모전 184건, 소식 매체 10곳, 생성 모델 `qwen3:1.7b`)로 실제로 실행한 결과 그대로이고, 원문 텍스트는 [`src/`](src/)에 있습니다. 슬랙 장면은 `#봇-테스트`에 그대로 남아 있어 같은 스레드를 열어 화면 캡처로 바꿀 수 있습니다.

| 안내서 | 파일 | 장면 | 원문 텍스트 |
|---|---|---|---|
| ① 인덱스(`--show`) | [`1_index_show.png`](1_index_show.png) | 공모전 Document 184개·청크 820개(항목별 청크 수), 소식 Document 1,401개(매체 10곳별), 청크 본문·metadata 예시 | [`src/1_index_show.txt`](src/1_index_show.txt) |
| ② 터미널 | [`2_terminal.png`](2_terminal.png) | 내 자료 질문의 경로·`📚 근거`, 같은 대화에서 `그럼 시상은?` 이어 묻기, **MCP 도구가 호출되는 질문**(`그 공모전 마감까지 며칠 남았어?` → `MCP 도구: days_left(MCP)`), 소식 이슈 요약 — `--no-mcp` 없이 | [`src/2_terminal.txt`](src/2_terminal.txt) |
| ③ 슬랙 | [`3_slack.png`](3_slack.png) | `#봇-테스트`에서 **내 자료 질문 3개**(표준·구어체·참가 자격), 답 아래 `📚 근거`, **같은 스레드에서 «그럼 시상은?» 이어 묻기**, 같은 스레드의 MCP 도구 답 | [`src/3_slack_threads.json`](src/3_slack_threads.json) |
| (추가·5절) | [`3b_slack_memory_and_search.png`](3b_slack_memory_and_search.png) | 인사에는 검색 없이 답함(📚 근거 없음), 자료에 없는 질문은 «찾지 못했습니다», 소식 이슈 요약 | [`src/3b_slack_memory_and_search.json`](src/3b_slack_memory_and_search.json) |
| (추가·5절) | [`2b_terminal_extra.png`](2b_terminal_extra.png) | 검색할지 스스로 판단: 인사는 `경로: parse → format`(검색 노드를 거치지 않음), 공모전 질문은 `parse → contest_prepare → contest_answer → format` | [`src/2b_terminal_extra.txt`](src/2b_terminal_extra.txt) |

슬랙 그림에서는 질문한 사용자의 이름·이메일을 공개 저장소에 올리지 않으려고 `사용자`로 바꿨고, 도구가 붙이는 "다음을 사용하여 보냄" 서명 줄은 뺐습니다. 자료에 없는 질문의 답은 길어서 3~5번 공고를 생략했습니다.

## 직접 캡처하기

저는(AI 도우미) 화면을 직접 캡처하는 도구가 없어서 위 그림은 출력을 그림으로 옮긴 것입니다. 직접 찍으실 때는 `Win+Shift+S`(캡처 도구)를 쓰거나, 아래 스크립트가 카운트다운 뒤 **맨 앞에 있는 창만** PNG로 저장해 줍니다(전체 화면을 찍지 않아 다른 창의 내용이 담기지 않습니다. `-FullScreen`을 주면 전체).

```powershell
# Windows PowerShell (또는 WSL에서 powershell.exe로). 8초 안에 캡처할 창을 클릭해 맨 앞으로 가져옵니다.
powershell.exe -ExecutionPolicy Bypass -File scripts\capture_window.ps1 -Out captures\3_slack.png -Delay 8
```

## 다시 캡처하는 법 (같은 장면)

```bash
# ① 인덱스
python index.py --show --channel contest

# ② 터미널 — --no-mcp 없이 실행하고 아래 질문을 차례로 입력
python terminal.py
질문> 대학생이 참가할 수 있는 영상 공모전 알려줘
질문> 춘천MBC AI영상 공모전 마감 며칠 남았어?        # MCP 도구 days_left 호출(MCP 도구: 줄)
질문> 그럼 이 공모전 시상 내역은?                     # 이어 묻기

# ②b 5절(인사·승인) — 마감 알림은 data-test/ 에만 저장되도록 --test
python terminal.py --test
질문> 안녕하세요 / 그 공고 마감 3일 전에 알려줘 / 승인 / 선봄 AI 박람회 마감 5일 전에 알려줘 / 거부

# ③ 슬랙 — 봇 실행 후 #봇-테스트에서 각각 새 메시지로 물은 뒤, 마지막 스레드에서 이어 묻기
#   (5절 승인 장면: 슬랙에서 `@봇 춘천MBC AI영상 공모전 마감 3일 전에 알려줘` → ⏸ 승인 요청이 오면 같은 스레드에 `@봇 승인`,
#    다른 공고로 같은 질문 후 `@봇 거부`)
python app.py --test
@봇 이번 주에 마감되는 공모전 알려줘
@봇 영상 공모전 중에 대학생도 되는 거 있어?
@봇 K-water AI 경진대회 참가 자격 알려줘     → 이 스레드 안에서 → @봇 그럼 시상은?
```

## 이 그림을 다시 만들려면

`scripts/render_capture.py`가 텍스트를 그림으로 옮깁니다(Pillow 필요: `pip install pillow`, 맑은 고딕·굴림체 폰트).

```bash
python scripts/render_capture.py terminal captures/src/2_terminal.txt captures/2_terminal.png "터미널 — python terminal.py"
python scripts/render_capture.py slack captures/src/3_slack_threads.json captures/3_slack.png "# 봇-테스트   Slack"
```
