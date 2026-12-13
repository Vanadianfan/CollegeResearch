const GRS80_A_M = 6378137.0;
const GRS80_F = 1 / 298.257222101;
const GRS80_E2 = GRS80_F * (2 - GRS80_F);
const SCALE_BAR_STEPS_M = [
  5, 10, 20, 50,
  100, 200, 500,
  1000, 2000, 5000,
  10000, 20000, 50000,
  100000, 200000, 500000,
  1000000, 2000000,
];

function grs80MetersPerDegLon(latDeg) {
  const safeLat = Math.max(-85.05112878, Math.min(85.05112878, Number(latDeg) || 0));
  const rad = safeLat * Math.PI / 180;
  const sinLat = Math.sin(rad);
  const primeVertical = GRS80_A_M / Math.sqrt(1 - GRS80_E2 * sinLat * sinLat);
  return (Math.PI / 180) * primeVertical * Math.cos(rad);
}

function mercatorMetersPerPixel(scalePxPerWorld, latDeg) {
  if (!(scalePxPerWorld > 0)) return NaN;
  return (360 / scalePxPerWorld) * grs80MetersPerDegLon(latDeg);
}

function equirectangularMetersPerPixel(scalePxPerDeg, cosLatRef, latDeg) {
  if (!(scalePxPerDeg > 0) || !(cosLatRef > 0)) return NaN;
  return (1 / (scalePxPerDeg * cosLatRef)) * grs80MetersPerDegLon(latDeg);
}

function formatScaleDistance(meters) {
  if (meters >= 1000) {
    return `${(meters / 1000).toLocaleString("ja-JP")} km`;
  }
  return `${meters.toLocaleString("ja-JP")} m`;
}

function pickNiceScaleMeters(metersPerPixel, maxWidthPx = 160) {
  const maxMeters = metersPerPixel * maxWidthPx;
  let chosen = SCALE_BAR_STEPS_M[0];
  for (let i = 0; i < SCALE_BAR_STEPS_M.length; i += 1) {
    if (SCALE_BAR_STEPS_M[i] <= maxMeters) {
      chosen = SCALE_BAR_STEPS_M[i];
    } else {
      break;
    }
  }
  return chosen;
}

function scaleBarLayout(niceMeters) {
  const mag = Math.pow(10, Math.floor(Math.log10(niceMeters)));
  const lead = Math.round(niceMeters / mag);
  const endLabel = formatScaleDistance(niceMeters);
  if (lead === 5) {
    return { segments: 5, midLabel: null, endLabel };
  }
  const halfMeters = niceMeters / 2;
  let midLabel;
  if (niceMeters === 1000) {
    midLabel = "500 m";
  } else if (niceMeters >= 2000) {
    midLabel = (halfMeters / 1000).toLocaleString("ja-JP");
  } else {
    midLabel = halfMeters.toLocaleString("ja-JP");
  }
  return {
    segments: lead === 2 ? 4 : 2,
    midLabel,
    endLabel,
  };
}

function createMapScaleBar(element, options = {}) {
  if (!element) return null;
  const maxWidthPx = options.maxWidthPx || 160;
  let lastKey = "";

  return {
    update(metersPerPixel) {
      if (!Number.isFinite(metersPerPixel) || metersPerPixel <= 0) return;
      const niceMeters = pickNiceScaleMeters(metersPerPixel, maxWidthPx);
      const barWidthPx = Math.max(24, Math.min(maxWidthPx + 40, Math.round(niceMeters / metersPerPixel)));
      const layout = scaleBarLayout(niceMeters);
      const showMid = Boolean(layout.midLabel) && barWidthPx >= 110;
      const key = `${niceMeters}:${barWidthPx}:${showMid ? 1 : 0}`;
      if (key === lastKey) return;
      lastKey = key;

      const segHtml = Array.from({ length: layout.segments }, (_, idx) =>
        `<span class="map-scale-seg${idx % 2 === 0 ? " filled" : ""}"></span>`
      ).join("");
      const midHtml = showMid
        ? `<span class="map-scale-label map-scale-label-mid">${layout.midLabel}</span>`
        : "";
      element.innerHTML =
        `<div class="map-scale-labels" style="width:${barWidthPx}px">` +
          `<span class="map-scale-label map-scale-label-start">0</span>` +
          midHtml +
          `<span class="map-scale-label map-scale-label-end">${layout.endLabel}</span>` +
        `</div>` +
        `<div class="map-scale-track" style="width:${barWidthPx}px">${segHtml}</div>`;
      element.setAttribute("aria-label", `縮尺 ${layout.endLabel}`);
    },
  };
}
