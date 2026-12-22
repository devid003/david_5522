/* Hardware ID: the same phone/PC gives the same ID even in incognito, another browser or after clearing cookies.
   Only hardware facts (graphics chip, screen, CPU cores, memory, time zone), nothing personal. */
(function(){try{
  if(!window.crypto||!crypto.subtle) return;
  var r='', c=document.createElement('canvas'), gl=c.getContext('webgl')||c.getContext('experimental-webgl');
  if(gl){ var d=gl.getExtension('WEBGL_debug_renderer_info');
    r=(d?gl.getParameter(d.UNMASKED_VENDOR_WEBGL)+'|'+gl.getParameter(d.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.RENDERER))+'|'+gl.getParameter(gl.MAX_TEXTURE_SIZE); }
  var w=screen.width, h=screen.height;
  var parts=[r, Math.min(w,h)+'x'+Math.max(w,h)+'x'+screen.colorDepth, Math.round((window.devicePixelRatio||1)*100),
    navigator.hardwareConcurrency||'', navigator.deviceMemory||'', navigator.maxTouchPoints||0,
    (Intl.DateTimeFormat().resolvedOptions().timeZone||''), (navigator.platform||'').replace(/\s.*/,'')];
  crypto.subtle.digest('SHA-256', new TextEncoder().encode(parts.join('#'))).then(function(b){
    var hx=Array.from(new Uint8Array(b)).map(function(x){return ('0'+x.toString(16)).slice(-2);}).join('').slice(0,40);
    document.cookie='shw='+hx+';path=/;max-age=34560000;SameSite=Lax'+(location.protocol==='https:'?';Secure':'');
  });
}catch(e){}})();
