  function fastDist(lon1, lat1, lon2, lat2) {
    const rad = Math.PI / 180;
    const latMid = (lat1 + lat2) * 0.5 * rad;
    const dx = (lon2 - lon1) * rad * 6378137.0 * Math.cos(latMid);
    const dy = (lat2 - lat1) * rad * 6378137.0;
    return Math.hypot(dx, dy);
  }

  function getTransferStations(base) {
    const res = [];
    for (const s of activeStations) {
      if (s.station === base.station) continue;
      if (Math.abs(s.lat - base.lat) > 0.008 || Math.abs(s.lon - base.lon) > 0.008) continue;
      const d = fastDist(base.lon, base.lat, s.lon, s.lat);
      if (d <= 600.0) {
        const walkTime = d < 0.1 ? 0 : (d * 1.2) / (80.0 / 60.0);
        const totalTime = walkTime + 180.0;
        res.push({ station: s, distance: d, walkTime, totalTime, edgeRepr: `${base.station}-${s.station}` });
      }
    }
    res.sort((a, b) => a.distance - b.distance);
    return res;
  }

  function computeShortestPathDijkstra(fromId, toId) {
    if (fromId === toId) return { cost_s: 0, steps: [] };
    const activeStationIds = new Set(activeStations.map(s => s.station));
    const dist = new Map();
    const parent = new Map();
    dist.set(fromId, 0);

    const heap = [{ cost: 0, u: fromId }];
    function hPush(item) {
      heap.push(item);
      let i = heap.length - 1;
      while (i > 0) {
        const p = (i - 1) >> 1;
        if (heap[p].cost <= heap[i].cost) break;
        const tmp = heap[p]; heap[p] = heap[i]; heap[i] = tmp;
        i = p;
      }
    }
    function hPop() {
      if (heap.length === 1) return heap.pop();
      const top = heap[0];
      heap[0] = heap.pop();
      let i = 0;
      while (true) {
        let left = 2 * i + 1, right = 2 * i + 2, smallest = i;
        if (left < heap.length && heap[left].cost < heap[smallest].cost) smallest = left;
        if (right < heap.length && heap[right].cost < heap[smallest].cost) smallest = right;
        if (smallest === i) break;
        const tmp = heap[i]; heap[i] = heap[smallest]; heap[smallest] = tmp;
        i = smallest;
      }
      return top;
    }

    while (heap.length > 0) {
      const { cost, u } = hPop();
      if (u === toId) break;
      if (cost > dist.get(u)) continue;

      const adjSource = isLegacyMode() ? legacyRailAdj : railAdj;
      for (const c of (adjSource.get(u) || [])) {
        if (!activeStationIds.has(c.to)) continue;
        const alt = cost + c.time_cost;
        if (!dist.has(c.to) || alt < dist.get(c.to)) {
          dist.set(c.to, alt);
          parent.set(c.to, {
            prev: u, type: "rail", repr: c.id, conn: c,
            opLineName: c.op_line_name || "",
            shinkansen: Boolean(c.shinkansen),
            time: c.time_cost, distance: c.distance,
            fromStation: stationMap.get(u), toStation: stationMap.get(c.to),
            graphEdges: c.graph_edges || []
          });
          hPush({ cost: alt, u: c.to });
        }
      }

      const uStation = stationMap.get(u);
      if (uStation) {
        const transfers = getTransferStations(uStation);
        for (const t of transfers) {
          const v = t.station.station;
          const alt = cost + t.totalTime;
          if (!dist.has(v) || alt < dist.get(v)) {
            dist.set(v, alt);
            parent.set(v, {
              prev: u, type: "transfer", repr: `${u}-${v}`,
              time: t.totalTime, distance: t.distance,
              fromStation: uStation, toStation: t.station,
              graphEdges: []
            });
            hPush({ cost: alt, u: v });
          }
        }
      }
    }

    if (!dist.has(toId)) return null;

    const steps = [];
    let curr = toId;
    while (parent.has(curr)) {
      const step = parent.get(curr);
      steps.push(step);
      curr = step.prev;
    }
    steps.reverse();
    return { cost_s: dist.get(toId), steps };
  }

  function resetLockedMode() {
    lockedStation1 = null;
    lockedStation2 = null;
    lockedTransferList = [];
    lockedShortestPath = null;
    if (lockedCard) lockedCard.style.display = "none";
    detail.style.display = "";
    const topControls = document.querySelector(".top-controls");
    if (topControls) topControls.style.opacity = "1";
    requestDraw();
  }

  function updateLockedUI() {
    if (!lockedStation1) {
      resetLockedMode();
      return;
    }
    detail.style.display = "none";
    const topControls = document.querySelector(".top-controls");
    if (topControls) topControls.style.opacity = "0.3";
    lockedCard.style.display = "block";

    if (lockedStation1 && !lockedStation2) {
      const stopLinesHtml = isLegacyMode()
        ? ""
        : [...formatGroupCentralityLines(lockedStation1), ...formatOpLineListLines(lockedStation1)]
            .map(line => `<div class="muted" style="font-size:12px; margin-top:2px;">${escapeHtml(line)}</div>`)
            .join("");
      lockedCard.style.borderColor = "#10b981";
      lockedCard.innerHTML = `
        <div style="font-weight:700; font-size:15px; color:#10b981; margin-bottom:4px;">乗換可能駅（600m以内）</div>
        <div>基準駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）<span class="muted">[ID: ${lockedStation1.station}]</span></div>
        ${stopLinesHtml}
        <hr style="margin:8px 0; border:none; border-top:1px solid var(--border);">
        <div style="font-weight:600; margin-bottom:4px;">乗換可能駅：${lockedTransferList.length} 件</div>
        <ul style="max-height:220px; overflow-y:auto; padding-left:20px; margin:0 0 8px 0;">
          ${lockedTransferList.map(t => `
            <li style="margin-bottom:3px;">
              <strong>${t.station.station_name}</strong>（${t.station.line_name}）:
              ${Math.round(t.distance)}m ｜ 徒歩 ${Math.round(t.walkTime)}秒 ｜ 乗換所要 <strong>${Math.round(t.totalTime)}秒</strong>
              <small class="muted">[リンク: ${t.edgeRepr}]</small>
            </li>
          `).join("")}
        </ul>
        <div class="muted" style="font-size:12px; border-top:1px dashed var(--border); padding-top:6px;">
          💡 <strong>操作案内</strong>：別の駅をダブルクリックすると最短時間経路を計算します。余白をダブルクリックで解除。
        </div>
      `;
    } else if (lockedStation1 && lockedStation2) {
      lockedCard.style.borderColor = "#0284c7";
      if (!lockedShortestPath) {
        lockedCard.innerHTML = `
          <div style="font-weight:700; font-size:15px; color:#ef4444; margin-bottom:4px;">【最短経路】到達不能</div>
          <div>出発駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）</div>
          <div>到着駅：<strong>${lockedStation2.station_name}</strong>（${lockedStation2.line_name}）</div>
          <hr style="margin:8px 0; border:none; border-top:1px solid var(--border);">
          <div>指定された駅間に接続可能な経路（路線または600m以内の乗換）が見つかりません。</div>
          <div class="muted" style="font-size:12px; margin-top:8px;">💡 余白をダブルクリックすると解除します。</div>
        `;
      } else {
        const mins = Math.floor(lockedShortestPath.cost_s / 60);
        const secs = Math.round(lockedShortestPath.cost_s % 60);
        lockedCard.innerHTML = `
          <div style="font-weight:700; font-size:15px; color:#0284c7; margin-bottom:4px;">【最短経路】経路詳細</div>
          <div>出発駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）<span class="muted">[#${lockedStation1.station}]</span></div>
          <div>到着駅：<strong>${lockedStation2.station_name}</strong>（${lockedStation2.line_name}）<span class="muted">[#${lockedStation2.station}]</span></div>
          <div style="font-size:14px; margin: 4px 0;">所要時間：<strong style="color:#0284c7; font-size:16px;">${mins} 分 ${secs} 秒</strong> <small class="muted">(${lockedShortestPath.cost_s.toFixed(1)} 秒)</small></div>
          <div class="muted" style="font-size:12px; margin-bottom:6px;">経由区間：${lockedShortestPath.steps.length} 区間</div>
          <hr style="margin:6px 0; border:none; border-top:1px solid var(--border);">
          <div style="max-height:220px; overflow-y:auto; font-size:12.5px; padding-right:4px;">
            ${lockedShortestPath.steps.map((s, idx) => `
              <div style="margin-bottom:6px; padding:4px 6px; background:rgba(0,0,0,0.03); border-radius:4px; border-left:3px solid ${s.type === "rail" ? "#0284c7" : "#10b981"};">
                <div><strong>#${idx + 1}</strong> ${s.type === "rail" ? (isLegacyMode() ? `<span style="color:#0284c7; font-weight:600;">[路線接続] 接続ID #${s.repr}${s.shinkansen ? "（新幹線）" : ""}</span>` : `<span style="color:#0284c7; font-weight:600;">[運営接続 #${s.repr}] ${escapeHtml(s.opLineName || "")}</span>`) : `<span style="color:#10b981; font-weight:600;">[乗換リンク] ${s.repr}</span>`}</div>
                <div style="font-size:12px;">${s.fromStation.station_name} → ${s.toStation.station_name} ｜ ${s.type === "rail" ? `距離: ${Math.round(s.distance)}m ｜ 走行・停車: ${Math.round(s.time)}秒` : `徒歩: ${Math.round(s.distance)}m ｜ 乗換所要: ${Math.round(s.time)}秒`}</div>
              </div>
            `).join("")}
          </div>
          <div class="muted" style="font-size:12px; border-top:1px dashed var(--border); padding-top:6px; margin-top:6px;">
            💡 <strong>操作案内</strong>：青線は鉄道路線、緑破線は乗換区間を示します。余白をダブルクリックで解除。
          </div>
        `;
      }
    }
  }

  function drawLockedOverlay() {
    if (!lockedStation1) return;

    const [x1, y1] = screen(lockedStation1.world);
    ctx.beginPath();
    ctx.arc(x1, y1, 7, 0, tau);
    ctx.fillStyle = "#10b981";
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();

    if (lockedStation1 && !lockedStation2) {
      for (const t of lockedTransferList) {
        const [x2, y2] = screen(t.station.world);
        ctx.save();
        ctx.setLineDash([5, 5]);
        ctx.strokeStyle = "#10b981";
        ctx.lineWidth = 2.5;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        ctx.restore();

        ctx.beginPath();
        ctx.arc(x2, y2, 4.5, 0, tau);
        ctx.fillStyle = "#10b981";
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
      }
    } else if (lockedStation1 && lockedStation2) {
      const [x2, y2] = screen(lockedStation2.world);
      ctx.beginPath();
      ctx.arc(x2, y2, 7, 0, tau);
      ctx.fillStyle = "#10b981";
      ctx.fill();
      ctx.lineWidth = 2.5;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();

      if (lockedShortestPath && lockedShortestPath.steps) {
        for (const step of lockedShortestPath.steps) {
          if (step.type === "rail") {
            for (const geId of (step.graphEdges || [])) {
              const edge = edgeById.get(geId);
              if (edge) {
                ctx.save();
                ctx.strokeStyle = "#0284c7";
                ctx.lineWidth = 4.5;
                ctx.lineCap = "round";
                ctx.beginPath();
                edge.world.forEach((pt, idx) => {
                  const [px, py] = screen(pt);
                  if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
                });
                ctx.stroke();
                ctx.restore();
              }
            }
          } else if (step.type === "transfer") {
            const p1 = screen(step.fromStation.world);
            const p2 = screen(step.toStation.world);
            ctx.save();
            ctx.setLineDash([5, 5]);
            ctx.strokeStyle = "#10b981";
            ctx.lineWidth = 3.0;
            ctx.beginPath();
            ctx.moveTo(p1[0], p1[1]);
            ctx.lineTo(p2[0], p2[1]);
            ctx.stroke();
            ctx.restore();

            ctx.beginPath();
            ctx.arc(p1[0], p1[1], 5, 0, tau);
            ctx.arc(p2[0], p2[1], 5, 0, tau);
            ctx.fillStyle = "#10b981";
            ctx.fill();
          }
        }
      }
    }
  }
