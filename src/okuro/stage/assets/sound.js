// Synthesised cues, no audio files, so the show runs offline.
// Cues: tick, chime, swell, whoosh, listen, ping.
// Browsers allow audio only after the first key or click.
window.Sound = (() => {
  let ctx, out, verb, muted = false;
  function init() {
    if (ctx) { if (ctx.state === 'suspended') ctx.resume(); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    ctx = new AC();
    out = ctx.createGain(); out.gain.value = muted ? 0 : 0.9; out.connect(ctx.destination);
    verb = ctx.createConvolver(); verb.buffer = impulse(3.2);
    const wet = ctx.createGain(); wet.gain.value = 0.5; verb.connect(wet).connect(out);
  }
  function impulse(sec) {
    const n = ctx.sampleRate * sec, b = ctx.createBuffer(2, n, ctx.sampleRate);
    for (let c = 0; c < 2; c++) { const d = b.getChannelData(c); for (let i = 0; i < n; i++) d[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 2.6); }
    return b;
  }
  function route(node, wet) { node.connect(out); const gn = ctx.createGain(); gn.gain.value = wet; node.connect(gn).connect(verb); }
  function tone(f, type, at, attack, peak, release, wet = 0.5) {
    const o = ctx.createOscillator(), gn = ctx.createGain();
    o.type = type; o.frequency.value = f; o.connect(gn); route(gn, wet);
    gn.gain.setValueAtTime(0, at); gn.gain.linearRampToValueAtTime(peak, at + attack); gn.gain.exponentialRampToValueAtTime(0.0001, at + attack + release);
    o.start(at); o.stop(at + attack + release + 0.05);
  }
  function noise(sec) {
    const b = ctx.createBuffer(1, ctx.sampleRate * sec, ctx.sampleRate), d = b.getChannelData(0);
    for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    const s = ctx.createBufferSource(); s.buffer = b; return s;
  }
  function pad(notes, attack, level, open, length) {
    const t = ctx.currentTime, bus = ctx.createGain(), lp = ctx.createBiquadFilter();
    lp.type = 'lowpass'; lp.Q.value = 0.7; lp.frequency.setValueAtTime(180, t);
    lp.frequency.exponentialRampToValueAtTime(open, t + length * 0.6); lp.frequency.exponentialRampToValueAtTime(open * 0.4, t + length);
    bus.gain.setValueAtTime(0, t); bus.gain.linearRampToValueAtTime(level, t + attack); bus.gain.linearRampToValueAtTime(0, t + length);
    lp.connect(bus); route(bus, 0.7);
    notes.forEach(f => [-7, 7].forEach(c => { const o = ctx.createOscillator(); o.type = 'sawtooth'; o.frequency.value = f; o.detune.value = c; o.connect(lp); o.start(t); o.stop(t + length + 0.1); }));
  }
  const chime = (at, gain = 1) => [587.33, 880, 1174.66, 1760].forEach((f, i) => tone(f, 'sine', at + i * 0.07, 0.01, (0.07 / (i + 1) + 0.015) * gain, 4, 0.9));
  const fx = {
    tick() { tone(1480, 'sine', ctx.currentTime, 0.002, 0.045, 0.09, 0.15); },
    chime() { chime(ctx.currentTime, 0.8); },
    swell() { pad([146.83, 220, 277.18, 369.99, 440], 1.2, 0.08, 3200, 6); chime(ctx.currentTime + 0.5, 0.9); },
    listen() { const t = ctx.currentTime; tone(660, 'sine', t, 0.01, 0.05, 0.25, 0.3); tone(990, 'sine', t + 0.09, 0.01, 0.05, 0.35, 0.3); },
    ping() { const t = ctx.currentTime; tone(1318.5, 'sine', t, 0.004, 0.06, 0.5, 0.6); tone(1975.5, 'sine', t + 0.12, 0.004, 0.035, 0.6, 0.7); },
    whoosh() {
      const t = ctx.currentTime, s = noise(1.2), bp = ctx.createBiquadFilter(), gn = ctx.createGain();
      bp.type = 'bandpass'; bp.Q.value = 1.1; bp.frequency.setValueAtTime(380, t); bp.frequency.exponentialRampToValueAtTime(2800, t + 0.75);
      gn.gain.setValueAtTime(0.0001, t); gn.gain.exponentialRampToValueAtTime(0.09, t + 0.35); gn.gain.exponentialRampToValueAtTime(0.0001, t + 1.1);
      s.connect(bp).connect(gn); route(gn, 0.4); s.start(t);
    },
  };
  return {
    init,
    play(name) { if (!name) return; init(); if (ctx && !muted && fx[name]) fx[name](); },
    toggle() { muted = !muted; if (out) out.gain.setTargetAtTime(muted ? 0 : 0.9, ctx.currentTime, 0.05); return !muted; },
    get on() { return !muted; },
  };
})();
