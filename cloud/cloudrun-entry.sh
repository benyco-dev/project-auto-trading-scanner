#!/bin/sh
# Cloud Run job 진입점 (cloudrun-deploy.sh가 컨테이너 args로 넘긴다).
# MODE=scan      : 미국장 마감 후 RSI(2) 시그널 기록
# MODE=trade     : 개장 15분 뒤 RSI(2) 모의 매도 → 모의 매수 → 대시보드 JSON 업로드
# MODE=challenge : 도전 트랙. 성적은 매일, AI 토론과 종목 교체는 한 달에 한 번
# 모의매매만 한다. 토스 API를 부르지 않으므로 키도 고정 IP도 없다.
set -u
cd "$DATA_DIR" || exit 1
rc=0
if [ "$MODE" = scan ]; then
  exec python /app/run_and_log.py --universe sp500 --history-file "$DATA_DIR/paper_signals.csv"
fi
if [ "$MODE" = challenge ]; then
  # 토론이 실패해도 성적은 올린다. 대신 1로 끝나서 알림이 간다
  python -m challenge.run --dir "$DATA_DIR/challenge" --out /tmp/challenge.json ${CHALLENGE_ARGS:-} || rc=1
  if [ -s /tmp/challenge.json ]; then
    python -m dashboard.upload /tmp/challenge.json "${SITE_PREFIX:-}challenge.json" || rc=1
  fi
  exit $rc
fi
# 2027-01-04부터 네 트랙(AI·QQQ·SPY·RSI(2))이 $10,000로 함께 출발한다.
# 출발 전이거나 휴장일에는 어제 종가로 가짜 체결이 남으므로 건너뛴다. 다른 오류면 멈추고 알린다
START_DATE=2027-01-04
python -c 'import sys; from datetime import date; from scanner import market_open, ny_today; d = ny_today(); sys.exit(4 if d < date.fromisoformat("'"$START_DATE"'") else (0 if market_open(d) else 3))'
case $? in
  0) ;;
  3) echo "휴장일이라 건너뜁니다"; exit 0 ;;
  4) echo "$START_DATE 전이라 건너뜁니다"; exit 0 ;;
  *) exit 1 ;;
esac
# 마운트가 깨졌으면(시그널 파일 없음) 빈 장부로 새로 시작하지 않고 멈춘다
[ -s paper_signals.csv ] || { echo "시그널 파일 없음: paper_signals.csv" >&2; exit 1; }
python -m toss.exit_positions --account-seq 1 --orders-log paper_orders_10000.csv --paper || rc=1
python -m toss.place_orders --account-seq 1 --signals-file paper_signals.csv \
  --orders-log paper_orders_10000.csv --assume-cash 10000 --risk-pct 1 --max-orders 5 --paper || rc=1
python -m dashboard.report --orders-dir . --capitals 10000 --start "$START_DATE" --out /tmp/paper.json || exit 1
python -m dashboard.upload /tmp/paper.json paper.json || rc=1
exit $rc
