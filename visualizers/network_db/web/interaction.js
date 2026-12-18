  function zoomAt(x, y, factor) {
    const oldScale = view.scale;
    const nextScale = Math.max(fitScale * 0.75, Math.min(fitScale * 1800, oldScale * factor));
    const worldX = (x - view.tx) / oldScale;
    const worldY = (y - view.ty) / oldScale;
    view.scale = nextScale;
    view.tx = x - worldX * nextScale;
    view.ty = y - worldY * nextScale;
    requestDraw();
  }

  function coordsOverlap(a, b) {
    return Math.abs(a.lon - b.lon) <= coordOverlapTolerance &&
      Math.abs(a.lat - b.lat) <= coordOverlapTolerance;
  }

  function edgeOverlapsAtWorldSegment(edge, hitWorld, refVec) {
    const [wx, wy] = hitWorld;
    const [minX, minY, maxX, maxY] = edge.box;
    if (
      wx < minX - worldOverlapTolerance ||
      wx > maxX + worldOverlapTolerance ||
      wy < minY - worldOverlapTolerance ||
      wy > maxY + worldOverlapTolerance
    ) {
      return false;
    }
    const pts = edge.world;
    for (let i = 1; i < pts.length; i += 1) {
      const seg = pointSegmentHit(wx, wy, pts[i - 1], pts[i], i);
      if (seg.distance <= worldOverlapTolerance && directionsAreParallel(seg, refVec, worldOverlapParallelThreshold)) {
        return true;
      }
    }
    return false;
  }

  function routeMatch(feature) {
    const edges = [];
    const stations = [];
    if (feature && feature.type === "edge") {
      edges.push(...(feature.items || [feature.item]));
    } else if (feature && feature.type === "station") {
      stations.push(...(feature.items || [feature.item]));
      for (const station of stations) {
        for (const edgeId of station.graph_edges || []) {
          const edge = edgeById.get(edgeId);
          if (edge && activeEdgeSet.has(edge.id)) edges.push(edge);
        }
      }
    }
    const uniqueEdges = [...new Map(edges.map(edge => [edge.id, edge])).values()];
    const opLineIds = [];
    const seenOpLineIds = new Set();
    const pushOpLine = (opLineId) => {
      if (seenOpLineIds.has(opLineId)) return;
      const opLine = opLineById.get(opLineId);
      if (!opLine) return;
      seenOpLineIds.add(opLineId);
      opLineIds.push(opLineId);
    };

    if (feature && feature.type === "station") {
      for (const station of stations) {
        for (const opLineId of station.op_lines || []) {
          pushOpLine(opLineId);
        }
      }
      if (opLineIds.length === 0) {
        for (const edge of uniqueEdges) {
          for (const opLineId of edge.op_lines || []) {
            pushOpLine(opLineId);
          }
        }
      }
    } else {
      for (const edge of uniqueEdges) {
        for (const opLineId of edge.op_lines || []) {
          pushOpLine(opLineId);
        }
      }
    }

    const lineIds = [];
    const seenLineIds = new Set();
    for (const edge of uniqueEdges) {
      if (!seenLineIds.has(edge.line)) {
        seenLineIds.add(edge.line);
        lineIds.push(edge.line);
      }
    }
    for (const station of stations) {
      if (!seenLineIds.has(station.line)) {
        seenLineIds.add(station.line);
        lineIds.push(station.line);
      }
    }
    return { edges: uniqueEdges, stations, opLineIds, lineIds };
  }

  function nearestFeature(x, y) {
    if (isVoronoiMode()) {
      const wx = (x - view.tx) / view.scale;
      const wy = (y - view.ty) / view.scale;
      for (const cell of activeVoronoiCells) {
        const box = cell.box;
        if (wx < box[0] || wx > box[2] || wy < box[1] || wy > box[3]) continue;
        if (pointInFlatPoly(wx, wy, cell.poly)) {
          const members = stationsByGroup.get(cell.group);
          if (members && members.length) {
            return { type: "station", id: members[0].station, item: members[0] };
          }
        }
      }
      let bestGroup = null;
      let bestDistance = nodeHitRadius();
      for (const station of activeStations) {
        const point = screen(station.world);
        const distance = Math.hypot(point[0] - x, point[1] - y);
        if (distance < bestDistance) {
          bestDistance = distance;
          const members = stationsByGroup.get(station.group);
          const primary = (members && members.length) ? members[0] : station;
          bestGroup = { type: "station", id: primary.station, item: primary };
        }
      }
      return bestGroup;
    }

    let best = null;
    const hitRadius = nodeHitRadius();
    let bestDistance = hitRadius;
    for (const station of activeStations) {
      const point = screen(station.world);
      const distance = Math.hypot(point[0] - x, point[1] - y);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = { type: "station", id: station.station, item: station };
      }
    }
    for (const junction of activeJunctions) {
      const point = screen(junction.world);
      const distance = Math.hypot(point[0] - x, point[1] - y);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = { type: "junction", id: junction.node, item: junction };
      }
    }
    if (best) {
      if (!routeMode) return best;
      if (best.type === "station") {
        const overlapping = [
          best.item,
          ...activeStations.filter(
            station => station.station !== best.item.station && coordsOverlap(station, best.item)
          ),
        ];
        return overlapping.length === 1
          ? best
          : {
              type: "station",
              id: overlapping[0].station,
              ids: overlapping.map(station => station.station),
              item: overlapping[0],
              items: overlapping,
            };
      }
      const overlapping = [
        best.item,
        ...activeJunctions.filter(
          junction => junction.node !== best.item.node && coordsOverlap(junction, best.item)
        ),
      ];
      return overlapping.length === 1
        ? best
        : {
            type: "junction",
            id: overlapping[0].node,
            ids: overlapping.map(junction => junction.node),
            item: overlapping[0],
            items: overlapping,
          };
    }

    const edgeCandidates = [];
    for (const edge of activeEdges) {
      if (!visibleBox(edge.box, edgeHitRadius)) continue;
      const hit = nearestPointOnEdge(edge, x, y);
      if (hit && hit.distance < edgeHitRadius) edgeCandidates.push({ edge, hit });
    }
    if (edgeCandidates.length === 0) return null;

    edgeCandidates.sort((a, b) => a.hit.distance - b.hit.distance || a.edge.id - b.edge.id);
    const nearest = edgeCandidates[0];
    if (routeMode) {
      const wA = nearest.edge.world[nearest.hit.segIndex - 1];
      const wB = nearest.edge.world[nearest.hit.segIndex];
      const hitWorld = [
        wA[0] + nearest.hit.ratio * (wB[0] - wA[0]),
        wA[1] + nearest.hit.ratio * (wB[1] - wA[1]),
      ];
      const refVec = { dx: wB[0] - wA[0], dy: wB[1] - wA[1] };
      const overlapping = [
        nearest.edge,
        ...activeEdges.filter(
          edge => edge.id !== nearest.edge.id && edgeOverlapsAtWorldSegment(edge, hitWorld, refVec)
        ),
      ];
      if (overlapping.length === 1) {
        return {
          type: "edge",
          id: nearest.edge.id,
          item: nearest.edge,
        };
      }
      return {
        type: "edge",
        id: overlapping[0].id,
        ids: overlapping.map(edge => edge.id),
        item: overlapping[0],
        items: overlapping,
      };
    }
    const coincident = edgeCandidates.filter(candidate =>
      candidate.hit.distance <= nearest.hit.distance + coincidentEdgeTolerance &&
      directionsAreParallel(candidate.hit, nearest.hit)
    );
    const edges = coincident.map(candidate => candidate.edge);
    return {
      type: "edge",
      id: edges[0].id,
      ids: edges.map(edge => edge.id),
      item: edges[0],
      items: edges,
    };
  }

  function nearestPointOnEdge(edge, x, y) {
    const points = edge.world.map(screen);
    let nearest = null;
    for (let i = 1; i < points.length; i += 1) {
      const hit = pointSegmentHit(x, y, points[i - 1], points[i], i);
      if (!nearest || hit.distance < nearest.distance) nearest = hit;
    }
    return nearest;
  }

  function pointSegmentHit(x, y, a, b, segIndex = 1) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const lengthSquared = dx * dx + dy * dy;
    const ratio = lengthSquared === 0 ? 0 : Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / lengthSquared));
    return {
      distance: Math.hypot(x - (a[0] + ratio * dx), y - (a[1] + ratio * dy)),
      dx,
      dy,
      ratio,
      segIndex,
    };
  }

  function directionsAreParallel(a, b, threshold = parallelDirectionThreshold) {
    const aLength = Math.hypot(a.dx, a.dy);
    const bLength = Math.hypot(b.dx, b.dy);
    if (aLength === 0 || bLength === 0) return false;
    const cosine = Math.abs((a.dx * b.dx + a.dy * b.dy) / (aLength * bLength));
    return cosine >= threshold;
  }

  function graphEdgeNumbers(edges) {
    return edges.length ? edges.map(edge => `#${edge.id}`).join("、") : "なし";
  }

  function formatGroupCentralityLines(station) {
    const targetRegion = (currentRegion === "tokyo" || currentRegion === "kinki")
      ? currentRegion
      : station.region;
    if (targetRegion !== "tokyo" && targetRegion !== "kinki") {
      return [];
    }
    if (station.region !== targetRegion) {
      return [];
    }
    const label = regionLabel(targetRegion);
    const lines = [];
    if (
      station.group_regional_betweenness !== null
      && station.group_regional_betweenness !== undefined
    ) {
      lines.push(
        `駅グループ媒介中心性（${label}）：${Number(station.group_regional_betweenness).toExponential(4)}`,
        `駅グループ調和中心性（${label}）：${Number(station.group_regional_harmonic).toExponential(4)}`,
      );
    }
    if (
      station.group_regional_efficiency_loss !== null
      && station.group_regional_efficiency_loss !== undefined
    ) {
      lines.push(
        `迂回効率損失 ΔE（${label}）：${Number(station.group_regional_efficiency_loss).toFixed(6)}`,
      );
      if (
        station.group_regional_detour_ratio !== null
        && station.group_regional_detour_ratio !== undefined
      ) {
        lines.push(
          `平均迂回倍率（${label}）：+${(Number(station.group_regional_detour_ratio) * 100).toFixed(2)}%`,
        );
      }
      if (
        station.group_regional_cutoff_loss_ratio !== null
        && station.group_regional_cutoff_loss_ratio !== undefined
      ) {
        lines.push(
          `超過損失比率（${label}）：${(Number(station.group_regional_cutoff_loss_ratio) * 100).toFixed(3)}%`,
        );
      }
      lines.push(
        `分断OD比率（${label}）：${(Number(station.group_regional_disconnect_ratio || 0) * 100).toFixed(2)}%`,
      );
    }
    return lines;
  }

  function formatGroupMidpointLine(station) {
    if (
      station.group_midpoint_lat !== null && station.group_midpoint_lat !== undefined
      && station.group_midpoint_lon !== null && station.group_midpoint_lon !== undefined
    ) {
      return `駅グループ中点（点滅表示）：北緯 ${station.group_midpoint_lat.toFixed(6)}°・東経 ${station.group_midpoint_lon.toFixed(6)}°`;
    }
    return null;
  }

  function formatOpLineListLines(station) {
    const stops = station.op_stops || [];
    if (!stops.length) {
      const members = stationsByGroup.get(station.group) || [station];
      const otherStopCount = members.reduce(
        (acc, member) => acc + (member.station === station.station ? 0 : (member.op_stops || []).length),
        0
      );
      if (otherStopCount > 0) {
        return [`運営路線：該当アンカーに直接対応なし（同グループ他駅に ${otherStopCount} 件）`];
      }
      return ["運営路線：なし（運営停車駅なし）"];
    }
    const opNames = stops.map(stop => {
      const op = opLineById.get(stop.op_line_id);
      return op ? op.name : `運営路線#${stop.op_line_id}`;
    });
    return [`運営路線：${[...new Set(opNames)].join("、")}`];
  }

  function updateRouteDetail(feature) {
    if (!feature || !["edge", "station"].includes(feature.type)) return false;
    const match = routeMatch(feature);
    const heading = feature.type === "edge"
      ? `命中 graph_edge：${graphEdgeNumbers(match.edges)}`
      : `駅：${[...new Set(match.stations.map(station => station.station_name))].map(escapeHtml).join("、")}`;

    if (isLegacyMode()) {
      const edgeSummary = feature.type === "station"
        ? `<div class="route-detail-summary">関連 graph_edge：${graphEdgeNumbers(match.edges)}</div>`
        : "";
      const entries = match.lineIds.map((lineId, index) => {
        const line = lineById.get(lineId);
        const hitEdges = match.edges.filter(edge => edge.line === lineId);
        const allEdges = (edgesByLine.get(lineId) || []).filter(edge => activeEdgeSet.has(edge.id));
        const name = line ? line.name : "不明な路線";
        const operator = line ? line.operator : "不明";
        const railwayType = line ? line.railway_type_code : "不明";
        const providerType = line ? line.provider_type_code : "不明";
        return `<section class="route-entry route-color-${index % 6 + 1}">
          <div class="route-entry-title"><i class="route-swatch"></i>rail_line #${lineId}</div>
          <dl>
            <dt>路線名</dt><dd>${escapeHtml(name)}</dd>
            <dt>事業者</dt><dd>${escapeHtml(operator)}</dd>
            <dt>鉄道区分コード</dt><dd>${escapeHtml(railwayType)}</dd>
            <dt>事業者区分コード</dt><dd>${escapeHtml(providerType)}</dd>
            <dt>命中 graph_edge</dt><dd>${graphEdgeNumbers(hitEdges)}</dd>
            <dt>路線全体</dt><dd>${allEdges.length.toLocaleString("ja-JP")} graph_edge</dd>
          </dl>
        </section>`;
      }).join("");
      detail.classList.add("route-detail");
      detail.innerHTML = `<div class="route-detail-heading">${heading}</div>${edgeSummary}
        <div class="route-detail-summary">命中 rail_line：${match.lineIds.length}件</div>${entries}`;
      return true;
    }

    let physicalSummary = "";
    if (feature.type === "station") {
      const groupEntries = [...new Map(match.stations.map(st => [st.group, st])).values()];
      const groupText = groupEntries.map(st => {
        const passengers = st.passengers === null
          ? "欠測"
          : `${st.passengers.toLocaleString("ja-JP")} 人/日`;
        return `#${st.group}（コード: ${escapeHtml(st.group_code)}｜2024乗降客数: ${escapeHtml(passengers)}）`;
      }).join("、");
      const stationText = match.stations.map(st =>
        `#${st.station}（出典ID: ${escapeHtml(st.source_id)}｜駅コード: ${escapeHtml(st.station_code)}）`
      ).join("、");
      const n02Lines = match.lineIds.map(lid => {
        const l = lineById.get(lid);
        return l ? `#${lid} ${l.name}（${l.operator}）` : `#${lid}`;
      }).join("、");
      const summaryLines = [
        `<div class="route-detail-summary">駅グループ：${groupText}</div>`,
        `<div class="route-detail-summary">N02 駅：${stationText}</div>`,
        `<div class="route-detail-summary">N02 rail_line：${escapeHtml(n02Lines)}</div>`,
        `<div class="route-detail-summary">関連 graph_edge：${graphEdgeNumbers(match.edges)}</div>`,
      ];
      physicalSummary = summaryLines.join("");
    } else {
      const n02Lines = match.lineIds.map(lid => {
        const l = lineById.get(lid);
        return l ? `#${lid} ${l.name}（${l.operator}・鉄道区分:${l.railway_type_code}/事業者区分:${l.provider_type_code}）` : `#${lid}`;
      }).join("、");
      const distStr = match.edges.map(e => `#${e.id}: ${formatDistance(e.distance)}`).join("、");
      physicalSummary = [
        `<div class="route-detail-summary">距離：${escapeHtml(distStr)}</div>`,
        `<div class="route-detail-summary">N02 rail_line：${escapeHtml(n02Lines)}</div>`
      ].join("");
    }

    const entries = match.opLineIds.map((opLineId, index) => {
      const opLine = opLineById.get(opLineId);
      const hitEdges = match.edges.filter(edge => (edge.op_lines || []).includes(opLineId));
      const allEdges = edgesByOpLine.get(opLineId) || [];
      const name = opLine ? opLine.name : "不明な運営路線";
      const operator = opLine ? opLine.operator : "不明";
      const code = opLine ? opLine.code : "-";
      const regionStr = opLine && opLine.regions && opLine.regions.length
        ? opLine.regions.map(regionLabel).join("・")
        : "圏外";
      const kindStr = opLine ? `${opLine.service_kind}${opLine.is_loop ? "（環状）" : ""}` : "不明";
      const stopStat = opLine ? `${opLine.station_count} 駅 / ${formatDistance(opLine.total_distance_m)}` : "-";
      const hitStops = feature.type === "station"
        ? match.stations.flatMap(st => (st.op_stops || []).filter(stop => stop.op_line_id === opLineId))
        : [];
      const stopRow = feature.type === "station"
        ? `<dt>対応停車駅</dt><dd>${
            hitStops.length
              ? hitStops.map(stop => `#${stop.stop_id} ${escapeHtml(stop.stop_name)}`).join("、")
              : "直接対応する運営停車駅なし"
          }</dd>`
        : "";
      return `<section class="route-entry route-color-${index % 6 + 1}">
        <div class="route-entry-title"><i class="route-swatch"></i>operational_line #${opLineId}（ekidata #${escapeHtml(code)}）</div>
        <dl>
          <dt>運営路線名</dt><dd>${escapeHtml(name)}</dd>
          <dt>事業者</dt><dd>${escapeHtml(operator)}</dd>
          <dt>経過地域・種別</dt><dd>${escapeHtml(regionStr)}・${escapeHtml(kindStr)}</dd>
          <dt>停車駅・総距離</dt><dd>${escapeHtml(stopStat)}</dd>
          ${stopRow}
          <dt>命中 graph_edge</dt><dd>${graphEdgeNumbers(hitEdges)}</dd>
          <dt>路線全体</dt><dd>${allEdges.length.toLocaleString("ja-JP")} graph_edge</dd>
        </dl>
      </section>`;
    }).join("");

    detail.classList.add("route-detail");
    detail.innerHTML = `<div class="route-detail-heading">${heading}</div>${physicalSummary}
      <div class="route-detail-summary">命中 運営路線 (operational_line)：${match.opLineIds.length}件</div>${entries}`;
    return true;
  }

  function updateDetail() {
    if (lockedStation1) {
      detail.style.display = "none";
      return;
    }
    const feature = hovered || selected;
    if (!feature) {
      detail.classList.remove("route-detail");
      if (routeMode) {
        detail.textContent = isLegacyMode()
          ? "駅または接続にカーソルを合わせると、命中したN02路線（rail_line）全体を確認できます。"
          : "駅または接続にカーソルを合わせると、命中した運営路線（ekidata）全体と詳細属性を確認できます。";
      } else if (isVoronoiMode()) {
        const cfg = VORONOI_METRICS[activeVoronoiMetricKey()];
        detail.textContent = `駅グループまたは2kmボロノイ領域にカーソルを合わせると、${cfg.shortLabel}などの駅グループ詳細を表示します。`;
      } else {
        detail.textContent = "ノードまたは接続にカーソルを合わせるか、クリックすると詳細を表示します。";
      }
      return;
    }
    if (routeMode && updateRouteDetail(feature)) return;
    detail.classList.remove("route-detail");
    const legacy = isLegacyMode();
    if (feature.type === "station") {
      const station = feature.item;
      const members = stationsByGroup.get(station.group) || [station];
      const routes = [...new Set(members.map(member => member.line_name))].join("、");
      const suffix = station.topology === "junction" ? "（分岐を兼ねる）" : "";
      const passengers = station.passengers === null
        ? "欠測（完全な組合計を確定できません）"
        : `${station.passengers.toLocaleString("ja-JP")} 人/日`;
      const residentsLine = (
        station.residents !== null
        && station.residents !== undefined
      )
        ? [`周辺居住人口（距離減衰）：${Math.round(station.residents).toLocaleString("ja-JP")} 人`]
        : [];
      const employeesLine = (
        station.employees !== null
        && station.employees !== undefined
      )
        ? [`周辺従業者数（距離減衰）：${Math.round(station.employees).toLocaleString("ja-JP")} 人`]
        : [];
      const stationTypeSpec = (
        station.station_type !== null && station.station_type !== undefined
      ) ? STATION_TYPE_BY_ID.get(Number(station.station_type)) : null;
      const stationTypeLine = stationTypeSpec
        ? [`駅類型：${stationTypeSpec.code} ${stationTypeSpec.name}（${stationTypeSpec.short}）`]
        : [];
      const scaleLines = [];
      if (isVoronoiMode()) {
        const metricKey = activeVoronoiMetricKey();
        const cfg = VORONOI_METRICS[metricKey];
        if (cfg.categorical) {
          if (stationTypeSpec) {
            scaleLines.push(
              `駅類型（${currentVoronoiScaleScopeLabel()}）：${stationTypeSpec.code} ${stationTypeSpec.name}（${stationTypeSpec.short}）`
            );
          } else {
            scaleLines.push(`駅類型：${cfg.nullLabel}`);
          }
        } else {
          const sc = getVoronoiScale(metricKey);
          const activeVal = station[cfg.stationField];
          const tierIdx = getVoronoiTierIndex(activeVal, metricKey);
          const scopeLabel = currentVoronoiScaleScopeLabel();
          const kindLabel = sc.kind === "linear" ? "線形スケール" : "対数スケール";
          if (activeVal === null || activeVal === undefined) {
            scaleLines.push(
              `表示指標（${scopeLabel}${kindLabel}）：${cfg.shortLabel} ${cfg.nullLabel}`
            );
          } else if (activeVal <= 0) {
            scaleLines.push(
              `表示指標（${scopeLabel}${kindLabel}）：${cfg.shortLabel} ${cfg.zeroLabel}`
            );
          } else {
            scaleLines.push(
              `表示指標（${scopeLabel}${kindLabel}）：${cfg.shortLabel} 区分 ${tierIdx + 1}/12`
            );
          }
        }
      }
      const midpointLine = formatGroupMidpointLine(station);
      if (isVoronoiMode()) {
        const regionalFirst = centralityMode || detourMode || typologyMode;
        const regionalLines = legacy ? [] : formatGroupCentralityLines(station);
        const groupDetailLines = [
          `${station.group_name}（駅グループ #${station.group}）`,
          `グループコード：${station.group_code}`,
          ...scaleLines,
          ...(!typologyMode && !legacy ? stationTypeLine : []),
          ...(passengersMode || typologyMode ? [`2024年1日あたり乗降客数：${passengers}`] : []),
          ...(regionalFirst ? regionalLines : []),
          ...residentsLine,
          ...employeesLine,
          ...(passengersMode || typologyMode ? [] : [`2024年1日あたり乗降客数：${passengers}`]),
          ...(midpointLine ? [midpointLine] : []),
          ...(regionalFirst ? [] : regionalLines),
          `所属駅数（表示中）：${members.length}件`,
        ];
        detail.textContent = groupDetailLines.join("\n");
        return;
      }
      const detailLines = [
        `${station.group_name}（グループ #${station.group}）`,
        `グループコード：${station.group_code}`,
        ...(legacy ? [] : stationTypeLine),
        `2024年1日あたり乗降客数：${passengers}`,
        ...residentsLine,
        ...employeesLine,
        ...(midpointLine ? [midpointLine] : []),
        ...(legacy ? [] : formatGroupCentralityLines(station)),
        `同グループの表示駅：${members.length}件`,
        legacy ? `路線：${routes}` : `N02路線：${routes}`,
        ...(legacy ? [] : formatOpLineListLines(station)),
        `対象駅：${station.line_name}・${station.station_name}${suffix}`,
        `出典ID：${station.source_id}`,
      ];
      detail.textContent = detailLines.join("\n");
    } else if (feature.type === "junction") {
      const junctions = feature.items || [feature.item];
      if (junctions.length === 1) {
        const line = lineById.get(junctions[0].line);
        detail.textContent = [
          `分岐ノード #${junctions[0].node}`,
          `路線：${line ? line.name : "不明な路線"}`,
        ].join("\n");
      } else {
        const lineNames = [...new Set(junctions.map(j => {
          const line = lineById.get(j.line);
          return line ? `${line.name}（${line.operator}）` : `不明な路線（ID ${j.line}）`;
        }))];
        detail.textContent = [
          `同位置の分岐ノード：${junctions.length}件（${junctions.map(j => `#${j.node}`).join("、")}）`,
          "路線：",
          ...lineNames.map(name => `・${name}`),
        ].join("\n");
      }
    } else {
      const edges = feature.items || [feature.item];
      const lines = [];
      const seenLineIds = new Set();
      const opLines = [];
      const seenOpIds = new Set();
      for (const edge of edges) {
        if (!seenLineIds.has(edge.line)) {
          seenLineIds.add(edge.line);
          const line = lineById.get(edge.line);
          lines.push(line ? `${line.name}（${line.operator}）` : `不明な路線（ID ${edge.line}）`);
        }
        if (!legacy) {
          for (const opId of edge.op_lines || []) {
            if (!seenOpIds.has(opId)) {
              seenOpIds.add(opId);
              const op = opLineById.get(opId);
              if (op) opLines.push(`${op.name}（${op.operator}）`);
            }
          }
        }
      }
      if (legacy) {
        if (edges.length === 1) {
          detail.textContent = [
            `接続 #${edges[0].id}`,
            `路線：${lines[0]}`,
            `距離：${formatDistance(edges[0].distance)}`,
          ].join("\n");
        } else {
          detail.textContent = [
            `同位置の接続：${edges.length}件`,
            "路線：",
            ...lines.map(line => `・${line}`),
            "接続と距離：",
            ...edges.map(edge => `・#${edge.id}：${formatDistance(edge.distance)}`),
          ].join("\n");
        }
      } else if (edges.length === 1) {
        detail.textContent = [
          `接続 #${edges[0].id}`,
          `運営路線（ekidata）：${opLines.length ? opLines.join("、") : "なし"}`,
          `N02路線：${lines[0]}`,
          `距離：${formatDistance(edges[0].distance)}`,
        ].join("\n");
      } else {
        detail.textContent = [
          `同位置の接続：${edges.length}件`,
          `運営路線（ekidata）：${opLines.length ? opLines.join("、") : "なし"}`,
          "N02路線：",
          ...lines.map(line => `・${line}`),
          "接続と距離：",
          ...edges.map(edge => `・#${edge.id}：${formatDistance(edge.distance)}`),
        ].join("\n");
      }
    }
  }

  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const factor = Math.exp(-Math.max(-100, Math.min(100, event.deltaY)) * 0.008);
    zoomAt(event.clientX - rect.left, event.clientY - rect.top, factor);
  }, { passive: false });

  canvas.addEventListener("pointerdown", event => {
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, [event.clientX, event.clientY]);
    canvas.classList.add("dragging");
    if (pointers.size === 1) {
      dragOrigin = { x: event.clientX, y: event.clientY, tx: view.tx, ty: view.ty };
    } else if (pointers.size === 2) {
      const points = [...pointers.values()];
      pinchOrigin = {
        distance: Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]),
        scale: view.scale,
        tx: view.tx,
        ty: view.ty,
        center: [(points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2],
      };
      dragOrigin = null;
    }
  });

  canvas.addEventListener("pointermove", event => {
    if (pointers.has(event.pointerId)) {
      pointers.set(event.pointerId, [event.clientX, event.clientY]);
      if (pointers.size === 1 && dragOrigin) {
        view.tx = dragOrigin.tx + event.clientX - dragOrigin.x;
        view.ty = dragOrigin.ty + event.clientY - dragOrigin.y;
        requestDraw();
      } else if (pointers.size === 2 && pinchOrigin) {
        const rect = canvas.getBoundingClientRect();
        const points = [...pointers.values()];
        const center = [(points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2];
        const distance = Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]);
        view.scale = pinchOrigin.scale;
        view.tx = pinchOrigin.tx;
        view.ty = pinchOrigin.ty;
        zoomAt(
          center[0] - rect.left,
          center[1] - rect.top,
          distance / Math.max(1, pinchOrigin.distance)
        );
        view.tx += center[0] - pinchOrigin.center[0];
        view.ty += center[1] - pinchOrigin.center[1];
      }
      return;
    }
    const rect = canvas.getBoundingClientRect();
    hovered = nearestFeature(event.clientX - rect.left, event.clientY - rect.top);
    updateDetail();
    requestDraw();
  });

  function releasePointer(event) {
    pointers.delete(event.pointerId);
    if (pointers.size === 0) {
      canvas.classList.remove("dragging");
      dragOrigin = null;
      pinchOrigin = null;
    } else if (pointers.size === 1) {
      const remaining = [...pointers.values()][0];
      dragOrigin = { x: remaining[0], y: remaining[1], tx: view.tx, ty: view.ty };
      pinchOrigin = null;
    }
  }

  canvas.addEventListener("pointerup", event => {
    if (dragOrigin && Math.hypot(event.clientX - dragOrigin.x, event.clientY - dragOrigin.y) < 4) {
      if (lockedStation1) {
        releasePointer(event);
        return;
      }
      const rect = canvas.getBoundingClientRect();
      selected = nearestFeature(event.clientX - rect.left, event.clientY - rect.top);
      updateDetail();
      requestDraw();
    }
    releasePointer(event);
  });
  canvas.addEventListener("pointercancel", releasePointer);
  canvas.addEventListener("pointerleave", () => {
    if (pointers.size === 0) {
      hovered = null;
      updateDetail();
      requestDraw();
    }
  });

  canvas.addEventListener("dblclick", (event) => {
    if (isVoronoiMode()) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const feature = nearestFeature(x, y);

    if (!lockedStation1) {
      if (feature && feature.type === "station") {
        lockedStation1 = feature.item;
        lockedStation2 = null;
        lockedShortestPath = null;
        lockedTransferList = getTransferStations(lockedStation1);
        updateLockedUI();
        requestDraw();
      }
    } else if (!lockedStation2) {
      if (feature && feature.type === "station" && feature.item.station !== lockedStation1.station) {
        lockedStation2 = feature.item;
        lockedTransferList = [];
        lockedShortestPath = computeShortestPathDijkstra(lockedStation1.station, lockedStation2.station);
        updateLockedUI();
        requestDraw();
      } else {
        resetLockedMode();
      }
    } else {
      resetLockedMode();
    }
  });

  const MODE_ORDER = ["station", "route", "passengers", "centrality", "population", "detour", "typology"];

  function isRegionalScope(region = currentRegion) {
    return region === "tokyo" || region === "kinki";
  }

  function syncModeRegionAvailability() {
    const canUseRegional = isRegionalScope();
    for (const btn of [modeCentBtn, modeDetourBtn, modeTypeBtn]) {
      if (!btn) continue;
      btn.disabled = !canUseRegional;
      btn.setAttribute("aria-disabled", canUseRegional ? "false" : "true");
      btn.title = canUseRegional ? "" : "首都圏または近畿圏を選択すると利用できます";
    }
    if (!canUseRegional && isRegionalOnlyMode()) {
      setMode("station");
      return;
    }
    const regionalLock = isRegionalOnlyMode();
    const lockLabel = centralityMode ? "構造中心性" : (typologyMode ? "駅類型" : "迂回コスト");
    for (const tab of regionTabs) {
      const reg = tab.dataset.region;
      const lockedOut = regionalLock && !isRegionalScope(reg);
      tab.disabled = lockedOut;
      tab.setAttribute("aria-disabled", lockedOut ? "true" : "false");
      tab.title = lockedOut ? `${lockLabel}は首都圏・近畿圏のみ対応` : "";
    }
  }

  function updateModeSliderThumb(instant = false) {
    if (!modeSliderThumb) return;
    const activeBtn = modeOptions.find(opt => opt.dataset.mode === currentMode);
    if (!activeBtn) return;
    const sliderRect = modeSlider.getBoundingClientRect();
    const btnRect = activeBtn.getBoundingClientRect();
    const offsetX = btnRect.left - sliderRect.left - modeSlider.clientLeft;
    const btnWidth = btnRect.width;
    if (instant) {
      const prevTransition = modeSliderThumb.style.transition;
      modeSliderThumb.style.transition = "none";
      modeSliderThumb.style.transform = `translateX(${offsetX}px)`;
      modeSliderThumb.style.width = `${btnWidth}px`;
      void modeSliderThumb.offsetWidth;
      modeSliderThumb.style.transition = prevTransition;
    } else {
      modeSliderThumb.style.transform = `translateX(${offsetX}px)`;
      modeSliderThumb.style.width = `${btnWidth}px`;
    }
  }

  function closeAllPopovers() {
    for (const wrap of modeDropdownWraps) {
      wrap.classList.remove("popover-open");
    }
  }

  function setVoronoiMetric(targetMode, nextMetric) {
    const cfg = VORONOI_METRICS[nextMetric];
    if (!cfg || cfg.mode !== targetMode) return;
    if (targetMode === "population") {
      populationMetric = nextMetric;
      modePopTag.textContent = cfg.tag;
    } else if (targetMode === "centrality") {
      centralityMetric = nextMetric;
      modeCentTag.textContent = cfg.tag;
    } else if (targetMode === "detour") {
      detourMetric = nextMetric;
      modeDetourTag.textContent = cfg.tag;
    }
    for (const choice of modeChoices) {
      if (choice.dataset.targetMode !== targetMode) continue;
      const isSelected = choice.dataset.metric === nextMetric;
      choice.classList.toggle("active", isSelected);
      choice.setAttribute("aria-checked", isSelected ? "true" : "false");
    }
    closeAllPopovers();
    updateModeSliderThumb();
    renderVoronoiLegend();
    updateDetail();
    requestDraw();
  }

  function setMode(nextMode) {
    if (!MODE_ORDER.includes(nextMode)) return;
    if (isRegionalOnlyMode(nextMode) && !isRegionalScope()) return;
    if (nextMode === currentMode) {
      if (nextMode === "population") {
        modePopWrap.classList.toggle("popover-open");
      } else if (nextMode === "centrality") {
        modeCentWrap.classList.toggle("popover-open");
      } else if (nextMode === "detour") {
        modeDetourWrap.classList.toggle("popover-open");
      }
      return;
    }
    currentMode = nextMode;
    routeMode = currentMode === "route";
    passengersMode = currentMode === "passengers";
    populationMode = currentMode === "population";
    centralityMode = currentMode === "centrality";
    detourMode = currentMode === "detour";
    typologyMode = currentMode === "typology";
    if (isVoronoiMode()) resetLockedMode();
    modeSlider.dataset.mode = currentMode;
    closeAllPopovers();
    for (const option of modeOptions) {
      const isSelected = option.dataset.mode === currentMode;
      option.classList.toggle("active", isSelected);
      option.setAttribute("aria-checked", isSelected ? "true" : "false");
    }
    hovered = null;
    selected = null;
    syncModeRegionAvailability();
    updateModeSliderThumb();
    renderVoronoiLegend();
    updateDetail();
    requestDraw();
  }

  modeSlider.addEventListener("click", event => {
    const choice = event.target.closest(".mode-choice");
    if (choice) {
      event.stopPropagation();
      const targetMode = choice.dataset.targetMode;
      if (isRegionalOnlyMode(targetMode) && !isRegionalScope()) return;
      if (currentMode !== targetMode) setMode(targetMode);
      setVoronoiMetric(targetMode, choice.dataset.metric);
      return;
    }
    const btn = event.target.closest(".mode-option");
    if (!btn || btn.disabled) return;
    setMode(btn.dataset.mode);
  });
  document.addEventListener("click", event => {
    if (!modeSlider.contains(event.target)) {
      closeAllPopovers();
    }
  });
  modeSlider.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const step = event.key === "ArrowRight" ? 1 : -1;
      let idx = MODE_ORDER.indexOf(currentMode);
      for (let tries = 0; tries < MODE_ORDER.length; tries += 1) {
        idx = (idx + step + MODE_ORDER.length) % MODE_ORDER.length;
        const candidate = MODE_ORDER[idx];
        const target = modeOptions.find(opt => opt.dataset.mode === candidate);
        if (target && !target.disabled) {
          setMode(candidate);
          target.focus();
          break;
        }
      }
    } else if (event.key === "Escape") {
      closeAllPopovers();
    }
  });
  regionBar.addEventListener("click", event => {
    const btn = event.target.closest(".region-tab");
    if (!btn || btn.disabled) return;
    const region = btn.dataset.region;
    if (!region || region === currentRegion) return;
    resetLockedMode();
    applyRegionFilter(region);
    resetView();
  });

  resetButton.addEventListener("click", resetView);
  window.addEventListener("resize", () => {
    resize();
    updateModeSliderThumb(true);
  });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", requestDraw);
  applyRegionFilter("all");
  resize();
  updateModeSliderThumb(true);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => updateModeSliderThumb(true));
  }
