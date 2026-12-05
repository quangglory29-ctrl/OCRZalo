let queuedScanOrigin = '';
let queuedScanToken = '';
let scanServerConnected = false;
let scanDb;
let localOcr;

const serverAddress = document.getElementById('scan-server');
const serverToken = document.getElementById('scan-token');
const saveServer = document.getElementById('save-scan-server');
const autoScanButton = document.getElementById('enable-auto-scan');
const disableAutoScanButton = document.getElementById('disable-auto-scan');
const autoScanStatus = document.getElementById('auto-scan-status');
const scanMode = document.getElementById('scan-mode');
const serverStatus = document.getElementById('scan-server-status');
let autoScanEnabled = false;
let scheduledRunner = false;
let autoScanRuntime;

function updateScanMode() {
  const scheduled = scanMode.value === 'auto';
  const manual = scanMode.value === 'test';
  const category = document.getElementById('category');
  const currentOnly = category.options[0];
  currentOnly.hidden = currentOnly.disabled = scheduled;
  if (scheduled && category.value === 'current') category.value = 'Ưu tiên';
  document.getElementById('batch').hidden = manual;
  document.getElementById('scan-schedule').hidden = !scheduled;
  document.getElementById('repeat-minutes').disabled = !scheduled;
  document.getElementById('repeat-mode').disabled = !scheduled;
  const onceActions = document.getElementById('scan-once-actions');
  onceActions.hidden = scheduled || manual;
  onceActions.inert = autoScanEnabled;
  const manualPane = document.getElementById('manual-pane');
  manualPane.hidden = !manual;
  manualPane.inert = autoScanEnabled;
  renderAutoScanStatus();
  category.dispatchEvent(new Event('change'));
  if (typeof refreshScanLogs === 'function') refreshScanLogs();
}

function renderAutoScanStatus() {
  const scheduled = scanMode.value === 'auto';
  document.getElementById('auto-scan-controls').hidden = !scheduled && !autoScanEnabled;
  autoScanButton.hidden = !scheduled;
  document.getElementById('auto-scan-hint').hidden = !scheduled;
  if (!autoScanEnabled) autoScanStatus.textContent = scheduled ? 'Lịch tự quét đang tắt.' : '';
  else if (!scheduled) autoScanStatus.textContent = 'Tắt tự quét trước khi chạy chế độ này.';
  else if (!autoScanRuntime) autoScanStatus.textContent = 'Đã bật lịch. Đang chờ tab Zalo và máy chủ.';
  else {
    const next = autoScanRuntime.nextAt && new Date(autoScanRuntime.nextAt).toLocaleTimeString('vi-VN');
    autoScanStatus.textContent = autoScanRuntime.message + (next ? ' Lượt tiếp theo lúc ' + next + '.' : '');
  }
}

function showAutoScanState(autoScan) {
  autoScanEnabled = Boolean(autoScan);
  autoScanButton.disabled = !scanServerConnected || autoScanEnabled;
  disableAutoScanButton.disabled = !autoScanEnabled;
  updateScanMode();
}

function loadScanSettings(settings) {
  queuedScanOrigin = settings.queuedScanOrigin || '';
  queuedScanToken = settings.queuedScanToken || '';
  serverAddress.value = queuedScanOrigin;
  serverToken.value = queuedScanToken;
}

const scanSettingsReady = chrome.storage.local.get(['queuedScanOrigin', 'queuedScanToken']).then(loadScanSettings);

function setScanConnection(connected, message) {
  scanServerConnected = connected;
  for (const id of ['server-controls', 'server-tools']) {
    const controls = document.getElementById(id);
    controls.inert = !connected;
    controls.setAttribute('aria-disabled', String(!connected));
  }
  autoScanButton.disabled = !connected || autoScanEnabled;
  if (message) serverStatus.textContent = message;
}

function scanSettingsEdited() {
  return serverAddress.value.trim() !== queuedScanOrigin || serverToken.value.trim() !== queuedScanToken;
}

async function requireScanServer() {
  await scanSettingsReady;
  const origin = queuedScanOrigin;
  const token = queuedScanToken;
  let problem = '';
  if (scanSettingsEdited()) problem = 'Bấm Lưu và kiểm tra kết nối để dùng cấu hình mới.';
  else if (!origin || !token) problem = 'Nhập tên miền và mã kết nối máy quét để mở các chức năng bên dưới.';
  else {
    try {
      const response = await fetch(origin + '/api/nhan-anh/capabilities', {
        headers: queuedScanHeaders(), credentials: 'omit', cache: 'no-store', redirect: 'error',
        signal: AbortSignal.timeout(10000)
      });
      if (response.status === 401 || response.status === 403) {
        problem = 'Mã kết nối máy quét không hợp lệ. Lấy mã từ trang Tài khoản của admin.';
      } else if (!response.ok || (await response.json().catch(() => null))?.queued_upload !== true) {
        problem = 'Địa chỉ này chưa hỗ trợ nhận ảnh theo lượt. Kiểm tra máy chủ quét ảnh.';
      }
    } catch {
      problem = 'Không kết nối được máy chủ quét ảnh. Kiểm tra tên miền và kết nối mạng.';
    }
    if (origin !== queuedScanOrigin || token !== queuedScanToken || scanSettingsEdited()) {
      throw new Error('Cấu hình máy chủ đã thay đổi. Hãy kiểm tra lại kết nối.');
    }
  }
  const wasConnected = scanServerConnected;
  setScanConnection(!problem, problem || (!wasConnected ? 'Đã kết nối máy chủ. Các chức năng quét đã mở.' : ''));
  if (problem) throw new Error(problem);
}

for (const field of [serverAddress, serverToken]) {
  field.addEventListener('input', () => {
    setScanConnection(false, 'Bấm Lưu và kiểm tra kết nối để dùng cấu hình mới.');
  });
}

function queuedScanHeaders() {
  return queuedScanToken ? {Authorization: 'Bearer ' + queuedScanToken} : {};
}

function parseScannerAddress(value) {
  const raw = value.trim();
  if (!raw) return null;
  const scheme = /^127\.0\.0\.1(?::\d+)?\/?$/.test(raw) ? 'http://' : 'https://';
  let url;
  try {
    url = new URL(/^[a-z][a-z\d+.-]*:\/\//i.test(raw) ? raw : scheme + raw);
  } catch {
    throw new Error('Tên miền hoặc địa chỉ máy chủ không hợp lệ.');
  }
  if (/[\\\s]/.test(raw) || url.username || url.password || url.pathname !== '/' ||
      url.search || url.hash || (url.protocol !== 'https:' &&
      !(url.protocol === 'http:' && url.hostname === '127.0.0.1'))) {
    throw new Error('Chỉ nhập tên miền hoặc địa chỉ HTTPS của máy chủ, không kèm đường dẫn.');
  }
  return url;
}

saveServer.addEventListener('click', async () => {
  saveServer.disabled = serverAddress.disabled = serverToken.disabled = true;
  try {
    if (busy) throw new Error('Hãy dừng lượt đang chạy trước khi đổi máy chủ.');
    const url = parseScannerAddress(serverAddress.value);
    const enteredToken = serverToken.value.trim();
    setScanConnection(false, 'Đang kiểm tra kết nối máy chủ…');
    if (url?.protocol === 'https:' && !await chrome.permissions.request({origins: [url.origin + '/*']})) {
      throw new Error('Chưa cấp quyền kết nối máy chủ cho tiện ích.');
    }
    const origin = url?.origin || '';
    const reusedToken = origin !== queuedScanOrigin && enteredToken === queuedScanToken;
    const token = origin && !reusedToken ? enteredToken : '';
    const changed = origin !== queuedScanOrigin || token !== queuedScanToken;
    loadScanSettings({queuedScanOrigin: origin, queuedScanToken: token});
    if (changed) await chrome.storage.local.remove('autoScan');
    await chrome.storage.local.set({queuedScanOrigin, queuedScanToken});
    document.dispatchEvent(new Event('scan-server-saved'));
    await requireScanServer();
    document.getElementById('server-settings').open = false;
  } catch (error) {
    serverStatus.textContent = error.message;
  } finally {
    saveServer.disabled = serverAddress.disabled = serverToken.disabled = false;
  }
});

autoScanButton.addEventListener('click', async () => {
  try {
    await ready;
    if (busy) throw new Error('Hãy dừng lượt đang chạy trước.');
    await requireScanServer();
    const source = await resolveZaloSource();
    const fields = ['category', 'chat-limit', 'repeat-mode', 'reverse-matching', 'repeat-minutes'];
    const options = Object.fromEntries(fields.flatMap(id => {
      const field = document.getElementById(id);
      return field ? [[id, field.value]] : [];
    }));
    const skipGroups = document.querySelector('input[id*="skip-group"]')?.checked || false;
    if (options.category === 'current' || !(+options['repeat-minutes'] >= 1 && +options['repeat-minutes'] <= 1440) ||
        !(+options['chat-limit'] >= 1 && +options['chat-limit'] <= 100)) {
      throw new Error('Chọn mục Ưu tiên hoặc Khác và nhập số chat, số phút chờ hợp lệ.');
    }
    const autoScan = {sourceTabId: source.id, options, skipGroups};
    await chrome.storage.session.remove('autoScanRuntime');
    await chrome.storage.local.set({autoScan});
    showAutoScanState(autoScan);
  } catch (error) {
    autoScanStatus.textContent = error.message;
  }
});

async function disableAutoScan() {
  try {
    await chrome.storage.local.remove('autoScan');
    showAutoScanState();
  } catch (error) {
    autoScanStatus.textContent = error.message;
  }
}

disableAutoScanButton.addEventListener('click', disableAutoScan);

document.addEventListener('DOMContentLoaded', async () => {
  await scanSettingsReady;
  if (queuedScanOrigin && queuedScanToken) document.getElementById('server-settings').open = false;
  const settings = await chrome.storage.local.get(['autoScan', 'markerWaitSeconds', 'photoWaitSeconds']);
  for (const [id, key, fallback] of [
    ['marker-wait-seconds', 'markerWaitSeconds', 25],
    ['photo-wait-seconds', 'photoWaitSeconds', 3]
  ]) {
    const input = document.getElementById(id);
    input.value = settings[key] ?? fallback;
    input.addEventListener('change', () => {
      if (!input.reportValidity()) return;
      void chrome.storage.local.set({[key]: input.valueAsNumber}).catch(error => { serverStatus.textContent = error.message; });
    });
  }
  scheduledRunner = new URLSearchParams(location.search).has('auto');
  ({autoScanRuntime} = await chrome.storage.session.get('autoScanRuntime'));
  scanMode.disabled = scheduledRunner;
  scanMode.addEventListener('change', updateScanMode);
  function applySchedule(config) {
    for (const [id, value] of Object.entries(config.options)) document.getElementById(id).value = value;
    document.getElementById('skip-groups').checked = config.skipGroups;
  }
  if (settings.autoScan) applySchedule(settings.autoScan);
  showAutoScanState(settings.autoScan);
  let runningTick = false;
  async function runDueSchedule() {
    if (!scheduledRunner || runningTick || busy) return;
    runningTick = true;
    try {
      await ready;
      const {autoScan} = await chrome.storage.local.get('autoScan');
      const {autoScanRuntime: runtime} = await chrome.storage.session.get('autoScanRuntime');
      if (!autoScan || runtime?.nextAt > Date.now()) return;
      let message = 'Đang chờ một thao tác khác trên Zalo.';
      let delay = 60000;
      try {
        await requireScanServer();
        applySchedule(autoScan);
        updateScanMode();
        await chrome.storage.session.set({autoScanRuntime: {message: 'Đang chạy lượt quét Zalo…'}});
        if (await runScheduledScan()) {
          delay = Number(autoScan.options['repeat-minutes']) * 60000;
          message = 'Lượt quét vừa kết thúc.';
        }
      } catch (error) {
        message = error.message;
      }
      if (!(await chrome.storage.local.get('autoScan')).autoScan) return;
      const nextAt = Date.now() + delay;
      await chrome.storage.session.set({autoScanRuntime: {message, nextAt}});
      await chrome.alarms.create('zalo-scan-due', {when: nextAt});
    } finally {
      runningTick = false;
    }
  }
  function wakeScheduler() {
    void runDueSchedule().catch(error => { autoScanStatus.textContent = error.message; });
  }
  if (scheduledRunner) {
    chrome.runtime.onMessage.addListener(message => {
      if (message?.type === 'zalo-auto-scan-tick') wakeScheduler();
    });
  }
  async function refreshConnection() {
    if (busy || saveServer.disabled) return;
    await requireScanServer().catch(() => {});
  }
  chrome.storage.onChanged.addListener(async (changes, area) => {
    if (area === 'session' && changes.autoScanRuntime) {
      autoScanRuntime = changes.autoScanRuntime.newValue;
      renderAutoScanStatus();
    }
    if (area !== 'local') return;
    if (changes.autoScan) showAutoScanState(changes.autoScan.newValue);
    if (!(changes.queuedScanOrigin || changes.queuedScanToken)) return;
    const settings = await chrome.storage.local.get(['queuedScanOrigin', 'queuedScanToken']);
    if ((settings.queuedScanOrigin || '') === queuedScanOrigin && (settings.queuedScanToken || '') === queuedScanToken) return;
    setScanConnection(false, 'Đã đổi cấu hình máy chủ. Đang kiểm tra lại…');
    loadScanSettings(settings);
    document.dispatchEvent(new Event('scan-server-saved'));
    void refreshConnection();
  });
  if (scheduledRunner) wakeScheduler();
  else {
    void refreshConnection();
    setInterval(() => void refreshConnection(), 30000);
  }
}, {once: true});

function scanStore(mode, operation) {
  scanDb ??= new Promise((resolve, reject) => {
    const request = indexedDB.open('zalo-queued-scan', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('photos');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  return scanDb.then(db => new Promise((resolve, reject) => {
    const tx = db.transaction('photos', mode);
    const request = operation(tx.objectStore('photos'));
    tx.oncomplete = () => resolve(request.result);
    tx.onabort = () => reject(tx.error);
  }));
}

function mightHaveReferral(text, confidence) {
  const normalized = text.normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/gi, 'd');
  return !text.trim() || confidence < 70 ||
    /\b(?:ma\s*(?:gioi\s*thieu|gt|sale|uu\s*dai)|nguoi\s*gioi\s*thieu|referral|referrer|invite\s*code|sale\s*code)\b/i.test(normalized) ||
    /\b(?=[A-Z0-9-]{4,20}\b)(?=[A-Z0-9-]*\d)[A-Z0-9]+(?:-[A-Z0-9]+)*\b/i.test(normalized);
}

function localReferralCodes(text) {
  const labelled = new Set();
  const candidates = new Set();
  const label = /\b(?:thong tin nguoi gioi thieu|nguoi gioi thieu(?: cua toi)?|ma gioi thieu|ma gt|ma sale|referral code|referrer|invite code)\b/i;
  for (const rawLine of text.split(/\r?\n/)) {
    const clean = rawLine.replace(/https?:\/\/\S+|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b/gi, ' ')
      .normalize('NFD').replace(/\p{M}/gu, '').replace(/đ/gi, 'd').replace(/[–—]/g, '-');
    const referral = clean.match(label);
    if (!referral && /\b(?:so tai khoan|so the|cccd|cmnd|ma giao dich|ma xac thuc|otp)\b/i.test(clean)) continue;
    const value = referral ? clean.slice(referral.index + referral[0].length).replace(/^\s*\(NEU CO\)/i, '') : clean;
    const compact = value.replace(/\b0\d{2,3}(?:[ .-]+\d{2,4}){2,3}\b/g, token => {
      const digits = token.replace(/\D/g, '');
      return digits.length === 10 ? digits : token;
    });
    for (const token of compact.toUpperCase().match(/\b[A-Z0-9]+(?:-[A-Z0-9]+)*\b/g) || []) {
      if (token.length >= 4 && token.length <= 20 && /\d/.test(token) && !/^(?:\d+[CK]|T\d{1,2})$/.test(token)) {
        (referral ? labelled : candidates).add(token);
      }
    }
    const letters = value.trim().match(/^[:\s]*([A-Z]{6,20})\s*$/)?.[1];
    if (referral && letters) labelled.add(letters);
  }
  return [...new Set([...labelled, ...candidates])].slice(0, 20);
}

async function readLocalPhoto(blob) {
  if (!globalThis.Tesseract) throw new Error('Chưa đóng gói bộ OCR Chrome. Xem REFACTOR_ZALO.md.');
  localOcr ??= Tesseract.createWorker('vie+eng', 1, {
    workerPath: chrome.runtime.getURL('vendor/worker.min.js'),
    corePath: chrome.runtime.getURL('vendor'),
    langPath: chrome.runtime.getURL('vendor'),
    workerBlobURL: false,
    gzip: false
  }).catch(error => { localOcr = null; throw error; });
  const worker = await localOcr;
  const {data} = await worker.recognize(blob);
  const selected = mightHaveReferral(data.text, data.confidence);
  return {selected, codes: selected ? localReferralCodes(data.text) : []};
}

async function scanQueuedPhotos(run, batch, output, signal) {
  await scanSettingsReady;
  if (!scanServerConnected || scanSettingsEdited()) throw new Error('Máy chủ quét ảnh chưa được xác thực.');
  if (typeof monitorScanBatch === 'function') monitorScanBatch(batch.scanBatch);
  const origin = queuedScanOrigin;
  const token = queuedScanToken;
  const url = origin + '/api/scan-batches/' + encodeURIComponent(batch.scanBatch);
  const summary = {added: 0, duplicates: 0, blank: 0, failures: 0, firstError: '', day: ''};
  const headers = queuedScanHeaders();
  async function requestBatch(options) {
    if (!scanServerConnected || origin !== queuedScanOrigin || token !== queuedScanToken) {
      throw new Error('Kết nối máy chủ đã thay đổi. Hãy kiểm tra lại trước khi gửi ảnh.');
    }
    let response;
    try {
      response = await fetch(url, {headers, signal, credentials: 'omit', redirect: 'error', ...options});
    } catch (error) {
      if (!signal?.aborted && origin === queuedScanOrigin && token === queuedScanToken) {
        setScanConnection(false, 'Mất kết nối máy chủ quét ảnh. Đang chờ kết nối lại.');
        throw new Error('Mất kết nối máy chủ quét ảnh.');
      }
      throw error;
    }
    if ((response.status === 401 || response.status === 403) && origin === queuedScanOrigin && token === queuedScanToken) {
      setScanConnection(false, 'Máy chủ từ chối mã kết nối. Hãy kiểm tra lại mã.');
    }
    return response;
  }
  const response = await requestBatch({cache: 'no-store'});
  if (!response.ok) throw new Error('Không đọc được trạng thái lượt trên server.');
  const sourceIds = new Set(batch.photos.map(photo => photo.id));
  const received = new Set((await response.json()).photos.map(photo => photo.source_id).filter(id => sourceIds.has(id)));
  const keyFor = photo => [origin, batch.scanBatch, photo.id];
  const selected = new Set(received);
  let filtered = 0;
  let chunk = [], size = 0;
  const progress = () => 'Đã lọc ' + filtered + '/' + batch.photos.length +
    ' · Chọn ' + selected.size + ' ảnh · Đã tải ' + received.size + '/' + selected.size;
  let nextReport = 0;
  async function report(phase, force = false) {
    if (origin !== queuedScanOrigin || token !== queuedScanToken) return;
    if (!force && Date.now() < nextReport) return;
    nextReport = Date.now() + 3000;
    try {
      await fetch(url + '/progress', {
        method: 'POST', headers: {...headers, 'Content-Type': 'application/json'},
        body: JSON.stringify({phase, total: batch.photos.length, filtered, selected: selected.size}),
        credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(3000)
      });
    } catch (error) {
      console.warn('Không gửi được tiến độ lượt quét:', error.message);
    }
  }

  async function flush() {
    if (!chunk.length) return;
    await report('uploading', true);
    const form = new FormData();
    form.set('manifest', JSON.stringify(chunk.map(entry => entry.metadata)));
    chunk.forEach((entry, index) => form.set('image_' + index, entry.blob, 'zalo-image'));
    const result = await requestBatch({method: 'POST', body: form});
    if (!result.ok) throw new Error('Server chưa nhận được gói ảnh (' + result.status + ').');
    const rows = new Map((await result.json()).photos.map(photo => [photo.source_id, photo]));
    for (const entry of chunk) {
      const id = entry.metadata.zalo_photo_id;
      const row = rows.get(id);
      if (row?.status === 202) {
        received.add(id);
        summary.added++;
        await scanStore('readwrite', store => store.delete(entry.key));
      } else {
        summary.failures++;
        summary.firstError ||= row?.error || 'Server chưa xác nhận ảnh.';
        // A thumbnail or another rejected file must be reacquired from Zalo on retry.
        if (row && row.status < 500) await scanStore('readwrite', store => store.delete(entry.key));
      }
    }
    if (typeof inspectScanBatch === 'function') void inspectScanBatch();
    output.textContent = progress();
    chunk = [];
    size = 0;
  }

  await report('filtering', true);
  try {
    for (const [index, photo] of batch.photos.entries()) {
      if (signal?.aborted) break;
      await report('filtering');
      summary.day = [summary.day, photo.sent.slice(0, 10)].sort().at(-1);
      const key = keyFor(photo);
      if (received.has(photo.id)) {
        summary.duplicates++;
        filtered++;
        await scanStore('readwrite', store => store.delete(key));
        continue;
      }
      let entry = await scanStore('readonly', store => store.get(key));
      if (entry?.skipped) {
        filtered++;
        continue;
      }
      output.textContent = 'Đang lọc ảnh ' + (index + 1) + ' · ' + progress();
      if (!entry) {
        try {
          let blob;
          try {
            blob = await (await fetch(await readPhotoData(photo, signal))).blob();
            const bitmap = await createImageBitmap(blob);
            if (Math.max(bitmap.width, bitmap.height) <= 320) blob = null;
            bitmap.close();
          } catch (error) {
            if (signal?.aborted) throw error;
            blob = null;
          }
          if (!blob) {
            const full = await runInZalo(readZaloViewerPhoto, [photo.id, run.id]);
            if (full.viewerBlocked) throw new Error('Chưa đóng được trình xem ảnh Zalo.');
            const data = full.dataUrl || await readPhotoData(full, signal);
            blob = await (await fetch(data)).blob();
          }
          const local = await readLocalPhoto(blob);
          if (!local.selected) {
            await scanStore('readwrite', store => store.put({skipped: true}, key));
            filtered++;
            continue;
          }
          entry = {key, blob, metadata: {
            sender: batch.isGroup ? photo.senderName || 'Người gửi ' + photo.senderId : batch.sender,
            conversation: batch.conversation, sent_at: photo.sent, zalo_photo_id: photo.id,
            closing_marker: batch.closingMarker,
            reverse_lookup: batch.reverseLookup ? 'true' : '',
            reverse_matching: batch.reverseLookup || 'strict',
            ocr_candidates: JSON.stringify(local.codes)
          }};
          await scanStore('readwrite', store => store.put(entry, key));
        } catch (error) {
          if (signal?.aborted) break;
          summary.failures++;
          summary.firstError ||= error.message;
          continue;
        }
      }
      filtered++;
      selected.add(photo.id);
      if (chunk.length >= 5 || (chunk.length && size + entry.blob.size > 20 * 1024 * 1024)) await flush();
      chunk.push(entry);
      size += entry.blob.size;
    }
    if (!signal?.aborted) await flush();
  } catch (error) {
    await report('interrupted', true);
    throw error;
  }
  await report(signal?.aborted || summary.failures ? 'interrupted' : 'submitted', true);
  summary.progress = progress();
  if (!summary.failures && !signal?.aborted) {
    await scanStore('readwrite', store => {
      const request = store.openKeyCursor(IDBKeyRange.bound(
        [origin, batch.scanBatch], [origin, batch.scanBatch, []]
      ));
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) return;
        store.delete(cursor.primaryKey);
        cursor.continue();
      };
      return request;
    });
  }
  return summary;
}
