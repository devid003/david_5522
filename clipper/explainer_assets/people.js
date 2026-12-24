// The cast: a doodle person and a stickman, posed with angles measured from straight down (positive = to the front).
'use strict';
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v)), lerp = (a, b, k) => a + (b - a) * k;
const ease = k => { k = clamp(k); return 1 - Math.pow(1 - k, 3); }, inout = k => { k = clamp(k); return k < .5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2; };
const back = k => { k = clamp(k); const q = 1.9; return k <= 0 ? 0 : 1 + (q + 1) * Math.pow(k - 1, 3) + q * Math.pow(k - 1, 2); };
function poseOf(name, t) {
  const s = Math.sin, br = s(t * 2.4) * .03, w = t * 8.4;
  const P0 = {l: [-.2 + br, -.12], r: [.2 - br, .16], ll: [-.12, -.1], lr: [.12, .1], lean: 0, dy: 0, rot: 0, tilt: 0};
  switch (name) {
    case 'walk': return {...P0, l: [-.6 * s(w), -.6 * s(w) + .35], r: [.6 * s(w), .6 * s(w) + .35], ll: [.52 * s(w), .52 * s(w) - .4 * Math.max(0, -Math.cos(w))], lr: [-.52 * s(w), -.52 * s(w) - .4 * Math.max(0, Math.cos(w))], lean: .06, dy: -.012 * Math.abs(Math.cos(w))};
    case 'run': { const q = t * 13; return {...P0, l: [-1.1 * s(q), -1.1 * s(q) + 1.4], r: [1.1 * s(q), 1.1 * s(q) + 1.4], ll: [.95 * s(q), .95 * s(q) - 1.1 * Math.max(0, -Math.cos(q)) - .2], lr: [-.95 * s(q), -.95 * s(q) - 1.1 * Math.max(0, Math.cos(q)) - .2], lean: .26, dy: -.045 * Math.abs(Math.cos(q))}; }
    case 'point': return {...P0, r: [1.75 + .06 * s(t * 5), 1.8 + .06 * s(t * 5)], l: [-.35, .45], tilt: .04};
    case 'think': return {...P0, r: [.75, 2.75], l: [.35, 1.45], tilt: .1 + .03 * s(t * 1.7)};
    case 'shrug': { const q = .12 * s(t * 4); return {...P0, l: [-.75, -2.05 - q], r: [.75, 2.05 + q], tilt: .1 * s(t * 2), dy: -.008}; }
    case 'cheer': { const h = Math.abs(s(t * 7)); return {...P0, l: [-2.55 - .2 * h, -2.8], r: [2.55 + .2 * h, 2.8], dy: -.09 * h, ll: [-.25 * h - .1, -.1 + .3 * h], lr: [.25 * h + .1, .1 - .3 * h]}; }
    case 'sad': return {...P0, l: [-.05, .03], r: [.1, .14], lean: .1, tilt: .28, dy: .01};
    case 'panic': { const q = t * 22; return {...P0, l: [-2.2 + .25 * s(q), -2.9 + .3 * s(q)], r: [2.2 + .25 * s(q + 1), 2.9 + .3 * s(q + 1)], ll: [-.3, -.1], lr: [.3, .1], rot: .03 * s(q)}; }
    case 'sit': return {...P0, ll: [1.35, .05], lr: [1.5, .12], l: [.35, 1.05], r: [.5, 1.2], dy: .16};
    case 'push': { const q = .05 * s(t * 9); return {...P0, l: [1.35 + q, 1.55], r: [1.5 + q, 1.6], lean: .38, ll: [-.75, -.6], lr: [.35, -.3]}; }
    case 'hold': return {...P0, r: [1.0, 2.0 + .05 * s(t * 3)], l: [-.25, .3]};
    case 'wave': return {...P0, r: [2.35, 2.7 + .45 * s(t * 11)], l: [-.25, -.1]};
    case 'talk': return {...P0, r: [.7 + .3 * s(t * 3.1), 1.7 + .45 * s(t * 4.3)], l: [-.45 + .25 * s(t * 2.7), .8 + .4 * s(t * 3.7)], tilt: .05 * s(t * 2.9)};
    case 'angry': return {...P0, l: [-.95, .75], r: [.95, -.75], lean: .1, dy: .004 * s(t * 40)};
    case 'climb': { const q = s(t * 6); return {...P0, l: [2.5 + .4 * q, 2.9], r: [2.5 - .4 * q, 2.9], ll: [.7 + .5 * q, -.2], lr: [.7 - .5 * q, -.2], lean: .12}; }
    case 'fall': return {...P0, l: [-2.3 + .4 * s(t * 12), -2.7], r: [2.3 + .4 * s(t * 12 + 1), 2.7], ll: [-.7, -.2], lr: [.7, .2], rot: t * 1.6};
    case 'sleep': return {...P0, l: [-.1, .1], r: [.15, .3], rot: -Math.PI / 2};
    case 'jump': { const h = Math.max(0, s(t * 5.2)); return {...P0, dy: -.24 * h, l: [-1.4 - h, -1.7 - h], r: [1.4 + h, 1.7 + h], ll: [.3 + .5 * h, -.9 * h], lr: [.5 + .5 * h, -.8 * h]}; }
    default: return P0;
  }
}
const MOUTH = {happy: 'smile', excited: 'grin', sad: 'frown', angry: 'flat', shocked: 'o', scared: 'wavy', confused: 'skew', smug: 'smirk', neutral: 'flat', tired: 'flat'};
function face(r, mood, t, talk, seed, dark) {
  const ink = dark ? '#fff' : K.ink, look = .16 * r * Math.sin(t * .9 + seed), bl = ((t + seed * 1.7) % 3.3) < .12, lw = r * .06;
  const ex = r * .34, ey = -r * .06, off = r * .1;
  for (const s of [-1, 1]) {
    const x = off + look + s * ex;
    if (bl || mood === 'tired') sh(`M${x - r * .1} ${ey} h${r * .2}`, null, lw * 1.1, ink);
    else if (mood === 'shocked' || mood === 'scared') { el(x, ey, r * .17, r * .2, '#fff', lw, dark ? '#fff' : K.ink); el(x, ey, r * .06, r * .07, '#1b1722', 0); }
    else if (mood === 'excited') sh(`M${x - r * .11} ${ey + r * .05} Q${x} ${ey - r * .16} ${x + r * .11} ${ey + r * .05}`, null, lw * 1.2, ink);
    else el(x, ey, r * .065, r * .1, ink, 0);
    if (mood === 'angry') sh(`M${x - r * .15} ${ey - r * (s < 0 ? .3 : .18)} L${x + r * .15} ${ey - r * (s < 0 ? .18 : .3)}`, null, lw * 1.3, ink);
    if (mood === 'sad' || mood === 'scared') sh(`M${x - r * .15} ${ey - r * (s < 0 ? .22 : .34)} L${x + r * .15} ${ey - r * (s < 0 ? .34 : .22)}`, null, lw, ink);
    if (mood === 'confused' || mood === 'smug') sh(`M${x - r * .14} ${ey - r * (s < 0 ? .24 : .4)} h${r * .28}`, null, lw, ink);
  }
  const mx = off + look, my = r * .4, k = MOUTH[mood] || 'flat';
  if (talk > .1) { el(mx, my, r * .16, r * (.05 + .15 * talk), dark ? '#2a1230' : '#7a2435', lw, ink); return; }
  if (k === 'smile') sh(`M${mx - r * .22} ${my - r * .05} Q${mx} ${my + r * .2} ${mx + r * .22} ${my - r * .05}`, null, lw, ink);
  else if (k === 'grin') sh(`M${mx - r * .26} ${my - r * .08} H${mx + r * .26} Q${mx} ${my + r * .34} ${mx - r * .26} ${my - r * .08} Z`, '#fff', lw, ink);
  else if (k === 'frown') sh(`M${mx - r * .2} ${my + r * .1} Q${mx} ${my - r * .12} ${mx + r * .2} ${my + r * .1}`, null, lw, ink);
  else if (k === 'o') el(mx, my + r * .04, r * .11, r * .16, dark ? '#2a1230' : '#7a2435', lw, ink);
  else if (k === 'wavy') sh(`M${mx - r * .22} ${my} q${r * .07} ${-r * .1} ${r * .15} 0 t${r * .15} 0 t${r * .15} 0`, null, lw, ink);
  else if (k === 'skew') sh(`M${mx - r * .16} ${my + r * .06} L${mx + r * .18} ${my - r * .06}`, null, lw, ink);
  else if (k === 'smirk') sh(`M${mx - r * .16} ${my + r * .02} Q${mx + r * .06} ${my + r * .1} ${mx + r * .22} ${my - r * .1}`, null, lw, ink);
  else sh(`M${mx - r * .17} ${my} h${r * .34}`, null, lw, ink);
}
const HAIR = {
  short: (r, h) => sh(`M${-r * .98} ${-r * .12} Q${-r * 1.08} ${-r * 1.12} 0 ${-r * 1.13} Q${r * 1.02} ${-r * 1.1} ${r * .96} ${-r * .2} Q${r * .72} ${-r * .62} ${r * .3} ${-r * .66} Q${-r * .5} ${-r * .55} ${-r * .98} ${-r * .12} Z`, h),
  spiky: (r, h) => sh(`M${-r} ${-r * .1} L${-r * 1.12} ${-r * .72} L${-r * .74} ${-r * .72} L${-r * .7} ${-r * 1.28} L${-r * .26} ${-r * .98} L${r * .06} ${-r * 1.42} L${r * .3} ${-r * 1} L${r * .82} ${-r * 1.2} L${r * .74} ${-r * .74} L${r * 1.06} ${-r * .6} L${r * .94} ${-r * .24} Q${r * .5} ${-r * .66} 0 ${-r * .62} Q${-r * .6} ${-r * .56} ${-r} ${-r * .1} Z`, h),
  long: (r, h) => sh(`M${-r * .98} ${-r * .1} Q${-r * 1.05} ${-r * 1.14} 0 ${-r * 1.14} Q${r * 1.06} ${-r * 1.1} ${r * .98} ${-r * .1} Q${r * .6} ${-r * .5} ${r * .1} ${-r * .72} Q${-r * .4} ${-r * .4} ${-r * .98} ${-r * .1} Z`, h),
  bun: (r, h) => { el(-r * .1, -r * 1.24, r * .32, r * .3, h); HAIR.long(r, h); },
  curly: (r, h) => { for (let i = 0; i < 8; i++) { const a = Math.PI * (1.03 + i * .134); el(Math.cos(a) * r * .92, Math.sin(a) * r * .86, r * .3, r * .3, h, K.w * .8); } el(0, -r * .72, r * .72, r * .24, h, 0); },
  bald: () => {},
  cap: (r, h) => { sh(`M${-r * .98} ${-r * .3} Q${-r * .96} ${-r * 1.16} 0 ${-r * 1.16} Q${r * .96} ${-r * 1.16} ${r * .98} ${-r * .3} Z`, h); sh(`M${r * .5} ${-r * .36} Q${r * 1.5} ${-r * .46} ${r * 1.6} ${-r * .2} Q${r * 1.1} ${-r * .2} ${r * .5} ${-r * .28} Z`, h); },
};
// one person: feet at (x, y), `s` = height. who = {hair, haircolor, shirt, pants}
function person(x, y, s, o) {
  const {t, pose = 'stand', mood = 'neutral', talk = 0, flip = false, who = {}, prop = '', seed = 0, look = 'doodle'} = o;
  const p = poseOf(pose, t + seed), stick = look === 'stickman', w0 = K.w;
  const L = stick ? {r: .125, head: -.86, neck: -.735, hip: -.385, u: .165, f: .155, th: .195, sn: .19, lw: .062} : {r: .205, head: -.755, neck: -.56, hip: -.25, u: .125, f: .12, th: .125, sn: .125, lw: .017};
  K.w = Math.max(4, s * .0105);
  c.save(); c.translate(x, y); if (flip) c.scale(-1, 1);
  if (pose !== 'sleep' && pose !== 'fall') { c.globalAlpha *= .16; el(0, s * .012, s * (.17 + .3 * p.dy), s * .02, '#000', 0); c.globalAlpha /= .16; }
  c.translate(0, p.dy * s);
  if (pose === 'fall') { c.translate(0, -s * .5); c.rotate(p.rot); c.translate(0, s * .5); }
  else if (pose === 'sleep') { c.translate(s * .42, -s * .1); c.rotate(p.rot); }
  else if (p.rot) c.rotate(p.rot);
  const hipY = L.hip * s, lean = p.lean, tx = (yy) => Math.sin(lean) * (hipY - yy), T = yy => [tx(yy), hipY + (yy - hipY) * Math.cos(lean)];
  const limb = (x0, y0, a, l1, l2) => { const x1 = x0 + Math.sin(a[0]) * l1 * s, y1 = y0 + Math.cos(a[0]) * l1 * s; return [x1, y1, x1 + Math.sin(a[1]) * l2 * s, y1 + Math.cos(a[1]) * l2 * s]; };
  const [nx, ny] = T(L.neck * s), [hx, hy0] = T(L.head * s), hy = hy0, skin = '#ffffff';
  const grad = () => { if (who.c1) return who.c1; const g = c.createLinearGradient(0, -s, 0, 0); g.addColorStop(0, who.top || '#ff4fa3'); g.addColorStop(1, who.bot || '#7b2dff'); return g; };
  const line = (q, col, w) => { sh(q, null, w, col); };
  const shX = stick ? 0 : .085 * s, hpX = stick ? 0 : .045 * s, shY = ny + (stick ? .035 : .045) * s;
  const arms = {l: limb(nx - shX, shY, p.l, L.u, L.f), r: limb(nx + shX, shY, p.r, L.u, L.f)}, legs = {l: limb(-hpX, hipY, p.ll, L.th, L.sn), r: limb(hpX, hipY, p.lr, L.th, L.sn)};
  const seg = (x0, y0, q) => `M${x0} ${y0} L${q[0]} ${q[1]} L${q[2]} ${q[3]}`;
  if (stick) {
    const col = grad(), w = L.lw * s;
    c.save(); c.shadowColor = 'rgba(40,10,70,.25)'; c.shadowBlur = 0; c.shadowOffsetY = 4;
    line(seg(nx, shY, arms.l), col, w); line(seg(0, hipY, legs.l), col, w); line(seg(0, hipY, legs.r), col, w); line(`M0 ${hipY} L${nx} ${ny}`, col, w * 1.12); c.restore();
    c.save(); c.translate(hx, hy); c.rotate(p.tilt); el(0, 0, L.r * s, L.r * s, col, 0); face(L.r * s, mood, t, talk, seed, true);
    if (who.hair && who.hair !== 'bald') { K.w = s * .006; HAIR[who.hair in HAIR ? who.hair : 'cap'](L.r * s, who.haircolor || '#2a1f45'); } c.restore();
    line(seg(nx, shY, arms.r), col, w);
  } else {
    const sleeve = (x0, y0, q, front) => { line(seg(x0, y0, q), K.ink, K.w * 1.15); line(`M${x0} ${y0} L${lerp(x0, q[0], .62)} ${lerp(y0, q[1], .62)}`, K.ink, s * .066); line(`M${x0} ${y0} L${lerp(x0, q[0], .62)} ${lerp(y0, q[1], .62)}`, who.shirt || '#ffc83d', s * .046); el(q[2], q[3], s * .017, s * .017, skin, K.w * .8); };
    const leg = (x0, q) => { line(seg(x0, hipY, q), K.ink, s * .064); line(seg(x0, hipY, q), who.pants || '#5b6b9a', s * .044); sh(`M${q[2] - s * .03} ${q[3] + s * .012} q${s * .01} ${-s * .035} ${s * .04} ${-s * .024} q${s * .05} ${s * .004} ${s * .052} ${s * .026} Z`, '#3a3446', K.w * .8); };
    sleeve(nx - shX * .8, shY, arms.l);
    leg(-hpX, legs.l); leg(hpX, legs.r);
    const w = .115 * s, b = .1 * s;
    sh(`M${nx - w * .8} ${ny} Q${nx} ${ny - s * .02} ${nx + w * .8} ${ny} Q${nx + w * 1.02} ${ny + s * .04} ${b} ${hipY + s * .03} Q0 ${hipY + s * .05} ${-b} ${hipY + s * .03} Q${nx - w * 1.04} ${ny + s * .04} ${nx - w * .8} ${ny} Z`, who.shirt || '#ffc83d');
    if (who.tie) sh(`M${nx - s * .014} ${ny + s * .01} h${s * .028} l${s * .016} ${s * .15} l${-s * .03} ${s * .034} l${-s * .03} ${-s * .034} Z`, who.tie, K.w * .7);
    c.save(); c.translate(hx, hy); c.rotate(p.tilt); const r = L.r * s;
    if (who.hair === 'long' || who.hair === 'bun') sh(`M${-r * .96} ${-r * .3} Q${-r * 1.3} ${r * .8} ${-r * .9} ${r * 1.12} Q0 ${r * 1.3} ${r * .86} ${r * 1.1} Q${r * 1.26} ${r * .7} ${r * .96} ${-r * .3} Z`, who.haircolor || '#4a3428');
    sh(`M${-r * .99} ${r * .06} C${-r * 1.03} ${-r * .62} ${-r * .6} ${-r * 1.02} ${r * .02} ${-r * 1} C${r * .66} ${-r * 1} ${r * 1.02} ${-r * .55} ${r * .99} ${r * .08} C${r * .98} ${r * .66} ${r * .56} ${r * .95} ${-r * .02} ${r * .96} C${-r * .62} ${r * .95} ${-r * .97} ${r * .6} ${-r * .99} ${r * .06} Z`, skin);
    face(r, mood, t, talk, seed, false); (HAIR[who.hair] || HAIR.short)(r, who.haircolor || '#4a3428');
    if (mood === 'sad' || mood === 'scared') { const q = ((t * .8 + seed) % 1); el(r * .62, -r * .05 + q * r * .7, r * .06, r * .1 * (1 - q * .5), B, K.w * .5); }
    c.restore();
    sleeve(nx + shX * .8, shY, arms.r);
  }
  if (prop && ICONS[prop]) { const k = K.w; K.w = 6; at(arms.r[2] + s * .03, arms.r[3] - s * .1, [(flip ? -1 : 1) * s * .24 / 200, s * .24 / 200], .06 * Math.sin(t * 3), () => ICONS[prop](t)); K.w = k; }
  if (pose === 'sleep') for (let i = 0; i < 3; i++) { const q = (t * .5 + i / 3) % 1; c.save(); c.globalAlpha *= 1 - q; c.rotate(Math.PI / 2); if (flip) c.scale(-1, 1); c.fillStyle = K.ink; c.font = `800 ${s * (.05 + .05 * q)}px Pop`; c.fillText('z', (flip ? -1 : 1) * s * (-.72 - .1 * q), -s * (.3 + .3 * q)); c.restore(); }
  c.restore(); K.w = w0;
}
