  const STATION_TYPE_BY_ID = new Map(STATION_TYPES.map(item => [item.id, item]));

  const VORONOI_METRICS = {
    typology: {
      mode: "typology",
      modeLabel: "駅類型",
      hasDropdown: false,
      categorical: true,
      tag: "",
      label: "駅グループ類型（PCA＋K-means 5分類）",
      shortLabel: "駅類型",
      unit: "",
      cellField: "station_type",
      stationField: "station_type",
      distinctZero: false,
      zeroLabel: "対象外",
      nullLabel: "分類対象外・乗降欠測",
      fillNull: true,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    passengers: {
      mode: "passengers",
      modeLabel: "乗降客数",
      hasDropdown: false,
      tag: "",
      label: "2024年1日あたり乗降客数（S12-25）",
      shortLabel: "乗降客数",
      unit: "人/日",
      cellField: "passengers",
      stationField: "passengers",
      distinctZero: false,
      zeroLabel: "0人",
      nullLabel: "欠測",
      fillNull: true,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    residents: {
      mode: "population",
      modeLabel: "周辺人口",
      hasDropdown: true,
      tag: "居住",
      label: "周辺居住人口（夜間常住・距離減衰）",
      shortLabel: "居住人口",
      unit: "人",
      cellField: "residents",
      stationField: "residents",
      distinctZero: false,
      zeroLabel: "0人",
      nullLabel: "データなし",
      fillNull: true,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    employees: {
      mode: "population",
      modeLabel: "周辺人口",
      hasDropdown: true,
      tag: "就業",
      label: "周辺従業者数（昼間就業・距離減衰）",
      shortLabel: "従業者数",
      unit: "人",
      cellField: "employees",
      stationField: "employees",
      distinctZero: false,
      zeroLabel: "0人",
      nullLabel: "データなし",
      fillNull: true,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    betweenness: {
      mode: "centrality",
      modeLabel: "構造中心性",
      hasDropdown: true,
      tag: "媒介",
      label: "駅グループ媒介中心性（中継・結節拠点）",
      shortLabel: "媒介中心性",
      unit: "",
      cellField: "betweenness",
      stationField: "group_regional_betweenness",
      distinctZero: true,
      zeroLabel: "0（通過経路なし）",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    harmonic: {
      mode: "centrality",
      modeLabel: "構造中心性",
      hasDropdown: true,
      tag: "調和",
      label: "駅グループ調和中心性（時間到達効率）",
      shortLabel: "調和中心性",
      unit: "s⁻¹",
      cellField: "harmonic",
      stationField: "group_regional_harmonic",
      distinctZero: false,
      zeroLabel: "0",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    efficiency_loss: {
      mode: "detour",
      modeLabel: "迂回コスト",
      hasDropdown: true,
      tag: "ΔE",
      label: "迂回効率損失 ΔE（総合脆弱度）",
      shortLabel: "効率損失 ΔE",
      unit: "",
      cellField: "efficiency_loss",
      stationField: "group_regional_efficiency_loss",
      distinctZero: true,
      zeroLabel: "0（迂回影響なし）",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    detour_ratio: {
      mode: "detour",
      modeLabel: "迂回コスト",
      hasDropdown: true,
      tag: "倍率",
      label: "平均迂回倍率（所要時間の相対増加率）",
      shortLabel: "平均迂回倍率",
      unit: "",
      cellField: "detour_ratio",
      stationField: "group_regional_detour_ratio",
      distinctZero: true,
      zeroLabel: "0（迂回ODなし）",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    cutoff_loss: {
      mode: "detour",
      modeLabel: "迂回コスト",
      hasDropdown: true,
      tag: "超過",
      label: "超過損失比率（120分超過ODの割合）",
      shortLabel: "超過損失比率",
      unit: "",
      cellField: "cutoff_loss",
      stationField: "group_regional_cutoff_loss_ratio",
      distinctZero: true,
      zeroLabel: "0（超過ODなし）",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
    disconnect: {
      mode: "detour",
      modeLabel: "迂回コスト",
      hasDropdown: true,
      tag: "分断",
      label: "分断OD比率（到達不能ODの割合）",
      shortLabel: "分断OD比率",
      unit: "",
      cellField: "disconnect",
      stationField: "group_regional_disconnect_ratio",
      distinctZero: true,
      zeroLabel: "0（分断なし）",
      nullLabel: "圏外（対象外）",
      fillNull: false,
      rgb: PALETTE_12.rgb,
      hex: PALETTE_12.hex,
    },
  };

  function activeVoronoiMetricKey() {
    if (typologyMode) return "typology";
    if (passengersMode) return "passengers";
    if (centralityMode) return centralityMetric;
    if (detourMode) return detourMetric;
    return populationMetric;
  }

  function currentVoronoiScaleScope() {
    return (currentRegion === "tokyo" || currentRegion === "kinki") ? currentRegion : "all";
  }

  function currentVoronoiScaleScopeLabel() {
    const scope = currentVoronoiScaleScope();
    if (scope === "tokyo") return "首都圏";
    if (scope === "kinki") return "近畿圏";
    return "全国";
  }

  function getVoronoiScale(metric = activeVoronoiMetricKey()) {
    const scope = currentVoronoiScaleScope();
    const byRegion = voronoiData.scales_by_region || {};
    const sc = (byRegion[scope] && byRegion[scope][metric]) || (voronoiData.scales || {})[metric];
    if (sc && sc.max > sc.min) return sc;
    return { kind: "log", min: 1, max: 100000, breaks: [1], ticks: ["1", "18", "316", "5,623", "100,000+"] };
  }

  function sampleVoronoiColor(value, metric, alpha) {
    const cfg = VORONOI_METRICS[metric];
    if (cfg.categorical) {
      if (value === null || value === undefined) {
        return `rgba(148, 163, 184, ${(alpha * 0.42).toFixed(3)})`;
      }
      const spec = STATION_TYPE_BY_ID.get(Number(value));
      if (!spec) {
        return `rgba(148, 163, 184, ${(alpha * 0.42).toFixed(3)})`;
      }
      const [r, g, b] = spec.rgb;
      return `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`;
    }
    if (value === null || value === undefined) {
      return cfg.fillNull ? `rgba(148, 163, 184, ${(alpha * 0.42).toFixed(3)})` : null;
    }
    if (value <= 0) {
      if (cfg.distinctZero) {
        return `rgba(42, 49, 66, ${(alpha * 0.88).toFixed(3)})`;
      }
      return `rgba(148, 163, 184, ${(alpha * 0.42).toFixed(3)})`;
    }
    const sc = getVoronoiScale(metric);
    const stops = cfg.rgb;
    let t = 0;
    if (sc.kind === "linear") {
      t = (value - sc.min) / Math.max(1e-12, sc.max - sc.min);
    } else {
      const logMin = Math.log(Math.max(1e-12, sc.min));
      const logMax = Math.log(Math.max(sc.min * 1.0001, sc.max));
      t = (Math.log(value) - logMin) / Math.max(1e-12, logMax - logMin);
    }
    t = Math.max(0, Math.min(1, t));
    const scaled = t * (stops.length - 1);
    const idx = Math.min(stops.length - 2, Math.floor(scaled));
    const frac = scaled - idx;
    const c0 = stops[idx];
    const c1 = stops[idx + 1];
    const r = Math.round(c0[0] + (c1[0] - c0[0]) * frac);
    const g = Math.round(c0[1] + (c1[1] - c0[1]) * frac);
    const b = Math.round(c0[2] + (c1[2] - c0[2]) * frac);
    return `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`;
  }

  function getVoronoiTierIndex(value, metric = activeVoronoiMetricKey()) {
    if (value === null || value === undefined || value <= 0) return -1;
    const breaks = getVoronoiScale(metric).breaks || [];
    for (let i = breaks.length - 1; i >= 0; i -= 1) {
      if (value >= breaks[i]) return i;
    }
    return 0;
  }

  function renderVoronoiLegend() {
    if (!isVoronoiMode()) {
      legendDefault.style.display = "";
      legendVoronoi.classList.remove("visible");
      hudHint.textContent = "ドラッグで移動、ホイールまたはトラックパッドの2本指操作で拡大・縮小。駅にカーソルを合わせると同じグループを強調表示します。";
      return;
    }
    const metric = activeVoronoiMetricKey();
    const cfg = VORONOI_METRICS[metric];
    const radiusM = voronoiData.radius_m || 2000;
    const radiusKm = (radiusM / 1000).toFixed(radiusM % 1000 === 0 ? 0 : 1);
    const scopeLabel = currentVoronoiScaleScopeLabel();

    if (cfg.categorical) {
      const rowsHtml = STATION_TYPES.map(spec => `
        <div class="voronoi-cat-row">
          <i class="voronoi-cat-swatch" style="background:${spec.hex}"></i>
          <span class="voronoi-cat-name">${escapeHtml(spec.code)} ${escapeHtml(spec.name)}</span>
          <span class="voronoi-cat-desc">${escapeHtml(spec.short)}</span>
        </div>
      `).join("");
      legendDefault.style.display = "none";
      legendVoronoi.classList.add("visible");
      legendVoronoi.innerHTML = `
        <div class="voronoi-legend-title">${escapeHtml(cfg.label)}</div>
        <div class="voronoi-legend-sub">半径 ${radiusKm} km 截断ボロノイ・${scopeLabel} 四支柱等重み PCA3軸分類</div>
        <div class="voronoi-cat-legend">${rowsHtml}</div>
        <div class="voronoi-legend-foot"><span><i class="voronoi-nodata-swatch"></i>分類対象外・乗降欠測</span></div>
      `;
      hudHint.textContent = "ドラッグで移動、ホイール・ピンチで拡大縮小。駅グループまたはボロノイ領域にカーソルを合わせると類型と四支柱指標の詳細を表示します。";
      return;
    }

    const sc = getVoronoiScale(metric);
    const cellsHtml = cfg.hex.map(c => `<span class="voronoi-legend-cell" style="background:${c}"></span>`).join("");
    const ticksHtml = (sc.ticks || []).map(t => `<span>${escapeHtml(t)}</span>`).join("");
    const scaleKindLabel = sc.kind === "linear" ? "線形スケール" : "対数スケール";
    const unitPart = cfg.unit ? `・${cfg.unit}` : "";

    const footItems = [];
    if (cfg.mode === "passengers") {
      footItems.push('<span><i class="voronoi-nodata-swatch"></i>欠測／0人</span>');
    } else if (cfg.mode === "population") {
      footItems.push('<span><i class="voronoi-nodata-swatch"></i>0人／欠測</span>');
    } else if (cfg.distinctZero) {
      footItems.push(`<span><i class="voronoi-zero-swatch"></i>${escapeHtml(cfg.zeroLabel)}</span>`);
    }
    const footHtml = footItems.length
      ? `<div class="voronoi-legend-foot">${footItems.join("")}</div>`
      : "";

    legendDefault.style.display = "none";
    legendVoronoi.classList.add("visible");
    legendVoronoi.innerHTML = `
      <div class="voronoi-legend-title">${escapeHtml(cfg.label)}</div>
      <div class="voronoi-legend-sub">半径 ${radiusKm} km 截断ボロノイ・${scopeLabel}${scaleKindLabel}（p1〜p99.9${unitPart}）</div>
      <div class="voronoi-legend-bar">${cellsHtml}</div>
      <div class="voronoi-legend-ticks">${ticksHtml}</div>
      ${footHtml}
    `;
    const switchHint = cfg.hasDropdown ? `「${cfg.modeLabel}」にカーソルを合わせて指標切替。` : "";
    hudHint.textContent = `ドラッグで移動、ホイール・ピンチで拡大縮小。駅グループまたはボロノイ領域にカーソルを合わせると詳細を表示します。${switchHint}`;
  }


  function drawVoronoiLayer(css) {
    const metric = activeVoronoiMetricKey();
    const cfg = VORONOI_METRICS[metric];
    const zoom = view.scale / fitScale;
    const fillAlpha = 0.7;
    const darkScheme = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const borderColor = darkScheme ? "rgba(255, 255, 255, 0.22)" : "rgba(23, 33, 43, 0.16)";
    const drawBorders = zoom >= 0.75;
    const activeGroup = activeStationGroup();
    const highlightedCell = activeGroup !== null ? voronoiCellByGroup.get(activeGroup) : null;

    ctx.lineJoin = "round";
    for (const cell of activeVoronoiCells) {
      if (!visibleBox(cell.box, 4)) continue;
      const poly = cell.poly;
      if (!poly || poly.length < 6) continue;
      const fillColor = sampleVoronoiColor(cell[cfg.cellField], metric, fillAlpha);
      if (!fillColor) continue;

      ctx.beginPath();
      for (let i = 0; i < poly.length; i += 2) {
        const sx = poly[i] * view.scale + view.tx;
        const sy = poly[i + 1] * view.scale + view.ty;
        if (i === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      }
      ctx.closePath();
      ctx.fillStyle = fillColor;
      ctx.fill();
      if (drawBorders) {
        ctx.strokeStyle = borderColor;
        ctx.lineWidth = 0.75;
        ctx.stroke();
      }
    }

    if (highlightedCell && highlightedCell.poly && highlightedCell.poly.length >= 6) {
      const poly = highlightedCell.poly;
      ctx.save();
      ctx.beginPath();
      for (let i = 0; i < poly.length; i += 2) {
        const sx = poly[i] * view.scale + view.tx;
        const sy = poly[i + 1] * view.scale + view.ty;
        if (i === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      }
      ctx.closePath();
      ctx.strokeStyle = css.getPropertyValue("--selected");
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.restore();
    }
  }

  function pointInFlatPoly(x, y, poly) {
    let inside = false;
    const n = poly.length;
    for (let i = 0, j = n - 2; i < n; j = i, i += 2) {
      const xi = poly[i], yi = poly[i + 1];
      const xj = poly[j], yj = poly[j + 1];
      const intersect = ((yi > y) !== (yj > y))
        && (x < ((xj - xi) * (y - yi)) / ((yj - yi) || 1e-24) + xi);
      if (intersect) inside = !inside;
    }
    return inside;
  }
