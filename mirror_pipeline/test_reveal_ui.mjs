// Run the actual inline renderer with a small DOM stub and a deterministic clock.
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {test} from 'node:test';
import assert from 'node:assert/strict';

const html=readFileSync(new URL('./static/reveal.html',import.meta.url),'utf8');
const script=html.split('<script>')[1].split('</script>')[0];

class Element {
  constructor(tag){ this.tag=tag; }
  get offsetHeight(){return this.tag==='p'?40:100}
  get clientHeight(){return 300}
  get offsetTop(){return 50}
  children=[];
  style={};
  textContent='';
  setAttribute(){}
  append(el){ this.children.push(el); el.parent=this; }
  replaceChildren(...children){ this.children=[]; for (const child of children) this.append(child); }
  remove(){ this.parent.children=this.parent.children.filter(child=>child!==this); }
  get childElementCount(){ return this.children.length; }
  get firstElementChild(){ return this.children[0]; }
  get lastElementChild(){ return this.children.at(-1); }
  querySelector(tag){ return this.children.find(child=>child.tag===tag); }
  classList={toggle(){}};
  addEventListener(){}
}

function display(mode) {
  const elements=new Map();
  const node=id=>{
    if(!elements.has(id)) elements.set(id,new Element(id));
    return elements.get(id);
  };
  let clock=0, pending, stream, keydown, click;
  const visibility=[], frames=[], requests=[];
  node('begin').append(new Element('span'));
  const context={
    crypto, innerHeight:900, performance:{now:()=>clock},
    document:{querySelector:node, getElementById:node, hidden:false,
      createElement:tag=>new Element(tag), createElementNS:(_,tag)=>new Element(tag),
      addEventListener(type,fn){ if(type==='visibilitychange') visibility.push(fn); if(type==='click')click=fn; }},
    requestAnimationFrame(fn){ frames.push(fn); },
    async fetch(path,init){
      requests.push({path,...JSON.parse(init.body)});
      return {ok:true,json:async()=>({})};
    },
    EventSource:class { constructor(){ stream=this; } },
    setInterval(){},addEventListener(type,fn){ if(type==='keydown') keydown=fn; },
    setTimeout(fn,delay){ pending={fn,at:clock+delay}; return pending; },
    clearTimeout(timer){ if(timer===pending) pending=undefined; }
  };
  runInNewContext(script,context);
  const send=s=>stream.onmessage({data:JSON.stringify(s)});
  send({mode,phase:'position'});
  return {
    send,node,requests,click,
    key(code,options={}){ keydown({code,key:code,preventDefault(){},...options}); },
    frame(){ for(const fn of frames.splice(0)) fn(clock); },
    hidden(value){ context.document.hidden=value; for(const fn of visibility) fn(); },
    lines:()=>node('main').querySelector('section')?.children.map(el=>el.textContent),
    advance(ms){
      const until=clock+ms;
      while(pending && pending.at<=until){
        const {fn,at}=pending; pending=undefined; clock=at; fn();
      }
      clock=until;
    }
  };
}

test('Playwright stills disclose 24-hour review before confirmation',()=>{
  const {send,node,requests}=display('photo');
  send({mode:'photo',ready:'nonce',chrome:true});
  assert.match(node('caption').textContent,/PimEyes.*24 hours/);
  assert.deepEqual(requests,[]);
});

test('modified Space for desktop shortcuts cannot start or interrupt a test',()=>{
  const {send,key,requests}=display('live');
  send({phase:'selected',visit:'one'});
  key('Space',{ctrlKey:true});
  key('Space',{repeat:true});
  key('Enter');
  assert.equal(requests.length,0);
  key('Space');
  assert.equal(requests[0].path,'/start');
  assert.equal(requests[0].agreed,true);
  send({phase:'browser',visit:'one'});
  key('Space',{ctrlKey:true});
  key('Escape');
  assert.deepEqual(requests.map(r=>r.path),['/start','/leave']);
});

test('desktop mode authorizes one Chrome task only on the participant switch',()=>{
  const {send,key,requests}=display('live');
  send({arm:'test',mode:'live',chrome:true});
  send({phase:'selected',visit:'self'});
  key('Enter');
  key('Space',{ctrlKey:true});
  assert.deepEqual(requests.map(r=>r.path),['/camera']);
  key('Space');
  assert.deepEqual(requests.map(r=>r.path),['/camera','/start']);
  assert.equal(requests[1].chrome,true);
  assert.equal(requests[1].id,'self');
});

test('focusing the hands-free mirror during upload cannot cancel it',()=>{
  const {send,key,requests,click}=display('live');
  send({arm:'test',mode:'live',handsFree:true,chrome:false});
  send({phase:'browser',visit:'self'});
  key('Space');
  key('Enter');
  click();
  send({visit:'self',name:'Mara Vale',facts:[]});
  key('Space');
  key('Enter');
  assert.deepEqual(requests.map(r=>r.path),['/camera']);
  key('Escape');
  assert.deepEqual(requests.map(r=>r.path),['/camera','/leave']);
});

test('only the same visible title after two frames acknowledges a visit',()=>{
  const {send,frame,requests,hidden,advance,lines}=display('live');
  const title={visit:'one',name:'Mara Vale',facts:[]};
  send(title);
  frame();
  assert.deepEqual(requests,[]);
  send({...title,facts:['Line one']});
  frame();
  assert.equal(requests.length,1);
  assert.deepEqual(Object.keys(requests[0]).sort(),['display','id','path']);
  assert.equal(requests[0].path,'/painted');
  assert.equal(requests[0].id,'one');
  assert.match(requests[0].display,/^[0-9a-f]{32}$/);
  hidden(true); hidden(false); frame(); frame();
  assert.equal(requests.length,1);
  send({...title,visit:'two'});
  frame(); send({phase:'hidden',visit:'two'}); frame();
  assert.equal(requests.length,1);
  hidden(true);
  send({...title,visit:'three',facts:['Line one']});
  frame(); frame(); advance(1000);
  assert.deepEqual(lines(),[]);
  assert.equal(requests.length,1);
  hidden(false); frame(); frame();
  assert.equal(requests.at(-1).id,'three');
  assert.deepEqual(lines(),[]);
  frame(); assert.deepEqual(lines(),['Line one']);
});

for(const mode of ['live','camera-demo']) {
  test(mode+' goes from black to name to individual lines and clears on absence',()=>{
    const {send,node,lines,frame}=display(mode);
    for (const phase of ['opening','position','steady','face_camera','multiple','selected','browser',
                         'verification','reading','research','no_match','blocked','camera_error']){
      send({phase,visit:'one'});
      assert.ok(node('entry').hidden && node('preview').hidden,phase);
      assert.equal(node('main').childElementCount,0);
    }
    const result={visit:'one',name:'Mara Vale',facts:['Line one','Line two','Line three']};
    send(result);
    assert.equal(node('main').querySelector('h1').textContent,result.name);
    assert.equal(node('preview').hidden,mode==='live');
    assert.deepEqual(lines(),[]);
    frame(); frame();
    assert.deepEqual(lines(),[]);
    frame();
    assert.deepEqual(lines(),['Line one']);
    frame();
    assert.deepEqual(lines(),['Line one','Line two']);
    send({visit:'one',phase:'hidden'});
    frame();
    assert.equal(node('main').childElementCount,0);
    assert.ok(node('preview').hidden && node('entry').hidden);
    send({visit:'two',name:'Second Visitor',facts:[]});
    frame(); frame(); frame();
    assert.deepEqual(lines(),[]);
  });
}

test('each visible line reports its frame without transmitting the text',()=>{
  const {send,frame,requests}=display('live');
  send({visit:'one',name:'Mara Vale',facts:['Line one','Line two']});
  frame();frame();frame();
  assert.equal(requests.length,1);
  frame();
  assert.equal(requests[1].path,'/painted');
  assert.equal(requests[1].line,0);
  assert.deepEqual(Object.keys(requests[1]).sort(),['display','id','line','path']);
  send({phase:'hidden',visit:'one'});
  frame();
  assert.equal(requests.length,2);
});

test('a return paints the saved block in one frame and appends fresh lines separately',()=>{
  const {send,frame,lines,requests}=display('live');
  send({visit:'new',name:'Mara Vale',facts:['Old one','Old two','New line'],flash:2});
  assert.deepEqual(lines(),['Old one','Old two']);
  frame(); frame(); frame(); frame();
  assert.deepEqual(lines(),['Old one','Old two','New line']);
  assert.deepEqual(requests.filter(r=>r.line!=null).map(r=>r.line),[0,1,2]);
});

test('correction removes stale lines and acknowledges the new revision even on switch back',()=>{
  const {send,frame,lines,requests,node}=display('live');
  const first={visit:'one',name:'Mara Vale',facts:['A harp.']};
  send(first);
  frame();frame();frame();
  send({visit:'one',name:'Alma Reed',revision:1,facts:['A map.']});
  assert.deepEqual(lines(),[]);
  assert.equal(node('main').querySelector('h1').textContent,'Alma Reed');
  frame();frame();frame();frame();
  assert.deepEqual(requests.filter(r=>r.line!=null).map(r=>r.revision),[1]);
  send({...first,revision:3});
  frame();frame();frame();frame();
  assert.deepEqual(requests.filter(r=>r.line==null).map(r=>r.revision),[undefined,1,3]);
  assert.deepEqual(lines(),['A harp.']);
});

test('no search artwork or completion state leaks onto still or uninitialized displays',()=>{
  for(const mode of ['photo','report','burst','']){
    const {send,node}=display(mode);
    for(const phase of ['intake','browser','reading','research','complete','finished','hidden']){
      send({phase,visit:'one'});
      assert.equal(node('entry').hidden,true);
      assert.equal(node('main').childElementCount,0);
    }
  }
});

test('the dim background clears with the title and never carries a previous identity',()=>{
  const {send,node,frame}=display('live');
  const data=Array.from({length:14},(_,i)=>'Old line '+i);
  send({visit:'one',name:'Mara Vale',facts:data,flash:data.length});
  frame(); frame();
  assert.match(node('echo').textContent,/Old line/);
  send({visit:'one',revision:1,name:'Alma Reed',facts:['New line']});
  assert.equal(node('echo').textContent,'');
  send({visit:'one',revision:1,name:'Alma Reed',facts:data});
  for(let i=0;i<18;i++) frame();
  send({phase:'hidden',visit:'one'});
  assert.equal(node('echo').textContent,'');
});

test('the still confirmation keeps the search artwork off and requests Chrome once',()=>{
  const {send,node,requests,key}=display('photo');
  send({mode:'photo',chrome:true,ready:'initial'});
  assert.ok(!node('entry').hidden && !node('begin').hidden && node('target').hidden);
  assert.match(node('caption').textContent,/Chrome/);
  assert.equal(requests.length,0);
  key('Space');
  assert.equal(requests[0].chrome,true);
  assert.equal(requests[0].ready,'initial');
  send({visit:'one',phase:'browser'});
  assert.ok(node('entry').hidden);
  assert.equal(requests.length,1);
});
