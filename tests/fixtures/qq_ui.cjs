const { JSDOM } = require('jsdom');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.join(__dirname, '../../src/vue-src/settings');
const read = f => fs.readFileSync(path.join(dir, f), 'utf8');
const dom = new JSDOM(read('settings-body.html'), { runScripts: 'dangerously', url: 'http://localhost/' });
const { window: win } = dom;
const doc = win.document;
const startCalls = [];
const sources = [
  { id: 'qqnt.local', name: '电脑 QQ 表情包', options: {} },
  { id: 'qq.mobile', name: '手机', options: {} },
  { id: 'qqnt.received', name: '聊天', options: {} },
];
win.pywebview = {
  api: {
    list_extractors: () => sources,
    qq_stream_accounts: () => ['10001'],
    extraction_qq_accounts: () => ({ ok: true, accounts: [{ qq: '10001', count: 5 }], userdata_save_path: 'sample' }),
    scan_qq_market: () => [{ id: '233324', name: '拉比1.0', count: 16 }],
    pick_qq_manifests: () => [],
    get_extraction_progress: id => id ? {job_id: id, status: 'running', processed: 0, total: 1} : {status: 'completed', job_id: 'done1'},
    start_extraction: (...args) => { startCalls.push(args); return { ok: true, job_id: 'job1' }; },
  },
};
const script = doc.createElement('script');
script.textContent = read('legacy.js') + '\n' + read('qq-sources.js');
doc.body.appendChild(script);

async function choose(id) {
  const sel = doc.getElementById('extraction-source');
  sel.value = id;
  await win.extractionSourceChanged();
  await new Promise(resolve => setTimeout(resolve, 20));
  return win.extractionReadSourceOptions({ id });
}

async function run() {
  await win.openExtractionWizard();
  const local = await choose('qqnt.local');
  assert.equal(local.value.account, '10001');
  assert.equal(local.value.include_favorites, true);
  assert.equal(local.value.allow_network, true);
  assert.equal(local.value.prefer_hd, true);
  assert.equal(local.value.concurrency, 12);
  assert.equal(doc.getElementById('extraction-start').disabled, false, '自定义来源开始按钮应保持可用');
  await win.startExtractionFromWizard();
  assert.equal(startCalls[0][0], 'qqnt.local');
  assert.equal(startCalls[0][1].account, '10001');
  assert.equal(startCalls[0][1].concurrency, 12);

  // 完成后关闭，下次打开默认进入新建提取设置页而不是旧完成进度页
  win.extractionRenderSnapshot({ status: 'completed', total: 1, processed: 1 });
  win.closeExtractionWizard();
  win.openExtractionWizard();
  await new Promise(r => setTimeout(r, 20));
  assert.notEqual(doc.getElementById('extraction-setup').style.display, 'none');
  assert.equal(doc.getElementById('extraction-progress-view').style.display, 'none');
  await choose('qqnt.local');
  doc.querySelectorAll('#extraction-source-options input[type=checkbox]')[0].checked = false; // 取消个人收藏
  doc.querySelectorAll('#extraction-source-options .extraction-accounts input[type=checkbox]')[0].checked = true;
  await win.startExtractionFromWizard();
  assert.equal(startCalls[1][0], 'qqnt.local');
  assert.equal(startCalls[1][1].include_favorites, false);
  assert.deepEqual(Array.from(startCalls[1][1].ids), ['233324']);
  win.extractionReturnToSetup();

  const mobile = await choose('qq.mobile');
  assert.equal(mobile.value.mobile_favorites, true);
  await win.startExtractionFromWizard();
  assert.equal(startCalls[2][0], 'qq.mobile');
  const received = await choose('qqnt.received');
  assert.equal(received.value.account, '10001');
  console.log('OK: merged PC QQ panel, defaults, close-reopen fresh & bridge params');
}

run().catch(err => { console.error(err); process.exitCode = 1; }).finally(() => win.close());
