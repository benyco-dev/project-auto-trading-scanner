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

function load(url, draw, before) {   // before: 첫 기록이 아직 없을 때(404) 대신 그릴 것
  fetch(dataSrc(url), { cache: "no-store" })
    .then((r) => {
      if (r.status === 404 && before) return null;
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return r.json();
    })
    .then((data) => {
      if (!data) {
        document.getElementById("fresh").textContent = "시작 전";
        document.getElementById("dot").classList.add("stale");
        return before();
      }
      const a = ago(data.generated_at);
      document.getElementById("fresh").innerHTML = `갱신 <b>${a.text}</b>`;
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
