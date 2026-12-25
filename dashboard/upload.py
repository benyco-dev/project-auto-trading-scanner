#!/usr/bin/env python3
"""공개 버킷에 JSON을 올린다.  python -m dashboard.upload /tmp/paper.json paper.json

Cloud Run 안에서만 쓴다. 이미지에 gcloud가 없어서 메타데이터 서버의 토큰으로 직접 올린다.
"""

import json
import os
import sys

import requests


def upload(path: str, name: str) -> None:
    token = requests.get("http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                         headers={"Metadata-Flavor": "Google"}, timeout=10).json()["access_token"]
    # 브라우저가 옛 성적을 오래 들고 있지 않게 캐시를 짧게 둔다
    meta = {"name": name, "contentType": "application/json", "cacheControl": "no-cache, max-age=60"}
    with open(path, "rb") as f:
        r = requests.post(f"https://storage.googleapis.com/upload/storage/v1/b/{os.environ['SITE_BUCKET']}/o?uploadType=multipart",
                          headers={"Authorization": f"Bearer {token}"}, timeout=60,
                          files={"meta": (None, json.dumps(meta), "application/json"), "file": (None, f, "application/json")})
    r.raise_for_status()
    print("업로드 완료:", name)


if __name__ == "__main__":
    upload(*sys.argv[1:3])
