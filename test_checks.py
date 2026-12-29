#!/usr/bin/env python3
"""고친 로직만 확인하는 최소 self-check.  실행: python test_checks.py"""

import json
import os
import sys
import tempfile
from datetime import date

import pandas as pd

from challenge import core, run
from scanner import market_open
from strategies import LegacyParams, RSI2Params, build_params, legacy_latest_signal, rsi2_trend_trades
from toss.exit_positions import exit_reason, ledger_cash_flow, open_positions
from dashboard.report import build_report
from toss.place_orders import select_candidates


def _df(closes):
    idx = pd.date_range("2026-01-01", periods=len(closes), freq="D")
    c = pd.Series(closes, index=idx, dtype=float)
    return pd.DataFrame({"Close": c, "High": c * 1.01, "Low": c * 0.99})


def test_legacy_ignores_nan_disparity():
    # 이격도(15일)를 계산할 봉이 부족한 구간에서는 시그널이 나오면 안 된다.
    # 예전 코드는 NaN > 85 가 False라 가드가 뚫렸다.
    df = _df([10, 9.5, 9, 8.5, 8, 7.5, 7, 6.5, 6, 5.5, 12, 13])
    assert legacy_latest_signal(df, LegacyParams()) is None


def test_rsi2_stop_below_entry():
    # 진입가보다 손절가가 낮아야 사이징 분모가 양수가 된다.
    # 200일선 위(장기 상승) + 마지막에 급락 → RSI(2)가 10 아래로 떨어지는 형태
    closes = [100 + i for i in range(220)] + [316, 310, 304, 300, 305, 312, 318]
    trades = rsi2_trend_trades(_df(closes), RSI2Params())
    assert not trades.empty
    assert (trades["stop_price"] < trades["entry_price"]).all()


def test_build_params_picks_strategy():
    class A:
        strategy = "legacy"
        macd_fast, macd_slow, macd_signal = 5, 25, 9
        disparity_window, disparity_threshold, lookback = 15, 85.0, 20
        trend_sma, rsi_period, rsi_threshold, exit_sma = 200, 2, 10.0, 5
        atr_period, atr_mult, max_hold_days = 14, 2.5, 10

    assert isinstance(build_params("legacy", A), LegacyParams)
    assert isinstance(build_params("rsi2_trend", A), RSI2Params)


def test_open_positions_nets_buys_and_sells(tmp_path="/tmp/_ol.csv"):
    pd.DataFrame([
        {"ticker": "AAA", "date": "2026-09-01", "strategy": "rsi2_trend", "side": "BUY",
         "quantity": 10, "price": 100.0, "stop_price": 90.0, "filled_at": "2026-09-01", "result": ""},
        {"ticker": "BBB", "date": "2026-09-01", "strategy": "rsi2_trend", "side": "BUY",
         "quantity": 5, "price": 50.0, "stop_price": 45.0, "filled_at": "2026-09-01", "result": ""},
        {"ticker": "BBB", "date": "2026-09-03", "strategy": "rsi2_trend", "side": "SELL",
         "quantity": 5, "price": 55.0, "stop_price": 45.0, "filled_at": "2026-09-03", "result": ""},
    ]).to_csv(tmp_path, index=False)
    pos = {p["ticker"]: p for p in open_positions(tmp_path)}
    assert set(pos) == {"AAA"}, pos          # 전량 매도한 BBB는 빠져야 한다
    assert pos["AAA"]["quantity"] == 10


def test_exit_rules():
    today = date(2026, 9, 10)
    pos = {"ticker": "AAA", "quantity": 10, "stop_price": 90.0, "filled_at": "2026-09-09", "strategy": "x"}

    # 손절: 저가가 손절가를 깨면 사유는 stop
    df = _df([100] * 10 + [89])
    assert exit_reason(df, pos, 5, 10, today)[0] == "stop"

    # 익절: 종가가 5일선 위
    df = _df([100, 99, 98, 97, 96, 120])
    assert exit_reason(df, pos, 5, 10, today)[0] == "target_sma"

    # 미충족: 손절가 위 + 5일선 아래 + 보유일 부족 → 유지
    df = _df([100, 101, 102, 103, 104, 99])
    assert exit_reason(df, pos, 5, 10, today) is None


def _sig(ticker, d, entry, stop):
    return {"ticker": ticker, "date": d, "strategy": "rsi2_trend",
            "entry_price": str(entry), "stop_price": str(stop)}


def test_stale_signals_do_not_starve_fresh_ones():
    # 옛 시그널이 손절폭이 제일 좁아도 새 시그널 자리를 뺏으면 안 된다.
    # (모의매매 첫 주: 손절폭 $1짜리 DOC 옛 시그널이 5자리를 매일 점령 → 8거래일 매수 0건)
    today = date(2026, 9, 19)
    old = [_sig(f"OLD{i}", "2026-09-09", 20.0, 19.0) for i in range(5)]   # 손절폭 1.0
    new = [_sig("NEW", "2026-09-18", 100.0, 95.0)]                       # 손절폭 5.0
    picked = select_candidates(pd.DataFrame(old + new), set(), today, max_age_days=3, max_orders=5)
    assert list(picked["ticker"]) == ["NEW"], picked


def test_one_position_per_ticker():
    # 같은 스캔에 같은 종목이 두 번(전략이 다를 때 등) 있으면 하나만, 보유 중이면 제외.
    today = date(2026, 9, 19)
    df = pd.DataFrame([
        _sig("RF", "2026-09-18", 28.48, 26.94),
        {**_sig("RF", "2026-09-18", 28.48, 26.94), "strategy": "legacy"},
        _sig("HELD", "2026-09-18", 50.0, 48.0),
        _sig("BAX", "2026-09-18", 22.8, 20.82),
    ])
    picked = select_candidates(df, {"HELD"}, today, max_age_days=3, max_orders=5)
    assert sorted(picked["ticker"]) == ["BAX", "RF"], picked


def test_only_latest_scan_is_tradable():
    # 백테스트는 시그널 당일만 진입한다. 이틀 전 시그널은 RSI가 이미 회복됐을 수 있다.
    today = date(2026, 9, 19)
    df = pd.DataFrame([
        _sig("OLD2", "2026-09-16", 30.0, 29.0),
        _sig("OLD1", "2026-09-17", 30.0, 29.0),
        _sig("NEW", "2026-09-18", 80.0, 75.0),
    ])
    picked = select_candidates(df, set(), today, max_age_days=3, max_orders=5)
    assert list(picked["ticker"]) == ["NEW"], picked


def test_ledger_cash_compounds_realized_pnl(path="/tmp/_ledger.csv"):
    # 모의 현금은 실현 손익이 누적돼야 한다 (예전엔 매일 원금으로 되돌아갔다).
    pd.DataFrame([
        {"ticker": "A", "side": "BUY", "quantity": 10, "price": 100.0},
        {"ticker": "A", "side": "SELL", "quantity": 10, "price": 90.0},   # -100 손실
        {"ticker": "B", "side": "BUY", "quantity": 5, "price": 40.0},     # 보유 중 200
    ]).to_csv(path, index=False)
    flow = ledger_cash_flow(path)
    assert flow == -300.0, flow                     # 900 - 1000 - 200
    assert 2000 + flow == 1700.0                    # 현금 = 원금 + 흐름 (손실 반영)


def test_exit_ignores_todays_partial_bar_for_target():
    # 익절은 완성된 일봉 종가로만 판단. 개장 15분 반짝 상승에 팔면 안 된다.
    today = date(2026, 9, 18)
    idx = pd.date_range("2026-09-01", "2026-09-18", freq="B")
    close = [100.0] * (len(idx) - 1) + [120.0]       # 오늘(미완성) 봉만 SMA10 위로 튐
    df = pd.DataFrame({"Close": close, "High": close, "Low": [99.0] * len(idx)}, index=idx)
    df.loc[df.index[-2], "Close"] = 98.0             # 어제 종가는 SMA10 아래
    pos = {"ticker": "A", "quantity": 1, "stop_price": 90.0, "filled_at": "2026-09-15", "strategy": "x"}
    assert exit_reason(df, pos, 10, 20, today) is None


def test_time_exit_counts_trading_days():
    # 시간청산은 달력일이 아니라 거래일(봉 수). 금요일 매수 → 주말은 세지 않는다.
    today = date(2026, 9, 23)
    idx = pd.date_range("2026-08-01", "2026-09-23", freq="B")
    df = pd.DataFrame({"Close": [100.0] * len(idx), "High": 101.0, "Low": 99.0}, index=idx)
    pos = {"ticker": "A", "quantity": 1, "stop_price": 90.0, "filled_at": "2026-09-18", "strategy": "x"}
    # 9/18(금)~9/22(월) 완성봉 = 3거래일 (달력으로는 4일)
    assert exit_reason(df, pos, 10, 4, today) is None
    assert exit_reason(df, pos, 10, 3, today)[0].startswith("time")

def test_report_splits_closed_and_open_with_fees():
    # 장부 → 청산/보유 분리, 수수료 차감, 평가손익 계산.
    orders = pd.DataFrame([
        {"ticker": "A", "side": "BUY", "quantity": 10, "price": 100.0,
         "stop_price": 90.0, "filled_at": "2026-09-21", "result": ""},
        {"ticker": "A", "side": "SELL", "quantity": 10, "price": 110.0,
         "stop_price": 90.0, "filled_at": "2026-09-25", "result": "target_sma | {}"},
        {"ticker": "B", "side": "BUY", "quantity": 5, "price": 50.0,
         "stop_price": 45.0, "filled_at": "2026-09-28", "result": ""},
    ])
    rep = build_report({2000: orders}, pd.DataFrame(), {"B": 60.0}, "x")
    t = rep["tracks"][0]

    assert len(t["closed"]) == 1 and len(t["open"]) == 1
    c = t["closed"][0]
    assert c["pnl"] == 100.0 - round(10 * 210 * 0.001, 2)   # 총이익 100 - 수수료 2.1
    assert c["reason"] == "target_sma"
    assert t["open"][0]["pnl"] == 50.0                      # (60-50) x 5, 미실현이라 수수료 미차감
    assert t["open"][0]["to_stop"] == round((60 / 45 - 1) * 100, 2)


def test_report_handles_empty_ledger_on_start_day():
    # 1월 4일 첫날 매수가 0건이어도 $10,000 현금 곡선을 정상 생성해야 한다.
    idx = pd.to_datetime(["2027-01-04", "2027-01-05"])
    px = pd.DataFrame({"SPY": [600.0, 605.0]}, index=idx)
    empty = pd.DataFrame(columns=["ticker", "date", "strategy", "side", "quantity", "price", "stop_price", "filled_at", "result"])
    rep = build_report({10000: empty}, px, {"SPY": 605.0}, "2027-01-05 15:00 UTC")
    t = rep["tracks"][0]
    assert t["capital"] == 10000 and t["equity"] == 10000.0 and t["fees"] == 0.0
    assert t["curve"] == [{"date": "2027-01-04", "equity": 10000.0}, {"date": "2027-01-05", "equity": 10000.0}]


# ── 도전 트랙 ────────────────────────────────────────────────────────


def test_ten_month_rule_ignores_current_month():
    # 이번 달 급락은 아직 월말이 아니라 판단에 쓰면 안 된다.
    idx = pd.date_range("2026-01-01", "2026-12-10", freq="B")
    c = pd.Series([100.0 + d.month for d in idx], index=idx)
    c[idx >= "2026-12-01"] = 1.0
    above, last, avg = core.above_average(c, date(2026, 12, 10))
    assert above and last == 111.0 and avg == 106.5, (above, last, avg)   # 2~11월 말 평균


def test_golden_cross_and_dual_momentum_ignore_incomplete_bars():
    idx = pd.date_range("2025-10-01", "2027-02-10", freq="B")
    spy = pd.Series([100.0 + i * 0.2 for i in range(len(idx))], index=idx)
    spy.loc["2027-02-10"] = 1.0   # 오늘 미완성 봉 급락은 무시해야 한다
    above, sma50, sma200 = core.golden_cross(spy, date(2027, 2, 10))
    assert above and sma50 > sma200

    px = pd.DataFrame({
        "SPY": 100.0, "QQQ": 100.0, "EFA": 100.0, "BIL": 100.0,
    }, index=idx)
    px.loc["2026-12-01":, "EFA"] = 125.0
    px.loc["2027-01-01":, "SPY"] = 115.0
    px.loc["2027-02-01":, "EFA"] = 10.0   # 이번 달 급락은 2월 판단에 쓰지 않는다
    winner, rets, above_bil = core.dual_momentum(px, date(2027, 2, 5))
    assert winner == "EFA" and above_bil and rets["EFA"] == 25.0, (winner, rets)


def test_simulate_fees_drift_and_missing_day():
    idx = pd.to_datetime(["2027-01-04", "2027-01-05", "2027-02-01"])
    px = pd.DataFrame({"A": [10.0, 20.0, 20.0], "B": [10.0, 10.0, 10.0]}, index=idx)
    eq, w = core.simulate([("2027-01-04", {"A": .5, "B": .5}), ("2027-02-01", {"B": 1.0})], px, 1000, .001)
    assert round(eq.iloc[0], 6) == 999.0                    # 첫 매수 수수료 0.1%
    assert round(eq.iloc[1], 6) == 1498.5                   # A가 두 배 → 자산 1.5배
    # 그사이 비중은 A 2/3, B 1/3로 움직였다. B 100%로 바꾸면 2/3 팔고 2/3 산다
    assert round(eq.iloc[2], 6) == round(1498.5 * (1 - .001 * 4 / 3), 6)
    assert w == {"B": 1.0}
    try:
        core.simulate([("2027-01-06", {"A": 1.0})], px)
        raise AssertionError("시세가 없는 날의 장부를 조용히 넘기면 안 된다")
    except ValueError:
        pass


def test_round_trips_add_up_to_equity():
    idx = pd.to_datetime(["2027-01-04", "2027-02-01", "2027-02-02"])
    px = pd.DataFrame({"A": [10.0, 20.0, 20.0], "B": [10.0, 10.0, 11.0]}, index=idx)
    plan = [("2027-01-04", {"A": .5, "B": .5}), ("2027-02-01", {"B": 1.0})]
    eq, _ = core.simulate(plan, px, 1000, .001)
    closed, held = core.round_trips(plan, px, eq, 1000, .001)
    a, b = closed[0], held[0]
    assert (a["ticker"], a["entry_date"], a["exit_date"]) == ("A", "2027-01-04", "2027-02-01") and len(closed) == 1
    assert round(a["pnl"], 6) == 499.5 - 1.499                                # 999의 절반이 두 배, 수수료 후
    assert round(a["pct"], 6) == round(a["pnl"] / 499.5 * 100, 6)
    put = (499.5 * 28 + eq.iloc[1] * 1) / 29                                  # B에 넣은 돈: 28일은 절반, 하루는 전부
    assert b["entry_date"] == "2027-01-04" and round(b["pct"], 6) == round(b["pnl"] / put * 100, 6)   # 산 날은 그대로다
    assert round(a["fee"], 6) == round(b["fee"], 6) == .5 + .999               # A는 사고 다 팔고, B는 사고 더 샀다
    assert round(1000 + a["pnl"] + b["pnl"] - b["fee"], 6) == round(eq.iloc[-1], 6)


def test_scores_are_checked_and_ranked():
    names = [f"T{i:02d}" for i in range(20)]
    good = {"scores": [{"t": t, "s": i * 5} for i, t in enumerate(names)] + [{"t": "FAKE", "s": 99}]}
    got = core.check_scores(good, names)
    assert "FAKE" not in got and len(got) == 20             # 없는 종목을 지어내도 담기지 않는다
    for bad in ({"scores": good["scores"][:10]}, {"scores": [{"t": t, "s": 50} for t in names]}):
        try:
            core.check_scores(bad, names)
            raise AssertionError("빠지거나 똑같은 점수는 거부해야 한다")
        except ValueError:
            pass
    ranking = core.rank({"a": {"X": 80, "B": 80, "Z": 10}, "b": {"X": 80, "B": 80, "Z": 90}})
    assert [t for t, _ in ranking] == ["B", "X", "Z"]       # 동점은 코드 순이라 늘 같은 결과
    assert core.biggest_clash({"a": {"X": 80, "Z": 10}, "b": {"X": 70, "Z": 90}})["ticker"] == "Z"
    assert core.score_skill({"A": 3, "B": 2, "C": 1}, pd.Series({"A": .3, "B": .2, "C": .1})) == 1.0


def test_missing_score_counts_as_neutral():
    # 낮게 볼 사람이 빠뜨렸다고 순위가 올라가면 안 된다. 한 명만 95점을 준 X는 (95+50)/2다.
    ranking = dict(core.rank({"a": {"X": 95, "Y": 85}, "b": {"Y": 85}}))
    assert ranking == {"Y": 85.0, "X": 72.5}, ranking


def test_market_holidays():
    closed = ["2026-11-26", "2026-12-25", "2027-01-01", "2027-03-26", "2027-07-05", "2027-01-02"]   # 마지막은 토요일
    opened = ["2026-12-24", "2027-01-04", "2027-10-11", "2027-11-11"]   # 콜럼버스·재향군인의 날에는 연다
    assert not any(market_open(date.fromisoformat(d)) for d in closed)
    assert all(market_open(date.fromisoformat(d)) for d in opened)


def test_challenge_months():
    names = [f"T{i:02d}" for i in range(20)]
    asked, broken, gone, now = [], {"린치"}, set(), [date(2027, 1, 4)]

    def fake(prompt, schema, usage, calls, check=None):
        who = next((n for n in core.PERSONAS if prompt.startswith(f"너는 '{n}'")), "요약")
        asked.append({id(core.SCHEMA_1): "1", id(core.SCHEMA_2): "2"}.get(id(schema), "s") + who)
        if who in broken:
            raise RuntimeError("HTTP 503")
        usage.append({"input": 1000, "output": 1000})
        view = [{"ticker": "T01", "why": "이유"}] * 3
        return {"scores": [{"t": t, "s": i * 5} for i, t in enumerate(names)], "best": view, "worst": view,
                "rebuttals": [{"to": "버리", "ticker": "T01", "text": "반박"}] * 2, "changed": "없음",
                "picks": [{"ticker": "T19", "why": "가장 높은 점수"}], "bull": "찬성", "bear": "반대", "summary": "요약"}

    idx = pd.date_range("2025-10-01", "2027-03-08", freq="B")
    px = pd.DataFrame(100.0, index=idx, columns=names + run.BASE)
    px.loc["2027-01-20":, "T19"] = 200.0     # AI가 담은 종목 하나가 두 배
    px.loc["2027-01-29":, "QQQ"] = 120.0     # 1월 말에 10개월선 위로
    fakes = {"ask": fake, "fetch_table": lambda t, p: "표", "ny_today": lambda: now[0],
             "fetch_index_tickers": lambda page: names + ["GOOG"],
             "fetch_prices": lambda t, start: px.loc[str(start):str(now[0]), [x for x in t if x not in gone]].copy()}
    keep, argv = {k: getattr(run, k) for k in fakes}, sys.argv
    for k, f in fakes.items():
        setattr(run, k, f)
    try:
        with tempfile.TemporaryDirectory() as d:
            sys.argv = ["run", "--dir", f"{d}/c", "--out", f"{d}/out.json"]

            def go(day, *fail):
                now[0] = date.fromisoformat(day)
                broken.clear()
                broken.update(fail)
                asked.clear()
                code = run.main()
                return code, json.load(open(f"{d}/out.json")) if os.path.exists(f"{d}/out.json") else None

            # 첫날 한 명이 실패: 알림이 가도록 1로 끝나고, 아무 트랙도 혼자 먼저 출발하지 않는다
            assert go("2027-01-04", "린치") == (1, None) and len(asked) == 5
            # 다음 날에는 남은 것만 부른다
            code, out = go("2027-01-05")
            assert code == 0 and sorted(asked) == sorted(["1린치"] + [f"2{n}" for n in core.PERSONAS] + ["s요약"]), asked
            assert [t["key"] for t in out["tracks"]] == ["spy", "ai", "qqq", "golden_cross", "dual_momentum"]
            assert [t["curve"][0]["date"] for t in out["tracks"]] == ["2027-01-05"] * 5
            assert all(t["equity"] == 9990.0 for t in out["tracks"])
            assert out["ai"]["picks"][0]["ticker"] == "T19" and len(out["ai"]["picks"]) == 10
            by_key = {t["key"]: t for t in out["tracks"]}
            assert by_key["qqq"]["open"][0]["ticker"] == "BIL"               # 평균과 같으면 '위'가 아니다
            assert by_key["golden_cross"]["open"][0]["ticker"] == "BIL"      # 50일선 == 200일선이면 BIL
            assert by_key["dual_momentum"]["open"][0]["ticker"] == "BIL"     # 수익률 0% == BIL이면 BIL
            assert all((t["fees"], t["drawdown"], t["closed"]) == (10.0, -0.1, []) for t in out["tracks"])
            # 이미 담은 달과 휴장일에는 AI를 부르지 않는다
            assert go("2027-01-06")[0] == 0 and asked == []
            assert go("2027-01-18")[0] == 0 and asked == []

            # 2월: AI가 전부 실패해도 규칙은 제때 QQQ/듀얼모멘텀으로 바뀌고 성적도 갱신된다. AI는 지난달 종목 그대로
            code, out = go("2027-02-01", *core.PERSONAS)
            by_key = {t["key"]: t for t in out["tracks"]}
            spy, ai, qqq, gc, mom = (by_key[k] for k in ("spy", "ai", "qqq", "golden_cross", "dual_momentum"))
            assert code == 1 and qqq["open"][0]["ticker"] == "QQQ" and out["ai"]["month"] == "2027-01"
            assert mom["open"][0]["ticker"] == "QQQ"                         # QQQ가 12개월 1위(+20%) > BIL(0%)
            assert [(p["ticker"], p["exit_date"]) for p in qqq["closed"]] == [("BIL", "2027-02-01")]
            assert (qqq["realized"], qqq["win_rate"]) == (-19.99, 0.0)       # 제자리에 팔면 왕복 수수료만큼 진 것이다
            assert len(ai["open"]) == 10 and ai["equity"] == round(9990 * 1.1, 2), ai["equity"]
            assert ai["unrealized"] == 999.0 and round(sum(p["value"] for p in ai["open"]), 2) == ai["equity"]
            # 다음 날 성공하면 AI만 새로 담고, 지난달 점수가 맞았는지 남긴다
            code, out = go("2027-02-02")
            assert code == 0 and out["ai"]["month"] == "2027-02" and out["skill"][0]["month"] == "2027-01"
            assert out["skill"][0]["value"] > 0                               # 1등 종목만 올랐으니 양수

            # SPY가 오르면 골든크로스가 월중에도 SPY로 갈아탄다
            px.loc["2027-02-02":, "SPY"] = 130.0
            code, out = go("2027-02-03")
            by_key = {t["key"]: t for t in out["tracks"]}
            assert code == 0 and by_key["golden_cross"]["open"][0]["ticker"] == "SPY"

            # 담았던 종목이 Yahoo에서 사라져도 저장해 둔 시세로 계산이 이어진다
            before = by_key["ai"]["equity"]
            gone.add("T19")
            code, out = go("2027-02-04")
            assert code == 0 and {t["key"]: t for t in out["tracks"]}["ai"]["equity"] == before

            # 3월: 다섯째 거래일까지만 시도한다. 여섯째 날에는 부르지 않고 조용히 성적만 갱신한다
            assert go("2027-03-05", *core.PERSONAS)[0] == 1 and len(asked) == 5
            assert go("2027-03-08", *core.PERSONAS)[0] == 0 and asked == []
    finally:
        sys.argv = argv
        for k, f in keep.items():
            setattr(run, k, f)


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("test_"):
            check()
    print("all checks passed")
