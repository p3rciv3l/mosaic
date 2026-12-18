// Runs in the existing Computer Use session, never in the page. Inspect the
// active macOS chooser at each step and leave unfamiliar states to the worker.
async (app, path) => {
  if (!app || (path !== null && !path.endsWith('/frame-01.jpg'))) return 'manual';
  const read = () => app.getAXState({emit:false, disableDiffing:true});
  // The focus summary repeats one control. Count only numbered tree rows.
  function pathField(state) {
    if (!state.startsWith('Window: "", App: Google Chrome.')) return null;
    const fields = [...state.matchAll(/^[ \t]*(\d+) text field \(settable\).*ID: PathTextField\b.*/gm)];
    return fields.length === 1 ? fields[0] : null;
  }
  const field = pathField(await read());
  if (!field) return 'manual';
  if (path === null) return 'ready';
  await app.setValue(Number(field[1]), path);
  const filled = pathField(await read());
  if (!filled || !(filled[0]+',').includes('Value: '+path+',')) return 'inspect';
  await app.pressKey('Return');
  const selection = await read();
  const selected = selection.split('\n').filter(line => /^[ \t]*\d+ text field \(selected[,)]/.test(line));
  const open = [...selection.matchAll(/^[ \t]*(\d+) button Open, ID: OKButton\b/gm)];
  // macOS can report the URL before or after the file's display name.
  const url = selected[0]?.match(/\bURL: (file:\/\/[^\s,]+)/)?.[1];
  if (!selection.startsWith('Window: "Open", App: Google Chrome.') || open.length !== 1 ||
      selected.length !== 1 || url !== 'file://'+path.split('/').map(encodeURIComponent).join('/'))
    return 'inspect';
  await app.click(Number(open[0][1]));
  await read();
  return 'opened';
}
