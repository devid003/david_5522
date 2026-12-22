// node sniff.mjs <url>  → prints JSON {videos:[{url, type, size, headers}], title}
// Opens a share page (Frame.io, Vimeo review, Dropbox, any player page) in a real browser,
// presses play and lists every video file / stream the page loads.
import { createRequire } from 'node:module'; import path from 'node:path';
const req = createRequire(path.join(process.env.NODE_PATH || path.join(process.cwd(), 'node_modules'), 'x.js'));
const { chromium } = req('playwright');
const url = process.argv[2];
const b = await chromium.launch({ ...(process.env.CHROME ? { executablePath: process.env.CHROME } : {}), args: ['--autoplay-policy=no-user-gesture-required'] });
const ctx = await b.newContext({ viewport: { width: 1366, height: 900 },
  userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36' });
const pg = await ctx.newPage();
const found = new Map();
pg.on('response', async r => {
  try {
    const u = r.url(), ct = (r.headers()['content-type'] || '').toLowerCase();
    const len = +(r.headers()['content-length'] || 0);
    const isM3u8 = /\.m3u8(\?|$)/i.test(u) || ct.includes('mpegurl');
    const isVid = ct.startsWith('video/') || /\.(mp4|mov|webm|m4v)(\?|$)/i.test(u);
    if ((isM3u8 || isVid) && !u.startsWith('blob:')) {
      const reqH = r.request().headers();
      const prev = found.get(u.split('?')[0]);
      if (!prev || len > prev.size) found.set(u.split('?')[0], { url: u, type: isM3u8 ? 'hls' : 'file', size: len,
        headers: { referer: reqH['referer'] || url, 'user-agent': reqH['user-agent'] || '' } });
    }
  } catch (e) {}
});
let title = '';
try {
  await pg.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await pg.waitForTimeout(6000);
  for (const sel of ['button[aria-label*="lay" i]', '[data-testid*="play" i]', '.vjs-big-play-button', 'button:has-text("Play")', 'video']) {
    try { const el = await pg.$(sel); if (el) { await el.click({ timeout: 2000 }); break; } } catch (e) {}
  }
  await pg.evaluate(() => document.querySelectorAll('video').forEach(v => { try { v.muted = true; v.play(); } catch (e) {} }));
  await pg.waitForTimeout(8000);
  const srcs = await pg.evaluate(() => [...document.querySelectorAll('video, video source')].map(v => v.currentSrc || v.src).filter(Boolean));
  for (const s of srcs) if (!s.startsWith('blob:') && !found.has(s.split('?')[0])) found.set(s.split('?')[0], { url: s, type: /m3u8/i.test(s) ? 'hls' : 'file', size: 0, headers: { referer: url } });
  const og = await pg.evaluate(() => (document.querySelector('meta[property="og:video"],meta[property="og:video:url"],meta[property="og:video:secure_url"]') || {}).content || '');
  if (og && !found.has(og.split('?')[0])) found.set(og.split('?')[0], { url: og, type: /m3u8/i.test(og) ? 'hls' : 'file', size: 0, headers: { referer: url } });
  title = await pg.title();
} catch (e) { console.error('sniff:', e.message); }
console.log(JSON.stringify({ title, videos: [...found.values()] }));
await b.close();
