chrome.action.onClicked.addListener(tab => {
  // open() cần được gọi trực tiếp khi người dùng bấm biểu tượng.
  void chrome.sidePanel.open({windowId: tab.windowId}).catch(error => {
    console.error('Không mở được bảng quét ảnh', error.message);
  });
  if (tab.url?.startsWith('https://chat.zalo.me/')) {
    void chrome.storage.session.set({
      ['scannerSource:' + tab.windowId]: {tabId: tab.id, selectedAt: Date.now()}
    });
  }
});

chrome.windows.onRemoved.addListener(windowId => {
  void chrome.storage.session.remove(['scannerSource:' + windowId, 'scannerState:' + windowId, 'scannerScheduleState:' + windowId]);
});

const autoPage = chrome.runtime.getURL('popup.html?auto=1');
let openingRunner = false;
let runnerUpdatePending = false;

async function updateAutoRunner() {
  if (openingRunner) {
    runnerUpdatePending = true;
    return;
  }
  openingRunner = true;
  try {
    const {autoScan, queuedScanOrigin, queuedScanToken} = await chrome.storage.local.get(['autoScan', 'queuedScanOrigin', 'queuedScanToken']);
    const tabs = await chrome.tabs.query({});
    const runner = tabs.find(tab => tab.url === autoPage || tab.pendingUrl === autoPage);
    if (!autoScan || !queuedScanOrigin || !queuedScanToken) {
      await chrome.alarms.clear('zalo-scan-runner');
      await chrome.alarms.clear('zalo-scan-due');
      await chrome.storage.session.remove('autoScanRuntime');
      if (runner) await chrome.tabs.remove(runner.id);
      return;
    }
    if (!await chrome.alarms.get('zalo-scan-runner')) {
      await chrome.alarms.create('zalo-scan-runner', {periodInMinutes: 1});
    }
    if (runner) {
      if (runner.discarded) await chrome.tabs.reload(runner.id);
      else await chrome.runtime.sendMessage({type: 'zalo-auto-scan-tick'}).catch(() => {});
      return;
    }
    const sources = tabs.filter(tab => tab.url?.startsWith('https://chat.zalo.me/'));
    const source = sources.find(tab => tab.id === autoScan.sourceTabId) ||
      (sources.length === 1 ? sources[0] : null);
    if (!source) return;
    await chrome.storage.session.set({['scannerSource:' + source.windowId]: {tabId: source.id}});
    await chrome.tabs.create({windowId: source.windowId, active: false, url: autoPage});
  } finally {
    openingRunner = false;
    if (runnerUpdatePending) {
      runnerUpdatePending = false;
      checkAutoRunner();
    }
  }
}

function checkAutoRunner() {
  void updateAutoRunner().catch(error => console.error('Tự quét Zalo:', error.message));
}

chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === 'zalo-scan-runner' || alarm.name === 'zalo-scan-due') checkAutoRunner();
});
chrome.runtime.onStartup.addListener(checkAutoRunner);
chrome.runtime.onInstalled.addListener(checkAutoRunner);
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && (changes.autoScan || changes.queuedScanOrigin || changes.queuedScanToken)) checkAutoRunner();
});
