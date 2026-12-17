// PM2.5 Analyst front end: dashboard rendering + streaming chat. No framework; all model text
// is inserted with textContent so answers cannot inject HTML.
(function () {
  const $ = (id) => document.getElementById(id);
  const state = { province: 'กรุงเทพฯ', provinces: [], config: null, history: [], busy: false };

  const store = {
    get(k) { return sessionStorage.getItem(k) ?? localStorage.getItem(k); },
    set(k, v, remember) {
      localStorage.removeItem(k); sessionStorage.removeItem(k);
      if (v) (remember ? localStorage : sessionStorage).setItem(k, v);
    },
  };
  const settings = () => ({
    provider: localStorage.getItem('pm25.provider') || 'gemini',
    model: localStorage.getItem('pm25.model') || '',
  });
  const keyFor = (p) => store.get('pm25.key.' + p) || '';
  // Muted versions of the PCD band colours (same order as the bands: ดีมาก … มีผลกระทบ).
  const TONE = ['#6F9FC8', '#8DAF7A', '#D6B45A', '#D2884A', '#B5503F'];
  const tone = (lvl) => TONE[Math.min(5, Math.max(1, lvl || 1)) - 1];
  const levelOf = (v) => (v > 75 ? 5 : v > 37.5 ? 4 : v > 25 ? 3 : v > 15 ? 2 : 1);

  // ------------------------------------------------------------- dashboard
  async function getJSON(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${r.status} ${url}`);
    return r.json();
  }

  function fmtTime(ts) {
    if (!ts) return '';
    const [d, t] = String(ts).split(' ');
    const [y, m, day] = d.split('-');
    return `${Number(day)}/${Number(m)}/${Number(y) + 543 - 2500} ${t.slice(0, 5)} น.`;
  }

  const fmt1 = (v) => Number(v).toFixed(1);

  function renderHero(p) {
    $('hero-place').textContent = p.province_th;
    $('trend-title').textContent = `ค่ารายชั่วโมง ${p.province_th}`;
    if (p.status === 'no_recent_data') {
      // no reading within 3 h of the latest data: say so instead of showing another province
      $('hero-pill').textContent = 'ไม่มีข้อมูลล่าสุด';
      $('hero-num').textContent = '–';
      $('hero-label').textContent = p.last_measured_at
        ? `สถานีในจังหวัดนี้ไม่ได้รายงานค่า · ค่าล่าสุดเมื่อ ${fmtTime(p.last_measured_at)}`
        : 'สถานีในจังหวัดนี้ไม่ได้รายงานค่า';
      $('hero-advice').textContent = '';
      $('hero-delta').textContent = '';
      $('bars').replaceChildren();
      $('bar-labels').replaceChildren();
      return;
    }
    document.body.dataset.level = p.level.level;
    $('hero-pill').textContent = p.level.name;
    $('hero-num').textContent = fmt1(p.avg_24h);
    $('hero-label').textContent = p.status === 'partial'
      ? `ค่าเฉลี่ยจากข้อมูล ${p.hours_with_data} จาก 24 ชั่วโมง (ไม่ครบ) · ${p.n_stations} สถานี`
      : `ค่าเฉลี่ย 24 ชั่วโมง · ${p.n_stations} สถานี`;
    $('hero-advice').textContent = p.level.advice;
    if (p.delta === null || p.delta === undefined) {
      $('hero-delta').textContent = '';
    } else {
      const dir = p.delta > 0 ? 'สูงขึ้น' : p.delta < 0 ? 'ลดลง' : 'เท่าเดิม';
      $('hero-delta').textContent = `${dir} ${fmt1(Math.abs(p.delta))} µg/m³ เมื่อเทียบกับ 24 ชั่วโมงก่อนหน้า (${fmt1(p.avg_prev_24h)} µg/m³)`;
    }

    const bars = $('bars');
    bars.replaceChildren();
    const vals = p.hourly.map((h) => h.pm25).filter((v) => v !== null);
    const max = Math.max(50, ...vals) * 1.15;
    const std = document.createElement('div');
    std.className = 'std';
    std.style.bottom = `${(37.5 / max) * 220}px`;
    bars.appendChild(std);
    p.hourly.forEach((h) => {
      const b = document.createElement('div');
      b.className = 'bar' + (h.pm25 === null ? ' empty' : '');
      if (h.pm25 !== null) {
        b.style.height = `${Math.max(2, (h.pm25 / max) * 220)}px`;
        b.style.background = tone(levelOf(h.pm25));
      }
      b.title = `${h.hour.slice(11, 16)} · ${h.pm25 === null ? 'ไม่มีข้อมูล' : fmt1(h.pm25) + ' µg/m³'} · ${h.n_stations} สถานี`;
      bars.appendChild(b);
    });
    const labels = $('bar-labels');
    labels.replaceChildren();
    [0, 6, 12, 18, 23].forEach((i) => {
      const s = document.createElement('span');
      s.textContent = p.hourly[i] ? p.hourly[i].hour.slice(11, 16) : '';
      labels.appendChild(s);
    });
  }

  function renderRanking(rows) {
    const body = $('rank-body');
    body.replaceChildren();
    rows.forEach((r) => {
      const tr = document.createElement('tr');
      if (r.province_th === state.province) tr.className = 'active';
      const td = (cls, text) => { const c = document.createElement('td'); c.className = cls; if (text !== undefined) c.textContent = text; return c; };
      tr.appendChild(td('rank-n', r.rank));
      const name = td('rank-name', r.province_th);
      const small = document.createElement('small');
      small.textContent = `${r.n_stations} สถานี`;
      name.appendChild(small);
      tr.appendChild(name);
      tr.appendChild(td('rank-v', fmt1(r.pm25)));
      const barTd = td('rank-bar');
      const track = document.createElement('div'); track.className = 'track';
      const fill = document.createElement('div');
      fill.style.width = `${Math.min(100, Math.round((r.pm25 / 90) * 100))}%`;
      fill.style.background = tone(r.level.level);
      fill.title = r.level.name;
      track.appendChild(fill); barTd.appendChild(track); tr.appendChild(barTd);
      tr.appendChild(td('rank-d', r.delta === null ? '–' : (r.delta > 0 ? '+' : r.delta < 0 ? '−' : '') + fmt1(Math.abs(r.delta))));
      tr.addEventListener('click', () => selectProvince(r.province_th));
      body.appendChild(tr);
    });
  }

  function renderLegend(items) {
    const lg = $('legend');
    lg.replaceChildren();
    items.forEach((l, idx) => {
      const s = document.createElement('span');
      const i = document.createElement('i'); i.style.background = TONE[idx] || l.color;
      s.appendChild(i); s.appendChild(document.createTextNode(l.name));
      lg.appendChild(s);
    });
  }

  function renderBrief(brief) {
    if (!brief || !brief.text) { $('brief').hidden = true; return; }
    $('brief').hidden = false;
    $('brief-text').textContent = brief.text;
    $('brief-meta').textContent = `${fmtTime(brief.as_of)} · เขียนโดย ${brief.model || 'AI'}`;
  }

  async function loadDashboard() {
    try {
      const d = await getJSON('/api/dashboard?province=' + encodeURIComponent(state.province));
      if (d.province) { state.province = d.province.province_th; renderHero(d.province); }
      renderRanking(d.ranking);
      renderLegend(d.legend);
      renderBrief(d.brief);
      $('updated').textContent = `ข้อมูลล่าสุด ${fmtTime(d.meta.latest_measured_at)}`.toUpperCase();
      renderChips();
      state.retry = 0;
    } catch (e) {
      // e.g. the server just woke up and is still fetching the data: retry quickly instead of waiting 10 min
      state.retry = (state.retry || 0) + 1;
      $('updated').textContent = state.retry < 12 ? 'กำลังเตรียมข้อมูล…' : 'โหลดข้อมูลไม่สำเร็จ ลองรีเฟรชหน้า';
      if (state.retry < 12) setTimeout(loadDashboard, 4000);
    }
  }

  function selectProvince(name) {
    state.province = name;
    $('prov').value = '';
    history.replaceState(null, '', '?p=' + encodeURIComponent(name));
    loadDashboard();
    if (window.scrollY > window.innerHeight * 0.5) $('top').scrollIntoView({ behavior: 'smooth' });
  }

  // ------------------------------------------------------------- chat
  const CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#2F4A3A" stroke-width="2.5" aria-hidden="true"><path d="M5 12l5 5L20 7"/></svg>';
  const CROSS = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#8A2E22" stroke-width="2.5" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';

  function renderChips() {
    const p = state.province;
    const chips = [
      `ทำไมฝุ่น${p}ตอนนี้ถึงเป็นแบบนี้?`,
      `พรุ่งนี้ฝุ่น${p}จะลดไหม?`,
      'เทียบเชียงใหม่กับกรุงเทพ 7 วันล่าสุด',
      'มาตรฐาน 37.5 ต่างจาก WHO ยังไง?',
    ];
    const box = $('chips');
    box.replaceChildren();
    chips.forEach((q) => {
      const b = document.createElement('button');
      b.type = 'button'; b.textContent = q;
      b.addEventListener('click', () => ask(q));
      box.appendChild(b);
    });
  }

  function addBubble(cls, text) {
    const div = document.createElement('div');
    div.className = 'bubble ' + cls;
    if (text !== undefined) div.textContent = text;
    $('messages').appendChild(div);
    scroll();
    return div;
  }
  // Keep the newest part of the conversation in view, above the sticky follow-up box.
  const scroll = () => {
    const last = $('messages').lastElementChild;
    if (!last) return;
    const box = last.getBoundingClientRect();
    const limit = window.innerHeight - $('ask-form').offsetHeight - 16;
    if (box.bottom > limit) window.scrollBy({ top: box.bottom - limit, behavior: 'smooth' });
  };
  function openConversation() {
    const sec = $('conversation');
    if (sec.hidden) {
      sec.hidden = false;
      sec.scrollIntoView({ behavior: 'smooth' });
    }
  }

  // Safe mini-markdown: paragraphs, "- " bullets, **bold**. Builds DOM nodes only.
  function renderText(container, text) {
    const lines = String(text || '').split('\n');
    let ul = null;
    const inline = (parent, s) => {
      s.split(/(\*\*[^*]+\*\*)/g).forEach((part) => {
        if (/^\*\*[^*]+\*\*$/.test(part)) { const b = document.createElement('strong'); b.textContent = part.slice(2, -2); parent.appendChild(b); }
        else if (part) parent.appendChild(document.createTextNode(part));
      });
    };
    lines.forEach((raw) => {
      const line = raw.trim();
      if (!line) { ul = null; return; }
      const m = line.match(/^[-*•]\s+(.*)$/);
      if (m) {
        if (!ul) { ul = document.createElement('ul'); container.appendChild(ul); }
        const li = document.createElement('li'); inline(li, m[1]); ul.appendChild(li);
      } else {
        ul = null;
        const p = document.createElement('p'); inline(p, line.replace(/^#+\s*/, '')); container.appendChild(p);
      }
    });
  }

  function stepLine(stepsBox, name, args) {
    const row = document.createElement('span');
    row.className = 'step';
    const icon = document.createElement('span'); icon.className = 'spin';
    const label = document.createElement('span');
    label.textContent = args ? `${name}(${args.length > 90 ? args.slice(0, 90) + '…' : args})` : `${name}()`;
    row.appendChild(icon); row.appendChild(label);
    stepsBox.appendChild(row);
    scroll();
    return { row, icon, label };
  }

  function finishStep(step, ok, summary) {
    const holder = document.createElement('span');
    holder.innerHTML = ok ? CHECK : CROSS; // static trusted SVG
    step.icon.replaceWith(holder.firstChild);
    if (!ok) step.row.classList.add('fail');
    step.label.textContent += ` → ${summary}`;
  }

  function renderAnswer(ev) {
    const b = addBubble('bot');
    renderText(b, ev.text || '(ไม่มีคำตอบ)');
    (ev.charts || []).forEach((c) => b.appendChild(window.PMCharts.render(c)));
    if (ev.sources && ev.sources.length) {
      const s = document.createElement('div'); s.className = 'sources';
      ev.sources.forEach((src) => {
        const a = document.createElement('a');
        a.textContent = src.label;
        if (/^https?:\/\//.test(src.url || '')) { a.href = src.url; a.target = '_blank'; a.rel = 'noopener'; }
        s.appendChild(a);
      });
      b.appendChild(s);
    }
    const okSql = (ev.sql || []).filter((q) => !q.error);
    if (okSql.length) {
      const d = document.createElement('details'); d.className = 'sql';
      const sum = document.createElement('summary'); sum.textContent = `ดู SQL (${okSql.length})`;
      d.appendChild(sum);
      okSql.forEach((q) => { const pre = document.createElement('pre'); pre.textContent = `-- ${q.result_id}: ${q.rows} rows\n${q.sql}`; d.appendChild(pre); });
      b.appendChild(d);
    }
    const meta = document.createElement('div'); meta.className = 'meta-line';
    const u = ev.usage || {};
    meta.textContent = `${(ev.latency_ms / 1000).toFixed(1)}s · in ${u.input_tokens || 0} / out ${u.output_tokens || 0} tok` +
      (u.cache_read_tokens ? ` · cache ${u.cache_read_tokens}` : '') + ` · ${ev.trace_id}`;
    b.appendChild(meta);
    scroll();
  }

  async function ask(question) {
    question = (question || '').trim();
    if (!question || state.busy) return;
    const s = settings();
    const key = keyFor(s.provider);
    const serverKey = state.config && state.config.server_key_provider === s.provider;
    if (!key && !serverKey) {
      state.pending = question;
      $('open-settings').classList.add('attention');
      openSettings('ใส่ API key ก่อน แล้วคำถามของคุณจะถูกส่งให้ทันที');
      return;
    }
    openConversation();
    state.busy = true; $('send').disabled = true; $('ask').value = ''; $('hero-ask').value = '';
    addBubble('user', question);
    const stepsBox = document.createElement('div'); stepsBox.className = 'steps';
    $('messages').appendChild(stepsBox);
    const thinking = stepLine(stepsBox, 'กำลังคิด', '');
    let current = null; let answered = false;

    try {
      const headers = { 'Content-Type': 'application/json' };
      if (key) headers['X-LLM-Key'] = key;
      const resp = await fetch('/api/chat', {
        method: 'POST', headers,
        body: JSON.stringify({ question, provider: s.provider, model: s.model || null,
          history: window.PMChatUtil.historyForRequest(state.history) }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        const msg = window.PMChatUtil.errorText(resp.status, err);
        if (resp.status === 429 && !key) { state.pending = question; openSettings(msg); }
        throw new Error(msg);
      }
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, idx); buf = buf.slice(idx + 2);
          if (!chunk.startsWith('data: ')) continue;
          const ev = JSON.parse(chunk.slice(6));
          if (thinking.row.isConnected) thinking.row.remove();
          if (ev.type === 'tool_call') current = stepLine(stepsBox, ev.name, ev.args);
          else if (ev.type === 'tool_result' && current) { finishStep(current, ev.ok, ev.summary); current = null; }
          else if (ev.type === 'answer') {
            answered = true;
            renderAnswer(ev);
            state.history.push({ role: 'user', content: question }, { role: 'assistant', content: ev.text });
          } else if (ev.type === 'error') addBubble('bot error', ev.message);
        }
      }
      if (!answered && !stepsBox.nextSibling) addBubble('bot error', 'ไม่ได้รับคำตอบจากเซิร์ฟเวอร์');
    } catch (e) {
      addBubble('bot error', String(e.message || e));
    } finally {
      if (thinking.row.isConnected) thinking.row.remove();
      if (!stepsBox.childElementCount) stepsBox.remove();
      state.busy = false; $('send').disabled = false; $('ask').focus();
    }
  }

  // ------------------------------------------------------------- settings
  function fillModels(providerId) {
    const p = state.config.providers.find((x) => x.id === providerId) || state.config.providers[0];
    const sel = $('s-model');
    sel.replaceChildren();
    p.models.forEach((m) => { const o = document.createElement('option'); o.value = m; o.textContent = m + (m === p.default_model ? ' (default)' : ''); sel.appendChild(o); });
    const saved = settings();
    sel.value = saved.provider === providerId && saved.model ? saved.model : p.default_model;
    $('s-key').value = keyFor(providerId);
    $('s-remember').checked = !!localStorage.getItem('pm25.key.' + providerId);
  }

  function openSettings(reason) {
    const sel = $('s-provider');
    sel.replaceChildren();
    state.config.providers.forEach((p) => { const o = document.createElement('option'); o.value = p.id; o.textContent = p.label; sel.appendChild(o); });
    sel.value = settings().provider;
    fillModels(sel.value);
    $('open-settings').classList.remove('attention');
    $('s-reason').textContent = typeof reason === 'string' ? reason : '';
    $('s-reason').hidden = typeof reason !== 'string';
    const c = state.config;
    $('s-trial').hidden = !c.server_key_provider;
    if (c.server_key_provider) {
      $('s-trial').textContent = `ไม่ใส่ key ก็ถามได้: ใช้โควตาทดลองของเว็บ (${c.server_model || 'Gemini'}) เหลือวันนี้ประมาณ ${c.server_remaining_today} คำถาม`;
    }
    $('settings').showModal();
  }

  function saveSettings() {
    const provider = $('s-provider').value;
    localStorage.setItem('pm25.provider', provider);
    localStorage.setItem('pm25.model', $('s-model').value);
    store.set('pm25.key.' + provider, $('s-key').value.trim(), $('s-remember').checked);
    updateChatSub();
    if (state.pending && keyFor(provider)) { const q = state.pending; state.pending = null; ask(q); }
  }

  function updateChatSub() {
    const s = settings();
    const p = state.config && state.config.providers.find((x) => x.id === s.provider);
    const trial = !keyFor(s.provider) && state.config && state.config.server_key_provider === s.provider;
    $('chat-sub').textContent = trial
      ? `· ${state.config.server_model || (p && p.default_model) || s.provider} · โควตาทดลองของเว็บ`
      : `· ${(s.model || (p && p.default_model) || s.provider)}`;
  }

  // ------------------------------------------------------------- init
  async function init() {
    const fromUrl = new URLSearchParams(location.search).get('p');
    if (fromUrl) state.province = fromUrl.slice(0, 40);
    state.config = await getJSON('/api/config').catch(() => ({ providers: [], server_key_provider: null }));
    if (!localStorage.getItem('pm25.provider') && state.config.server_key_provider) {
      localStorage.setItem('pm25.provider', state.config.server_key_provider);
    }
    updateChatSub();
    state.provinces = await getJSON('/api/provinces').catch(() => []);
    const dl = $('prov-list');
    state.provinces.forEach((p) => { const o = document.createElement('option'); o.value = p.province_th; o.label = p.province_en; dl.appendChild(o); });
    $('prov').addEventListener('change', (e) => {
      const v = e.target.value.trim().toLowerCase();
      const hit = state.provinces.find((p) => p.province_th === e.target.value.trim() || (p.province_en || '').toLowerCase() === v);
      if (hit) selectProvince(hit.province_th);
    });
    $('ask-form').addEventListener('submit', (e) => { e.preventDefault(); ask($('ask').value); });
    $('hero-form').addEventListener('submit', (e) => { e.preventDefault(); ask($('hero-ask').value); });
    $('open-settings').addEventListener('click', () => openSettings());
    $('s-provider').addEventListener('change', (e) => fillModels(e.target.value));
    // Save is the form's only submit button, so Enter in the key field saves instead of cancelling.
    $('settings-form').addEventListener('submit', (e) => { if (!e.submitter || e.submitter.value === 'save') saveSettings(); });
    $('s-cancel').addEventListener('click', () => $('settings').close('cancel'));
    await loadDashboard();
    setInterval(loadDashboard, 10 * 60 * 1000);
  }

  init();
})();
