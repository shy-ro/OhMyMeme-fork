// QQ 专属来源面板；输出、进度与入库由公共提取向导统一处理。
const qqSourceState = { account: '', scanSeq: 0, marketToken: null };

function qqNode(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function qqCheck(label, checked, id) {
  const wrap = qqNode('label', '', 'check-row');
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.checked = !!checked;
  if (id) box.id = id;
  wrap.appendChild(box);
  wrap.appendChild(qqNode('span', label));
  return { wrap, box };
}

function qqArea(placeholder, rows) {
  const area = document.createElement('textarea');
  area.rows = rows || 2;
  area.placeholder = placeholder;
  area.style.width = '100%';
  return area;
}

function qqRemarksBox() {
  const details = document.createElement('details');
  details.className = 'extraction-field';
  details.appendChild(qqNode('summary', '补充收藏或缓存备注（可选）'));
  const area = qqArea('原文件名或资源 ID=备注，每行一个');
  details.appendChild(area);
  return { details, area };
}

function qqReadRemarks(area) {
  const remarks = {};
  for (const raw of area.value.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const pos = line.indexOf('=');
    if (pos <= 0 || !line.slice(pos + 1).trim()) {
      throw new Error('备注格式应为：原文件名=备注');
    }
    remarks[line.slice(0, pos).trim()] = line.slice(pos + 1).trim();
  }
  return remarks;
}

async function qqFillAccounts(select, includeAll) {
  select.textContent = '';
  const first = document.createElement('option');
  first.value = '';
  first.textContent = includeAll ? '全部本机账号（按包清单）' : '请选择 QQ 账号';
  select.appendChild(first);
  let accounts = [];
  try { accounts = await api('qq_stream_accounts') || []; } catch (e) { accounts = []; }
  for (const account of accounts) {
    const opt = document.createElement('option');
    opt.value = String(account);
    opt.textContent = String(account);
    select.appendChild(opt);
  }
  if (!includeAll && accounts.length) select.value = String(accounts[0]);
}

function qqLocationButtons(onDone) {
  const row = qqNode('div', '', 'extraction-location');
  row.appendChild(qqNode('span', 'QQ 数据位置不对？', 'extraction-hint'));
  for (const [method, text] of [
    ['qqnt_pick_userdata', '选择数据目录…'],
    ['qqnt_pick_ini', '选择配置文件…'],
  ]) {
    const btn = qqNode('button', text, 'btn btn-secondary btn-sm');
    btn.type = 'button';
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try { await api(method); } catch (e) { /* 取消选择 */ }
      btn.disabled = false;
      onDone();
    });
    row.appendChild(btn);
  }
  return row;
}

function qqRenderLocal(ctx) {
  ctx.optionsEl.textContent = '';
  const field = qqNode('div', '', 'extraction-field');
  field.appendChild(qqNode('label', '本机 QQ 账号（提取个人收藏时使用）'));
  const accountSel = document.createElement('select');
  field.appendChild(accountSel);
  const fav = qqCheck('包含 QQ 个人收藏（作为一个「QQ收藏」套装一起导出）', true);
  ctx.optionsEl.append(field, fav.wrap);

  const bar = qqNode('div', '', 'extraction-location');
  const allBtn = qqNode('button', '全选套装', 'btn btn-secondary btn-sm');
  const noneBtn = qqNode('button', '全不选', 'btn btn-ghost btn-sm');
  const scanBtn = qqNode('button', '刷新本机套装', 'btn btn-secondary btn-sm');
  allBtn.type = noneBtn.type = scanBtn.type = 'button';
  bar.append(allBtn, noneBtn, scanBtn);
  ctx.optionsEl.appendChild(bar);

  const list = qqNode('div', '正在读取本机套装…', 'extraction-accounts');
  list.style.maxHeight = '150px';
  list.style.overflowY = 'auto';
  ctx.optionsEl.appendChild(list);

  const pathsArea = qqArea('本地 .jtmp / .json 清单路径（可选），每行一个', 1);
  const linksArea = qqArea('手机 QQ「表情详情 → 分享 → 复制链接」或套装 ID（可选），每行一个', 2);
  const pickRow = qqNode('div', '', 'extraction-location');
  const pickBtn = qqNode('button', '选择清单文件…', 'btn btn-secondary btn-sm');
  pickBtn.type = 'button';
  pickBtn.addEventListener('click', async () => {
    const paths = await api('pick_qq_manifests');
    if (Array.isArray(paths) && paths.length) {
      pathsArea.value = [pathsArea.value.trim(), ...paths].filter(Boolean).join('\n');
    }
  });
  pickRow.appendChild(pickBtn);
  const network = qqCheck('允许联网下载（默认开启；向 QQ 公开服务请求缺失的套装清单和原图）', true);
  const preferHd = qqCheck('优先使用 CDN 300×300 高清原图（默认开启；本地 200×200 缓存作为回退）', true);
  const concRow = qqNode('div', '', 'extraction-location');
  concRow.appendChild(qqNode('span', '下载并发数（默认 12，范围 1–32）：', 'extraction-hint'));
  const concInput = document.createElement('input');
  concInput.type = 'number';
  concInput.min = '1';
  concInput.max = '32';
  concInput.value = '12';
  concRow.appendChild(concInput);
  const remarks = qqRemarksBox();
  ctx.extensionEl.append(pathsArea, linksArea, pickRow, concRow, network.wrap, preferHd.wrap, remarks.details);

  const setAll = value => {
    list.querySelectorAll('input[type=checkbox]').forEach(box => { box.checked = value; });
  };
  allBtn.addEventListener('click', () => setAll(true));
  noneBtn.addEventListener('click', () => setAll(false));

  const token = {};
  qqSourceState.marketToken = token;

  async function scan() {
    if (qqSourceState.marketToken !== token || !list.isConnected) return;
    const seq = ++qqSourceState.scanSeq;
    list.textContent = '正在读取本机套装清单…';
    let packs = [];
    try { packs = await api('scan_qq_market', accountSel.value || '') || []; } catch (e) { packs = []; }
    if (qqSourceState.marketToken !== token || seq !== qqSourceState.scanSeq || !list.isConnected) return;
    list.textContent = '';
    if (!Array.isArray(packs) || !packs.length) {
      list.textContent = '本机没有可识别的套装清单，可粘贴手机分享链接或选择清单文件。';
      return;
    }
    for (const pack of packs) {
      if (!pack || !pack.id) continue;
      const row = qqCheck(`${pack.name} · ${pack.count} 张`, false);
      row.box.value = String(pack.id);
      list.appendChild(row.wrap);
    }
  }

  accountSel.addEventListener('change', () => {
    qqSourceState.account = accountSel.value;
    scan();
  });
  scanBtn.addEventListener('click', scan);
  qqFillAccounts(accountSel, false).then(() => {
    if (qqSourceState.marketToken !== token) return;
    accountSel.value = qqSourceState.account || accountSel.value || '';
    scan();
  });
  ctx.extensionEl.appendChild(qqLocationButtons(() => scan()));

  ctx.localControls = { accountSel, fav: fav.box, list, pathsArea, linksArea, network: network.box, concurrency: concInput, preferHd: preferHd.box, remarks: remarks.area };
}

function qqRenderMobile(ctx) {
  const fav = qqCheck('手机收藏（ADB 拉取 QQ_Favorite，需一台已授权设备）', true);
  const market = qqCheck('额外读取指定的手机公共可读套装目录', false);
  const subField = qqNode('div', '', 'extraction-field');
  subField.appendChild(qqNode('label', '手机可读套装目录（相对 Tencent，例如 QQ_Market_Test）'));
  const sub = document.createElement('input');
  sub.type = 'text';
  sub.placeholder = '手机商城目录因版本而异；不确定时留空并使用商城分享链接';
  subField.appendChild(sub);
  const remarks = qqRemarksBox();
  ctx.optionsEl.append(fav.wrap, market.wrap, subField);
  ctx.extensionEl.append(remarks.details);
  ctx.mobileControls = { fav: fav.box, market: market.box, sub, remarks: remarks.area };
}

function qqRenderReceived(ctx) {
  const field = qqNode('div', '', 'extraction-field');
  field.appendChild(qqNode('label', 'QQ 账号'));
  const accountSel = document.createElement('select');
  field.appendChild(accountSel);
  const originals = qqCheck('聊天中接收的普通表情原图（emoji-recv）', true);
  const loose = qqCheck('无套装清单的零散商城原图（仅明文，排除预览图）', false);
  const remarks = qqRemarksBox();
  ctx.optionsEl.append(field, originals.wrap, loose.wrap);
  ctx.extensionEl.append(qqLocationButtons(() => qqFillAccounts(accountSel, false)), remarks.details);
  qqFillAccounts(accountSel, false).then(() => {
    if (qqSourceState.account) accountSel.value = qqSourceState.account;
  });
  accountSel.addEventListener('change', () => { qqSourceState.account = accountSel.value; });
  ctx.receivedControls = { accountSel, originals: originals.box, loose: loose.box, remarks: remarks.area };
}

(function registerQQSourceOptions() {
  const register = window.ohmmRegisterExtractionSourceOptions;
  if (typeof register !== 'function') return;
  let localCtx = null;
  let mobileCtx = null;
  let receivedCtx = null;

  register('qqnt.local', ctx => { localCtx = ctx; qqRenderLocal(ctx); }, () => {
    const controls = localCtx && localCtx.localControls;
    if (!controls) return { error: '电脑 QQ 选项尚未加载完成，请稍后重试。' };
    const ids = Array.from(controls.list.querySelectorAll('input[type=checkbox]:checked'), el => el.value);
    for (const line of controls.linksArea.value.split(/\r?\n/)) {
      if (line.trim()) ids.push(line.trim());
    }
    const manifests = controls.pathsArea.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    const includeFav = controls.fav.checked;
    if (!includeFav && !ids.length && !manifests.length) {
      return { error: '请勾选个人收藏或至少勾选一个套装，或输入分享链接 / 本地清单。' };
    }
    if (includeFav && !controls.accountSel.value) {
      return { error: '请选择本机 QQ 账号以提取个人收藏（或取消勾选个人收藏）。' };
    }
    try {
      return {
        account: controls.accountSel.value || '',
        include_favorites: includeFav,
        ids,
        manifests,
        allow_network: controls.network.checked,
        prefer_hd: controls.preferHd.checked,
        concurrency: Math.max(1, Math.min(32, parseInt(controls.concurrency.value, 10) || 12)),
        remarks: qqReadRemarks(controls.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });

  register('qq.mobile', ctx => { mobileCtx = ctx; qqRenderMobile(ctx); }, () => {
    const c = mobileCtx && mobileCtx.mobileControls;
    if (!c) return { error: '手机 QQ 选项尚未加载完成。' };
    if (!c.fav.checked && !c.market.checked) return { error: '请至少选择一项手机提取范围。' };
    if (c.market.checked && !c.sub.value.trim()) {
      return { error: '请输入已知的手机可读套装目录，或改用「QQ 商城」粘贴分享链接。' };
    }
    try {
      return {
        mobile_favorites: c.fav.checked,
        mobile_market: c.market.checked,
        mobile_market_subpath: c.sub.value.trim(),
        remarks: qqReadRemarks(c.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });

  register('qqnt.received', ctx => { receivedCtx = ctx; qqRenderReceived(ctx); }, () => {
    const c = receivedCtx && receivedCtx.receivedControls;
    if (!c) return { error: '聊天缓存选项尚未加载完成。' };
    if (!c.accountSel.value) return { error: '请选择要提取的 QQ 账号。' };
    if (!c.originals.checked && !c.loose.checked) return { error: '请至少选择一种聊天缓存类型。' };
    try {
      return {
        account: c.accountSel.value,
        userdata_path: '',
        received_originals: c.originals.checked,
        received_market_plain: c.loose.checked,
        remarks: qqReadRemarks(c.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });
})();
