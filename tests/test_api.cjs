const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
function client(fetch) {
  const context = vm.createContext({fetch, document:{querySelector:() => ({content:'test-csrf'})}});
  vm.runInContext(source.slice(0, source.indexOf('function notice(')), context);
  return context.api;
}

test('offline server gives recovery steps without retrying an upload', async () => {
  let calls = 0;
  const api = client(async () => { calls++; throw new TypeError('Failed to fetch'); });
  await assert.rejects(api('/api/classes', {method:'POST'}), /Cannot reach the local Classnote server.*python app.py.*reselect your files/);
  assert.equal(calls, 1);
});

test('server validation errors remain visible', async () => {
  const api = client(async () => ({ok:false, json:async () => ({error:'Upload one class recording.'})}));
  await assert.rejects(api('/api/classes'), /Upload one class recording/);
});

test('successful requests keep the CSRF header and result', async () => {
  const api = client(async (url, options) => {
    assert.equal(options.headers['X-CSRF-Token'], 'test-csrf');
    return {ok:true, json:async () => ({id:'class-id'})};
  });
  assert.equal((await api('/api/classes')).id, 'class-id');
});
