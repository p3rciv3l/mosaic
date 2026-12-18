/* Camera frames go only to localhost for rectangle detection, then are discarded. */
(() => {
  const style = document.createElement('style');
  style.textContent = `
    #mirror-video {position:fixed;inset:0;width:100%;height:100%;object-fit:contain;
      transform:scaleX(-1);display:none;background:black}
    body.tracking #out {inset:auto; padding:0; width:42vw; max-height:65vh;
      transform:translate(-50%,-35%);transition:left .15s,top .15s;z-index:2;
      text-shadow:0 1px 8px #000;pointer-events:none}
    body.tracking #out .name {font-size:clamp(24px,4vw,64px);margin:0 0 12px}
    body.tracking #out .fact {font-family:monospace;font-size:clamp(12px,1.5vw,24px)}
    body.tracking #fade {display:none}
    #operator {position:fixed;right:16px;top:16px;z-index:10;background:#151515;
      padding:16px;width:min(380px,85vw);font:14px system-ui;border:1px solid #555}
    #operator input[type=text], #operator textarea {box-sizing:border-box;width:100%;
      background:#222;color:white;border:1px solid #777;padding:8px;margin:6px 0}
    #operator button {padding:8px;margin:4px 0;cursor:pointer}
    #operator label {display:block;margin:8px 0}
    #operator-hint {position:fixed;bottom:8px;right:12px;z-index:12;color:#aaa;font:12px monospace}
  `;
  document.head.append(style);
  const video = document.createElement('video');
  video.id = 'mirror-video'; video.autoplay = true; video.muted = true; video.playsInline = true;
  document.getElementById('art').after(video);
  const panel = document.createElement('form');
  panel.id = 'operator';
  panel.innerHTML = `
    <strong>Mirror controls</strong>
    <p>Start tracking after the participant opts in. Press H to hide controls.</p>
    <button type="button" id="camera-start">Enable face overlay</button>
    <button type="button" id="camera-stop">Stop camera</button>
    <label><input type="checkbox" id="show-video" checked> Show camera image</label>
    <p>Participant-selected text (display only)</p>
    <input type="text" id="shared-name" placeholder="Name to display" maxlength="80">
    <textarea id="shared-lines" rows="7" placeholder="Paste the lines they chose to share, one per line"></textarea>
    <label><input type="checkbox" id="shared-approved"> Participant approved these lines for public display</label>
    <button type="submit">Update current participant</button>
    <p id="operator-status" role="status"></p>`;
  document.body.append(panel);
  const hint = document.createElement('div'); hint.id = 'operator-hint';
  hint.textContent = 'H · controls'; document.body.append(hint);
  const status = panel.querySelector('#operator-status');
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  let stream = null, busy = false, generation = 0, currentId = null, editingId = null;
  let missingSince = null, seenFace = false;
  const out = document.getElementById('out');
  function stop() {
    generation++;
    if (stream) stream.getTracks().forEach(t => t.stop());
    stream = null; video.srcObject = null; video.style.display = 'none';
    document.body.classList.remove('tracking');
    out.style.visibility = ''; out.style.left = ''; out.style.top = '';
    missingSince = null; seenFace = false;
  }
  panel.querySelector('#camera-start').onclick = async () => {
    stop(); const token = generation;
    try {
      const next = await navigator.mediaDevices.getUserMedia({video:{width:640,height:480},audio:false});
      if (token !== generation) { next.getTracks().forEach(t => t.stop()); return; }
      stream = next; video.srcObject = stream; await video.play();
      document.body.classList.add('tracking'); out.style.visibility = 'hidden';
      status.textContent = 'Tracking locally. Text appears only with exactly one face in view.';
    } catch(e) { stop(); status.textContent = 'Camera unavailable. Check browser camera permission.'; }
  };
  panel.querySelector('#camera-stop').onclick = stop;
  addEventListener('pagehide', stop);
  addEventListener('keydown', e => {
    if (e.key === 'Escape') stop();
    if (e.key.toLowerCase() === 'h' && !['INPUT','TEXTAREA'].includes(e.target.tagName)) panel.hidden = !panel.hidden;
  });
  // Capture which participant was being edited. A late submit cannot change a new visitor.
  panel.querySelector('#shared-lines').onfocus = () => { if (!editingId) editingId = currentId; };
  panel.onsubmit = async e => {
    e.preventDefault();
    if (!currentId || (editingId && editingId !== currentId)) {
      status.textContent = 'Participant changed. Clear the field and review the current participant.'; return;
    }
    const response = await fetch('/profile', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      inputId:currentId,approved:panel.querySelector('#shared-approved').checked,
      profile:{name:panel.querySelector('#shared-name').value,
        facts:panel.querySelector('#shared-lines').value.split('\n').filter(s => s.trim())}
    })});
    const result = await response.json();
    status.textContent = response.ok ? 'Approved lines are on the mirror.' : result.error;
  };
  async function track() {
    if (busy) return; busy = true;
    const token = generation;
    try {
      const stateResponse = await fetch('/state', {cache:'no-store'});
      if (!stateResponse.ok) throw Error('display disconnected');
      const state = await stateResponse.json();
      const nextId = state.result?.inputId || null;
      if (nextId !== currentId) {
        if (currentId && !nextId) stop();
        currentId = nextId; editingId = null;
        panel.querySelector('#shared-name').value = state.profile?.name || '';
        panel.querySelector('#shared-lines').value = '';
        panel.querySelector('#shared-approved').checked = false;
      }
      if (!stream || !video.videoWidth || token !== generation) return;
      video.style.display = panel.querySelector('#show-video').checked ? 'block' : 'none';
      // No camera frames leave the browser until an opted-in profile is shown.
      if (state.phase !== 'shown') { out.style.visibility = 'hidden'; return; }
      const scale = Math.min(320 / video.videoWidth, 320 / video.videoHeight);
      canvas.width = Math.round(video.videoWidth * scale); canvas.height = Math.round(video.videoHeight * scale);
      ctx.drawImage(video,0,0,canvas.width,canvas.height);
      const frame = await new Promise(resolve => canvas.toBlob(resolve,'image/jpeg',0.65));
      const response = await fetch('/track',{method:'POST',headers:{'Content-Type':'image/jpeg'},body:frame});
      if (!response.ok) throw Error('tracker unavailable');
      const {boxes} = await response.json();
      if (token !== generation) return;
      if (boxes.length !== 1) {
        out.style.visibility = 'hidden';
        if (boxes.length === 0 && seenFace) {
          missingSince ??= Date.now();
          if (Date.now() - missingSince > 2500) {
            await fetch('/leave',{method:'POST'}); stop();
          }
        } else missingSince = null;
        return;
      }
      seenFace = true; missingSince = null;
      const box = boxes[0];
      const fit = Math.min(innerWidth/video.videoWidth,innerHeight/video.videoHeight);
      const w = video.videoWidth*fit, h = video.videoHeight*fit;
      out.style.left = ((innerWidth-w)/2 + (1-box.x-box.w/2)*w)+'px';
      out.style.top = ((innerHeight-h)/2 + (box.y+box.h/2)*h)+'px';
      out.style.visibility = 'visible';
    } catch(e) {
      if (stream) out.style.visibility = 'hidden';
      status.textContent = 'Tracking paused: check the display server and camera.';
    } finally { busy = false; }
  }
  setInterval(track,200);
})();
