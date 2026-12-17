// Minimal SVG charts for chat answers (line, bar, hbar). Data always comes from the server's
// stored SQL result, never from model text. All labels are set via textContent (no HTML injection).
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const PALETTE = ['#2F4A3A', '#D2884A', '#6F9FC8', '#8C6A9E', '#B5503F', '#8DAF7A', '#7A766C', '#D6B45A'];

  function el(tag, attrs, text) {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function niceMax(v) {
    if (v <= 0) return 10;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  // y range [lo, hi] with tick values. It always includes 0, so negative values (e.g. model minus
  // measured) stay on the chart and bars grow from the zero line.
  function yRange(values, std) {
    let max = Math.max(0, ...values);
    const min = Math.min(0, ...values);
    if (std && max < std * 1.15 && max > std * 0.4) max = Math.max(max, std);
    if (min === 0) {
      const hi = niceMax(max * 1.05);
      return { lo: 0, hi, ticks: [0, 1, 2, 3, 4].map((i) => (hi / 4) * i) };
    }
    const step = niceMax((max * 1.05 - min * 1.05) / 4);
    const lo = Math.floor((min * 1.05) / step) * step;
    const hi = Math.max(step, Math.ceil((max * 1.05) / step) * step);
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v * 1000) / 1000);
    return { lo, hi, ticks };
  }

  function shortLabel(x) {
    const s = String(x);
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(s)) return s.slice(5, 16);
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s.slice(5);
    return s.length > 14 ? s.slice(0, 13) + '…' : s;
  }

  const DATE_RE = /^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$/;
  const toTime = (x) => Date.parse(String(x).replace(' ', 'T') + (String(x).length === 10 ? 'T00:00:00Z' : 'Z'));
  const isNum = (x) => typeof x === 'number' || (typeof x === 'string' && x.trim() !== '' && !isNaN(Number(x)));

  // How the x values are laid out: dates on a time scale, numbers on a numeric scale, anything else
  // as categories in the order the server returned them (that order is the SQL ORDER BY).
  function xScale(series) {
    const raw = series.flatMap((s) => s.points.map((p) => p.x));
    if (raw.length && raw.every((x) => DATE_RE.test(String(x)))) return { kind: 'time', value: toTime };
    if (raw.length && raw.every(isNum)) return { kind: 'number', value: Number };
    const order = [];
    raw.forEach((x) => { if (!order.includes(String(x))) order.push(String(x)); });
    return { kind: 'category', value: (x) => order.indexOf(String(x)), order };
  }

  // Split sorted points where the step is much larger than the usual one, so missing days or hours
  // show as a break in the line instead of a straight segment across the gap.
  function segments(pts, value) {
    if (pts.length < 3) return [pts];
    const steps = pts.slice(1).map((p, i) => value(p.x) - value(pts[i].x)).filter((d) => d > 0).sort((a, b) => a - b);
    const usual = steps.length ? steps[0] : 0;
    const out = [[pts[0]]];
    for (let i = 1; i < pts.length; i++) {
      if (usual && value(pts[i].x) - value(pts[i - 1].x) > usual * 1.5) out.push([]);
      out[out.length - 1].push(pts[i]);
    }
    return out;
  }

  function render(chart) {
    const box = document.createElement('div');
    box.className = 'chart-box';
    if (chart.title) {
      const t = document.createElement('div');
      t.className = 'chart-title';
      t.textContent = chart.title;
      box.appendChild(t);
    }
    const series = chart.series || [];
    const all = series.flatMap((s) => s.points.map((p) => Number(p.y))).filter((v) => !isNaN(v));
    if (!all.length) return box;
    const range = yRange(all, chart.standard_line);

    const svg = chart.type === 'hbar' ? hbar(series, range, chart) : chart.type === 'bar' ? vbar(series, range, chart) : line(series, range, chart);
    box.appendChild(svg);
    if (series.length > 1) {
      const lg = document.createElement('div');
      lg.className = 'chart-legend';
      series.forEach((s, i) => {
        const span = document.createElement('span');
        const sw = document.createElement('i');
        sw.style.background = PALETTE[i % PALETTE.length];
        span.appendChild(sw);
        span.appendChild(document.createTextNode(s.name));
        lg.appendChild(span);
      });
      box.appendChild(lg);
    }
    return box;
  }

  function axes(svg, W, H, pad, range, yLabel) {
    const yPos = yPosFor(H, pad, range);
    for (const v of range.ticks) {
      const y = yPos(v);
      svg.appendChild(el('line', { x1: pad.l, x2: W - pad.r, y1: y, y2: y, stroke: v === 0 && range.lo < 0 ? '#B9B2A4' : '#E4DED2' }));
      svg.appendChild(el('text', { x: pad.l - 6, y: y + 4, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C' }, String(Math.round(v * 10) / 10)));
    }
    if (yLabel) svg.appendChild(el('text', { x: pad.l, y: 10, 'font-size': 10, fill: '#7A766C' }, yLabel));
  }

  const yPosFor = (H, pad, range) => (v) => H - pad.b - ((H - pad.t - pad.b) * (v - range.lo)) / (range.hi - range.lo);

  function stdLine(svg, W, H, pad, range, std) {
    if (!std || std > range.hi) return;
    const y = yPosFor(H, pad, range)(std);
    svg.appendChild(el('line', { x1: pad.l, x2: W - pad.r, y1: y, y2: y, stroke: '#4A4740', 'stroke-dasharray': '5 4', 'stroke-width': 1.5 }));
    svg.appendChild(el('text', { x: W - pad.r, y: y - 4, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C' }, 'มาตรฐาน ' + std));
  }

  function line(series, range, chart) {
    const W = 520, H = 240, pad = { l: 36, r: 10, t: 16, b: 34 };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'line chart' });
    axes(svg, W, H, pad, range, chart.y_label);
    const sc = xScale(series);
    const vals = series.flatMap((s) => s.points.map((p) => sc.value(p.x)));
    const x0 = Math.min(...vals), x1 = Math.max(...vals);
    const xPos = (x) => pad.l + (W - pad.l - pad.r) * (x1 > x0 ? (sc.value(x) - x0) / (x1 - x0) : 0.5);
    const yPos = yPosFor(H, pad, range);
    stdLine(svg, W, H, pad, range, chart.standard_line);
    series.forEach((s, i) => {
      const pts = s.points.slice();
      if (sc.kind !== 'category') pts.sort((a, b) => sc.value(a.x) - sc.value(b.x));
      const parts = sc.kind === 'category' ? [pts] : segments(pts, sc.value);
      const d = parts.filter((seg) => seg.length)
        .map((seg) => seg.map((p, j) => `${j ? 'L' : 'M'}${xPos(p.x).toFixed(1)},${yPos(p.y).toFixed(1)}`).join(' ')).join(' ');
      svg.appendChild(el('path', { d, fill: 'none', stroke: PALETTE[i % PALETTE.length], 'stroke-width': 2.2, 'stroke-linejoin': 'round' }));
      // Always mark points that stand alone between gaps, otherwise they would be invisible.
      pts.forEach((p) => {
        const alone = parts.some((seg) => seg.length === 1 && seg[0] === p);
        if (pts.length > 40 && !alone) return;
        const c = el('circle', { cx: xPos(p.x), cy: yPos(p.y), r: 2.6, fill: PALETTE[i % PALETTE.length] });
        c.appendChild(el('title', {}, `${s.name}: ${p.x} → ${p.y}`));
        svg.appendChild(c);
      });
    });
    // x labels: data values spread evenly in order (sorted for time/number scales).
    const xs = [];
    series.forEach((s) => s.points.forEach((p) => { if (!xs.some((x) => String(x) === String(p.x))) xs.push(p.x); }));
    if (sc.kind !== 'category') xs.sort((a, b) => sc.value(a) - sc.value(b));
    const step = Math.max(1, Math.ceil(xs.length / 6));
    xs.forEach((x, j) => {
      if (j % step && j !== xs.length - 1) return;
      const anchor = xs.length > 1 && j === 0 ? 'start' : j === xs.length - 1 && xs.length > 1 ? 'end' : 'middle';
      svg.appendChild(el('text', { x: xPos(x), y: H - pad.b + 16, 'text-anchor': anchor, 'font-size': 10, fill: '#7A766C' }, shortLabel(x)));
    });
    return svg;
  }

  function vbar(series, range, chart) {
    const W = 520, H = 240, pad = { l: 36, r: 10, t: 16, b: 46 };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'bar chart' });
    axes(svg, W, H, pad, range, chart.y_label);
    const xs = [...new Set(series.flatMap((s) => s.points.map((p) => String(p.x))))];
    const groupW = (W - pad.l - pad.r) / xs.length;
    const barW = Math.min(28, (groupW * 0.8) / series.length);
    const yPos = yPosFor(H, pad, range);
    const base = yPos(0);
    series.forEach((s, i) => s.points.forEach((p) => {
      const gx = pad.l + groupW * xs.indexOf(String(p.x)) + (groupW - barW * series.length) / 2 + barW * i;
      const top = Math.min(base, yPos(p.y));
      const h = Math.abs(yPos(p.y) - base);
      const r = el('rect', { x: gx, y: top, width: barW - 1, height: Math.max(1, h), rx: 3, fill: PALETTE[i % PALETTE.length] });
      r.appendChild(el('title', {}, `${series.length > 1 ? s.name + ' · ' : ''}${p.x}: ${p.y}`));
      svg.appendChild(r);
    }));
    stdLine(svg, W, H, pad, range, chart.standard_line);
    const step = Math.max(1, Math.ceil(xs.length / 10));
    xs.forEach((x, j) => {
      if (j % step) return;
      const tx = pad.l + groupW * j + groupW / 2;
      svg.appendChild(el('text', { x: tx, y: H - pad.b + 14, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C', transform: `rotate(-30 ${tx} ${H - pad.b + 14})` }, shortLabel(x)));
    });
    return svg;
  }

  // Horizontal bars, one row per x value (server order). With a series column every series gets its
  // own bar in each row, in the legend's colours.
  function hbar(series, range, chart) {
    const xs = [];
    series.forEach((s) => s.points.forEach((p) => { if (!xs.includes(String(p.x))) xs.push(String(p.x)); }));
    const rows = xs.slice(0, 20);
    const multi = series.length > 1;
    const barH = multi ? Math.max(6, Math.floor(14 / series.length)) : 14;
    const rowH = multi ? barH * series.length + 8 : 22;
    const W = 520, pad = { l: 120, r: 46, t: 8, b: 8 };
    const H = pad.t + pad.b + rows.length * rowH;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'bar chart' });
    const xw = W - pad.l - pad.r;
    const xPos = (v) => pad.l + (xw * (v - range.lo)) / (range.hi - range.lo);
    const zero = xPos(0);
    rows.forEach((x, j) => {
      const y = pad.t + j * rowH;
      svg.appendChild(el('text', { x: pad.l - 8, y: y + rowH / 2 + 4, 'text-anchor': 'end', 'font-size': 11, fill: '#1E1D1A' }, shortLabel(x)));
      series.forEach((s, i) => {
        const p = s.points.find((q) => String(q.x) === x);
        if (!p) return;
        const by = multi ? y + 4 + i * barH : y + 4;
        const left = Math.min(zero, xPos(p.y));
        const w = Math.abs(xPos(p.y) - zero);
        const color = multi || !chart.standard_line ? PALETTE[i % PALETTE.length]
          : p.y > 75 ? '#B5503F' : p.y > 37.5 ? '#D2884A' : p.y > 25 ? '#D6B45A' : p.y > 15 ? '#8DAF7A' : '#6F9FC8';
        const r = el('rect', { x: left, y: by, width: Math.max(1, w), height: (multi ? barH : rowH) - (multi ? 1 : 8), rx: 3, fill: color });
        r.appendChild(el('title', {}, `${multi ? s.name + ' · ' : ''}${x}: ${p.y}`));
        svg.appendChild(r);
        const tx = p.y < 0 ? left - 4 : left + w + 6;
        svg.appendChild(el('text', { x: tx, y: by + (multi ? barH - 1 : 11), 'text-anchor': p.y < 0 ? 'end' : 'start', 'font-size': multi ? 9 : 11, fill: '#4A4740', 'font-family': 'IBM Plex Mono, monospace' }, String(p.y)));
      });
    });
    if (range.lo < 0) svg.appendChild(el('line', { x1: zero, x2: zero, y1: pad.t, y2: H - pad.b, stroke: '#B9B2A4' }));
    if (chart.standard_line && chart.standard_line <= range.hi) {
      const x = xPos(chart.standard_line);
      svg.appendChild(el('line', { x1: x, x2: x, y1: pad.t, y2: H - pad.b, stroke: '#4A4740', 'stroke-dasharray': '4 4', 'stroke-width': 1.2 }));
    }
    return svg;
  }

  // Exposed for tests (node) as well as the page.
  window.PMCharts = { render, xScale, segments, yRange };
})();
