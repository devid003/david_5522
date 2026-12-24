// Turns window.FILM (scenes picked by the AI) into pictures. Everything depends only on the time t.
'use strict';
const F = window.FILM, W = F.w, H = F.h, TALL = H > W * 1.3, SQ = Math.abs(W - H) < 50, STICK = F.look === 'stickman';
const cv = document.getElementById('c'); cv.width = W; cv.height = H; c = cv.getContext('2d', {alpha: false});
const FONT = STICK ? '800 {}px Pop' : '400 {}px Hand', font = s => FONT.replace('{}', s);
// the stage: headline at the top, ground line g, captions under it
const V = TALL ? {l: 70, r: 1010, top: 240, g: 1420, cap: 1585, s: 730, k: 1} : SQ ? {l: 60, r: 1020, top: 110, g: 820, cap: 955, s: 430, k: .74} : {l: 130, r: 1790, top: 110, g: 860, cap: 990, s: 530, k: .85};
if (STICK && TALL) { V.l = 90; V.r = 990; V.top = 300; }
V.cx = W / 2; V.w = V.r - V.l;
const rnd = n => { const x = Math.sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
const TXT = () => '#1b1722';
const norm = w => w.toLowerCase().normalize('NFKD').replace(/[^\p{L}\p{N}]/gu, '');
const WORDS = (F.words || []).map(w => [w[0], w[1], norm(w[2]), w[2]]);
const talking = t => { for (const w of WORDS) if (t >= w[0] - .02 && t <= w[1] + .02) return .35 + .65 * Math.abs(Math.sin(t * 19)); return 0; };
// when does the voice say this? otherwise spread the pieces over the scene
function cue(S, text, i, n) {
  const d = S.end - S.start, plain = .25 + (n < 2 ? 0 : i / n * Math.min(d * .68, d - .9));
  for (const k of String(text || '').split(/\s+/).map(norm)) if (k.length > 3 || /\d/.test(k)) for (const w of WORDS) if (w[0] >= S.start - .05 && w[0] < S.end - .5 && (w[2] === k || (k.length > 4 && w[2].startsWith(k.slice(0, 5))))) return Math.max(.12, w[0] - S.start - .1);
  return plain;
}
function cues(S, list) { let last = 0; return list.map((x, i) => { let q = cue(S, x, i, list.length); q = i ? Math.max(q, last + .22) : Math.max(.12, Math.min(q, .2 + (S.end - S.start) * .28)); q = Math.min(q, S.end - S.start - .45); last = q; return q; }); }
function wrap(text, size, maxW) { c.font = font(size); const out = []; let cur = ''; for (const w of String(text).split(/\s+/).filter(Boolean)) { const k = cur ? cur + ' ' + w : w; if (cur && c.measureText(k).width > maxW) { out.push(cur); cur = w; } else cur = k; } if (cur) out.push(cur); return out; }
function fit(text, size, maxW, lines) { let s = size, L; for (;;) { L = wrap(text, s, maxW); if ((L.length <= lines && L.every(x => c.measureText(x).width <= maxW)) || s < size * .42) return [s, L]; s *= .94; } }
function say(text, x, y, size, maxW, lines = 2, o = {}) {
  const [s, L] = fit(text, size, maxW, lines), lh = s * 1.04; c.save(); c.font = font(s); c.textAlign = o.align || 'center'; c.textBaseline = 'middle'; c.lineJoin = 'round';
  const y0 = o.v === 'top' ? y + lh / 2 : y - (L.length - 1) * lh / 2;
  L.forEach((l, i) => { if (o.out) { c.lineWidth = s * .2; c.strokeStyle = o.out; c.strokeText(l, x, y0 + i * lh); } c.fillStyle = o.color || TXT(); c.fillText(l, x, y0 + i * lh); }); c.restore(); return L.length * lh;
}
const boil = (n, t) => STICK ? 0 : (rnd(n * 13.7 + Math.floor(t * 7)) - .5);            // doodles never sit perfectly still
function pop(u, at0, x, y, fn, o = {}) { const k = back((u - at0) / (o.d || .38)); if (k <= 0) return; at(x, y, k, (o.rot || 0) + boil(o.n || x, u) * .022, () => { c.translate(boil((o.n || y) + 5, u) * 3, 0); fn(); if (STICK && o.box && u < at0 + 1.1) select(o.box, clamp((at0 + 1.1 - u) / .25)); }); }
function select(b, a) { c.save(); c.globalAlpha *= a; c.setLineDash([12, 9]); rr(-b[0] / 2, -b[1] / 2, b[0], b[1], 2, null, 3, '#4a7dff'); c.setLineDash([]); for (const x of [-1, 0, 1]) for (const y of [-1, 0, 1]) if (x || y) rr(x * b[0] / 2 - 8, y * b[1] / 2 - 8, 16, 16, 2, '#fff', 3, '#4a7dff'); c.restore(); }
// ---------------------------------------------------------------- places behind the action
const PAPER = {plain: '#ffffff', office: '#eaf1fb', home: '#fdeed8', street: '#cdeafc', nature: '#cfeefb', space: '#2b2350', school: '#e4f1e6', night: '#38406f', beach: '#bfe9f7', store: '#fdeaf0', gym: '#eceaf8', lab: '#e6f4f4'};
const GROUND = {plain: '#f4f1ea', office: '#c9d6e8', home: '#e9c9a0', street: '#c3c8d2', nature: '#9fd98f', space: '#8b7fc0', school: '#d9bd94', night: '#5a6494', beach: '#f3dba6', store: '#e7c7d3', gym: '#c9c2e6', lab: '#bfd9da'};
const DARK = b => b === 'space' || b === 'night';
function place(b, t, x0, y0, w, h, g, clean) {
  const x1 = x0 + w, y1 = y0 + h, k = V.k, wall = (x, y, s, n) => { if (ICONS[n]) icon(n, x, y, s * k, t); };
  c.fillStyle = PAPER[b] || '#fff'; c.fillRect(x0, y0, w, h);
  const ink = K.ink; K.ink = DARK(b) ? '#171330' : '#5d5870'; K.w = 4;
  const sky = () => { for (let i = 0; i < 3; i++) at(x0 + ((i * .41 + .12 + t * .008) % 1.15) * w, y0 + h * (.13 + .1 * (i % 2)), (1 - i * .16) * k * 1.1, 0, () => ICONS.cloud()); };
  if (b === 'space' || b === 'night') { for (let i = 0; i < 70; i++) { const q = .4 + .6 * Math.abs(Math.sin(t * 1.4 + i)); el(x0 + rnd(i) * w, y0 + rnd(i + 90) * (g - y0), 2 + 3 * rnd(i + 7) * q, 2 + 3 * rnd(i + 7) * q, '#fff', 0); } if (b === 'night') icon('moon', x1 - 150 * k, y0 + h * .13, 170 * k, t); else { at(x0 + w * .84, y0 + h * .17, 1.05 * k, .3, () => { el(0, 0, 58, 58, '#ffb36b'); el(0, 0, 104, 24, null, 9, '#ffe0a8'); }); } }
  if (!clean && (b === 'street' || b === 'night')) { for (let i = 0; i < 9; i++) { const bw = w / 7.2, bh = (170 + 250 * rnd(i + 3)) * k * (TALL ? 1.5 : 1.1), x = x0 + i * bw * .86 - 20; rr(x, g - bh, bw * .8, bh + 4, 4, b === 'night' ? '#2b315c' : ['#e6eef8', '#fbe6cf', '#e2e0f4'][i % 3]); for (let a = 0; a < 2; a++) for (let j = 0; j < Math.floor(bh / (62 * k)) - 1; j++) rr(x + bw * (.13 + .34 * a), g - bh + (22 + j * 60) * k, bw * .2, 30 * k, 3, b === 'night' ? (rnd(i * 9 + j + a * 4) > .5 ? '#ffe08a' : '#434a7d') : '#b7d8ef', 3); } if (b === 'street') sky(); }
  if (b === 'nature') { sky(); icon('sun', x1 - 140 * k, y0 + h * .11, 190 * k, t); sh(`M${x0} ${g} Q${x0 + w * .22} ${g - 260 * k} ${x0 + w * .5} ${g - 60 * k} Q${x0 + w * .76} ${g - 300 * k} ${x1} ${g - 40 * k} V${g + 4} H${x0} Z`, '#b9e3ad'); for (const [q, s] of [[.08, 1.4], [.93, 1.6]]) at(x0 + w * q, g - 70 * s * k, s * k, 0, () => ICONS.tree()); }
  if (b === 'beach') { sky(); icon('sun', x0 + 150 * k, y0 + h * .12, 190 * k, t); c.fillStyle = '#62bfe6'; c.fillRect(x0, g - 170 * k, w, 172 * k); for (let i = 0; i < 6; i++) sh(`M${x0 + ((i * .19 + t * .02) % 1) * w} ${g - (30 + 24 * (i % 5)) * k} q20 -12 40 0 t40 0`, null, 5, '#fff'); }
  if (['office', 'home', 'school', 'store', 'gym', 'lab'].includes(b)) { for (let i = 1; i < 8; i++) sh(`M${x0 + i * w / 8} ${y0} V${g}`, null, 2, 'rgba(60,50,90,.06)'); rr(x0 - 9, g - 26 * k, w + 18, 26 * k, 0, '#ffffff', 3); }
  if (!clean) {
  const wy = TALL ? g - 860 : g - 520 * k;
  if (b === 'office' || b === 'home') { const ww = 250 * k, hh = 270 * k, x = x0 + w * .07; rr(x, wy, ww, hh, 6, '#bfe4fb', 6); at(x + ww * .62, wy + hh * .3, .42 * k, 0, () => ICONS.cloud()); sh(`M${x + ww / 2} ${wy} V${wy + hh} M${x} ${wy + hh / 2} H${x + ww}`, null, 6, '#fff'); rr(x, wy, ww, hh, 6, null, 5); if (b === 'office') wall(x1 - w * .13, wy + 90 * k, 170, 'clock'); else { rr(x1 - w * .13 - 90 * k, wy + 10 * k, 180 * k, 150 * k, 6, '#fff', 6); wall(x1 - w * .13, wy + 85 * k, 110, 'mountain'); } }
  if (b === 'school') { rr(x0 + w * .1, wy - 10, w * .8, 330 * k, 10, '#2f6b52', 9, '#a9793f'); sh(`M${x0 + w * .15} ${wy + 60 * k} h${w * .2} M${x0 + w * .15} ${wy + 100 * k} h${w * .13} M${x0 + w * .72} ${wy + 230 * k} h${w * .12}`, null, 5, 'rgba(255,255,255,.55)'); }
  if (b === 'store') for (let i = 0; i < 3; i++) { const y = wy + (40 + i * 130) * k; for (let j = 0; j < Math.floor(w / (110 * k)); j++) wall(x0 + (62 + j * 110) * k, y, 80, ['bottle', 'box', 'apple', 'bag', 'gift'][(i * 2 + j) % 5]); rr(x0 - 9, y + 44 * k, w + 18, 14 * k, 0, BR, 3); }
  if (b === 'gym') for (let i = 0; i < 3; i++) at(x0 + w * (.2 + i * .3), wy + 120 * k, k, 0, () => { sh('M-70 0 H70', null, 12, '#5d5870'); rr(-92, -44, 26, 88, 6, '#7a6bd0'); rr(66, -44, 26, 88, 6, '#7a6bd0'); });
  if (b === 'lab') for (let i = 0; i < 4; i++) at(x0 + w * (.15 + i * .235), wy + 110 * k, .9 * k, 0, () => { sh('M-18 -70 V-20 L-62 62 Q-66 78 -48 78 H48 Q66 78 62 62 L18 -20 V-70 Z', '#fff'); sh(`M-40 24 H40 L62 62 Q66 78 48 78 H-48 Q-66 78 -62 62 Z`, [R, G, P, O][i], 0); sh('M-26 -70 H26', null, 7); });
  }
  c.fillStyle = GROUND[b] || '#eee'; c.fillRect(x0, g, w, y1 - g + 2); sh(`M${x0 - 5} ${g} H${x1 + 5}`, null, 5);
  if (b === 'street' || b === 'night') for (let i = 0; i < 7; i++) rr(x0 + (i * .17 - .02) * w, g + 62 * k, w * .09, 11 * k, 3, '#fff', 0);
  K.ink = ink; K.w = 6;
}
// ---------------------------------------------------------------- scene pieces
const CAST = F.cast || {}, NAMES = Object.keys(CAST);
const DEF = [{hair: 'short', haircolor: '#4a3428', shirt: '#ffc83d', pants: '#5b6b9a', top: '#ff4fa3', bot: '#7b2dff'}, {hair: 'cap', haircolor: '#3f9be0', shirt: '#6fd08c', pants: '#6b5a80', top: '#2fd3c4', bot: '#2f7bff'}, {hair: 'long', haircolor: '#7a3b2a', shirt: '#ff8fc0', pants: '#4d5b8c', top: '#ffb03a', bot: '#ff5a4f'}, {hair: 'bald', haircolor: '#777', shirt: '#b48cff', pants: '#555', top: '#8be04e', bot: '#1f9d6b'}];
const whoOf = (n, i) => { const j = Math.max(0, NAMES.indexOf(n)); const q = {...DEF[(NAMES.includes(n) ? j : i || 0) % 4], ...(CAST[n] || {})}; return STICK ? {...DEF[(NAMES.includes(n) ? j : i || 0) % 4], hair: q.hair, haircolor: '#2a1f45'} : q; };
const seedOf = n => 1 + Math.max(0, NAMES.indexOf(n)) * 2.3;
function actor(a, x, s, S, u, t, o = {}) {
  a = a || {}; const inn = o.enter === undefined ? 0 : ease(u / .7), walking = o.enter && u < .7, px = o.enter ? lerp(o.enter, x, inn) : x;
  let extra = 0; const d = S.end - S.start; if (['walk', 'run'].includes(a.pose) && o.move) extra = (u / d - .5) * o.move * (o.flip ? -1 : 1);
  person(px + extra, V.g + (o.dy || 0), s, {t: u + (S.start % 7), pose: walking ? 'run' : a.pose, mood: a.mood, talk: a.talk ? talking(t) : 0, flip: walking ? o.enter > x : o.flip, who: whoOf(a.name, o.i), prop: a.prop, seed: seedOf(a.name) + (o.i || 0), look: F.look});
}
function bubble(text, x, y, maxW, u, at0, dir) {
  const [s, L] = fit(text, (TALL ? 62 : 52), maxW - 60, 3), lh = s * 1.05; c.font = font(s); const bw = Math.max(170, ...L.map(l => c.measureText(l).width)) + 62, bh = L.length * lh + 42;
  const half = bw / 2; x = clamp(x, V.l + half - 20, V.r - half + 20);
  pop(u, at0, x + dir * -half * .4, y + bh / 2, () => { c.translate(dir * half * .4, -bh / 2); K.w = 6; const q = new Path2D(); q.roundRect(-half, -bh / 2, bw, bh, 34); sh(q, '#fff'); const tx = -dir * half * .42; sh(`M${tx - 24} ${bh / 2 - 4} L${tx - dir * 34} ${bh / 2 + 46} L${tx + 24} ${bh / 2 - 4}`, '#fff'); c.fillStyle = '#fff'; c.fillRect(tx - 22, bh / 2 - 10, 44, 9); say(text, 0, 2, s, maxW - 58, 3); }, {n: at0 * 9 + 3});
  return bh;
}
function headline(S, u, dark) { if (!S.title) return 0; const y = V.top, size = TALL ? 104 : 84, col = dark ? '#fff' : TXT(); let hh = 0; const k = back(u / .35); const [s, L] = fit(S.title, size, V.w - 20, 2); hh = L.length * s * 1.04; at(V.cx, y + hh / 2, Math.max(.01, k), boil(3, u) * .012, () => { hh = say(S.title, 0, 0, size, V.w - 20, 2, {color: col, out: dark ? '#171330' : (PAPER[S.bg] || '#fff')}); if (!dark) { const w = Math.min(V.w * .8, Math.max(...L.map(l => (c.font = font(s), c.measureText(l).width)))) * ease((u - .25) / .5); if (w > 4) sh(`M${-w / 2} ${hh / 2 + 8} Q0 ${hh / 2 + 22} ${w / 2} ${hh / 2 + 6}`, null, 9, STICK ? '#ff4fa3' : R); } }); return hh + 40; }
const LAY = {
  act(S, u, t) { const h = headline(S, u, DARK(S.bg)), d = S.end - S.start, big = S.icon && ICONS[S.icon], a = S.actor || {}, s = V.s * (TALL ? 1.06 : 1), move = TALL ? 260 : 620;
    const ax = big ? (TALL ? V.cx - 210 + (a.pose === 'fall' ? 110 : 0) : V.cx - 260) : V.cx, sz = (TALL ? 380 : 330) * (SQ ? .8 : 1);
    if (big) pop(u, cue(S, S.icon, 1, 3), TALL ? V.cx + 235 : V.cx + 270 * V.k, V.g - sz * .5 - (['sun', 'moon', 'cloud', 'bird', 'plane', 'rocket', 'star', 'rain', 'earth'].includes(S.icon) ? 330 * V.k : 0), () => icon(S.icon, 0, 0, sz, u), {n: 7, box: [sz * 1.05, sz * 1.05]});
    actor({...a, talk: true}, ax, s, S, u, t, {move, enter: S.first ? V.l - 260 : undefined});
    if (S.say) bubble(S.say, ax + (big ? 60 : 130), Math.max(V.top + h, V.g - s - (TALL ? 215 : 120)), V.w * (TALL ? .86 : .42), u, cue(S, S.say, 1, 4), 1); },
  two(S, u, t) { const h = headline(S, u, DARK(S.bg)), s = V.s * (TALL ? .92 : .96), gap = TALL ? 235 : 330 * (SQ ? .72 : 1), ta = cue(S, S.say_a, 0, 2), tb = Math.max(S.say_a ? ta + .9 : 0, cue(S, S.say_b, 1, 2)), second = S.say_b && u > tb;
    actor({...S.a, talk: !second}, V.cx - gap, s, S, u, t, {i: 0}); actor({...S.b, talk: second}, V.cx + gap, s, S, u, t, {i: 1, flip: true});
    const y = Math.max(V.top + h, V.g - s - (TALL ? 360 : 130)); if (S.say_a && !(second && !TALL && SQ)) bubble(S.say_a, V.cx - gap + (TALL || SQ ? 90 : -50), y, V.w * (TALL ? .74 : .34), u, ta, 1); if (S.say_b) bubble(S.say_b, V.cx + gap - (TALL || SQ ? 90 : -50), y + (TALL ? 180 : S.say_a && SQ ? 90 : 0), V.w * (TALL ? .74 : .34), u, tb, -1); },
  compare(S, u, t) { const h = headline(S, u), L = S.left || {}, Q = S.right || {}, q = cues(S, [L.label, Q.label]), top = V.top + h + 20, bw = V.w / 2 - 24, bh = V.g - top + (TALL ? 40 : 30);
    [L, Q].forEach((x, i) => pop(u, q[i], V.cx + (i ? 1 : -1) * (bw / 2 + 12), top + bh / 2, () => { rr(-bw / 2, -bh / 2, bw, bh, 30, i ? '#e3f5e8' : '#ffe9e4'); const sz = Math.min(bw * .62, bh * .42), hasv = x.value !== undefined; icon(x.icon, 0, -bh * .2, sz, u); say(x.label, 0, bh * .13, TALL ? 66 : 58, bw - 40, 2); if (hasv) { const v = clamp(x.value / 100), k = ease((u - q[i] - .3) / .9), fw = bw * .8; rr(-fw / 2, bh * .3, fw, 46 * V.k, 23, '#fff'); if (k * v > .02) rr(-fw / 2, bh * .3, Math.max(46 * V.k, fw * v * k), 46 * V.k, 23, i ? G : R); if (x.show) say(x.show, 0, bh * .41 + 14, TALL ? 60 : 46, bw - 40, 1); } }, {n: i + 11, box: [bw + 14, bh + 14]}));
    pop(u, q[1] + .1, V.cx, top + bh * .3, () => { el(0, 0, 56 * V.k, 56 * V.k, Y); say('VS', 0, 3, 56 * V.k, 200, 1); }, {n: 31}); },
  chart(S, u, t) { const h = headline(S, u), top = V.top + h + 30, x0 = V.l + 40, x1 = V.r - 20, y1 = V.g - (TALL ? 60 : 20), P0 = (S.points || [10, 30, 60, 90]).map(Number), d = S.end - S.start, bars = S.kind === 'bars', n = P0.length, k = clamp((u - .5) / Math.max(.8, d * .55)), up = P0[n - 1] >= P0[0], col = up ? '#2fae6b' : '#e54848', yy = v => y1 - 20 - clamp(v / 100) * (y1 - top - 120);
    rr(x0 - 40, top, x1 - x0 + 60, y1 - top + (S.labels ? 80 : 40), 26, '#ffffff'); for (let i = 1; i < 5; i++) sh(`M${x0} ${y1 - i * (y1 - top - 60) / 5} H${x1}`, null, 3, '#e6e2ee'); sh(`M${x0} ${top + 40} V${y1} H${x1}`, null, 8);
    if (bars) P0.forEach((v, i) => { const bw = (x1 - x0) / n * .6, x = x0 + (i + .5) * (x1 - x0) / n, q = back((u - .4 - i * .18) / .5), hh = (y1 - yy(v)) * Math.max(0, q); if (hh > 2) rr(x - bw / 2, y1 - hh, bw, hh, 10, [B, Y, P, O, G, R][i % 6]); if (S.labels && S.labels[i]) say(S.labels[i], x, y1 + 40, TALL ? 44 : 36, (x1 - x0) / n - 8, 1); });
    else { const pt = i => [x0 + 20 + i * (x1 - x0 - 60) / (n - 1), yy(P0[i])], m = k * (n - 1), q = Math.floor(m); let dd = 'M' + pt(0).join(' '); for (let i = 1; i <= q; i++) dd += ' L' + pt(i).join(' '); let e = pt(Math.min(q, n - 1)); if (q < n - 1) { const a = pt(q), b = pt(q + 1), f = m - q; e = [lerp(a[0], b[0], f), lerp(a[1], b[1], f)]; dd += ' L' + e.join(' '); } sh(dd, null, 22, K.ink); sh(dd, null, 12, col); const a = pt(Math.min(q, n - 2)), b = pt(Math.min(q + 1, n - 1)); K.w = 6; person(e[0], e[1] - 8, V.s * .42, {t: u, pose: k >= 1 ? (up ? 'cheer' : 'sad') : 'run', mood: k >= 1 ? (up ? 'excited' : 'sad') : 'happy', who: whoOf((S.actor || {}).name, 0), look: F.look}); if (S.labels) S.labels.slice(0, n).forEach((l, i) => l && say(l, pt(i)[0], y1 + 40, TALL ? 42 : 34, (x1 - x0) / n + 10, 1)); }
    if (S.note) pop(u, Math.max(.8, cue(S, S.note, 3, 4)), up ? x0 + (x1 - x0) * .32 : x1 - (x1 - x0) * .3, top + 90 * V.k, () => { const [s, L] = fit(S.note, TALL ? 60 : 50, 380 * (TALL ? 1 : 1.2), 2); c.font = font(s); const bw = Math.max(...L.map(l => c.measureText(l).width)) + 54, bh = L.length * s * 1.04 + 28; rr(-bw / 2, -bh / 2, bw, bh, 20, Y); say(S.note, 0, 2, s, 380 * (TALL ? 1 : 1.2), 2); }, {n: 41, rot: -.03}); },
  list(S, u, t) { const h = headline(S, u, DARK(S.bg)), it = (S.items || []).slice(0, 4), q = cues(S, it.map(x => x.text)), top = V.top + h + 20, room = V.g + (TALL ? 60 : 30) - top, rh = Math.min(room / it.length, 250 * (TALL ? 1 : .8)), y0 = top + (room - rh * it.length) / 2, wide = TALL || SQ, w = wide ? V.w : V.w * .64, cx = wide ? V.cx : V.r - w / 2;
    it.forEach((x, i) => pop(u, q[i], cx, y0 + rh * (i + .5), () => { const hh = rh * .84; rr(-w / 2, -hh / 2, w, hh, 28, '#fff'); el(-w / 2 + hh * .56, 0, hh * .43, hh * .43, [('#ffe9b8'), '#d9ecff', '#ffd9e8', '#daf3e1'][i % 4], 0); icon(ICONS[x.icon] ? x.icon : 'check', -w / 2 + hh * .56, 0, hh * .74, u); say(x.text, -w / 2 + hh * 1.16, 2, (TALL ? 68 : 56), w - hh * 1.3, 2, {align: 'left'}); }, {n: i + 51, box: [w + 12, rh * .84 + 12]}));
    if (!wide) actor({pose: 'point', mood: 'happy', ...(S.actor || {}), talk: true}, V.l + V.w * .15, V.s, S, u, t, {}); },
  big(S, u, t) { const h = headline(S, u, DARK(S.bg)), q = cues(S, [S.text])[0], top = V.top + h, a = S.actor, s = V.s * (TALL ? (S.sub ? .68 : .78) : .8), m = String(S.text || '').match(/\d[\d,.]*/), k = ease((u - q) / .9); let tx = String(S.text || ''); if (m && u < q + .9) { const v = parseFloat(m[0].replace(/,/g, '')), dec = (m[0].split('.')[1] || '').length; if (isFinite(v)) tx = tx.replace(m[0], (v * k).toLocaleString('en-US', {minimumFractionDigits: dec, maximumFractionDigits: dec, useGrouping: m[0].includes(',')})); }
    const bigY = a ? (TALL ? top + (V.g - s - top) * .5 - (S.sub ? 70 : 0) : (top + V.g) / 2 - (S.sub ? 40 : 0)) : (top + V.g) / 2 - 30, bx = a && !TALL ? V.cx + 200 * V.k : V.cx, bw = a && !TALL ? V.w * .6 : V.w;
    pop(u, q, bx, bigY, () => { const [z] = fit(S.text, TALL ? (S.sub && a ? 200 : 250) : 210, bw - 60, 2), hh = say(tx, 0, 0, z, bw - 20, 2, {color: STICK ? '#7b2dff' : R, out: DARK(S.bg) ? '#fff' : '#fff'}); if (S.sub) say(S.sub, 0, hh / 2 + 24, TALL ? 70 : 60, bw - 40, 2, {v: 'top', out: DARK(S.bg) ? '#171330' : null, color: DARK(S.bg) ? '#fff' : TXT()}); }, {n: 61, d: .5});
    if (a) actor({...a, talk: true}, TALL ? (S.icon ? V.cx - 190 : V.cx) : V.l + V.w * .14, s, S, u, t, {}); if (S.icon && (TALL || !a)) pop(u, q + .25, TALL ? (a ? V.cx + 210 : V.cx) : V.r - 160, a || TALL ? V.g - 150 * V.k : V.g - 130, () => icon(S.icon, 0, 0, (a ? 300 : 340) * V.k, u), {n: 63}); },
  steps(S, u, t) { const h = headline(S, u, DARK(S.bg)), it = (S.items || []).slice(0, 4), n = it.length, q = cues(S, it.map(x => x.text)), top = V.top + h + 30, pos = i => TALL ? [V.l + 190 + (i % 2) * (V.w - 380), top + 130 + i * ((V.g - top - 60) / n)] : [V.l + V.w * (i + .5) / n, V.g - 330 * V.k + (i % 2) * 70 * V.k], r = (TALL ? 118 : Math.min(130, V.w / n * .32));
    for (let i = 1; i < n; i++) { const a = pos(i - 1), b = pos(i), k = ease((u - q[i] + .25) / .4); if (k > .02) { const L = Math.hypot(b[0] - a[0], b[1] - a[1]), ux = (b[0] - a[0]) / L, uy = (b[1] - a[1]) / L, p0 = r + 18, p1 = lerp(p0, L - r - 26, k); c.setLineDash([22, 20]); sh(`M${a[0] + ux * p0} ${a[1] + uy * p0} L${a[0] + ux * p1} ${a[1] + uy * p1}`, null, 10, DARK(S.bg) ? '#fff' : K.ink); c.setLineDash([]); at(a[0] + ux * p1, a[1] + uy * p1, 1, Math.atan2(uy, ux), () => sh('M-20 -22 L6 0 L-20 22', null, 10, DARK(S.bg) ? '#fff' : K.ink)); } }
    it.forEach((x, i) => { const [px, py] = pos(i), left = i % 2 === 0; pop(u, q[i], px, py, () => { el(0, 0, r, r, ['#ffe9b8', '#d9ecff', '#ffd9e8', '#daf3e1'][i % 4]); icon(ICONS[x.icon] ? x.icon : 'star', 0, 0, r * 1.35, u); el(-r * .72, -r * .72, 34 * V.k, 34 * V.k, STICK ? '#7b2dff' : R); say(String(i + 1), -r * .72, -r * .72 + 2, 48 * V.k, 90, 1, {color: '#fff'}); }, {n: i + 71, box: [r * 2.2, r * 2.2]}); if (u > q[i] + .12) { c.save(); c.globalAlpha = ease((u - q[i] - .12) / .3); const o = {out: DARK(S.bg) ? '#171330' : PAPER[S.bg] || '#fff', color: DARK(S.bg) ? '#fff' : TXT()}; if (TALL) say(x.text, left ? px + r + 34 : px - r - 34, py, 64, V.w - 2 * r - 90, 3, {...o, align: left ? 'left' : 'right'}); else say(x.text, px, py + r + 56, 54, V.w / n - 24, 2, o); c.restore(); } }); },
  object(S, u, t) { const h = headline(S, u, DARK(S.bg)), top = V.top + h, cy = (top + V.g) / 2, sz = Math.min(V.w * .62, (V.g - top) * .62), lab = (S.labels || []).slice(0, 3), q = cues(S, lab), spots = TALL ? [[-.31, -.46], [.31, .5], [-.3, .56]] : [[-.36, -.3], [.36, -.05], [-.35, .34]];
    pop(u, .1, V.cx, cy, () => icon(S.icon, 0, 0, sz * (1 + .02 * Math.sin(u * 2)), u), {n: 81, d: .5, box: [sz * 1.06, sz * 1.06]});
    lab.forEach((x, i) => { const [a, b] = spots[i], [z, L] = fit(x, TALL ? 62 : 56, V.w * (TALL ? .46 : .3), 2); c.font = font(z); const bw = Math.max(...L.map(l => c.measureText(l).width)) + 50, bh = L.length * z * 1.04 + 30, px = clamp(V.cx + a * V.w, V.l + bw / 2, V.r - bw / 2), py = cy + b * (V.g - top) * .82, k = ease((u - q[i]) / .35); if (k > .02) { const ex = V.cx + a * sz * .5, ey = cy + b * sz * .42; sh(`M${px} ${py} Q${(px + ex) / 2} ${(py + ey) / 2 - 40} ${lerp(px, ex, k)} ${lerp(py, ey, k)}`, null, 8, DARK(S.bg) ? '#fff' : K.ink); el(lerp(px, ex, k), lerp(py, ey, k), 11, 11, R, 5); } pop(u, q[i], px, py, () => { rr(-bw / 2, -bh / 2, bw, bh, 20, Y); say(x, 0, 2, z, V.w * (TALL ? .46 : .3), 2); }, {n: 91 + i}); });
    if (S.actor && !TALL) actor({...S.actor, talk: true}, V.l + 90, V.s * .7, S, u, t, {}); },
};
// ---------------------------------------------------------------- one frame
function captions(t) {
  if (!F.captions) return; const g = F.groups; let q = null; for (const x of g) if (t >= x[0] - .04 && t < x[1]) { q = x; break; } if (!q) return;
  const size = TALL ? 74 : 60, k = .9 + .1 * ease((t - q[0] + .04) / .12), txt = q[2].map(w => w[2]).join(' '); let s = size; c.save(); c.font = font(s); const mw = W * .88; while (c.measureText(txt).width > mw && s > 30) { s *= .95; c.font = font(s); }
  c.translate(W / 2, V.cap); c.scale(k, k); c.textAlign = 'left'; c.textBaseline = 'middle'; c.lineJoin = 'round'; const tw = c.measureText(txt).width; rr(-tw / 2 - 30, -s * .74, tw + 60, s * 1.42, 24, 'rgba(20,16,32,.86)', 0); let x = -tw / 2; for (const w of q[2]) { c.fillStyle = t >= w[0] - .03 && t <= w[1] + .1 ? (STICK ? '#ff8fd0' : Y) : '#fff'; c.fillText(w[2], x, 3); x += c.measureText(w[2] + ' ').width; } c.restore();
}
function inside(S, t) {
  const u = t - S.start, d = S.end - S.start, k = 1 + .035 * inout(u / d); K.ink = '#1b1722'; K.w = 6;
  const bx = STICK ? WIN : {x: 0, y: 0, w: W, h: H}; place(S.bg, t, bx.x, bx.y, bx.w, bx.h, V.g, ['list', 'steps', 'object', 'compare', 'chart'].includes(S.layout));
  c.save(); c.translate(V.cx, V.g); c.scale(k, k); c.translate(-V.cx, -V.g); (LAY[S.layout] || LAY.act)(S, u, t); c.restore();
}
const WIN = TALL ? {x: 40, y: 236, w: W - 80, h: 1250} : SQ ? {x: 30, y: 84, w: W - 60, h: 806} : {x: 60, y: 84, w: W - 120, h: 826};
if (STICK) { V.top = WIN.y + (TALL ? 76 : 50); V.g = WIN.y + WIN.h - (TALL ? 110 : 76); if (TALL) V.s = 640; V.cap = TALL ? 1640 : SQ ? 975 : 988; }
function desk(t) {                               // the computer desktop around the drawing window
  const g = c.createLinearGradient(0, 0, W * .3, H); g.addColorStop(0, '#2a1650'); g.addColorStop(.55, '#7a2f8f'); g.addColorStop(1, '#ff7ea8'); c.fillStyle = g; c.fillRect(0, 0, W, H); el(W * .74, H * .8, H * .1, H * .1, '#ffd9a0', 0);
  for (let j = 0; j < 3; j++) { let d = `M0 ${H}`; for (let i = 0; i <= 12; i++) d += ` L${i * W / 12} ${H * (.86 + j * .045) - (40 + 90 * rnd(i + j * 20)) * (1 - j * .22)}`; sh(d + ` L${W} ${H} Z`, ['#5a2a78', '#43205f', '#2c1446'][j], 0); }
}
function frame() {
  const b = WIN; c.save(); rr(b.x - 4, b.y - 62, b.w + 8, b.h + 70, 20, null, 0); rr(b.x + 6, b.y - 46, b.w, b.h + 58, 20, 'rgba(15,5,35,.35)', 0); rr(b.x, b.y - 56, b.w, b.h + 60, 20, '#241b3d', 0); [R, Y, G].forEach((q, i) => el(b.x + 34 + i * 34, b.y - 28, 11, 11, q, 0)); c.fillStyle = '#cfc6ea'; c.font = '800 28px Pop'; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText((F.title || 'untitled') + '.anim', b.x + b.w / 2, b.y - 26); c.restore();
}
function timeline(t) {
  const b = WIN, y = b.y + b.h; c.save(); rr(b.x, y - 34, b.w, 38, 0, '#241b3d', 0); const x0 = b.x + 24, w = b.w - 48; rr(x0, y - 21, w, 9, 5, '#4a3d70', 0); F.scenes.forEach((s, i) => rr(x0 + w * s.start / F.total + 2, y - 23, Math.max(3, w * (s.end - s.start) / F.total - 4), 13, 5, ['#8f74ff', '#ff6db5', '#5ec8ff', '#ffc45e'][i % 4], 0)); const x = x0 + w * t / F.total; sh(`M${x} ${y - 32} V${y}`, null, 5, '#fff'); el(x, y - 32, 8, 8, '#ff4fa3', 3, '#fff'); c.restore();
}
function cursor(S, t) {                          // the mouse pointer drags the next picture in
  const u = t - S.start, q = cues(S, (S.items || []).map(x => x.text).concat(S.labels && S.layout === 'object' ? S.labels : [], S.icon ? [S.icon] : [])), n = q.findIndex(x => u < x + .5), i = n < 0 ? q.length : n, spot = j => [V.l + V.w * (.3 + .55 * rnd(S.start + j * 3.1)), lerp(V.top + 260, V.g - 60, rnd(S.start * 2 + j * 5.7))], a = spot(i), b = spot(i + 1), k = inout((u - (q[i - 1] || 0)) / 1.1), x = lerp(a[0], b[0], k) + 6 * Math.sin(t * 2), y = lerp(a[1], b[1], k) + 5 * Math.cos(t * 1.7); at(x, y, 1.25, 0, () => sh('M0 0 L0 58 L14 45 L24 68 L35 63 L25 41 L44 40 Z', '#fff', 5));
}
window.renderAt = t => {
  c.setTransform(1, 0, 0, 1, 0, 0); c.globalAlpha = 1; t = clamp(t, 0, F.total - .001); let i = F.scenes.findIndex(s => t < s.end); if (i < 0) i = F.scenes.length - 1; const S = F.scenes[i], u = t - S.start;
  if (STICK) { desk(t); frame(); c.save(); const q = new Path2D(); q.rect(WIN.x, WIN.y, WIN.w, WIN.h - 34); c.clip(q); }
  const slide = i && u < .26 ? 1 - inout(u / .26) : 0, w = STICK ? WIN.w : W;
  if (slide > 0) { c.save(); c.translate(-(1 - slide) * w, 0); inside(F.scenes[i - 1], S.start - .002); c.restore(); }
  c.save(); if (slide > 0) c.translate(slide * w, 0); inside(S, t); if (STICK) cursor(S, t); c.restore();
  if (STICK) { c.restore(); timeline(t); }
  captions(t);
};
// when things appear, for the sound effects
window.events = () => { const out = []; F.scenes.forEach((S, i) => { if (i) out.push([S.start, 'whoosh']); const L = (S.items || []).map(x => x.text), add = (q, k) => out.push([S.start + q, k]); if (S.layout === 'list' || S.layout === 'steps') cues(S, L).forEach(q => add(q, 'pop')); else if (S.layout === 'object') cues(S, S.labels || []).forEach(q => add(q, 'pop')); else if (S.layout === 'compare') cues(S, [(S.left || {}).label, (S.right || {}).label]).forEach(q => add(q, 'pop')); else if (S.layout === 'big') add(cues(S, [S.text])[0], 'thud'); else if (S.layout === 'chart') add(.5, 'scribble'); else { if (S.icon) add(cue(S, S.icon, 1, 3), 'pop'); if (S.say) add(cue(S, S.say, 1, 4), 'pop'); if (S.layout === 'two' && S.say_a) add(cue(S, S.say_a, 0, 2), 'pop'); } const p = ((S.actor || {}).pose || ''); if (p === 'jump') add(.3, 'boing'); }); return out; };
Promise.all(['400 40px Hand', '800 40px Pop'].map(f => document.fonts.load(f, 'Aañőž'))).then(() => { window.ready = true; if (!/render=1/.test(location.search)) { const t0 = performance.now(); (function go() { window.renderAt(((performance.now() - t0) / 1000) % F.total); requestAnimationFrame(go); })(); } });
