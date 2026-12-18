// 진행 화면: 서버에서 진행 상황(SSE)을 받아 단계 목록을 갱신하고, 끝나면 결과 화면을 다시 불러온다.
(function () {
  var LABEL = { pending: "대기", running: "진행 중", done: "완료", failed: "실패", skipped: "건너뜀" };
  var snapEl = document.getElementById("snapshot");
  if (!snapEl) return;
  var snap = JSON.parse(snapEl.textContent);
  var started = new Date(snap.created_at).getTime();
  var finished = snap.finished_at ? new Date(snap.finished_at).getTime() : null;

  function fmtElapsed(ms) {
    var s = Math.max(0, Math.floor(ms / 1000));
    var m = Math.floor(s / 60);
    return (m ? m + "분 " : "") + (s % 60) + "초";
  }
  function tick() {
    var end = finished || Date.now();
    document.getElementById("elapsed").textContent = fmtElapsed(end - started);
  }

  function render(data) {
    var total = data.steps.length;
    var finishedSteps = 0;
    data.steps.forEach(function (s) {
      var li = document.querySelector('#steps li[data-key="' + s.key + '"]');
      if (!li) return;
      li.className = "step step-" + s.status;
      li.querySelector(".step-state").textContent = LABEL[s.status] || s.status;
      li.querySelector(".step-msg").textContent = s.message || "";
      if (s.status !== "pending" && s.status !== "running") finishedSteps += 1;
    });
    document.getElementById("progress-bar").style.width = Math.round(finishedSteps / total * 100) + "%";
    document.getElementById("logger-warning").hidden = !data.logger_warning;
  }

  render(snap);
  tick();

  // 시작 화면에서 "최근 점검"으로 돌아올 수 있게 이 점검 주소를 기억한다
  try {
    localStorage.setItem("vdcheck.recentRun", JSON.stringify({
      id: snap.id, serial: snap.serial, robotIp: snap.robot_ip, createdAt: snap.created_at, openedAt: Date.now(),
    }));
  } catch (e) { /* 저장이 막혀 있어도 화면은 동작한다 */ }

  // 뷰어를 열기 전에 반복 재생을 켜고 왼쪽 설정 창을 닫아 둔다 (같은 사이트라 저장소를 함께 쓴다).
  // 뷰어 주소의 time이 녹화 끝이라, 반복 재생이 켜져 있으면 처음으로 돌아가 자동 재생한다.
  document.querySelectorAll(".viewer-link").forEach(function (link) {
    link.addEventListener("click", function () {
      var KEY = "fox.workspace";
      try {
        var saved = JSON.parse(localStorage.getItem(KEY) || "null") || { state: {}, version: 1 };
        saved.state = saved.state || {};
        saved.state.playbackControls = Object.assign({}, saved.state.playbackControls, { repeat: true });
        saved.state.sidebars = saved.state.sidebars || {};
        saved.state.sidebars.left = Object.assign({}, saved.state.sidebars.left, { open: false });
        saved.state.sidebars.right = Object.assign({}, saved.state.sidebars.right, { open: false });
        localStorage.setItem(KEY, JSON.stringify(saved));
        // PC 테마와 상관없이 뷰어를 어두운 테마로 연다 (밝은 테마에서는 흰 바닥 점이 안 보인다)
        localStorage.setItem("studio.app-configuration.colorScheme", JSON.stringify("dark"));
      } catch (e) { /* 저장소를 못 쓰면 재생 버튼을 직접 누르면 된다 */ }
    });
  });

  // 인쇄할 때는 접힌 결과(항목별 결과, QC 원본)를 모두 펼친다
  window.addEventListener("beforeprint", function () {
    document.querySelectorAll("details").forEach(function (d) { d.open = true; });
  });

  if (snap.status !== "running") return;
  var timer = setInterval(tick, 1000);

  var stopForm = document.getElementById("stop-form");
  if (stopForm) stopForm.addEventListener("submit", function (ev) {
    if (!window.confirm("점검을 중지할까요? 로봇 정리는 끝까지 진행합니다.")) {
      ev.preventDefault();
      return;
    }
    var btn = document.getElementById("stop-btn");
    btn.disabled = true;
    btn.textContent = "중지하는 중...";
  });

  // EventSource는 끊기면 스스로 다시 연결한다 (네트워크가 잠깐 끊겨도 서버 점검은 계속된다)
  var es = new EventSource("/runs/" + encodeURIComponent(snap.id) + "/events");
  es.onmessage = function (ev) {
    var data = JSON.parse(ev.data);
    render(data);
    if (data.status !== "running") {
      es.close();
      clearInterval(timer);
      // 결과 화면은 서버가 그린다
      window.location.reload();
    }
  };
})();
