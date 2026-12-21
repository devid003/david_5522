// node film.mjs <story.json> <f0> <f1> <fps> <out.mp4>   (cwd = the blocky folder)
import { createRequire } from 'node:module'; import http from 'node:http'; import fs from 'node:fs'; import path from 'node:path';
import { spawn } from 'node:child_process';
const [storyF, f0, f1, fps, outF] = process.argv.slice(2); const R = process.cwd();
const req = createRequire(path.join(process.env.NODE_PATH || path.join(R, 'node_modules'), 'x.js'));
const { chromium } = req('playwright');
const srv = http.createServer((q, r) => { const p = path.join(R, decodeURIComponent(q.url.split('?')[0]));
  fs.readFile(p, (e, d) => { if (e) { r.writeHead(404); r.end(); return; }
    r.writeHead(200, { 'content-type': p.endsWith('.js') ? 'text/javascript' : 'text/html' }); r.end(d); }); }).listen(0, '127.0.0.1');
await new Promise(o => srv.once('listening', o));
const b = await chromium.launch({ ...(process.env.CHROME ? { executablePath: process.env.CHROME } : {}),
  args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const pg = await b.newPage({ viewport: { width: 1080, height: 1920 } });
pg.on('pageerror', e => console.error('page:', e.message));
await pg.goto('http://127.0.0.1:' + srv.address().port + '/index.html');
await pg.waitForFunction(() => window.READY === true, null, { timeout: 60000 });
await pg.evaluate(s => loadStory(s), JSON.parse(fs.readFileSync(storyF, 'utf8')));
const ff = spawn('ffmpeg', ['-v', 'error', '-y', '-f', 'image2pipe', '-framerate', fps, '-c:v', 'mjpeg', '-i', '-', '-c:v', 'libx264',
  '-preset', 'veryfast', '-crf', '19', '-pix_fmt', 'yuv420p', '-r', fps, outF], { stdio: ['pipe', 'inherit', 'inherit'] });
for (let f = +f0; f < +f1; f++) {
  const d = await pg.evaluate(([i, r]) => renderFrame(i, r), [f, +fps]);
  if (!ff.stdin.write(Buffer.from(d.split(',')[1], 'base64'))) await new Promise(o => ff.stdin.once('drain', o));
  if (f % 30 === 0) console.log('frame', f);
}
ff.stdin.end(); await new Promise(o => ff.on('close', o)); await b.close(); srv.close();
