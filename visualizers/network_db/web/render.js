  function draw() {
    const css = styles();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    drawGrid(css);
    if (isVoronoiMode()) drawVoronoiLayer(css);
    drawEdges(css);
    if (!isVoronoiMode()) drawJunctions(css);
    drawStations(css);
    if (!isVoronoiMode()) drawLockedOverlay(css);
    drawLabels(css);
    if (scaleBar) {
      const centerLat = unprojectY((height / 2 - view.ty) / view.scale);
      scaleBar.update(mercatorMetersPerPixel(view.scale, centerLat));
    }
  }

  function drawGrid(css) {
    const zoom = view.scale / fitScale;
    if (zoom < 1.4) return;
    const step = zoom > 18 ? 0.1 : zoom > 5 ? 0.5 : 1;
    ctx.strokeStyle = css.getPropertyValue("--grid");
    ctx.lineWidth = 1;
    const west = unprojectX((0 - view.tx) / view.scale);
    const east = unprojectX((width - view.tx) / view.scale);
    const north = unprojectY((0 - view.ty) / view.scale);
    const south = unprojectY((height - view.ty) / view.scale);
    ctx.beginPath();
    for (let lon = Math.ceil(west / step) * step; lon <= east; lon += step) {
      const x = screen(project(lon, 0))[0];
      ctx.moveTo(x, 0); ctx.lineTo(x, height);
    }
    for (let lat = Math.ceil(south / step) * step; lat <= north; lat += step) {
      const y = screen(project(0, lat))[1];
      ctx.moveTo(0, y); ctx.lineTo(width, y);
    }
    ctx.stroke();
  }

  function drawEdges(css) {
    const voronoiOn = isVoronoiMode();
    const rail = voronoiOn ? "rgba(15, 20, 28, 0.84)" : css.getPropertyValue("--rail");
    const selectedColor = css.getPropertyValue("--selected");
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    function strokeEdge(edge, color, lineWidth, dashed = false) {
      if (!visibleBox(edge.box)) return;
      ctx.save();
      ctx.setLineDash(dashed ? [6, 5] : []);
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.beginPath();
      edge.world.forEach((point, index) => {
        const [x, y] = screen(point);
        if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    }

    const dashedEdges = [];
    const solidEdges = [];
    for (const edge of activeEdges) {
      if (isEdgeDashed(edge)) dashedEdges.push(edge);
      else solidEdges.push(edge);
    }
    for (const edge of dashedEdges) {
      const active = !routeMode && !voronoiOn && isActive("edge", edge.id);
      strokeEdge(edge, active ? selectedColor : rail, active ? 3.2 : 1.25, true);
    }
    for (const edge of solidEdges) {
      const active = !routeMode && !voronoiOn && isActive("edge", edge.id);
      strokeEdge(edge, active ? selectedColor : rail, active ? 3.2 : 1.25, false);
    }

    if (!routeMode) return;
    const match = routeMatch(hovered || selected);
    if (isLegacyMode()) {
      match.lineIds.forEach((lineId, index) => {
        const widthOffset = (match.lineIds.length - index - 1) * 1.45;
        const color = css.getPropertyValue(`--route-${index % 6 + 1}`);
        for (const edge of edgesByLine.get(lineId) || []) {
          if (activeEdgeSet.has(edge.id)) strokeEdge(edge, color, 3.4 + widthOffset, false);
        }
      });
      return;
    }
    match.opLineIds.forEach((opLineId, index) => {
      const widthOffset = (match.opLineIds.length - index - 1) * 1.45;
      const color = css.getPropertyValue(`--route-${index % 6 + 1}`);
      const lineActiveEdges = (edgesByOpLine.get(opLineId) || []).filter(edge => activeEdgeSet.has(edge.id));
      for (const edge of lineActiveEdges) {
        if (isEdgeDashed(edge)) strokeEdge(edge, color, 3.4 + widthOffset, true);
      }
      for (const edge of lineActiveEdges) {
        if (!isEdgeDashed(edge)) strokeEdge(edge, color, 3.4 + widthOffset, false);
      }
    });
  }

  function drawJunctions(css) {
    const nodeScale = routeNodeScale();
    const junctionColor = css.getPropertyValue("--junction");
    const mutedColor = css.getPropertyValue("--station-muted");
    ctx.fillStyle = css.getPropertyValue("--background");
    ctx.lineWidth = routeMode
      ? Math.max(0.15, Math.min(1.7, 0.45 * nodeScale))
      : 1.7;
    for (const junction of activeJunctions) {
      const [x, y] = screen(junction.world);
      if (x < -9 || x > width + 9 || y < -9 || y > height + 9) continue;
      const active = isActive("junction", junction.node);
      const isMuted = isLegacyMode()
        ? false
        : (currentRegion === "all"
            ? !junction.has_op_line
            : (junction.dashed_regions || []).includes(currentRegion));
      const radius = routeMode
        ? Math.min(active ? 5 : 3.4, (active ? 1.4 : 1) * nodeScale)
        : active ? 5 : 3.4;
      ctx.strokeStyle = isMuted ? mutedColor : junctionColor;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, tau);
      ctx.fill();
      ctx.stroke();
    }
  }

  function drawStations(css) {
    const stationColor = css.getPropertyValue("--station");
    const stationMutedColor = css.getPropertyValue("--station-muted");
    const junctionColor = css.getPropertyValue("--junction");
    const selectedColor = css.getPropertyValue("--selected");
    const activeGroup = activeStationGroup();
    const nodeScale = routeNodeScale();
    const voronoiOn = isVoronoiMode();
    const voronoiRadius = Math.max(2.1, Math.min(3.1, 1.8 + 0.35 * Math.log2(Math.max(1, view.scale / fitScale))));
    for (const station of activeStations) {
      const [x, y] = screen(station.world);
      if (x < -9 || x > width + 9 || y < -9 || y > height + 9) continue;
      const inRegion = isLegacyMode()
        ? true
        : (currentRegion === "all"
            ? Boolean(station.op_lines && station.op_lines.length)
            : station.region === currentRegion);
      const active = routeMode
        ? isActive("station", station.station)
        : activeGroup !== null && station.group === activeGroup;
      const radius = routeMode
        ? Math.min(3.1, 0.8 * nodeScale)
        : (voronoiOn ? voronoiRadius : 3.1);
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, tau);
      if (voronoiOn) {
        ctx.fillStyle = active ? selectedColor : (inRegion ? "#11171d" : stationMutedColor);
      } else {
        ctx.fillStyle = active ? selectedColor : (inRegion ? stationColor : stationMutedColor);
      }
      ctx.fill();
      if (voronoiOn && inRegion) {
        ctx.strokeStyle = active ? "#11171d" : "rgba(255, 255, 255, 0.72)";
        ctx.lineWidth = 0.85;
        ctx.stroke();
      } else if (station.topology === "junction") {
        ctx.strokeStyle = inRegion ? junctionColor : stationMutedColor;
        ctx.lineWidth = routeMode
          ? Math.max(0.15, Math.min(1.5, 0.35 * nodeScale))
          : 1.5;
        ctx.stroke();
      }
    }
    syncMidpointBlink();
    const activeGroupStation = activeStationGroupStation();
    if (activeGroupStation && activeGroupStation.groupMidpointWorld) {
      const [mx, my] = screen(activeGroupStation.groupMidpointWorld);
      if (mx >= -9 && mx <= width + 9 && my >= -9 && my <= height + 9) {
        const blinkAlpha = 0.2 + 0.8 * (0.5 + 0.5 * Math.sin(performance.now() / 180));
        ctx.save();
        ctx.globalAlpha = blinkAlpha;
        ctx.beginPath();
        ctx.arc(mx, my, 3.1, 0, tau);
        ctx.fillStyle = "#f59e0b";
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
        ctx.restore();
      }
    }
  }

  function drawLabels(css) {
    const zoom = view.scale / fitScale;
    const activeGroup = activeStationGroup();
    const showAllStations = zoom >= 2.2;
    if (!showAllStations && activeGroup === null) return;
    const occupied = [];
    ctx.font = '12px "Hiragino Sans", "Hiragino Kaku Gothic ProN", -apple-system, BlinkMacSystemFont, "Yu Gothic", YuGothic, sans-serif';
    ctx.textBaseline = "middle";
    ctx.fillStyle = css.getPropertyValue("--foreground");
    ctx.strokeStyle = css.getPropertyValue("--background");
    ctx.lineWidth = 3.5;
    ctx.lineJoin = "round";

    function drawStationLabel(station) {
      const [x, y] = screen(station.world);
      if (x < 0 || x > width || y < 0 || y > height) return;
      const label = station.group_name;
      const textWidth = ctx.measureText(label).width;
      const box = [x + 6, y - 8, x + 10 + textWidth, y + 8];
      if (collides(box, occupied)) return;
      occupied.push(box);
      ctx.strokeText(label, x + 8, y);
      ctx.fillText(label, x + 8, y);
    }

    if (activeGroup !== null) {
      for (const station of stationsByGroup.get(activeGroup) || []) {
        drawStationLabel(station);
      }
    }
    if (showAllStations) {
      for (const station of activeStations) {
        if (station.group !== activeGroup) drawStationLabel(station);
      }
    }

    if (isVoronoiMode() || zoom < 4.2) return;
    ctx.font = '11px "Hiragino Sans", "Hiragino Kaku Gothic ProN", -apple-system, BlinkMacSystemFont, "Yu Gothic", YuGothic, sans-serif';
    for (const edge of activeEdges) {
      if (!visibleBox(edge.box)) continue;
      const screenPoints = edge.world.map(screen);
      const screenLength = polylineLength(screenPoints);
      if (screenLength < 100) continue;
      const mid = pointAtLength(screenPoints, screenLength / 2);
      const label = formatDistance(edge.distance);
      const textWidth = ctx.measureText(label).width;
      const box = [mid[0] - textWidth / 2 - 3, mid[1] - 8, mid[0] + textWidth / 2 + 3, mid[1] + 8];
      if (collides(box, occupied)) continue;
      occupied.push(box);
      ctx.textAlign = "center";
      ctx.strokeText(label, mid[0], mid[1]);
      ctx.fillText(label, mid[0], mid[1]);
      ctx.textAlign = "start";
    }
  }

  function collides(box, boxes) {
    return boxes.some(other => !(box[2] < other[0] || box[0] > other[2] || box[3] < other[1] || box[1] > other[3]));
  }

  function polylineLength(points) {
    let total = 0;
    for (let i = 1; i < points.length; i += 1) total += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    return total;
  }

  function pointAtLength(points, target) {
    let traversed = 0;
    for (let i = 1; i < points.length; i += 1) {
      const length = Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
      if (traversed + length >= target) {
        const ratio = length === 0 ? 0 : (target - traversed) / length;
        return [
          points[i - 1][0] + (points[i][0] - points[i - 1][0]) * ratio,
          points[i - 1][1] + (points[i][1] - points[i - 1][1]) * ratio,
        ];
      }
      traversed += length;
    }
    return points[points.length - 1];
  }

  function featureContains(feature, type, id) {
    if (!feature || feature.type !== type) return false;
    if (feature.ids) return feature.ids.includes(id);
    return feature.id === id;
  }

  function isActive(type, id) {
    return featureContains(selected, type, id) || featureContains(hovered, type, id);
  }

  function activeStationGroupStation() {
    if (routeMode) return null;
    if (hovered && hovered.type === "station") return hovered.item;
    if (selected && selected.type === "station") return selected.item;
    return null;
  }

  function activeStationGroup() {
    const st = activeStationGroupStation();
    return st ? st.group : null;
  }

  function routeNodeScale() {
    if (!routeMode) return 1;
    const zoom = view.scale / fitScale;
    return Math.max(0.015, Math.min(8, Math.pow(zoom / 8, 2)));
  }

  function nodeHitRadius() {
    if (!routeMode) return edgeHitRadius;
    return Math.max(1, Math.min(7, 1.8 * routeNodeScale()));
  }

  function formatDistance(metres) {
    return metres < 1000 ? `${Math.round(metres)} m` : `${(metres / 1000).toFixed(metres < 10000 ? 2 : 1)} km`;
  }

  function syncMidpointBlink() {
    const st = activeStationGroupStation();
    const shouldBlink = Boolean(st && st.groupMidpointWorld);
    if (shouldBlink) {
      if (!midpointBlinkTimer) {
        midpointBlinkTimer = setInterval(requestDraw, 120);
      }
    } else if (midpointBlinkTimer) {
      clearInterval(midpointBlinkTimer);
      midpointBlinkTimer = null;
    }
  }
