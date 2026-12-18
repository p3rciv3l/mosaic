'use strict';
const $=selector=>document.querySelector(selector);
const setup=$('#setup'), mirror=$('iframe'), video=$('video'), input=$('input');
const next=$('#next'), label=$('#next span'), cancel=$('#cancel'), error=$('#error');
const initial=$('#info').textContent;
const full=()=>document.fullscreenElement||document.webkitFullscreenElement||navigator.standalone||
  matchMedia('(display-mode: standalone)').matches;
const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
const encoder=new TextEncoder();
let current=null;

// The viewfinder becomes the camera preview after an explicit tap.
function portrait(){
  const ctx=$('canvas').getContext('2d');
  ctx.fillStyle='#ff4136';
  for(let row=-34;row<35;row++)for(let col=-26;col<27;col++){
    const x=col/22,y=row/30,a=Math.abs(x);
    const r=(a/(1-.35*Math.max(0,y-.16)))**2+y*y;
    if(r>1)continue;
    const shadow=(x0,y0,w,h)=>Math.exp(-(((a-x0)/w)**2+((y-y0)/h)**2));
    const light=.24+.60*(1-r)+.28*shadow(.48,.09,.27,.2)+.48*shadow(.06,.13,.11,.21)
        -.67*shadow(.4,-.135,.25,.092)-.45*shadow(.4,-.265,.35,.058)
        -.52*shadow(.14,.25,.10,.06)-.63*shadow(.09,.50-.26*a*a,.28,.038)
        -.28*x+.1*Math.cos(11*col+8*row);
    const size=Math.min(8.9,Math.max(.45,light*9));
    ctx.fillRect(305+col*10-size/2,380+row*10-size/2,size,size);
  }
}
portrait();
function clean(code){return code.toUpperCase().replace(/[\s-]/g,'')}
function fill(code){input.value=code.match(/.{1,4}/g)?.join(' ')||''}
if(location.hash){
  const code=clean(location.hash.slice(1));
  history.replaceState(null,'',location.pathname);
  if(/^[A-Z2-7]{24}$/.test(code))fill(code);
}
function address(code){
  if(!/^[A-Z2-7]{24}$/.test(code))throw Error('Enter all 24 characters of the code on your Mac.');
  const bits=[...code.slice(0,7)].map(c=>alphabet.indexOf(c).toString(2).padStart(5,'0')).join('');
  return [0,8,16,24].map(i=>parseInt(bits.slice(i,i+8),2)).join('.');
}
function encode(bytes){return btoa(String.fromCharCode(...bytes)).replaceAll('+','-').replaceAll('/','_')}
function decode(s){return Uint8Array.from(atob(s.replaceAll('-','+').replaceAll('_','/')),c=>c.charCodeAt(0))}
async function makeKey(code){
  const digest=await crypto.subtle.digest('SHA-256',encoder.encode('mosaic-v1/'+code));
  return crypto.subtle.importKey('raw',digest,'AES-GCM',false,['encrypt','decrypt']);
}
async function encrypt(key,sdp){
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const bytes=await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:encoder.encode('offer')},key,encoder.encode(sdp));
  return encode([...iv,...new Uint8Array(bytes)]);
}
async function decrypt(key,answer){
  const bytes=decode(answer);
  const text=await crypto.subtle.decrypt({name:'AES-GCM',iv:bytes.slice(0,12),additionalData:encoder.encode('answer')},key,bytes.slice(12));
  return new TextDecoder().decode(text);
}
function fail(text){
  const s=current;
  current=null;
  if(s){
    clearTimeout(s.timer); clearInterval(s.pings);
    if(s.channel?.readyState==='open')s.channel.send('{"action":"stop"}');
    s.stream?.getTracks().forEach(t=>t.stop());
    s.pc?.close();
    s.wake?.release().catch(()=>{});
    if(s.popup && !s.popup.closed)s.popup.close();
  }
  mirror.hidden=true;
  mirror.removeAttribute('srcdoc');
  video.srcObject=null; video.hidden=true; $('canvas').hidden=false;
  $('#key').hidden=false; cancel.hidden=true; setup.hidden=false;
  $('h1').textContent='Pair your iPad';
  $('#info').textContent=initial;
  $('header span').textContent='Wireless mirror';
  error.textContent=text; error.hidden=!text;
  next.disabled=false; label.textContent='Start camera';
}
function waitForIce(pc){
  if(pc.iceGatheringState==='complete')return;
  return new Promise(resolve=>{
    const timer=setTimeout(resolve,3000);
    pc.onicegatheringstatechange=()=>{
      if(pc.iceGatheringState==='complete'){clearTimeout(timer);resolve()}
    };
  });
}
async function preview(){
  const code=clean(input.value), host=address(code);
  if(!navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection)
    throw Error('Open this page in Safari over HTTPS to use the camera.');
  const s=current={origin:'http://'+host+':8879'};
  next.disabled=true; cancel.hidden=false; error.hidden=true;
  label.textContent='Opening camera…';
  const stream=await navigator.mediaDevices.getUserMedia({
    audio:false,video:{facingMode:{ideal:'user'},width:{ideal:1280},height:{ideal:720},frameRate:{ideal:30,max:30}}
  });
  if(s!==current){stream.getTracks().forEach(t=>t.stop());return}
  s.stream=stream; video.srcObject=stream; video.hidden=false;
  $('canvas').hidden=true; $('#key').hidden=true;
  $('h1').textContent='Check framing';
  $('#info').textContent='Center your face. Connect sends camera video to your Mac over Wi-Fi. A pairing tab will briefly open and close.';
  await video.play();
  if(s!==current)return;
  const pc=s.pc=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
  const track=stream.getVideoTracks()[0];
  track.onended=()=>{if(current===s)fail('Camera stopped. Scan the latest code to reconnect.')};
  pc.addTransceiver(track,{direction:'sendonly',streams:[stream]});
  const ch=s.channel=pc.createDataChannel('mosaic');
  pc.onconnectionstatechange=()=>{
    if(current===s && ['failed','closed'].includes(pc.connectionState))fail('Connection lost. Scan the new code on the Mac.');
  };
  ch.onclose=()=>{if(current===s)fail('The Mac disconnected. Scan its new code to reconnect.')};
  ch.onopen=()=>{
    if(current!==s)return;
    ch.send('{"action":"ping"}');
    s.last=Date.now();
    s.pings=setInterval(()=>{
      if(current!==s)return;
      if(Date.now()-s.last>4200)return fail('Video or display stalled. Scan the new code on the Mac.');
      if(ch.readyState==='open')ch.send('{"action":"ping"}');
    },900);
  };
  ch.onmessage=e=>{
    if(current!==s)return;
    s.last=Date.now(); s.latest=e.data;
    if(!s.paired){
      clearTimeout(s.timer); s.paired=true;
      const live=s.live=JSON.parse(e.data).mode==='live';
      $('header span').textContent=live?'Live visits':'Fictional rehearsal';
      $('h1').textContent='Connected';
      $('#info').textContent=live?
        'Obtain verbal consent before each arrival. Each visit sends one photo to PimEyes automatically and displays the name and public findings here. A return can show earlier findings. Matches can be wrong.':
        'Enter full screen and hold still for a fictional reveal. The screen stays black between visits.';
      label.textContent=live?'Start live · full screen':'Enter full screen'; next.disabled=false;
    }
    s.receive?.(s.latest);
  };
  const html=fetch('mirror_pipeline/static/reveal.html',{cache:'no-store'}).then(r=>{
    if(!r.ok)throw Error('Could not load the mirror. Reload this page.');
    return r.text();
  });
  await pc.setLocalDescription(await pc.createOffer());
  await waitForIce(pc);
  s.key=await makeKey(code);
  s.payload=await encrypt(s.key,pc.localDescription.sdp);
  s.html=(await html).replace('<script>','<script src="ipad-display.js?v=2"></script><script>');
  if(current!==s)return;
  label.textContent='Connect'; next.disabled=false;
}
async function enterMirror(s){
  const root=document.documentElement;
  if(!full()&&!s.windowed){
    try{
      if(root.requestFullscreen)await root.requestFullscreen({navigationUI:'hide'});
      else if(root.webkitRequestFullscreen)root.webkitRequestFullscreen();
      else throw Error();
    }catch{
      s.windowed=true;
      error.hidden=false;
      error.textContent='Safari declined full screen. Use a regular iPad Safari window, or continue with the toolbar.';
      label.textContent='Continue in Safari';
      return;
    }
  }
  if(current!==s||s.channel.readyState!=='open')return;
  error.hidden=true;
  setup.hidden=true; mirror.hidden=false;
  if(!s.active){
    s.active=true;
    mirror.srcdoc=s.html;
    if(navigator.wakeLock)navigator.wakeLock.request('screen').then(lock=>{
      if(current===s)s.wake=lock;else lock.release();
    }).catch(()=>{});
  }
  mirror.focus();
}
for(const event of ['fullscreenchange','webkitfullscreenchange']){
  document.addEventListener(event,()=>{
    if(current?.active&&!full()&&!current.windowed){
      mirror.hidden=true; setup.hidden=false;
      $('h1').textContent='Resume';
      $('#info').textContent='Tap to hide the Safari toolbar again. Cancel disconnects the camera.';
    }
  });
}
// This bridge is only used inside the same-origin renderer frame.
window.mosaicDisplay=receive=>{
  const s=current;
  if(!s?.active)return;
  s.receive=receive;
  s.channel.send(JSON.stringify({action:'ready',mode:s.live?'live-verbal-v1':'rehearsal'}));
  if(s.latest)receive(s.latest);
  return data=>{
    if(s===current && s.channel.readyState==='open')s.channel.send(JSON.stringify(data));
  };
};
function connect(s){
  next.disabled=true; label.textContent='Connecting…';
  s.popup=window.open(s.origin+'/pair#'+s.payload,'mosaic-pair','popup,width=440,height=300');
  if(!s.popup)return fail('Allow pop-ups for this page in Safari, then try again.');
  s.timer=setTimeout(()=>{if(current===s)fail('Cannot reach the Mac. Check local network access and Wi-Fi, then scan its latest code.')},25000);
}
window.addEventListener('message',async e=>{
  const s=current;
  if(!s?.popup || s.popup!==e.source || e.origin!==s.origin || s.answered)return;
  s.answered=true;
  try{
    if(typeof e.data?.answer!=='string')throw Error();
    const sdp=await decrypt(s.key,e.data.answer);
    await s.pc.setRemoteDescription({type:'answer',sdp});
  }catch{if(current===s)fail('Pairing failed. Scan the newest QR code on your Mac.')}
});
$('form').onsubmit=e=>{
  e.preventDefault();
  if(current?.paired){enterMirror(current);return}
  if(current?.payload){connect(current);return}
  if(current)return;
  preview().catch(e=>{
    if(e.name==='NotAllowedError')fail('Allow camera access in Safari and try again.');
    else if(e.name==='NotFoundError')fail('No camera found. Open this link on the iPad.');
    else fail(e.message||'Could not start video. Please try again.');
  });
};
cancel.onclick=()=>fail('');
addEventListener('pagehide',()=>fail(''));
document.addEventListener('visibilitychange',()=>{
  if(current?.active && document.hidden)fail('Camera paused. Scan the latest code on the Mac to resume.');
});
