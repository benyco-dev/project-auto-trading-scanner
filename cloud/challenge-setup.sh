#!/usr/bin/env bash
# 도전 트랙에 필요한 GCP·GitHub 준비. 여러 번 실행해도 된다 (이미 있는 것은 건너뛴다).
#   P=<프로젝트> STATE_BUCKET=<비공개 버킷> SITE_BUCKET=<공개 버킷> ./cloud/challenge-setup.sh
# 먼저 cloudrun-deploy.sh로 job 3개가 있어야 한다. gcloud와 gh에 로그인돼 있어야 한다.
set -euo pipefail
: "${P:?}" "${STATE_BUCKET:?}" "${SITE_BUCKET:?}"
R=${R:-asia-northeast3}
CAP_KRW=${CAP_KRW:-9000}
REPO=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
NUM=$(gcloud projects describe "$P" --format='value(projectNumber)')
JOB_SA=scanner-job@$P.iam.gserviceaccount.com
DEPLOY_SA=deploy-scanner@$P.iam.gserviceaccount.com
has() { "$@" >/dev/null 2>&1; }

echo "1. AI 호출 권한 하나만 든 역할 (roles/aiplatform.user는 권한이 수백 개다)"
has gcloud iam roles describe geminiCaller --project="$P" ||
  gcloud iam roles create geminiCaller --project="$P" --title="Gemini 호출만" \
    --permissions=aiplatform.endpoints.predict --stage=GA --format=none
gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$JOB_SA" \
  --role="projects/$P/roles/geminiCaller" --condition=None --format=none

echo "2. Vertex AI 월 지출 상한 ${CAP_KRW}원 (넘으면 이 프로젝트의 Vertex AI만 멈춘다)"
BA=$(gcloud billing projects describe "$P" --format='value(billingAccountName.basename())')
api() { curl -sS -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "X-Goog-User-Project: $P" -H 'Content-Type: application/json' "$@"; }
URL=https://billingbudgets.googleapis.com/v1/billingAccounts/$BA/budgets
VERTEX=services/C7E2-9256-1C43
if api "$URL?pageSize=100" | NUM=$NUM VERTEX=$VERTEX python3 -c '
import json, os, sys
hit = [b for b in json.load(sys.stdin).get("budgets", []) if "spendCap" in b
       and b["budgetFilter"].get("projects") == ["projects/" + os.environ["NUM"]]
       and b["budgetFilter"].get("services") == [os.environ["VERTEX"]]]
sys.exit(0 if hit else 1)'; then echo "   이미 있음"; else
  api -X POST "$URL" -d '{"displayName": "Vertex AI 월 지출 상한",
    "budgetFilter": {"projects": ["projects/'"$NUM"'"], "services": ["'$VERTEX'"],
                     "creditTypesTreatment": "EXCLUDE_ALL_CREDITS", "calendarPeriod": "MONTH"},
    "amount": {"specifiedAmount": {"currencyCode": "KRW", "units": "'"$CAP_KRW"'"}},
    "thresholdRules": [{"thresholdPercent": 0.5}, {"thresholdPercent": 0.8}, {"thresholdPercent": 1.0}],
    "notificationsRule": {"enableProjectLevelRecipients": true},
    "spendCap": {"inputState": "CONFIGURED"}}' | python3 -c '
import json, sys
d = json.load(sys.stdin)
sys.exit("   실패: " + d["error"]["message"]) if "error" in d else print("   만듦:", d["spendCap"])'
fi

echo "3. GitHub Actions가 키 없이 배포하는 인증 ($REPO 의 main에서만)"
has gcloud iam workload-identity-pools describe scanner-github --location=global --project="$P" ||
  gcloud iam workload-identity-pools create scanner-github --location=global --project="$P" --display-name="scanner GitHub" --format=none
has gcloud iam workload-identity-pools providers describe github --workload-identity-pool=scanner-github --location=global --project="$P" ||
  gcloud iam workload-identity-pools providers create-oidc github --workload-identity-pool=scanner-github \
    --location=global --project="$P" --issuer-uri=https://token.actions.githubusercontent.com \
    --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition="assertion.repository=='$REPO' && assertion.ref=='refs/heads/main'" --format=none
has gcloud iam service-accounts describe "$DEPLOY_SA" --project="$P" || {
  gcloud iam service-accounts create deploy-scanner --project="$P" --display-name="스캐너 배포 (GitHub Actions)" --format=none
  sleep 10   # 새 계정이 퍼지기 전에 권한을 주면 실패한다
}
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA" --project="$P" --role=roles/iam.workloadIdentityUser --format=none \
  --member="principalSet://iam.googleapis.com/projects/$NUM/locations/global/workloadIdentityPools/scanner-github/attribute.repository/$REPO"

echo "4. 배포 계정 권한: 이 이미지 저장소와 이 job 3개만"
gcloud artifacts repositories add-iam-policy-binding auto-trading-scanner --project="$P" --location="$R" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/artifactregistry.writer --format=none
for m in scan trade challenge; do
  gcloud run jobs add-iam-policy-binding "scanner-$m" --project="$P" --region="$R" \
    --member="serviceAccount:$DEPLOY_SA" --role=roles/run.developer --format=none
done
# 갱신이 끝났는지 조회하는 권한(run.operations.get)은 job 단위로 줄 수 없어서 읽기 전용만 프로젝트에 준다
gcloud projects add-iam-policy-binding "$P" --member="serviceAccount:$DEPLOY_SA" --role=roles/run.viewer --condition=None --format=none
gcloud iam service-accounts add-iam-policy-binding "$JOB_SA" --project="$P" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/iam.serviceAccountUser --format=none

echo "5. 이미지는 최근 3개만 보관"
policy=$(mktemp)
echo '[{"name": "keep-3", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 3}},
       {"name": "delete-old", "action": {"type": "Delete"}, "condition": {"tagState": "any", "olderThan": "1d"}}]' > "$policy"
gcloud artifacts repositories set-cleanup-policies auto-trading-scanner --project="$P" --location="$R" --policy="$policy" --no-dry-run --format=none
rm -f "$policy"

echo "6. GitHub 시크릿 (공개 저장소라 프로젝트 이름도 시크릿으로 둔다)"
gh secret set GCP_PROJECT --body "$P"
gh secret set GCP_SA_EMAIL --body "$DEPLOY_SA"
gh secret set GCP_WIF_PROVIDER --body "projects/$NUM/locations/global/workloadIdentityPools/scanner-github/providers/github"
gh secret set STATE_BUCKET --body "$STATE_BUCKET"
gh secret set SITE_BUCKET --body "$SITE_BUCKET"
echo "끝"
