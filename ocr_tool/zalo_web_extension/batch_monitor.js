const batchMonitorField = document.getElementById('batch-monitor-id');
const batchMonitorStatus = document.getElementById('batch-monitor-status');
const batchMonitorPhotos = document.getElementById('batch-monitor-photos');
const batchMonitorStates = {
  queued: 'Chờ Gemini', syncing: 'Chờ đối chiếu', counted: 'Đã cộng QuickCode',
  unmatched: 'Không khớp QuickCode', no_code: 'Không thấy mã', needs_review: 'Cần kiểm tra', failed: 'Lỗi'
};
let batchMonitorBusy = false;

async function inspectScanBatch() {
  if (batchMonitorBusy) return;
  const batch = batchMonitorField.value.trim();
  if (!scanServerConnected || !batch) return;
  batchMonitorBusy = true;
  const origin = queuedScanOrigin;
  try {
    const response = await fetch(origin + '/api/scan-batches/' + encodeURIComponent(batch), {
      headers: queuedScanHeaders(), credentials: 'omit', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(10000)
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || 'Không đọc được trạng thái lượt.');
    if (batch !== batchMonitorField.value.trim() || origin !== queuedScanOrigin) return;
    const rows = Array.isArray(data.photos) ? data.photos : [];
    const totals = new Map();
    for (const row of rows) totals.set(row.state, (totals.get(row.state) || 0) + 1);
    const counts = [...totals].map(([state, total]) => (batchMonitorStates[state] || state) + ': ' + total);
    batchMonitorStatus.textContent = 'Máy chủ đã nhận ' + rows.length + ' ảnh' +
      (counts.length ? ' · ' + counts.join(' · ') : '.') +
      (rows.length > 25 ? ' · Hiện 25 ảnh mới nhất.' : '');
    batchMonitorPhotos.replaceChildren(...rows.slice(-25).reverse().map(row => {
      const item = document.createElement('li');
      item.textContent = [
        'Ảnh #' + row.id, row.source_id, row.sender, row.conversation,
        Number.isFinite(row.bytes) ? (row.bytes / 1024).toFixed(1) + ' KiB' : '',
        row.code, batchMonitorStates[row.state] || row.state, row.error
      ].filter(Boolean).join(' · ');
      return item;
    }));
  } catch (error) {
    if (batch === batchMonitorField.value.trim() && origin === queuedScanOrigin) {
      batchMonitorStatus.textContent = error.message;
      batchMonitorPhotos.replaceChildren();
    }
  } finally {
    batchMonitorBusy = false;
  }
}

function monitorScanBatch(batch) {
  if (!batch || !queuedScanOrigin) return;
  batchMonitorField.value = batch;
  void chrome.storage.local.set({['lastScanBatch:' + queuedScanOrigin]: batch}).catch(() => {});
  void inspectScanBatch();
}

async function restoreScanMonitor() {
  await scanSettingsReady;
  const key = 'lastScanBatch:' + queuedScanOrigin;
  batchMonitorField.value = queuedScanOrigin ? (await chrome.storage.local.get(key))[key] || '' : '';
  batchMonitorStatus.textContent = '';
  batchMonitorPhotos.replaceChildren();
  await inspectScanBatch();
}

document.getElementById('batch-monitor-refresh').addEventListener('click', () => void inspectScanBatch());
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes['lastScanBatch:' + queuedScanOrigin]) {
    void restoreScanMonitor().catch(error => { batchMonitorStatus.textContent = error.message; });
  }
});
document.addEventListener('scan-server-saved', () => void restoreScanMonitor().catch(error => {
  batchMonitorStatus.textContent = error.message;
}));
void restoreScanMonitor().catch(error => { batchMonitorStatus.textContent = error.message; });
setInterval(() => void inspectScanBatch(), 5000);
