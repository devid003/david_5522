// ---------- speed: canvas blur / drop-shadow filters take ~7 s per frame without a GPU (200x slower), so they are
// turned off here. Everything else draws the same. ----------
(function () {
  const P = CanvasRenderingContext2D.prototype, d = Object.getOwnPropertyDescriptor(P, 'filter');
  if (!d || !d.set) return;
  Object.defineProperty(P, 'filter', {
    configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v == null ? 'none' : v).replace(/(blur|drop-shadow)\([^)]*\)/g, '').trim() || 'none'); },
  });
})();

// ---------- everyday sets and props (same look as env.js: ink outlines, flat colour + soft shade) ----------
// All take (ctx, x, y, s) with (x, y) = bottom centre on the ground, s = scale (1 = about a person's height 330 px).
// tint 0..1 darkens towards night / shadow.  Draw back to front: sky/room, far set, ground, props, people.

function drawGround(ctx, y, kind = 'grass', t = 0, tint = 0) {
  const c = { grass: ['#7cc95a', '#5aa943'], road: ['#8d8f97', '#6f717a'], floor: ['#d9a86c', '#c08b52'], sand: ['#f2d79a', '#e2bf78'],
    tile: ['#e9e4da', '#cfc8bb'], dirt: ['#b98a5a', '#9c7046'], snow: ['#f4f8fb', '#d8e4ee'] }[kind] || ['#7cc95a', '#5aa943'];
  const g = ctx.createLinearGradient(0, y, 0, y + 1200); g.addColorStop(0, mix(c[0], '#120a0c', tint)); g.addColorStop(1, mix(c[1], '#120a0c', tint));
  ctx.fillStyle = g; ctx.fillRect(-2000, y, 5080, 4000); line(ctx, -2000, y, 3080, y, 6);
  ctx.save(); ctx.globalAlpha = .25; ctx.strokeStyle = mix(c[1], '#000', .3 + tint); ctx.lineWidth = 4;
  if (kind === 'road') { for (let i = -6; i < 12; i++) { ctx.fillStyle = '#f5f1e6'; ctx.globalAlpha = .8; ctx.fillRect(i * 260 - (t * 0) % 260, y + 220, 130, 22); } }
  else if (kind === 'floor' || kind === 'tile') { for (let i = 1; i < 10; i++) line(ctx, -2000, y + i * i * 14, 3080, y + i * i * 14, 3, mix(c[1], '#000', .3)); }
  else { const R = rng(7); for (let i = 0; i < 60; i++) { const gx = R() * 1400 - 160, gy = y + 30 + R() * 700; ctx.beginPath(); ctx.moveTo(gx, gy); ctx.lineTo(gx + 8, gy - 22); ctx.lineTo(gx + 16, gy); ctx.stroke(); } }
  ctx.restore();
}

function drawHills(ctx, y, cols = ['#9fd97f', '#7cc95a'], tint = 0) {
  cols.forEach((c, k) => {
    ctx.beginPath(); ctx.moveTo(-600, y + 40);
    for (let x = -600; x <= 1700; x += 60) ctx.lineTo(x, y - 120 + k * 70 - Math.sin(x / (260 - k * 60) + k * 2) * (90 - k * 30));
    ctx.lineTo(1700, y + 400); ctx.lineTo(-600, y + 400); ctx.closePath(); fillStroke(ctx, mix(c, '#120a0c', tint), 5);
  });
}

function drawMountains(ctx, y, tint = 0) {
  [[-200, 620, '#8fa6c9'], [300, 760, '#7c93b8'], [820, 680, '#8fa6c9']].forEach(([mx, h, c]) => {
    path(ctx, [[mx - 420, y], [mx, y - h], [mx + 420, y]]); fillStroke(ctx, mix(c, '#120a0c', tint), 5);
    path(ctx, [[mx - 110, y - h + 160], [mx, y - h], [mx + 110, y - h + 160], [mx + 40, y - h + 130], [mx - 20, y - h + 170]]); fillStroke(ctx, '#f6f8fb', 4);
  });
}

function drawTree(ctx, x, y, s = 1, kind = 'round', t = 0, tint = 0) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s); ctx.rotate(Math.sin(t * 1.3 + x) * .015);
  rrect(ctx, -22, -260, 44, 262, 12); fillStroke(ctx, mix('#9a6232', '#120a0c', tint), 5);
  if (kind === 'palm') {
    for (let i = 0; i < 6; i++) { const a = -Math.PI / 2 + (i - 2.5) * .55; ctx.save(); ctx.translate(0, -260); ctx.rotate(a + Math.PI / 2);
      ellipse(ctx, 0, -110, 40, 120); fillStroke(ctx, mix('#4fae4a', '#120a0c', tint), 5); ctx.restore(); }
  } else if (kind === 'pine') {
    for (let i = 0; i < 3; i++) { path(ctx, [[-170 + i * 35, -200 - i * 130], [0, -420 - i * 130], [170 - i * 35, -200 - i * 130]]); fillStroke(ctx, mix('#3f8f4f', '#120a0c', tint), 5); }
  } else {
    [[-90, -330, 110], [80, -340, 115], [0, -430, 130], [0, -300, 120]].forEach(([cx, cy, r]) => { circle(ctx, cx, cy, r); fillStroke(ctx, mix('#62b552', '#120a0c', tint), 5); });
    circle(ctx, -40, -420, 40); ctx.fillStyle = 'rgba(255,255,255,.18)'; ctx.fill();
  }
  ctx.restore();
}

function drawHouse(ctx, x, y, s = 1, o = {}) {
  const tint = o.tint || 0, wall = o.wall || '#f2d6a2', roof = o.roof || '#d8523a';
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  rrect(ctx, -260, -380, 520, 380, 6); fillStroke(ctx, mix(wall, '#120a0c', tint), 6);
  ctx.fillStyle = 'rgba(60,20,20,.12)'; ctx.fillRect(80, -380, 180, 380);
  path(ctx, [[-310, -370], [0, -620], [310, -370]]); fillStroke(ctx, mix(roof, '#120a0c', tint), 6);
  rrect(ctx, -60, -220, 120, 220, 8); fillStroke(ctx, mix('#8a5a2c', '#120a0c', tint), 5); circle(ctx, 35, -110, 8); ctx.fillStyle = INK; ctx.fill();
  for (const wx of [-180, 180]) { rrect(ctx, wx - 55, -300, 110, 100, 6); fillStroke(ctx, o.lit ? '#ffe28a' : mix('#9fd8f2', '#120a0c', tint), 5); line(ctx, wx, -300, wx, -200, 4); line(ctx, wx - 55, -250, wx + 55, -250, 4); }
  ctx.restore();
}

function drawBuilding(ctx, x, y, w, h, o = {}) {
  const tint = o.tint || 0, col = o.col || '#9fb3cf';
  rrect(ctx, x - w / 2, y - h, w, h, 4); fillStroke(ctx, mix(col, '#120a0c', tint), 5);
  ctx.save(); rrect(ctx, x - w / 2, y - h, w, h, 4); ctx.clip(); ctx.fillStyle = 'rgba(20,10,40,.14)'; ctx.fillRect(x + w * .15, y - h, w, h); ctx.restore();
  const R = rng(Math.round(x + h));
  for (let wy = y - h + 40; wy < y - 70; wy += 70) for (let wx = x - w / 2 + 30; wx < x + w / 2 - 50; wx += 60) {
    rrect(ctx, wx, wy, 34, 44, 4); ctx.fillStyle = o.night && R() > .45 ? '#ffd86b' : mix('#d9eef9', '#120a0c', tint + (o.night ? .6 : 0)); ctx.fill();
  }
  if (o.sign) { rrect(ctx, x - w * .38, y - h - 70, w * .76, 70, 10); fillStroke(ctx, '#e0392f', 5); text(ctx, o.sign, x, y - h - 35, 40, '#fff', null, 0, 'Poppins', 700); }
}

function drawCity(ctx, ground, o = {}) {
  const R = rng(o.seed || 3), cols = o.night ? ['#3a4470', '#2d3560', '#46507d'] : ['#9fb3cf', '#b8c7dd', '#8ea4c4', '#c9b8d8'];
  for (let i = 0; i < 9; i++) { const w = 150 + R() * 140, h = 380 + R() * 620; drawBuilding(ctx, -120 + i * 160 + R() * 40, ground, w, h, { col: cols[i % cols.length], night: o.night, tint: o.tint || 0 }); }
}

function drawRoom(ctx, floorY, o = {}) {
  const wall = o.wall || '#f3e3c8', tint = o.tint || 0;
  ctx.fillStyle = mix(wall, '#120a0c', tint); ctx.fillRect(-2000, -2000, 5080, floorY + 2000);
  ctx.fillStyle = 'rgba(80,40,20,.07)'; for (let i = -10; i < 30; i++) ctx.fillRect(i * 90, -2000, 40, floorY + 2000);
  rrect(ctx, -2000, floorY - 60, 5080, 60, 0); fillStroke(ctx, mix('#fbf6ee', '#120a0c', tint), 5);
  drawGround(ctx, floorY, o.floor || 'floor', 0, tint);
  if (o.window !== false) {
    const wx = o.windowX ?? 760, wy = floorY - 900;
    rrect(ctx, wx - 170, wy, 340, 400, 8); fillStroke(ctx, mix('#ffffff', '#120a0c', tint), 6);
    rrect(ctx, wx - 150, wy + 20, 300, 360, 4); const g = ctx.createLinearGradient(0, wy, 0, wy + 380);
    g.addColorStop(0, o.night ? '#1d2550' : '#5db7ef'); g.addColorStop(1, o.night ? '#3b3a78' : '#c9ecfb'); ctx.fillStyle = g; ctx.fill(); ctx.stroke();
    line(ctx, wx, wy + 20, wx, wy + 380, 5); line(ctx, wx - 150, wy + 200, wx + 150, wy + 200, 5);
  }
}

function drawTable(ctx, x, y, w = 420, h = 230, col = '#b9773e', tint = 0) {
  rrect(ctx, x - w / 2, y - h, w, 34, 8); fillStroke(ctx, mix(col, '#120a0c', tint), 5);
  for (const lx of [-w / 2 + 30, w / 2 - 54]) { rrect(ctx, x + lx, y - h + 30, 24, h - 30, 4); fillStroke(ctx, mix(col, '#2a1408', .25 + tint), 5); }
}
function drawChair(ctx, x, y, s = 1, flip = 1, col = '#c0473a') {
  ctx.save(); ctx.translate(x, y); ctx.scale(s * flip, s);
  rrect(ctx, -70, -320, 26, 320, 6); fillStroke(ctx, col, 5); rrect(ctx, -80, -150, 170, 26, 6); fillStroke(ctx, col, 5); rrect(ctx, 64, -130, 22, 130, 5); fillStroke(ctx, col, 5);
  ctx.restore();
}
function drawBed(ctx, x, y, s = 1) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  rrect(ctx, -300, -200, 600, 140, 14); fillStroke(ctx, '#7b8fd6', 5); rrect(ctx, -330, -330, 40, 330, 8); fillStroke(ctx, '#9a6232', 5);
  rrect(ctx, -280, -250, 150, 70, 30); fillStroke(ctx, '#fbf6ee', 5); rrect(ctx, -130, -230, 420, 60, 20); fillStroke(ctx, '#e8b84a', 5);
  ctx.restore();
}
function drawDoor(ctx, x, y, open = 0, col = '#9a6232') {
  rrect(ctx, x - 100, y - 400, 200, 400, 6); fillStroke(ctx, '#2b2226', 5);
  ctx.save(); ctx.translate(x - 100, y - 400); ctx.scale(1 - open * .8, 1); rrect(ctx, 0, 0, 200, 400, 6); fillStroke(ctx, col, 5); circle(ctx, 165, 210, 10); ctx.fillStyle = '#f2c94c'; ctx.fill(); ctx.restore();
}

function drawCar(ctx, x, y, s = 1, o = {}) {
  const col = o.col || '#2f63c9', t = o.t || 0, flip = o.flip || 1;
  ctx.save(); ctx.translate(x, y); ctx.scale(s * flip, s);
  if (o.jeep) {
    rrect(ctx, -300, -270, 600, 190, 14); fillStroke(ctx, col, 6); rrect(ctx, -320, -310, 640, 50, 12); fillStroke(ctx, '#f2b52a', 5);
    for (let i = 0; i < 5; i++) { rrect(ctx, -270 + i * 105, -245, 85, 70, 6); fillStroke(ctx, '#bfe6f8', 4); }
    rrect(ctx, 300, -200, 70, 110, 10); fillStroke(ctx, '#d8d8d8', 5);
    text(ctx, o.label || 'JEEP', 0, -110, 34, '#fff', INK, 6, 'Poppins', 700);
  } else {
    path(ctx, [[-300, -90], [-290, -190], [-150, -200], [-80, -290], [120, -290], [200, -200], [300, -180], [310, -90]]); fillStroke(ctx, col, 6);
    path(ctx, [[-60, -270], [100, -270], [160, -200], [-130, -200]]); fillStroke(ctx, '#bfe6f8', 5); line(ctx, 20, -270, 20, -200, 5);
    circle(ctx, 290, -160, 14); ctx.fillStyle = '#ffe28a'; ctx.fill(); ctx.stroke();
  }
  for (const wx of [-180, 190]) { ctx.save(); ctx.translate(wx, -80); ctx.rotate(-t * 8); circle(ctx, 0, 0, 62); fillStroke(ctx, '#2b2226', 5); circle(ctx, 0, 0, 26); fillStroke(ctx, '#c9c9c9', 4); line(ctx, -26, 0, 26, 0, 4); ctx.restore(); }
  ctx.restore();
}

function drawPhone(ctx, x, y, s = 1, o = {}) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s); ctx.rotate(o.rot || 0);
  rrect(ctx, -60, -120, 120, 240, 20); fillStroke(ctx, '#2b2226', 5);
  rrect(ctx, -50, -105, 100, 200, 10); ctx.fillStyle = o.screen || '#6ec3f2'; ctx.fill();
  if (o.text) text(ctx, o.text, 0, -10, 22, '#fff', null, 0, 'Poppins', 700);
  if (o.notif) { rrect(ctx, -46, -98, 92, 34, 8); ctx.fillStyle = '#fff'; ctx.fill(); circle(ctx, -32, -81, 8); ctx.fillStyle = '#e0392f'; ctx.fill(); }
  ctx.restore();
}
function drawLaptop(ctx, x, y, s = 1, screen = '#6ec3f2') {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  rrect(ctx, -170, -250, 340, 220, 12); fillStroke(ctx, '#3d3d46', 5); rrect(ctx, -150, -232, 300, 184, 6); ctx.fillStyle = screen; ctx.fill();
  path(ctx, [[-210, 0], [210, 0], [170, -30], [-170, -30]]); fillStroke(ctx, '#9a9aa6', 5);
  ctx.restore();
}
function drawMoney(ctx, x, y, s = 1, n = 3, t = 0) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  for (let i = 0; i < n; i++) { ctx.save(); ctx.translate(i * 14 - n * 7, -i * 12); ctx.rotate(-.08 + i * .05 + Math.sin(t * 2 + i) * .02);
    rrect(ctx, -110, -55, 220, 110, 10); fillStroke(ctx, '#5fb36b', 5); circle(ctx, 0, 0, 32); fillStroke(ctx, '#8fd39a', 4);
    text(ctx, '$', 0, 2, 40, '#2e7a3a', null, 0, 'Poppins', 700); ctx.restore(); }
  ctx.restore();
}
function drawCoin(ctx, x, y, r = 50, spin = 0) {
  ctx.save(); ctx.translate(x, y); ctx.scale(Math.max(.15, Math.abs(Math.cos(spin))), 1);
  circle(ctx, 0, 0, r); fillStroke(ctx, '#f2c94c', 5); circle(ctx, 0, 0, r * .7); fillStroke(ctx, '#f7dc7a', 4); ctx.restore();
}
function drawBook(ctx, x, y, s = 1, col = '#c0473a', open = 0) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  if (open) { path(ctx, [[-160, 0], [0, 20], [160, 0], [160, -200], [0, -180], [-160, -200]]); fillStroke(ctx, '#fbf6ee', 5); line(ctx, 0, -180, 0, 20, 4);
    for (let i = 0; i < 5; i++) { line(ctx, -130, -160 + i * 30, -30, -150 + i * 30, 3, '#b8ad9c'); line(ctx, 30, -150 + i * 30, 130, -160 + i * 30, 3, '#b8ad9c'); } }
  else { rrect(ctx, -110, -150, 220, 150, 8); fillStroke(ctx, col, 5); rrect(ctx, -100, -140, 26, 130, 4); ctx.fillStyle = 'rgba(255,255,255,.25)'; ctx.fill(); }
  ctx.restore();
}
function drawBoard(ctx, x, y, w = 700, h = 420, lines = [], o = {}) {
  rrect(ctx, x - w / 2 - 20, y - h - 20, w + 40, h + 40, 10); fillStroke(ctx, '#9a6232', 6);
  rrect(ctx, x - w / 2, y - h, w, h, 6); ctx.fillStyle = o.white ? '#fbfbf8' : '#2f5a45'; ctx.fill(); ctx.stroke();
  lines.forEach((l, i) => text(ctx, l, x, y - h + 80 + i * 80, 56, o.white ? INK : '#f3f1e6', null, 0, 'Poppins', 700));
}
function drawSign(ctx, x, y, label, col = '#f2b52a') {
  rrect(ctx, x - 10, y - 300, 20, 300, 4); fillStroke(ctx, '#9a6232', 5);
  const w = Math.max(200, label.length * 30 + 60); rrect(ctx, x - w / 2, y - 380, w, 100, 12); fillStroke(ctx, col, 5);
  text(ctx, label, x, y - 330, 44, INK, null, 0, 'Poppins', 700);
}
function drawClock(ctx, x, y, r = 120, t = 0, speed = 1) {
  circle(ctx, x, y, r); fillStroke(ctx, '#fbf6ee', 6);
  for (let i = 0; i < 12; i++) { const a = i / 12 * TAU; line(ctx, x + Math.sin(a) * r * .8, y - Math.cos(a) * r * .8, x + Math.sin(a) * r * .9, y - Math.cos(a) * r * .9, 4); }
  const m = t * speed * TAU, h = m / 12;
  line(ctx, x, y, x + Math.sin(h) * r * .5, y - Math.cos(h) * r * .5, 9); line(ctx, x, y, x + Math.sin(m) * r * .75, y - Math.cos(m) * r * .75, 6);
  circle(ctx, x, y, 10); ctx.fillStyle = INK; ctx.fill();
}
function drawHeart(ctx, x, y, s = 60, col = '#e0392f', beat = 0) {
  const k = s * (1 + .12 * Math.max(0, Math.sin(beat * 8)));
  ctx.beginPath(); ctx.moveTo(x, y + k * .9);
  ctx.bezierCurveTo(x - k * 1.6, y - k * .2, x - k * .7, y - k * 1.4, x, y - k * .5);
  ctx.bezierCurveTo(x + k * .7, y - k * 1.4, x + k * 1.6, y - k * .2, x, y + k * .9); fillStroke(ctx, col, 5);
}
function drawBubble(ctx, x, y, w, h, str, o = {}) {
  // speech bubble with tail pointing to (o.tx, o.ty); o.think for a cloud bubble
  if (o.think) { cloudShape(ctx, x, y, w / 2.2, 2); fillStroke(ctx, '#fff', 5); if (o.tx != null) { circle(ctx, lerp(x, o.tx, .6), lerp(y + h / 2, o.ty, .6), 18); fillStroke(ctx, '#fff', 4); circle(ctx, lerp(x, o.tx, .85), lerp(y + h / 2, o.ty, .85), 10); fillStroke(ctx, '#fff', 4); } }
  else {
    rrect(ctx, x - w / 2, y - h / 2, w, h, 40); fillStroke(ctx, '#fff', 5);
    if (o.tx != null) { path(ctx, [[x - 30, y + h / 2 - 4], [o.tx, o.ty], [x + 30, y + h / 2 - 4]], false); ctx.fillStyle = '#fff'; ctx.fill(); ctx.stroke(); ctx.fillRect(x - 28, y + h / 2 - 12, 56, 10); }
  }
  if (str) text(ctx, str, x, y, o.size || 52, INK, null, 0, 'Poppins', 700);
}
function drawArrow(ctx, x1, y1, x2, y2, col = '#e0392f', lw = 18) {
  const a = Math.atan2(y2 - y1, x2 - x1); line(ctx, x1, y1, x2 - Math.cos(a) * 40, y2 - Math.sin(a) * 40, lw, col);
  path(ctx, [[x2, y2], [x2 - Math.cos(a - .5) * 70, y2 - Math.sin(a - .5) * 70], [x2 - Math.cos(a + .5) * 70, y2 - Math.sin(a + .5) * 70]]); fillStroke(ctx, col, 5);
}
function drawMoonStars(ctx, x, y, r, t = 0) {
  circle(ctx, x, y, r); fillStroke(ctx, '#f6efc8', 5); circle(ctx, x + r * .35, y - r * .2, r * .8); ctx.fillStyle = '#1d2550'; ctx.fill();
  const R = rng(4); for (let i = 0; i < 30; i++) star5(ctx, R() * 1080, R() * 900, 6 + R() * 8 * (1 + .3 * Math.sin(t * 3 + i)), 0, '#fff6c2');
}
function drawRain(ctx, t, a = 1) {
  ctx.save(); ctx.globalAlpha = .5 * a; ctx.strokeStyle = '#cfe6ff'; ctx.lineWidth = 4; const R = rng(9);
  for (let i = 0; i < 160; i++) { const x = R() * 1300 - 100, y = ((R() * 2200 + t * 1400) % 2200) - 200; ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x - 12, y + 50); ctx.stroke(); }
  ctx.restore();
}
function drawFire(ctx, x, y, s = 1, t = 0) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  [['#e0392f', 1], ['#f28a2a', .75], ['#ffd23a', .5]].forEach(([c, k]) => { const f = Math.sin(t * 12 + k * 5) * 10;
    ctx.beginPath(); ctx.moveTo(-90 * k, 0); ctx.quadraticCurveTo(-110 * k, -120 * k, f, -260 * k); ctx.quadraticCurveTo(110 * k, -120 * k, 90 * k, 0); ctx.closePath(); fillStroke(ctx, c, 4); });
  ctx.restore();
}
function drawTrophy(ctx, x, y, s = 1) {
  ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
  rrect(ctx, -80, -40, 160, 40, 6); fillStroke(ctx, '#7a4bc4', 5); rrect(ctx, -20, -110, 40, 70, 4); fillStroke(ctx, '#f2c94c', 5);
  ctx.beginPath(); ctx.moveTo(-100, -300); ctx.lineTo(100, -300); ctx.quadraticCurveTo(100, -110, 0, -110); ctx.quadraticCurveTo(-100, -110, -100, -300); fillStroke(ctx, '#f2c94c', 5);
  ctx.restore();
}
function drawScreenTitle() {
  // Big title text on screen is turned off (members asked for no "VENICE NA?!" style titles).
}
// Same for any other big shouting text: words 80 px or bigger are not drawn. Captions (70 px),
// signs, labels and speech bubbles are smaller and still show.
const _text0 = text;
text = function (ctx, str, x, y, size, ...rest) {
  if ((size || 0) >= 80) return;
  return _text0(ctx, str, x, y, size, ...rest);
};

// ---------- safer characters: colours by name, everyday hats, ready poses ----------
// drawStick({cols:'blue'}) used to draw an invisible body (a colour NAME is not a colour pair). Fix it here,
// make the default hat "none" (the pirate bandana only when asked), and add Filipino everyday hats.
const _drawStick0 = drawStick;
const SKIN_HATS = ['salakot', 'cap', 'hardhat', 'hair', 'longhair', 'hijab'];
drawStick = function (ctx, o) {
  o = Object.assign({}, o || {});
  if (typeof o.cols === 'string') o.cols = PAL[o.cols] || [o.cols, o.cols];
  if (!Array.isArray(o.cols) || o.cols.length < 2) o.cols = PAL.blue;
  if (o.arms && (!o.arms.L || !o.arms.R)) delete o.arms;
  if (o.legs && (!o.legs.L || !o.legs.R)) delete o.legs;
  if (!o.s || o.s < 120) o.s = Math.max(120, o.s || 400);
  const hat = o.hat || 'none';
  const o2 = Object.assign({}, o, { hat: ['bandana', 'sailor', 'captain'].includes(hat) ? hat : 'none' });
  if (o.sil) _drawStick0(ctx, o2); else drawPerson(ctx, o2);
  if (SKIN_HATS.includes(hat) && !o.sil) drawExtraHat(ctx, o, hat);
};

// ---------- fuller people: real arms and legs (sleeves, skin, trousers, shoes), a neck, breathing ----------
// Same skeleton and proportions as drawStick, so every pose, prop and hat still lines up.
function _limb(ctx, pts, w, col) {
  ctx.lineCap = 'round'; ctx.lineJoin = 'round';
  ctx.beginPath(); ctx.moveTo(...pts[0]); for (let i = 1; i < pts.length; i++) ctx.lineTo(...pts[i]);
  ctx.lineWidth = w + .024; ctx.strokeStyle = INK; ctx.stroke();
  ctx.lineWidth = w; ctx.strokeStyle = col; ctx.stroke();
}
function drawPerson(ctx, o) {
  const s = o.s || 400, flip = o.flip || 1, lw = .017;
  const cols = o.cols || PAL.blue, skin = o.skin || HEAD, pants = o.pants || '#3c4a68', shoe = o.shoes || '#3a2620';
  const t = o.t || 0, breathe = o.still ? 0 : Math.sin(t * 2.4) * .006;
  ctx.save(); ctx.translate(o.x, o.y);
  if (o.alpha != null) ctx.globalAlpha = o.alpha;
  if (o.shadow !== false) { ctx.save(); ctx.scale(s, s); ellipse(ctx, 0, 0, .21 * (o.shadowScale || 1), .036 * (o.shadowScale || 1)); ctx.fillStyle = 'rgba(40,20,30,.22)'; ctx.fill(); ctx.restore(); }
  ctx.scale(s * flip, s * (o.squash || 1)); ctx.rotate(o.lean || 0); ctx.translate(0, (o.bob || 0) + breathe);
  const legs = o.legs || { L: [.12, -.05], R: [.12, -.05] }, arms = o.arms || { L: [.35, -.15], R: [.35, -.15] };
  const hipY = -.3, shY = -.535;
  for (const [k, side] of [['L', -1], ['R', 1]]) {             // trousers + shoes
    const [a1, a2] = legs[k];
    const p = limbPts(side * .055, hipY, side, a1, a2, .155, .155);
    _limb(ctx, [p[0], p[1], p[2]], .062, pants);
    ellipse(ctx, p[2][0] + side * .03, p[2][1] + .006, .055, .028, 0); fillStroke(ctx, shoe, lw);
  }
  const tw = .27, tTop = -.62, tBot = -.25;                      // shirt
  const torso = () => { ctx.beginPath(); ctx.roundRect(-tw / 2, tTop, tw, tBot - tTop, [.1, .1, .07, .07]); };
  torso(); ctx.fillStyle = cols[0]; ctx.fill();
  if (cols[1] !== cols[0]) { ctx.save(); torso(); ctx.clip(); ctx.fillStyle = cols[1]; for (let i = 0; i < 6; i++) ctx.fillRect(-tw, tTop + .035 + i * .07, tw * 2, .035); ctx.restore(); }
  if (o.belt !== false) { ctx.save(); torso(); ctx.clip(); ctx.fillStyle = '#4a2c1c'; ctx.fillRect(-tw, -.32, tw * 2, .03); ctx.restore(); }
  shadeShape(ctx, torso, 1, .18, .38, [-tw / 2, tTop, tw, tBot - tTop]);
  torso(); fillStroke(ctx, null, lw);
  rrect(ctx, -.035, tTop - .07, .07, .08, .02); fillStroke(ctx, skin, lw);   // neck
  for (const [k, side] of [['L', -1], ['R', 1]]) {             // sleeve + forearm + hand
    const al = o.armLen || 1; let a1, a2;
    if (arms[k].ik) [a1, a2] = ik(side, side * .1, shY, arms[k].ik[0], arms[k].ik[1], .14 * al, .13 * al, arms[k].bend || 1);
    else [a1, a2] = arms[k];
    const p = limbPts(side * .11, shY, side, a1, a2, .14 * al, .13 * al);
    if (o.propBehind) o.propBehind(ctx, k, p[2], p[3], side);
    _limb(ctx, [p[1], p[2]], .042, skin);
    _limb(ctx, [p[0], p[1]], .06, cols[0]);
    if (o.prop) o.prop(ctx, k, p[2], p[3], side);
    circle(ctx, p[2][0], p[2][1], .036); fillStroke(ctx, skin, lw);
  }
  // head, hat and face come from the original drawer (body hidden: we only want its head)
  const hr = .19, hx = 0, hy = -.765;
  ctx.save(); ctx.translate(hx, hy); ctx.rotate(o.headTilt || 0); ctx.translate(-hx, -hy);
  circle(ctx, hx, hy, hr); ctx.fillStyle = HEAD; ctx.fill();
  ctx.save(); circle(ctx, hx, hy, hr); ctx.clip(); ctx.beginPath(); ctx.arc(hx, hy, hr + .01, 0, TAU); ctx.arc(hx - .045, hy - .04, hr, 0, TAU, true); ctx.fillStyle = HEAD_SH; ctx.fill(); ctx.restore();
  ellipse(ctx, hx - .105, hy + .06, .035, .02); ellipse(ctx, hx + .105, hy + .06, .035, .02); ctx.fillStyle = 'rgba(240,120,120,.28)'; ctx.fill();
  const hat = o.hat || 'none';
  if (hat === 'bandana') drawBandana(ctx, hx, hy, hr, o.hatCol || '#d8312b', o.dotCol || '#fff', lw);
  else if (hat === 'sailor') drawSailorHat(ctx, hx, hy, hr, lw);
  else if (hat === 'captain') drawCaptainHat(ctx, hx, hy, hr, lw);
  circle(ctx, hx, hy, hr); fillStroke(ctx, null, lw);
  const f = Object.assign({}, o.face || {});
  if (f.blink == null && !o.still) { const ph = (t + (o.x || 0) * .001) % 3.4; f.blink = ph < .12 ? 1 : 0; }   // natural blinking
  drawFace(ctx, hx, hy, hr, f, o, null);
  ctx.restore();
  ctx.restore();
}
function drawExtraHat(ctx, o, hat) {
  const s = o.s || 400, flip = o.flip || 1, hx = 0, hy = -.765, hr = .19;
  ctx.save(); ctx.translate(o.x, o.y); if (o.alpha != null) ctx.globalAlpha = o.alpha;
  ctx.scale(s * flip, s * (o.squash || 1)); ctx.rotate(o.lean || 0); ctx.translate(0, o.bob || 0);
  ctx.translate(hx, hy); ctx.rotate(o.headTilt || 0); ctx.translate(-hx, -hy);
  const col = o.hatCol, lw = .017;
  if (hat === 'salakot') {
    ctx.beginPath(); ctx.moveTo(hx - hr * 1.9, hy - hr * .35); ctx.quadraticCurveTo(hx, hy - hr * 2.1, hx + hr * 1.9, hy - hr * .35);
    ctx.quadraticCurveTo(hx, hy - hr * .7, hx - hr * 1.9, hy - hr * .35); ctx.closePath(); ctx.fillStyle = col || '#d9b46a'; ctx.fill();
    ctx.lineWidth = lw; ctx.strokeStyle = INK; ctx.stroke();
    for (let i = -3; i <= 3; i++) { ctx.beginPath(); ctx.moveTo(hx, hy - hr * 1.35); ctx.lineTo(hx + i * hr * .5, hy - hr * .5); ctx.lineWidth = lw * .5; ctx.stroke(); }
  } else if (hat === 'cap') {
    ctx.beginPath(); ctx.arc(hx, hy, hr + .008, Math.PI + .25, -.25); ctx.closePath(); ctx.fillStyle = col || '#2f63c9'; ctx.fill(); ctx.lineWidth = lw; ctx.strokeStyle = INK; ctx.stroke();
    ctx.beginPath(); ctx.ellipse(hx + hr * .75, hy - hr * .28, hr * .55, hr * .12, 0, 0, TAU); ctx.fillStyle = col || '#2f63c9'; ctx.fill(); ctx.stroke();
  } else if (hat === 'hardhat') {
    ctx.beginPath(); ctx.arc(hx, hy - .01, hr + .02, Math.PI, 0); ctx.closePath(); ctx.fillStyle = col || '#f2c230'; ctx.fill(); ctx.lineWidth = lw; ctx.strokeStyle = INK; ctx.stroke();
    ctx.fillRect(hx - hr * 1.25, hy - .02, hr * 2.5, .03); ctx.strokeRect(hx - hr * 1.25, hy - .02, hr * 2.5, .03);
  } else if (hat === 'hair' || hat === 'longhair') {
    ctx.beginPath(); ctx.arc(hx, hy, hr + .012, Math.PI * 1.02, -.02); ctx.quadraticCurveTo(hx + hr * .2, hy - hr * .55, hx - hr, hy - hr * .1); ctx.closePath();
    ctx.fillStyle = col || '#2b1d14'; ctx.fill();
    if (hat === 'longhair') { ctx.beginPath(); ctx.roundRect(hx - hr * 1.08, hy - hr * .3, hr * .32, hr * 1.5, .03); ctx.roundRect(hx + hr * .76, hy - hr * .3, hr * .32, hr * 1.5, .03); ctx.fill(); }
  } else if (hat === 'hijab') {
    ctx.beginPath(); ctx.arc(hx, hy, hr + .03, Math.PI * .85, Math.PI * .15, false); ctx.lineTo(hx + hr * .7, hy + hr * 1.2); ctx.lineTo(hx - hr * .7, hy + hr * 1.2); ctx.closePath();
    ctx.fillStyle = col || '#7a4bc4'; ctx.globalCompositeOperation = 'destination-over'; ctx.fill(); ctx.globalCompositeOperation = 'source-over';
  }
  ctx.restore();
}
// actor(ctx, CAST.david, {x, y, s, pose, t, face, flip, prop}) - pose: stand | walk | point | cheer | sad | think | shrug | talk | run
const POSES = {
  stand: { arms: { L: [.25, -.1], R: [.25, -.1] }, legs: { L: [.1, -.05], R: [.1, -.05] } },
  point: { arms: { L: [.25, -.1], R: [2.0, .1] } }, cheer: { arms: { L: [2.7, .2], R: [2.7, .2] } },
  sad: { arms: { L: [.1, .05], R: [.1, .05] }, face: { eyes: 'sad', mouth: 'frown' }, headTilt: .12 },
  think: { arms: { L: [.25, -.1], R: [1.2, 2.2] }, face: { eyes: 'side', mouth: 'flat' } },
  shrug: { arms: { L: [1.4, -2.0], R: [1.4, -2.0] }, face: { mouth: 'flat' } },
  talk: { arms: { L: [.25, -.1], R: [1.3, -.6] } },
};
function actor(ctx, who, o) {
  o = o || {};
  const t = o.t || 0, pose = o.pose || 'stand';
  let p = POSES[pose] || POSES.stand;
  if (pose === 'walk' || pose === 'run') {
    const k = Math.sin(t * (pose === 'run' ? 14 : 8)) * (pose === 'run' ? .7 : .45);
    p = { arms: { L: [.3 - k * .6, -.3], R: [.3 + k * .6, -.3] }, legs: { L: [.1 + k, -.1 - Math.max(0, -k)], R: [.1 - k, -.1 - Math.max(0, k)] },
          bob: Math.abs(Math.sin(t * 8)) * -.015 };
  }
  const talking = pose === 'talk' || o.talking;
  const face = Object.assign({}, p.face || {}, (who && who.face) || {}, o.face || {});
  if (talking && !o.face) face.mouth = Math.sin(t * 18) > 0 ? 'open' : 'smile';
  const args = Object.assign({}, who || {}, p, o, { face });
  // People are drawn LAST in each shot (after every background, ground and prop), at the place they were asked
  // for, so a ground, road or table drawn later can never hide their body ("floating head" bug).
  if (window.__ACTQ) { window.__ACTQ.push({ m: ctx.getTransform(), a: ctx.globalAlpha, args }); return; }
  drawStick(ctx, args);
}
window.__ACTQ = [];
window.flushActors = function (ctx) {
  const q = window.__ACTQ; window.__ACTQ = [];
  for (const it of q) { ctx.save(); ctx.setTransform(it.m); ctx.globalAlpha = it.a; drawStick(ctx, it.args); ctx.restore(); }
  window.__ACTQ = q.length ? [] : window.__ACTQ;
};

// ---------- ready-made full scenes: one call gives a complete, rich background ----------
// scene(ctx, kind, t, {night, tint, seed}) draws sky/walls + far set + ground + props for:
// street, city, room, kitchen, classroom, store, farm, park, beach, office, night (any kind + {night:true}).
// Returns the ground (floor) y, where people stand. Draw people and story props AFTER it.
function scene(ctx, kind, t = 0, o = {}) {
  const night = !!o.night || kind === 'night', tint = o.tint || (night ? .35 : 0), G = 1320;
  const sky = () => { drawSky(ctx, night ? '#152048' : '#3ea6ee', night ? '#3b3a78' : '#c9ecfb', -400, G);
    if (night) drawMoonStars(ctx, 820, 260, 70, t); else { drawSun(ctx, 860, 260, 80, t, .8);
      drawCloud(ctx, 200 + (t * 12) % 300, 260, 1.1, 2, .95); drawCloud(ctx, 760 - (t * 8) % 200, 420, .8, 5, .9); } };
  const room = (wall, floor, win = 780) => { drawRoom(ctx, G, { wall, floor, windowX: win, night, tint }); };
  switch (kind) {
    case 'city': case 'street': case 'night':
      sky(); drawCity(ctx, G - 40, { night, tint, seed: o.seed || 3 }); drawGround(ctx, G - 40, 'road', t, tint);
      drawTree(ctx, 90, G - 40, .9, 'round', t, tint); drawSign(ctx, 860, G - 40, o.sign || 'TINDAHAN', '#f2b52a');
      return G + 40;
    case 'farm': case 'field': case 'province':
      sky(); drawMountains(ctx, G - 220, tint); drawHills(ctx, G - 120, ['#9fd97f', '#7cc95a'], tint); drawGround(ctx, G - 60, 'grass', t, tint);
      drawHouse(ctx, 830, G - 60, .9, { tint }); drawTree(ctx, 160, G - 60, 1.1, 'round', t, tint); drawTree(ctx, 330, G - 70, .8, 'round', t, tint);
      return G;
    case 'park':
      sky(); drawHills(ctx, G - 100, ['#b6e39a', '#8fd06c'], tint); drawGround(ctx, G - 40, 'grass', t, tint);
      drawTree(ctx, 120, G - 40, 1.2, 'round', t, tint); drawTree(ctx, 960, G - 40, 1.0, 'round', t, tint);
      return G + 20;
    case 'beach':
      sky(); ctx.fillStyle = mix('#2bb5d8', '#120a0c', tint); ctx.fillRect(-2000, G - 300, 5080, 240); drawGround(ctx, G - 60, 'sand', t, tint);
      drawTree(ctx, 140, G - 60, 1.2, 'palm', t, tint); return G;
    case 'kitchen':
      room('#f6e7cf', 'tile', 820); drawTable(ctx, 760, G, 420, 230, '#b9773e', tint); return G + 40;
    case 'classroom': case 'school':
      room('#e9f1e0', 'floor', 860); drawBoard(ctx, 380, G - 560, 560, 320, o.lines || [], {}); drawTable(ctx, 820, G, 360, 200, '#c58a4e', tint); return G + 40;
    case 'store': case 'sari-sari':
      room('#fbe3b8', 'floor', 2000); drawTable(ctx, 540, G, 760, 260, '#b9773e', tint); drawSign(ctx, 540, G - 700, o.sign || 'SARI-SARI STORE', '#e0392f'); return G + 40;
    case 'office':
      room('#e3e8f0', 'tile', 820); drawTable(ctx, 760, G, 440, 230, '#8a6a4a', tint); drawLaptop(ctx, 760, G - 230, 1, '#6ec3f2'); return G + 40;
    case 'room': case 'house': case 'bedroom': default:
      room('#f3e3c8', 'floor', 780); if (kind === 'bedroom') drawBed(ctx, 300, G, 1); return G + 40;
  }
}
