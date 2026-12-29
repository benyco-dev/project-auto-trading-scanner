# auto-trading-scanner

미국 주식에서 매매 시그널을 스캔해서 기록하고, (수동 실행 시) 토스증권 API로 주문까지 내는
개인 프로젝트. 유튜브 자동매매 강의([1강](https://www.youtube.com/watch?v=7VG7ugLu6qs))를
출발점으로 삼았고, "사람이 안 보는 동안 도는 시스템"이라는 목표에 맞춰 전략·배포·주문
구조를 내 방식대로 바꿨다 — 무엇을 왜 바꿨는지는 [맨 아래 대응표](#원본-강의-시리즈와의-대응-관계) 참고.

만들면서 나온 결과들(수수료가 총수익의 40%를 먹던 것, 백테스트와 포트폴리오 시뮬레이션의
차이, 자본 규모가 수익률에 거의 영향을 주지 않는다는 것, 표본 편차가 설정 차이보다 9배 크다는 것)은
블로그 3부작 "Claude Code와 토스증권 API로 자동매매 시작하기"로 정리했다.

1. [환경 구성](https://benyco-dev.github.io/auto-trading-1-setup/) — Claude Code + 토스증권 API + GCP로 무인 운영 환경을 세우고, 전략을 내 목표에 맞게 바꾸기까지
2. [수수료의 함정](https://benyco-dev.github.io/auto-trading-2-commission/) — 백테스트 vs 포트폴리오 시뮬레이션, 수수료가 총수익의 40%를 먹던 발견
3. [마무리](https://benyco-dev.github.io/auto-trading-3-wrapup/) — 자본 규모의 영향, 표본 편차가 설정 차이보다 9배 크다는 것

---

미국 주식에서 매매 시그널을 스캔하는 스크립트. 기본 전략은
**RSI(2) 평균회귀 + 200일 추세 필터 + ATR 손절/포지션 사이징**
([`strategies.py`](strategies.py)의 `rsi2_trend`) — 근거와 백테스트 결과는 아래 참고.

## 설치

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

## 사용법

```bash
# 특정 종목만 (기본 전략: rsi2_trend)
./.venv/bin/python scanner.py --tickers TSLA AAPL NVDA

# 파일에 적힌 종목 목록
./.venv/bin/python scanner.py --tickers-file tickers.txt

# S&P 500 전종목 스캔 (몇 분 소요)
./.venv/bin/python scanner.py --universe sp500

# 영상 1강의 원본 로직(MACD+이격도)으로 비교
./.venv/bin/python scanner.py --tickers TSLA --strategy legacy

# rsi2_trend 파라미터 조정
./.venv/bin/python scanner.py --tickers TSLA --rsi-threshold 5 --atr-mult 3
```

결과는 콘솔에 출력되고, `scan_results.csv`로도 저장된다.

## 매매 전략

### 기본값: `rsi2_trend`

- **추세 필터**: 종가가 200일 이동평균 위 (장기 상승 추세일 때만 매수 고려)
- **진입**: RSI(2)가 5 이하로 급락 (상승 추세 중의 단기 눌림목). Connors 원본 기준값이며,
  10으로 완화하면 트레이드 수는 2배가 되지만 백테스트상 profit factor는 1.47→1.42로 낮아진다.
- **청산**: 종가가 10일 이동평균을 다시 넘으면 익절 / 진입가 대비 ATR(14) x 2.5 하락하면 손절 / 20거래일 지나면 시간 청산
  (Connors 원본은 SMA5지만, 왕복 수수료 0.2%가 트레이드당 고정이라 짧게 끊으면 수익의 절반이 수수료로 나간다 — `portfolio_sim.py` 참고)
- **사이징**: `--equity`(계좌 평가금액)와 `--risk-pct`(트레이드당 리스크, 기본 1%)를 주면
  `수량 = (계좌자산 x 리스크비율) / (진입가 - 손절가)` 로 권장 수량까지 계산

Larry Connors & Cesar Alvarez의 RSI(2) 평균회귀 전략(추세 안에서 단기 눌림목 매수)에
Turtle Trading 식 ATR 손절/사이징을 결합한 조합이다. 화려한 전략은 아니지만, 개별 규칙 하나하나가
가장 많이 검증되고 문서화된 축에 속한다는 이유로 기본값으로 선택했다.

### 검증하고 뺀 전략

- **40주선 돌파** (주간 종가가 40주선을 위로 돌파하면 매수, 아래로 내려가면 매도): 진입 시점의
  실제 S&P500 구성종목으로 10년 백테스트하면 연 7.0%로 SPY 보유(14.5%)의 절반이라 뺐다.
  현재 구성종목으로 돌리면 연 20%로 나오는데, 그 차이가 전부 생존편향이다.
- **12-1 모멘텀 월간 교체**: 같은 방식으로 연 46% → 11%(SPY 13.6%).

코드와 시점별 구성종목 복원 방법은 커밋 `8c6ca8c` 참고.

### 원본: `legacy` (영상 1강)

MACD(5,25,9) 골든크로스 + 15일 이격도 85% 이하. **청산/손절 규칙이 없다** — 영상에서도
언제 팔지에 대한 규칙은 다루지 않았다. 백테스트에서는 비교를 위해 "MACD 데드크로스 또는
30거래일 시간청산"을 임의로 붙였다.

### 백테스트 비교 (S&P 500 무작위 100종목, 최근 5년)

```bash
./.venv/bin/python backtest.py --universe sp500 --sample 100 --history 5y
```

| 전략 | 트레이드 수 | 승률 | 평균 수익률 | 평균 익절 | 평균 손절 | Profit Factor | 평균 보유일 | 최악의 트레이드 |
|---|---|---|---|---|---|---|---|---|
| legacy (손절 없음) | 338 | 36.1% | +1.54% | +11.56% | -4.11% | 1.59 | 11.6일 | -21.0% |
| **rsi2_trend** | 2799 | **67.8%** | +0.37% | +2.02% | -3.10% | 1.37 | 3.5일 | -15.9% |

**정직하게 읽으면**: 트레이드당 profit factor만 보면 legacy가 오히려 근소하게 앞선다 —
가끔 크게 먹는 트레이드 덕분이다. 하지만 legacy는 **명시적 손절이 전혀 없어서** 이 백테스트에
안 잡힌 더 큰 손실(급락 갭 등)에 그대로 노출된다. rsi2_trend는 모든 트레이드에 진입과 동시에
손절가가 정해져 있고, 승률이 훨씬 높고 보유 기간이 짧아 자본 회전이 빠르다 — 사람이 지켜보지
않는 자동화 시스템에서는 "가끔 크게 먹지만 손절이 없는" 전략보다 "매 트레이드마다 리스크가
정의된" 전략이 안전하다고 판단해 기본값으로 삼았다.

**한계**: 거래비용/슬리피지 미반영, 현재 S&P500 구성종목 기준(생존편향), 여러 종목을 동시에
들고 있는 상황의 포트폴리오 복리 효과는 계산하지 않고 트레이드 단위 통계만 봤다. 과거 성과가
미래 수익을 보장하지 않는다 — 실거래 전에 표본을 늘려서(`--sample` 상향) 직접 검증해볼 것을 권장.

## 매일 자동으로 돌리기 (Cloud Run)

항상 켜진 서버가 없다. 작업(Cloud Run job) 세 개가 정해진 시각에 몇 분 돌고 꺼진다.
처음에는 VM의 cron이었는데, 하루 16분 쓰려고 24시간 켜 두는 셈이라 옮겼다.

| 작업 | 시각 | 하는 일 |
|---|---|---|
| `scanner-trade` | 평일 뉴욕 09:45 | RSI(2) 모의 매도 → 매수 → 대시보드 갱신 |
| `scanner-challenge` | 평일 뉴욕 09:50 | 도전 트랙 성적 갱신, 한 달에 한 번 AI 토론과 종목 교체 |
| `scanner-scan` | 평일 UTC 21:30 | S&P 500을 훑어 새 시그널 기록 |

매매 시각은 뉴욕 시간대로 건다. UTC로 고정했더니 겨울에는 개장 45분 전에 돌아 모든 체결이
전날 종가로 기록된 적이 있다. 휴장일에는 건너뛴다.

### 1. GCP 구조와 권한

```mermaid
flowchart TB
  GH["GitHub Actions<br/>신원: deploy-scanner"]
  subgraph S["서울 리전 asia-northeast3"]
    direction TB
    SCH["Cloud Scheduler"]
    AR["Artifact Registry<br/>컨테이너 이미지"]
    JOB["Cloud Run job 3개<br/>신원: scanner-job"]
    ST[("비공개 버킷<br/>장부, 토론 원본")]
    PUB[("공개 버킷<br/>대시보드 데이터")]
  end
  subgraph G["전역 (리전 없음)"]
    direction TB
    AI["Vertex AI<br/>Gemini"]
    CAP["월 지출 상한"]
  end
  PAGE["GitHub Pages<br/>대시보드 화면"]
  GH -->|"이미지 올리기"| AR
  GH -->|"작업 갱신"| JOB
  SCH -->|"이 작업만 실행"| JOB
  AR -->|"이미지"| JOB
  JOB -->|"읽기, 쓰기"| ST
  JOB -->|"AI 호출만"| AI
  CAP -.->|"넘으면 멈춤"| AI
  JOB -->|"쓰기"| PUB
  PUB -->|"누구나 읽기"| PAGE
```

VPC와 존에 놓인 리소스는 없다. 키 파일도 없다 — 작업은 서비스 계정으로, GitHub는
Workload Identity Federation으로 인증하고, 이 저장소의 `main`에서만 배포할 수 있다.

| 서비스 | 왜 썼나 |
|---|---|
| Cloud Run jobs | 도는 몇 분만 과금된다 |
| Cloud Scheduler | cron 대신. 뉴욕 시간대로 걸면 서머타임을 알아서 따라간다 |
| Cloud Storage | 장부는 비공개 버킷(버전 관리), 대시보드 데이터는 공개 버킷 |
| Vertex AI | AI 토론. API 키 없이 서비스 계정으로 부른다 |
| Artifact Registry | Cloud Run이 가져갈 이미지. 최근 3개만 남긴다 |
| IAM | 작업 계정의 AI 권한은 "모델 호출" 하나뿐인 사용자 지정 역할 |
| Cloud Billing 지출 상한 | 한도를 넘으면 Vertex AI만 멈춘다. 프로젝트의 다른 앱은 그대로 돈다 |

### 2. 실행 흐름 (`scanner-challenge`)

```mermaid
flowchart TB
  A["평일 뉴욕 09:50"] --> B{"오늘 장이<br/>열렸나?"}
  B -->|"휴장"| X["아무것도 안 함"]
  B -->|"열림"| C{"이번 달에<br/>담았나?"}
  C -->|"아직"| D["시세, 재무 수집"]
  D --> E["QQQ 10개월선 판단"]
  D --> F["AI 5명 토론<br/>점수, 반박, 최종 점수"]
  F --> G["코드가 상위 10종목 선정"]
  E --> H["모의 장부 기록"]
  G --> H
  C -->|"담음"| R["세 트랙 성적 계산"]
  H --> R
  R --> P["공개 버킷에 올림"]
  F -.->|"실패"| N["알림<br/>다음 거래일에 이어서"]
```

### 3. 배포 흐름

```mermaid
flowchart TB
  A["main에 푸시"] --> B["test_checks.py"]
  B -->|"통과"| C["이미지 빌드"]
  C --> D["Artifact Registry"]
  D --> E["작업 3개 갱신"]
```

준비 스크립트와 순서는 [`cloud/README.md`](cloud/README.md)에 있다.

## 도전 트랙: SPY를 이길 수 있을까

[`challenge/`](challenge) 는 "사서 그냥 들고 있기"를 이길 방법이 있는지 보는 모의 실험이다.
다섯 도전 트랙과 RSI(2)까지 여섯 트랙이 같은 날 $10,000로 시작하고, 수수료 0.1%를 똑같이 반영한다.

| 트랙 | 규칙 |
|---|---|
| SPY 보유 | 사서 그대로 둔다. 이겨야 할 기준 |
| AI 토론 | 다섯 투자 원칙(버핏·린치·버리·하워드 막스·드러켄밀러)을 적용한 AI가 S&P 100을 채점하고 서로 반박한다. 최종 점수 평균 상위 10종목을 같은 비중으로 |
| QQQ 10개월선 | 월말 종가가 10개월 평균보다 높으면 QQQ, 아니면 단기국채(BIL) |
| 골든크로스 | 전일 종가 기준 SPY 50일선이 200일선보다 높으면 SPY, 아니면 단기국채(BIL) |
| 듀얼 모멘텀 | 전월 말 기준 12개월 수익률 1위(SPY·QQQ·EFA)가 BIL보다 높으면 월간 교체 보유, 아니면 BIL |

- **AI는 점수만 매긴다.** 종목 선정, 비중, 장부는 코드가 한다. 지어낸 종목은
  버리고, 빠뜨린 점수는 중립으로 세고, 5%를 넘게 빠뜨리면 다시 묻는다.
- **과거로 검증하지 않는다.** 모델은 이미 과거 주가를 학습했으므로 백테스트 성적은 뜻이 없다.
  앞으로의 기록만 본다.
- **10종목 수익률만 보지 않는다.** 실력과 운을 가르는 데 몇 년이 걸린다. 100종목 점수를 모두
  저장해서 점수 순서와 다음 달 수익률 순서가 맞았는지를 매달 잰다.
- **토론은 답을 받을 때마다 저장한다.** 중간에 실패하면 다음 거래일에 남은 것만 부른다.

AI의 의견은 공개된 투자 원칙을 적용한 것이고 실제 인물의 의견이 아니다.

### 앱 내부 경계

```mermaid
flowchart TB
  subgraph NEW["도전 도메인 (challenge)"]
    direction TB
    RUN["run.py<br/>데이터 받기, AI 호출, 저장"]
    CORE["core.py<br/>규칙, 점수 검증, 장부 계산<br/>외부 접속 없음"]
    RUN --> CORE
  end
  subgraph OLD["RSI(2) 도메인"]
    O1["strategies.py, toss, dashboard"]
  end
  SH["scanner.py<br/>시세 조회, 휴장일 확인"]
  D1[("도전 장부, 토론 원본")]
  D2[("RSI(2) 장부")]
  NEW -->|"자기 장부만"| D1
  OLD -->|"자기 장부만"| D2
  NEW --> SH
  OLD --> SH
```

두 도메인은 서로의 장부를 읽지 않는다. 함께 쓰는 것은 시세 조회와 휴장일 확인뿐이라 한쪽이
고장 나도 다른 쪽 기록은 그대로다. 계산을 `core.py`에 모아 둔 덕에 네트워크 없이 테스트한다.

```bash
# 로컬에서 지금 한 번 돌려 보기 (Vertex AI 비용이 든다)
GOOGLE_CLOUD_PROJECT=<your-project> ./.venv/bin/python -m challenge.run --dir ./_challenge --out docs/challenge.json --force
```

## 모의매매 대시보드

공개 주소: <https://benyco-dev.github.io/project-auto-trading-scanner/>

- 화면 하나에 탭이 일곱 개다. 기본인 '전체 보기'는 여섯 트랙(SPY 보유, AI 토론, QQQ 10개월선, 골든크로스, 듀얼 모멘텀, RSI(2))을 한곳에서 비교하고, 나머지 탭은 트랙 하나의 총자산, 곡선, 자산배분, 보유 종목, 매매일지를 보여준다
- 여섯 트랙 모두 2027년 1월 4일에 같은 $10,000로 함께 출발한다 (RSI(2)의 9~12월 이전 기록은 비공개 버킷에 별도 보관)
- `index.html`이 화면이고 `common.js`는 숫자 표기와 카드, 표를 그리는 조각이다. `rsi2.html`은 옛 주소로 온 사람을 RSI(2) 탭으로 보낸다

작업이 장부로 JSON을 만들어 공개 버킷에 올리면 페이지가 읽어 그린다. 저장소에는 코드만 두고
실행 산출물(장부·집계)은 커밋하지 않는다. 화면은 브라우저에서만 그린다 — 렌더러를 파이썬·JS
양쪽에 두면 둘이 어긋나기 때문이다. 계산([`dashboard/report.py`](dashboard/report.py)의
`build_report`)은 I/O가 없는 순수 함수라 가짜 장부로 테스트한다.

```bash
# 로컬 미리보기: docs/에 paper.json과 challenge.json을 둔다. 공개 주소가 아니면 버킷 대신 그 파일을 읽는다
python3 -m http.server -d docs 8000
```

## 실제 주문 실행 (토스증권 API)

[`toss/`](toss) 에 토스증권 Open API 클라이언트가 있다. API 키 발급 방법은
[`toss/SETUP.md`](toss/SETUP.md) 참고.

**의도적으로 예약 작업에 연결하지 않았다** — 시그널을 찾는 것과 실제로 돈을 움직이는 것은
분리된 결정이어야 한다고 봐서, `toss/place_orders.py`는 사람이 직접 실행하는 수동 도구로
남겨뒀다. 기본은 항상 dry-run(미리보기)이고, 실제 주문은 `--live` 플래그 +
`TOSS_LIVE_TRADING=CONFIRM` 환경변수 두 가지를 모두 줘야 나간다 (이중 안전장치).

```bash
# 미리보기만 (실주문 없음, 자격 증명 없어도 동작)
./.venv/bin/python -m toss.place_orders --account-seq 1

# 실제 주문
TOSS_LIVE_TRADING=CONFIRM ./.venv/bin/python -m toss.place_orders --account-seq 1 --live
```

## 참고

- 데이터는 `yfinance`를 통해 무료로 가져온다 (지연 시세, 실거래용 아님).
- 실제 매수/매도는 `toss/`에 구현되어 있지만 자동 실행되지 않는다. 예약 작업은
  기록과 모의 체결까지만 하고, 실제 주문은 사람이 `place_orders.py`를 직접 실행할 때만 나간다.
- 투자 조언이 아니다. 위 백테스트는 참고용 통계일 뿐, 실거래 결과를 보장하지 않는다.

## 원본 강의 시리즈와의 대응 관계

출처: 유튜브 "자동매매" 강의 시리즈 (1강: https://www.youtube.com/watch?v=7VG7ugLu6qs).
이 시리즈를 참고해서 시작했고, 목표가 달라진 세 지점을 다르게 구현했다:
텔레그램 알림 대신 로그 파일 누적, GitHub Actions 대신 Cloud Run, 그리고 영상의 MACD+이격도
로직 대신 위 백테스트로 검증한 `rsi2_trend`를 기본 전략으로 사용.

| 강의 | 강의에서 하는 것 | 이 repo에서 대신하는 것 |
|---|---|---|
| 1강 | MACD+이격도 매매 로직 정의 + `scanner.py` 작성 | [`strategies.py`](strategies.py)의 `legacy`로 보존, 기본값은 `rsi2_trend`로 교체 |
| 2강 | GitHub Actions 등록 + 텔레그램 봇 알림 | [`run_and_log.py`](run_and_log.py)의 `signals_history.csv` 누적 로그 (알림 없음). 자동 실행은 GitHub Actions 예약이 아니라 Cloud Scheduler가 Cloud Run job을 깨우는 방식([`cloud/`](cloud)) |
| 3강 (예고) | Cloudflare Worker로 평일 정오 자동 트리거 | Cloud Scheduler가 담당하므로 불필요 |
| 이후 (예상) | 토스증권 API로 실제 매수/매도 실행 | [`toss/`](toss) 구현 완료. 단, 예약 작업에는 안 붙이고 사람이 `place_orders.py`를 직접 실행할 때만 주문이 나가도록 분리 |

2강까지는 종목 리스트를 약 1,280개(강의 자료 수동 목록)로 스캔하지만, 이 repo는
`--universe sp500`으로 위키피디아에서 S&P 500 종목을 그때그때 가져와 스캔한다.
더 넓은 범위가 필요하면 `--tickers-file`에 원하는 티커 목록을 넣어 대체 가능.
