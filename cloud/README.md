# Cloud Run 배포

`main`에 푸시하면 GitHub Actions([`deploy.yml`](../.github/workflows/deploy.yml))가 테스트하고,
이미지를 만들어 Artifact Registry에 올리고, 작업 세 개를 갱신한다. 구조도는
[맨 위 README](../README.md#매일-자동으로-돌리기-cloud-run)에 있다.

| 파일 | 역할 |
|---|---|
| `cloudrun-entry.sh` | 컨테이너 안에서 실행되는 순서. `MODE`(scan, trade, challenge)로 갈린다 |
| `cloudrun-deploy.sh` | 작업 세 개를 만들거나 갱신한다. GitHub Actions가 부른다 |
| `cloudrun-schedule.sh` | 예약을 만들거나 갱신한다 |
| `challenge-setup.sh` | AI 호출 권한, 지출 상한, GitHub 인증, 이미지 정리 규칙을 준비한다 |

## 처음 한 번

서비스 계정 `scanner-job`(두 버킷에 `storage.objectUser`), 비공개 버킷과 공개 버킷, Artifact
Registry 저장소 `auto-trading-scanner`가 있어야 한다.

```bash
export P=<your-project> STATE_BUCKET=<private-bucket> SITE_BUCKET=<public-bucket>
echo | gcloud storage cp - gs://$STATE_BUCKET/live/.keep   # 폴더가 있어야 작업이 시작된다
# 아직 이미지가 없으니 구글의 예제 이미지로 작업 3개의 틀만 만든다
IMAGE=us-docker.pkg.dev/cloudrun/container/job:latest ./cloudrun-deploy.sh
./challenge-setup.sh       # 권한, 지출 상한, GitHub 인증과 시크릿
git push                   # GitHub Actions가 진짜 이미지로 바꾼다
./cloudrun-schedule.sh     # 예약 시작
```

세 스크립트 모두 다시 실행해도 된다.

## 자주 쓰는 것

```bash
# 도전 트랙을 실제 장부와 분리된 폴더에서 시험 (AI 비용이 든다)
echo | gcloud storage cp - gs://$STATE_BUCKET/test/.keep
gcloud run jobs execute scanner-challenge --project=$P --region=asia-northeast3 --wait \
  --update-env-vars="DATA_DIR=/data/test,SITE_PREFIX=test-,CHALLENGE_ARGS=--force"

# 잠시 멈추기 / 다시 켜기
gcloud scheduler jobs pause scanner-challenge --project=$P --location=asia-northeast3
gcloud scheduler jobs resume scanner-challenge --project=$P --location=asia-northeast3

# 이전 이미지로 되돌리기
IMAGE=<이전 이미지> ./cloudrun-deploy.sh
```

지출 상한에 걸리면 Vertex AI만 멈추고 다음 달 1일에 저절로 풀린다.

## 예전 VM 방식

`deploy.sh`, `startup-script.sh`, `install-trading-cron.sh`, `check-logs.sh`, `delete.sh`,
`security-hardening.sh`와 `../dashboard/publish.sh`, `../dashboard/refresh.sh`는 Compute Engine
VM에서 cron으로 돌리던 때의 스크립트다. 지금은 쓰지 않는다.
