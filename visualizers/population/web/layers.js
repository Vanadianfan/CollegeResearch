const source = JSON.parse(document.getElementById('population-data').textContent);
const scales = source.scales || {};

const MODES = {
  residents: {
    label: '2020年 居住人口（250mメッシュ）',
    unit: '人',
    valueLabel: '居住人口',
    cellW: 1 / 320,
    cellH: 1 / 480,
    breaks: (scales.residents && scales.residents.breaks) || [1, 2, 4, 7, 13, 24, 45, 85, 159, 299, 563, 1060],
    colors: PALETTE_12.rgba,
    legendColors: PALETTE_12.hex,
    ticks: (scales.residents && scales.residents.ticks) || ['1', '7', '45', '299', '1,995+']
  },
  employees: {
    label: '2021年 経済センサス 従業者数（500mメッシュ）',
    unit: '人',
    valueLabel: '従業者数',
    cellW: 1 / 160,
    cellH: 1 / 240,
    breaks: (scales.employees && scales.employees.breaks) || [1, 3, 5, 11, 23, 49, 107, 233, 507, 1103, 2402, 5235],
    colors: PALETTE_12.rgba,
    legendColors: PALETTE_12.hex,
    ticks: (scales.employees && scales.employees.ticks) || ['1', '10', '107', '1,103', '11,411+']
  }
};

function fifthBounds(code) {
  let south = Number(code.slice(0, 2)) * 2 / 3;
  let west = 100 + Number(code.slice(2, 4));
  south += Number(code[4]) * 5 / 60 + Number(code[6]) * 30 / 3600;
  west += Number(code[5]) * 7.5 / 60 + Number(code[7]) * 45 / 3600;
  let h = 30 / 3600, w = 45 / 3600;
  for (const ch of code.slice(8, 10)) {
    const q = Number(ch) - 1;
    h /= 2; w /= 2;
    west += (q % 2) * w;
    south += Math.floor(q / 2) * h;
  }
  return [west, south, west + w, south + h];
}

function fourthBounds(code) {
  let south = Number(code.slice(0, 2)) * 2 / 3;
  let west = 100 + Number(code.slice(2, 4));
  south += Number(code[4]) * 5 / 60 + Number(code[6]) * 30 / 3600;
  west += Number(code[5]) * 7.5 / 60 + Number(code[7]) * 45 / 3600;
  const q = Number(code[8]) - 1;
  const h = 15 / 3600, w = 22.5 / 3600;
  west += (q % 2) * w;
  south += Math.floor(q / 2) * h;
  return [west, south, west + w, south + h];
}

function bucketIndex(val, breaks) {
  for (let i = breaks.length - 1; i >= 0; i--) {
    if (val >= breaks[i]) return i;
  }
  return 0;
}

function bucketRangeLabel(bi, breaks) {
  const lo = breaks[bi].toLocaleString('ja-JP');
  if (bi === breaks.length - 1) return `${lo} 以上`;
  const hi = (breaks[bi + 1] - 1).toLocaleString('ja-JP');
  return `${lo} 〜 ${hi}`;
}

function prepareLayer(rawRows, modeKey, boundsFn) {
  const cfg = MODES[modeKey];
  const buckets = Array.from({ length: cfg.colors.length }, () => []);
  const index = new Map();
  const primarySet = new Set();
  let total = 0, maxVal = 0, count = 0;

  for (const r of rawRows) {
    const code = r[0];
    const val = r[1];
    const b = boundsFn(code);
    const bi = bucketIndex(val, cfg.breaks);
    const item = {
      code,
      val,
      bi,
      disclosure: r.length > 2 ? r[2] : 0,
      target: r.length > 3 ? r[3] : null,
      aggregated: r.length > 4 ? r[4] : null,
      b
    };
    buckets[bi].push(item);
    const primary = code.slice(0, 4);
    primarySet.add(primary);
    const baseWest = 100 + Number(primary.slice(2, 4));
    const baseSouth = Number(primary.slice(0, 2)) * 2 / 3;
    const ix = Math.round((b[0] - baseWest) / cfg.cellW);
    const iy = Math.round((b[1] - baseSouth) / cfg.cellH);
    index.set(`${primary}:${ix}:${iy}`, item);
    total += val;
    if (val > maxVal) maxVal = val;
    count++;
  }
  return {
    buckets,
    index,
    primaries: [...primarySet].sort(),
    total,
    maxVal,
    count
  };
}

const layers = {
  residents: prepareLayer(source.residents, 'residents', fifthBounds),
  employees: prepareLayer(source.employees, 'employees', fourthBounds)
};
