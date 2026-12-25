// LevelUp Lifts: 一覧のしぼりこみ・目次の今いる場所・リンクのコピー（データは集めない）
(function(){
  var grid=document.querySelector('[data-grid]');
  if(grid){
    var cards=[].slice.call(grid.children),q=document.querySelector('[data-search]'),chips=[].slice.call(document.querySelectorAll('[data-topic]')),
        empty=document.querySelector('[data-empty]'),topic='all';
    function apply(){
      var t=(q&&q.value||'').trim().toLowerCase(),shown=0;
      cards.forEach(function(c){var ok=(topic==='all'||c.dataset.topic===topic)&&(!t||c.dataset.text.indexOf(t)>-1);c.hidden=!ok;if(ok)shown++;});
      if(empty)empty.style.display=shown?'none':'block';
    }
    chips.forEach(function(b){b.addEventListener('click',function(e){e.preventDefault();topic=b.dataset.topic;
      chips.forEach(function(x){x.setAttribute('aria-pressed',x===b?'true':'false');});apply();});});
    if(q)q.addEventListener('input',apply);
  }
  var links=[].slice.call(document.querySelectorAll('.toc a'));
  if(links.length&&'IntersectionObserver' in window){
    var io=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){
      links.forEach(function(a){a.classList.toggle('on',a.getAttribute('href')==='#'+e.target.id);});}});},{rootMargin:'-30% 0px -60% 0px'});
    links.forEach(function(a){var s=document.querySelector(a.getAttribute('href'));if(s)io.observe(s);});
  }
  var cp=document.querySelector('[data-copy]');
  if(cp)cp.addEventListener('click',function(){var u=cp.dataset.copy;
    (navigator.clipboard?navigator.clipboard.writeText(u):Promise.reject()).then(function(){cp.textContent='Copied!';},function(){window.prompt('Copy this link:',u);});});
})();
