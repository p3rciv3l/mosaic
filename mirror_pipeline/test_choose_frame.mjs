import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import {test} from 'node:test';
import assert from 'node:assert/strict';

const choose = runInNewContext(readFileSync(new URL('./choose_frame.js',import.meta.url),'utf8'));
const path='/private/tmp/mirror-test-abcd/frame-01.jpg';
const field=value=>'Window: "", App: Google Chrome.\n2 text field (settable) Value: '+value+', ID: PathTextField';
const dialog=attrs=>'Window: "Open", App: Google Chrome.\n41 text field (selected, settable) '+attrs+
                   '\n62 button Cancel, ID: CancelButton\n63 button Open, ID: OKButton';
const fileURL='URL: file://'+path;
const label='Value: frame-01.jpg, Secondary Actions: Open Finder item';

async function run(selection, prompt=field('/old/frame-01.jpg'), filled=field(path)) {
  const reads=[prompt,filled,selection,'Window: "Upload"'];
  const events=[];
  const state=await choose({
    getAXState: async()=>reads.shift(),
    setValue:async (i,value)=>events.push(['set',i,value]),
    pressKey:async key=>events.push(['key',key]),
    click:async i=>events.push(['click',i])
  },path);
  return {state,events};
}

test('preflight only reads the prepared Chrome field without entering a filename',async()=>{
  assert.equal(await choose({getAXState:async()=>field('')},null),'ready');
  assert.equal(await choose({getAXState:async()=>dialog(label)},null),'manual');
  assert.equal(await choose(null,null),'manual');
});
test('accepts only the exact current file URL in either attribute order',async()=>{
  for(const attributes of [fileURL+', '+label,label+', '+fileURL]){
    const result=await run(dialog(attributes));
    assert.equal(result.state,'opened');
    assert.deepEqual(result.events,[['set',2,path],['key','Return'],['click',63]]);
  }
});
test('unrelated windows and stale paths never trigger Open',async()=>{
  assert.deepEqual((await run('', 'Window: "Mirror", App: Google Chrome.')).events,[]);
  assert.equal((await run('',undefined,field('/old/frame-01.jpg'))).events.length,1);
  for(const state of [dialog(fileURL+'.backup'),dialog(fileURL.replace('abcd','other')),
                       dialog(label),dialog(fileURL).replace('button Open','button (disabled) Open'),
                       dialog(fileURL)+'\n33 button Open, ID: OKButton',
                       dialog(fileURL)+'\n42 text field (selected) '+label,
                       dialog(fileURL)+'\n42 text field (selected, settable) '+label]){
    const result=await run(state);
    assert.equal(result.state,'inspect');
    assert.ok(!result.events.some(e=>e[0]==='click'));
  }
});
test('uses a single native path field even when its attributes move',async()=>{
  const reversed=field(path).replace('Value: '+path+', ID: PathTextField','ID: PathTextField, Value: '+path);
  assert.equal((await run(dialog(fileURL),undefined,reversed)).state,'opened');
  const duplicate=field(path)+'\n4 text field (settable) ID: PathTextField';
  assert.deepEqual((await run('',duplicate)).events,[]);
  for(const state of [duplicate,field(path).replace('Google Chrome','Finder'),field(path+'.old')]){
    const result=await run(dialog(fileURL),undefined,state);
    assert.equal(result.state,'inspect');
    assert.deepEqual(result.events,[['set',2,path]]);
  }
});
test('the macOS focus summary repeats an existing control, not a second selection',async()=>{
  const focused = (tree, index) => tree + '\nThe focused UI element is ' + tree.split('\n')[index].trim();
  const filled = focused(field(path),1);
  for (const row of [1,3]) {
    const result = await run(focused(dialog(fileURL),row),focused(field('/old'),1),filled);
    assert.equal(result.state,'opened');
    assert.deepEqual(result.events,[['set',2,path],['key','Return'],['click',63]]);
  }
});
