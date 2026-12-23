# 라즈베리파이 4 배포 가이드 (RAM 4GB 기준, 8GB도 가능)

NAS로 쓰는 라즈베리파이 4 Model B(RAM 4GB, 저장소 512GB SSD, Debian 13, aarch64)에서 봇을 **CPU만으로** 상시 실행하는 방법입니다. 모델 서버(Ollama)와 봇이 모두 파이 한 대에서 돕니다. (코딩테스트 기능은 2026-12-08 제거해 Docker가 필요 없습니다.)

> **상태(2026-12-11)**: RAM 4GB 파이(Debian 13, Python 3.13.5)에 설치해 **운영 중**입니다. 패키지는 aarch64 휠로 모두 설치됐고, 파이에서 테스트 350개 통과. 실측: 두 모델을 함께 올리면 사용 약 3.2~3.5GB(가용 300~550MB, 스왑 거의 안 씀), 임베딩 1건 약 1.6초, 새 기사 임베딩 32건 묶음당 약 2분 30초(노트북 색인을 복사한 뒤 새 기사 423건 따라잡기에 31분), 공모전 목록 답 약 2초, 소식 이슈 3가지 요약 약 7분(생성 모델 호출 1번에 1분 20초~2분 40초). 그래서 파이에서는 이슈 요약 미리 만들기를 껐다가(`NEWS_WARM_ENABLED=false`), 같은 기사 묶음의 요약을 다시 쓰게 된 12-18부터 다시 켠다(`true`, 재시작 직후 미리 만들기 약 14초·모델 호출 0번). 12-18 실측: 이슈 하나 새로 요약에 1분 50초~2분 50초(입력 약 1000토큰 읽기가 초당 8.3토큰으로 대부분), 저장된 요약만 쓰는 이슈 답은 약 6초. 새로 요약할 이슈가 있으면 답에 '남은 시간 약 N분'을 보이고 다 되면 새 메시지로 올려 알린다. 대화 기억(`checkpoints.sqlite`)은 7일 넘게 쓰지 않은 스레드만 지우므로 노트북에서 복사할 필요가 없다. 두 모델을 함께 올리면 수상작 분석 중 메모리 부족으로 생성 모델이 강제 종료돼(12-11), 모델 파일을 SSD(`/srv/nas/ollama/models`)로 옮기고 한 번에 하나만 올린다(`OLLAMA_MAX_LOADED_MODELS=1`). 모델 교체 약 8초(SD 카드 30~35초), 수상작 분석 중 최저 가용 메모리 1,326MB(12-13). 긴 요약 뒤에 다른 질문이 9분씩 기다려(12-13), 질문 전체가 아니라 모델을 부르는 순간에만 잠그도록 바꿨다(`src/model_gate.py`): 다른 대화의 목록 질문은 긴 작업의 모델 호출 사이에 끼어 답하고(질문 임베딩이 우선), 정기 갱신도 문서 8건마다 잠금을 풀어 질문을 막지 않는다. 같은 대화의 질문만 차례로 처리한다.

## 예상 자원 (추정, 실측 필요)
| 항목 | 값 |
|---|---|
| 메모리 | (2026-12-08부터 생성 모델은 `qwen3:1.7b` 약 1.4GB, `NUM_CTX` 2048. NAS에서 `bge-m3`와 함께 올라가는 것을 확인. 아래는 `gemma3:1b` 때의 추정) `gemma3:1b` 약 1GB + `bge-m3` 약 1.2~1.5GB + 봇·Chroma·OS 1~1.5GB → **약 3.5~4GB로 추정, 4GB에서는 여유가 거의 없음**. 설치 스크립트가 zram(RAM의 50%)을 켜고 봇 `MemoryMax=1500M`으로 맞춤. `NUM_CTX`는 `gemma3:1b`에서는 4096으로 둬도 메모리가 거의 늘지 않음(실측). 실제로는 `free -m`, `ollama ps`로 재서 조정. 부족하면 임베딩을 `qwen3-embedding:0.6b`(639MB)로 바꾸는 비교 평가(`--suite retrieval`)를 먼저 하고, 그래도 부족하면 8GB 모델 권장 |
| 저장소 | 512GB라 모델·인덱스·로그에 충분(전체 1% 미만) |
| 답변 속도 | 목록형(공모전)은 LLM 없이 1초 안팎. 소식 요약·상세 설명은 수십 초 예상 → `LLM_TIMEOUT_SEC=300` |
| 첫 인덱싱 | 임베딩 수천 건이 CPU에서 느림 → **노트북에서 먼저 만들어 복사** 권장 (아래 4) |

## 0. 사전 준비
- 파이를 8GB 모델로 교체하고 같은 SD 카드/SSD로 부팅. IP `192.168.0.59` 유지(공유기 DHCP 예약 권장).
- 노트북이 같은 Wi-Fi(`204_WIFI`)에 있거나 Tailscale로 연결(파이의 Tailscale 주소는 관리 콘솔에서 확인. 스크립트에 `sync_to_pi.sh visionguide@<주소>`처럼 넘긴다).
- SSH는 **키 인증**으로 쓰고 비밀번호 로그인은 끕니다 (`ssh-copy-id`, 이후 `/etc/ssh/sshd_config`의 `PasswordAuthentication no`). 방화벽(UFW)도 켭니다: `sudo ufw allow 22,80,139,445/tcp && sudo ufw enable`. Ollama(11434)는 `127.0.0.1`에만 열려 있어 외부에서 접근되지 않습니다. ⚠ 2026-12-18 확인: 비밀번호 로그인은 아직 켜져 있습니다(`sshd -T`의 `passwordauthentication yes`). 관리할 사람의 키를 모두 등록한 뒤 끕니다. 다른 PC에서 관리하는 방법은 `docs/HANDOVER.md` 3.6.

## 1. 코드 보내기 (노트북에서)
```bash
bash deploy/sync_to_pi.sh                 # 기본: visionguide@192.168.0.59:/srv/nas/ailab-bot/app
```
`.env`, `data/`, 로그, 가상환경, NAS 문서(PDF)는 **보내지 않습니다**.

## 2. 설치 (파이에서)
```bash
ssh visionguide@192.168.0.59
cd /srv/nas/ailab-bot/app
bash deploy/install_pi.sh
```
패키지, 파이썬 환경, Ollama(+모델), systemd 서비스를 설치합니다. 파이썬 3.13에서 `chromadb`, `scikit-learn` 등이 aarch64 휠로 설치되는지는 **이번에 처음 확인**하게 됩니다. 실패하면 오류 메시지를 알려 주세요.

## 3. .env 복사 (노트북에서, 비밀값이라 따로)
```bash
scp .env visionguide@192.168.0.59:/srv/nas/ailab-bot/app/.env
ssh visionguide@192.168.0.59 'chmod 600 /srv/nas/ailab-bot/app/.env && cat /srv/nas/ailab-bot/app/deploy/env.pi.example >> /srv/nas/ailab-bot/app/.env'
```
`env.pi.example`는 비밀값이 없는 파이용 조정값입니다(`NUM_CTX`, `LLM_TIMEOUT_SEC`, `BOT_DATA_DIR=/srv/nas/ailab-bot/data` 등). 같은 키가 `.env`에 이미 있으면 **아래 줄이 이깁니다**(중복 줄은 정리하세요). 데이터를 SSD(`/srv/nas`)에 두는 이유는 SD 카드 쓰기 마모를 줄이기 위해서입니다.

노트북의 `.env`를 그대로 옮기면 시트 주소(`SHEET_CSV_NEWS_EXTRA` 포함), 네이버 검색 키(NAVER API HUB), 봇 감시 주소·토큰(`HEARTBEAT_URL`, `HEARTBEAT_TOKEN`)이 함께 옮겨집니다. **파이에서 운영을 시작하면 노트북에서는 봇을 켜지 마세요**(정기 게시가 두 번 올라가고, 감시 신호가 섞여 파이가 멈춰도 알 수 없음). 노트북에서 시험할 때는 `--test`로 켜면 감시 신호를 보내지 않습니다.

## 4. 첫 인덱스 (둘 중 하나)
- **권장**: 노트북에서 운영 설정으로 `python index.py`를 실행한 뒤 `data/`를 복사.
  ```bash
  rsync -av --exclude 'checkpoints.sqlite*' data/ visionguide@192.168.0.59:/srv/nas/ailab-bot/data/
  ```
  임베딩 모델(`bge-m3`)이 같아야 합니다. 복사 후 파이에서 `.venv/bin/python index.py`를 한 번 돌려 정상 인식·증분 갱신되는지 확인하세요.
- 파이에서 직접: `.venv/bin/python index.py` (오래 걸림. `tmux`나 `nohup`으로).

## 5. 점검과 시작
```bash
bash deploy/check_pi.sh                    # 모델·테스트·속도 점검 (비밀값 출력 없음)
sudo systemctl start ailab-bot
journalctl -u ailab-bot -f                 # "Bolt app is running" 확인
```
먼저 **테스트 채널로** 검증하려면 서비스 대신 `.venv/bin/python app.py --test`를 직접 실행하세요(운영 데이터와 분리됩니다). 운영 전환은 `--test` 없이 서비스로 시작하는 것입니다.

## 6. 운영
| 작업 | 명령 |
|---|---|
| 상태 | `systemctl status ailab-bot ollama` |
| 재시작 | `sudo systemctl restart ailab-bot` |
| 로그 | `journalctl -u ailab-bot -n 100 --no-pager` |
| 코드 갱신 | 노트북에서 `sync_to_pi.sh` → 파이에서 `sudo systemctl restart ailab-bot` |
| 메모리 | `free -m`, `ollama ps` |
| 끄고 켜기 | 구글 시트 'AILAB 봇 제어판'의 '제어' 탭 체크박스. 봇은 `bot_answer`(질문 답변)·`bot_digest`(정기 게시)·`contest_send`(공모전 게시)를 1분 안에 따르고, `coding_send`(코딩 문제 게시)·`bot_trace`(질문 처리의 LangSmith 추적, 재시작 불필요)도 봇이 따르고, Apps Script는 `news_collect`를 다음 실행 때 따른다. 공모전은 Apps Script가 시트에 기록만 하고 봇이 평일 09시(늦게 켜지면 17시까지)에 하루 한 번 그동안 쌓인 새 행을 올린다(`CONTEST_POST_ENABLED=true`, 2026-12-14부터, 09시 한 번은 2026-12-15부터. 주말 수집분은 월요일에). 꺼 두는 동안에도 수집은 계속되고, 켜면 최근 3일 안에 기록된 마감 전 공고를 올린다. 정기 소식도 평일 09:00(늦게 켜지면 11시까지). 코딩 문제는 봇이 평일 09시(늦게 켜지면 17시까지)에 시트 목록에서 보내지 않은 첫 문제를 플랫폼별로 하나씩 올리고(`CODING_POST_ENABLED=true`, 2026-12-15부터), 보낸 기록은 `data/coding_notice_state.json`에 남긴 뒤 코딩 Apps Script 웹 앱(`CODING_HOOK_URL`)으로 시트 F열에도 '완료'를 적는다. 상태 확인은 `python -m src.coding.notice --status`. `emergency_stop`을 체크하면 전부 멈춤. 봇 `.env`의 `CONTROL_SHEET_CSV`에 '제어' 탭 CSV 주소(링크 보기 공유 필요)를 넣어야 봇이 읽는다 |
| 재부팅 후 | 서비스가 자동 시작됨(`enable`). Ollama도 자동 |

## 7. 문제 해결
| 증상 | 확인 |
|---|---|
| 답이 매우 느리거나 시간 초과 | `LLM_TIMEOUT_SEC` 늘리기, `NUM_CTX=2048`, `ollama ps`로 모델이 올라와 있는지 |
| 답이 "답을 만드는 모델이 응답하지 않습니다" | `sudo dmesg -T \| grep -i 'out of memory'` — 모델이 메모리 부족으로 강제 종료됐는지. `OLLAMA_MAX_LOADED_MODELS=1`인지 확인 |
| 메모리 부족으로 서비스 종료 | `dmesg \| grep -i oom`, `MemoryMax` 조정, 스왑/zram 확인 |
| 로그에 `invalid_auth`(재연결 반복) | 슬랙 앱을 다시 설치·재발급해 토큰이 바뀜 → `.env`의 `SLACK_BOT_TOKEN`·`SLACK_APP_TOKEN`을 새 값으로 바꾸고 `sudo systemctl restart ailab-bot` |
| 슬랙에서 `not_in_channel` | 채널에서 `/invite @inso_bot` |
| 답변 끝에 "자료를 갱신하지 못했습니다" | 파이의 인터넷 연결, 시트 공유 설정, 봇 채널 멤버십 |

## 8. 주의
- LangSmith 추적은 켜 두면 질문·검색 결과가 LangSmith 클라우드로 전송됩니다(원하지 않으면 제어판의 `bot_trace` 체크를 끄면 1분 안에 멈춥니다. 아예 끄려면 `.env`에서 `LANGSMITH_TRACING=false`로 하거나 `LANGSMITH_API_KEY`를 비우고 재시작(키는 선택 사항이라 없어도 봇은 켜짐). 월 한도를 넘으면 봇이 스스로 추적을 멈추고 매일 0시에 다시 켜 봅니다(`data/langsmith_pause.json`). 정기 게시·색인 같은 백그라운드 작업은 원래 추적하지 않으며 `TRACE_BACKGROUND=true`일 때만 추적).
- 단일 디스크라 중복성이 없습니다. `data/`는 다시 만들 수 있지만 `.env`는 따로 백업하세요.
- 속도가 부족하면 같은 공유기 안의 GPU PC를 모델 서버로 쓰고 `.env`의 `OLLAMA_HOST`만 바꾸면 됩니다(코드 수정 없음).
