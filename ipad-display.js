// Adapt the renderer's existing events and acknowledgments in this frame only.
// Search approval, if enabled, is only available at the Mac operator window.
(() => {
  let send;
  // Use the mirror's h1 typography without creating a name or a paint receipt.
  const notice=document.createElement('h1');
  notice.textContent='Your face is hard to recognize.';
  notice.style.color='#ff191b';
  notice.setAttribute('role','status');
  notice.hidden=true;
  document.body.append(notice);
  let shownVisit, timer;
  function clearNotice(){
    clearTimeout(timer);
    notice.hidden=true;
    window.frameElement.style.mixBlendMode='';
  }
  function updateNotice({mode,visit,phase,name}){
    // The Mac releases the finished run after five seconds. Keep the notice
    // for the rest of its ten seconds while that visitor is still present.
    if(mode==='live' && !name && phase==='wait_clear' && !visit)return;
    if(mode!=='live' || name || !visit || !['no_match','poor_quality','complete'].includes(phase)){
      clearNotice();
      return;
    }
    if(visit===shownVisit)return;
    clearNotice();
    shownVisit=visit;
    notice.hidden=false;
    window.frameElement.style.mixBlendMode='normal';
    timer=setTimeout(clearNotice,10000);
  }
  window.EventSource=class {
    constructor(){
      queueMicrotask(()=>{
        send=parent.mosaicDisplay(data=>{
          this.onmessage?.({data});
          updateNotice(JSON.parse(data));
        });
        window.focus();
      });
    }
  };
  window.fetch=async (path,init)=>{
    if(!send || !['/painted','/leave'].includes(path))throw Error('Unavailable on iPad');
    send({...JSON.parse(init.body),action:path.slice(1)});
    return new Response('{}',{headers:{'Content-Type':'application/json'}});
  };
})();
