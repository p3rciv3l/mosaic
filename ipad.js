'use strict';
const $=selector=>document.querySelector(selector);
const setup=$('#setup'), mirror=$('iframe'), video=$('video'), input=$('input');
const lens=$('#lens'), toggle=$('#toggle');
const windowControls=$('#window-controls'), resume=$('#resume');
const params=new URLSearchParams(location.search);
const legacyPreview=params.get('preview')==='1';
const progress=$('#progress');
const linkTimeout=30000;
const stages={
  stalled:'Waiting for video or Wi-Fi to recover',
  opening:'Starting camera',position:'Ready for the next person',steady:'Hold steady',
  face_camera:'Face the camera',multiple:'Move a little closer',low_resolution:'Waiting for a clearer view',
  capturing:'Checking the photo',intake:'Preparing the photo',browser:'Opening PimEyes',
  opening_picker:'Opening photo picker',uploaded:'Photo selected · Waiting for search',
  searching:'Searching',report_pending:'Waiting for the report',reading:'Reading the report',
  research:'Checking sources',sending:'Sending results',revealed:'Results on screen',
  source_pending:'Result found · Checking sources',source_found:'Image verified on a public page',
  source_unavailable:'Result found · Source unavailable',source_unconfirmed:'Result found · Image unverified',
  poor_quality:'Photo too blurry',no_match:'No match',start_timeout:'Search didn’t start',
  picker_timeout:'Picker unavailable',blocked:'Search stopped',not_shown:'No result displayed',
  hidden:'Waiting for a clear view',wait_clear:'Waiting for departure',
  complete:'No supported name · Waiting for departure'
};
function showProgress(s,d){
  if(!s.preview||!s.active||!s.live)return;
  const {status,attempt,limit,visits,empty,clearAfter,retryReason}=d;
  const waiting=['opening','position','steady','face_camera','multiple','low_resolution','capturing'].includes(status);
  const retrying=status==='retrying'||status==='recapturing';
  const final=attempt===limit&&['poor_quality','no_match','start_timeout','picker_timeout'].includes(status);
  let label=waiting?'Next visit '+(visits+1):'Visit '+visits+' · Attempt '+attempt+' of '+limit;
  let detail=stages[status]||'Waiting for a clear view';
  if(status==='starting'){
    label='Getting ready';
    detail='Tracking starts in '+d.remaining+' s';
  }
  if(status==='stalled')label='Connection paused';
  if(waiting&&visits)label='Visit '+visits+' cleared · Next visit '+(visits+1);
  if(retrying){
    label='Visit '+visits+' · Retry '+attempt+' of '+(limit-1);
    const retry=d.remaining?'Retry in '+d.remaining+' s':'Hold steady for a new photo';
    detail=(stages[retryReason]||'Try again')+' · '+retry;
  }
  if(final)detail+=' · Leave the frame for '+clearAfter+' s to reset';
  if(d.tracking==='body')label+=' · Body in view';
  else if(d.tracking==='face')label+=' · Face in view';
  if(empty>=.5){
    label='Visit '+visits+' · Out of view';
    detail='Clearing in '+Math.max(0,clearAfter-empty).toFixed(1)+' s';
    s.away=true;
  }else if(s.away){
    if(!waiting)detail='Back in view · '+detail;
    s.away=false;
  }
  $('#visit').textContent=label;
  $('#stage').textContent=detail;
  progress.hidden=false;
}
function showCamera(show){
  document.body.classList.toggle('preview',show);
  toggle.textContent=show?'Hide camera':'Show camera';
}
toggle.onclick=()=>showCamera(!document.body.classList.contains('preview'));
const next=$('#next'), label=$('#next span'), cancel=$('#cancel'), error=$('#error');
const liveNotice='Get verbal consent before entry. Each visit can send up to two photos to PimEyes and display a name and public findings, including on return. The operator can review each upload on the Mac for 2 minutes. Matches can be wrong.';
const startLabels={'live':'Start live','camera-demo':'Start rehearsal','local':'Start diagnostics'};
const installed=()=>navigator.standalone||matchMedia('(display-mode: standalone)').matches;
const full=()=>installed()||document.fullscreenElement||document.webkitFullscreenElement;
if(installed()){
  $('#info').textContent='Enter the pairing code shown on the Mac. Keep Mosaic open while the mirror is running.';
}
const initial=$('#info').textContent;
const reply=$('#reply'), answer=$('#answer');
function clearReply(){
  reply.hidden=true;
  answer.value='';
}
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
let scanned=null;
if(location.hash){
  const code=clean(location.hash.slice(1));
  history.replaceState(null,'',location.pathname+location.search);
  if(/^[A-Z2-7]{24}$/.test(code)){
    fill(code);
    const mode=params.get('mode');
    if(Object.hasOwn(startLabels,mode))scanned={code,mode};
  }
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
// The tracking video may be downscaled by WebRTC. Read one camera-resolution
// frame into memory per request and return it only to the paired receiver.
async function sendStill(s,id){
  if(!s.active||s.capturing||document.hidden||!s.live||!/^[0-9a-f]{16}$/.test(id))return;
  s.capturing=true;
  const canvas=document.createElement('canvas');
  try{
    const w=video.videoWidth,h=video.videoHeight;
    if(!w||!h||video.readyState<2)return;
    const ratio=Math.min(1,1920/Math.max(w,h));
    canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);
    canvas.getContext('2d').drawImage(video,0,0,canvas.width,canvas.height);
    const blob=await new Promise(done=>canvas.toBlob(done,'image/jpeg',.94));
    if(!blob||blob.size>1500000||s!==current||s.channel.readyState!=='open')return;
    const pixels=new Uint8Array(await blob.arrayBuffer());
    for(let start=0;start<pixels.length;start+=16000){
      if(s!==current||s.channel.readyState!=='open')return;
      const part=pixels.subarray(start,start+16000);
      const packet=new Uint8Array(part.length+17);
      packet.set(encoder.encode(id));packet[16]=Number(start+part.length===pixels.length);
      packet.set(part,17);s.channel.send(packet);
    }
  }finally{
    canvas.width=canvas.height=0;
    s.capturing=false;
  }
}
function fail(text,reason){
  const s=current;
  current=null;
  clearReply();
  if(s){
    clearTimeout(s.timer); clearInterval(s.pings);
    try{
      if(s.channel?.readyState==='open')s.channel.send(JSON.stringify({action:'stop',reason}));
    }catch{} // A closing or full channel must not prevent camera cleanup.
    s.stream?.getTracks().forEach(t=>t.stop());
    s.pc?.close();
    s.wake?.release().catch(()=>{});
    if(s.popup && !s.popup.closed)s.popup.close();
  }
  mirror.hidden=true;
  mirror.removeAttribute('srcdoc');
  lens.hidden=toggle.hidden=windowControls.hidden=progress.hidden=true;
  showCamera(false);
  $('#visual').insertBefore(video,$('#visual i'));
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
async function preview(s){
  const code=clean(input.value), host=address(code);
  if(!navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection)
    throw Error('Open this page in Safari over HTTPS to use the camera.');
  s.origin='http://'+host+':8879';
  if(scanned?.code===code){
    s.requested=scanned.mode;
    $('#key').hidden=true;
    $('h1').textContent='Get ready';
    $('#info').textContent='Tap Allow if Safari asks. Your preview stays on this iPad until you tap Start.';
  }
  next.disabled=true; cancel.hidden=false; error.hidden=true;
  label.textContent='Opening camera…';
  // Safari can leave a camera request pending indefinitely. Keep a late
  // permission grant usable until the operator explicitly retries.
  s.timer=setTimeout(()=>{
    if(s!==current||s.stream)return;
    s.retryCamera=true;
    label.textContent='Retry camera'; next.disabled=false;
    $('#info').textContent='Tap Allow if Safari asks. Otherwise close other camera tabs and tap Retry camera.';
  },5000);
  const constraints={facingMode:{ideal:'user'}};
  if(!s.simple)Object.assign(constraints,{width:{ideal:1920},height:{ideal:1080},frameRate:{ideal:30,max:30}});
  const stream=await navigator.mediaDevices.getUserMedia({audio:false,video:constraints});
  if(s!==current){stream.getTracks().forEach(t=>t.stop());return}
  clearTimeout(s.timer);
  s.stream=stream; s.retryCamera=false; next.disabled=true;
  const track=stream.getVideoTracks()[0];
  const {width,height,facingMode}=track?.getSettings()||{};
  if(!track || (facingMode && facingMode!=='user'))throw Error('Safari did not open the front camera. Tap Start camera to try again.');
  track.onended=()=>{if(current===s)fail('Camera stopped. Scan the latest code to reconnect.','camera')};
  label.textContent='Starting preview…';
  s.timer=setTimeout(()=>{
    if(s===current)fail('The preview did not finish starting. Close other camera tabs and tap Start camera.');
  },12000);
  video.srcObject=stream; video.hidden=false;
  $('canvas').hidden=true; $('#key').hidden=true;
  $('h1').textContent=s.requested?'Ready?':'Check framing';
  if(s.requested){
    $('header span').textContent='Local preview';
    $('#info').textContent='Start sends video to your Mac over Wi-Fi. '+(s.requested==='live'
      ?liveNotice:s.requested==='local'?'Camera checks only. No searches.':'Fictional results only. No searches.');
  }else{
    $('#info').textContent='Connect sends camera video to your Mac over Wi-Fi. A pairing tab will briefly open and close.';
  }
  await video.play();
  if(s!==current)return;
  label.textContent='Preparing connection…';
  const pc=s.pc=new RTCPeerConnection({iceServers:[],bundlePolicy:'max-bundle'});
  const scale=Math.max(1,Math.max(width||0,height||0)/1280);
  pc.addTransceiver(track,{direction:'sendonly',streams:[stream],sendEncodings:[{scaleResolutionDownBy:scale}]});
  const ch=s.channel=pc.createDataChannel('mosaic');
  pc.onconnectionstatechange=()=>{
    if(current===s && ['failed','closed'].includes(pc.connectionState))fail('Connection lost. Scan the new code on the Mac.');
  };
  ch.onclose=()=>{if(current===s)fail('The video link closed. Check the Mac for details and scan its new QR code.')};
  ch.onopen=()=>{
    if(current!==s)return;
    ch.send('{"action":"ping"}');
    s.last=Date.now();
    s.pings=setInterval(()=>{
      if(current!==s)return;
      if(Date.now()-s.last>=linkTimeout)return fail('No update from the Mac for 30 seconds. Scan its new QR code.','timeout');
      if(ch.readyState==='open')ch.send('{"action":"ping"}');
    },900);
  };
  ch.onmessage=e=>{
    if(current!==s)return;
    s.last=Date.now();
    const message=JSON.parse(e.data);
    if(message.still){sendStill(s,message.still);return}
    if(message.diagnostics){showProgress(s,message.diagnostics);return}
    lens.classList.toggle('dim',Boolean(message.name));
    s.latest=e.data;
    if(!s.paired){
      clearTimeout(s.timer); s.paired=true;
      const live=s.live=message.mode==='live';
      // An iPad can reuse a Safari tab and type a new pairing code.
      s.preview=typeof message.preview==='boolean'?message.preview:legacyPreview;
      if(s.startRequested && message.phase==='paired' && message.mode===s.requested){
        s.pendingStart=true;
        startWhenVisible(s);
        return;
      }
      $('header span').textContent=live?'Live visits':'Fictional rehearsal';
      $('h1').textContent='Connected';
      $('#info').textContent=live?liveNotice:'Enter full screen to begin. No live searches.';
      if(s.startRequested){
        error.textContent='The Mac is in a different mode. Check the mode before starting.';
        error.hidden=false;
      }
      label.textContent=installed()?(live?'Start live':'Start mirror'):
        (live?'Start live · full screen':'Enter full screen');
      next.disabled=false;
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
  s.html=(await html).replace('<script>','<script src="ipad-display.js?v=6"></script><script>');
  if(current!==s)return;
  clearTimeout(s.timer);
  label.textContent=s.requested?startLabels[s.requested]:'Connect'; next.disabled=false;
}
function startWhenVisible(s){
  if(!s.pendingStart||document.hidden||s!==current)return;
  s.pendingStart=false;
  enterMirror(s,true);
}
function updateWindowControls(){
  windowControls.hidden=!current?.active||!!full();
}
async function enterMirror(s,automatic=false){
  const root=document.documentElement;
  if(!full()&&!s.windowed){
    try{
      if(root.requestFullscreen)await root.requestFullscreen({navigationUI:'hide'});
      else if(root.webkitRequestFullscreen)await root.webkitRequestFullscreen();
      else throw Error();
    }catch{
      if(current!==s||s.active)return;
      if(!automatic){
        s.windowed=true;
        error.hidden=false;
        error.textContent='Safari declined full screen. Use a regular iPad Safari window, or continue with the toolbar.';
        label.textContent='Continue in Safari';
        return;
      }
      // Safari may require another tap after the pairing tab closes.
      // Keep the full screen control available in the running mirror.
    }
  }
  if(current!==s||s.channel.readyState!=='open')return;
  if(automatic&&document.hidden){s.pendingStart=true;return}
  if(s.active){updateWindowControls();return}
  error.hidden=true;
  lens.append(video); lens.hidden=false;
  video.play().catch(()=>{});
  toggle.hidden=!s.preview;
  showCamera(s.preview);
  setup.hidden=true; mirror.hidden=false;
  s.active=true;
  resume.hidden=!(root.requestFullscreen||root.webkitRequestFullscreen);
  updateWindowControls();
  mirror.srcdoc=s.html;
  if(navigator.wakeLock)navigator.wakeLock.request('screen').then(lock=>{
    if(current===s)s.wake=lock;else lock.release();
  }).catch(()=>{});
  mirror.focus();
}
// Keep the live mirror visible if Safari returns to windowed mode.
for(const event of ['fullscreenchange','webkitfullscreenchange']){
  document.addEventListener(event,updateWindowControls);
}
resume.onclick=()=>{
  if(!current?.active)return;
  current.windowed=false;
  return enterMirror(current);
};
// This bridge is only used inside the same-origin renderer frame.
window.mosaicDisplay=receive=>{
  const s=current;
  if(!s?.active)return;
  s.receive=receive;
  s.channel.send(JSON.stringify({action:'ready',mode:s.live?'live-verbal-v2':'rehearsal',still:true}));
  if(s.latest)receive(s.latest);
  return data=>{
    if(s===current && s.channel.readyState==='open')s.channel.send(JSON.stringify(data));
  };
};
function connect(s){
  next.disabled=true; label.textContent='Connecting…';
  s.startRequested=!!s.requested;
  s.popup=window.open(s.origin+'/pair#'+s.payload,'mosaic-pair','popup,width=440,height=300');
  // iPadOS may open the LAN pairing page in a separate Safari window
  // without an opener. That page can still return the encrypted reply by hand.
  if(installed())reply.hidden=false;
  else if(!s.popup)return fail('Allow pop-ups for this page in Safari, then try again.');
  s.timer=setTimeout(()=>{if(current===s)fail('Cannot reach the Mac. Check local network access and Wi-Fi, then scan its latest code.')},linkTimeout);
}
async function acceptAnswer(s,encrypted){
  if(!s||s!==current||s.answered)return;
  s.answered=true;
  try{
    if(typeof encrypted!=='string')throw Error();
    if(s.popup&&!s.popup.closed)s.popup.close();
    const sdp=await decrypt(s.key,encrypted);
    if(current!==s)return;
    clearReply();
    await s.pc.setRemoteDescription({type:'answer',sdp});
  }catch{if(current===s)fail('Pairing failed. Scan the newest QR code on your Mac.')}
}
answer.oninput=()=>{
  if(!reply.hidden && current?.key && answer.value.trim())return acceptAnswer(current,answer.value.trim());
};
window.addEventListener('message',e=>{
  const s=current;
  if(s?.popup && s.popup===e.source && e.origin===s.origin)return acceptAnswer(s,e.data?.answer);
});
let pendingScan=!!scanned;
function prepareCamera(simple=false){
  pendingScan=false;
  const s=current={simple};
  preview(s).catch(e=>{
    if(current!==s)return;
    if(e.name==='NotAllowedError')fail('Allow camera access in Safari and try again.');
    else if(e.name==='NotFoundError'||e.name==='OverconstrainedError')fail('No front camera found. Open this link on the iPad.');
    else fail(e.message||'Could not start video. Please try again.');
  });
}
$('form').onsubmit=e=>{
  e.preventDefault();
  if(next.disabled)return;
  if(current?.retryCamera){fail('');prepareCamera(true);return}
  if(current?.paired){enterMirror(current);return}
  if(current?.payload){connect(current);return}
  if(!current)prepareCamera();
};
cancel.onclick=$('#disconnect').onclick=()=>fail('');
addEventListener('pagehide',()=>fail('','page'));
document.addEventListener('visibilitychange',()=>{
  if(pendingScan&&!document.hidden)prepareCamera();
  if(current?.active && document.hidden)fail('Camera paused. Scan the latest code on the Mac to resume.','hidden');
  if(current?.pendingStart)startWhenVisible(current);
});
// Only an explicit scan with a complete code and known mode opens a preview.
// No offer leaves this page until the operator presses the labeled button.
if(pendingScan&&!document.hidden)prepareCamera();
