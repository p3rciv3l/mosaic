// Exercise the iPad shell with no camera, network, or browser.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';

const script=readFileSync(new URL('../ipad.js',import.meta.url),'utf8');

function shell(search='?preview=1'){
  const nodes=new Map(), events={}, classes=new Set();
  function node(key){
    if(!nodes.has(key))nodes.set(key,{
      classList:{toggle(name,on){if(on)classes.add(name);else classes.delete(name)},contains:name=>classes.has(name)},
      getContext:()=>({fillRect(){}}),play:async()=>{},focus(){},removeAttribute(name){delete this[name]},
      append(child){child.parent=this},insertBefore(child){this.append(child)}
    });
    return nodes.get(key);
  }
  const root={}, document={documentElement:root,body:node('body'),querySelector:node,
    addEventListener(type,fn){events[type]=fn}};
  root.requestFullscreen=async()=>{document.fullscreenElement=root;events.fullscreenchange()};
  const mediaDevices={};
  const vm=createContext({document,navigator:{mediaDevices},location:{search},
    window:{addEventListener(){},RTCPeerConnection(){}},addEventListener(){},matchMedia:()=>({matches:false}),
    URLSearchParams,TextEncoder,clearTimeout,clearInterval});
  const run=code=>runInContext(code,vm);
  run(script);
  return {run,node,mediaDevices,document,events,classes};
}

test('test overlay follows three retries, departure, return, clear and next arrival',()=>{
  const {run,node}=shell();
  run('current={active:true, live:true, preview:true}');
  function show(status,attempt=1,empty=0,visits=1){
    const data={status,attempt,limit:4,visits,empty,clearAfter:10,retryReason:'no_match'};
    run('showProgress(current,'+JSON.stringify(data)+')');
    return node('#visit').textContent+' / '+node('#stage').textContent;
  }
  for(let i=1;i<=3;i++)assert.match(show('retrying',i),new RegExp('Retry '+i+' of 3 / No match'));
  assert.match(show('no_match',4),/Leave the frame for 10 s/);
  run('showProgress(current,{status:"no_match",attempt:4,limit:4,visits:1,tracking:"body",clearAfter:10})');
  assert.match(node('#visit').textContent,/Body in view/);
  assert.match(show('revealed',4,9.9),/Clearing in 0.1 s/);
  assert.match(show('revealed',4),/Back in view/);
  show('revealed',4,9.9);
  assert.match(show('position'),/Visit 1 cleared · Next visit 2/);
  assert.match(show('searching',1,0,2),/Visit 2 · Attempt 1 of 4/);
});

test('installation mode ignores preview updates even when a search fails',()=>{
  const {run,node}=shell('');
  node('#progress').hidden=true;
  run('showProgress({active:true,live:true},{status:"no_match",attempt:4,limit:4})');
  assert.equal(node('#progress').hidden,true);
  assert.equal(node('#stage').textContent,undefined);
});

for(const [search,preview] of [['?preview=1',false],['',true]]){
  test('Mac preview mode wins over a reused Safari tab with '+(search||'no query'),async()=>{
    const {run,node,mediaDevices,classes}=shell(search);
    node('input').value='A'.repeat(24);
    node('#progress').hidden=true;
    mediaDevices.getUserMedia=async()=>({getVideoTracks:()=>[{getSettings:()=>({})}]});
    await run(`
      globalThis.RTCPeerConnection=class {
        iceGatheringState='complete';
        addTransceiver(){}
        createDataChannel(){return {readyState:'open',send(){}}}
        async createOffer(){}
        async setLocalDescription(){this.localDescription={sdp:'local'}}
      };
      globalThis.fetch=async()=>({ok:true,text:async()=>'<script>'});
      makeKey=encrypt=async()=>null;
      preview(current={})
    `);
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
