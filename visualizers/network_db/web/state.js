  const data = JSON.parse(document.getElementById("network-data").textContent);
  const canvas = document.getElementById("map");
  const ctx = canvas.getContext("2d");
  const detail = document.getElementById("detail");
  const counts = document.getElementById("counts");
  const resetButton = document.getElementById("reset");
  const modeSlider = document.getElementById("mode-slider");
  const modeSliderThumb = modeSlider.querySelector(".mode-slider-thumb");
  const modeOptions = Array.from(modeSlider.querySelectorAll(".mode-option"));
  const modePopWrap = document.getElementById("mode-pop-wrap");
  const modePopTag = document.getElementById("mode-pop-tag");
  const modeCentWrap = document.getElementById("mode-cent-wrap");
  const modeCentBtn = document.getElementById("mode-cent-btn");
  const modeCentTag = document.getElementById("mode-cent-tag");
  const modeDetourWrap = document.getElementById("mode-detour-wrap");
  const modeDetourBtn = document.getElementById("mode-detour-btn");
  const modeDetourTag = document.getElementById("mode-detour-tag");
  const modeTypeBtn = document.getElementById("mode-type-btn");
  const modeDropdownWraps = Array.from(modeSlider.querySelectorAll(".mode-dropdown-wrap"));
  const modeChoices = Array.from(modeSlider.querySelectorAll(".mode-choice"));
  const legendDefault = document.getElementById("legend-default");
  const legendVoronoi = document.getElementById("legend-voronoi");
  const hudHint = document.getElementById("hud-hint");
  const regionBar = document.getElementById("region-bar");
  const regionTabs = Array.from(regionBar.querySelectorAll(".region-tab"));
  const lockedCard = document.getElementById("locked-card");
  const scaleBar = createMapScaleBar(document.getElementById("scale-bar"), { maxWidthPx: 160 });
  const styles = () => getComputedStyle(document.documentElement);

  const tau = Math.PI * 2;
  const maxMercatorLat = 85.05112878;
  const edgeHitRadius = 12;
  const coincidentEdgeTolerance = 0.75;
  const parallelDirectionThreshold = Math.cos(15 * Math.PI / 180);
  const coordOverlapTolerance = 1e-7;
  const worldOverlapTolerance = 1e-10;
  const worldOverlapParallelThreshold = Math.cos(5 * Math.PI / 180);
  const pointers = new Map();

  let dpr = 1;
  let width = 1;
  let height = 1;
  let fitScale = 1;
  let view = { scale: 1, tx: 0, ty: 0 };
  let dragOrigin = null;
  let pinchOrigin = null;
  let hovered = null;
  let selected = null;
  let currentMode = "station";
  let routeMode = false;
  let passengersMode = false;
  let populationMode = false;
  let centralityMode = false;
  let detourMode = false;
  let typologyMode = false;
  let populationMetric = "residents";
  let centralityMetric = "betweenness";
  let detourMetric = "efficiency_loss";
  let currentRegion = "all";
  let framePending = false;
  let midpointBlinkTimer = null;

  function isVoronoiMode() {
    return passengersMode || populationMode || centralityMode || detourMode || typologyMode;
  }

  function isRegionalOnlyMode(mode = currentMode) {
    return mode === "centrality" || mode === "detour" || mode === "typology";
  }

  let lockedStation1 = null;
  let lockedStation2 = null;
  let lockedTransferList = [];
  let lockedShortestPath = null;

  const lineById = new Map(data.lines.map(line => [line.id, line]));
  const opLineById = new Map((data.op_lines || []).map(op => [op.id, op]));
  const edgeById = new Map(data.edges.map(edge => [edge.id, edge]));
  const edgesByLine = new Map();
  const edgesByOpLine = new Map();
  const stationNodes = new Set(data.stations.map(station => station.node));
  const stationsByGroup = new Map();
  const stationMap = new Map(data.stations.map(s => [s.station, s]));

  const railAdj = new Map();
  (data.connections || []).forEach(c => {
    const list = railAdj.get(c.from) || [];
    list.push(c);
    railAdj.set(c.from, list);
  });
  const legacyRailAdj = new Map();
  (data.legacy_connections || []).forEach(c => {
    const list = legacyRailAdj.get(c.from) || [];
    list.push(c);
    legacyRailAdj.set(c.from, list);
  });

  const voronoiData = data.voronoi || data.population || { radius_m: 2000, scales: {}, groups: [] };
  const voronoiCells = (voronoiData.groups || []).map(cell => {
    const poly = cell.poly || [];
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (let i = 0; i < poly.length; i += 2) {
      const px = poly[i], py = poly[i + 1];
      if (px < minX) minX = px;
      if (px > maxX) maxX = px;
      if (py < minY) minY = py;
      if (py > maxY) maxY = py;
    }
    return { ...cell, box: [minX, minY, maxX, maxY] };
  });
  const voronoiCellByGroup = new Map(voronoiCells.map(cell => [cell.group, cell]));

  let activeEdges = [];
  let activeEdgeSet = new Set();
  let activeStations = [];
  let activeJunctions = [];
  let activeVoronoiCells = [];
  let activeBounds = data.bounds.slice();

  data.edges.forEach(edge => {
    edge.world = edge.points.map(point => project(point[0], point[1]));
    const xs = edge.world.map(point => point[0]);
    const ys = edge.world.map(point => point[1]);
    edge.box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    const lineEdges = edgesByLine.get(edge.line) || [];
    lineEdges.push(edge);
    edgesByLine.set(edge.line, lineEdges);
    for (const opLineId of edge.op_lines || []) {
      const opEdges = edgesByOpLine.get(opLineId) || [];
      opEdges.push(edge);
      edgesByOpLine.set(opLineId, opEdges);
    }
  });
  data.stations.forEach(station => {
    station.world = project(station.lon, station.lat);
    station.groupMidpointWorld = (
      station.group_midpoint_lon !== null && station.group_midpoint_lon !== undefined
      && station.group_midpoint_lat !== null && station.group_midpoint_lat !== undefined
    ) ? project(station.group_midpoint_lon, station.group_midpoint_lat) : null;
  });
  data.junctions = data.junctions.filter(junction => !stationNodes.has(junction.node));
  data.junctions.forEach(junction => { junction.world = project(junction.lon, junction.lat); });

  function isLegacyMode(region = currentRegion) {
    return region === "legacy";
  }

  function regionLabel(region) {
    if (region === "legacy") return "旧版全体（N02）";
    if (region === "tokyo") return "首都圈";
    if (region === "kinki") return "近畿圏";
    if (region === "all") return "全体";
    return "その他";
  }

  function isEdgeDashed(edge, region = currentRegion) {
    if (isLegacyMode(region)) return false;
    if (region === "all") return !(edge.op_lines && edge.op_lines.length);
    return (edge.dashed_regions || []).includes(region);
  }

  function project(lon, lat) {
    const safeLat = Math.max(-maxMercatorLat, Math.min(maxMercatorLat, lat));
    const x = (lon + 180) / 360;
    const radians = safeLat * Math.PI / 180;
    const y = (1 - Math.log(Math.tan(radians) + 1 / Math.cos(radians)) / Math.PI) / 2;
    return [x, y];
  }

  function screen(point) {
    return [point[0] * view.scale + view.tx, point[1] * view.scale + view.ty];
  }

  function unprojectX(x) { return x * 360 - 180; }

  function unprojectY(y) {
    return Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;
  }

  function visibleBox(box, margin = 8) {
    const a = screen([box[0], box[1]]);
    const b = screen([box[2], box[3]]);
    return Math.max(a[0], b[0]) >= -margin && Math.min(a[0], b[0]) <= width + margin &&
      Math.max(a[1], b[1]) >= -margin && Math.min(a[1], b[1]) <= height + margin;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, character => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[character]);
  }

  function applyRegionFilter(region) {
    currentRegion = region;
    for (const tab of regionTabs) {
      const isSelected = tab.dataset.region === region;
      tab.classList.toggle("active", isSelected);
      tab.setAttribute("aria-selected", isSelected ? "true" : "false");
    }

    const legacy = isLegacyMode(region);

    if (region === "all" || legacy) {
      activeEdges = data.edges;
      activeStations = data.stations;
      activeJunctions = data.junctions;
    } else {
      activeEdges = data.edges.filter(edge => (edge.regions || []).includes(region));
      activeStations = data.stations.filter(station => (station.regions || []).includes(region));
      activeJunctions = data.junctions.filter(junction => (junction.regions || []).includes(region));
    }
    activeEdgeSet = new Set(activeEdges.map(edge => edge.id));

    stationsByGroup.clear();
    for (const station of activeStations) {
      const members = stationsByGroup.get(station.group) || [];
      members.push(station);
      stationsByGroup.set(station.group, members);
    }

    if (region === "all" || legacy) {
      activeVoronoiCells = voronoiCells.filter(cell => stationsByGroup.has(cell.group));
    } else {
      activeVoronoiCells = voronoiCells.filter(
        cell => cell.region === region && stationsByGroup.has(cell.group)
      );
    }
    syncModeRegionAvailability();
    renderVoronoiLegend();

    const solidEdgesForBounds = (region === "all" || legacy)
      ? activeEdges
      : activeEdges.filter(edge => !isEdgeDashed(edge, region));
    const boundsEdges = solidEdgesForBounds.length ? solidEdgesForBounds : activeEdges;
    let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
    for (const edge of boundsEdges) {
      for (const pt of edge.points) {
        if (pt[0] < minLon) minLon = pt[0];
        if (pt[1] < minLat) minLat = pt[1];
        if (pt[0] > maxLon) maxLon = pt[0];
        if (pt[1] > maxLat) maxLat = pt[1];
      }
    }
    activeBounds = Number.isFinite(minLon) ? [minLon, minLat, maxLon, maxLat] : data.bounds.slice();

    if (legacy) {
      counts.textContent = `【${regionLabel(region)}】${data.counts.lines.toLocaleString()} 路線・` +
        `${activeStations.length.toLocaleString()} 駅・` +
        `${activeJunctions.length.toLocaleString()} 分岐・` +
        `${activeEdges.length.toLocaleString()} 接続`;
      return;
    }

    const opLineCount = region === "all"
      ? (data.op_lines || []).length
      : (data.op_lines || []).filter(op => (op.regions || []).includes(region)).length;
    const n02LineCount = region === "all"
      ? data.lines.length
      : new Set(activeEdges.map(edge => edge.line)).size;

    counts.textContent = `【${regionLabel(region)}】運営路線 ${opLineCount.toLocaleString()}（N02: ${n02LineCount.toLocaleString()}）・` +
      `${activeStations.length.toLocaleString()} 駅・` +
      `${activeJunctions.length.toLocaleString()} 分岐・` +
      `${activeEdges.length.toLocaleString()} 接続`;
  }

  function resetView() {
    const min = project(activeBounds[0], activeBounds[3]);
    const max = project(activeBounds[2], activeBounds[1]);
    const spanX = Math.max(1e-9, max[0] - min[0]);
    const spanY = Math.max(1e-9, max[1] - min[1]);
    const padding = Math.min(54, Math.max(18, Math.min(width, height) * 0.06));
    fitScale = Math.min((width - padding * 2) / spanX, (height - padding * 2) / spanY);
    view.scale = fitScale;
    view.tx = (width - (min[0] + max[0]) * fitScale) / 2;
    view.ty = (height - (min[1] + max[1]) * fitScale) / 2;
    hovered = null;
    selected = null;
    updateDetail();
    requestDraw();
  }

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const oldWidth = width;
    const oldHeight = height;
    dpr = Math.min(2, window.devicePixelRatio || 1);
    width = Math.max(1, rect.width);
    height = Math.max(1, rect.height);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    if (oldWidth === 1 && oldHeight === 1) {
      resetView();
    } else {
      view.tx += (width - oldWidth) / 2;
      view.ty += (height - oldHeight) / 2;
      requestDraw();
    }
  }

  function requestDraw() {
    if (framePending) return;
    framePending = true;
    requestAnimationFrame(() => {
      framePending = false;
      draw();
    });
  }
