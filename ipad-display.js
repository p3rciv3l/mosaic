// Adapt the renderer's existing events and acknowledgments in this frame only.
// Search approval, if enabled, is only available at the Mac operator window.
(() => {
  let send;
  // Use the mirror's h1 typography without creating a name or a paint receipt.
  const notice=document.createElement('h1');
  notice.textContent='You are hard to find.';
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
    // Cleanup and an empty room don't shorten the timer. The next active
    // camera phase clears the message before another search starts.
    if(mode==='live' && !name && !visit && ['wait_clear','position'].includes(phase))return;
    if(mode!=='live' || name || !visit || !['no_match','poor_quality','complete'].includes(phase)){
      clearNotice();
      return;
    }
    if(visit===shownVisit)return;
    clearNotice();
    shownVisit=visit;
    notice.hidden=false;
    window.frameElement.style.mixBlendMode='normal';
    timer=setTimeout(clearNotice,20000);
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
