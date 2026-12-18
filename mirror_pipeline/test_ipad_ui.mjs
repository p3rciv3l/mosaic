// Exercise the iPad shell with no camera, network, or browser.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createContext, runInContext} from 'node:vm';

const script=readFileSync(new URL('../ipad.js',import.meta.url),'utf8');

function shell(){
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
  const vm=createContext({document,navigator:{mediaDevices},location:{search:'?preview=1'},
    window:{addEventListener(){},RTCPeerConnection(){}},addEventListener(){},matchMedia:()=>({matches:false}),
    URLSearchParams,TextEncoder,clearTimeout,clearInterval});
  const run=code=>runInContext(code,vm);
  run(script);
  return {run,node,mediaDevices,document,events,classes};
}

test('fullscreen exit keeps the live display and resume preserves the preview choice',async()=>{
  const {run,node,document,events,classes}=shell();
  await run('enterMirror(current={channel:{readyState:"open",send(){}},html:"initial"})');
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
