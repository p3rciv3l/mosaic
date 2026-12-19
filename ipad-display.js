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
  // Keep publisher text separate from the renderer's name, facts and receipts.
  const source=document.createElement('div');
  const heading=document.createElement('h1'), credit=document.createElement('p');
  source.setAttribute('role','status');
  source.style.cssText='position:absolute;inset:var(--top) var(--left) 0';
  heading.style.cssText='position:static;margin-left:-.058em;margin-bottom:2.7vh';
  source.append(heading,credit);
  source.hidden=true;
  document.body.append(source);
  let stale;
  function clearSource(){
    clearTimeout(stale);
    source.hidden=true;
    credit.textContent='';
  }
  let shownVisit, timer;
  function clearNotice(){
    clearTimeout(timer);
    notice.hidden=true;
    window.frameElement.style.mixBlendMode='';
  }
  function updateNotice({mode,visit,phase,name,sourceTitle}){
    if(mode==='live' && visit && !name && ['source_pending','source_found',
        'source_unavailable','source_unconfirmed'].includes(phase)){
      clearNotice();
      heading.textContent=phase==='source_found'?'Image found.':'Result found.';
      credit.textContent=phase==='source_found' && sourceTitle?'Source · '+sourceTitle:
        phase==='source_unavailable'?'The source page is unavailable.':
        phase==='source_unconfirmed'?'The image could not be verified on the page.':'';
      source.hidden=false;
      // The renderer clears a stale connection after three missed heartbeats.
      clearTimeout(stale);
      stale=setTimeout(clearSource,3000);
      return;
    }
    clearSource();
    // Cleanup and an empty room don't shorten the timer. The next active
    // camera phase clears the message before another search starts.
    if(mode==='live' && !name && !visit && ['wait_clear','position'].includes(phase))return;
    if(mode!=='live' || name || !visit || !['no_match','poor_quality'].includes(phase)){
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
