// Small pure helpers for the chat, kept out of app.js so they can be tested with node.
(function () {
  const MAX_TURNS = 8; // the server accepts up to 8 history turns
  const MAX_CHARS = 2000; // the agent keeps 2000 characters per turn; the server rejects more than 4000

  // History to send with the next question: the newest turns, each cut to what the server keeps, so a
  // long answer can never make every follow-up fail validation.
  function historyForRequest(history) {
    return (history || []).slice(-MAX_TURNS).map((t) => ({ role: t.role, content: String(t.content || '').slice(0, MAX_CHARS) }));
  }

  // FastAPI errors: `detail` is a string for our own HTTPExceptions and a list of {loc, msg} for 422s.
  function errorText(status, body) {
    const d = body && body.detail;
    if (typeof d === 'string' && d) return d;
    if (Array.isArray(d) && d.length) {
      const parts = d.map((e) => {
        const where = Array.isArray(e.loc) ? e.loc.filter((p) => p !== 'body').join('.') : '';
        return (where ? where + ': ' : '') + (e.msg || JSON.stringify(e));
      });
      return `คำขอไม่ถูกต้อง (${status}): ${parts.join('; ')}`;
    }
    return `HTTP ${status}`;
  }

  window.PMChatUtil = { historyForRequest, errorText, MAX_TURNS, MAX_CHARS };
})();
