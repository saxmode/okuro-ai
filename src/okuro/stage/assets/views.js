// #presenter: confidence monitor for the laptop (what to say now, what comes next, clock vs plan).
// #script: the full speaker script for rehearsal.
(() => {
  const mode = location.hash.slice(1);
  if (mode !== 'presenter' && mode !== 'script') return;
  document.body.className = 'view-mode';
  document.getElementById('stage').remove();
  const mmss = s => `${s < 0 ? '−' : ''}${Math.floor(Math.abs(s) / 60)}:${String(Math.floor(Math.abs(s)) % 60).padStart(2, '0')}`;
  const esc = s => s.replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  const starts = () => { let t = 0; return SHOW.map(s => { const st = t; t += s.t; return st; }); };

  if (mode === 'script') {
    const v = document.getElementById('scriptview'); v.hidden = false;
    const st = starts(), total = SHOW.reduce((n, s) => n + s.t, 0);
    v.innerHTML = `<header><p class="eb">Speaker script</p><h1>${esc(document.title.split(' · ')[0])}</h1>
      <p>${mmss(total)} · ${SHOW.length} scenes · ${SHOW.reduce((n, s) => n + s.beats.length, 0)} clicker presses. Times are targets for rehearsal.</p></header>` +
      SHOW.map((s, i) => `<section><h2><span class="t">${mmss(st[i])}</span>${esc(s.title)}<span class="t5">${s.t} s</span></h2><ol>` +
        s.beats.map(b => `<li>${b.cue ? `<p class="cue">${esc(b.cue)}</p>` : ''}${b.alt ? `<p class="cue">${esc(b.alt)}</p>` : ''}${b.hint ? `<p class="hint">${esc(b.hint)}</p>` : ''}${b.say ? `<p>${esc(b.say)}</p>` : ''}</li>`).join('') +
        '</ol>' + U.details(s) + '</section>').join('');
    // the i panel's notes, under each scene title, for rehearsal
    v.querySelectorAll('section').forEach((sec, i) => { const w = SHOW[i].why; if (!w) return;
      sec.querySelector('h2').insertAdjacentHTML('afterend', '<dl class="why">' + [w.show, w.reason, w.how].map((t, k) => (t ? `<dt>${U.WHY[k]}</dt><dd>${esc(t)}</dd>` : '')).join('') + '</dl>'); });
    return;
  }

  const v = document.getElementById('presenter'); v.hidden = false;
  v.innerHTML = `<header><div><p class="eb" id="pv-scene"></p><p class="pv-beat" id="pv-beat"></p></div>
      <div class="clock"><span id="pv-elapsed">0:00</span><small id="pv-plan">Waiting for the show window</small></div></header>
    <main><p class="cue" id="pv-cue"></p><p class="hint" id="pv-hint"></p><p class="now" id="pv-now"></p></main>
    <aside><p class="eb">Next</p><p class="next" id="pv-next"></p></aside>
    <footer><button id="pv-prev">← Back</button><button id="pv-go" class="go">Next →</button><button id="pv-why">i · Why</button><span class="chips" id="pv-chips"></span></footer>`;
  const $ = id => document.getElementById(id);
  // i: the why panel, here on the laptop only; the show window stays clean
  const info = document.getElementById('info'), infoToggle = () => { info.hidden = !info.hidden; draw(); };
  let st = null;
  const send = cmd => window.opener?.postMessage({ cmd }, '*');
  const seq = []; SHOW.forEach((s, i) => s.beats.forEach((b, j) => seq.push([i, j])));

  function draw() {
    if (!st) return;
    const sc = SHOW[st.s], beat = sc.beats[st.b], nx = seq[st.pos + 1];
    $('pv-scene').textContent = `${sc.title} · scene ${st.s + 1} of ${SHOW.length}`;
    $('pv-beat').textContent = `Beat ${st.b + 1} of ${sc.beats.length} · press ${st.pos + 1} of ${st.total}`;
    $('pv-cue').textContent = beat.cue || beat.alt || '';
    // the one-line memory aid on top when a beat has one; the full text then steps back
    $('pv-hint').textContent = beat.hint || '';
    $('pv-now').textContent = beat.say || '…';
    $('pv-now').classList.toggle('sub', !!beat.hint);
    $('pv-next').textContent = nx ? (SHOW[nx[0]].beats[nx[1]].hint || SHOW[nx[0]].beats[nx[1]].say || '') + (nx[0] !== st.s ? `  ·  new scene: ${SHOW[nx[0]].title}` : '') : 'End of show.';
    if (!info.hidden) info.innerHTML = U.why(st.s);
    $('pv-chips').innerHTML = [st.sound ? 'Sound on' : 'Sound off', st.black ? 'BLACK SCREEN' : ''].filter(Boolean).map(c => `<span>${c}</span>`).join('');
    tick();
  }
  function tick() {
    if (!st) return;
    const sc = SHOW[st.s], plan = starts()[st.s] + sc.t * st.b / sc.beats.length;
    const el = st.t0 ? (Date.now() - st.t0) / 1000 : 0, d = el - plan;
    $('pv-elapsed').textContent = mmss(el);
    $('pv-plan').textContent = st.t0 ? `Plan ${mmss(plan)} · ${Math.abs(d) < 10 ? 'on time' : d > 0 ? `${mmss(d)} behind` : `${mmss(-d)} ahead`}` : 'Clock starts with the first press';
    $('pv-plan').className = st.t0 && d > 20 ? 'late' : '';
  }
  addEventListener('message', e => { if (e.data?.type === 'state') { st = e.data; draw(); } });
  addEventListener('keydown', e => {
    const map = { ArrowRight: 'next', ArrowDown: 'next', PageDown: 'next', ' ': 'next', Enter: 'next', ArrowLeft: 'prev', ArrowUp: 'prev', PageUp: 'prev', b: 'black', '.': 'black', m: 'sound', Home: 'home' };
    if (e.key === 'i' || e.key === 'I') return infoToggle();
    if (e.key === 'Escape') { info.hidden = true; return; }
    if (map[e.key]) { e.preventDefault(); send(map[e.key]); }
  });
  $('pv-prev').onclick = () => send('prev');
  $('pv-go').onclick = () => send('next');
  $('pv-why').onclick = infoToggle;
  setInterval(tick, 500);
  send('hello');
})();
