"""
challenge/core.py

도전 트랙의 순수 계산. 네트워크·파일·시각을 쓰지 않는다 (그건 run.py가 한다).

세 트랙을 같은 날, 같은 수수료로 굴려 비교한다.
  spy  SPY를 사서 그대로 보유 (이겨야 할 기준)
  qqq  QQQ가 10개월 평균보다 위면 QQQ, 아래면 단기국채(BIL)
  ai   다섯 투자 원칙으로 AI가 토론해 매긴 점수의 평균 상위 10종목

AI는 점수만 매긴다. 종목 선정·비중·장부는 전부 여기 코드가 한다.
"""

from __future__ import annotations

import pandas as pd

CAPITAL = 10_000.0
FEE = 0.001          # 토스증권 미국주식 0.1%, 사고팔 때 각각
TOP_N = 10
PROMPT_VERSION = 1   # 지시문을 바꾸면 올린다. 바뀐 달 전후의 성적은 같은 실험이 아니다.

# 성향이 갈려야 토론이 의미가 있다. 실제 인물의 말이 아니라 공개된 투자 원칙만 옮겼다.
PERSONAS = {
    "버핏": "이해하기 쉬운 사업, 오래가는 경쟁우위, 높고 꾸준한 자기자본이익률, 적은 부채를 본다. "
            "훌륭한 기업이라도 가격이 이익에 비해 비싸면 기다린다. 이익이 들쭉날쭉한 기업을 싫어한다.",
    "린치": "이익 성장률에 비해 주가수익비율이 낮은 기업을 찾는다. 실적이 실제로 좋아지고 있어야 한다. "
            "성장이 멈춘 싼 주식은 함정으로 보고, 재무가 튼튼한지 확인한다.",
    "버리": "모두가 좋아하는 종목을 의심한다. 현금흐름과 자산에 비해 극단적으로 싼 것만 산다. "
            "높은 배수, 부채, 이미 많이 오른 주가를 위험으로 보고 하락 가능성을 먼저 따진다.",
    # 처음에는 '싼 가격'을 강조했더니 버리와 점수 상관이 0.93이었다. 위험 관리 쪽으로 갈라놓았다.
    "막스": "틀렸을 때 얼마나 잃는지를 먼저 본다. 이익이 안정적이고 부채가 적고 베타가 낮아 나쁜 해에도 "
            "버틸 종목을 높게 본다. 모두가 낙관하는 종목도, 극단적으로 싸서 망가졌을지 모르는 종목도 "
            "그대로 믿지 않고 낮춘다. 적당한 가격의 견고함을 화려함보다 높게 친다.",
    "드러켄밀러": "과거 실적보다 앞으로 12~18개월의 변화를 본다. 이익과 주가의 방향이 함께 좋아지는 "
                  "종목에 올라탄다. 싸다는 이유만으로 사지 않고, 추세가 꺾이면 미련 없이 버린다.",
}

_SCORES = {"type": "ARRAY", "items": {"type": "OBJECT", "required": ["t", "s"], "properties": {
    "t": {"type": "STRING", "description": "종목 코드"}, "s": {"type": "INTEGER", "description": "0~100"}}}}


def _obj(**props) -> dict:
    return {"type": "OBJECT", "required": list(props), "properties": props}


def _rows(**props) -> dict:
    return {"type": "ARRAY", "items": _obj(**props)}


_S = {"type": "STRING"}
SCHEMA_1 = _obj(scores=_SCORES, best=_rows(ticker=_S, why=_S), worst=_rows(ticker=_S, why=_S))
SCHEMA_2 = _obj(rebuttals=_rows(to=_S, ticker=_S, text=_S), changed=_S, scores=_SCORES)
SCHEMA_SUM = _obj(picks=_rows(ticker=_S, why=_S), bull=_S, bear=_S, summary=_S)


# ── 규칙 ─────────────────────────────────────────────────────────────


MOMENTUM_ASSETS = ("SPY", "QQQ", "EFA")
SAFE_ASSET = "BIL"


def above_average(close: pd.Series, today, months: int = 10) -> tuple[bool, float, float]:
    """지난달까지의 월말 종가가 최근 months개월 평균보다 높은가. (판정, 월말 종가, 평균)

    이번 달 봉은 뺀다. 달 중간 값으로 판단하면 백테스트와 다른 규칙이 된다.
    """
    done = close[close.index < pd.Timestamp(today).replace(day=1)].dropna()
    ends = done.groupby(done.index.to_period("M")).last().tail(months)
    if len(ends) < months:
        raise ValueError(f"월말 종가가 {months}개월치 필요한데 {len(ends)}개월뿐입니다")
    return bool(ends.iloc[-1] > ends.mean()), float(ends.iloc[-1]), float(ends.mean())


def golden_cross(close: pd.Series, today, fast: int = 50, slow: int = 200) -> tuple[bool, float, float]:
    """전일 완성 종가 기준으로 fast일 이동평균이 slow일 이동평균보다 높은가. (판정, fast, slow)

    개장 직후 미완성 봉으로 흔들리지 않도록 today 이전 봉만 쓴다.
    """
    done = close[close.index < pd.Timestamp(today)].dropna()
    if len(done) < slow:
        raise ValueError(f"골든크로스 계산에 {slow}거래일이 필요한데 {len(done)}거래일뿐입니다")
    sma_fast = float(done.tail(fast).mean())
    sma_slow = float(done.tail(slow).mean())
    return sma_fast > sma_slow, sma_fast, sma_slow


def dual_momentum(close: pd.DataFrame, today, months: int = 12) -> tuple[str, dict[str, float], bool]:
    """전월 말 기준 최근 12개월 수익률 1위(SPY·QQQ·EFA)가 BIL보다 높으면 보유, 아니면 BIL."""
    needed = [*MOMENTUM_ASSETS, SAFE_ASSET]
    done = close[needed].loc[close.index < pd.Timestamp(today).replace(day=1)].dropna(how="all").ffill()
    ends = done.groupby(done.index.to_period("M")).last()
    if len(ends) < months + 1:
        raise ValueError(f"듀얼 모멘텀 계산에 완성 월말 {months + 1}개월이 필요한데 {len(ends)}개월뿐입니다")
    recent, past = ends.iloc[-1], ends.iloc[-(months + 1)]
    rets = {t: round(float(recent[t] / past[t] - 1) * 100, 2) for t in needed}
    best = max(MOMENTUM_ASSETS, key=lambda t: rets[t])
    above_bil = rets[best] > rets[SAFE_ASSET]
    return (best if above_bil else SAFE_ASSET), rets, above_bil


# ── 토론 ─────────────────────────────────────────────────────────────


def _role(name: str) -> str:
    return (f"너는 '{name}'의 공개된 투자 원칙을 적용하는 분석가다. 실제 인물이 아니므로 말투를 흉내 내거나 "
            f"본인의 발언인 것처럼 쓰지 말고 원칙만 적용한다.\n원칙: {PERSONAS[name]}\n")


_RULES = ("- 표의 모든 종목에 빠짐없이 0~100점을 준다. 50은 중립이다. 점수가 가운데 몰리지 않게 넓게 쓴다.\n"
          "- 이유는 한국어 60자 이내로, 표의 숫자를 근거로 쓴다.\n"
          "- 표에 없는 최신 뉴스나 숫자를 지어내지 않는다. 빈칸은 '모름'이지 0이 아니다.\n"
          "- 금융업은 예금과 차입이 섞여 순현금과 잉여현금이 뜻이 없어서 비워 두었다. ROE와 PBR로 본다.\n")


def prompt_1(name: str, table: str, as_of: str) -> str:
    return (_role(name) + f"\n아래는 {as_of} 기준 미국 대형주 지표다. 네 원칙으로 볼 때 지금 사서 들고 있고 싶은 "
            "정도를 점수로 매겨라.\n" + _RULES +
            "- best에는 가장 사고 싶은 3종목, worst에는 가장 피하고 싶은 3종목을 이유와 함께 쓴다.\n\n" + table)


def prompt_2(name: str, table: str, as_of: str, round_1: dict[str, dict]) -> str:
    views = "\n".join(
        f"[{n}] 사고 싶다: " + "; ".join(f"{b['ticker']} ({b['why']})" for b in r["best"]) +
        " / 피한다: " + "; ".join(f"{b['ticker']} ({b['why']})" for b in r["worst"])
        for n, r in round_1.items() if n != name)
    mine = ", ".join(f"{x['t']} {x['s']}" for x in round_1[name]["scores"])
    return (_role(name) + f"\n{as_of} 기준 미국 대형주 지표를 놓고 다섯 분석가가 토론 중이다. "
            "다른 분석가들의 첫 의견은 이렇다.\n" + views + f"\n\n네가 처음 매긴 점수: {mine}\n\n"
            "1) rebuttals: 네 원칙에 비춰 동의할 수 없는 주장 2개를 골라 반박한다. to에는 분석가 이름을 쓴다.\n"
            "2) changed: 설득돼서 점수를 고친 종목과 이유를 한 문장으로 쓴다. 없으면 '없음'.\n"
            "3) scores: 토론을 반영한 최종 점수를 모든 종목에 다시 매긴다.\n" + _RULES + "\n" + table)


def prompt_summary(picks: list[tuple[str, float]], clash: dict, round_1: dict, round_2: dict,
                   finals: dict[str, dict[str, int]], table: str) -> str:
    talk = "\n".join(
        f"[{n}] 좋게 봄: " + "; ".join(f"{b['ticker']} ({b['why']})" for b in round_1[n]["best"]) +
        " / 반박: " + "; ".join(f"{b['to']}의 {b['ticker']} ({b['text']})" for b in round_2[n]["rebuttals"])
        for n in round_2)
    # 토론에서 말로 언급된 종목은 몇 개뿐이다. 점수와 지표를 같이 줘야 나머지도 이유를 쓸 수 있다.
    want = [t for t, _ in picks] + [clash["ticker"]]
    marks = "\n".join(f"{t}: " + ", ".join(f"{n} {f[t]}" for n, f in finals.items() if t in f) for t in want)
    head, *rows = table.splitlines()
    rows = [r for r in rows if r.split(",", 1)[0] in want]
    return ("다섯 투자 원칙을 적용한 AI 분석가들의 토론을 주식을 잘 모르는 사람도 읽을 수 있게 한국어로 요약한다.\n"
            "- 실제 인물이 말한 것처럼 쓰지 않는다. '버핏 방식은'처럼 쓴다.\n"
            "- 사라거나 팔라고 권하지 않는다. 아래 토론, 점수, 지표에 없는 사실을 보태지 않는다.\n"
            "- picks: 아래 선정 종목 순서대로, 어느 방식이 왜 높게 봤는지 지표를 근거로 60자 이내.\n"
            f"- bull, bear: 의견이 가장 갈린 {clash['ticker']}에 대해 {clash['bull']} 방식이 높게 본 이유와 "
            f"{clash['bear']} 방식이 낮게 본 이유를 각각 80자 이내.\n"
            "- summary: 이번 달 토론의 흐름을 3문장 이내.\n\n"
            "선정 종목(평균 점수): " + ", ".join(f"{t} {s:.0f}" for t, s in picks) +
            "\n\n분석가별 점수\n" + marks + "\n\n지표\n" + "\n".join([head, *rows]) + "\n\n토론\n" + talk)


def check_scores(raw: dict, tickers: list[str]) -> dict[str, int]:
    """AI가 낸 점수를 검사한다. 모르는 종목과 범위 밖 점수는 버리고, 너무 많이 빠지면 거부한다."""
    known = set(tickers)
    got = {x["t"]: int(x["s"]) for x in raw["scores"] if x["t"] in known and 0 <= x["s"] <= 100}
    if len(got) < 0.95 * len(tickers):
        raise ValueError(f"점수가 {len(got)}/{len(tickers)}종목뿐입니다")
    if len(set(got.values())) < 5:
        raise ValueError("점수가 거의 같아 순위를 매길 수 없습니다")
    return got


def rank(finals: dict[str, dict[str, int]]) -> list[tuple[str, float]]:
    """분석가별 최종 점수의 평균 순위. 동점이면 종목 코드 순(실행할 때마다 같게).

    빠진 점수는 중립(50)으로 센다. 빼고 평균 내면, 낮게 볼 사람이 빠뜨린 종목이 오히려 올라간다.
    """
    avg = pd.DataFrame(finals).fillna(50).mean(axis=1)
    return sorted(((t, float(s)) for t, s in avg.items()), key=lambda x: (-x[1], x[0]))


def biggest_clash(finals: dict[str, dict[str, int]]) -> dict:
    """의견이 가장 갈린 종목과 양쪽 분석가."""
    df = pd.DataFrame(finals).dropna()
    t = (df.max(axis=1) - df.min(axis=1)).idxmax()
    return {"ticker": t, "bull": df.loc[t].idxmax(), "bear": df.loc[t].idxmin(),
            "high": int(df.loc[t].max()), "low": int(df.loc[t].min())}


def score_skill(scores: dict[str, float], returns: pd.Series) -> float:
    """점수 순위와 그 뒤 수익률 순위의 상관(-1~1). 0이면 찍은 것과 같다.

    10종목 성적만 보면 실력인지 운인지 가르는 데 몇 년이 걸린다. 매긴 점수 전부를 쓰면 빨라진다.
    """
    df = pd.DataFrame({"s": pd.Series(scores), "r": returns}).dropna()
    return float(df["s"].rank().corr(df["r"].rank()))


# ── 장부 ─────────────────────────────────────────────────────────────


def simulate(events: list[tuple[str, dict[str, float]]], adj: pd.DataFrame,
             capital: float = CAPITAL, fee: float = FEE) -> tuple[pd.Series, dict[str, float]]:
    """(날짜, 목표 비중) 목록과 배당 포함 종가로 일별 자산과 지금 비중을 계산한다.

    그날 종가에 목표 비중으로 맞춘 것으로 본다. 주식 수를 저장하지 않고 매번 수익률로 다시
    계산하므로, 나중에 분할이나 배당이 생겨도 장부가 틀어지지 않는다.
    """
    plan = dict(events)
    adj = adj.ffill().loc[min(plan):]
    missing = set(plan) - {d.date().isoformat() for d in adj.index}
    if missing:
        raise ValueError(f"장부 날짜의 시세가 없습니다: {sorted(missing)}")
    equity, weights, prev, out = capital, {}, None, {}
    for day, px in adj.iterrows():
        if prev is not None and weights:
            grown = {t: w * px[t] / prev[t] for t, w in weights.items()}
            total = sum(grown.values()) + 1 - sum(weights.values())
            equity *= total
            weights = {t: g / total for t, g in grown.items()}
        target = plan.get(day.date().isoformat())
        if target is not None:
            traded = sum(abs(target.get(t, 0) - weights.get(t, 0)) for t in target.keys() | weights.keys())
            equity *= 1 - fee * traded
            weights = dict(target)
        out[day], prev = equity, px
    return pd.Series(out), weights


def round_trips(events: list[tuple[str, dict[str, float]]], adj: pd.DataFrame, equity: pd.Series,
                capital: float = CAPITAL, fee: float = FEE) -> tuple[list[dict], list[dict]]:
    """장부를 (판 종목, 들고 있는 종목)으로 나눈다. equity는 simulate가 돌려준 일별 자산.

    pnl은 배당 포함 손익이다. RSI(2) 장부(dashboard/report.py)처럼 판 종목은 수수료 후, 들고 있는 종목은
    수수료 전이다. fee는 그 종목을 사고팔며 낸 수수료다. 계속 뽑힌 종목은 달마다 비중만 다시 맞추므로 한 번
    산 것으로 센다. 손익을 다 더하고 들고 있는 종목의 fee를 빼면 자산이 늘어난 만큼과 같다.
    pct는 pnl을 평균 투입액(보유 일수로 가중)으로 나눈 값이다. 주가 등락률을 쓰면 중간에 투입액이 바뀐
    종목은 손익과 부호가 어긋난다.
    """
    adj, closed, held, value, total = adj.ffill(), [], {}, {}, capital
    days = [pd.Timestamp(d) for d, _ in events] + [equity.index[-1]]
    for (day, target), start, end in zip(events, days, days[1:]):
        for t in dict.fromkeys([*held, *target]):
            p = held.setdefault(t, {"ticker": t, "entry_date": day, "pnl": 0.0, "fee": 0.0, "put": 0.0, "days": 0})
            p["fee"] += fee * abs(target.get(t, 0) * total - value.get(t, 0))
            if t not in target:
                closed.append({**held.pop(t), "exit_date": day})
        put = {t: float(equity[start]) * w for t, w in target.items()}
        value = {t: x * float(adj.at[end, t] / adj.at[start, t]) for t, x in put.items()}
        total = float(equity[start]) - sum(put.values()) + sum(value.values())
        for t, p in held.items():
            p["pnl"] += value[t] - put[t]
            p["put"] += put[t] * (end - start).days
            p["days"] += (end - start).days
    live = list(held.values())
    for p in closed:
        p["pnl"] -= p["fee"]
    for p in closed + live:
        put, held_days = p.pop("put"), p.pop("days")
        p["pct"] = p["pnl"] * held_days / put * 100 if put else 0.0   # 오늘 산 종목은 아직 0
    return closed, live
