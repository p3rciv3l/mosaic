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
  function updateNotice({mode,visit,phase,name}){
    // The same message stays on screen across departure and empty-room heartbeats.
    if(mode==='live' && !visit && !name && ['position','wait_clear'].includes(phase))return;
    const show=mode==='live' && !!visit && !name && phase==='exhausted';
    notice.hidden=!show;
    window.frameElement.style.mixBlendMode=show?'normal':'';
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
