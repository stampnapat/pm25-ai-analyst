// node tests/js/charts.test.js  (run by tests/test_frontend.py)
const { load, find, check } = require('./dom_stub');
load('charts.js');
const { render } = window.PMCharts;
const H = 240, TOP = 16, BOTTOM = H - 34; // line chart plot area
const svgOf = (chart) => find(render(chart), 'svg')[0];
const moves = (d) => (d.match(/M/g) || []).length;
const coords = (d) => d.split(/[ML ]+/).filter(Boolean).map((p) => p.split(',').map(Number));

// numeric x (hour of day) is placed by value, not sorted as strings (0,10,12,2,20,9)
{
  const pts = [0, 1, 2, 9, 10, 11, 12, 20].map((h) => ({ x: h, y: 10 + h }));
  const svg = svgOf({ type: 'line', title: 'h', standard_line: null, series: [{ name: 'v', points: pts }] });
  const xs = coords(find(svg, 'path')[0].attrs.d).map((c) => c[0]);
  check('numeric x increases with value', xs.every((x, i) => !i || x > xs[i - 1]), xs);
  const w = (xs[xs.length - 1] - xs[0]) / 20;
  check('numeric x is proportional (hour 9 at 9/20)', Math.abs(xs[3] - (xs[0] + 9 * w)) < 0.5, xs);
  check('missing hours 3-8 break the line', moves(find(svg, 'path')[0].attrs.d) === 3);
}

// categories keep the server row order (the SQL ORDER BY)
{
  const pts = [{ x: 'ค', y: 3 }, { x: 'ก', y: 1 }, { x: 'ข', y: 2 }];
  const svg = svgOf({ type: 'line', title: 'c', standard_line: null, series: [{ name: 'v', points: pts }] });
  const labels = find(svg, 'text').filter((t) => t.attrs.y === BOTTOM + 16).map((t) => t.textContent);
  check('category order kept', labels.join(',') === 'ค,ก,ข', labels);
}

// dates are on a time scale: a 10-day gap is wide and breaks the line, even when rows come newest first
{
  const days = ['2026-12-15', '2026-12-14', '2026-12-13', '2026-12-03', '2026-12-02', '2026-12-01'];
  const pts = days.map((x, i) => ({ x, y: 20 + i }));
  const svg = svgOf({ type: 'line', title: 'd', standard_line: 37.5, series: [{ name: 'v', points: pts }] });
  const d = find(svg, 'path')[0].attrs.d;
  check('date gap breaks the line', moves(d) === 2, d);
  const cx = Object.fromEntries(find(svg, 'circle').map((c) => [c.children[0].textContent.split(': ')[1].split(' ')[0], c.attrs.cx]));
  const day = cx['2026-12-02'] - cx['2026-12-01'];
  check('dates sorted oldest first', cx['2026-12-01'] < cx['2026-12-15'], cx);
  check('10-day gap is ~10 day-widths', Math.abs((cx['2026-12-13'] - cx['2026-12-03']) / day - 10) < 0.01, cx);
}

// negative values stay inside the plot; bars grow from the zero line
{
  const svg = svgOf({ type: 'bar', title: 'bias', standard_line: null,
    series: [{ name: 'diff', points: [{ x: 'A', y: -12 }, { x: 'B', y: -3 }, { x: 'C', y: 4 }] }] });
  const rects = find(svg, 'rect').map((r) => ({ y: r.attrs.y, h: r.attrs.height }));
  const inside = rects.every((r) => r.y >= TOP - 0.01 && r.y + r.h <= H - 46 + 0.01);
  check('negative bars inside plot', inside, rects);
  check('negative and positive bars meet at zero', Math.abs(rects[0].y - (rects[2].y + rects[2].h)) < 0.01, rects);
  const ticks = find(svg, 'text').filter((t) => t.attrs['text-anchor'] === 'end' && t.attrs.x === 30).map((t) => Number(t.textContent));
  check('y axis starts at or below the lowest value', Math.min(...ticks) <= -12 && ticks.includes(0), ticks);

  const line = svgOf({ type: 'line', title: 'neg', standard_line: 37.5,
    series: [{ name: 'd', points: [{ x: '2026-12-01', y: -20 }, { x: '2026-12-02', y: -5 }] }] });
  const ys = coords(find(line, 'path')[0].attrs.d).map((c) => c[1]);
  check('all-negative line inside plot', ys.every((y) => y >= TOP && y <= BOTTOM), ys);
}

// hbar with a series column draws every series (the legend lists them all)
{
  const box = render({ type: 'hbar', title: 'two', standard_line: 37.5,
    series: [{ name: 'กรุงเทพฯ', points: [{ x: 'd1', y: 30 }, { x: 'd2', y: 35 }] },
      { name: 'เชียงใหม่', points: [{ x: 'd1', y: 60 }, { x: 'd2', y: 55 }] }] });
  check('hbar draws all series', find(box, 'rect').length === 4, find(box, 'rect').length);
  check('legend lists all series', find(box, 'span').length === 2);
  const one = render({ type: 'hbar', title: 'one', standard_line: 37.5, series: [{ name: 'v', points: [{ x: 'a', y: 80 }, { x: 'b', y: -5 }] }] });
  const r = find(one, 'rect');
  check('hbar negative bar left of zero', r[1].attrs.x + r[1].attrs.width <= r[0].attrs.x + 0.01, r.map((q) => q.attrs));
}
