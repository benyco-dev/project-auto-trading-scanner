// 두 화면(index.html, rsi2.html)이 함께 쓰는 것
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v, d = 2) => v == null || isNaN(v) ? "—" :
  Number(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const usd = (v, d = 2) => v == null || isNaN(v) ? "—" : (v < 0 ? "-$" : "$") + fmt(Math.abs(v), d);
// 한국식: 수익 빨강, 손실 파랑
const cls = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
const signed = (v, suffix = "", money = false) => v == null || isNaN(v) ? '<span class="muted">—</span>' :
  `<span class="${cls(v)}">${v > 0 ? "+" : ""}${money ? usd(v) : fmt(v)}${suffix}</span>`;

function ago(stamp) {
  const t = Date.parse(String(stamp).replace(" UTC", "Z").replace(" ", "T"));
  if (isNaN(t)) return { text: esc(stamp), stale: true };
  const h = (Date.now() - t) / 36e5;
  const text = h < 1 ? `${Math.max(1, Math.round(h * 60))}분 전` : h < 48 ? `${Math.round(h)}시간 전` : `${Math.round(h / 24)}일 전`;
  return { text, stale: h > 80 };   // 평일 매일 갱신이라 주말(금→월 ~72시간)을 넘겨야 노란 점
}

// 데이터는 매일 작업이 올리는 공개 GCS 객체에서 읽는다. 저장소에는 코드만 두고
// 실행 산출물(장부·집계)은 커밋하지 않기 위해서다.
// 로컬에서는 rsi2.html?data=paper.json 으로 붙여 미리보기할 수 있다. 같은 출처만 허용한다 — 외부 주소를
// 받으면 남이 만든 링크로 임의 JSON을 이 페이지에 그릴 수 있다. 글자를 검사하면 "/\다른주소"처럼
// 새는 길이 남으므로, 브라우저가 해석한 결과의 출처를 비교한다.
function dataSrc(url) {
  const q = new URLSearchParams(location.search).get("data");
  if (!q) return url;
  try {
    const u = new URL(q, location.href);
    return u.origin === location.origin && u.protocol === location.protocol ? u.href : url;
  } catch { return url; }   // 주소로 읽을 수 없는 값
}

function load(url, draw, empty) {   // empty: 첫 기록이 아직 없을 때(404) 대신 그릴 빈 장부
  fetch(dataSrc(url), { cache: "no-store" })
    .then((r) => {
      if (r.status === 404 && empty) return empty;
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    })
    .then((data) => {
      const a = ago(data.generated_at);
      document.getElementById("fresh").innerHTML = data.start ? `<b>${esc(data.start)}</b> 출발` : `갱신 <b>${a.text}</b>`;
      document.getElementById("dot").classList.toggle("stale", a.stale);
      draw(data);
    })
    .catch((e) => {
      document.getElementById("fresh").textContent = "불러오기 실패";
      document.getElementById("dot").classList.add("stale");
      const n = document.getElementById("notice");
      n.classList.add("err");
      n.innerHTML = `⚠ 데이터를 불러오지 못했습니다 (${esc(e.message)}). 매일 올라가는 ` +
        `<a href="${url}">${esc(url.split("/").pop())}</a>을 읽습니다.`;
    });
}

// ── 두 화면이 같은 모양으로 그리는 조각 ──
// 트랙은 { equity, total_pct, realized, win_rate, curve, open, closed } 모양이다 (dashboard/report.py, challenge/run.py)

const COLORS = ["--c1", "--c2", "--c3", "--c4", "--c5"].map((c) => `var(${c})`);
const worth = (p) => p.value ?? p.qty * (p.now ?? p.entry);   // 평가액

const kpi = (label, value, sub, size = "mid") => `<div class="card kpi"><div class="label">${label}</div>
  <div class="${size}">${value}</div><div class="sub">${sub}</div></div>`;

const section = (name, note, body, extra = "") => `<section class="card section"><div class="sec-head"><h2>${name}</h2>
  <span class="muted">${note}</span>${extra}</div>${body}</section>`;

// cols: [제목, 칸의 class, 행을 받아 칸 내용을 만드는 함수]. cap을 넘는 줄은 숨겨 두고 more()가 편다
const table = (cols, rows, none, cap = Infinity) => `<div class="scroll"><table class="data">
  <thead><tr>${cols.map(([head, c]) => `<th${c.includes("num") ? ' class="num"' : ""}>${head}</th>`).join("")}</tr></thead>
  <tbody>${rows.map((r, i) => `<tr${i < cap ? "" : " hidden"}>${cols.map(([, c, cell]) => `<td class="${c}">${cell(r)}</td>`).join("")}</tr>`).join("")
    || `<tr><td colspan="${cols.length}" class="muted">${none}</td></tr>`}</tbody></table></div>`;

function compare(tracks, t, name) {
  const best = Math.max(...tracks.map((x) => Math.abs(x.total_pct)), 0.01);
  return `<div class="card kpi"><div class="label">트랙별 수익률</div><div class="cmp">${tracks.map((x) => `
    <div class="cmp-row ${x === t ? "cur" : ""}">
      <span>${name(x)}</span>
      <div class="bar"><span style="width:${(Math.abs(x.total_pct) / best * 100).toFixed(1)}%;
        background:${x.total_pct >= 0 ? "var(--up)" : "var(--down)"}"></span></div>
      <span class="num">${signed(x.total_pct, "%")}</span>
    </div>`).join("")}</div></div>`;
}

function allocation(t, stops = false) {   // stops: 손절가가 있는 전략이면 남은 거리도 보여준다
  const total = t.equity || 1, rows = [...t.open].sort((a, b) => worth(b) - worth(a));
  const cash = total - rows.reduce((s, p) => s + worth(p), 0);
  const line = (name, color, value, rest) => `
    <tr><td class="name"><span class="sw" style="background:${color}"></span>${name}</td>
      <td class="barcell"><div class="bar"><span style="width:${Math.max(0, value / total * 100).toFixed(1)}%;
        background:${color}"></span></div></td>
      <td class="num">${fmt(value / total * 100, 1)}%</td>${rest.map((x) => `<td class="num">${x}</td>`).join("")}</tr>`;
  return section("자산배분", `총자산 대비 비중${stops ? " · 손절까지 = 현재가에서 손절가까지 남은 거리" : ""}`, `
    <div class="scroll"><table class="alloc">
      <thead><tr><th>종목</th><th></th><th class="num">비중</th><th class="num">수익률</th>${stops ? '<th class="num">손절까지</th>' : ""}</tr></thead>
      <tbody>${rows.map((p, i) => line(esc(p.ticker), COLORS[i % COLORS.length], worth(p), [signed(p.pct, "%"),
        ...(stops ? [p.to_stop == null ? "—" : fmt(p.to_stop, 1) + "%"] : [])])).join("")}
        ${!stops && Math.abs(cash / total) < .0005 ? "" : line("현금", "var(--muted)", cash, stops ? ["", ""] : [""])}
      </tbody></table></div>`);
}

function journal(t, cols, none, extra) {
  const all = [...t.closed].sort((a, b) => b.exit_date.localeCompare(a.exit_date)), cap = 15;
  return section("매매일지", `청산 ${all.length}건 · 승률 ${t.win_rate == null ? "—" : esc(t.win_rate) + "%"} · 실현 ${signed(t.realized, "", true)}`,
    table(cols, all, none, cap) + (all.length > cap ? `<button class="more" onclick="more(this)">더 보기 (${all.length - cap}건 남음)</button>` : ""), extra);
}
function more(button) {
  const rows = [...button.parentElement.querySelectorAll("tr[hidden]")], left = rows.length - 30;
  rows.slice(0, 30).forEach((r) => { r.hidden = false; });
  if (left > 0) button.textContent = `더 보기 (${left}건 남음)`; else button.remove();
}

// 탭으로 고른 트랙을 그린다. 고른 탭은 주소의 # 뒤에 남는다
function tabs(tracks, name, draw) {
  const nav = document.getElementById("tabs"), id = (t) => String(t.key ?? t.capital);
  nav.innerHTML = tracks.map((x) => `<a href="#${esc(id(x))}">${name(x)}</a>`).join("");
  const render = () => {
    const at = Math.max(0, tracks.findIndex((x) => id(x) === location.hash.slice(1)));
    [...nav.children].forEach((a, i) => i === at ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
    draw(tracks[at]);
  };
  addEventListener("hashchange", render);
  render();
}
