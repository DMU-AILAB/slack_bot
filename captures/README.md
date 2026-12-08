# 제출 캡처

> 2026-12-09: 승인(⏸) 장면의 마감 알림 기능은 이후 제거했습니다. 캡처는 제출 당시 기록입니다.

최종 제출 안내서의 캡처 3종과 추가 확인 장면입니다. **이 그림들은 화면을 직접 캡처한 것이 아니라, 실제 실행 출력(텍스트)을 그림 파일로 옮긴 것입니다**(각 그림 아래에도 적혀 있습니다). 내용은 2026-12-06에 실제로 실행한 결과 그대로이고, 원문 텍스트는 [`src/`](src/)에 있습니다. 화면 캡처본이 필요하면 아래 "다시 캡처하는 법"으로 같은 장면을 캡처해 같은 이름으로 바꿔 넣으세요.

| 안내서 | 파일 | 장면 | 원문 텍스트 |
|---|---|---|---|
| ① 인덱스(`--show`) | [`1_index_show.png`](1_index_show.png) | 출처별 Document 189개·청크 846개, 항목별 청크 수, 청크 본문·metadata 예시 | [`src/1_index_show.txt`](src/1_index_show.txt) |
| ② 터미널 | [`2_terminal.png`](2_terminal.png) | 내 자료 질문의 경로·`📚 근거`, **MCP 도구가 호출되는 질문**(`days_left`), 이어 묻기(`그럼 이 공모전 시상 내역은?`) — `--no-mcp` 없이 | [`src/2_terminal.txt`](src/2_terminal.txt) |
| ③ 슬랙 | [`3_slack.png`](3_slack.png) | `#봇-테스트`에서 **내 자료 질문 3개**, 답 아래 `📚 근거`, **같은 스레드에서 «그럼 시상은?» 이어 묻기** 1개 | [`src/3_slack_threads.json`](src/3_slack_threads.json) |
| (추가·5절) | [`3b_slack_memory_and_search.png`](3b_slack_memory_and_search.png) | 다른 스레드에서 같은 말을 하면 이어받지 못함(스레드별 기억), 인사에는 검색 없이 답함(📚 없음), 자료에 없는 질문은 «찾지 못했습니다» | [`src/3b_slack_memory_and_search.json`](src/3b_slack_memory_and_search.json) |
| (추가·5절) | [`3c_slack_approval.png`](3c_slack_approval.png) | **슬랙에서** ⏸ 승인 요청 → `승인` 하면 마감 알림이 설정되고, 다른 공고는 `거부` 하면 실행되지 않음 | [`src/3c_slack_approval.json`](src/3c_slack_approval.json) |
| (추가·5절) | [`2b_terminal_extra.png`](2b_terminal_extra.png) | 인사(검색 없음) → MCP 도구 → ⏸ 승인 요청 → 승인하면 실행 / 거부하면 실행 안 됨 → 알림 목록에 승인한 1건만 | [`src/2b_terminal_extra.txt`](src/2b_terminal_extra.txt) |

슬랙 그림에서는 질문한 사용자의 이름·이메일을 공개 저장소에 올리지 않으려고 `사용자`로 바꿨고, 도구가 붙이는 "다음을 사용하여 보냄" 서명 줄은 뺐습니다. 슬랙 그림의 질문·답은 `#봇-테스트` 채널에 그대로 남아 있습니다(같은 스레드를 열어 캡처할 수 있음).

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
