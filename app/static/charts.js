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

  function shortLabel(x) {
    const s = String(x);
    if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(s)) return s.slice(5, 16).replace(' ', ' ');
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s.slice(5);
    return s.length > 14 ? s.slice(0, 13) + '…' : s;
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
    let max = Math.max(...all);
    if (chart.standard_line && max < chart.standard_line * 1.15 && max > chart.standard_line * 0.4) {
      max = Math.max(max, chart.standard_line);
    }
    max = niceMax(max * 1.05);

    const svg = chart.type === 'hbar' ? hbar(series, max, chart) : chart.type === 'bar' ? vbar(series, max, chart) : line(series, max, chart);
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

  function axes(svg, W, H, pad, max, yLabel) {
    for (let i = 0; i <= 4; i++) {
      const v = (max / 4) * i;
      const y = H - pad.b - ((H - pad.t - pad.b) * i) / 4;
      svg.appendChild(el('line', { x1: pad.l, x2: W - pad.r, y1: y, y2: y, stroke: '#E4DED2' }));
      svg.appendChild(el('text', { x: pad.l - 6, y: y + 4, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C' }, String(Math.round(v * 10) / 10)));
    }
    if (yLabel) svg.appendChild(el('text', { x: pad.l, y: 10, 'font-size': 10, fill: '#7A766C' }, yLabel));
  }

  function stdLine(svg, W, H, pad, max, std) {
    if (!std || std > max) return;
    const y = H - pad.b - ((H - pad.t - pad.b) * std) / max;
    svg.appendChild(el('line', { x1: pad.l, x2: W - pad.r, y1: y, y2: y, stroke: '#4A4740', 'stroke-dasharray': '5 4', 'stroke-width': 1.5 }));
    svg.appendChild(el('text', { x: W - pad.r, y: y - 4, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C' }, 'มาตรฐาน ' + std));
  }

  function line(series, max, chart) {
    const W = 520, H = 240, pad = { l: 36, r: 10, t: 16, b: 34 };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'line chart' });
    axes(svg, W, H, pad, max, chart.y_label);
    const xs = [...new Set(series.flatMap((s) => s.points.map((p) => String(p.x))))].sort();
    const xPos = (x) => pad.l + ((W - pad.l - pad.r) * xs.indexOf(String(x))) / Math.max(1, xs.length - 1);
    const yPos = (v) => H - pad.b - ((H - pad.t - pad.b) * v) / max;
    stdLine(svg, W, H, pad, max, chart.standard_line);
    series.forEach((s, i) => {
      const pts = s.points.slice().sort((a, b) => String(a.x).localeCompare(String(b.x)));
      const d = pts.map((p, j) => `${j ? 'L' : 'M'}${xPos(p.x).toFixed(1)},${yPos(p.y).toFixed(1)}`).join(' ');
      svg.appendChild(el('path', { d, fill: 'none', stroke: PALETTE[i % PALETTE.length], 'stroke-width': 2.2, 'stroke-linejoin': 'round' }));
      if (pts.length <= 40) pts.forEach((p) => {
        const c = el('circle', { cx: xPos(p.x), cy: yPos(p.y), r: 2.6, fill: PALETTE[i % PALETTE.length] });
        c.appendChild(el('title', {}, `${s.name}: ${p.x} → ${p.y}`));
        svg.appendChild(c);
      });
    });
    const step = Math.max(1, Math.ceil(xs.length / 6));
    xs.forEach((x, j) => {
      if (j % step && j !== xs.length - 1) return;
      const anchor = xs.length > 1 && j === 0 ? 'start' : j === xs.length - 1 && xs.length > 1 ? 'end' : 'middle';
      svg.appendChild(el('text', { x: xPos(x), y: H - pad.b + 16, 'text-anchor': anchor, 'font-size': 10, fill: '#7A766C' }, shortLabel(x)));
    });
    return svg;
  }

  function vbar(series, max, chart) {
    const W = 520, H = 240, pad = { l: 36, r: 10, t: 16, b: 46 };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'bar chart' });
    axes(svg, W, H, pad, max, chart.y_label);
    const xs = [...new Set(series.flatMap((s) => s.points.map((p) => String(p.x))))];
    const groupW = (W - pad.l - pad.r) / xs.length;
    const barW = Math.min(28, (groupW * 0.8) / series.length);
    series.forEach((s, i) => s.points.forEach((p) => {
      const gx = pad.l + groupW * xs.indexOf(String(p.x)) + (groupW - barW * series.length) / 2 + barW * i;
      const h = ((H - pad.t - pad.b) * p.y) / max;
      const r = el('rect', { x: gx, y: H - pad.b - h, width: barW - 1, height: Math.max(1, h), rx: 3, fill: PALETTE[i % PALETTE.length] });
      r.appendChild(el('title', {}, `${p.x}: ${p.y}`));
      svg.appendChild(r);
    }));
    stdLine(svg, W, H, pad, max, chart.standard_line);
    const step = Math.max(1, Math.ceil(xs.length / 10));
    xs.forEach((x, j) => {
      if (j % step) return;
      const tx = pad.l + groupW * j + groupW / 2;
      svg.appendChild(el('text', { x: tx, y: H - pad.b + 14, 'text-anchor': 'end', 'font-size': 10, fill: '#7A766C', transform: `rotate(-30 ${tx} ${H - pad.b + 14})` }, shortLabel(x)));
    });
    return svg;
  }

  function hbar(series, max, chart) {
    const s = series[0];
    const rows = s.points.slice(0, 20);
    const W = 520, rowH = 22, pad = { l: 120, r: 46, t: 8, b: 8 };
    const H = pad.t + pad.b + rows.length * rowH;
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': chart.title || 'bar chart' });
    const xw = W - pad.l - pad.r;
    rows.forEach((p, j) => {
      const y = pad.t + j * rowH;
      svg.appendChild(el('text', { x: pad.l - 8, y: y + 15, 'text-anchor': 'end', 'font-size': 11, fill: '#1E1D1A' }, shortLabel(p.x)));
      const w = (xw * p.y) / max;
      const color = p.y > 75 ? '#B5503F' : p.y > 37.5 ? '#D2884A' : p.y > 25 ? '#D6B45A' : p.y > 15 ? '#8DAF7A' : '#6F9FC8';
      svg.appendChild(el('rect', { x: pad.l, y: y + 4, width: Math.max(1, w), height: rowH - 8, rx: 3, fill: chart.standard_line ? color : PALETTE[0] }));
      svg.appendChild(el('text', { x: pad.l + w + 6, y: y + 15, 'font-size': 11, fill: '#4A4740', 'font-family': 'IBM Plex Mono, monospace' }, String(p.y)));
    });
    if (chart.standard_line && chart.standard_line <= max) {
      const x = pad.l + (xw * chart.standard_line) / max;
      svg.appendChild(el('line', { x1: x, x2: x, y1: pad.t, y2: H - pad.b, stroke: '#4A4740', 'stroke-dasharray': '4 4', 'stroke-width': 1.2 }));
    }
    return svg;
  }

  window.PMCharts = { render };
})();
