/* popClose(el, after): play the closing animation, then remove (or hide) the pop-up. */
(function(){
  if(window.popClose) return;
  var SEL='.aipk,.ldpk,.ddone,#tpbg.on,#mnotices';
  function sync(){ if(!document.body) return; document.body.classList.toggle('pop-open', !!document.querySelector(SEL)); }
  window.popClose=function(el, after, keep){
    if(!el||el.classList.contains('pop-closing')) return;
    var reduce=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.classList.add('pop-closing');
    setTimeout(function(){
      el.classList.remove('pop-closing');
      if(keep) el.classList.remove('on'); else el.remove();
      sync(); if(after) after();
    }, reduce?0:200);
  };
  new MutationObserver(sync).observe(document.documentElement,{childList:true,subtree:true,attributes:true,attributeFilter:['class']});
  document.addEventListener('keydown',function(e){            // Esc closes the top pop-up
    if(e.key!=='Escape') return;
    var t=document.querySelector('.ldpk,.aipk,.ddone,#tpbg.on'); if(t) window.popClose(t,null,t.id==='tpbg');
  });
})();
