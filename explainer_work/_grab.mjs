import http from 'node:http';import fs from 'node:fs';import path from 'node:path';import {spawn} from 'node:child_process';import {createRequire} from 'node:module';
const require=createRequire(process.env.KIT+'/');const {chromium}=require('playwright');const [from,to,fps,out,crf]=process.argv.slice(2);
const T={'.html':'text/html','.js':'text/javascript','.woff2':'font/woff2'};
const s=http.createServer((q,r)=>{const f=path.join(process.cwd(),path.normalize(decodeURIComponent(q.url.split('?')[0])));fs.readFile(f,(e,d)=>{r.writeHead(e?404:200,{'Content-Type':T[path.extname(f)]||'application/octet-stream'});r.end(d);});});
await new Promise(k=>s.listen(0,'127.0.0.1',k));const b=await chromium.launch({executablePath:process.env.CHROME,args:['--no-sandbox','--disable-dev-shm-usage']});
const p=await b.newPage();const errs=[];p.on('pageerror',e=>errs.push(e.message));await p.goto('http://127.0.0.1:'+s.address().port+'/index.html?render=1');
await p.waitForFunction(()=>window.ready,null,{timeout:60000});
if(out==='events'){const v=await p.evaluate(()=>{for(const k of window.FILM.scenes)for(const q of [.1,.5,.95])window.renderAt(k.start+(k.end-k.start)*q);return window.events();});console.log(JSON.stringify({events:v,errs}));}
else{const f=spawn('ffmpeg',['-y','-v','error','-f','image2pipe','-c:v','mjpeg','-framerate',fps,'-i','-','-vf','scale=out_range=tv:out_color_matrix=bt709,format=yuv420p','-c:v','libx264','-preset','veryfast','-crf',crf,'-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709','-g','60','-threads','1',out],{stdio:['pipe','inherit','inherit']});
const done=new Promise(k=>f.on('close',k));
for(let i=+from;i<+to;i++){const u=await p.evaluate(t=>{window.renderAt(t);return document.getElementById('c').toDataURL('image/jpeg',.93)},i/+fps);if(!f.stdin.write(Buffer.from(u.slice(23),'base64')))await new Promise(k=>f.stdin.once('drain',k));}
f.stdin.end();const c=await done;if(c||errs.length){console.error(errs[0]||'ffmpeg '+c);process.exitCode=1;}}
await b.close();s.close();
