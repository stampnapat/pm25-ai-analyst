// Just enough DOM for app/static/charts.js and chat-util.js to run under node.
const fs = require('fs');
const path = require('path');

function node(tag) {
  return { tag, attrs: {}, children: [], style: {}, setAttribute(k, v) { this.attrs[k] = v; },
    appendChild(c) { this.children.push(c); return c; } };
}
global.document = { createElementNS: (_, t) => node(t), createElement: (t) => node(t), createTextNode: (s) => ({ tag: '#text', s }) };
global.window = {};

function load(name) {
  eval(fs.readFileSync(path.join(__dirname, '..', '..', 'app', 'static', name), 'utf8')); // eslint-disable-line no-eval
}
const find = (n, tag, out = []) => { if (n.tag === tag) out.push(n); (n.children || []).forEach((c) => find(c, tag, out)); return out; };

let failed = 0;
function check(name, cond, detail) {
  if (!cond) { failed++; console.log(`FAIL ${name}${detail !== undefined ? ': ' + JSON.stringify(detail) : ''}`); } else console.log(`ok   ${name}`);
}
process.on('exit', () => { if (failed) process.exitCode = 1; });

module.exports = { load, find, check };
