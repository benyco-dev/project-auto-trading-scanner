#!/usr/bin/env python3
"""
challenge/run.py

도전 트랙의 입출력: 시세·재무 수집, Vertex AI 호출, 장부 저장, 공개 JSON 만들기.
계산은 전부 core.py에 있다.

평일마다 돌지만 토론과 종목 교체는 한 달에 한 번이다. 매일 도는 이유는 성적을 갱신하고,
실패한 달을 다음 거래일에 이어서 하기 위해서다.

  python -m challenge.run --dir ./_challenge --out docs/challenge.json
  python -m challenge.run --dir /tmp/try --out /tmp/try.json --force   # 날짜 조건 없이 지금 한 번

저장하는 것 (--dir 아래)
  ledger.json          달마다 세 트랙의 목표 비중
  debates/2027-01.json 토론 원본, 넣은 표, 모델 이름, 사용량
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

from challenge import core
from scanner import fetch_index_tickers, market_open, ny_today

MODEL = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen")
MAX_CALLS = 15        # 한 번 실행에서 AI를 부르는 최대 횟수 (정상이면 11번)
TRY_DAYS = 5          # 매달 앞 5거래일까지만 토론을 시도한다
USD_PER_M = (1.5, 7.5)  # 입력, 출력 100만 토큰당 달러 (gemini-4-hydrogen, 전역)
BASE = ["SPY", "QQQ", "EFA", "BIL"]


# ── 시세와 재무 ──────────────────────────────────────────────────────


def fetch_prices(tickers: list[str], start) -> pd.DataFrame:
    """배당 포함(수정) 종가."""
    px = yf.download(tickers, start=str(start), auto_adjust=True, progress=False)["Close"]
    lost = [t for t in tickers if t not in px or px[t].isna().all()]
    if lost and (len(lost) > 5 or set(lost) & set(BASE)):
        raise RuntimeError(f"시세를 못 받은 종목이 {len(lost)}개입니다: {lost[:8]}")
    return px.drop(columns=[t for t in lost if t in px]).ffill()   # 개장 직후엔 오늘 봉이 늦는 종목이 있다


def fetch_base(today, force: bool) -> pd.DataFrame:
    """SPY·QQQ·EFA·BIL 시세. 오늘 봉이 아직 없으면 잠깐 기다린다 — 그냥 가면 어제 날짜로 기록된다."""
    for left in (3, 2, 1, 0):
        px = fetch_prices(BASE, today - timedelta(days=460))
        if force or px.index[-1].date() == today:
            return px
        if left:
            print("  오늘 시세가 아직 없어 2분 뒤 다시 받습니다")
            time.sleep(120)
    raise RuntimeError("오늘 시세가 없습니다. 달력에 없는 임시 휴장일일 수도 있습니다")


def remember(path: Path, px: pd.DataFrame, held: list[str]) -> pd.DataFrame:
    """못 받은 종목은 지난번에 저장한 시세로 채운다.

    인수되거나 코드가 바뀐 종목은 Yahoo에서 사라진다. 성적은 늘 처음부터 다시 계산하므로, 담았던 종목
    하나가 사라지면 그 뒤로 계속 깨진다. 종목마다 자기 수익률만 쓰니 옛 시세를 열째로 가져와도 맞다.
    """
    old = pd.read_csv(path, index_col=0, parse_dates=True) if path.exists() else pd.DataFrame()
    for t in held:
        if t not in px:
            if t not in old:
                raise RuntimeError(f"{t} 시세를 받은 적이 없어 성적을 계산할 수 없습니다")
            print(f"  {t} 시세를 못 받아 저장해 둔 값을 씁니다. 그 뒤로는 제자리로 계산됩니다")
            px[t] = old[t]
    px = px.ffill()
    px.to_csv(path)
    return px


def fetch_table(tickers: list[str], px: pd.DataFrame) -> str:
    """AI에게 보여줄 지표 표(CSV). 뉴스는 넣지 않는다 — 숫자만 보고 토론하게 한다."""
    def one(t: str) -> dict:
        try:
            i = yf.Ticker(t).info
        except Exception as e:   # 한 종목 때문에 전체를 멈추지 않는다. 많이 실패하면 아래에서 멈춘다
            print(f"  재무 조회 실패 {t}: {type(e).__name__}")
            return {}
        cap = i.get("marketCap")
        pct = lambda k: None if i.get(k) is None else i[k] * 100
        # 은행의 현금은 대부분 고객 예금이다. 그대로 주면 AI가 '순현금이 많아 안전하다'고 읽는다
        bank = i.get("sector") == "Financial Services"
        cash = None if bank or i.get("totalDebt") is None else (i.get("totalCash") or 0) - i["totalDebt"]
        free = None if bank else i.get("freeCashflow")
        return {"이름": i.get("shortName"), "업종": i.get("sector"), "시총(십억$)": cap and cap / 1e9,
                "PER": i.get("trailingPE"), "예상PER": i.get("forwardPE"), "PBR": i.get("priceToBook"),
                "ROE%": pct("returnOnEquity"), "영업이익률%": pct("operatingMargins"),
                "매출성장%": pct("revenueGrowth"), "이익성장%": pct("earningsGrowth"),
                "잉여현금/시총%": cap and free and free / cap * 100,
                "순현금(십억$)": None if cash is None else cash / 1e9, "배당%": i.get("dividendYield"),
                "베타": i.get("beta")}

    with ThreadPoolExecutor(6) as pool:
        df = pd.DataFrame(dict(zip(tickers, pool.map(one, tickers)))).T
    if df["시총(십억$)"].isna().mean() > 0.1:
        raise RuntimeError("재무 지표를 못 받은 종목이 10%를 넘습니다")
    year = px.tail(252)
    df["1년수익률%"] = (year.iloc[-1] / year.iloc[0] - 1) * 100
    df["1년고점대비%"] = (year.iloc[-1] / year.max() - 1) * 100
    text = df[["이름", "업종"]]
    nums = df.drop(columns=["이름", "업종"]).apply(pd.to_numeric, errors="coerce").round(1)
    return pd.concat([text, nums], axis=1).to_csv(index_label="종목")


# ── Vertex AI ────────────────────────────────────────────────────────


def _auth() -> tuple[str, str]:
    """(프로젝트 ID, 토큰). Cloud Run은 메타데이터 서버, 로컬은 gcloud 로그인을 쓴다. 키 파일은 없다."""
    meta = "http://metadata.google.internal/computeMetadata/v1/"
    get = lambda path: requests.get(meta + path, headers={"Metadata-Flavor": "Google"}, timeout=3)
    try:
        return get("project/project-id").text, get("instance/service-accounts/default/token").json()["access_token"]
    except requests.RequestException:
        cli = lambda *a: subprocess.run(["gcloud", *a], capture_output=True, text=True, check=True).stdout.strip()
        return os.environ.get("GOOGLE_CLOUD_PROJECT") or cli("config", "get-value", "project"), cli("auth", "print-access-token")


def ask(prompt: str, schema: dict, usage: list, calls, check=lambda raw: None) -> dict:
    """정해진 형식(JSON)의 답을 받는다. 형식이 틀리거나 서버가 바쁘면 두 번까지 다시 부른다.

    calls는 이번 실행의 호출 번호(itertools.count). 여러 스레드가 함께 써도 한도를 넘지 않는다.
    """
    project, token = _auth()
    url = (f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/global"
           f"/publishers/google/models/{MODEL}:generateContent")
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                 "maxOutputTokens": 24000, "thinkingConfig": {"thinkingLevel": "MEDIUM"}}}
    why = ""
    for attempt in range(3):
        if next(calls) > MAX_CALLS:
            raise RuntimeError(f"이번 실행의 AI 호출 한도 {MAX_CALLS}번을 다 썼습니다 (마지막 문제: {why})")
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {token}"}, json=body, timeout=(10, 300))
        except requests.RequestException as e:
            why = type(e).__name__
        else:
            if r.status_code == 200:
                d = r.json()
                m = d.get("usageMetadata", {})
                usage.append({"input": m.get("promptTokenCount", 0),
                              "output": m.get("candidatesTokenCount", 0) + m.get("thoughtsTokenCount", 0)})
                try:
                    raw = json.loads("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]))
                    check(raw)
                    return raw
                except (KeyError, IndexError, ValueError, TypeError) as e:
                    why = f"답 형식 문제({d.get('candidates', [{}])[0].get('finishReason')}): {e}"
            elif r.status_code in (429, 500, 502, 503, 504):
                why = f"HTTP {r.status_code}"
            else:
                raise RuntimeError(f"Vertex AI HTTP {r.status_code}: {r.text[:300]}")
        print(f"  AI 재시도 {attempt + 1}: {why}")
        time.sleep(10 * 2 ** attempt)
    raise RuntimeError(f"AI 응답을 받지 못했습니다: {why}")


def debate(folder: Path, month: str, as_of: str, table: str, tickers: list[str]) -> dict:
    """두 라운드 토론과 요약. 답을 받을 때마다 저장해서, 실패한 날 다음에는 남은 것만 부른다."""
    path = folder / "debates" / f"{month}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = json.loads(path.read_text("utf-8")) if path.exists() else {
        "month": month, "date": as_of, "model": MODEL, "prompt_version": core.PROMPT_VERSION,
        "tickers": tickers, "table": table, "round_1": {}, "round_2": {}, "summary": None, "usage": []}
    calls = itertools.count(1)
    save = lambda: path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
    check = lambda raw: core.check_scores(raw, rec["tickers"])

    def play(key: str, prompt, schema: dict) -> None:
        errors = []
        with ThreadPoolExecutor(len(core.PERSONAS)) as pool:
            jobs = {pool.submit(ask, prompt(n), schema, rec["usage"], calls, check): n
                    for n in core.PERSONAS if n not in rec[key]}
            for job in as_completed(jobs):
                try:
                    rec[key][jobs[job]] = job.result()
                    print(f"  {key} {jobs[job]} 완료")
                except Exception as e:   # 나머지 답은 살려서 저장한 뒤에 멈춘다
                    errors.append(f"{jobs[job]}: {e}")
                save()
        if errors:
            raise RuntimeError(f"{key} 실패 — " + " / ".join(errors))

    play("round_1", lambda n: core.prompt_1(n, rec["table"], rec["date"]), core.SCHEMA_1)
    play("round_2", lambda n: core.prompt_2(n, rec["table"], rec["date"], rec["round_1"]), core.SCHEMA_2)

    finals = {n: core.check_scores(r, rec["tickers"]) for n, r in rec["round_2"].items()}
    ranking = core.rank(finals)
    rec["scores"], rec["clash"] = dict(ranking), core.biggest_clash(finals)
    if not rec["summary"]:
        try:
            rec["summary"] = ask(core.prompt_summary(ranking[:core.TOP_N], rec["clash"], rec["round_1"],
                                                     rec["round_2"], finals, rec["table"]),
                                 core.SCHEMA_SUM, rec["usage"], calls)
        finally:
            save()
    rec["cost_usd"] = round(sum(u["input"] * USD_PER_M[0] + u["output"] * USD_PER_M[1]
                                for u in rec["usage"]) / 1e6, 3)
    save()
    return rec


# ── 한 달에 한 번 ────────────────────────────────────────────────────


def pick(folder: Path, events: list[dict], month: str, today) -> tuple[dict[str, float], dict | None]:
    """AI 토론으로 이번 달 비중을 정한다. (비중, 지난달 점수가 맞았는지)"""
    tickers = [t for t in fetch_index_tickers("S%26P_100") if t != "GOOG"]   # GOOGL과 같은 회사
    px = fetch_prices(tickers, today - timedelta(days=430))
    tickers = [t for t in tickers if t in px]
    rec = debate(folder, month, px.index[-1].date().isoformat(), fetch_table(tickers, px), tickers)
    weights = {t: 1 / core.TOP_N for t in list(rec["scores"])[:core.TOP_N]}
    past = [e for e in events if "ai" in e["tracks"]]
    if not past:
        return weights, None
    old = json.loads((folder / "debates" / f"{past[-1]['month']}.json").read_text("utf-8"))["scores"]
    since = px.loc[past[-1]["date"]:, [t for t in old if t in px]]
    value = core.score_skill(old, since.iloc[-1] / since.iloc[0] - 1)
    return weights, None if pd.isna(value) else {"month": past[-1]["month"], "value": round(value, 3)}


def decide(folder: Path, events: list[dict], today, px: pd.DataFrame, force: bool) -> tuple[dict | None, str | None]:
    """이번 달에 아직 안 정한 트랙의 목표 비중. (새 사건 또는 None, AI 오류 또는 None)"""
    month, day = today.isoformat()[:7], px.index[-1].date().isoformat()
    done = {k for e in events if e["month"] == month for k in e["tracks"]}
    nth = int((px.index >= pd.Timestamp(today).replace(day=1)).sum())   # 이번 달 몇 번째 거래일
    new, error = {"month": month, "date": day, "tracks": {}}, None

    if "ai" not in done and (force or nth <= TRY_DAYS):
        try:
            new["tracks"]["ai"], skill = pick(folder, events, month, today)
            if skill:
                new["skill"] = skill
        except Exception as e:   # AI가 안 돼도 성적 갱신과 규칙 트랙은 계속한다
            error = f"{type(e).__name__}: {e}\n" + (
                "다음 거래일에 이어서 합니다" if nth < TRY_DAYS else "이번 달은 더 시도하지 않고 지난달 종목을 그대로 둡니다")

    # 첫 달에는 다섯 트랙이 같은 날 출발해야 비교가 된다. 그 뒤로는 AI가 실패해도 규칙은 제때 바꾼다
    if "qqq" not in done and (events or "ai" in new["tracks"]):
        above, last, avg = core.above_average(px["QQQ"], today)
        gc_above, sma50, sma200 = core.golden_cross(px["SPY"], today)
        gc_asset = "SPY" if gc_above else core.SAFE_ASSET
        winner, rets, above_bil = core.dual_momentum(px, today)
        new["tracks"].update(
            spy={"SPY": 1.0},
            qqq={"QQQ" if above else core.SAFE_ASSET: 1.0},
            golden_cross={gc_asset: 1.0},
            dual_momentum={winner: 1.0},
        )
        new["qqq"] = {"above": above, "close": round(last, 2), "average": round(avg, 2)}
        new["golden_cross"] = {"above": gc_above, "sma50": round(sma50, 2), "sma200": round(sma200, 2), "holding": gc_asset}
        new["dual_momentum"] = {"holding": winner, "above_bil": above_bil, "returns_12m": rets}
    elif events:
        # 골든크로스는 월간이 아니라 매일 교차 여부를 확인하고, 포지션이 바뀔 때만 기록한다
        gc_above, sma50, sma200 = core.golden_cross(px["SPY"], today)
        gc_asset = "SPY" if gc_above else core.SAFE_ASSET
        prev_gc = [e["tracks"]["golden_cross"] for e in events if "golden_cross" in e["tracks"]]
        if not prev_gc or next(iter(prev_gc[-1])) != gc_asset:
            new["tracks"]["golden_cross"] = {gc_asset: 1.0}
            new["golden_cross"] = {"above": gc_above, "sma50": round(sma50, 2), "sma200": round(sma200, 2), "holding": gc_asset}
    return (new if new["tracks"] else None), error


def report(folder: Path, events: list[dict]) -> dict:
    """장부로 공개 JSON을 만든다. 프로젝트 이름이나 오류 내용은 넣지 않는다."""
    held = sorted({t for e in events for w in e["tracks"].values() for t in w} | {"SPY"})
    # 며칠 앞에서부터 받아야 첫날 봉이 늦은 종목도 직전 값으로 채워진다
    px = remember(folder / "prices.csv", fetch_prices(held, pd.Timestamp(events[0]["date"]).date() - timedelta(days=10)), held)
    tracks = []
    for key, name in (
        ("spy", "SPY 보유"),
        ("ai", "AI 토론"),
        ("qqq", "QQQ 10개월선"),
        ("golden_cross", "골든크로스"),
        ("dual_momentum", "듀얼 모멘텀"),
    ):
        plan = [(e["date"], e["tracks"][key]) for e in events if key in e["tracks"]]
        if not plan:
            continue
        eq, weights = core.simulate(plan, px)
        tidy = lambda p: {k: round(v, 2) if isinstance(v, float) else v for k, v in p.items()}
        closed, live = ([tidy(p) for p in rows] for rows in core.round_trips(plan, px, eq))   # 합계도 화면에 보이는 값으로
        now = float(eq.iloc[-1])
        tracks.append({   # RSI(2)의 paper.json과 같은 이름을 쓴다. 두 화면이 같은 코드(docs/common.js)로 그린다
            "key": key, "name": name, "equity": round(now, 2),
            "total_pct": round((now / core.CAPITAL - 1) * 100, 2),
            "drawdown": round(float((eq / eq.cummax().clip(lower=core.CAPITAL) - 1).min()) * 100, 2),
            "realized": round(sum(p["pnl"] for p in closed), 2), "unrealized": round(sum(p["pnl"] for p in live), 2),
            "fees": round(sum(p["fee"] for p in closed + live), 2),
            "win_rate": round(sum(p["pnl"] > 0 for p in closed) / len(closed) * 100, 1) if closed else None,
            "curve": [{"date": d.date().isoformat(), "equity": round(v, 2)} for d, v in eq.items()],
            "open": [{**p, "value": round(weights[p["ticker"]] * now, 2)} for p in live],
            "closed": closed})

    out = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "capital": core.CAPITAL, "commission_pct": core.FEE * 100, "tracks": tracks,
           "qqq": ([e["qqq"] for e in events if "qqq" in e] or [None])[-1],
           "golden_cross": ([e["golden_cross"] for e in events if "golden_cross" in e] or [None])[-1],
           "dual_momentum": ([e["dual_momentum"] for e in events if "dual_momentum" in e] or [None])[-1],
           "skill": [e["skill"] for e in events if e.get("skill")], "ai": None}
    past = [e for e in events if "ai" in e["tracks"]]
    if past:
        r = json.loads((folder / "debates" / f"{past[-1]['month']}.json").read_text("utf-8"))
        cut = lambda s: str(s)[:300]
        why = {p["ticker"]: cut(p["why"]) for p in r["summary"]["picks"]}
        out["ai"] = {
            "month": r["month"], "date": past[-1]["date"], "model": r["model"], "count": len(r["tickers"]),
            "summary": cut(r["summary"]["summary"]),
            "picks": [{"ticker": t, "score": round(s, 1), "why": why.get(t, "")}
                      for t, s in list(r["scores"].items())[:core.TOP_N]],
            "clash": {**r["clash"], "bull_why": cut(r["summary"]["bull"]), "bear_why": cut(r["summary"]["bear"])},
            "rebuttals": [{"from": n, "to": cut(b["to"]), "ticker": cut(b["ticker"]), "text": cut(b["text"])}
                          for n, x in r["round_2"].items() for b in x["rebuttals"][:2]]}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="SPY 보유, QQQ 10개월선, AI 토론 모의 트랙")
    ap.add_argument("--dir", type=Path, required=True, help="장부와 토론을 두는 폴더")
    ap.add_argument("--out", type=Path, required=True, help="공개 JSON을 쓸 경로")
    ap.add_argument("--force", action="store_true", help="시험용: 휴장일과 거래일 조건을 무시한다")
    a = ap.parse_args()

    today = ny_today()
    if not a.force and not market_open(today):
        print("휴장일이라 아무것도 하지 않습니다")
        return 0
    a.dir.mkdir(parents=True, exist_ok=True)
    book = a.dir / "ledger.json"
    events = json.loads(book.read_text("utf-8")) if book.exists() else []

    event, failed = decide(a.dir, events, today, fetch_base(today, a.force), a.force)
    if event:
        events.append(event)
        book.write_text(json.dumps(events, ensure_ascii=False, indent=1), "utf-8")
        print(f"{event['month']} 기록: " + ", ".join(f"{k} {len(w)}종목" for k, w in event["tracks"].items()))
    if events:
        # NaN이 섞이면 브라우저가 JSON을 읽지 못한다. 망가진 파일을 올리느니 여기서 멈춘다
        text = json.dumps(report(a.dir, events), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        a.out.write_text(text, "utf-8")
        print(f"{a.out} 생성 완료")
    if failed:
        print(f"이번 달 토론 실패 — {failed}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
