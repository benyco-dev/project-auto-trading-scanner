#!/usr/bin/env bash
# Cloud Run job 3개를 만들거나 갱신한다. main에 푸시하면 GitHub Actions가 이걸 실행한다.
# Scheduler는 cloudrun-schedule.sh가 따로 켠다.
#   P=<프로젝트> IMAGE=<AR 이미지> STATE_BUCKET=<비공개 버킷> SITE_BUCKET=<공개 버킷> ./cloud/cloudrun-deploy.sh
set -euo pipefail
: "${P:?}" "${IMAGE:?}" "${STATE_BUCKET:?}" "${SITE_BUCKET:?}"
R=${R:-asia-northeast3}
SA=scanner-job@$P.iam.gserviceaccount.com
ENTRY=$(cat "$(dirname "$0")/cloudrun-entry.sh")
for mode in ${MODES:-scan trade challenge}; do
  # 재시도 0: 같은 날 두 번 돌아 장부가 중복되는 일을 막는다
  gcloud run jobs deploy "scanner-$mode" --project="$P" --region="$R" --image="$IMAGE" \
    --service-account="$SA" --cpu=1 --memory=1Gi --max-retries=0 --task-timeout=40m \
    --set-env-vars="MODE=$mode,DATA_DIR=/data/live,SITE_BUCKET=$SITE_BUCKET" \
    --add-volume="name=state,type=cloud-storage,bucket=$STATE_BUCKET,mount-options=uid=1000;gid=1000;implicit-dirs" \
    --add-volume-mount="volume=state,mount-path=/data" \
    --command=sh --args="^~@~^-c~@~$ENTRY"
done
