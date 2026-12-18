// 시작 화면: 시리얼 번호를 넣으면 기종과 IP를 미리 보여준다 (점검은 서버가 시리얼로 다시 찾아서 한다)
(function () {
  // 이 브라우저에서 마지막으로 연 점검으로 돌아가는 링크 (창을 닫았을 때용, 12시간 안의 것만)
  try {
    var recent = JSON.parse(localStorage.getItem("vdcheck.recentRun") || "null");
    if (recent && recent.id && Date.now() - recent.openedAt < 12 * 3600 * 1000) {
      document.getElementById("recent-run-text").textContent =
        (recent.serial || recent.robotIp) + " (" + new Date(recent.createdAt).toLocaleTimeString("ko-KR") + " 시작)";
      document.getElementById("recent-run-link").href = "/runs/" + encodeURIComponent(recent.id);
      document.getElementById("recent-run").hidden = false;
    }
  } catch (e) { /* 저장소를 못 쓰면 링크 없이 둔다 */ }

  var form = document.getElementById("start-form");
  if (!form) return;
  var serial = document.getElementById("serial");
  var hint = document.getElementById("serial-hint");
  var timer = null, seq = 0;

  function setHint(text, bad) {
    hint.textContent = text;
    hint.classList.toggle("hint-error", !!bad);
  }
  function lookup() {
    var value = serial.value.trim();
    var mine = ++seq;
    if (value.length < 4) { setHint(""); return; }
    setHint("찾는 중...");
    fetch("/robots/lookup?serial=" + encodeURIComponent(value), { headers: { Accept: "application/json" } })
      .then(function (r) { return r.json().then(function (body) { return { ok: r.ok, body: body }; }); })
      .then(function (res) {
        if (mine !== seq) return;  // 그 사이 다시 입력했으면 버린다
        if (res.ok) setHint(res.body.model + " · " + res.body.ip);
        else setHint(res.body.error || "등록된 기체가 없습니다.", true);
      })
      .catch(function () { if (mine === seq) setHint(""); });
  }
  serial.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(lookup, 400);
  });
  if (serial.value) lookup();

  form.addEventListener("submit", function () {
    var btn = document.getElementById("start-btn");
    btn.disabled = true;
    btn.textContent = "시작하는 중...";
  });
})();
