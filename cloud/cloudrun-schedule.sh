#!/usr/bin/env bash
# job을 정해진 시각(평일)에 실행한다. VM cron을 끈 뒤에 실행할 것.
# 매매는 뉴욕 시간 기준이다. UTC로 고정하면 겨울에 개장(09:30) 전인 08:45에 돌아 전일 종가로 체결된다.
set -euo pipefail
: "${P:?P=<프로젝트> 필요}"
R=${R:-asia-northeast3}
SA=scanner-job@$P.iam.gserviceaccount.com
for x in "trade|45 9 * * 1-5|America/New_York" "scan|30 21 * * 1-5|Etc/UTC" "challenge|50 9 * * 1-5|America/New_York"; do
  IFS='|' read -r m cron tz <<<"$x"
  gcloud run jobs add-iam-policy-binding "scanner-$m" --project="$P" --region="$R" \
    --member="serviceAccount:$SA" --role=roles/run.invoker --format=none
  gcloud scheduler jobs describe "scanner-$m" --project="$P" --location="$R" >/dev/null 2>&1 && verb=update || verb=create
  gcloud scheduler jobs $verb http "scanner-$m" --project="$P" --location="$R" --schedule="$cron" --time-zone="$tz" \
    --http-method=POST --uri="https://run.googleapis.com/v2/projects/$P/locations/$R/jobs/scanner-$m:run" \
    --oauth-service-account-email="$SA"
done
