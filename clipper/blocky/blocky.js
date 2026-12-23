// Blocky 3D story engine (original blocky characters, Roblox-like look). Draws one frame at a time so a
// headless browser can film it at an exact frame rate. Story = JSON from the AI (shots, cast, captions).
import * as THREE from './three.module.min.js';

const W = 1080, H = 1920;
const gl = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
gl.setPixelRatio(1); gl.setSize(W, H);
gl.shadowMap.enabled = true; gl.shadowMap.type = THREE.PCFSoftShadowMap; gl.physicallyCorrectLights = false;
gl.toneMapping = THREE.ACESFilmicToneMapping; gl.outputColorSpace = THREE.SRGBColorSpace;
const out = document.createElement('canvas'); out.width = W; out.height = H;
const ctx = out.getContext('2d');
document.body.appendChild(out);

// ---------- helpers ----------
const rnd = (s => () => (s = (s * 16807) % 2147483647) / 2147483647)(1234567);
const col = c => new THREE.Color(c);
const mats = {};
function mat(c, rough = 0.85, extra = {}) {
  const k = c + '|' + rough + JSON.stringify(extra);
  return mats[k] || (mats[k] = new THREE.MeshStandardMaterial(Object.assign({ color: col(c), roughness: rough, metalness: 0 }, extra)));
}
function box(w, h, d, c, x = 0, y = 0, z = 0, opts = {}) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), opts.mat || mat(c, opts.rough ?? 0.85));
  m.position.set(x, y, z); m.castShadow = opts.cast ?? true; m.receiveShadow = true; return m;
}
const ease = t => t < 0 ? 0 : t > 1 ? 1 : t * t * (3 - 2 * t);
const lerp = (a, b, t) => a + (b - a) * t;

// ---------- faces (drawn on a canvas, like a decal) ----------
const faceCache = {};
function faceTex(kind, skin) {
  const key = kind + skin;
  if (faceCache[key]) return faceCache[key];
  const c = document.createElement('canvas'); c.width = c.height = 256; const g = c.getContext('2d');
  g.fillStyle = skin; g.fillRect(0, 0, 256, 256);
  g.fillStyle = '#1b1b1b'; g.strokeStyle = '#1b1b1b'; g.lineCap = 'round'; g.lineWidth = 9;
  const eye = (x, y, r = 13) => { g.beginPath(); g.ellipse(x, y, r * 0.8, r * 1.15, 0, 0, 7); g.fill();
    g.fillStyle = '#fff'; g.beginPath(); g.arc(x - 3, y - 5, r * 0.32, 0, 7); g.fill(); g.fillStyle = '#1b1b1b'; };
  const line = (a, b, c2, d) => { g.beginPath(); g.moveTo(a, b); g.lineTo(c2, d); g.stroke(); };
  const arc = (x, y, r, a0, a1) => { g.beginPath(); g.arc(x, y, r, a0, a1); g.stroke(); };
  switch (kind) {
    case 'happy': eye(92, 112); eye(164, 112); arc(128, 150, 38, 0.15 * Math.PI, 0.85 * Math.PI); break;
    case 'smile': arc(92, 118, 16, 1.15 * Math.PI, 1.85 * Math.PI); arc(164, 118, 16, 1.15 * Math.PI, 1.85 * Math.PI);
      g.beginPath(); g.moveTo(84, 150); g.quadraticCurveTo(128, 205, 172, 150); g.closePath(); g.fill(); break;
    case 'sad': eye(92, 118, 11); eye(164, 118, 11); line(70, 92, 108, 100); line(186, 92, 148, 100);
      arc(128, 196, 32, 1.2 * Math.PI, 1.8 * Math.PI); break;
    case 'scared': g.fillStyle = '#fff'; g.beginPath(); g.arc(92, 112, 22, 0, 7); g.arc(164, 112, 22, 0, 7); g.fill();
      g.fillStyle = '#1b1b1b'; g.beginPath(); g.arc(92, 114, 7, 0, 7); g.arc(164, 114, 7, 0, 7); g.fill();
      g.lineWidth = 7; g.beginPath(); for (let i = 0; i <= 8; i++) g.lineTo(96 + i * 8, 172 + (i % 2 ? -7 : 7)); g.stroke(); break;
    case 'angry': eye(92, 120, 11); eye(164, 120, 11); g.lineWidth = 12; line(66, 86, 112, 104); line(190, 86, 144, 104);
      g.lineWidth = 9; line(100, 172, 156, 172); break;
    case 'evil': eye(92, 118, 10); eye(164, 118, 10); g.lineWidth = 12; line(66, 88, 112, 106); line(190, 88, 144, 106);
      g.lineWidth = 9; g.beginPath(); g.moveTo(82, 158); g.quadraticCurveTo(128, 196, 174, 158); g.stroke();
      g.fillStyle = '#fff'; for (let i = 0; i < 5; i++) g.fillRect(94 + i * 14, 166, 9, 9); break;
    case 'dead': g.lineWidth = 11; line(76, 96, 108, 128); line(108, 96, 76, 128); line(148, 96, 180, 128); line(180, 96, 148, 128);
      arc(128, 196, 26, 1.25 * Math.PI, 1.75 * Math.PI); break;
    case 'dizzy': for (const x of [92, 164]) { g.lineWidth = 5; g.beginPath(); for (let a = 0; a < 18; a += 0.3) g.lineTo(x + Math.cos(a) * a * 1.2, 114 + Math.sin(a) * a * 1.2); g.stroke(); }
      g.lineWidth = 7; g.beginPath(); for (let i = 0; i <= 6; i++) g.lineTo(104 + i * 8, 182 + (i % 2 ? -6 : 6)); g.stroke(); break;
    case 'sleep': arc(92, 110, 16, 0.15 * Math.PI, 0.85 * Math.PI); arc(164, 110, 16, 0.15 * Math.PI, 0.85 * Math.PI);
      line(112, 170, 144, 170); break;
    case 'shock': eye(92, 108, 15); eye(164, 108, 15); g.beginPath(); g.ellipse(128, 178, 18, 26, 0, 0, 7); g.fill(); break;
    default: eye(92, 114); eye(164, 114); line(104, 168, 152, 168);
  }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return (faceCache[key] = t);
}

// ---------- characters (classic blocky body: head, torso, two arms, two legs) ----------
const SKINS = ['#f4c28f', '#e0a46b', '#c98a55', '#8d5a3b', '#ffd3a8', '#f2b77d'];
function makeChar(spec) {
  const s = Object.assign({ skin: '#f4c28f', shirt: '#ffffff', pants: '#3a4a6b', hair: 'short', hairColor: '#3a2416',
    beard: false, kid: false }, spec || {});
  const root = new THREE.Group(), sc = s.kid ? 0.78 : 1;
  const P = {};
  const limb = (w, h, d, c) => { const g = new THREE.Group(); const m = box(w, h, d, c, 0, -h / 2, 0); g.add(m); return g; };
  P.legL = limb(0.98, 2, 1, s.pants); P.legL.position.set(-0.5, 2, 0);
  P.legR = limb(0.98, 2, 1, s.pants); P.legR.position.set(0.5, 2, 0);
  P.torso = box(2, 2, 1, s.shirt, 0, 3, 0);
  if (s.shirt2) P.torso.add(box(2.02, 0.5, 1.02, s.shirt2, 0, -0.75, 0));
  P.armL = limb(0.98, 2, 1, s.sleeves || s.shirt); P.armL.position.set(-1.5, 4, 0);
  P.armR = limb(0.98, 2, 1, s.sleeves || s.shirt); P.armR.position.set(1.5, 4, 0);
  for (const a of [P.armL, P.armR]) { const hand = box(0.98, 0.45, 1, s.skin, 0, -1.78, 0); a.add(hand); }
  for (const l of [P.legL, P.legR]) l.add(box(1.02, 0.35, 1.15, s.shoes || '#2b2b2b', 0, -1.85, 0.06));   // shoes
  P.torso.add(box(2.03, 0.22, 1.03, s.belt || '#2a1d14', 0, -0.95, 0));                                      // belt
  P.torso.add(box(0.7, 0.35, 0.05, s.skin, 0, 0.83, 0.51));                                                    // neck opening
  if (s.print) P.torso.add(box(1.0, 0.7, 0.04, s.print, 0, 0.15, 0.52));                                       // shirt logo
  if (s.stripes) for (let i = 0; i < 3; i++) P.torso.add(box(2.03, 0.14, 1.03, s.stripes, 0, 0.55 - i * 0.45, 0));
  P.head = new THREE.Group(); P.head.position.set(0, 4.6, 0);
  const headMesh = new THREE.Mesh(new THREE.CylinderGeometry(0.62, 0.62, 1.2, 24), mat(s.skin, 0.7));
  headMesh.castShadow = true; P.head.add(headMesh);
  P.face = new THREE.Mesh(new THREE.PlaneGeometry(1.0, 1.0), new THREE.MeshStandardMaterial({ map: faceTex('neutral', s.skin), roughness: 0.7 }));
  P.face.position.set(0, 0.05, 0.63); P.head.add(P.face);
  const hc = s.hairColor;
  if (s.hair === 'short') { P.head.add(box(1.32, 0.35, 1.32, hc, 0, 0.72, 0)); P.head.add(box(1.32, 0.55, 0.3, hc, 0, 0.45, -0.52)); }
  if (s.hair === 'spiky') { P.head.add(box(1.3, 0.3, 1.3, hc, 0, 0.72, 0));
    for (let i = 0; i < 7; i++) { const sp = box(0.32, 0.5, 0.32, hc, -0.5 + i * 0.17, 0.95, (i % 2 ? 0.2 : -0.25)); sp.rotation.z = (i - 3) * 0.12; P.head.add(sp); } }
  if (s.hair === 'long') { P.head.add(box(1.34, 0.32, 1.34, hc, 0, 0.72, 0)); P.head.add(box(1.36, 1.9, 0.35, hc, 0, -0.15, -0.55));
    P.head.add(box(0.25, 1.4, 1.2, hc, -0.7, 0.05, -0.05)); P.head.add(box(0.25, 1.4, 1.2, hc, 0.7, 0.05, -0.05)); }
  if (s.hair === 'bald') { /* nothing */ }
  if (s.hair === 'curly') { for (let i = 0; i < 14; i++) { const a = i / 14 * 6.283; P.head.add(box(0.42, 0.42, 0.42, hc, Math.cos(a) * 0.55, 0.62 + (i % 2) * 0.12, Math.sin(a) * 0.55 - 0.05)); }
    P.head.add(box(1.1, 0.35, 1.1, hc, 0, 0.78, 0)); }
  if (s.hair === 'ponytail') { P.head.add(box(1.34, 0.32, 1.34, hc, 0, 0.72, 0)); P.head.add(box(1.34, 0.8, 0.3, hc, 0, 0.35, -0.55));
    const pt = box(0.4, 1.3, 0.4, hc, 0, 0.1, -0.85); pt.rotation.x = 0.35; P.head.add(pt); }
  if (s.hair === 'bun') { P.head.add(box(1.34, 0.32, 1.34, hc, 0, 0.72, 0)); P.head.add(box(1.34, 0.7, 0.3, hc, 0, 0.4, -0.55)); P.head.add(box(0.6, 0.5, 0.6, hc, 0, 1.1, -0.2)); }
  if (s.hair === 'mohawk') { for (let i = 0; i < 5; i++) P.head.add(box(0.26, 0.55, 0.3, hc, 0, 0.95, 0.45 - i * 0.25)); }
  if (s.glasses) { const gm = mat('#111', 0.4); for (const x of [-0.25, 0.25]) { const r = box(0.36, 0.26, 0.05, '#111', x, 0.08, 0.65, { mat: gm }); P.head.add(r); }
    P.head.add(box(0.14, 0.05, 0.05, '#111', 0, 0.12, 0.65)); }
  if (s.hair === 'cap') { P.head.add(box(1.34, 0.4, 1.34, s.capColor || '#c0392b', 0, 0.72, 0)); P.head.add(box(1.1, 0.12, 0.6, s.capColor || '#c0392b', 0, 0.56, 0.85)); }
  if (s.beard) { P.head.add(box(1.3, 0.55, 0.55, hc, 0, -0.52, 0.36)); P.head.add(box(0.5, 0.12, 0.2, hc, 0, -0.2, 0.6)); }
  for (const k of ['legL', 'legR', 'torso', 'armL', 'armR', 'head']) root.add(P[k]);
  const blob = new THREE.Mesh(new THREE.CircleGeometry(1.7, 24), new THREE.MeshBasicMaterial({ color: '#000', transparent: true, opacity: 0.28, depthWrite: false }));
  blob.rotation.x = -Math.PI / 2; blob.position.y = 0.02; root.add(blob);
  root.scale.setScalar(sc * 0.6);
  root.userData = { P, spec: s, face: 'neutral' };
  return root;
}
function setFace(ch, kind) {
  if (ch.userData.face === kind) return;
  ch.userData.face = kind; ch.userData.P.face.material.map = faceTex(kind, ch.userData.spec.skin); ch.userData.P.face.material.needsUpdate = true;
}

// ---------- sets ----------
function room(g, wall, floor, opts = {}) {
  const wm = wallpaper(wall, opts.stripe || 'rgba(255,255,255,0.08)');
  g.add(box(30, 0.2, 30, floor, 0, -0.1, 0, { cast: false, mat: planks(floor) }));
  g.add(box(30, 12, 0.4, wall, 0, 6, -6, { cast: false, mat: wm }));
  g.add(box(0.4, 12, 30, wall, -9, 6, 0, { cast: false, mat: wm }));
  g.add(box(0.4, 12, 30, wall, 9, 6, 0, { cast: false, mat: wm }));
  g.add(box(30, 0.4, 30, '#f4efe6', 0, 12, 0, { cast: false }));
  g.add(box(30, 0.5, 0.45, opts.trim || '#5a3b23', 0, 0.25, -5.8, { cast: false }));
}
function wallpaper(c1, c2) {
  const k = 'wp' + c1 + c2; if (mats[k]) return mats[k];
  const cv = document.createElement('canvas'); cv.width = 64; cv.height = 64; const q = cv.getContext('2d');
  q.fillStyle = c1; q.fillRect(0, 0, 64, 64); q.fillStyle = c2; for (let i = 0; i < 64; i += 16) q.fillRect(i, 0, 6, 64);
  const t = new THREE.CanvasTexture(cv); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(12, 5); t.colorSpace = THREE.SRGBColorSpace;
  return (mats[k] = new THREE.MeshStandardMaterial({ map: t, roughness: 0.9 }));
}
function planks(c) {
  const k = 'pl' + c; if (mats[k]) return mats[k];
  const cv = document.createElement('canvas'); cv.width = 128; cv.height = 128; const q = cv.getContext('2d');
  q.fillStyle = c; q.fillRect(0, 0, 128, 128);
  for (let i = 0; i < 8; i++) { q.fillStyle = `rgba(0,0,0,${0.05 + (i % 3) * 0.04})`; q.fillRect(0, i * 16, 128, 15); q.fillStyle = 'rgba(0,0,0,.35)'; q.fillRect(0, i * 16 + 15, 128, 1); }
  const t = new THREE.CanvasTexture(cv); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(8, 8); t.colorSpace = THREE.SRGBColorSpace;
  return (mats[k] = new THREE.MeshStandardMaterial({ map: t, roughness: 0.55 }));
}
function windowLit(g, x, y, z, rotY = 0) {
  const w = new THREE.Group(); w.position.set(x, y, z); w.rotation.y = rotY;
  w.add(box(3.4, 3.4, 0.3, '#ffffff')); w.add(box(3, 3, 0.32, '#cfe9ff', 0, 0, 0.02, { mat: new THREE.MeshStandardMaterial({ color: '#dff1ff', emissive: '#bfe3ff', emissiveIntensity: 0.9 }) }));
  w.add(box(0.12, 3, 0.36, '#ffffff')); w.add(box(3, 0.12, 0.36, '#ffffff'));
  w.add(box(1.1, 3.8, 0.15, '#c0392b', -2.1, -0.1, 0.25)); w.add(box(1.1, 3.8, 0.15, '#c0392b', 2.1, -0.1, 0.25));
  g.add(w);
}
function lamp(g, x, z) {
  g.add(box(0.8, 0.2, 0.8, '#333', x, 0.1, z)); g.add(box(0.15, 4.2, 0.15, '#333', x, 2.2, z));
  g.add(box(1.4, 1, 1.4, '#fff3d0', x, 4.6, z, { mat: new THREE.MeshStandardMaterial({ color: '#fff3d0', emissive: '#ffd98a', emissiveIntensity: 1.2 }) }));
  const l = new THREE.PointLight('#ffcf7a', 18, 14); l.position.set(x, 4.3, z); g.add(l);
}
function plant(g, x, z) { g.add(box(1, 1, 1, '#b5651d', x, 0.5, z)); for (let i = 0; i < 5; i++) { const lf = box(0.3, 1.6, 0.1, '#2e8b3a', x + (i - 2) * 0.18, 1.6, z); lf.rotation.z = (i - 2) * 0.3; g.add(lf); } }
function frame(g, x, y, z, c) { g.add(box(1.8, 1.4, 0.1, '#3b2a1a', x, y, z)); g.add(box(1.5, 1.1, 0.12, c, x, y, z + 0.02)); }
function tv(g, x, z) { g.add(box(4, 1.4, 1.2, '#4a3426', x, 0.7, z)); g.add(box(3.6, 2.1, 0.15, '#111', x, 2.6, z - 0.2, { mat: new THREE.MeshStandardMaterial({ color: '#111', emissive: '#1c3c6b', emissiveIntensity: 0.6, roughness: 0.2 }) })); }
function door(g, x, z, c = '#f5f0d6', frame = '#c9a15d') {
  g.add(box(3.2, 6.6, 0.3, frame, x, 3.3, z));
  const d = box(2.6, 6.1, 0.2, c, x, 3.05, z + 0.12); g.add(d);
  for (const yy of [4.3, 2.2]) for (const xx of [-0.6, 0.6]) g.add(box(0.85, 1.5, 0.08, '#b89a5a', x + xx, yy, z + 0.25));
  g.add(box(0.2, 0.2, 0.3, '#d4af37', x + 1.0, 3.0, z + 0.3));
}
function sofa(g, x, z, c = '#f1ead8') {
  g.add(box(6, 1.2, 2.4, c, x, 0.9, z)); g.add(box(6, 2.2, 0.7, c, x, 2.0, z - 1.0));
  g.add(box(0.7, 1.8, 2.4, c, x - 3.1, 1.3, z)); g.add(box(0.7, 1.8, 2.4, c, x + 3.1, 1.3, z));
}
function shelf(g, x, z) {
  g.add(box(3.4, 7, 1, '#6b4426', x, 3.5, z));
  const bc = ['#c0392b', '#2980b9', '#27ae60', '#f39c12', '#8e44ad', '#16a085', '#d35400'];
  for (let r = 0; r < 4; r++) for (let i = 0; i < 7; i++) g.add(box(0.36, 1.1 + (i % 3) * 0.15, 0.7, bc[(i + r) % 7], x - 1.25 + i * 0.42, 1.0 + r * 1.65, z + 0.2));
}
function bed(g, x, z, c = '#5dade2') {
  g.add(box(4, 1, 6.5, '#7a4a2a', x, 0.6, z)); g.add(box(3.8, 0.5, 6.2, c, x, 1.35, z + 0.1));
  g.add(box(3.2, 0.5, 1.2, '#ffffff', x, 1.75, z - 2.5)); g.add(box(4, 3, 0.4, '#7a4a2a', x, 1.6, z - 3.3));
}
function tree(g, x, z, dead = false) {
  g.add(box(0.8, 5, 0.8, dead ? '#2b2520' : '#6b4426', x, 2.5, z));
  if (dead) { for (let i = 0; i < 4; i++) { const b = box(0.25, 2.4, 0.25, '#2b2520', x + (i - 1.5) * 0.4, 5.2, z); b.rotation.z = (i - 1.5) * 0.5; g.add(b); } }
  else { g.add(box(4, 3, 4, '#2e8b3a', x, 6, z, { rough: 0.95 })); g.add(box(3, 2, 3, '#38a046', x, 8, z, { rough: 0.95 })); }
}
function house(g, x, z, c = '#f2e2b5') {
  g.add(box(12, 7, 8, c, x, 3.5, z)); const roof = box(13, 0.6, 9.5, '#7a3b2e', x, 7.6, z); g.add(roof);
  g.add(box(13.4, 0.5, 2, '#ffffff', x, 2.5, z + 4.6)); for (const xx of [-5, 5]) g.add(box(0.5, 3, 0.5, '#ffffff', x + xx, 1.5, z + 5.4));
  for (const xx of [-3.5, 3.5]) { g.add(box(2.2, 2.2, 0.2, '#9ad0ff', x + xx, 4.5, z + 4.05, { rough: 0.2 })); g.add(box(2.5, 0.25, 0.3, '#ffffff', x + xx, 3.3, z + 4.1)); }
  door(g, x, z + 4.0, '#3b6e4f', '#ffffff');
}
function stone(g, x, z) { const s = box(1.6, 2.4, 0.5, '#7d7d7d', x, 1.2, z); g.add(s); g.add(box(1.8, 0.4, 0.7, '#6a6a6a', x, 0.2, z)); }

// ---------- Filipino countryside pieces (original, simple shapes) ----------
function coconut(g, x, z, h = 9, lean = 0.12) {
  const t = new THREE.Group(); t.position.set(x, 0, z); t.rotation.z = lean;
  for (let i = 0; i < 6; i++) t.add(box(0.55 - i * 0.04, h / 6 + 0.05, 0.55 - i * 0.04, i % 2 ? '#8a6a45' : '#7a5c3a', 0, h / 12 + i * h / 6, 0));
  for (let i = 0; i < 7; i++) { const lf = box(0.5, 0.12, 3.6, i % 2 ? '#2f9e44' : '#37b24d', 0, h + 0.1, 0);
    lf.geometry.translate(0, 0, 1.8); lf.rotation.y = i * Math.PI * 2 / 7; lf.rotation.x = 0.45; t.add(lf); }
  for (let i = 0; i < 3; i++) t.add(box(0.5, 0.5, 0.5, '#6b8e23', Math.cos(i * 2.1) * 0.4, h - 0.45, Math.sin(i * 2.1) * 0.4));
  g.add(t);
}
function banana(g, x, z) {
  g.add(box(0.45, 3.4, 0.45, '#9c8f4a', x, 1.7, z));
  for (let i = 0; i < 5; i++) { const lf = box(0.9, 0.1, 2.6, '#51cf66', x, 3.5, z); lf.geometry.translate(0, 0, 1.2);
    lf.rotation.y = i * 1.25; lf.rotation.x = 0.6; g.add(lf); }
}
function mountain(g, x, z, r, h, c) {
  const m = new THREE.Mesh(new THREE.ConeGeometry(r, h, 7), mat(c, 1)); m.position.set(x, h / 2 - 0.5, z); m.receiveShadow = true; g.add(m);
}
function mountains(g) { mountain(g, -30, -60, 22, 20, '#5d8f5a'); mountain(g, 2, -70, 28, 28, '#4f7f52'); mountain(g, 34, -62, 20, 18, '#6a9b63'); }
function ricePaddy(g, x0, z0, w, d, ripe = false) {
  g.add(box(w, 0.06, d, '#6e8f9e', x0, 0.03, z0, { cast: false, rough: 0.25 }));                    // water between the rows
  for (let r = 0; r < Math.floor(d / 0.9); r++) for (let c = 0; c < Math.floor(w / 0.9); c++)
    g.add(box(0.28, ripe ? 0.9 : 0.7, 0.28, ripe ? '#d4b23a' : '#7bc043', x0 - w / 2 + 0.45 + c * 0.9, 0.4, z0 - d / 2 + 0.45 + r * 0.9, { cast: false }));
  g.add(box(w + 0.6, 0.35, 0.5, '#8d6e4a', x0, 0.17, z0 + d / 2 + 0.25, { cast: false }));          // the dike (pilapil)
}
function kubo(g, x, z, s = 1) {
  const k = new THREE.Group(); k.position.set(x, 0, z); k.scale.setScalar(s);
  for (const xx of [-2.6, 2.6]) for (const zz of [-2, 2]) k.add(box(0.35, 2, 0.35, '#c9a66b', xx, 1, zz));      // bamboo stilts
  k.add(box(5.8, 0.3, 4.6, '#b8925a', 0, 2.1, 0));                                                     // floor
  k.add(box(5.6, 2.6, 4.4, '#d9b77e', 0, 3.55, 0));                                                    // woven walls
  for (let i = 0; i < 7; i++) k.add(box(5.62, 0.08, 4.42, '#c49a5c', 0, 2.4 + i * 0.38, 0, { cast: false }));
  k.add(box(1.2, 1.9, 0.1, '#5b3d22', 0, 3.2, 2.23)); k.add(box(1.2, 0.9, 0.1, '#4a3320', 1.8, 3.9, 2.23));
  for (const side of [-1, 1]) { const r = box(6.6, 0.35, 3.6, '#a5843d', 0, 5.9, side * 1.35, { rough: 1 }); r.rotation.x = side * 0.62; k.add(r); }   // nipa roof
  k.add(box(6.8, 0.3, 0.4, '#8c6d2f', 0, 6.95, 0));
  for (let i = 0; i < 4; i++) k.add(box(0.25, 0.12, 1.6, '#c9a66b', -0.6 + i * 0.4, 0.4 + i * 0.5, 3.3));    // little ladder
  g.add(k);
}
function cart(g, x, z) {                                                                               // kariton
  const c = new THREE.Group(); c.position.set(x, 0, z); c.rotation.y = 0.5;
  c.add(box(2.6, 0.5, 1.6, '#9b6b3c', 0, 1.2, 0)); for (const zz of [-0.9, 0.9]) { const w = new THREE.Mesh(new THREE.CylinderGeometry(0.75, 0.75, 0.2, 14), mat('#5b3d22'));
    w.rotation.x = Math.PI / 2; w.position.set(0, 0.75, zz); w.castShadow = true; c.add(w); }
  c.add(box(2.4, 0.1, 0.1, '#7a5230', 2.2, 1.1, 0.5)); c.add(box(2.4, 0.1, 0.1, '#7a5230', 2.2, 1.1, -0.5)); g.add(c);
}
function carabao(g, x, z, ry = 0.6) {                                                                  // kalabaw
  const a = new THREE.Group(); a.position.set(x, 0, z); a.rotation.y = ry;
  a.add(box(3.2, 1.5, 1.5, '#4a4a52', 0, 1.9, 0)); a.add(box(1.1, 1.0, 1.0, '#45454c', 2.0, 2.2, 0));
  for (const zz of [-0.55, 0.55]) { const h = box(1.4, 0.18, 0.18, '#d9d0bd', 2.1, 2.85, zz * 1.6); h.rotation.y = zz > 0 ? -0.5 : 0.5; a.add(h); }
  for (const xx of [-1.2, 1.1]) for (const zz of [-0.5, 0.5]) a.add(box(0.35, 1.2, 0.35, '#3d3d44', xx, 0.6, zz));
  g.add(a);
}
function ground(g, c) { g.add(box(120, 0.2, 120, c, 0, -0.1, 0, { cast: false, rough: 1 })); }

const SETS = {
  living_room(g) { room(g, '#7cc06a', '#8a5a33'); door(g, -5, -5.75); shelf(g, 6.3, -5.2); sofa(g, 1, -4.2, '#f1ead8');
    windowLit(g, -8.75, 6, -1, Math.PI / 2); lamp(g, -3, -4.8); plant(g, 4.2, -5); frame(g, 1, 6.5, -5.75, '#5a8fd0'); frame(g, 3.4, 6.2, -5.75, '#d08f5a');
    g.add(box(7, 0.08, 5, '#c9b28a', 0, 0.02, 0.5, { cast: false })); return { sky: '#d9ecff', light: 'warm' }; },
  bedroom(g) { room(g, '#f2d184', '#7a5232'); bed(g, -4, -2.4); shelf(g, 6, -5.2); windowLit(g, 2, 6.5, -5.7);
    lamp(g, -7.2, -4.5); plant(g, 7.5, 2); frame(g, -4, 6.8, -5.75, '#8e44ad');
    return { sky: '#e8f2ff', light: 'warm' }; },
  kitchen(g) { room(g, '#e9e4d8', '#d9d2c3'); windowLit(g, 4, 6.5, -5.7); tv(g, 6, 1); for (let i = 0; i < 4; i++) g.add(box(2.2, 3, 2, '#ffffff', -6 + i * 2.3, 1.5, -4.8));
    g.add(box(9.4, 0.3, 2.2, '#3d3d3d', -2.5, 3.15, -4.8)); g.add(box(3, 3, 3, '#a0522d', 4, 1.5, -2)); return { sky: '#f2f6ff', light: 'cool' }; },
  house_outside(g) { g.add(box(80, 0.2, 80, '#4caf50', 0, -0.1, 0, { cast: false, rough: 1 }));
    g.add(box(6, 0.25, 40, '#cfcfcf', 0, 0.02, 8, { cast: false })); g.add(box(80, 0.2, 7, '#3c3c3c', 0, 0.02, 14, { cast: false }));
    house(g, 0, -6); house(g, -16, -6, '#cfe3c2'); house(g, 16, -6, '#e7d1b8'); tree(g, -8, 2); tree(g, 9, 3);
    for (let i = -6; i <= 6; i++) if (Math.abs(i) > 1) { g.add(box(0.25, 1.6, 0.25, '#ffffff', i * 1.2, 0.8, 4)); }
    g.add(box(15, 0.2, 0.2, '#ffffff', -4.3, 1.3, 4)); g.add(box(15, 0.2, 0.2, '#ffffff', 4.3, 1.3, 4));
    g.add(box(0.3, 2.2, 0.3, '#555', 3, 1.1, 5)); g.add(box(1.1, 0.8, 0.7, '#2c5fa8', 3, 2.4, 5));
    const car = new THREE.Group(); car.add(box(6, 1.4, 2.8, '#c0392b', 0, 1.2, 0)); car.add(box(3.4, 1.2, 2.6, '#a93226', -0.3, 2.4, 0));
    car.add(box(3.2, 1.0, 2.65, '#9ad0ff', -0.3, 2.45, 0, { rough: 0.15 })); for (const xx of [-2, 2]) for (const zz of [-1.3, 1.3]) car.add(box(1.2, 1.2, 0.5, '#111', xx, 0.6, zz));
    car.position.set(-7, 0, 13); g.add(car);
    for (let i = 0; i < 4; i++) g.add(box(4 + i, 1.2, 2.2, '#ffffff', -20 + i * 13, 22 + (i % 2) * 3, -40, { cast: false }));
    return { sky: '#7ec8ff', light: 'sun' }; },
  street_night(g) { g.add(box(80, 0.2, 80, '#2f3b2c', 0, -0.1, 0, { cast: false })); g.add(box(80, 0.2, 8, '#1f1f1f', 0, 0.02, 4, { cast: false }));
    house(g, -12, -10, '#6e6a60'); house(g, 12, -10, '#5d6470'); for (const x of [-6, 6]) { g.add(box(0.3, 7, 0.3, '#333', x, 3.5, 0));
      const lamp = box(1, 0.4, 1, '#fff5c0', x, 7, 0, { mat: new THREE.MeshStandardMaterial({ color: '#fff5c0', emissive: '#ffe58a', emissiveIntensity: 2 }) }); g.add(lamp); }
    return { sky: '#0c1020', light: 'night', fog: ['#0c1020', 8, 45] }; },
  graveyard_night(g) { g.add(box(80, 0.2, 80, '#2b3326', 0, -0.1, 0, { cast: false, rough: 1 }));
    for (let i = 0; i < 9; i++) stone(g, -10 + (i % 5) * 5, -2 - Math.floor(i / 5) * 6);
    for (let i = 0; i < 6; i++) tree(g, -16 + i * 6.5, -16, true);
    for (let i = 0; i < 20; i++) g.add(box(0.15, 2.2, 0.15, '#1a1a1a', -20 + i * 2, 1.1, -12));
    g.add(box(40, 0.15, 0.15, '#1a1a1a', 0, 2.1, -12));
    const moon = new THREE.Mesh(new THREE.SphereGeometry(2.2, 24, 16), new THREE.MeshBasicMaterial({ color: '#f3f1d8' })); moon.position.set(10, 22, -45); g.add(moon);
    for (const x of [-4, 4]) { g.add(box(0.3, 3, 0.3, '#333', x, 1.5, 2)); const l = new THREE.PointLight('#ffb36b', 10, 9); l.position.set(x, 3.2, 2); g.add(l);
      g.add(box(0.6, 0.6, 0.6, '#ffb36b', x, 3.2, 2, { mat: new THREE.MeshStandardMaterial({ color: '#ffb36b', emissive: '#ff9a3c', emissiveIntensity: 2 }) })); }
    return { sky: '#171a22', light: 'night', fog: ['#171a22', 6, 38] }; },
  classroom(g) { room(g, '#f3f0e6', '#b08355'); g.add(box(10, 4, 0.2, '#244f3b', 0, 6, -5.75));
    for (let r = 0; r < 2; r++) for (let c = 0; c < 3; c++) { g.add(box(2.6, 0.25, 1.6, '#c79a62', -5 + c * 5, 2.4, -2.5 - r * 3)); g.add(box(0.2, 2.4, 0.2, '#555', -5 + c * 5, 1.2, -2.5 - r * 3)); }
    return { sky: '#eaf4ff', light: 'cool' }; },
  park(g) { g.add(box(80, 0.2, 80, '#5cb85c', 0, -0.1, 0, { cast: false, rough: 1 })); for (let i = 0; i < 6; i++) tree(g, -15 + i * 6, -8 - (i % 2) * 4);
    g.add(box(5, 0.3, 1.4, '#8b5a2b', 0, 1.2, -2)); g.add(box(5, 1.4, 0.3, '#8b5a2b', 0, 2, -2.6)); return { sky: '#8fd3ff', light: 'sun' }; },
  hospital(g) { room(g, '#dfeef0', '#cfd8dc'); bed(g, 0, -2.4, '#ffffff'); g.add(box(1.2, 4, 1.2, '#b0bec5', 3.5, 2, -3));
    return { sky: '#f0fbff', light: 'cool' }; },
  rice_field(g) { ground(g, '#8d6e4a'); mountains(g);
    for (let i = 0; i < 3; i++) for (let j = 0; j < 2; j++) ricePaddy(g, -13 + i * 13, -6 - j * 9, 11, 7, j === 1);
    for (const [x, z] of [[-9, 6], [8, 6]]) ricePaddy(g, x, z, 7, 4);
    g.add(box(4, 0.1, 40, '#a1825c', 0, 0.06, 0, { cast: false }));                                   // path between the fields
    coconut(g, -12, -2, 10, 0.15); coconut(g, 13, -3, 9, -0.12); coconut(g, 18, -14, 11, 0.08); kubo(g, -20, -20, 0.8); carabao(g, 9, -1.5);
    return { sky: '#86cfff', light: 'sun' }; },
  bahay_kubo(g) { ground(g, '#6fb554'); mountains(g); g.add(box(8, 0.08, 30, '#a1825c', 0, 0.03, 4, { cast: false }));
    kubo(g, 0, -8); banana(g, -6, -5); banana(g, 6.5, -6); coconut(g, -10, -9, 10, 0.12); coconut(g, 11, -11, 11, -0.1);
    for (let i = 0; i < 9; i++) g.add(box(0.15, 1.2, 0.15, '#c9a66b', -12 + i * 1.5, 0.6, -2.5));  g.add(box(12, 0.12, 0.12, '#c9a66b', -6, 1, -2.5));
    g.add(box(0.9, 0.7, 0.9, '#7a5c3a', 4.5, 0.35, -3.5)); g.add(box(1.4, 1.2, 1.4, '#9c7a4a', -4.5, 0.6, -4));   // tapayan + sacks
    return { sky: '#8fd3ff', light: 'sun' }; },
  sari_sari(g) { ground(g, '#b59a74'); g.add(box(60, 0.1, 6, '#9e9e9e', 0, 0.05, 3, { cast: false }));
    const st = new THREE.Group(); st.position.set(0, 0, -6);
    st.add(box(10, 6, 5, '#f2c46d', 0, 3, 0)); st.add(box(11, 0.4, 6.5, '#2b8a3e', 0, 6.3, 0.6));
    const aw = box(11, 0.15, 2.4, '#e03131', 0, 4.6, 3.4); aw.rotation.x = 0.35; st.add(aw);
    st.add(box(7, 2.4, 0.1, '#3b2a1a', 0, 3.2, 2.52));                                                  // window opening
    for (let i = 0; i < 12; i++) st.add(box(0.06, 2.4, 0.06, '#dddddd', -3.3 + i * 0.6, 3.2, 2.6));     // iron grill
    for (let r = 0; r < 2; r++) for (let i = 0; i < 9; i++) st.add(box(0.45, 0.55, 0.4, ['#ff6b6b', '#ffd43b', '#4dabf7', '#69db7c', '#f783ac'][(i + r) % 5], -3 + i * 0.75, 2.6 + r * 1, 2.2));
    st.add(box(8, 1.2, 1, '#c08a4a', 0, 1.4, 3.1)); st.add(box(6, 1, 0.1, '#ffffff', 0, 5.6, 2.55));    // counter + blank sign
    g.add(st); coconut(g, -9, -4, 9, 0.1); banana(g, 8, -3); g.add(box(3, 1, 1, '#4dabf7', 7, 0.5, 0.5));   // bench
    house(g, -18, -10, '#d8f3dc'); house(g, 18, -10, '#ffe8cc');
    return { sky: '#86cfff', light: 'sun' }; },
  village(g) { ground(g, '#78b860'); mountains(g); g.add(box(7, 0.08, 80, '#b59a74', 0, 0.04, 0, { cast: false }));
    kubo(g, -10, -6, 0.9); kubo(g, 11, -8, 0.9); kubo(g, -4, -20, 0.8); coconut(g, -6, -2, 10, 0.12); coconut(g, 6, -3, 9, -0.14);
    coconut(g, 16, -2, 11, 0.06); banana(g, -14, -1); cart(g, 5.5, 1.5); carabao(g, -7.5, 2, -0.4);
    for (let i = 0; i < 6; i++) g.add(box(1.2, 0.08, 1.2, '#e9d8a6', -12 + i * 4.5, 0.05, 6, { cast: false }));   // drying palay mats
    return { sky: '#8fd3ff', light: 'sun' }; },
};

// ---------- moods (colour grade) ----------
const MOODS = {
  warm: { tint: 'rgba(255,170,90,0.10)', filter: 'saturate(1.15) contrast(1.05)', exp: 1.05 },
  happy: { tint: 'rgba(255,220,120,0.08)', filter: 'saturate(1.25) contrast(1.04) brightness(1.04)', exp: 1.1 },
  sad: { tint: 'rgba(80,110,170,0.22)', filter: 'saturate(0.6) contrast(1.05)', exp: 0.95 },
  fear: { tint: 'rgba(200,20,20,0.22)', filter: 'saturate(1.2) contrast(1.18)', exp: 1.0 },
  night: { tint: 'rgba(20,40,90,0.18)', filter: 'saturate(0.85) contrast(1.12) brightness(1.05)', exp: 1.15 },
  sunset: { tint: 'rgba(255,120,60,0.18)', filter: 'saturate(1.2) contrast(1.06)', exp: 1.0 },
  mystery: { tint: 'rgba(90,40,140,0.2)', filter: 'saturate(0.9) contrast(1.15)', exp: 0.95 },
};

// ---------- scene state ----------
let S = null, scene = null, cam = null, chars = {}, setInfo = null, shotIdx = -1, setGroup = null;
const lights = {};
function buildShot(sh) {
  scene = new THREE.Scene(); chars = {};
  const g = new THREE.Group(); scene.add(g); setGroup = g;
  setInfo = (SETS[sh.set] || SETS.living_room)(g);
  scene.background = col(setInfo.sky);
  if (setInfo.fog) scene.fog = new THREE.Fog(setInfo.fog[0], setInfo.fog[1], setInfo.fog[2]);
  const L = setInfo.light;
  const hemi = new THREE.HemisphereLight(L === 'night' ? '#4a5a8a' : '#ffffff', L === 'night' ? '#101010' : '#6b5a45', L === 'night' ? 1.0 : 1.1);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight(L === 'night' ? '#9fb3ff' : L === 'warm' ? '#ffe2b8' : '#ffffff', L === 'night' ? 1.6 : 2.2);
  sun.position.set(6, 14, 10); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -16, right: 16, top: 16, bottom: -16, near: 1, far: 50 }); sun.shadow.bias = -0.0005;
  scene.add(sun);
  if (L !== 'night' && L !== 'sun') { const fill = new THREE.PointLight('#fff1d6', 30, 25); fill.position.set(-3, 8, 6); scene.add(fill); }
  (sh.chars || []).forEach((c, i) => {
    const spec = (S.cast || {})[c.id] || { skin: SKINS[i % SKINS.length] };
    const ch = makeChar(spec); ch.userData.shot = c; chars[c.id] = ch; scene.add(ch);
  });
  cam = new THREE.PerspectiveCamera(sh.cam && sh.cam.type === 'wide' ? 50 : 40, W / H, 0.2, 200);
  gl.toneMappingExposure = (MOODS[sh.mood] || MOODS.warm).exp;
}

function pose(ch, act, t, life) {
  const P = ch.userData.P, c = ch.userData.shot;
  const from = c.from || c.pos || [0, 0], to = c.to || from;
  const k = act === 'walk' || act === 'run' ? ease(t) : 0;
  const x = lerp(from[0], to[0], k), z = lerp(from[1], to[1], k);
  ch.position.set(x, 0, z); ch.rotation.set(0, (c.face_dir ?? (to[0] !== from[0] || to[1] !== from[1] ? Math.atan2(to[0] - from[0], to[1] - from[1]) : 0)), 0);
  for (const k2 of ['armL', 'armR', 'legL', 'legR']) P[k2].rotation.set(0, 0, 0);
  P.head.rotation.set(0, 0, 0); P.torso.position.y = 3; ch.rotation.x = 0; ch.position.y = 0;
  const br = Math.sin(life * 2.2) * 0.04;
  P.torso.position.y = 3 + br; P.head.position.y = 4.6 + br;
  if (act === 'walk' || act === 'run') { const sp = act === 'run' ? 11 : 7, a = act === 'run' ? 0.9 : 0.55;
    const s2 = Math.sin(life * sp) * a; P.armL.rotation.x = s2; P.armR.rotation.x = -s2; P.legL.rotation.x = -s2; P.legR.rotation.x = s2; }
  if (act === 'talk') { P.head.rotation.x = Math.sin(life * 9) * 0.05; P.armR.rotation.x = -0.4 + Math.sin(life * 3) * 0.25; }
  if (act === 'wave') { P.armR.rotation.z = 2.6; P.armR.rotation.x = Math.sin(life * 8) * 0.35; }
  if (act === 'point') { P.armR.rotation.x = -1.5; }
  if (act === 'hug') { P.armL.rotation.x = -1.3; P.armR.rotation.x = -1.3; P.armL.rotation.z = -0.35; P.armR.rotation.z = 0.35; }
  if (act === 'scared') { ch.position.x += Math.sin(life * 40) * 0.03; P.armL.rotation.x = -2.2; P.armR.rotation.x = -2.2; P.armL.rotation.z = -0.4; P.armR.rotation.z = 0.4; }
  if (act === 'cry') { P.head.rotation.x = 0.35; P.armL.rotation.x = -2.4; P.armR.rotation.x = -2.4; P.torso.position.y += Math.sin(life * 14) * 0.03; }
  if (act === 'sit') { P.legL.rotation.x = -1.57; P.legR.rotation.x = -1.57; ch.position.y = -0.45; }
  if (act === 'lie') { ch.rotation.x = -1.57; ch.position.y = 0.55 + (c.on_bed ? 1.1 : 0); }
  if (act === 'fall') { ch.rotation.x = -1.57 * ease(t * 2); ch.position.y = 0.5 * ease(t * 2); }
  if (act === 'jump') { ch.position.y = Math.abs(Math.sin(life * 5)) * 1.2; P.armL.rotation.z = -2.6; P.armR.rotation.z = 2.6; }
  if (act === 'look_around') { P.head.rotation.y = Math.sin(life * 2.5) * 0.7; }
  if (act === 'angry') { P.armL.rotation.x = -0.5; P.armR.rotation.x = -0.5; ch.position.x += Math.sin(life * 25) * 0.015; }
  if (act === 'dance') { P.armL.rotation.z = -1.2 + Math.sin(life * 6) * 0.8; P.armR.rotation.z = 1.2 - Math.sin(life * 6) * 0.8; ch.position.y = Math.abs(Math.sin(life * 6)) * 0.3; }
  let face = c.face || 'neutral';
  if (face !== 'dead' && face !== 'sleep' && Math.floor(life * 10) % 37 === 0) face = 'sleep';   // blink
  setFace(ch, face);
}

function placeCamera(sh, t) {
  const c = sh.cam || {}, tgt = chars[c.target] || Object.values(chars)[0];
  let p = new THREE.Vector3(0, 1.6, 0);
  if (tgt) { tgt.updateMatrixWorld(); p = new THREE.Vector3(); tgt.userData.P.head.getWorldPosition(p); }
  const type = c.type || 'medium', push = 1 - 0.12 * ease(t);
  const sway = new THREE.Vector3(Math.sin(t * 3.1) * 0.03, Math.sin(t * 2.3) * 0.03, 0);
  const rot = tgt ? tgt.rotation.y : 0, fx = Math.sin(rot), fz = Math.cos(rot);
  const front = (d, h) => new THREE.Vector3(p.x + fx * d * push, p.y + h, p.z + fz * d * push);
  let eye, look = p.clone();
  if (type === 'close') { eye = front(2.3, 0.1); }
  else if (type === 'extreme_close') { eye = front(1.55, 0.0); }
  else if (type === 'low') { eye = front(3.6, -1.9); look.y += 0.1; }
  else if (type === 'high') { eye = front(3.2, 2.8); }
  else if (type === 'top') { eye = new THREE.Vector3(p.x, p.y + 3.2 * push, p.z + 0.4); }
  else if (type === 'wide') { eye = new THREE.Vector3(p.x + 1.5, p.y + 1.5, p.z + 10 * push); look.y -= 0.6; }
  else if (type === 'over') { eye = new THREE.Vector3(p.x - fx * 4.2 + fz * 1.6, p.y + 0.9, p.z - fz * 4.2 - fx * 1.6); look = front(5, -0.8); }
  else { eye = front(6.2, 0.1); look.y -= 0.55; }
  cam.position.copy(eye.add(sway)); cam.lookAt(look);
  // nothing may stand between the camera and the face: other characters step out of the shot,
  // walls and furniture pull the camera in front of them
  for (const ch of Object.values(chars)) {
    if (ch === tgt) { ch.visible = true; continue; }
    ch.updateMatrixWorld(); const q = new THREE.Vector3(); ch.userData.P.head.getWorldPosition(q);
    const toT = look.clone().sub(cam.position), toC = q.clone().sub(cam.position);
    const along = toC.dot(toT.clone().normalize()), side = toC.clone().sub(toT.clone().normalize().multiplyScalar(along)).length();
    ch.visible = !(along > 0 && along < toT.length() && side < 1.1);
  }
  if (tgt) {
    const dir = look.clone().sub(cam.position), dist = dir.length(); dir.normalize();
    const rc = new THREE.Raycaster(look.clone(), dir.clone().negate(), 0.4, dist);
    const blockers = setGroup ? rc.intersectObject(setGroup, true) : [];
    if (blockers.length) cam.position.copy(look.clone().add(dir.clone().negate().multiplyScalar(Math.max(0.9, blockers[0].distance - 0.25))));
    cam.lookAt(look);
  }
}

function caption(time) {
  if (!S.showCaptions) return;
  const cp = (S.captions || []).find(c => time >= c.s && time < c.e); if (!cp) return;
  const t = (time - cp.s), a = ease(t * 8), y = H * 0.66;
  ctx.save(); ctx.textAlign = 'center'; ctx.lineJoin = 'round'; ctx.globalAlpha = a;
  const scale = 0.85 + 0.15 * ease(t * 10); ctx.translate(W / 2, y); ctx.scale(scale, scale);
  const font = s => `900 ${s}px "Arial Rounded MT Bold","Nunito","Poppins","DejaVu Sans",sans-serif`;
  if (cp.key) {
    ctx.font = font(64); ctx.lineWidth = 12; ctx.strokeStyle = 'rgba(0,0,0,0.85)'; ctx.fillStyle = '#fff';
    if (cp.text) { ctx.strokeText(cp.text, 0, 0); ctx.fillText(cp.text, 0, 0); }
    ctx.font = font(86); ctx.lineWidth = 14; ctx.strokeText(cp.key.toUpperCase(), 0, cp.text ? 94 : 0);
    ctx.fillStyle = cp.color || '#39ff6a'; ctx.fillText(cp.key.toUpperCase(), 0, cp.text ? 94 : 0);
  } else {
    ctx.font = font(72); ctx.lineWidth = 13; ctx.strokeStyle = 'rgba(0,0,0,0.85)'; ctx.fillStyle = '#fff';
    ctx.strokeText(cp.text, 0, 0); ctx.fillText(cp.text, 0, 0);
  }
  ctx.restore();
}

// ---------- public ----------
window.loadStory = function (story) { S = story; shotIdx = -1; S._starts = []; let acc = 0;
  for (const sh of S.shots) { S._starts.push(acc); acc += sh.dur; } S._total = acc; return acc; };
window.renderFrame = function (f, fps = 60) {
  const time = f / fps; let i = S._starts.length - 1;
  while (i > 0 && S._starts[i] > time) i--;
  const sh = S.shots[i]; if (i !== shotIdx) { buildShot(sh); shotIdx = i; }
  const life = time - S._starts[i], t = Math.min(1, life / sh.dur);
  for (const c of sh.chars || []) pose(chars[c.id], c.action || 'idle', t, life);
  placeCamera(sh, t); gl.render(scene, cam);
  const m = MOODS[sh.mood] || MOODS.warm;
  ctx.filter = m.filter; ctx.drawImage(gl.domElement, 0, 0); ctx.filter = 'none';
  ctx.fillStyle = m.tint; ctx.fillRect(0, 0, W, H);
  const v = ctx.createRadialGradient(W / 2, H / 2, H * 0.3, W / 2, H / 2, H * 0.75);
  v.addColorStop(0, 'rgba(0,0,0,0)'); v.addColorStop(1, 'rgba(0,0,0,0.45)'); ctx.fillStyle = v; ctx.fillRect(0, 0, W, H);
  if (life < 0.12) { ctx.fillStyle = `rgba(255,255,255,${0.35 * (1 - life / 0.12)})`; ctx.fillRect(0, 0, W, H); }  // quick flash cut
  caption(time);
  return out.toDataURL('image/jpeg', 0.9);
};
window.READY = true;
