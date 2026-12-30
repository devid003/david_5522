document.addEventListener('submit',function(e){var f=e.target,q=f.getAttribute('data-ask');if(q&&!confirm(q)){e.preventDefault();return}
 var b=e.submitter;setTimeout(function(){f.querySelectorAll('button').forEach(function(x){x.disabled=true})},0);setTimeout(function(){f.querySelectorAll('button').forEach(function(x){x.disabled=false})},9000)});
document.querySelectorAll('.clip img').forEach(function(i){function bad(){i.remove()}i.complete&&!i.naturalWidth?bad():i.addEventListener('error',bad)});
document.querySelectorAll('select[data-go]').forEach(function(s){s.addEventListener('change',function(){location=s.getAttribute('data-go')+s.value})});
document.querySelectorAll('[data-w]').forEach(function(i){i.style.width=i.getAttribute('data-w')+'%'});
var u=document.querySelector('input[name=url]'),v=document.getElementById('viewbox');if(u&&v)u.addEventListener('input',function(){v.hidden=/youtu\.?be/.test(u.value)});
document.addEventListener('click',function(e){var b=e.target.closest('[data-copy]');if(!b)return;var t=b.dataset.t||(b.dataset.t=b.textContent);function done(x){b.textContent=x;setTimeout(function(){b.textContent=t},1500)}
 if(b.href){ // a link that opens a new tab: the copy has to be finished before this page loses the focus
  var a=document.createElement('textarea'),ok=0;a.value=b.getAttribute('data-copy');a.readOnly=true;a.style.cssText='position:fixed;top:0;left:0;opacity:0';document.body.appendChild(a);a.select();a.setSelectionRange(0,a.value.length);
  try{ok=document.execCommand('copy')}catch(x){}a.remove();if(ok)return done('Copied')}
 navigator.clipboard?navigator.clipboard.writeText(b.getAttribute('data-copy')).then(function(){done('Copied')},function(){done('Not copied')}):done('Not copied')});
// pages that wait for news load again by themselves, but never while something is being typed
if(document.body.hasAttribute('data-wait')){var touched=0;document.addEventListener('input',function(){touched=1});setInterval(function(){if(!touched&&!document.hidden)location.reload()},30000)}
// raw clips, live: a clip somebody got shows who has it, then leaves the page
(function(){var box=document.querySelector('[data-live]');if(!box)return;var pick=box.dataset.pick,known=null,busy=0,list=document.getElementById('took'),fresh=document.getElementById('fresh'),seen=null;
 function el(t,x,c){var e=document.createElement(t);if(x!=null)e.textContent=x;if(c)e.className=c;return e}
 function ago(m){return m<1?'just now':m<60?m+' min ago':Math.floor(m/60)+' h ago'}
 function draw(took){if(!took.length)return;list.textContent='';took.slice(0,12).forEach(function(t){var l=el('li',null,seen&&!seen[t.id+t.by]?'hot':''),s=el('span','taken by ','soft');s.append(el('em',t.by),', '+ago(t.mins));l.append(el('b',t.title),el('span',t.status||'PENDING','tag status-'+(t.status||'PENDING').toLowerCase()),s);list.append(l)});seen={};took.forEach(function(t){seen[t.id+t.by]=1})}
 function leave(c,by){if(c.dataset.gone)return;c.dataset.gone=1;c.querySelectorAll('button').forEach(function(b){b.disabled=true});
  if(by){var o=el('div','Clip taken by','over');o.append(el('b',by));c.append(o)}setTimeout(function(){c.classList.add('bye');setTimeout(function(){c.remove()},420)},by?3000:0)}
 function look(){if(busy||document.hidden)return;busy=1;fetch(box.dataset.live,{headers:{Accept:'application/json'}}).then(function(r){if(!r.ok||r.redirected)throw 0;return r.json()}).then(function(d){
  var free={},n={'':0},who={};d.took.forEach(function(t){who[t.id]=t.by});d.free.forEach(function(f){var k=f[1]||'other';free[f[0]]=1;n['']++;n[k]=(n[k]||0)+1});
  document.querySelectorAll('[data-k]').forEach(function(a){a.querySelector('span').textContent=n[a.dataset.k]||0});
  box.querySelectorAll('.clip[data-id]').forEach(function(c){if(!free[c.dataset.id])leave(c,who[c.dataset.id])});
  if(!known)known=free;for(var i in known)if(!free[i])delete known[i];var m=d.free.filter(function(f){return!known[f[0]]&&(!pick||(f[1]||'other')==pick)}).length;
  fresh.hidden=!m;fresh.textContent=m+(m==1?' new clip':' new clips')+'. Show';draw(d.took)}).catch(function(){}).then(function(){busy=0})}
 fresh.addEventListener('click',function(){location.reload()});document.addEventListener('visibilitychange',look);look();setInterval(look,2500)})();
document.addEventListener('click',function(e){var o=e.target.closest('[data-open]'),c=e.target.closest('[data-close]');if(o){var d=document.getElementById(o.dataset.open);d.showModal();var v=d.querySelector('video[data-src]');if(v&&!v.src){v.src=v.dataset.src;v.play().catch(function(){})}}if(c)c.closest('dialog').close()});document.querySelectorAll('dialog.watch').forEach(function(d){var v=d.querySelector('video');if(!v)return;d.addEventListener('close',function(){v.pause();v.removeAttribute('src');v.load()});v.addEventListener('error',function(){if(d.open&&v.getAttribute('src'))v.poster=''},true)});
(function(){function o(){var d=location.hash&&document.getElementById(location.hash.slice(1));if(d&&d.tagName==='DETAILS'){d.open=true;d.scrollIntoView()}}o();addEventListener('hashchange',o)})();
document.addEventListener('change',function(e){var i=e.target;if(i.type!=='file')return;var max=+(i.dataset.max||100),most=+(i.dataset.most||1),f=[].slice.call(i.files),mb=f.reduce(function(a,x){return a+x.size},0)/1048576;
 var why=f.length>most?'Choose up to '+most+' files.':mb>max?'That is '+mb.toFixed(0)+' MB. The most is '+max+' MB.':'';i.setCustomValidity(why);var n=document.getElementById(i.id+'n');if(n)n.textContent=why||f.map(function(x){return x.name}).join(', ');if(why)i.reportValidity()});
document.addEventListener('click',function(e){var b=e.target.closest('[data-tab]');if(!b)return;var c=b.closest('.caps');c.querySelectorAll('[data-tab]').forEach(function(x){x.setAttribute('aria-pressed',x===b)});c.querySelectorAll('.cap').forEach(function(x,i){x.hidden=i!=b.dataset.tab})});

// owner clips: select-all tick for bulk remove
document.addEventListener('change',function(e){var a=e.target.closest('[data-checkall]');if(!a)return;document.querySelectorAll('input[name="'+a.dataset.checkall+'"]').forEach(function(i){i.checked=a.checked})});

// Face ID anti-fraud notice: pops up on apply/verify, tick required before closing
(function(){var d=document.getElementById('idwarn');if(!d)return;var ok=document.getElementById('idok'),go=document.getElementById('idgo');function sync(){go.disabled=!ok.checked}ok.addEventListener('change',sync);sync();d.addEventListener('cancel',function(e){if(!ok.checked)e.preventDefault()});setTimeout(function(){if(!d.open&&!document.querySelector('dialog[open]'))d.showModal()},350)})();
// Face ID verification: LIVE camera only, no manual upload/gallery. DAPAT CLEAR:
// dark, glare, blurry/low-detail or small captures are refused here (and again on the server).
(function(){var box=document.querySelector('[data-idlive]');if(!box)return;
 var v=document.getElementById('idcamv'),img=document.getElementById('idshot'),msg=document.getElementById('idcammsg'),
     start=document.getElementById('idcamstart'),cap=document.getElementById('idcamcap'),redo=document.getElementById('idcamredo'),
     data=document.getElementById('idselfiedata'),stream=null;
 function stop(){if(stream){stream.getTracks().forEach(function(t){t.stop()});stream=null}}
 function fail(t){msg.textContent=t;start.hidden=false;cap.hidden=true}
 function clearWhy(c){ // '' when clear enough; same idea as the server gate
  if(Math.min(c.width,c.height)<720||Math.max(c.width,c.height)<960)return 'too small ('+c.width+'x'+c.height+') — move closer, face + ID big in frame';
  var s=document.createElement('canvas');s.width=320;s.height=Math.max(1,Math.round(320*c.height/c.width));
  var x=s.getContext('2d');x.drawImage(c,0,0,s.width,s.height);
  var d=x.getImageData(0,0,s.width,s.height).data,g=[],sum=0,i,y;
  for(i=0;i<d.length;i+=4){y=0.299*d[i]+0.587*d[i+1]+0.114*d[i+2];g.push(y);sum+=y}
  var mean=sum/g.length,vr=0,edge=0,n=0;
  for(i=0;i<g.length;i++){vr+=(g[i]-mean)*(g[i]-mean);if(i%s.width<s.width-1){edge+=Math.abs(g[i]-g[i+1]);n++}}
  var spread=Math.sqrt(vr/g.length),detail=edge/Math.max(1,n);
  if(mean<45)return 'too dark — face a bright light/window, no shadow on face or ID';
  if(mean>232)return 'too bright/glare — ID text washed out, tilt the ID a little';
  if(spread<16||detail<4)return 'blurry or low-detail — hold steady, clean the lens, ID close and readable';
  return ''}
 start.addEventListener('click',function(){
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia){fail('Live camera is not available in this browser. Open this page in Chrome/Safari on HTTPS and allow camera access. Manual upload/gallery is not accepted.');return}
  start.disabled=true;msg.textContent='Opening live camera… allow camera access.';
  navigator.mediaDevices.getUserMedia({video:{facingMode:'user',width:{ideal:1920},height:{ideal:1440}},audio:false}).then(function(s){
   stream=s;v.srcObject=s;v.hidden=false;img.hidden=true;data.value='';start.hidden=true;start.disabled=false;cap.hidden=false;redo.hidden=true;
   msg.textContent='LIVE: bright light, hold your valid ID beside your face — face and ID text clear/readable — then tap Capture photo.';
   return v.play();
  }).catch(function(){start.disabled=false;fail('Camera blocked. Allow camera access for this site in your browser settings, then tap Start live camera again. Manual upload/gallery is not accepted.')});
 });
 cap.addEventListener('click',function(){
  if(!stream||!v.videoWidth){fail('Camera is not ready yet. Tap Start live camera first.');return}
  var scale=Math.min(1,1600/v.videoWidth),c=document.createElement('canvas');
  c.width=Math.round(v.videoWidth*scale);c.height=Math.round(v.videoHeight*scale);
  c.getContext('2d').drawImage(v,0,0,c.width,c.height);
  var why=clearWhy(c);
  img.src=c.toDataURL('image/jpeg',0.92);img.hidden=false;
  if(why){data.value='';msg.textContent='❌ Not clear: '+why+'. DAPAT CLEAR — tap Retake and capture LIVE again.';cap.hidden=true;redo.hidden=false;stop();v.hidden=true;return}
  data.value=img.src;v.hidden=true;stop();
  cap.hidden=true;redo.hidden=false;msg.textContent='✅ Clear live Face ID captured. Check face + ID are readable, or Retake. Then submit.';
 });
 redo.addEventListener('click',function(){data.value='';img.hidden=true;redo.hidden=true;start.hidden=false;start.click()});
 document.addEventListener('submit',function(e){
  if(!box.closest('form')||e.target!==box.closest('form'))return;
  if(!data.value){e.preventDefault();e.stopPropagation();msg.textContent='⚠️ Capture a CLEAR Face ID with the LIVE camera first. Manual upload/gallery is not accepted.';
   box.scrollIntoView({behavior:'smooth',block:'center'});start.focus()}
 },true);
})();
