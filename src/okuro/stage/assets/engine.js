// Stage engine. The show is ONE continuous timeline: `pos` runs from 0 to the last beat.
// Every whole number is a rest point (a clicker beat). A press glides pos to the next rest point,
// so every transition is progress-driven and plays backwards exactly as it plays forwards
// (the okuro.ai scroll grammar, driven by a clicker). Trackpad / wheel scrubs between rest
// points and settles on the next one. Ambient life runs on the clock (SCENES[id].tick).
// Extracted from a hand-built keynote deck; its brand mark became the optional
// window.CARRY (one object that travels across scenes: set, mix, frame, resize).
//
// Declarative reveals: data-on="2" (only beat 2), "2-" (from 2), "1-3". data-fx = rv (blur-rise,
// default) | fd (fade) | up | sc (scale) | none. data-d = delay as a fraction of the glide.
// data-type="text" types the text in with the same progress.
window.Show = (() => {
  if (location.hash === '#presenter' || location.hash === '#script') return null;
  const { clamp, seg, ease, lerp, range, vis } = U;
  const stage = document.getElementById('stage'), hud = document.getElementById('hud'), help = document.getElementById('help');
  const flat = [], starts = [];
  SHOW.forEach((s, i) => { starts.push(flat.length); s.beats.forEach((b, j) => flat.push({ s: i, b: j, beat: b })); });
  const LAST = flat.length - 1;
  const els = SHOW.map(s => document.getElementById(s.id));
  const reveals = els.map(el => [...el.querySelectorAll('[data-on]')].map(n => ({
    n, r: range(n.dataset.on), fx: n.dataset.fx || 'rv', d: n.dataset.d !== undefined ? +n.dataset.d : null, type: n.dataset.type || null,
  })));

  let pos = 0, from = 0, goal = 0, t0 = 0, dur = 1, moving = false, dirty = true, clockStart = null, presenter = null, hudTimer;

  function apply(r, k) {
    const s = r.n.style, e = ease(k);
    // --k: the reveal's own progress, so CSS inside a mockup can stagger off it (.p, --d)
    if (r.n._k !== e) { s.setProperty('--k', e.toFixed(4)); r.n._k = e; }
    if (r.type) {
      const txt = r.type, n = Math.round(clamp(k) * txt.length);
      if (r.n._n !== n) { r.n.textContent = txt.slice(0, n); r.n._n = n; }
      r.n.classList.toggle('typing', k > 0 && k < 1);
      s.opacity = k > 0 ? 1 : 0;
      return;
    }
    if (r.fx === 'none') return;
    s.opacity = e;
    s.visibility = e <= 0.001 ? 'hidden' : '';
    if (r.fx === 'rv') { s.filter = e >= 0.999 ? '' : `blur(${(1 - e) * 14}px)`; s.transform = e >= 0.999 ? '' : `translateY(${(1 - e) * 26}px)`; }
    else if (r.fx === 'up') s.transform = e >= 0.999 ? '' : `translateY(${(1 - e) * 44}px)`;
    else if (r.fx === 'sc') s.transform = e >= 0.999 ? '' : `scale(${0.92 + 0.08 * e})`;
  }

  const logo = stage.querySelector('.brandmark');
  const Mark = window.CARRY || { set() {}, mix: (a, b) => b || a, frame() {}, resize() {} };
  function render() {
    let markA = null, markB = null, w = 0, xA = null, xB = null;   // x: the brand mark follows the text start of the slide
    els.forEach((el, i) => {
      const n = SHOW[i].beats.length, u = pos - starts[i];
      const on = u > -1 && u < n;
      el.style.visibility = on ? 'visible' : 'hidden';
      if (!on) return;
      const o = ease(seg(u, -0.58, 0)) * (1 - ease(seg(u, n - 1, n - 0.5)));
      el.style.opacity = o;
      reveals[i].forEach(r => apply(r, vis(u, r.r, r.d)));
      const sc = SCENES[SHOW[i].id];
      sc?.render?.(u, el);
      // the mark: blend the placement of the scene we leave with the one we enter
      const m = sc?.mark ? sc.mark(u) : null;
      const tx = +(el.dataset.tx || 160);
      if (u < 0) { markB = m; xB = tx; w = ease(seg(u, -1, 0)); } else if (u > n - 1) { markA = m; xA = tx; } else { markA = m; markB = m; xA = xB = tx; w = 1; }
    });
    Mark.set(Mark.mix(markA, markB, w));
    if (logo) logo.style.left = lerp(xA ?? xB ?? 160, xB ?? xA ?? 160, w) + 'px';
    rail();
    infoDraw();
  }

  // rail: one tick per scene, a yellow bar for where we are
  const railEl = document.getElementById('rail');
  starts.forEach(st => { const t = document.createElement('i'); t.className = 'tick'; t.style.left = (st / LAST * 100) + '%'; railEl.appendChild(t); });
  const bar = document.createElement('i'); bar.className = 'bar'; railEl.appendChild(bar);
  function rail() {
    bar.style.width = (pos / LAST * 100) + '%';
    railEl.style.opacity = clamp(pos) * 0.9;
    [...railEl.querySelectorAll('.tick')].forEach((t, i) => t.classList.toggle('on', pos >= starts[i] - 0.01));
  }

  // i: the presenter's why panel for the scene we are in (or heading to)
  const info = document.getElementById('info');
  let infoS = -1;
  function infoDraw() {
    if (info.hidden) return;
    const s = flat[clamp(Math.round(goal), 0, LAST)].s;
    if (s !== infoS) { infoS = s; info.innerHTML = U.why(s); }
  }
  const infoToggle = () => { info.hidden = !info.hidden; infoS = -1; infoDraw(); };

  function glide(g, d) {
    g = clamp(Math.round(g), 0, LAST);
    const back = g < pos;
    from = pos; goal = g; t0 = performance.now();
    const beat = flat[g].beat, base = beat.dur ?? (flat[g].b === 0 ? 1.4 : 1.1);
    dur = (d ?? (Math.abs(g - from) > 1.5 ? 0.9 : back ? base * 0.6 : base)) * 1000;
    moving = true;
    if (!back && g !== Math.round(from)) Sound.play(beat.sfx);
    if (clockStart === null && g > 0) clockStart = Date.now();
    if (g === 0) clockStart = null;
    sync();
  }
  const next = () => glide(Math.floor(goal + 0.0001) + 1), prev = () => glide(Math.ceil(goal - 0.0001) - 1);

  // wheel / trackpad: scrub, then settle on the next rest point in the scroll direction
  let wheelIdle = 0, wheelDir = 1;
  addEventListener('wheel', e => {
    if (e.target.closest?.('#info')) return;   // the panel scrolls itself
    e.preventDefault();
    if (!help.hidden) return;
    moving = false;
    const d = (Math.abs(e.deltaY) > Math.abs(e.deltaX) ? e.deltaY : e.deltaX) * (e.deltaMode === 1 ? 30 : 1);
    pos = clamp(pos + d / 900, 0, LAST); goal = pos; wheelDir = d > 0 ? 1 : -1; dirty = true;
    clearTimeout(wheelIdle);
    wheelIdle = setTimeout(() => glide(wheelDir > 0 ? Math.ceil(pos - 0.02) : Math.floor(pos + 0.02), 0.55), 160);
  }, { passive: false });

  function loop(now) {
    if (moving) {
      const k = clamp((now - t0) / dur);
      pos = lerp(from, goal, U.inout(k) * 0.35 + ease(k) * 0.65);
      if (k >= 1) { pos = goal; moving = false; }
      dirty = true;
    }
    if (dirty) { render(); dirty = false; }
    els.forEach((el, i) => { const u = pos - starts[i]; if (u > -1 && u < SHOW[i].beats.length) SCENES[SHOW[i].id]?.tick?.(now, u, el); });
    Mark.frame(now);
    requestAnimationFrame(loop);
  }

  function toast(msg) { hud.textContent = msg; hud.hidden = false; clearTimeout(hudTimer); hudTimer = setTimeout(() => { hud.hidden = true; }, 1600); }
  function state() {
    const f = flat[clamp(Math.round(goal), 0, LAST)];
    return { type: 'state', s: f.s, b: f.b, pos: Math.round(goal), total: flat.length, t0: clockStart, sound: Sound.on, black: stage.classList.contains('blackout') };
  }
  function sync() { if (presenter && !presenter.closed) presenter.postMessage(state(), '*'); }
  function openPresenter() {
    presenter = window.open(location.href.split('#')[0] + '#presenter', 'stage-presenter', 'width=1180,height=760');
    if (!presenter) toast('Allow pop-ups for the presenter view');
  }
  const fullscreen = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.())?.catch?.(() => {});
  const CMD = {
    next, prev, home: () => glide(0, 0.9),
    black: () => { stage.classList.toggle('blackout'); sync(); },
    sound: () => { toast(Sound.toggle() ? 'Sound on' : 'Sound off'); sync(); },
    hello: sync,
  };
  addEventListener('message', e => { const d = e.data || {}; if (CMD[d.cmd]) CMD[d.cmd](d.arg); });
  addEventListener('keydown', e => {
    Sound.init();
    const k = e.key;
    if (['ArrowRight', 'ArrowDown', 'PageDown', ' ', 'Enter'].includes(k)) { e.preventDefault(); next(); }
    else if (['ArrowLeft', 'ArrowUp', 'PageUp', 'Backspace'].includes(k)) { e.preventDefault(); prev(); }
    else if (k === 'f' || k === 'F') fullscreen();
    else if (k === 'p' || k === 'P') openPresenter();
    else if (k === 'b' || k === 'B' || k === '.') CMD.black();
    else if (k === 'm' || k === 'M') CMD.sound();
    else if (k === 'Home') CMD.home();
    else if (k === 'End') glide(LAST, 0.9);
    else if (k === 's' || k === 'S') window.open(location.href.split('#')[0] + '#script', '_blank');
    else if (k === '?') help.hidden = !help.hidden;
    else if (k === 'i' || k === 'I') infoToggle();
    else if (k === 'Escape') { info.hidden = true; help.hidden = true; }
  });
  // click or tap: right two thirds forward, left third back
  addEventListener('click', e => {
    Sound.init();
    if (e.target.closest('#info')) return;
    if (!help.hidden) { help.hidden = true; return; }
    (e.clientX < innerWidth / 3 ? prev : next)();
  });

  function fit() {
    const k = Math.min(innerWidth / 1920, innerHeight / 1080);
    stage.style.transform = `translate(-50%, 0) scale(${k})`;
    Mark.resize(Math.min(2, Math.max(1, k * (devicePixelRatio || 1))));
    SCENES.resize?.(Math.min(2, Math.max(1, k * (devicePixelRatio || 1))));
    dirty = true;
  }
  let idle;
  addEventListener('mousemove', () => { document.body.classList.remove('idle'); clearTimeout(idle); idle = setTimeout(() => document.body.classList.add('idle'), 2500); });
  addEventListener('resize', fit);
  fit();
  requestAnimationFrame(loop);
  // test hook: jump to any beat or in-between position without gliding
  return { go: p => { moving = false; pos = goal = clamp(p, 0, LAST); dirty = true; }, glide, state, starts, flat, LAST, pos: () => pos, moving: () => moving };
})();
