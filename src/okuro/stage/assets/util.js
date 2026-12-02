// Shared progress helpers for engine and scenes.
window.U = (() => {
  const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
  const seg = (u, a, b) => Math.min(1, Math.max(0, (u - a) / (b - a)));
  // data-on="2" · "2-" · "1-3" · "0 4-" → [[lo, hi], …]
  const range = spec => spec.split(' ').map(r => { const [a, z] = r.split('-'); return [+a, z === undefined ? +a : z === '' ? Infinity : +z]; });
  // How visible a reveal is at scene-local time u: it rises across the glide into `lo`
  // (after delay d, a fraction of that glide) and leaves across the first 42 % of the glide out of `hi`.
  function vis(u, ranges, d) {
    let k = 0;
    for (const [lo, hi] of ranges) {
      const dd = d ?? (lo === 0 ? 0.42 : 0);
      const kin = seg(u, lo - 1 + dd, lo);
      const kout = hi === Infinity ? 1 : 1 - seg(u, hi, hi + 0.42);
      k = Math.max(k, Math.min(kin, kout));
    }
    return k;
  }
  // the i panel (show window and presenter view): why this scene, the reason behind it, how to present it
  const WHY = ['Why this', 'Reason behind it', 'How to present it', 'Scene', 'i or Esc closes it. When the audience sees this screen, use the presenter view (P).', 'Details on request'];
  const esc = t => String(t).replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  // The depth outlet: what this reader can reach on request, never on the main path (scene.details).
  const details = s => (s.details && s.details.length
    ? `<h3>${WHY[5]}</h3><ul class="details">` + s.details.map(d => `<li>${esc(d.text || '')}${d.ref ? ` <span class="ref">${esc(d.ref)}</span>` : ''}</li>`).join('') + '</ul>'
    : '');
  const why = i => {
    const s = SHOW[i], w = s.why || {};
    return `<p class="eb">${WHY[3]} ${i + 1} / ${SHOW.length} · <b>${esc(s.title)}</b></p>` +
      [w.show, w.reason, w.how].map((t, k) => (t ? `<h3>${WHY[k]}</h3><p>${esc(t)}</p>` : '')).join('') + details(s) + `<p class="ft">${WHY[4]}</p>`;
  };
  return {
    clamp, seg, range, vis, WHY, why, details,
    ease: k => 1 - Math.pow(1 - k, 3),
    inout: k => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2),
    lerp: (a, b, k) => a + (b - a) * k,
  };
})();
