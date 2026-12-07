// 마지막으로 쓴 기종을 이 브라우저에 기억한다 (비밀 정보 아님, CLAUDE.md 8장)
(function () {
  var KEY = "vdcheck.last";
  var form = document.getElementById("start-form");
  if (!form) return;

  function load() {
    try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { return {}; }
  }
  var last = load();
  // 입력 오류로 다시 그려진 화면이면 서버가 채운 값을 그대로 둔다
  if (last.model && !form.hasAttribute("data-filled")) {
    var radio = form.querySelector('input[name="model"][value="' + CSS.escape(last.model) + '"]');
    if (radio) radio.checked = true;
  }

  // 이 브라우저에서 마지막으로 연 점검으로 돌아가는 링크 (창을 닫았을 때용, 12시간 안의 것만)
  try {
    var recent = JSON.parse(localStorage.getItem("vdcheck.recentRun") || "null");
    if (recent && recent.id && Date.now() - recent.openedAt < 12 * 3600 * 1000) {
      document.getElementById("recent-run-text").textContent =
        recent.robotIp + " (" + new Date(recent.createdAt).toLocaleTimeString("ko-KR") + " 시작)";
      document.getElementById("recent-run-link").href = "/runs/" + encodeURIComponent(recent.id);
      document.getElementById("recent-run").hidden = false;
    }
  } catch (e) { /* 저장소를 못 쓰면 링크 없이 둔다 */ }

  form.addEventListener("submit", function () {
    var checked = form.querySelector("input[name=model]:checked");
    try {
      localStorage.setItem(KEY, JSON.stringify({ model: checked ? checked.value : "" }));
    } catch (e) { /* 저장이 막혀 있어도 점검은 진행한다 */ }
    var btn = document.getElementById("start-btn");
    btn.disabled = true;
    btn.textContent = "시작하는 중...";
  });
})();
