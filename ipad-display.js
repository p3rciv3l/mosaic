// Adapt the renderer's existing events and acknowledgments in this frame only.
// The wireless receiver supports fictional rehearsals and has no search endpoint.
(() => {
  let send;
  window.EventSource=class {
    constructor(){
      queueMicrotask(()=>{
        send=parent.mosaicDisplay(data=>this.onmessage?.({data}));
        window.focus();
      });
    }
  };
  window.fetch=async (path,init)=>{
    if(!send || !['/painted','/leave'].includes(path))throw Error('Unavailable in rehearsal');
    send({...JSON.parse(init.body),action:path.slice(1)});
    return new Response('{}',{headers:{'Content-Type':'application/json'}});
  };
})();
