const JUAN = { cols: PAL.blue, hat: 'none' };
const MOM = { cols: PAL.purple, hat: 'none' };
const C = (b, e) => Object.assign({}, b, e);
const hand = (t, a = 4) => shake(t * .35, a, 1, 2);
const SHOTS = [];
SHOTS.push({ start: 0, end: 3, tr: 'whip', draw(ctx, lt, t) {
  const h = hand(t); const cam = { x: 540 + h[0], y: 960 + h[1], z: 1 + lt * .04, r: 0 };
  applyCam(ctx, cam, .1); drawSky(ctx, '#ff9f6b', '#ffe0a8'); drawSun(ctx, 820, 520, 80, t, .8);
  applyCam(ctx, cam, .3); drawCity(ctx, 1150, { seed: 4 });
  applyCam(ctx, cam, 1); drawGround(ctx, 1150, 'road', t); drawCar(ctx, 1200 - lt * 260, 1480, .9, { jeep: true, col: '#d8312b', t, label: 'QUIAPO' });
  drawStick(ctx, C(JUAN, { x: 300, y: 1420, s: 420, face: { eyes: 'normal', mouth: 'smile' }, arms: { L: [.3, -.1], R: [2.6, .3] } }));
  drawBubble(ctx, 420, 560, 420, 160, 'Ipon tayo!', { tx: 320, ty: 860 });
} });
SHOTS.push({ start: 3, end: 6, tr: 'cut', draw(ctx, lt, t) {
  const cam = { x: 540, y: 960, z: 1.05 + lt * .03, r: 0 };
  applyCam(ctx, cam, 1); drawRoom(ctx, 1350, { night: true }); drawTable(ctx, 540, 1350); drawMoney(ctx, 520, 1090, 1.2, 4, t);
  drawCoin(ctx, 700, 1000 - kf(lt, [[0, 0], [.6, 120, easeOut]]), 50, t * 5); drawClock(ctx, 240, 520, 110, t, .3);
  drawStick(ctx, C(JUAN, { x: 820, y: 1500, s: 520, face: { eyes: 'wide', mouth: 'grin' }, arms: { L: [2.4, .2], R: [2.4, .2] } }));
  drawScreenTitle(ctx, '₱100 a day', 420, .3, lt);
} });
