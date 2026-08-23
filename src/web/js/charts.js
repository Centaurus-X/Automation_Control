/* charts.js - dependency-free canvas time-series charts and sparklines */
'use strict';

import { el, clear, partial, formatNumber, formatTime } from './util.js';

var SERIES_VARS = ['--series-1', '--series-2', '--series-3', '--series-4', '--series-5', '--series-6', '--series-7', '--series-8'];

function cssVar(name, fallback) {
  var value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

export function seriesColor(index) {
  return cssVar(SERIES_VARS[index % SERIES_VARS.length], '#2563eb');
}

/** Create a chart inside container. options: {title, windowSeconds, yMin, yMax, unit, decimals, locale, showLegend} */
export function createChart(container, options) {
  var opts = options || {};
  var chart = {
    container: container, options: opts, series: [], windowSeconds: opts.windowSeconds || 300,
    hover: null, destroyed: false, lastRender: 0,
    head: el('div', { class: 'chart-head' }, [el('span', { class: 'title', text: opts.title || '' }), el('span', { class: 'muted xs', text: '' })]),
    canvas: el('canvas', { attrs: { role: 'img', 'aria-label': opts.title || 'chart' } }),
    legend: el('div', { class: 'legend' }),
    tooltip: el('div', { class: 'tooltip' })
  };
  container.classList.add('chart');
  clear(container);
  container.appendChild(chart.head);
  container.appendChild(chart.canvas);
  if (opts.showLegend !== false) container.appendChild(chart.legend);
  container.appendChild(chart.tooltip);
  chart.observer = new ResizeObserver(partial(chartRender, chart));
  chart.observer.observe(container);
  chart.canvas.addEventListener('mousemove', partial(onHover, chart));
  chart.canvas.addEventListener('mouseleave', partial(onLeave, chart));
  chart.canvas.addEventListener('touchstart', partial(onTouch, chart), { passive: true });
  return chart;
}

export function chartDestroy(chart) {
  chart.destroyed = true;
  if (chart.observer) chart.observer.disconnect();
}

/** series: [{id, label, color, unit, getPoints: fn -> [[ts, value], ...], visible}] */
export function chartSetSeries(chart, series) {
  chart.series = series.map(partial(normalizeSeries, chart));
  renderLegend(chart);
  chartRender(chart);
}

function normalizeSeries(chart, item, index) {
  return { id: item.id, label: item.label || item.id, color: item.color || seriesColor(index), unit: item.unit || '',
           getPoints: item.getPoints, visible: item.visible !== false, decimals: item.decimals };
}

export function chartSetWindow(chart, seconds) {
  chart.windowSeconds = seconds;
  chartRender(chart);
}

function renderLegend(chart) {
  clear(chart.legend);
  for (var i = 0; i < chart.series.length; i += 1) {
    var s = chart.series[i];
    chart.legend.appendChild(el('button', { class: 'item', type: 'button', attrs: { 'aria-pressed': String(s.visible) }, on: { click: partial(toggleSeries, chart, s) } }, [
      el('span', { class: 'swatch', style: { background: s.color } }), s.label + (s.unit ? ' [' + s.unit + ']' : '')
    ]));
  }
}

function toggleSeries(chart, series, event) {
  series.visible = !series.visible;
  event.currentTarget.setAttribute('aria-pressed', String(series.visible));
  chartRender(chart);
}

function visibleWindow(chart, now) {
  if (!chart.windowSeconds || chart.windowSeconds <= 0) {
    var min = Infinity; var max = -Infinity;
    for (var i = 0; i < chart.series.length; i += 1) {
      var pts = chart.series[i].getPoints();
      if (pts.length) { min = Math.min(min, pts[0][0]); max = Math.max(max, pts[pts.length - 1][0]); }
    }
    if (!Number.isFinite(min)) { min = now - 60; max = now; }
    if (max - min < 10) { max = min + 10; }
    return [min, max];
  }
  return [now - chart.windowSeconds, now];
}

/** Reduce points to at most ~2 per pixel column keeping min/max extremes. */
function downsample(points, t0, t1, width) {
  if (points.length <= width * 2) return points;
  var bucketSpan = (t1 - t0) / Math.max(1, width);
  var result = [];
  var bucketIndex = -1; var minP = null; var maxP = null; var first = null; var last = null;
  for (var i = 0; i < points.length; i += 1) {
    var p = points[i];
    var index = Math.floor((p[0] - t0) / bucketSpan);
    if (index !== bucketIndex) {
      flushBucket(result, first, minP, maxP, last);
      bucketIndex = index; first = p; last = p; minP = p; maxP = p;
    } else {
      last = p;
      if (p[1] < minP[1]) minP = p;
      if (p[1] > maxP[1]) maxP = p;
    }
  }
  flushBucket(result, first, minP, maxP, last);
  return result;
}

function flushBucket(result, first, minP, maxP, last) {
  if (!first) return;
  var ordered = [first, minP, maxP, last].sort(byTime);
  for (var i = 0; i < ordered.length; i += 1) if (!result.length || result[result.length - 1] !== ordered[i]) result.push(ordered[i]);
}

function byTime(a, b) { return a[0] - b[0]; }

function niceStep(range, maxTicks) {
  var rough = range / Math.max(1, maxTicks);
  var power = Math.pow(10, Math.floor(Math.log10(rough || 1)));
  var candidates = [1, 2, 2.5, 5, 10];
  for (var i = 0; i < candidates.length; i += 1) if (candidates[i] * power >= rough) return candidates[i] * power;
  return 10 * power;
}

function timeStep(range) {
  var steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 43200, 86400];
  for (var i = 0; i < steps.length; i += 1) if (range / steps[i] <= 8) return steps[i];
  return 86400;
}

export function chartRender(chart) {
  if (chart.destroyed) return;
  var canvas = chart.canvas;
  var rect = canvas.getBoundingClientRect();
  if (rect.width < 10 || rect.height < 10) return;
  var dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(rect.width * dpr) || canvas.height !== Math.round(rect.height * dpr)) {
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
  }
  var ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  var width = rect.width; var height = rect.height;
  ctx.clearRect(0, 0, width, height);
  var now = Date.now() / 1000;
  var window_ = visibleWindow(chart, now);
  var t0 = window_[0]; var t1 = window_[1];
  var padding = { left: 52, right: 14, top: 10, bottom: 24 };
  var plotW = width - padding.left - padding.right;
  var plotH = height - padding.top - padding.bottom;
  var yMin = Number.isFinite(chart.options.yMin) ? chart.options.yMin : Infinity;
  var yMax = Number.isFinite(chart.options.yMax) ? chart.options.yMax : -Infinity;
  var prepared = [];
  for (var i = 0; i < chart.series.length; i += 1) {
    var s = chart.series[i];
    if (!s.visible) continue;
    var pts = s.getPoints();
    var slice = sliceWindow(pts, t0, t1);
    var sampled = downsample(slice, t0, t1, plotW);
    for (var j = 0; j < sampled.length; j += 1) {
      if (!Number.isFinite(chart.options.yMin) && sampled[j][1] < yMin) yMin = sampled[j][1];
      if (!Number.isFinite(chart.options.yMax) && sampled[j][1] > yMax) yMax = sampled[j][1];
    }
    prepared.push({ series: s, points: sampled, latest: pts.length ? pts[pts.length - 1] : null });
  }
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 1; }
  if (yMax - yMin < 1e-9) { yMin -= 1; yMax += 1; }
  var pad = (yMax - yMin) * 0.08;
  if (!Number.isFinite(chart.options.yMin)) yMin -= pad;
  if (!Number.isFinite(chart.options.yMax)) yMax += pad;
  var gridColor = cssVar('--chart-grid', 'rgba(0,0,0,0.08)');
  var axisColor = cssVar('--chart-axis', '#64748b');
  ctx.font = '10px ' + cssVar('--font-mono', 'monospace');
  ctx.fillStyle = axisColor;
  ctx.strokeStyle = gridColor;
  ctx.lineWidth = 1;
  var yStep = niceStep(yMax - yMin, Math.max(2, Math.floor(plotH / 36)));
  var yStart = Math.ceil(yMin / yStep) * yStep;
  ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (var y = yStart; y <= yMax; y += yStep) {
    var py = padding.top + plotH - (y - yMin) / (yMax - yMin) * plotH;
    ctx.beginPath(); ctx.moveTo(padding.left, py); ctx.lineTo(width - padding.right, py); ctx.stroke();
    ctx.fillText(formatNumber(y, yStep < 1 ? 2 : (yStep < 10 ? 1 : 0), chart.options.locale), padding.left - 6, py);
  }
  var tStep = timeStep(t1 - t0);
  var tStart = Math.ceil(t0 / tStep) * tStep;
  ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  for (var tt = tStart; tt <= t1; tt += tStep) {
    var px = padding.left + (tt - t0) / (t1 - t0) * plotW;
    ctx.beginPath(); ctx.moveTo(px, padding.top); ctx.lineTo(px, padding.top + plotH); ctx.stroke();
    ctx.fillText(formatTime(tt, chart.options.locale), px, padding.top + plotH + 6);
  }
  ctx.strokeStyle = axisColor; ctx.globalAlpha = 0.5;
  ctx.strokeRect(padding.left, padding.top, plotW, plotH);
  ctx.globalAlpha = 1;
  chart.layout = { padding: padding, plotW: plotW, plotH: plotH, t0: t0, t1: t1, yMin: yMin, yMax: yMax, width: width, height: height };
  chart.prepared = prepared;
  for (var k = 0; k < prepared.length; k += 1) drawSeries(ctx, chart, prepared[k]);
  if (chart.options.unit) {
    ctx.textAlign = 'left'; ctx.textBaseline = 'top'; ctx.fillStyle = axisColor;
    ctx.fillText(chart.options.unit, padding.left + 4, padding.top + 2);
  }
  var info = chart.head.lastChild;
  if (info) info.textContent = chart.windowSeconds > 0 ? formatWindow(chart.windowSeconds) : formatTime(t0, chart.options.locale) + ' – ' + formatTime(t1, chart.options.locale);
  chart.lastRender = performance.now();
}

function formatWindow(seconds) {
  if (seconds < 60) return seconds + ' s';
  if (seconds < 3600) return Math.round(seconds / 60) + ' min';
  return (seconds / 3600).toFixed(seconds % 3600 ? 1 : 0) + ' h';
}

function sliceWindow(points, t0, t1) {
  if (!points.length) return points;
  var start = 0;
  var end = points.length;
  // binary search for first point >= t0 (keep one point before for continuity)
  var lo = 0; var hi = points.length;
  while (lo < hi) { var mid = (lo + hi) >> 1; if (points[mid][0] < t0) lo = mid + 1; else hi = mid; }
  start = Math.max(0, lo - 1);
  lo = start; hi = points.length;
  while (lo < hi) { var mid2 = (lo + hi) >> 1; if (points[mid2][0] <= t1) lo = mid2 + 1; else hi = mid2; }
  end = Math.min(points.length, lo + 1);
  return points.slice(start, end);
}

function drawSeries(ctx, chart, item) {
  var L = chart.layout;
  var pts = item.points;
  if (!pts.length) return;
  ctx.strokeStyle = item.series.color;
  ctx.lineWidth = 1.8;
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';
  ctx.beginPath();
  var previousT = null;
  var gap = Math.max(5, (L.t1 - L.t0) / 40);
  ctx.save();
  ctx.beginPath();
  ctx.rect(L.padding.left, L.padding.top, L.plotW, L.plotH);
  ctx.clip();
  ctx.beginPath();
  for (var i = 0; i < pts.length; i += 1) {
    var x = L.padding.left + (pts[i][0] - L.t0) / (L.t1 - L.t0) * L.plotW;
    var y = L.padding.top + L.plotH - (pts[i][1] - L.yMin) / (L.yMax - L.yMin) * L.plotH;
    if (previousT === null || pts[i][0] - previousT > gap) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    previousT = pts[i][0];
  }
  ctx.stroke();
  var last = pts[pts.length - 1];
  var lx = L.padding.left + (last[0] - L.t0) / (L.t1 - L.t0) * L.plotW;
  var ly = L.padding.top + L.plotH - (last[1] - L.yMin) / (L.yMax - L.yMin) * L.plotH;
  ctx.fillStyle = item.series.color;
  ctx.beginPath(); ctx.arc(lx, ly, 3, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}

function onHover(chart, event) {
  if (!chart.layout || !chart.prepared) return;
  var rect = chart.canvas.getBoundingClientRect();
  var x = event.clientX - rect.left;
  var L = chart.layout;
  if (x < L.padding.left || x > L.padding.left + L.plotW) { onLeave(chart); return; }
  var ts = L.t0 + (x - L.padding.left) / L.plotW * (L.t1 - L.t0);
  var lines = [formatTime(ts, chart.options.locale)];
  for (var i = 0; i < chart.prepared.length; i += 1) {
    var nearest = nearestPoint(chart.prepared[i].points, ts);
    if (nearest) lines.push(chart.prepared[i].series.label + ': ' + formatNumber(nearest[1], chart.prepared[i].series.decimals == null ? 2 : chart.prepared[i].series.decimals, chart.options.locale) + (chart.prepared[i].series.unit ? ' ' + chart.prepared[i].series.unit : ''));
  }
  chart.tooltip.textContent = lines.join('  |  ');
  chart.tooltip.style.display = 'block';
  var left = x + 12;
  if (left + chart.tooltip.offsetWidth > rect.width) left = x - chart.tooltip.offsetWidth - 12;
  chart.tooltip.style.left = Math.max(0, left) + 'px';
  chart.tooltip.style.top = (event.clientY - rect.top + 8) + 'px';
}

function nearestPoint(points, ts) {
  if (!points.length) return null;
  var lo = 0; var hi = points.length - 1;
  while (lo < hi) { var mid = (lo + hi) >> 1; if (points[mid][0] < ts) lo = mid + 1; else hi = mid; }
  var candidate = points[lo];
  if (lo > 0 && Math.abs(points[lo - 1][0] - ts) < Math.abs(candidate[0] - ts)) candidate = points[lo - 1];
  return candidate;
}

function onLeave(chart) { chart.tooltip.style.display = 'none'; }

function onTouch(chart, event) {
  if (event.touches && event.touches.length) onHover(chart, { clientX: event.touches[0].clientX, clientY: event.touches[0].clientY });
}

/** Draw a compact sparkline of points on a canvas element. */
export function sparkline(canvas, points, color, windowSeconds) {
  var rect = canvas.getBoundingClientRect();
  if (rect.width < 4) return;
  var dpr = window.devicePixelRatio || 1;
  var width = Math.round(rect.width); var height = Math.round(rect.height) || 34;
  if (canvas.width !== width * dpr || canvas.height !== height * dpr) { canvas.width = width * dpr; canvas.height = height * dpr; }
  var ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  if (!points || points.length < 2) return;
  var now = Date.now() / 1000;
  var t0 = windowSeconds ? now - windowSeconds : points[0][0];
  var slice = sliceWindow(points, t0, now);
  if (slice.length < 2) slice = points.slice(-2);
  var min = Infinity; var max = -Infinity;
  for (var i = 0; i < slice.length; i += 1) { if (slice[i][1] < min) min = slice[i][1]; if (slice[i][1] > max) max = slice[i][1]; }
  if (max - min < 1e-9) { min -= 1; max += 1; }
  var tStart = slice[0][0]; var tEnd = Math.max(now, slice[slice.length - 1][0]);
  ctx.strokeStyle = color || seriesColor(0);
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  for (var j = 0; j < slice.length; j += 1) {
    var x = (slice[j][0] - tStart) / Math.max(1e-9, tEnd - tStart) * (width - 2) + 1;
    var y = height - 2 - (slice[j][1] - min) / (max - min) * (height - 4);
    if (j === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  }
  ctx.stroke();
  ctx.globalAlpha = 0.15;
  ctx.lineTo(width - 1, height - 1); ctx.lineTo(1, height - 1); ctx.closePath();
  ctx.fillStyle = ctx.strokeStyle; ctx.fill();
  ctx.globalAlpha = 1;
}
