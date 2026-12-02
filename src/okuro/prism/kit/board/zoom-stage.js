/* ═══════════════════════════════════════════════════════════════════════
   prism · board kit · zoom-stage.js   (plan 1 — responsiveness)
   ZoomStage: a fixed 1600×900 .zoom-canvas inside a .zoom-stage is scaled to
   fit the stage's available box via ResizeObserver → transform: scale(min(
   w/1600, h/900)). Scales UP on large/ultra screens and down on small.
   Zoom modes: fit (default) · 100% · manual ± (keyboard +/- when focused).
   Thumbnails (.thumb .zoom-canvas, top-left origin) get their own scale.
   No framework — plain ES modules-free script, safe to inline or <script src>.
   ═══════════════════════════════════════════════════════════════════════ */
(function () {
  "use strict";
  var CW = 1600, CH = 900;
  var MANUAL_MIN = 0.1, MANUAL_MAX = 3;

  /* The canvas's REAL layout height. `.zoom-canvas` is `min-height: --canvas-h`
     with `height: auto`, so a composed slide taller than the canvas makes the
     canvas taller rather than hanging outside it. offsetHeight (not getBounding-
     ClientRect) because the element is transform-scaled and the rect is already
     scaled — we need the unscaled layout box the scale is computed FROM. */
  function canvasHeight(canvas) {
    return Math.max(CH, canvas ? canvas.offsetHeight : CH);
  }

  /* Scale the canvas to fit BOTH axes of the stage.
     P3.3: this used to divide by the constant CH (900). A slide taller than 900px
     was therefore scaled as if it were 900px tall, and `.zoom-stage{overflow:
     hidden}` cut the rest off — silently, at both ends. Measured on the saved
     strict deck: 13 of 17 cells over the canvas, t4.L3 losing 3100px. Dividing by
     the canvas's actual height means nothing is ever cut off; an over-tall slide
     shrinks instead, which is a loud, visible symptom rather than a silent one.
     The build gate (`cell_overflows_stage`) is what stops such a slide reaching a
     reader at all — this is the net under it, and it also repairs every deck
     already in the store without a rebuild. */
  function fitScale(stage) {
    var w = stage.clientWidth, h = stage.clientHeight;
    if (!w || !h) return 1;
    var canvas = stage.querySelector(":scope > .zoom-canvas");
    return Math.min(w / CW, h / canvasHeight(canvas));
  }

  function apply(stage) {
    var canvas = stage.querySelector(":scope > .zoom-canvas");
    if (!canvas) return;
    var mode = stage.dataset.zoomMode || "fit";
    var s;
    if (mode === "100") {
      s = 1;
    } else if (mode === "manual") {
      s = parseFloat(stage.dataset.zoomManual || "1");
    } else {
      s = fitScale(stage);
    }
    s = Math.max(MANUAL_MIN, Math.min(MANUAL_MAX, s));
    canvas.style.setProperty("--zoom", String(s));
    var readout = stage.querySelector(".zoom-readout");
    if (readout) readout.textContent = Math.round(s * 100) + "%";
    var btns = stage.querySelectorAll(".zoom-controls button[data-mode]");
    btns.forEach(function (b) { b.classList.toggle("active", b.dataset.mode === mode); });
  }

  function wireControls(stage) {
    var ctl = stage.querySelector(".zoom-controls");
    if (!ctl) return;
    ctl.addEventListener("click", function (e) {
      var btn = e.target.closest("button");
      if (!btn) return;
      var act = btn.dataset.mode || btn.dataset.act;
      if (act === "fit" || act === "100") {
        stage.dataset.zoomMode = act;
      } else if (act === "in" || act === "out") {
        stage.dataset.zoomMode = "manual";
        var cur = parseFloat(stage.dataset.zoomManual || String(fitScale(stage)));
        stage.dataset.zoomManual = String(act === "in" ? cur * 1.1 : cur / 1.1);
      }
      apply(stage);
    });
    stage.tabIndex = stage.tabIndex >= 0 ? stage.tabIndex : 0;
    stage.addEventListener("keydown", function (e) {
      if (e.key === "+" || e.key === "=") { stage.dataset.zoomMode = "manual"; bump(stage, 1.1); e.preventDefault(); }
      else if (e.key === "-" || e.key === "_") { stage.dataset.zoomMode = "manual"; bump(stage, 1 / 1.1); e.preventDefault(); }
      else if (e.key === "0") { stage.dataset.zoomMode = "fit"; apply(stage); }
    });
  }

  function bump(stage, factor) {
    var cur = parseFloat(stage.dataset.zoomManual || String(fitScale(stage)));
    stage.dataset.zoomManual = String(cur * factor);
    apply(stage);
  }

  function scaleThumb(thumb) {
    var canvas = thumb.querySelector(".zoom-canvas");
    if (!canvas) return;
    /* A thumbnail is a fixed 16:9 preview, so it stays WIDTH-driven and clips a
       tall slide on purpose — shrinking the whole grid to the tallest cell would
       make every other thumbnail unreadable. The focused stage above is where a
       tall slide must be shown whole. */
    var s = thumb.clientWidth / CW;   // top-left origin, width-driven
    canvas.style.setProperty("--thumb-scale", String(s));
  }

  function initStages() {
    var stages = document.querySelectorAll(".zoom-stage");
    stages.forEach(function (stage) {
      wireControls(stage);
      apply(stage);
      if (typeof ResizeObserver !== "undefined") {
        var ro = new ResizeObserver(function () { apply(stage); });
        ro.observe(stage);
      } else {
        window.addEventListener("resize", function () { apply(stage); });
      }
    });
  }

  function initThumbs() {
    var thumbs = document.querySelectorAll(".thumb");
    thumbs.forEach(function (thumb) {
      scaleThumb(thumb);
      if (typeof ResizeObserver !== "undefined") {
        var ro = new ResizeObserver(function () { scaleThumb(thumb); });
        ro.observe(thumb);
      } else {
        window.addEventListener("resize", function () { scaleThumb(thumb); });
      }
    });
  }

  function boot() { initStages(); initThumbs(); }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  window.PrismZoomStage = { apply: apply, fitScale: fitScale };
})();
