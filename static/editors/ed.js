document.addEventListener('submit',function(e){var f=e.target,q=f.getAttribute('data-ask');if(q&&!confirm(q)){e.preventDefault();return}
 var b=e.submitter;setTimeout(function(){f.querySelectorAll('button').forEach(function(x){x.disabled=true})},0);setTimeout(function(){f.querySelectorAll('button').forEach(function(x){x.disabled=false})},9000)});
document.querySelectorAll('.clip img').forEach(function(i){function bad(){i.remove()}i.complete&&!i.naturalWidth?bad():i.addEventListener('error',bad)});
document.querySelectorAll('select[data-go]').forEach(function(s){s.addEventListener('change',function(){location=s.getAttribute('data-go')+s.value})});
document.querySelectorAll('[data-w]').forEach(function(i){i.style.width=i.getAttribute('data-w')+'%'});
var u=document.querySelector('input[name=url]'),v=document.getElementById('viewbox');if(u&&v)u.addEventListener('input',function(){v.hidden=/youtu\.?be/.test(u.value)});
if(document.body.hasAttribute('data-wait'))setTimeout(function(){location.reload()},30000);
