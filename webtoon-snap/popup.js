const els = {
  tabList: document.getElementById('tabList'),
  btnScanTabs: document.getElementById('btnScanTabs'),
  btnRefreshTabs: document.getElementById('btnRefreshTabs'),
  strategy: document.getElementById('strategy'),
  outputMode: document.getElementById('outputMode'),
  sliceSettings: document.getElementById('sliceSettings'),
  sliceHeight: document.getElementById('sliceHeight'),
  overlap: document.getElementById('overlap'),
  format: document.getElementById('format'),
  lang: document.getElementById('lang'),
  delayMs: document.getElementById('delayMs'),
  maxFrames: document.getElementById('maxFrames'),
  hideSticky: document.getElementById('hideSticky'),
  saveMetadata: document.getElementById('saveMetadata'),
  sendToLocal: document.getElementById('sendToLocal'),
  localEndpoint: document.getElementById('localEndpoint'),
  cropInfo: document.getElementById('cropInfo'),
  btnAutoCrop: document.getElementById('btnAutoCrop'),
  btnPickCrop: document.getElementById('btnPickCrop'),
  btnFullWidth: document.getElementById('btnFullWidth'),
  btnStart: document.getElementById('btnStart'),
  btnStop: document.getElementById('btnStop'),
  btnOpenStudio: document.getElementById('btnOpenStudio'),
  progressBox: document.getElementById('progressBox'),
  statusText: document.getElementById('statusText'),
  subStatus: document.getElementById('subStatus'),
  progressPct: document.getElementById('progressPct'),
  barFill: document.getElementById('barFill'),
  badgeStatus: document.getElementById('badgeStatus')
};

let cropMode = 'auto';
let manualCrop = null;
let pollTimer = null;
let openTabs = [];
const scanCache = new Map();

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

async function ensureContentScript(tabId) {
  try {
    await chrome.tabs.sendMessage(tabId, { type: 'PING' });
  } catch {
    await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
  }
}

function updateOutputModeUI() {
  const mode = els.outputMode.value;
  if (mode === 'ocr') {
    els.sliceSettings.classList.remove('hidden');
    if (Number(els.overlap.value) === 0) els.overlap.value = 180;
  } else if (mode === 'clean') {
    els.sliceSettings.classList.remove('hidden');
    els.overlap.value = 0;
  } else {
    // Original images: slice settings only apply if fallback to screenshot happens
    els.sliceSettings.classList.toggle('hidden', els.strategy.value === 'direct');
  }
}

function updateCropLabel() {
  if (cropMode === 'full') els.cropInfo.textContent = 'Full width';
  else if (cropMode === 'manual' && manualCrop) els.cropInfo.textContent = `Custom (${Math.round(manualCrop.width)}px)`;
  else els.cropInfo.textContent = 'Auto-detect';
}

async function loadTabs() {
  const tabs = await chrome.tabs.query({ currentWindow: true });
  openTabs = tabs.filter((t) => t.url && /^https?:\/\//i.test(t.url));
  renderTabList();
}

function renderTabList() {
  const previouslyChecked = new Set(
    Array.from(els.tabList.querySelectorAll('input[type="checkbox"]:checked')).map((c) => Number(c.value))
  );
  els.tabList.innerHTML = '';

  if (openTabs.length === 0) {
    els.tabList.innerHTML = '<div class="hint">No web tabs found in this window.</div>';
    return;
  }

  for (const t of openTabs) {
    const label = document.createElement('label');
    label.className = `tab-item${t.active ? ' active-tab' : ''}`;

    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = String(t.id);
    cb.checked = previouslyChecked.size > 0 ? previouslyChecked.has(t.id) : Boolean(t.active);

    const meta = document.createElement('div');
    meta.className = 'tab-meta';

    const title = document.createElement('div');
    title.className = 'tab-title';
    title.textContent = t.title || t.url;

    const sub = document.createElement('div');
    sub.className = 'tab-sub';

    let host = '';
    try { host = new URL(t.url).hostname; } catch {}

    const hostSpan = document.createElement('span');
    hostSpan.textContent = host;

    const tagSpan = document.createElement('span');
    const info = scanCache.get(t.id);
    if (info) {
      if (info.recommended === 'direct') {
        tagSpan.className = 'tag direct';
        tagSpan.textContent = `${info.imgCount} imgs`;
      } else {
        tagSpan.className = 'tag snap';
        tagSpan.textContent = `BG Snap (${info.canvasCount} cv)`;
      }
    } else if (t.active) {
      tagSpan.className = 'tag cur';
      tagSpan.textContent = 'Active';
    } else {
      tagSpan.textContent = 'BG Tab';
    }

    sub.appendChild(hostSpan);
    sub.appendChild(tagSpan);
    meta.appendChild(title);
    meta.appendChild(sub);

    label.appendChild(cb);
    label.appendChild(meta);
    els.tabList.appendChild(label);
  }
}

function getSelectedTabIds() {
  return Array.from(els.tabList.querySelectorAll('input[type="checkbox"]:checked')).map((c) => Number(c.value));
}

async function scanSelectedTabs() {
  const ids = getSelectedTabIds();
  if (ids.length === 0) return;
  els.btnScanTabs.textContent = 'Scanning...';
  for (const tabId of ids) {
    try {
      const res = await chrome.runtime.sendMessage({ type: 'SCAN_TAB', tabId });
      if (res && res.ok) {
        scanCache.set(tabId, res);
      }
    } catch {}
  }
  els.btnScanTabs.textContent = 'Scan';
  renderTabList();
}

async function saveSettings() {
  await chrome.storage.local.set({
    wsSettingsV2: {
      strategy: els.strategy.value,
      outputMode: els.outputMode.value,
      sliceHeight: Number(els.sliceHeight.value),
      overlap: Number(els.overlap.value),
      format: els.format.value,
      lang: els.lang.value,
      delayMs: Number(els.delayMs.value),
      maxFrames: Number(els.maxFrames.value),
      hideSticky: els.hideSticky.checked,
      saveMetadata: els.saveMetadata.checked,
      sendToLocal: els.sendToLocal.checked,
      localEndpoint: els.localEndpoint.value.trim(),
      cropMode
    }
  });
}

async function loadSettings() {
  const tab = await getActiveTab();
  const data = await chrome.storage.local.get(['wsSettingsV2', 'wsManualCrop']);
  if (data.wsSettingsV2) {
    const s = data.wsSettingsV2;
    els.strategy.value = s.strategy || 'auto';
    els.outputMode.value = s.outputMode || 'original';
    els.sliceHeight.value = s.sliceHeight ?? 1800;
    els.overlap.value = s.overlap ?? 180;
    els.format.value = s.format || 'png';
    els.lang.value = s.lang || 'korean';
    els.delayMs.value = s.delayMs ?? 550;
    els.maxFrames.value = s.maxFrames ?? 140;
    els.hideSticky.checked = s.hideSticky ?? true;
    els.saveMetadata.checked = s.saveMetadata ?? true;
    els.sendToLocal.checked = s.sendToLocal ?? true;
    els.localEndpoint.value = s.localEndpoint || 'http://127.0.0.1:8000/api/capture';
    cropMode = s.cropMode || 'auto';
  }
  if (data.wsManualCrop) {
    const allTabs = await chrome.tabs.query({});
    const exists = allTabs.some((t) => t.id === data.wsManualCrop.tabId);
    if (!exists) {
      await chrome.storage.local.remove('wsManualCrop');
    } else if (tab && data.wsManualCrop.tabId === tab.id) {
      manualCrop = data.wsManualCrop;
      cropMode = 'manual';
    }
  }
  updateOutputModeUI();
  updateCropLabel();
}

function renderStatus(state) {
  if (!state) return;

  if (state.running) {
    els.badgeStatus.textContent = state.queueTotal > 1
      ? `Tab ${state.queueIndex}/${state.queueTotal}`
      : 'Running';
    els.badgeStatus.className = 'pill running';
    els.progressBox.classList.remove('hidden');
    els.btnStart.classList.add('hidden');
    els.btnStop.classList.remove('hidden');
    els.statusText.textContent = state.statusText || 'Working...';
    els.subStatus.textContent = state.subStatus || 'Runs in background — you can switch tabs.';
    els.progressPct.textContent = `${state.progress || 0}%`;
    els.barFill.style.width = `${state.progress || 0}%`;
  } else {
    els.btnStart.classList.remove('hidden');
    els.btnStop.classList.add('hidden');
    if (state.error) {
      els.badgeStatus.textContent = 'Error';
      els.badgeStatus.className = 'pill error';
      els.progressBox.classList.remove('hidden');
      els.statusText.textContent = state.error;
      els.subStatus.textContent = state.subStatus || '';
      els.progressPct.textContent = '';
    } else if (state.totalSaved > 0 && state.statusText) {
      els.badgeStatus.textContent = 'Done';
      els.badgeStatus.className = 'pill running';
      els.progressBox.classList.remove('hidden');
      els.statusText.textContent = state.statusText;
      els.subStatus.textContent = state.subStatus || '';
      els.progressPct.textContent = '100%';
      els.barFill.style.width = '100%';
    } else {
      els.badgeStatus.textContent = 'Ready';
      els.badgeStatus.className = 'pill idle';
      els.progressBox.classList.add('hidden');
    }
  }
}

async function pollStatus() {
  const res = await chrome.runtime.sendMessage({ type: 'GET_STATUS' });
  renderStatus(res);
  if (res && res.running && !pollTimer) {
    pollTimer = setInterval(async () => {
      const st = await chrome.runtime.sendMessage({ type: 'GET_STATUS' });
      renderStatus(st);
      if (!st || !st.running) {
        clearInterval(pollTimer);
        pollTimer = null;
      }
    }, 450);
  }
}

els.strategy.addEventListener('change', () => { updateOutputModeUI(); saveSettings(); });
els.outputMode.addEventListener('change', () => { updateOutputModeUI(); saveSettings(); });
[
  els.sliceHeight, els.overlap, els.format, els.lang,
  els.delayMs, els.maxFrames, els.hideSticky,
  els.saveMetadata, els.sendToLocal, els.localEndpoint
].forEach((el) => el.addEventListener('change', saveSettings));

els.btnRefreshTabs.addEventListener('click', loadTabs);
els.btnScanTabs.addEventListener('click', scanSelectedTabs);

els.btnAutoCrop.addEventListener('click', async () => {
  cropMode = 'auto';
  manualCrop = null;
  await chrome.storage.local.remove('wsManualCrop');
  await saveSettings();
  updateCropLabel();
});

els.btnFullWidth.addEventListener('click', async () => {
  cropMode = 'full';
  manualCrop = null;
  await chrome.storage.local.remove('wsManualCrop');
  await saveSettings();
  updateCropLabel();
});

els.btnPickCrop.addEventListener('click', async () => {
  const tab = await getActiveTab();
  if (!tab) return;
  await ensureContentScript(tab.id);
  await chrome.tabs.sendMessage(tab.id, { type: 'START_PICKER', tabId: tab.id });
  window.close();
});

els.btnStart.addEventListener('click', async () => {
  await saveSettings();
  const tabIds = getSelectedTabIds();
  if (tabIds.length === 0) {
    renderStatus({ running: false, error: 'Select at least 1 tab first.' });
    return;
  }

  const config = {
    strategy: els.strategy.value,
    outputMode: els.outputMode.value,
    sliceHeight: Math.max(600, Math.min(14000, Number(els.sliceHeight.value) || 1800)),
    overlap: els.outputMode.value === 'ocr' ? Math.max(0, Number(els.overlap.value) || 180) : 0,
    format: els.format.value,
    lang: els.lang.value,
    delayMs: Math.max(250, Number(els.delayMs.value) || 550),
    maxFrames: Math.max(5, Number(els.maxFrames.value) || 140),
    hideSticky: els.hideSticky.checked,
    saveMetadata: els.saveMetadata.checked,
    sendToLocal: els.sendToLocal.checked,
    localEndpoint: els.localEndpoint.value.trim(),
    cropMode,
    manualCrop
  };

  const res = await chrome.runtime.sendMessage({ type: 'START_QUEUE', tabIds, config });
  if (res && !res.ok) {
    renderStatus({ running: false, error: res.error });
  } else {
    pollStatus();
  }
});

els.btnStop.addEventListener('click', async () => {
  await chrome.runtime.sendMessage({ type: 'STOP_CAPTURE' });
});

if (els.btnOpenStudio) {
  els.btnOpenStudio.addEventListener('click', () => {
    chrome.tabs.create({ url: 'http://127.0.0.1:8000/' });
  });
}

(async () => {
  await loadSettings();
  await loadTabs();
  await pollStatus();
})();