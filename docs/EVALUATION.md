# 품질 평가 (evals)
답변과 모델을 바꿀 때 "좋아졌는지"를 숫자로 보기 위한 골든셋과 실행기입니다. 정답 문장을 비교하지 않고 **규칙으로 채점**합니다. 라우팅 골든셋의 코딩테스트 질문은 `retired`(지원 외 채널 안내)로 채점합니다.

## 실행

```bash
python evals/run_eval.py                          # 라우팅 + 검색 (모델 호출 없음, 1분 이내)
python evals/run_eval.py --suite answers          # 실제 답변 (LLM 사용, 약 3분)
python evals/run_eval.py --suite all --model <모델 이름>   # 모델 바꿔 전체 평가
python evals/run_eval.py --compare evals/results/a.json evals/results/b.json
```

- 기본은 `data-test/` 인덱스를 읽기만 합니다. 운영 인덱스는 `--data-dir data`.
- 기본은 LangSmith 추적을 **끕니다**(평가 호출이 운영 추적에 섞이지 않게). 추적하려면 `--trace`(프로젝트 `ailab-slack-bot-eval`).
- 결과는 `evals/results/*.json`(git 제외). 수치는 아래 표나 README에 옮겨 적으세요.

## 평가 항목

| 스위트 | 내용 | 주요 지표 | 모델 필요 |
|---|---|---|---|
| `routing` | `evals/golden/routing.jsonl` 61문항: 질문 → 채널, 공모전 의도 | `channel_ok_pct`, `misroute_pct`(확신하고 틀림), `intent_ok_pct` | 아니오 |
| `retrieval` | 인덱스에서 표본 추출: 제목을 대충 기억하고 묻기(공모전), 제목 앞부분으로 기사 찾기(소식) | `contest_title_lookup_pct`, `contest_recall@5_pct`, `news_recall@6_pct` | 임베딩만 |
| `answers` | `evals/golden/answers.jsonl` 36문항(공모전 27 등)을 그래프 전체로 실행(`--only c`면 공모전만) | `pass_pct`, `links_known_pct`, `open_only_pct`, `grounded_pct`, `numbers_grounded_pct`, 지연 | 예 |

### 채점 규칙 (`evals/metrics.py`)
- **링크 실존**: 답변의 모든 URL이 인덱스에 있는 주소여야 합니다(모델이 만든 링크 탐지).
- **마감일**: "모집 중" 답변에 마감된 공고가 있으면 실패, "이번 주 마감"은 기간 안이어야 합니다.
- **근거 충실도(grounding)**: LLM 호출마다 입력 `<자료>`와 출력을 비교해, 출력의 내용어 중 자료에서 찾을 수 없는 비율을 잽니다. 숫자는 정확히 일치해야 합니다. 조사·어미 변화로 오탐이 있어 **절대 점수가 아니라 모델·프롬프트 간 상대 비교용**입니다.
- 한계: 요약이 *의미상* 맞는지(예: 서로 다른 기사를 한 이슈로 묶음)는 이 채점으로 잡히지 않습니다. 사람이 `results`의 `answer`를 읽어 확인합니다.

## 현재 수치 (qwen3:1.7b + bge-m3, CPU 노트북, 운영 데이터 `--data-dir data`, 2026-12-09)

| 지표 | 값 | 메모 |
|---|---|---|
| 라우팅 채널 정확도 / 정확 일치 / 확신 오분류 | 100% / 95.1% / 0% | 의도 분류 100% |
| 공모전 제목 조회 | 92.5% | 표본 40건. 틀린 3건은 제목 앞부분이 너무 일반적인 경우("2026 데이터 AI 혁신") |
| 공모전 검색 recall@5 | 100% | |
| 소식 검색 recall@6 | 100% | 매체 10곳(시트) 기준 |
| 공모전 답변(`--suite answers --only c`) | 27/27, 중간값 0.38초 | 링크 실존·모집 중만·마감일 검사 모두 통과, 모델 호출 0회 |

## 알려진 약점 (아직 고치지 않음)
- 소식 이슈 군집이 서로 다른 기사를 묶는 경우가 있음(예: "LLM 추론 서버 공개"와 "오픈AI 새 추론 모델"). 군집 임계값 조정에는 사람이 라벨링한 기사 묶음이 필요합니다.
- 소형 모델은 소식 요약에 근거에 없는 표현을 덧붙입니다(예: "창작자들의 편의성을 높였습니다"). 근거 밖 표현은 약 22%이고(`qwen3:1.7b`), 근거 기준에 못 미치는 둘째 문장은 뺍니다.
- 수상작 분석은 근거 문장으로 확인되는 수상 항목이 2건 미만이면 분석하지 않아 "자료 부족"이 자주 나옵니다(실제 검색 기준, 2026-12-09). 추출률 측정용 골든셋이 아직 없습니다.
- 공모전 한 줄 요약에 긴 문장이 잘려 `…`으로 끝납니다.

## 골든셋 늘리는 법
`evals/golden/*.jsonl`에 한 줄씩 추가합니다. 마음에 안 들었던 실제 질문이 가장 좋은 항목입니다.
- routing: `{"q": "...", "channel": "contest|news|retired|ask|unsupported", "intent": "...", "ok_ask": true}`
- answers: `min_items`, `empty_ok`, `open_only`, `deadline_within_days`, `contains_any`, `not_contains`, `max_numbered`
