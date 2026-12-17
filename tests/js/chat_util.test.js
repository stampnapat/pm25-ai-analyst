// node tests/js/chat_util.test.js [print-history]  (run by tests/test_frontend.py)
const { load, check } = require('./dom_stub');
load('chat-util.js');
const { historyForRequest, errorText } = window.PMChatUtil;

const long = 'ก'.repeat(5000);
const hist = [];
for (let i = 0; i < 6; i++) hist.push({ role: 'user', content: 'q' + i }, { role: 'assistant', content: long });
if (process.argv[2] === 'print-history') {
  process.stdout.write(JSON.stringify(historyForRequest(hist)));
} else {
  const out = historyForRequest(hist);
  check('keeps the newest 8 turns', out.length === 8 && out[0].content === 'q2', out.map((t) => t.content.length));
  check('every turn within the server limit', out.every((t) => t.content.length <= 2000));
  check('422 list detail is readable', errorText(422, { detail: [{ loc: ['body', 'history', 1, 'content'], msg: 'String should have at most 4000 characters' }] })
    === 'คำขอไม่ถูกต้อง (422): history.1.content: String should have at most 4000 characters');
  check('string detail passes through', errorText(429, { detail: 'ถามถี่เกินไป' }) === 'ถามถี่เกินไป');
  check('no body', errorText(502, {}) === 'HTTP 502');
  check('never [object Object]', !errorText(422, { detail: [{}] }).includes('[object Object]'));
}
