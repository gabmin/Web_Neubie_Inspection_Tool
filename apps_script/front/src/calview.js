// 캘리 확인 3D 화면 (Apps Script front).
// front용 apps_script/front/Calview.html 은 scripts/build_front_calview.py 가 이 파일로 만든다. 고친 뒤 다시 만든다.
//
// 녹화 앞 10초의 포인트클라우드를 RViz처럼 한 장씩 반복 재생한다. 작업자가 각도를 맞춰
// ① 벽(위에서) ② 바닥(옆에서) ③ 전체 화면을 캡처하면, 결과 PDF 뒤에 캡처 페이지를 붙여 내려받는다.
// 데이터 형식은 app/results/calview.py. 좌표계는 ROS(base_link): X 앞, Y 왼쪽, Z 위.
//
// const cv = mountCalview({ root, THREE, OrbitControls, PDFLib, label,
//                loadData: async () => ArrayBuffer(gzip), loadPdf: async () => ArrayBuffer,
//                pdfName 또는 pdfNameFn: () => 이름 (PDF를 받은 뒤 정해질 때),
//                onState: ({ ready, busy, msg }) => 버튼 상태가 바뀔 때 (선택, 화면 아래 버튼과 맞추기) })
// cv.downloadPdf()  // 이 화면의 [결과 PDF 내려받기]와 같은 동작 (다른 곳의 버튼에서)
// cv.dispose()  // 화면을 닫을 때 (그리기 반복·WebGL 정리)

export function mountCalview(opts) {
  const { root, THREE, OrbitControls, PDFLib } = opts;
  const STEPS = [
    { key: 'wall', title: '① 벽 (위에서)', desc: '빨간 벽이 파란 보조선과 나란한 한 줄이 되도록 돌려 맞추세요.' },
    { key: 'floor', title: '② 바닥 (옆에서)', desc: '흰 바닥이 보조선과 겹치는 평평한 한 줄이 되도록 맞추세요.' },
    { key: 'all', title: '③ 전체 화면', desc: '벽과 바닥이 함께 보이게 비스듬히 맞추세요.' },
  ];
  const STACK = 10;            // 겹쳐 보기: 10장(약 1초)
  const VIEW_HALF_M = 2.2;     // 화면 세로 절반 (m)

  root.classList.add('cv');
  root.innerHTML = `
    <div class="cv-bar">
      <button type="button" class="cv-btn" data-id="play">⏸ 멈춤</button>
      <label>보기 <select data-id="mode">
        <option value="live">RViz처럼 (한 장씩 재생)</option>
        <option value="stack">겹쳐 보기 (1초)</option>
      </select></label>
      <label>점 크기 <input type="range" data-id="size" min="1" max="6" step="0.5" value="1.5"></label>
      <label><input type="checkbox" data-id="guide" checked> 보조선</label>
      <label><input type="checkbox" data-id="grid"> 바닥 격자 (1 m)</label>
    </div>
    <div class="cv-view" data-id="view">
      <div class="cv-guide" data-id="gh"></div><div class="cv-guide cv-v" data-id="gv"></div>
      <div class="cv-hint">왼쪽 끌기: 돌리기 · 오른쪽 끌기: 옮기기 · 휠: 확대</div>
      <div class="cv-loading" data-id="loading">3D 데이터를 불러오는 중...</div>
    </div>
    <div class="cv-steps" data-id="steps"></div>
    <div class="cv-bar">
      <button type="button" class="cv-btn cv-primary" data-id="pdf" disabled>결과 PDF 내려받기 (캘리 포함)</button>
      <span class="cv-msg" data-id="msg">세 장면을 모두 캡처하면 결과 PDF를 내려받을 수 있습니다.</span>
    </div>`;
  const $ = (id) => root.querySelector(`[data-id="${id}"]`);
  const view = $('view'), msg = $('msg');

  // ── 장면 ──────────────────────────────────────────
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(window.devicePixelRatio || 1);
  view.prepend(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x000000);
  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, -100, 100);
  camera.up.set(0, 0, 1);                                  // Z가 위
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = false;
  const grid = new THREE.GridHelper(20, 20, 0x555555, 0x2a2a2a);
  grid.rotation.x = Math.PI / 2;                           // XY 평면
  grid.visible = false;  // 기본은 끔: 켜 두면 흰 바닥 점과 겹쳐 바닥 캘리 상태가 잘 안 보인다 (사용자 결정 2026-12-18)
  scene.add(grid);
  scene.add(new THREE.AxesHelper(0.6));                    // 빨강 X(앞), 초록 Y(왼쪽), 파랑 Z(위)

  let layers = [], duration = 1, frame = 0, playing = true, t0 = performance.now();
  let center = new THREE.Vector3(1.5, 0, 0), floorZ = 0, wallX = 2.5, current = 0, ready = false;
  const captures = {};

  function median(a) { if (!a.length) return 0; const s = Float32Array.from(a).sort(); return s[s.length >> 1]; }
  function decode(b64) {
    const bin = atob(b64), bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const dv = new DataView(bytes.buffer), pos = new Float32Array(bytes.length / 2);
    for (let i = 0; i < pos.length; i++) pos[i] = dv.getInt16(i * 2, true) / 1000;
    return pos;
  }
  async function gunzipJson(buf) {
    const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream('gzip'));
    return JSON.parse(await new Response(stream).text());
  }

  function setData(doc) {
    if (!alive) return;
    duration = doc.duration || 1;
    for (const L of doc.layers) {
      const pos = decode(L.data), starts = [];
      let acc = 0;
      for (const n of L.counts) { starts.push(acc); acc += n; }
      const geo = new THREE.BufferGeometry();
      geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
      const mat = new THREE.PointsMaterial({ color: new THREE.Color(L.color), size: 1.5, sizeAttenuation: false });
      const points = new THREE.Points(geo, mat);
      scene.add(points);
      layers.push({ topic: L.topic, color: L.color, pos, starts, counts: L.counts, times: L.times, points,
                    ground: L.topic.includes('ground') });
    }
    // 시작 각도 기준: 바닥 높이(로봇 앞 2 m), 벽까지 거리(가운데 ±1 m)
    const gz = [], wx = [];
    for (const L of layers) {
      const p = L.pos;
      for (let i = 0; i < p.length; i += 3) {
        if (L.ground) { if (p[i] < 2 && Math.abs(p[i + 1]) < 1) gz.push(p[i + 2]); }
        else if (Math.abs(p[i + 1]) < 1 && p[i] > 0.5 && p[i] < 5) wx.push(p[i]);
      }
    }
    floorZ = median(gz);
    wallX = median(wx) || 2.5;
    grid.position.z = floorZ;
    center.set(wallX / 2, 0, floorZ);
    ready = true;
    $('loading').remove();
    goPreset(0); show(0); renderSteps();
  }

  // 모든 프레임이 한 버퍼에 이어져 있어 보여 줄 구간만 drawRange로 고른다
  function show(f) {
    frame = f;
    const stack = $('mode').value === 'stack';
    for (const L of layers) {
      const n = L.counts.length, i = Math.min(f, n - 1);
      if (stack) {
        const a = Math.max(0, Math.min(i, n - STACK)), b = Math.min(n, a + STACK);
        L.points.geometry.setDrawRange(L.starts[a], L.starts[b - 1] + L.counts[b - 1] - L.starts[a]);
      } else {
        L.points.geometry.setDrawRange(L.starts[i], L.counts[i]);
      }
    }
  }

  function goPreset(i) {
    const c = center.clone();
    let pos, zoom;
    if (i === 0) { c.x = wallX; pos = c.clone().add(new THREE.Vector3(-0.001, 0, 10)); zoom = 0.8; }   // 위에서, 앞쪽이 화면 위
    else if (i === 1) { c.x = 1.2; pos = c.clone().add(new THREE.Vector3(-10, 0, 0)); zoom = 1.0; }    // 로봇 뒤 바닥 높이에서
    else { pos = c.clone().add(new THREE.Vector3(-5, -4, 4)); zoom = 0.8; }                           // 비스듬히
    controls.target.copy(c); camera.position.copy(pos); camera.zoom = zoom;
    camera.updateProjectionMatrix(); controls.update();
  }

  function resize() {
    const w = view.clientWidth, h = view.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.left = -VIEW_HALF_M * w / h; camera.right = VIEW_HALF_M * w / h;
    camera.top = VIEW_HALF_M; camera.bottom = -VIEW_HALF_M;
    camera.updateProjectionMatrix();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(view);
  let alive = true;
  (function loop() {
    if (!alive) return;
    requestAnimationFrame(loop);
    if (ready && playing && layers.length) {
      const t = ((performance.now() - t0) / 1000) % duration, times = layers[0].times;
      let f = 0;
      while (f + 1 < times.length && times[f + 1] <= t) f++;
      if (f !== frame) show(f);
    }
    controls.update();
    renderer.render(scene, camera);
  })();

  // ── 단계 ──────────────────────────────────────────
  function renderSteps() {
    const box = $('steps');
    box.textContent = '';
    STEPS.forEach((s, i) => {
      const el = document.createElement('div');
      el.className = 'cv-step' + (captures[s.key] ? ' cv-done' : '') + (i === current ? ' cv-active' : '');
      const h = document.createElement('h3'); h.textContent = s.title + (captures[s.key] ? ' ✓' : '');
      const p = document.createElement('p'); p.textContent = s.desc;
      const b1 = document.createElement('button'); b1.type = 'button'; b1.className = 'cv-btn'; b1.textContent = '시작 각도로';
      b1.disabled = !ready;
      b1.onclick = () => { current = i; goPreset(i); renderSteps(); };
      const b2 = document.createElement('button'); b2.type = 'button'; b2.className = 'cv-btn cv-primary';
      b2.textContent = captures[s.key] ? '다시 캡처' : '이 각도로 캡처';
      b2.disabled = !ready || (i !== current && !captures[s.key]);
      // 끝난 단계의 [다시 캡처]: 그 단계로 돌아가 시작 각도로 옮긴다 → 맞춘 뒤 다시 캡처
      b2.onclick = i === current ? () => capture(i) : () => { current = i; goPreset(i); renderSteps(); };
      el.append(h, p, b1, b2);
      if (captures[s.key]) { const img = new Image(); img.alt = s.title; img.src = captures[s.key]; el.append(img); }
      box.append(el);
    });
    const all = STEPS.every((s) => captures[s.key]);
    $('pdf').disabled = !all;
    msg.textContent = all ? '세 장면 캡처 완료. 결과 PDF를 내려받으세요.' : '세 장면을 모두 캡처하면 결과 PDF를 내려받을 수 있습니다.';
    notify(false);
  }
  function notify(busy) {
    if (opts.onState) opts.onState({ ready: !$('pdf').disabled, busy, msg: msg.textContent });
  }

  // 화면 그대로 + 아래 제목 띠. 글자를 그림에 넣어 PDF에 한글 폰트가 필요 없게 한다
  function capture(i) {
    renderer.render(scene, camera);
    const W = 1600, H = 800, BAR = 56, c = document.createElement('canvas');
    c.width = W; c.height = H + BAR;
    const g = c.getContext('2d');
    g.fillStyle = '#000'; g.fillRect(0, 0, W, H);
    g.drawImage(renderer.domElement, 0, 0, W, H);
    g.fillStyle = '#fff'; g.fillRect(0, H, W, BAR);
    g.textBaseline = 'middle';
    g.fillStyle = '#111'; g.font = 'bold 26px sans-serif'; g.fillText(STEPS[i].title, 20, H + BAR / 2);
    const legend = layers.map((L) => `${L.ground ? '흰색' : '빨강'} ${L.topic}`).join(' · ');
    g.fillStyle = '#666'; g.font = '20px sans-serif'; g.textAlign = 'right';
    g.fillText(`${opts.label} · ${legend}`, W - 20, H + BAR / 2);
    captures[STEPS[i].key] = c.toDataURL('image/jpeg', 0.9);
    current = Math.min(i + 1, STEPS.length - 1);
    if (!captures[STEPS[current].key]) goPreset(current);
    renderSteps();
  }

  // 결과 PDF 맨 뒤에 캡처 3장을 한 쪽으로 붙인다
  $('pdf').onclick = async () => {
    const btn = $('pdf');
    if (btn.disabled) return;
    btn.disabled = true; msg.textContent = 'PDF 만드는 중...'; notify(true);
    try {
      const pdf = await PDFLib.PDFDocument.load(await opts.loadPdf());
      const { width: PW, height: PH } = pdf.getPage(0).getSize();
      const page = pdf.addPage([PW, PH]), M = 28, GAP = 10;
      let y = PH - M;
      for (const s of STEPS) {
        const jpg = await pdf.embedJpg(captures[s.key]);
        const hh = Math.min((PW - 2 * M) * jpg.height / jpg.width, (PH - 2 * M - 2 * GAP) / 3);
        const ww = hh * jpg.width / jpg.height;
        y -= hh;
        page.drawImage(jpg, { x: (PW - ww) / 2, y, width: ww, height: hh });
        y -= GAP;
      }
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([await pdf.save()], { type: 'application/pdf' }));
      a.download = opts.pdfNameFn ? opts.pdfNameFn() : opts.pdfName;
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      msg.textContent = '내려받았습니다. 맨 뒤 쪽에 캡처 3장이 있습니다.';
    } catch (e) {
      msg.textContent = 'PDF를 만들지 못했습니다. 잠시 뒤 다시 시도하세요.';
      console.error(e);
    }
    btn.disabled = false; notify(false);
  };

  // ── 옵션 ──────────────────────────────────────────
  $('play').onclick = (e) => {
    playing = !playing;
    if (playing && layers.length) t0 = performance.now() - layers[0].times[frame] * 1000;
    e.target.textContent = playing ? '⏸ 멈춤' : '▶ 재생';
  };
  $('mode').onchange = () => { if (ready) show(frame); };
  $('size').oninput = (e) => { for (const L of layers) L.points.material.size = +e.target.value; };
  $('guide').onchange = (e) => { $('gh').hidden = $('gv').hidden = !e.target.checked; };
  $('grid').onchange = (e) => { grid.visible = e.target.checked; };

  renderSteps();
  const handle = {
    downloadPdf() { $('pdf').onclick(); },
    dispose() {
      alive = false;
      observer.disconnect();
      controls.dispose();
      for (const L of layers) { L.points.geometry.dispose(); L.points.material.dispose(); }
      renderer.dispose();
      root.textContent = '';
    },
  };
  opts.loadData().then(gunzipJson).then(setData).catch((e) => {
    console.error(e);
    const box = $('loading');
    if (box) box.textContent = '3D 데이터를 불러오지 못했습니다. 잠시 뒤 다시 시도하세요.';
  });
  return handle;
}
