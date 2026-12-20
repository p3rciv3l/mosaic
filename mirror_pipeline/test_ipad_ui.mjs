// Exercise the iPad shell with no camera, network, or browser.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';
import {webcrypto} from 'node:crypto';

const script=readFileSync(new URL('../ipad.js',import.meta.url),'utf8');
const bridge=readFileSync(new URL('../ipad-display.js',import.meta.url),'utf8');

function mirrorBridge(){
  let receive,notice;
  const sent=[], frameElement={style:{}};
  const window={frameElement,focus(){}};
  runInContext(bridge,createContext({
    window, parent:{mosaicDisplay(fn){receive=fn;return message=>sent.push(message)}},
    document:{body:{append(el){notice=el}},createElement:tag=>({tag,style:{},setAttribute(){}})},
    queueMicrotask:fn=>fn(),
    setTimeout(){throw Error('The failure notice must not expire on a timer.')}
  }));
  new window.EventSource();
  return {notice,sent,frameElement,
    send(data){receive(JSON.stringify({mode:'live',...data}))}
  };
}

test('only four failed tries show the red title and it lasts until another arrival',()=>{
  const {notice,send,sent,frameElement}=mirrorBridge();
  assert.equal(notice.tag,'h1');
  assert.equal(notice.style.color,'#ff191b');
  assert.equal(notice.textContent,'You are hard to find.');
  for(const phase of ['retrying','browser','blocked','picker_timeout','start_timeout',
      'research','complete','source_found','poor_quality','no_match']){
    send({visit:'a',phase});
    assert.ok(notice.hidden);
  }
  for(let i=0;i<120;i++){
    send({visit:'a',phase:'exhausted'});
    assert.equal(notice.hidden,false);
  }
  assert.equal(frameElement.style.mixBlendMode,'normal');
  send({phase:'wait_clear'});
  for(let i=0;i<120;i++)send({phase:'position'});
  assert.equal(notice.hidden,false);
  send({phase:'steady'});
  assert.ok(notice.hidden);
  assert.equal(frameElement.style.mixBlendMode,'');
  assert.deepEqual(sent,[]);
});

test('a name, new search, disconnect or hidden feed clears the final notice',()=>{
  const {notice,send}=mirrorBridge();
  for(const next of [{visit:'a',phase:'hidden'},{visit:'a',phase:'handoff'},
      {visit:'b',phase:'browser'},{visit:'a',name:'Mara Vale',facts:[]},{},{phase:'reset'},
      {visit:'b',mode:'camera-demo',phase:'exhausted'}]){
    send({visit:'a',phase:'exhausted'});
    assert.equal(notice.hidden,false);
    send(next);
    assert.ok(notice.hidden);
  }
});

function shell(search='?preview=1',hash='',options={}){
  const nodes=new Map(), events={}, classes=new Set();
  function node(key){
    if(!nodes.has(key))nodes.set(key,{
      classList:{toggle(name,on){if(on)classes.add(name);else classes.delete(name)},contains:name=>classes.has(name)},
      getContext:()=>({fillRect(){}}),play:async()=>{},focus(){},removeAttribute(name){delete this[name]},
      append(child){child.parent=this},insertBefore(child){this.append(child)}
    });
    return nodes.get(key);
  }
  const root={dataset:{macMode:options.macMode}}, document={documentElement:root,body:node('body'),querySelector:node,hidden:!!options.hidden,
    addEventListener(type,fn){events[type]=fn}};
  root.requestFullscreen=async()=>{document.fullscreenElement=root;events.fullscreenchange()};
  const sent=[],opened=[],requests=[];
  const mediaDevices={getUserMedia:options.camera|| (async opts=>{
    requests.push(opts);
    return {getVideoTracks:()=>[{getSettings:()=>({})}],getTracks:()=>[]};
  })};
  class RTCPeerConnection {
    iceGatheringState='complete';
    addTransceiver(){}
    createDataChannel(){return {readyState:'open',send:data=>sent.push(JSON.parse(data))}}
    async createOffer(){}
    async setLocalDescription(){this.localDescription={sdp:'local'}}
    async setRemoteDescription(description){this.remoteDescription=description}
    close(){}
  }
  const location={search,hash,pathname:'/mosaic/',hostname:options.macMode?'127.0.0.1':'github.io'};
  const vm=createContext({document,navigator:{mediaDevices,standalone:options.installed},location,RTCPeerConnection,
    history:{replaceState(){location.hash=''}},crypto:webcrypto,btoa,atob,TextDecoder,
    fetch:options.fetch|| (async()=>({ok:true,text:async()=>'<script>'})),
    window:{addEventListener(type,fn){events[type]=fn},RTCPeerConnection,
      open(url){opened.push(url);return {close(){this.closed=true}}}},
    addEventListener(){},matchMedia:()=>({matches:false}),
    URLSearchParams,TextEncoder,setTimeout:options.timeout||setTimeout,clearTimeout,clearInterval,
    setInterval(fn){events.heartbeat=fn}});
  const run=code=>runInContext(code,vm);
  run(script);
  return {run,node,mediaDevices,document,events,classes,sent,opened,requests,location};
}

const qr='#'+'A'.repeat(24);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
test('Mac preview needs no QR, waits for Start live and reconnects without a popup',async()=>{
  const posts=[];
  const {run,node,requests,opened}=shell('','',{macMode:'live',fetch:async(path,opts)=>{
    if(path==='/status')return {ok:true,json:async()=>({code:'A'.repeat(24)})};
    if(path==='/pair'){posts.push(opts);return {ok:false,status:503}}
    return {ok:true,text:async()=>'<script>'};
  }});
  assert.equal(node('#key').hidden,true);
  assert.equal(requests.length,0);
  assert.equal(node('#next span').textContent,'Start camera');
  await run('preview(current={})');
  assert.equal(node('#next span').textContent,'Start live');
  assert.equal(requests.length,1);
  assert.equal(posts.length,0);
  await run('connect(current)');
  assert.equal(posts.length,1);
  assert.equal(posts[0].method,'POST');
  assert.equal(opened.length,0);
  assert.equal(node('#key').hidden,true);
  assert.match(node('#error').textContent,/Chrome/);
  assert.equal(node('#next span').textContent,'Start camera');
});
test('a pending camera request offers a tap to retry without losing the QR',async()=>{
  const timers=[], requests=[];
  const {run,node,opened}=shell('?v=11&mode=live&preview=1',qr,{
    camera:opts=>new Promise(resolve=>requests.push({opts,resolve})),
    timeout(fn,ms){timers.push({fn,ms})}
  });
  assert.equal(node('h1').textContent,'Get ready');
  assert.equal(node('#next span').textContent,'Opening camera…');
  assert.equal(requests.length,1);
  for(const {fn,ms} of timers.slice())if(ms<=8000)fn();
  assert.equal(node('#next span').textContent,'Retry camera');
  assert.equal(node('#next').disabled,false);
  node('form').onsubmit({preventDefault(){}});
  assert.equal(requests.length,2);
  assert.equal(requests[1].opts.video.facingMode.ideal,'user');
  assert.equal(requests[1].opts.video.width,undefined);
  assert.equal(opened.length,0);
  let stopped=false;
  requests[0].resolve({getTracks:()=>[{stop(){stopped=true}}]});
  await tick();
  assert.ok(stopped);
  assert.equal(run('current.requested'),'live');
  requests[1].resolve({getVideoTracks:()=>[{getSettings:()=>({facingMode:'user'})}],getTracks:()=>[]});
  for(let i=0;node('#next').disabled&&i<100;i++)await new Promise(resolve=>setTimeout(resolve,2));
  assert.equal(node('#next span').textContent,'Start live');
  assert.equal(opened.length,0);
});
test('QR waits until Safari is visible and only requests the camera once',async()=>{
  const {requests,document,events,node}=shell('?mode=live',qr,{hidden:true});
  assert.equal(requests.length,0);
  document.hidden=false;
  events.visibilitychange();
  events.visibilitychange();
  assert.equal(requests.length,1);
  node('#cancel').onclick();
  events.visibilitychange();
  assert.equal(requests.length,1);
});
test('a rear camera is stopped before preview or pairing',async()=>{
  let stopped=false;
  const track={getSettings:()=>({facingMode:'environment'}),stop(){stopped=true}};
  const {node,opened}=shell('?mode=live',qr,{
    camera:async()=>({getVideoTracks:()=>[track],getTracks:()=>[track]})
  });
  await tick();
  assert.equal(stopped,true);
  assert.equal(node('video').srcObject,null);
  assert.match(node('#error').textContent,/front camera/);
  assert.equal(opened.length,0);
});
test('a stalled preview after camera permission releases the camera and offers restart',async()=>{
  const timers=[];
  let stopped=false;
  const track={getSettings:()=>({}),stop(){stopped=true}};
  const {node}=shell('?mode=live',qr,{
    camera:async()=>({getVideoTracks:()=>[track],getTracks:()=>[track]}),
    timeout(fn,ms){timers.push({fn,ms})}
  });
  node('video').play=()=>new Promise(()=>{});
  await tick();
  assert.equal(node('#next span').textContent,'Starting preview…');
  for(const {fn} of timers)fn();
  assert.ok(stopped);
  assert.equal(node('#next').disabled,false);
  assert.equal(node('#next span').textContent,'Start camera');
  assert.match(node('#error').textContent,/preview/i);
});
async function scan(mode){
  const ui=shell('?v=11&mode='+mode,qr);
  const {run,node,requests,opened,location}=ui;
  assert.equal(requests.length,1);
  assert.equal(requests[0].audio,false);
  assert.equal(requests[0].video.facingMode.ideal,'user');
  assert.equal(location.hash,'');
  for(let i=0;node('#next').disabled&&i<100;i++)await new Promise(resolve=>setTimeout(resolve,2));
  assert.equal(node('#next').disabled,false);
  assert.equal(opened.length,0);
  assert.equal(node('#key').hidden,true);
  assert.equal(run('current.active'),undefined);
  return ui;
}

test('a bare link, missing mode or malformed code never requests a camera',()=>{
  for(const [query,hash] of [['?mode=live',''],['',qr],['?mode=live','#BAD'],['?mode=unknown',qr]]){
    const ui=shell(query,hash);
    assert.equal(ui.requests.length,0);
    assert.equal(ui.opened.length,0);
  }
});

for(const [mode,title,ready] of [['live','Start live','live-verbal-v2'],['camera-demo','Start rehearsal','rehearsal']]){
  test('one QR tap connects and starts '+mode+' only when the display loads',async()=>{
    const {run,node,sent,opened,document,events}=await scan(mode);
    assert.equal(node('#next span').textContent,title);
    if(mode==='live')assert.match(node('#info').textContent,/consent.*four photos.*PimEyes.*24 hours/);
    node('form').onsubmit({preventDefault(){}});
    node('form').onsubmit({preventDefault(){}});
    assert.equal(opened.length,1);
    assert.match(opened[0],/\/pair\?notice=24h#/);
    const s=run('current');
    const iv=webcrypto.getRandomValues(new Uint8Array(12));
    const cipher=await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:Buffer.from('answer')},
      s.key,Buffer.from('simulated answer'));
    const answer=Buffer.concat([iv,new Uint8Array(cipher)]).toString('base64url');
    await events.message({source:s.popup,origin:s.origin,data:{answer}});
    assert.equal(s.popup.closed,true);
    assert.equal(s.pc.remoteDescription.sdp,'simulated answer');
    assert.ok(!s.active);
    const msg={data:JSON.stringify({phase:'paired',mode,preview:false})};
    run('current.channel').onmessage(msg);
    await tick();
    assert.ok(document.fullscreenElement);
    assert.equal(run('current.active'),true);
    assert.equal(sent.length,0);
    run('window.mosaicDisplay(()=>{})');
    run('current.channel').onmessage(msg);
    assert.deepEqual(sent,[{action:'ready',mode:ready,still:true}]);
  });
}

test('a rehearsal QR never arms a live Mac automatically',async()=>{
  const {run,node,sent}=await scan('camera-demo');
  node('form').onsubmit({preventDefault(){}});
  run('current.channel').onmessage({data:JSON.stringify({phase:'paired',mode:'live'})});
  await tick();
  assert.equal(node('#next span').textContent,'Start live · full screen');
  assert.equal(node('#error').hidden,false);
  assert.ok(!run('current.active'));
  assert.deepEqual(sent,[]);
});

test('Home Screen pairing handles a detached Safari reply and never requests fullscreen',async()=>{
  const {run,node,document,events,opened}=shell('', '', {installed:true});
  document.documentElement.requestFullscreen=()=>assert.fail('Unexpected Safari fullscreen');
  node('input').value='A'.repeat(24);
  await run('preview(current={})');
  node('form').onsubmit({preventDefault(){}});
  assert.equal(opened.length,1);
  assert.equal(node('#reply').hidden,false);
  const s=run('current');
  s.popup=null;
  const iv=webcrypto.getRandomValues(new Uint8Array(12));
  const cipher=await webcrypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:Buffer.from('answer')},
    s.key,Buffer.from('local reply'));
  node('#answer').value=Buffer.concat([iv,new Uint8Array(cipher)]).toString('base64url');
  await node('#answer').oninput();
  assert.equal(s.pc.remoteDescription.sdp,'local reply');
  assert.ok(node('#reply').hidden);
  assert.equal(node('#answer').value,'');
  s.channel.onmessage({data:JSON.stringify({mode:'live',phase:'paired',preview:false})});
  assert.equal(node('#next span').textContent,'Start live');
  assert.match(node('#info').textContent,/24 hours/);
  node('form').onsubmit({preventDefault(){}});
  await tick();
  events.fullscreenchange();
  assert.ok(s.active);
  assert.ok(node('#window-controls').hidden);
  assert.ok(node('#toggle').hidden);
});

test('the Mac pairing page gives a detached Home Screen app only the encrypted reply',async()=>{
  const html=readFileSync(new URL('./static/pair.html',import.meta.url),'utf8');
  const field={hidden:true},status={};
  const vm=createContext({document:{querySelector:key=>key==='p'?status:field},window:{opener:null},
    location:{hash:'#sealed-offer'},history:{replaceState(){}},
    fetch:async(url,opts)=>{
      assert.equal(url,'/pair');
      assert.equal(opts.body,'sealed-offer');
      return {ok:true,text:async()=>'sealed-answer'};
    }});
  await runInContext(html.split('<script>')[1].split('</script>')[0],vm);
  assert.equal(field.hidden,false);
  assert.equal(field.value,'sealed-answer');
  assert.match(status.textContent,/paste/i);
});

test('older live pages see the corrected storage notice before the pairing offer leaves Safari',async()=>{
  const html=readFileSync(new URL('./static/pair.html',import.meta.url),'utf8');
  const field={hidden:true},button={hidden:false},status={};
  let requests=0;
  const vm=createContext({document:{querySelector:key=>({p:status,button,textarea:field})[key]},window:{opener:null},
    location:{hash:'#sealed-offer'},history:{replaceState(){}},
    fetch:async()=>{requests++;return {ok:true,text:async()=>'sealed-answer'}}});
  const paired=runInContext(html.split('<script>')[1].split('</script>')[0],vm);
  assert.match(status.textContent,/2-minute.*24 hours/);
  assert.equal(requests,0);
  button.onclick();
  await paired;
  assert.equal(requests,1);
  assert.equal(button.hidden,true);
  assert.equal(field.value,'sealed-answer');
});

test('pairing waits for Safari to return and fullscreen can be resumed without a second session',async()=>{
  const {run,node,sent,document,events,opened}=await scan('live');
  const root=document.documentElement;
  const accept=root.requestFullscreen;
  root.requestFullscreen=async()=>{throw Error('user gesture required')};
  node('form').onsubmit({preventDefault(){}});
  document.hidden=true;
  run('current.channel').onmessage({data:JSON.stringify({phase:'paired',mode:'live'})});
  await tick();
  assert.ok(!run('current.active'));
  document.hidden=false;
  events.visibilitychange();
  await tick();
  assert.equal(run('current.active'),true);
  assert.equal(node('#window-controls').hidden,false);
  run('window.mosaicDisplay(()=>{})');
  root.requestFullscreen=accept;
  await node('#resume').onclick();
  assert.equal(node('#window-controls').hidden,true);
  assert.equal(sent.length,1);
  assert.equal(opened.length,1);
});

test('preview counts down before each of the three retries',()=>{
  const {run,node}=shell();
  run('current={active:true, live:true, preview:true}');
  run('showProgress(current,{status:"starting",remaining:10})');
  assert.match(node('#stage').textContent,/Tracking starts in 10 s/);
  function show(status,attempt=1,empty=0,visits=1){
    const data={status,attempt,limit:4,visits,empty,clearAfter:10,retryReason:'no_match'};
    run('showProgress(current,'+JSON.stringify(data)+')');
    return node('#visit').textContent+' / '+node('#stage').textContent;
  }
  for(let i=1;i<=3;i++){
    for(const remaining of [3,2,1]){
      const data={status:'retrying',attempt:i,limit:4,remaining,retryReason:'no_match'};
      run('showProgress(current,'+JSON.stringify(data)+')');
      assert.equal(node('#visit').textContent,'Try '+(i+1)+' of 4');
      assert.equal(node('#stage').textContent,'No match · Next photo in '+remaining+' s');
    }
    assert.match(show('recapturing',i),new RegExp('Try '+(i+1)+' of 4 / No match · Hold steady'));
  }
  assert.match(show('exhausted',4),/Waiting for the next person/);
  run('showProgress(current,{status:"exhausted",attempt:4,limit:4,visits:1,tracking:"body",clearAfter:10})');
  assert.match(node('#visit').textContent,/Body in view/);
  assert.match(show('revealed',2,9.9),/Clearing in 0.1 s/);
  assert.match(show('revealed',2),/Back in view/);
  show('revealed',2,9.9);
  assert.match(show('position'),/Ready for the next person/);
  assert.match(show('searching',1,0,2),/Try 1 of 4/);
});

test('installation mode ignores preview updates even when a search fails',()=>{
  const {run,node}=shell('');
  node('#progress').hidden=true;
  run('showProgress({active:true,live:true,preview:false},{status:"starting",remaining:10})');
  run('showProgress({active:true,live:true},{status:"no_match",attempt:2,limit:4})');
  assert.equal(node('#progress').hidden,true);
  assert.equal(node('#stage').textContent,undefined);
});

test('iPad keeps pinging through a brief outage and times out at 30 seconds',async()=>{
  const {run,events,sent,node}=await scan('live');
  const s=run('current');
  run('let now=1000; Date.now=()=>now');
  s.channel.onopen();
  run('now+=29999');
  events.heartbeat();
  assert.equal(sent.at(-1).action,'ping');
  assert.equal(run('current'),s);
  s.channel.onmessage({data:JSON.stringify({phase:'paired',mode:'live'})});
  run('now+=29999');
  events.heartbeat();
  assert.equal(run('current'),s);
  run('now++');
  events.heartbeat();
  assert.equal(run('current'),null);
  assert.match(node('#error').textContent,/30 seconds/);
  assert.deepEqual(sent.at(-1),{action:'stop',reason:'timeout'});
});

for(const [search,preview] of [['?preview=1',false],['',true]]){
  test('Mac preview mode wins over a reused Safari tab with '+(search||'no query'),async()=>{
    const {run,node,classes}=shell(search);
    node('input').value='A'.repeat(24);
    node('#progress').hidden=true;
    await run('preview(current={})');
    const channel=run('current.channel');
    channel.onmessage({data:JSON.stringify({phase:'paired',mode:'live',preview})});
    await run('enterMirror(current)');
    channel.onmessage({data:JSON.stringify({diagnostics:{status:'complete',attempt:1,limit:4,visits:1}})});
    assert.equal(classes.has('preview'),preview);
    assert.equal(node('#toggle').hidden,!preview);
    assert.equal(node('#progress').hidden,!preview);
    if(preview)assert.match(node('#stage').textContent,/No supported name/);
  });
}

test('fullscreen exit keeps the live display and resume preserves the preview choice',async()=>{
  const {run,node,document,events,classes}=shell();
  await run('enterMirror(current={preview:true,channel:{readyState:"open",send(){}},html:"initial"})');
  assert.ok(classes.has('preview'));
  node('#toggle').onclick();
  document.fullscreenElement=null;
  events.webkitfullscreenchange();
  assert.equal(node('#window-controls').hidden,false);
  assert.equal(node('#setup').hidden,true);
  assert.equal(node('iframe').hidden,false);
  assert.equal(node('video').parent,node('#lens'));
  run('current.html="replacement"');
  await node('#resume').onclick();
  assert.equal(node('iframe').srcdoc,'initial');
  assert.equal(node('#window-controls').hidden,true);
  assert.ok(!classes.has('preview'));
});

test('a canceled camera request cannot close a new attempt',async()=>{
  const {run,node,mediaDevices}=shell();
  let rejectFirst;
  mediaDevices.getUserMedia=()=>new Promise((_,reject)=>{rejectFirst=reject});
  node('input').value='A'.repeat(24);
  const start=()=>node('form').onsubmit({preventDefault(){}});
  start();
  node('#cancel').onclick();
  mediaDevices.getUserMedia=()=>new Promise(()=>{});
  start();
  const second=run('current');
  rejectFirst(new Error('Previous camera request failed'));
  await new Promise(resolve=>setImmediate(resolve));
  assert.ok(second);
  assert.equal(run('current'),second);
  assert.equal(node('#error').hidden,true);
  node('#cancel').onclick();
});

test('disconnect always stops camera and peer even if the stop message fails',()=>{
  const {run,node}=shell();
  const s=run(`current={channel:{readyState:'open',send(){throw Error('closing')}}}`);
  let stopped=false,closed=false;
  s.stream={getTracks:()=>[{stop(){stopped=true}}]};
  s.pc={close(){closed=true}};
  node('#disconnect').onclick();
  assert.ok(stopped&&closed);
  assert.equal(run('current'),null);
  assert.equal(node('#window-controls').hidden,true);
  assert.equal(node('#setup').hidden,false);
});

test('Mac review expires each image, clears on hide and ignores a late refresh',async()=>{
  const html=readFileSync(new URL('./static/wireless.html',import.meta.url),'utf8');
  const reviewScript=html.split('<script>').at(-1).split('</script>')[0];
  const nodes=new Map(),events={},revoked=[],timers=new Map();
  const el=id=>{
    if(!nodes.has(id))nodes.set(id,{children:[],get childElementCount(){return this.children.length},
      append(item){this.children.push(item)}});
    return nodes.get(id);
  };
  const document={hidden:false,addEventListener(name,fn){events[name]=fn},
    createElement(){return {append(image){this.image=image},querySelector(){return this.image},
      removeAttribute(key){delete this[key]},remove(){const photos=el('photos');photos.children=photos.children.filter(x=>x!==this)}}}};
  const rows=[1,2].map(attempt=>({visit:1,attempt,at:attempt*1000,expires:120000+attempt*1000,jpeg:btoa('sample')}));
  let pending,requests=0,urls=0;
  const context=createContext({document,el,atob,Blob,addEventListener(name,fn){events[name]=fn},
    setTimeout(fn,ms){timers.set(ms,fn);return ms},clearTimeout(ms){timers.delete(ms)},
    URL:{createObjectURL(){return 'blob:'+ ++urls},revokeObjectURL(url){revoked.push(url)}},
    fetch(path,opts){
      requests++;
      assert.equal(path,'/uploads');
      assert.equal(opts.method,'POST');
      assert.equal(opts.cache,'no-store');
      return new Promise(done=>{pending=()=>done({ok:true,json:async()=>rows})});
    }});
  runInContext('Date.now=()=>120500;'+reviewScript,context);
  assert.equal(requests,0);
  const review=el('uploads'),photos=el('photos');
  review.open=true;
  const opening=review.ontoggle();
  pending();await opening;
  assert.equal(photos.childElementCount,2);
  timers.get(500)();
  assert.equal(photos.childElementCount,1);
  assert.deepEqual(revoked,['blob:1']);
  document.hidden=true;
  events.visibilitychange();
  assert.equal(review.open,false);
  assert.equal(photos.childElementCount,0);
  assert.deepEqual(revoked,['blob:1','blob:2']);
  document.hidden=false;
  review.open=true;
  const late=review.ontoggle();
  events.pagehide();
  pending();await late;
  assert.equal(photos.childElementCount,0);
});
