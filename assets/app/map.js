// The map: every photo as a GPU-drawn dot, a play button that replays the decade,
// heat and neighborhood views, and the photos themselves once you zoom in close.
import * as maplibregl from '../vendor/maplibre-gl.mjs';
import { db, st, go, loadHoods, select, linkTo, monthPos } from './store.js';
import { h, icon, num, plural, monthLabel, showTip, hideTip, reduced, street } from './ui.js';
import { setPlayhead } from './timeline.js';
import { eachRing } from './context.js';
import { tile } from './wall.js';

const CENTER = [-75.158, 39.985];
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
const isDark = () => getComputedStyle(document.body).colorScheme.includes('dark');
const RAMP = { light: ['#f6ddd8', '#eeb0a6', '#de7468', '#c4262b', '#7a0f17'], dark: ['#3a2321', '#6d2c2a', '#a5322f', '#db4a42', '#ff9384'] };

const merc = (lng, lat) => [(lng + 180) / 360, (1 - Math.log(Math.tan((lat * Math.PI) / 180) + 1 / Math.cos((lat * Math.PI) / 180)) / Math.PI) / 2];
const ORIGIN = merc(...CENTER);

/** WebGL layer: one vertex per photo, animated entirely by uniforms. */
class DotLayer {
  id = 'dots'; type = 'custom'; renderingMode = '2d';
  n = 0; from = 0; to = 1e4; now = -1; size = 1; dirty = null; colors = null; hidden = false;
  onAdd(map, gl) {
    this.map = map;
    const sh = (t, src) => { const x = gl.createShader(t); gl.shaderSource(x, src); gl.compileShader(x); if (!gl.getShaderParameter(x, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(x)); return x; };
    const p = this.prog = gl.createProgram();
    gl.attachShader(p, sh(gl.VERTEX_SHADER, `#version 300 es
      in vec2 a_pos; in vec2 a_life; uniform mat4 u_m; uniform vec3 u_time; uniform float u_size;
      out float v_heat; out float v_open; out float v_show;
      void main(){
        float born = a_life.x, open = step(1e5, a_life.y);
        v_open = open; v_show = 1.0; v_heat = 0.0;
        float grow = 1.0;
        if (u_time.z >= 0.0) {                       // replaying history
          float age = u_time.z - born;
          if (age < 0.0) v_show = 0.0;
          v_heat = age < a_life.y ? 1.0 : exp(-(age - a_life.y) * 0.9);
          grow = 1.0 + 1.6 * exp(-max(age, 0.0) * 1.6);
        } else if (born < u_time.x || born >= u_time.y) v_show = 0.0;
        gl_Position = v_show > 0.0 ? u_m * vec4(a_pos, 0.0, 1.0) : vec4(2.0, 2.0, 2.0, 1.0);
        gl_PointSize = u_size * grow;
      }`));
    gl.attachShader(p, sh(gl.FRAGMENT_SHADER, `#version 300 es
      precision mediump float; in float v_heat; in float v_open; in float v_show; out vec4 o;
      uniform vec3 u_ink; uniform vec3 u_red; uniform vec2 u_mode; uniform float u_alpha;
      void main(){
        float d = length(gl_PointCoord - 0.5) * 2.0;
        float a = smoothstep(1.0, 0.72, d);
        if (a <= 0.0) discard;
        float hot = u_mode.x > 0.5 ? v_heat : max(v_open, u_mode.y);
        vec3 c = mix(u_ink, u_red, hot);
        float k = u_mode.x > 0.5 ? mix(0.10, 0.92, v_heat) : mix(u_alpha, 0.9, hot);
        o = vec4(c, 1.0) * a * k;
      }`));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    this.u = Object.fromEntries(['m', 'time', 'size', 'ink', 'red', 'mode', 'alpha'].map((k) => [k, gl.getUniformLocation(p, `u_${k}`)]));
    this.vao = gl.createVertexArray();
    this.buf = gl.createBuffer();
    gl.bindVertexArray(this.vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buf);
    for (const [name, off] of [['a_pos', 0], ['a_life', 8]]) {
      const l = gl.getAttribLocation(p, name);
      gl.enableVertexAttribArray(l);
      gl.vertexAttribPointer(l, 2, gl.FLOAT, false, 16, off);
    }
    gl.bindVertexArray(null);
  }
  setRows(rows) {
    const d = new Float32Array(rows.length * 4);
    let n = 0;
    for (const r of rows) {
      if (Number.isNaN(db.lat[r])) continue;
      const [x, y] = merc(db.lon[r], db.lat[r]);
      d[n * 4] = (x - ORIGIN[0]) * 1e3; d[n * 4 + 1] = (y - ORIGIN[1]) * 1e3;
      d[n * 4 + 2] = monthPos(r);
      d[n * 4 + 3] = db.c[r] === -1 ? 1e6 : (db.c[r] < 0 ? 40 : db.c[r]) / 304; // tenths of a day → months
      n++;
    }
    this.n = n; this.dirty = d.subarray(0, n * 4);
    this.map?.triggerRepaint();
  }
  render(gl, args) {
    if (this.dirty) { gl.bindBuffer(gl.ARRAY_BUFFER, this.buf); gl.bufferData(gl.ARRAY_BUFFER, this.dirty, gl.STATIC_DRAW); this.dirty = null; }
    if (!this.n || this.hidden) return;
    // Move the origin near Philadelphia in double precision, so 32-bit positions stay exact when zoomed in.
    const m = args.defaultProjectionData.mainMatrix, k = 1e-3, [ox, oy] = ORIGIN, M = new Float32Array(16);
    for (let i = 0; i < 4; i++) {
      M[i] = m[i] * k; M[4 + i] = m[4 + i] * k; M[8 + i] = m[8 + i];
      M[12 + i] = m[i] * ox + m[4 + i] * oy + m[12 + i];
    }
    const z = this.map.getZoom(), dpr = devicePixelRatio || 1;
    gl.useProgram(this.prog);
    gl.bindVertexArray(this.vao);
    gl.uniformMatrix4fv(this.u.m, false, M);
    gl.uniform3f(this.u.time, this.from, this.to, this.now);
    gl.uniform1f(this.u.size, Math.min(13, Math.max(2.4, 2.4 * 1.42 ** (z - 11)) * this.size) * dpr);
    gl.uniform3fv(this.u.ink, this.colors.ink); gl.uniform3fv(this.u.red, this.colors.red);
    gl.uniform2f(this.u.mode, this.now >= 0 ? 1 : 0, st.writer ? 1 : 0);
    gl.uniform1f(this.u.alpha, z >= 16 ? 0.35 : Math.min(0.8, 0.34 + Math.max(0, z - 11) * 0.08 + (this.n < 8000 ? 0.3 : 0)));
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.disable(gl.DEPTH_TEST); gl.disable(gl.STENCIL_TEST);
    gl.drawArrays(gl.POINTS, 0, this.n);
    gl.bindVertexArray(null);
  }
}

/** MapLibre and the dots both need WebGL 2. Better to say so than to blame the connection. */
function canDraw() {
  const gl = document.createElement('canvas').getContext('webgl2');
  gl?.getExtension('WEBGL_lose_context')?.loseContext();
  return Boolean(gl);
}

let link;
export function mount(root) {
  if (!canDraw()) throw Object.assign(new Error('no WebGL 2'), { plain: 'This browser cannot draw the map: it needs WebGL 2, which is missing or turned off. Everything else works.' });
  link ||= document.head.appendChild(h('link', { rel: 'stylesheet', href: new URL('../vendor/maplibre-gl.css', import.meta.url).href }));
  const box = h('div', { class: 'map', 'aria-label': 'Map of graffiti reports' });
  const clock = h('div', { class: 'map-clock', hidden: true, 'aria-hidden': 'true' });
  const legend = h('div', { class: 'legend' });
  const playBtn = h('button', { class: 'btn play-btn', type: 'button', onclick: togglePlay }, icon('play', true), h('span', null, 'Replay the years'));
  const modes = [['dots', 'Photos'], ['heat', 'Heat'], ['hoods', 'Neighborhoods']];
  let mode = 'dots';
  const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Map style' }, modes.map(([k, t]) =>
    h('button', { type: 'button', 'aria-pressed': String(k === mode), data: { k }, onclick: () => setMode(k) }, t)));
  const panel = h('div', { class: 'map-panel' }, seg, playBtn, legend);
  const wrap = h('div', { class: 'map-wrap' }, box, clock, panel);
  root.append(wrap);

  const dots = new DotLayer();
  let rows = [], shown = [], ready = false, geo = null, raf = 0, markers = new Map(), popup = null, density = [];
  const paintColors = () => { dots.colors = { ink: rgb(css('--ink')), red: rgb(css('--red')) }; };
  paintColors();

  const tiles = (style) => 'abcd'.split('').map((x) => `https://${x}.basemaps.cartocdn.com/${style}/{z}/{x}/{y}@2x.png`);
  const style = () => {
    const d = isDark(), t = d ? 'dark' : 'light';
    return {
      version: 8,
      sources: {
        base: { type: 'raster', tiles: tiles(`${t}_nolabels`), tileSize: 256, maxzoom: 20, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>' },
        labels: { type: 'raster', tiles: tiles(`${t}_only_labels`), tileSize: 256, maxzoom: 20 },
        hoods: { type: 'geojson', data: geo || { type: 'FeatureCollection', features: [] }, promoteId: 'i' },
        heat: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
      },
      layers: [
        { id: 'bg', type: 'background', paint: { 'background-color': css('--wall') } },
        { id: 'base', type: 'raster', source: 'base', paint: { 'raster-saturation': -1, 'raster-opacity': d ? 0.7 : 0.75 } },
        { id: 'hood-fill', type: 'fill', source: 'hoods', paint: { 'fill-color': css('--ink'), 'fill-opacity': 0 } },
        { id: 'hood-line', type: 'line', source: 'hoods', paint: { 'line-color': css('--ink'), 'line-opacity': d ? 0.28 : 0.2, 'line-width': 1 } },
        { id: 'heat', type: 'heatmap', source: 'heat', layout: { visibility: 'none' }, paint: {
          'heatmap-weight': ['interpolate', ['linear'], ['get', 'n'], 0, 0, 40, 1],
          'heatmap-radius': ['interpolate', ['exponential', 1.8], ['zoom'], 10, 9, 16, 60],
          'heatmap-intensity': ['interpolate', ['linear'], ['zoom'], 10, 0.35, 12, 0.6, 15, 1.6],
          'heatmap-opacity': 0.85,
          'heatmap-color': ['interpolate', ['linear'], ['heatmap-density'], 0, `${RAMP[t][0]}00`, ...RAMP[t].flatMap((c, i) => [0.08 + i * 0.22, c])],
        } },
        { id: 'labels', type: 'raster', source: 'labels', minzoom: 11, paint: { 'raster-opacity': 0.8 } },
      ],
    };
  };

  const map = new maplibregl.Map({ container: box, style: style(), center: CENTER, zoom: innerWidth < 700 ? 10.4 : 11.2, minZoom: 9.5, maxZoom: 19, attributionControl: { compact: true }, dragRotate: false, pitchWithRotate: false,
    maxBounds: [[-75.75, 39.7], [-74.6, 40.32]], fadeDuration: 0 });
  map.touchZoomRotate.disableRotation();
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');
  map.addControl(new maplibregl.GeolocateControl({ positionOptions: { enableHighAccuracy: true } }), 'bottom-right');
  window.__phitiMap = map; // handy for debugging and used by the browser tests

  // Missing basemap tiles are not fatal: the neighborhoods and dots still draw.
  let warned = false;
  map.on('error', (e) => { if (!warned) { warned = true; console.warn('Map:', e.error?.message || e); } });

  const install = () => {
    map.addLayer(dots, 'labels');
    ready = true;
    if (geo) map.getSource('hoods').setData(geo);
    setMode(mode); refresh();
  };
  // Not 'load', which waits for every tile: the dots should not wait on a tile server.
  map.once('style.load', () => { install(); frameFilter(false); });
  loadHoods().then((g) => { geo = g; if (ready) { map.getSource('hoods').setData(g); refresh(); frameFilter(false); } }).catch(() => {});
  const retheme = () => { paintColors(); map.setStyle(style(), { diff: false }); map.once('style.load', install); };
  addEventListener('themechange', retheme);

  function setMode(k) {
    mode = k;
    if (k !== 'dots') stop();
    seg.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.k === k)));
    if (!ready) return;
    dots.hidden = k !== 'dots';
    map.setLayoutProperty('heat', 'visibility', k === 'heat' ? 'visible' : 'none');
    playBtn.hidden = k !== 'dots';
    refresh();
  }

  // --- data → layers ---
  function refresh() {
    if (!ready) return;
    dots.from = st.from ?? 0; dots.to = (st.to ?? 1e4) + 1;
    dots.size = rows.length < 3000 ? 2 : 1;
    dots.setRows(shown);
    if (mode === 'heat') {
      const m = new Map();
      for (const r of rows) if (!Number.isNaN(db.lat[r])) { const k = `${db.lon[r].toFixed(3)},${db.lat[r].toFixed(3)}`; m.set(k, (m.get(k) || 0) + 1); }
      const top = [...m.values()].sort((a, b) => a - b)[Math.floor(m.size * 0.98)] || 1;
      map.setPaintProperty('heat', 'heatmap-weight', ['interpolate', ['linear'], ['get', 'n'], 0, 0, Math.max(2, top), 1]);
      map.getSource('heat').setData({ type: 'FeatureCollection', features: [...m].map(([k, n]) => ({ type: 'Feature', properties: { n }, geometry: { type: 'Point', coordinates: k.split(',').map(Number) } })) });
    }
    if (mode === 'hoods' && geo) choropleth();
    else map.setPaintProperty('hood-fill', 'fill-opacity', 0);
    drawLegend();
    thumbs();
    map.triggerRepaint();
  }
  function choropleth() {
    const n = new Map();
    for (const r of rows) if (db.h[r] >= 0) n.set(db.h[r], (n.get(db.h[r]) || 0) + 1);
    density = geo.features.map((f) => { const i = f.properties.i, a = sqMiles(f.geometry); return { i, n: n.get(i) || 0, d: (n.get(i) || 0) / a }; });
    const vals = density.map((x) => x.d).filter(Boolean).sort((a, b) => a - b);
    const nice = (x) => { const p = 10 ** Math.floor(Math.log10(Math.max(1, x))); return Math.max(1, Math.round(x / p) * p); };
    const cuts = [...new Set([0.35, 0.6, 0.8, 0.93].map((q) => nice(vals[Math.floor(q * (vals.length - 1))] || 1)))];
    const ramp = RAMP[isDark() ? 'dark' : 'light'].slice(-cuts.length - 1);
    const color = (d) => ramp[cuts.filter((c) => d >= c).length];
    density.cuts = cuts; density.ramp = ramp;
    map.setPaintProperty('hood-fill', 'fill-color', ['match', ['get', 'i'], ...density.filter((x) => x.n).flatMap((x) => [x.i, color(x.d)]), 'rgba(0,0,0,0)']);
    map.setPaintProperty('hood-fill', 'fill-opacity', 0.82);
  }
  function drawLegend() {
    if (mode === 'heat') legend.replaceChildren(h('p', null, 'Fewer'), h('div', { class: 'ramp', style: { background: `linear-gradient(90deg, ${RAMP[isDark() ? 'dark' : 'light'].join(',')})` } }), h('p', null, 'More photos'));
    else if (mode === 'hoods') {
      if (!density.cuts) return legend.replaceChildren();
      const labels = density.ramp.map((_, i) => (i === 0 ? `under ${num(density.cuts[0])}` : i === density.cuts.length ? `${num(density.cuts.at(-1))} or more` : `${num(density.cuts[i - 1])} to ${num(density.cuts[i] - 1)}`));
      legend.replaceChildren(h('p', null, 'Photos per square mile'), h('ul', null, density.ramp.map((c, i) => h('li', null, h('i', { style: { background: c } }), labels[i]))));
    } else legend.replaceChildren(h('ul', null,
      st.writer ? h('li', null, h('i', { class: 'dot', style: { background: 'var(--red)' } }), 'Where this name was read') : [
        h('li', null, h('i', { class: 'dot', style: { background: 'var(--red)' } }), 'Still up: request open'), h('li', null, h('i', { class: 'dot', style: { background: 'var(--ink)' } }), 'Closed by the city')]),
    h('p', { class: 'fine' }, 'Zoom in to see the photos.'));
  }

  /** Move the camera to whatever the filters describe. */
  let framed = '';
  function frameFilter(animate = true) {
    const key = [st.hood, st.at, st.zip, st.writer, st.area].join('|');
    if (key === framed || !ready) return;
    const had = framed; framed = key;
    if (key === '||||') { if (had && had !== '||||') map.flyTo({ center: CENTER, zoom: 11.2, animate }); return; }
    const pts = rows.filter((r) => !Number.isNaN(db.lat[r]));
    if (!pts.length) return;
    const b = new maplibregl.LngLatBounds();
    const f = st.hood && geo?.features.find((x) => x.properties.name === st.hood);
    if (f) eachRing(f.geometry, (ring) => ring.forEach((p) => b.extend(p)));
    else for (const r of pts) b.extend([db.lon[r], db.lat[r]]);
    map.fitBounds(b, { padding: { top: innerWidth > 900 ? 60 : panel.offsetHeight + 24, bottom: 60, left: innerWidth > 900 ? 300 : 40, right: 60 }, maxZoom: st.at ? 18 : 16, animate: animate && !reduced.matches });
  }

  // --- photos on the map when zoomed in ---
  const visible = (r) => !Number.isNaN(db.lat[r]) && db.mo[r] >= dots.from && db.mo[r] < dots.to;
  function thumbs() {
    if (!ready) return;
    const want = new Map();
    if (mode === 'dots' && map.getZoom() >= 16 && dots.now < 0) {
      const b = map.getBounds(), gap = innerWidth < 700 ? 82 : 96, seen = [];
      const w = b.getWest(), e = b.getEast(), n = b.getNorth(), so = b.getSouth();
      for (let i = shown.length - 1; i >= 0; i--) {
        const r = shown[i];
        if (!visible(r) || db.lon[r] < w || db.lon[r] > e || db.lat[r] < so || db.lat[r] > n) continue;
        // Newest photo wins a spot; anything that would overlap it joins its stack.
        const p = map.project([db.lon[r], db.lat[r]]);
        const x = seen.find((k) => Math.abs(k.x - p.x) < gap && Math.abs(k.y - p.y) < gap);
        if (x) x.list.push(r); else if (seen.length < 90) seen.push({ x: p.x, y: p.y, list: [r] });
      }
      for (const { list } of seen) want.set(list[0], list);
    }
    for (const [r, m] of markers) if (!want.has(r)) { m.remove(); markers.delete(r); }
    for (const [r, list] of want) {
      let m = markers.get(r);
      if (!m) {
        const el = h('div', { class: 'pin' }, tile(r, { caption: false }), h('small', null));
        el.addEventListener('click', (ev) => { if (el.list.length > 1) { ev.preventDefault(); ev.stopPropagation(); openSpot(el.list, [db.lon[r], db.lat[r]]); } }, true);
        m = new maplibregl.Marker({ element: el, anchor: 'bottom' }).setLngLat([db.lon[r], db.lat[r]]).addTo(map);
        markers.set(r, m);
      }
      const el = m.getElement();
      el.list = list; el.lastChild.textContent = list.length > 1 ? num(list.length) : ''; el.lastChild.hidden = list.length < 2;
    }
  }
  map.on('moveend', thumbs);

  function openSpot(list, at) {
    popup?.remove();
    const places = new Set(list.map((r) => db.addr[db.a[r]]));
    popup = new maplibregl.Popup({ maxWidth: '360px', offset: 12, focusAfterOpen: true }).setLngLat(at).setDOMContent(h('div', { class: 'spot' },
      h('p', null, h('a', { href: linkTo({ at: db.addr[db.a[list[0]]] }) }, street(db.addr[db.a[list[0]]])), ` ${plural(list.length, 'photo')}${places.size > 1 ? ' around here' : ''}`),
      h('div', { class: 'row' }, list.slice(0, 40).map((r) => tile(r, { caption: false }))))).addTo(map);
  }

  /** Rows drawn within `px` of a screen point, nearest first. */
  const hit = (pt, px) => {
    const a = map.unproject([pt.x - px, pt.y - px]), b = map.unproject([pt.x + px, pt.y + px]), out = [];
    for (const r of shown) if (db.lon[r] >= a.lng && db.lon[r] <= b.lng && db.lat[r] <= a.lat && db.lat[r] >= b.lat && visible(r)) out.push(r);
    const c = map.unproject(pt), d = (r) => (db.lon[r] - c.lng) ** 2 + (db.lat[r] - c.lat) ** 2;
    return out.sort((x, y) => d(x) - d(y));
  };
  let hoverTick = false;
  map.on('mousemove', (e) => {
    if (hoverTick) return; hoverTick = true;
    requestAnimationFrame(() => {
      hoverTick = false;
      if (mode === 'hoods' && ready) {
        const f = map.queryRenderedFeatures(e.point, { layers: ['hood-fill'] })[0];
        map.getCanvas().style.cursor = f ? 'pointer' : '';
        const x = f && density.find((k) => k.i === f.properties.i);
        if (x) showTip(e.originalEvent.clientX, e.originalEvent.clientY, h('strong', null, f.properties.name), plural(x.n, 'photo'), `${num(Math.round(x.d))} per square mile`); else hideTip();
      } else if (mode === 'dots' && dots.now < 0) {
        const r = hit(e.point, 6);
        map.getCanvas().style.cursor = r.length ? 'pointer' : '';
        if (r.length) showTip(e.originalEvent.clientX, e.originalEvent.clientY, h('strong', null, street(db.addr[db.a[r[0]]])), plural(r.length, 'photo')); else hideTip();
      } else hideTip();
    });
  });
  map.on('mouseout', hideTip);
  map.on('click', (e) => {
    if (mode === 'hoods') { const f = map.queryRenderedFeatures(e.point, { layers: ['hood-fill'] })[0]; if (f) go({ hood: f.properties.name, area: '', zip: '', at: '' }); return; }
    if (mode !== 'dots') return;
    const r = hit(e.point, matchMedia('(pointer: coarse)').matches ? 16 : 8);
    if (r.length === 1) go({ p: db.id[r[0]] });
    else if (r.length) openSpot(r.slice(0, 40), [db.lon[r[0]], db.lat[r[0]]]);
  });

  // --- replay ---
  function togglePlay() { dots.now >= 0 ? stop() : play(); }
  function play() {
    const a = st.from ?? 11, b = (st.to ?? db.months - 1) + 1, sorted = shown.filter((r) => db.mo[r] >= a && db.mo[r] < b);
    if (!sorted.length) return;
    const dur = Math.max(6000, Math.min(48000, (b - a) * 330));
    let t0 = null, seen = 0;
    playBtn.replaceChildren(icon('pause'), h('span', null, 'Stop'));
    clock.hidden = false; popup?.remove(); hideTip();
    if (st.from != null || st.to != null) dots.setRows(sorted);
    dots.now = a; thumbs();
    const frame = (ts) => {
      t0 ??= ts;
      dots.now = a + ((ts - t0) / dur) * (b - a);
      if (dots.now >= b) return stop();
      while (seen < sorted.length && monthPos(sorted[seen]) <= dots.now) seen++;
      const m = Math.min(db.months - 1, Math.floor(dots.now));
      clock.replaceChildren(h('b', null, monthLabel(m)), h('span', null, `${plural(seen, 'photo')} so far`));
      setPlayhead(m);
      map.triggerRepaint();
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
  }
  function stop() {
    cancelAnimationFrame(raf);
    if (dots.now < 0) return;
    dots.now = -1; clock.hidden = true; setPlayhead(null);
    playBtn.replaceChildren(icon('play', true), h('span', null, 'Replay the years'));
    refresh();
  }

  return {
    update(x) { stop(); rows = x; shown = select({ skip: ['time'] }); popup?.remove(); refresh(); frameFilter(); },
    destroy() { stop(); hideTip(); removeEventListener('themechange', retheme); markers.forEach((m) => m.remove()); map.remove(); delete window.__phitiMap; },
  };
}

function sqMiles(g) {
  let a = 0;
  const k = Math.cos((40 * Math.PI) / 180) * 69.17 * 69.0;
  for (const poly of g.type === 'Polygon' ? [g.coordinates] : g.coordinates) poly.forEach((ring, i) => {
    let s = 0;
    for (let j = 0; j < ring.length - 1; j++) s += ring[j][0] * ring[j + 1][1] - ring[j + 1][0] * ring[j][1];
    a += (i ? -1 : 1) * Math.abs(s / 2);
  });
  return Math.max(a * k, 0.01);
}
