const canvas = document.getElementById('map');
const ctx = canvas.getContext('2d');
const summaryEl = document.getElementById('summary');
const detailEl = document.getElementById('detail');
const scaleBar = createMapScaleBar(document.getElementById('scaleBar'), { maxWidthPx: 160 });
const modeButtons = [...document.querySelectorAll('.mode-btn')];

let activeMode = 'residents';
let showRail = true;
let showBox = true;
let dpr = 1, width = 0, height = 0;
let centerLon = (source.bounds[0] + source.bounds[2]) / 2;
let centerLat = (source.bounds[1] + source.bounds[3]) / 2;
let scale = 1;
let dragging = false, lastX = 0, lastY = 0;
let touches = new Map(), pinchDistance = 0;
let lastMouse = null;

// 經度依中心緯度補償 cos(lat)，使東京圈正方 5km 外推範圍維持正確長寬比
const cosLat = Math.cos(centerLat * Math.PI / 180);

function project(lon, lat) {
  return [(lon - centerLon) * cosLat * scale + width / 2, (centerLat - lat) * scale + height / 2];
}
function unproject(x, y) {
  return [(x - width / 2) / (scale * cosLat) + centerLon, centerLat - (y - height / 2) / scale];
}

function renderSummary() {
  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  const cells = cfg.legendColors.map(c => `<span class="legend-cell" style="background:${c}"></span>`).join('');
  const ticks = cfg.ticks.map(t => `<span>${t}</span>`).join('');
  summaryEl.innerHTML = `
    <div class="title">${cfg.label}</div>
    <div>範囲：東京圏全駅グループ（${source.tokyoGroupCount.toLocaleString('ja-JP')}組）＋外周 ${(source.bufferM / 1000).toFixed(0)} km</div>
    <div>表示：${layer.count.toLocaleString('ja-JP')} メッシュ ／ 合計 ${layer.total.toLocaleString('ja-JP')} ${cfg.unit}</div>
    <div>最大値：${layer.maxVal.toLocaleString('ja-JP')} ${cfg.unit} ／ 一次メッシュ ${layer.primaries.length} 区分</div>
    <div class="legend-wrap">
      <div class="muted">全国対数12段階カラー区分（p1〜p99.9・${cfg.valueLabel}）</div>
      <div class="legend-steps">${cells}</div>
      <div class="legend-ticks">${ticks}</div>
    </div>
    <div class="controls">
      <label><input type="checkbox" id="chkRail" ${showRail ? 'checked' : ''}> 鉄道路線・駅</label>
      <label><input type="checkbox" id="chkBox" ${showBox ? 'checked' : ''}> 範囲枠線</label>
    </div>
    <div class="muted" style="margin-top:4px;">
      <span class="dot-tokyo"></span>東京圏駅　<span class="dot-other"></span>圏外駅　<span class="line-rail"></span>鉄道
    </div>
    <div class="muted">ドラッグ：移動　ピンチ／スクロール：拡大縮小　1・2キー：切替</div>
  `;
  document.getElementById('chkRail').addEventListener('change', e => { showRail = e.target.checked; draw(); });
  document.getElementById('chkBox').addEventListener('change', e => { showBox = e.target.checked; draw(); });
}

function resize(first = false) {
  dpr = window.devicePixelRatio || 1;
  width = innerWidth;
  height = innerHeight;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  canvas.style.width = width + 'px';
  canvas.style.height = height + 'px';
  if (first) {
    const lonSpan = Math.max(.001, (source.bounds[2] - source.bounds[0]) * cosLat);
    const latSpan = Math.max(.001, source.bounds[3] - source.bounds[1]);
    scale = .92 * Math.min(width / lonSpan, height / latSpan);
  }
  draw();
}

function draw() {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#0d1117';
  ctx.fillRect(0, 0, width, height);

  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  const showGrid = scale * cfg.cellH > 6;

  // 依色階分桶批次繪製，維持大範圍高密度縮放流暢度
  for (let bi = 0; bi < layer.buckets.length; bi++) {
    const items = layer.buckets[bi];
    if (!items.length) continue;
    ctx.fillStyle = cfg.colors[bi];
    for (let i = 0; i < items.length; i++) {
      const b = items[i].b;
      const p1 = project(b[0], b[3]);
      const p2 = project(b[2], b[1]);
      if (p2[0] < 0 || p1[0] > width || p2[1] < 0 || p1[1] > height) continue;
      ctx.fillRect(p1[0], p1[1], Math.max(1, p2[0] - p1[0]), Math.max(1, p2[1] - p1[1]));
    }
  }

  if (showGrid) {
    ctx.strokeStyle = 'rgba(230, 238, 246, .16)';
    ctx.lineWidth = .5;
    ctx.beginPath();
    for (let bi = 0; bi < layer.buckets.length; bi++) {
      const items = layer.buckets[bi];
      for (let i = 0; i < items.length; i++) {
        const b = items[i].b;
        const p1 = project(b[0], b[3]);
        const p2 = project(b[2], b[1]);
        if (p2[0] < 0 || p1[0] > width || p2[1] < 0 || p1[1] > height) continue;
        ctx.rect(p1[0], p1[1], p2[0] - p1[0], p2[1] - p1[1]);
      }
    }
    ctx.stroke();
  }

  if (showBox) {
    // 東京圈外推 5km 方形範圍（實線）與原始東京圈車站組包圍盒（虛線）
    const b1 = project(source.bounds[0], source.bounds[3]);
    const b2 = project(source.bounds[2], source.bounds[1]);
    ctx.save();
    ctx.strokeStyle = 'rgba(255, 255, 255, .45)';
    ctx.lineWidth = 1.2;
    ctx.strokeRect(b1[0], b1[1], b2[0] - b1[0], b2[1] - b1[1]);
    const r1 = project(source.rawBounds[0], source.rawBounds[3]);
    const r2 = project(source.rawBounds[2], source.rawBounds[1]);
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = 'rgba(255, 160, 190, .55)';
    ctx.strokeRect(r1[0], r1[1], r2[0] - r1[0], r2[1] - r1[1]);
    ctx.restore();
  }

  if (showRail) {
    ctx.strokeStyle = '#000000';
    ctx.lineWidth = Math.max(0.8, Math.min(1.8, scale / 1400));
    ctx.beginPath();
    for (const r of source.rails) {
      const a = project(r[0], r[1]);
      const b = project(r[2], r[3]);
      if ((a[0] < 0 && b[0] < 0) || (a[0] > width && b[0] > width) || (a[1] < 0 && b[1] < 0) || (a[1] > height && b[1] > height)) continue;
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
    }
    ctx.stroke();

    const radius = Math.max(1.8, Math.min(3.5, scale / 900));
    ctx.fillStyle = '#94a3b8';
    for (const s of source.stations) {
      if (s[3] === 1) continue;
      const p = project(s[0], s[1]);
      if (p[0] < -4 || p[0] > width + 4 || p[1] < -4 || p[1] > height + 4) continue;
      ctx.beginPath();
      ctx.arc(p[0], p[1], radius * 0.8, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.fillStyle = '#ff5c8a';
    for (const s of source.stations) {
      if (s[3] !== 1) continue;
      const p = project(s[0], s[1]);
      if (p[0] < -4 || p[0] > width + 4 || p[1] < -4 || p[1] > height + 4) continue;
      ctx.beginPath();
      ctx.arc(p[0], p[1], radius, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  if (scaleBar) {
    scaleBar.update(equirectangularMetersPerPixel(scale, cosLat, centerLat));
  }
}

function meshAt(x, y) {
  const [lon, lat] = unproject(x, y);
  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  for (const primary of layer.primaries) {
    const west = 100 + Number(primary.slice(2, 4));
    const south = Number(primary.slice(0, 2)) * 2 / 3;
    if (lon < west || lon >= west + 1 || lat < south || lat >= south + 2 / 3) continue;
    const ix = Math.floor((lon - west) / cfg.cellW + 1e-9);
    const iy = Math.floor((lat - south) / cfg.cellH + 1e-9);
    return layer.index.get(`${primary}:${ix}:${iy}`) || null;
  }
  return null;
}

function updateDetail(clientX, clientY) {
  const rect = canvas.getBoundingClientRect();
  const m = meshAt(clientX - rect.left, clientY - rect.top);
  const cfg = MODES[activeMode];
  if (!m) {
    detailEl.innerHTML = `<span class="muted">該当メッシュに${cfg.valueLabel}データがありません</span>`;
    return;
  }
  const color = cfg.legendColors[m.bi];
  const tier = `区分 ${m.bi + 1}/12（${bucketRangeLabel(m.bi, cfg.breaks)} ${cfg.unit}）`;
  if (activeMode === 'residents') {
    detailEl.innerHTML = `
      <div class="title">250mメッシュ ${m.code}</div>
      <div>居住人口（総数）：${m.val.toLocaleString('ja-JP')} 人</div>
      <div><span class="swatch" style="background:${color}"></span>${tier}</div>
      <div>秘匿処理：${m.disclosure}</div>
      <div>合算先：${m.target || 'なし'}</div>
      <div>合算対象：${m.aggregated || 'なし'}</div>
    `;
  } else {
    detailEl.innerHTML = `
      <div class="title">500mメッシュ ${m.code}</div>
      <div>従業者数（全産業）：${m.val.toLocaleString('ja-JP')} 人</div>
      <div><span class="swatch" style="background:${color}"></span>${tier}</div>
    `;
  }
}

function setMode(mode) {
  if (mode === activeMode || !MODES[mode]) return;
  activeMode = mode;
  for (const btn of modeButtons) {
    const isActive = btn.dataset.mode === mode;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
  }
  renderSummary();
  draw();
  if (lastMouse) updateDetail(lastMouse[0], lastMouse[1]);
}

for (const btn of modeButtons) {
  btn.addEventListener('click', () => setMode(btn.dataset.mode));
}
addEventListener('keydown', e => {
  if (e.key === '1') setMode('residents');
  if (e.key === '2') setMode('employees');
});

canvas.addEventListener('mousedown', e => {
  dragging = true;
  lastX = e.clientX;
  lastY = e.clientY;
  canvas.classList.add('dragging');
});
addEventListener('mouseup', () => {
  dragging = false;
  canvas.classList.remove('dragging');
});
addEventListener('mousemove', e => {
  lastMouse = [e.clientX, e.clientY];
  if (dragging) {
    centerLon -= (e.clientX - lastX) / (scale * cosLat);
    centerLat += (e.clientY - lastY) / scale;
    lastX = e.clientX;
    lastY = e.clientY;
    draw();
  } else {
    updateDetail(e.clientX, e.clientY);
  }
});
canvas.addEventListener('wheel', e => {
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const x = e.clientX - rect.left, y = e.clientY - rect.top;
  const before = unproject(x, y);
  const factor = Math.exp(-Math.max(-100, Math.min(100, e.deltaY)) * .0025);
  scale = Math.max(80, Math.min(2e7, scale * factor));
  const after = unproject(x, y);
  centerLon += before[0] - after[0];
  centerLat += before[1] - after[1];
  draw();
}, { passive: false });

canvas.addEventListener('touchstart', e => {
  e.preventDefault();
  for (const t of e.changedTouches) touches.set(t.identifier, [t.clientX, t.clientY]);
  if (touches.size === 1) {
    const p = [...touches.values()][0];
    lastX = p[0]; lastY = p[1];
  }
  if (touches.size === 2) {
    const p = [...touches.values()];
    pinchDistance = Math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]);
  }
}, { passive: false });
canvas.addEventListener('touchmove', e => {
  e.preventDefault();
  for (const t of e.changedTouches) touches.set(t.identifier, [t.clientX, t.clientY]);
  const p = [...touches.values()];
  if (p.length === 1) {
    centerLon -= (p[0][0] - lastX) / (scale * cosLat);
    centerLat += (p[0][1] - lastY) / scale;
    lastX = p[0][0]; lastY = p[0][1];
  } else if (p.length === 2) {
    const dist = Math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]);
    const mid = [(p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2];
    const before = unproject(mid[0], mid[1]);
    if (pinchDistance > 0) scale *= dist / pinchDistance;
    pinchDistance = dist;
    const after = unproject(mid[0], mid[1]);
    centerLon += before[0] - after[0];
    centerLat += before[1] - after[1];
  }
  draw();
}, { passive: false });
function endTouch(e) {
  for (const t of e.changedTouches) touches.delete(t.identifier);
  pinchDistance = 0;
}
canvas.addEventListener('touchend', endTouch);
canvas.addEventListener('touchcancel', endTouch);

renderSummary();
addEventListener('resize', () => resize(false));
resize(true);
