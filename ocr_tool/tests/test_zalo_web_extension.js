// Chạy bằng node tests/test_zalo_web_extension.js từ thư mục ocr_tool.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function storageArea() {
  const data = {};
  return {
    async get(keys) {
      const names = typeof keys === 'string' ? [keys] : keys;
      return Object.fromEntries(names.filter(name => name in data).map(name => [name, data[name]]));
    },
    async set(values) { Object.assign(data, structuredClone(values)); },
    async remove(keys) {
      for (const key of Array.isArray(keys) ? keys : [keys]) delete data[key];
    }
  };
}

async function testSidePanelActionKeepsSource() {
  const session = storageArea();
  const opened = [];
  let clicked, removed;
  const chrome = {
    storage: {session, onChanged: {addListener() {}}},
    runtime: {getURL: name => name, onStartup: {addListener() {}}, onInstalled: {addListener() {}}},
    alarms: {onAlarm: {addListener() {}}},
    action: {onClicked: {addListener(fn) { clicked = fn; }}},
    sidePanel: {async open(options) { opened.push(options.windowId); }},
    windows: {onRemoved: {addListener(fn) { removed = fn; }}}
  };
  const context = vm.createContext({chrome, console});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/background.js'), 'utf8'), context);
  clicked({id: 7, windowId: 3, url: 'https://chat.zalo.me/'});
  clicked({id: 8, windowId: 3, url: 'http://127.0.0.1:5000/nhan-anh'});
  assert.deepEqual(opened, [3, 3], 'Open the panel for the browser window, independent of tab');
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'].tabId, 7);
  removed(3);
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'], undefined);
}

async function testStoppingScheduleWhileRunnerOpensClosesRunner() {
  const local = storageArea();
  const session = storageArea();
  await local.set({autoScan: {sourceTabId: 7}, queuedScanOrigin: 'https://ocr.example.test', queuedScanToken: 'test'});
  const tabs = [{id: 7, windowId: 3, url: 'https://chat.zalo.me/'}];
  let finishOpening;
  const opening = new Promise(resolve => { finishOpening = resolve; });
  const removed = [];
  let storageChanged;
  const context = vm.createContext({console, chrome: {
    storage: {local, session, onChanged: {addListener(fn) { storageChanged = fn; }}},
    runtime: {getURL: path => path, onStartup: {addListener() {}}, onInstalled: {addListener() {}}},
    alarms: {onAlarm: {addListener() {}}, async get() {}, async clear() {}, async create() {}},
    action: {onClicked: {addListener() {}}}, windows: {onRemoved: {addListener() {}}},
    tabs: {async query() { return tabs.slice(); }, async create(options) {
      await opening;
      tabs.push({id: 8, url: options.url});
    }, async remove(id) { removed.push(id); }}
  }});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/background.js'), 'utf8'), context);
  const starts = context.updateAutoRunner();
  await new Promise(resolve => setImmediate(resolve));
  await local.remove('autoScan');
  storageChanged({autoScan: {oldValue: {sourceTabId: 7}}}, 'local');
  finishOpening();
  await starts;
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(removed, [8], 'Recheck a stop request received while opening the runner tab');
}

async function testSourceBindingAndErrorLog() {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      value: '', disabled: false, hidden: false, textContent: '', listeners: {},
      addEventListener(type, fn) { this.listeners[type] = fn; },
      replaceChildren(...children) { this.children = children; this.value = ''; },
      removeAttribute() {}, setAttribute() {},
      add(option) {
        if (!this.children.length) this.value = option.value;
        this.children.push(option);
      }
    });
    return elements.get(id);
  }
  const document = {
    getElementById: element,
    addEventListener() {}, dispatchEvent() {},
    createElement() { return {textContent: ''}; },
    querySelector() { return null; }
  };
  const session = storageArea();
  await session.set({'scannerSource:3': {tabId: 7}});
  const local = storageArea();
  const sourceReads = [];
  const blobReads = [];
  const openedChats = [];
  const sendAttempts = [];
  const sentMarkers = new Map();
  const batchSteps = [];
  const openFailures = new Map();
  let failBatchPhoto = true;
  let includeSecondPhoto = false;
  let secondPhotoAttempts = 0;
  let uncertainMarker = false;
  let privateMarkerMissing = false;
  let returnThumbnail = false;
  let viewerReads = 0;
  let openedOcrTabs = 0;
  let stopDuringOcr = false;
  let currentGroup = false;
  let groupTimeout = false;
  let groupPostTimeout = false;
  let ocrGate;
  let zaloLockAvailable = true;
  const repeatTimers = new Map();
  let nextTimerId = 0;
  const groupUploads = [];
  const reverseUploads = [];
  const removedTabs = [];
  const windowChanges = [];
  let sourceWindow = {id: 3, state: 'normal', focused: false};
  let listRequest;
  let onStorageChange;
  const chrome = {
    storage: {session, local, onChanged: {addListener(fn) { onStorageChange = fn; }}},
    windows: {
      async getCurrent() { return {id: 3}; },
      async get(id) { assert.equal(id, 3); return {...sourceWindow}; },
      async update(id, changes) {
        assert.equal(id, 3);
        windowChanges.push(changes);
        sourceWindow = {...sourceWindow, ...changes};
        return {...sourceWindow};
      }
    },
    tabs: {
      async query() { throw new Error('Must not read the active extension window as Zalo'); },
      async get(id) {
        sourceReads.push(id);
        return {id, windowId: 3, url: id === 99 ? 'http://127.0.0.1:5000/nhan-anh' : 'https://chat.zalo.me/',
          status: 'complete'};
      },
      async update(id) { return {id, windowId: 3}; },
      async create() { openedOcrTabs++; return {id: 99}; },
      async remove(id) { removedTabs.push(id); }
    },
    scripting: {
      async executeScript(options) {
        if (options.func.name === 'readChatList') {
          listRequest = Array.from(options.args).slice(0, 3);
          if (options.args[0] === 'current' && currentGroup) {
            return [{result: options.args[2] ? {chats: [], skippedGroups: 1}
              : {chats: [{id: 'g92', name: 'Nhóm kiểm thử'}]}}];
          }
          if (options.args[0] === 'current') return [{result: {chats: [{id: '93', name: 'Chat B'}]}}];
          return [{result: {chats: [{id: '91', name: 'Chat A'}, {id: '93', name: 'Chat B'}], skippedGroups: 1}}];
        }
        if (options.func.name === 'openListedChat') {
          const {id} = options.args[0];
          openedChats.push(id);
          const failures = openFailures.get(id);
          if (failures) {
            openFailures.set(id, failures - 1);
            return [{result: {error: 'Không xác nhận được chat đã mở và tải tin nhắn.'}}];
          }
          return [{result: {opened: true}}];
        }
        if (options.func.name === 'sendScanMarker') {
          sendAttempts.push(Array.from(options.args));
          batchSteps.push('send:' + options.args[0]);
          if (options.args[1].startsWith('#OCR-')) sentMarkers.set(options.args[0], options.args[1]);
          if (uncertainMarker) {
            uncertainMarker = false;
            return [{result: {uncertain: 'Chưa xác nhận được mốc.'}}];
          }
          return [{result: {sent: true}}];
        }
        if (options.func.name === 'readChat' && options.args[3]) {
          const checking = options.args[3].checkPhotos;
          batchSteps.push((checking ? 'check:' : 'read:') + options.args[2]);
          if (options.args[2] === 'g92') {
            if (!checking) assert.equal(options.args[3].newMarker, sentMarkers.get('g92'));
            const markerTimedOut = checking ? groupTimeout : groupPostTimeout;
            return [{result: {isGroup: true, baseline: markerTimedOut, markerTimedOut,
              conversation: 'Nhóm kiểm thử', tailId: 'tail-g92',
              photos: ['42', '43'].map(senderId => ({id: 'photo-group-' + senderId, senderId,
                senderName: senderId === '42' ? 'Minh An' : undefined,
                sent: '2026-11-04T11:00', url: 'https://example.zdn.vn/photo.jpg'}))}}];
          }
          if (options.args[2] === '91') {
            if (checking) assert.equal(options.args[3].newMarker, undefined);
            else assert.equal(options.args[3].newMarker, sentMarkers.get('91'));
            const photo = {id: 'photo-91', url: 'https://example.zdn.vn/photo.jpg', sent: '2026-11-04T11:00'};
            return [{result: {
              markers: ['#OCR-000000000001'], tailId: 'tail-91',
              conversation: checking ? 'Nguyễn Mạnh' : undefined,
              photos: includeSecondPhoto ? [photo, {...photo, id: 'photo-extra'}] : [photo]
            }}];
          }
          assert.equal(checking, true);
          return [{result: {baseline: privateMarkerMissing, tailId: 'tail-93',
            photos: privateMarkerMissing ? [{id: 'photo-93'}] : []}}];
        }
        if (options.func.name === 'readZaloBlob') {
          assert.equal(options.target.tabId, 7, 'Read a blob in its original Zalo tab');
          assert.equal(options.world, 'MAIN');
          const [url] = options.args;
          const page = vm.createContext({
            URL, AbortSignal, FileReader, url,
            location: {origin: 'https://chat.zalo.me'},
            fetch: async address => {
              blobReads.push(address);
              return {ok: true, blob: async () => ({size: 4})};
            }
          });
          const result = await vm.runInContext('(' + options.func.toString() + ')(url)', page);
          return [{result}];
        }
        if (options.func.name === 'readZaloViewerPhoto') {
          viewerReads++;
          assert.equal(options.args[0], 'photo-91');
          return [{result: {dataUrl: 'data:image/png;base64,HD'}}];
        }
        return [{result: {photos: [], isGroup: false, markerTimes: ['old', 'new']}}];
      }
    }
  };
  async function uploadPhoto(form, signal) {
    const photo = {id: form.get('zalo_photo_id'), reverseLookup: form.get('reverse_matching'),
      closingMarker: form.get('closing_marker'), conversation: form.get('conversation')};
    const sender = form.get('sender');
    const image = form.get('image');
    if (photo.reverseLookup) reverseUploads.push(photo.reverseLookup);
    if (photo.id.startsWith('photo-group-')) {
      groupUploads.push([photo.id, sender, photo.conversation]);
      return {id: 42, code: 'K380'};
    }
    if (photo.id === 'photo-extra') {
      secondPhotoAttempts++;
      batchSteps.push('ocr:extra');
      return secondPhotoAttempts === 1 ? {error: 'Tải ảnh chậm'} : {id: 2, code: 'K380'};
    }
    if (photo.id === 'photo-91') {
      assert.equal(photo.closingMarker, sentMarkers.get('91'));
      if (ocrGate) {
        const gate = ocrGate;
        ocrGate = null;
        await gate;
      }
      if (returnThumbnail) {
        returnThumbnail = false;
        return {thumbnail: true, error: '225 × 300 px'};
      }
      if (viewerReads && !stopDuringOcr) assert.equal(await image.text(), 'data:image/png;base64,HD');
      batchSteps.push('ocr:91');
      if (stopDuringOcr) {
        element('stop-batch').listeners.click();
        assert.equal(signal.aborted, true);
        return {error: 'Đã dừng OCR'};
      }
      if (!failBatchPhoto) return {id: 1, code: 'K380'};
    }
    return {error: 'OCR đang lỗi thử nghiệm'};
  }
  class FileReader {
    readAsDataURL() {
      this.result = 'data:image/png;base64,AAAA';
      this.onload();
    }
  }
  async function mountPanel(queued = false) {
    elements.clear();
    element('scan').disabled = true;
    element('preview').querySelectorAll = () =>
      ['sender', 'conversation', 'older', 'newer', 'group-sender'].map(element);
    element('reverse-matching').value = 'strict';
    element('batch').querySelectorAll = () =>
      ['category', 'chat-limit', 'skip-groups', 'reverse-matching', 'repeat-mode', 'repeat-minutes',
        'generated-marker']
        .map(element);
    element('batch').reset = () => { element('generated-marker').value = ''; };
    const panel = vm.createContext({
      chrome, document, URL, AbortSignal, AbortController, FileReader, crypto: require('node:crypto').webcrypto,
      navigator: {locks: {request: async (name, options, fn) => fn(zaloLockAvailable ? {name} : null)}},
      setTimeout(fn, delay) {
        if (delay < 60000) return fn();
        const id = ++nextTimerId;
        repeatTimers.set(id, {fn, delay});
        return id;
      },
      clearTimeout: id => repeatTimers.delete(id),
      Option: function (text, value) { Object.assign(this, {text, value}); },
      FormData,
      fetch: async (address, options) => {
        const url = String(address);
        if (url.startsWith('data:')) return {blob: async () => new Blob([url], {type: 'image/png'})};
        if (url === 'http://127.0.0.1:5000/api/nhan-anh') {
          assert.equal(options.method, 'POST');
          assert.equal(options.headers['X-Zalo-OCR-Extension'], '1');
          assert.ok(options.signal instanceof AbortSignal);
          const result = await uploadPhoto(options.body, options.signal);
          return {ok: !result.error, json: async () => result};
        }
        return {
          ok: true, json: async () => ({
            scan_batch: true, thumbnail_guard: true, reverse_lookup: true, reverse_soft_matching: true,
            extension_upload: true
          }),
          blob: async () => ({size: 4})
        };
      },
      console
    });
    for (const script of queued ? ['batch.js', 'queued_scan.js', 'popup.js'] : ['batch.js', 'popup.js']) {
      vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension', script), 'utf8'), panel);
    }
    await vm.runInContext('ready', panel);
    return panel;
  }
  let context = await mountPanel();
  await context.readCurrentChat('old', 'new');
  assert.equal(sourceReads[0], 7, 'Keep the original Zalo tab after focus changes');
  await assert.rejects(context.readPhotoData({url: 'blob:https://other.example/private-token'}), /blob:/);
  assert.equal(blobReads.length, 0, 'Reject blob links outside Zalo without fetching');
  element('sender').value = 'Triển';
  element('conversation').value = 'App Thắng';
  element('older').value = 'old';
  element('newer').value = 'new';
  context.saveDraft();
  context.photo = {
    id: '1793780226398.42.g91', senderId: '42',
    sent: '2026-11-04T11:00', url: 'blob:https://chat.zalo.me/test-photo'
  };
  vm.runInContext("preview = {photos: [photo], isGroup: true, markerTimes: ['old', 'new']}; showSenderOptions('42'); renderPreview();", context);
  context.setResultDay('2026-11-04');
  context.log('Đã xem trước lượt nhóm.');
  context = await mountPanel();
  assert.equal(element('sender').value, 'Triển');
  assert.equal(element('group-sender').value, '42');
  assert.equal(element('scan').disabled, false, 'Restore the preview when reopening the panel');
  assert.equal(vm.runInContext('selectedPhotos().length', context), 1);
  assert.match(element('results-link').href, /day=2026-11-04$/);
  assert.ok(element('log').children.some(item => item.textContent.includes('Đã xem trước lượt nhóm')));
  vm.runInContext('busy = true', context);
  await element('clear-draft').listeners.click();
  assert.equal(element('sender').value, 'Triển', 'Keep the draft while a scan is active');
  onStorageChange({'scannerSource:3': {newValue: {tabId: 8}}}, 'session');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(vm.runInContext('sourceTabId', context), 7, 'A running scan must keep its source');
  element('scan-mode').value = 'auto';
  onStorageChange({'scannerScheduleState:3': {newValue: {logEntries: [{time: '15:16', message: 'Chat đã chọn: ctv 3'}],
    errorEntries: [{time: '15:16', name: 'ctv 3', reason: 'Không mở được chat'}]}}}, 'session');
  assert.match(element('log').children[0].textContent, /ctv 3/);
  assert.match(element('error-log').children[0].textContent, /Không mở được chat/);
  element('scan-mode').value = 'once';
  context.refreshScanLogs();
  assert.ok(element('log').children.some(item => item.textContent.includes('Đã xem trước lượt nhóm')));
  vm.runInContext('busy = false', context);
  await element('scan').listeners.click();
  assert.deepEqual(blobReads, ['blob:https://chat.zalo.me/test-photo']);
  assert.match(element('status').textContent, /1 ảnh lỗi/);
  assert.match(element('status').textContent, /OCR đang lỗi thử nghiệm/);
  assert.ok(element('log').children.some(item => item.textContent.includes('OCR đang lỗi thử nghiệm')));
  const saved = (await session.get('scannerState:3'))['scannerState:3'];
  assert.equal(saved.interrupted, false);
  assert.ok(saved.logEntries.length > 0);
  await local.set({'scannerDraft:8': {sender: 'Another tab'}});
  await element('clear-draft').listeners.click();
  assert.equal(element('sender').value, '');
  assert.equal(element('older').value, '');
  assert.equal(element('group-sender').children.length, 0);
  assert.equal(element('scan').disabled, true);
  assert.equal(element('log').children.length, 0);
  assert.equal(element('error-log').children.length, 0);
  assert.equal(element('error-log-empty').hidden, false);
  assert.equal((await session.get('scannerState:3'))['scannerState:3'], undefined);
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'].tabId, 7);
  assert.equal((await local.get('scannerDraft:8'))['scannerDraft:8'].sender, 'Another tab');
  context = await mountPanel();
  assert.equal(element('sender').value, '');
  assert.equal(element('scan').disabled, true);
  assert.equal(element('log').children.length, 0);
  element('category').value = 'Khác';
  element('chat-limit').valueAsNumber = 3;
  element('skip-groups').checked = true;
  await local.set({'scannerBoundary:91': {pending: '#OCR-000000000002'}});
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(listRequest, ['Khác', 3, true]);
  assert.deepEqual(openedChats, ['91', '93', '91']);
  assert.deepEqual(batchSteps, ['check:91', 'send:91', 'read:91', 'ocr:91', 'check:93', 'read:91', 'ocr:91', 'send:91']);
  assert.equal(sendAttempts[0][2], 'tail-91');
  const date = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Ho_Chi_Minh', day: '2-digit', month: '2-digit', year: '2-digit'
  }).format(new Date()).replaceAll('/', '');
  assert.match(sendAttempts[0][1], new RegExp('^#OCR-' + date + '-NGUYENMANH-[A-Z0-9]{2}$'));
  assert.equal(sendAttempts[1][1], '#OCRERROR{' + sendAttempts[0][1] + '}');
  assert.match(element('batch-status').textContent, /0\/2 chat đã xử lý · 1 chat không có ảnh · 1 chat bỏ qua/);
  assert.match(element('batch-status').textContent, /1 ảnh lỗi/);
  assert.ok(element('log').children.some(item => /Thử lại vẫn lỗi.*Còn ảnh lỗi/.test(item.textContent)));
  const recordedError = element('error-log').children[0].textContent;
  assert.match(recordedError, /Chat A\nThử lại vẫn lỗi/);
  assert.ok(recordedError.includes(sendAttempts[1][1] + ' · Đã gửi'));
  assert.equal(element('error-log-empty').hidden, true);
  assert.deepEqual(Array.from((await local.get('scannerBoundary:91'))['scannerBoundary:91'].invalid), [sendAttempts[0][1]]);
  assert.equal((await local.get('scannerBoundary:93'))['scannerBoundary:93'], undefined);
  failBatchPhoto = false;
  returnThumbnail = true;
  const tabsBeforeRecovery = openedOcrTabs;
  const stepsBeforeRecovery = batchSteps.length;
  element('chat-limit').valueAsNumber = 1;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(batchSteps.slice(stepsBeforeRecovery, stepsBeforeRecovery + 4), ['check:91', 'send:91', 'read:91', 'ocr:91']);
  assert.equal(openedOcrTabs - tabsBeforeRecovery, 0, 'Thumbnail fallback stays in the existing Zalo tab');
  assert.equal(viewerReads, 1);
  viewerReads = 0;
  assert.notEqual(sendAttempts[2][1], sendAttempts[0][1]);

  const openedCount = openedChats.length;
  element('category').value = 'current';
  element('category').listeners.change();
  assert.equal(element('chat-limit').disabled, true);
  privateMarkerMissing = true;
  const beforeMissingPrivateMarker = sendAttempts.length;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(listRequest, ['current', 1, true]);
  assert.equal(openedChats.length, openedCount);
  assert.equal(batchSteps.at(-1), 'check:93');
  assert.equal(sendAttempts.length, beforeMissingPrivateMarker);
  assert.equal((await local.get('scannerBoundary:93'))['scannerBoundary:93'], undefined);
  assert.match(element('batch-status').textContent, /Chat B — Chưa tìm thấy mốc #OCR cũ/);

  const sendCount = sendAttempts.length;
  await local.set({'scannerBoundary:91': {pending: '#OCR-000000000002'}});
  stopDuringOcr = true;
  element('category').value = 'Khác';
  element('category').listeners.change();
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(removedTabs, []);
  assert.equal(sendAttempts.length, sendCount + 1);
  assert.match(element('batch-status').textContent, /Đã dừng khẩn cấp/);

  currentGroup = true;
  element('category').value = 'current';
  element('skip-groups').checked = true;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(listRequest, ['current', 1, true]);
  assert.equal(sendAttempts.length, sendCount + 1, 'Never send a marker to a skipped group');
  assert.match(element('batch-status').textContent, /Đã bỏ qua 1 nhóm theo tùy chọn/);
  assert.equal(element('batch-status').className, '');

  stopDuringOcr = false;
  element('category').value = 'Khác';
  await element('batch').listeners.submit({preventDefault() {}, submitter: element('run-reverse')});
  assert.deepEqual(reverseUploads, ['strict']);
  assert.ok(element('log').children.some(item => item.textContent.includes('Đọc ngược')));
  element('reverse-matching').value = 'soft';
  await element('batch').listeners.submit({preventDefault() {}, submitter: element('run-reverse')});
  assert.deepEqual(reverseUploads, ['strict', 'soft']);

  includeSecondPhoto = true;
  privateMarkerMissing = false;
  const stepsBeforeRetry = batchSteps.length;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(batchSteps.slice(stepsBeforeRetry),
    ['check:91', 'send:91', 'read:91', 'ocr:91', 'ocr:extra', 'check:93', 'read:91', 'ocr:extra']);
  assert.equal(secondPhotoAttempts, 2);
  assert.match(element('batch-status').textContent, /2 ảnh có mã · 0 ảnh chưa có mã · 0 ảnh lỗi/);

  includeSecondPhoto = false;
  uncertainMarker = true;
  const beforeMarkerRetry = sendAttempts.length;
  await element('batch').listeners.submit({preventDefault() {}});
  const markerRetry = sendAttempts.slice(beforeMarkerRetry);
  assert.equal(markerRetry.length, 2);
  assert.equal(markerRetry[0][1], markerRetry[1][1], 'Reuse the same marker when the send was uncertain');
  assert.equal(markerRetry[1][3], true);

  openFailures.set('91', 2);
  openFailures.set('93', 1);
  const beforeOpenRetry = openedChats.length;
  const beforeSendRetry = sendAttempts.length;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(openedChats.slice(beforeOpenRetry), ['91', '93', '91', '93']);
  assert.equal(sendAttempts.length, beforeSendRetry);
  assert.match(element('batch-status').textContent, /1 chat không có ảnh/);
  assert.ok(element('log').children.some(item => /Chat A.*Thử lại vẫn lỗi.*Không xác nhận/.test(item.textContent)));
  const errorBeforeSend = element('error-log').children[0].textContent;
  assert.match(errorBeforeSend, /Chat A\nThử lại vẫn lỗi.*Không xác nhận.*\nChưa có mã #OCRERROR\./);
  context = await mountPanel();
  assert.equal(element('error-log').children[0].textContent, errorBeforeSend);
  assert.ok(element('error-log').children.some(item => item.textContent === recordedError));

  element('category').value = 'current';
  element('skip-groups').checked = false;
  groupTimeout = true;
  const beforeGroupTimeout = sendAttempts.length;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.equal(sendAttempts.length, beforeGroupTimeout);
  assert.equal(groupUploads.length, 0);
  assert.match(element('batch-status').textContent, /1 chat bỏ qua/);
  assert.match(element('error-log').children[0].textContent, /Nhóm kiểm thử\nTimeout sau 25 giây.*\nChưa có mã #OCRERROR/);

  groupTimeout = false;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.match(sentMarkers.get('g92'), new RegExp('^#OCR-' + date + '-MINHAN-[A-Z0-9]{2}$'));
  assert.deepEqual(groupUploads, [
    ['photo-group-42', 'Minh An', 'Nhóm kiểm thử'],
    ['photo-group-43', 'Người gửi 43', 'Nhóm kiểm thử']
  ]);
  groupPostTimeout = true;
  const beforePostTimeout = sendAttempts.length;
  await element('batch').listeners.submit({preventDefault() {}});
  const postTimeoutSends = sendAttempts.slice(beforePostTimeout);
  assert.equal(postTimeoutSends.length, 1, 'Do not send a notice if the old marker cannot be found again');
  assert.match(postTimeoutSends[0][1], /^#OCR-/);
  assert.match(element('batch-status').textContent, /Timeout sau 25 giây/);

  element('category').value = 'Khác';
  element('category').listeners.change();
  element('chat-limit').valueAsNumber = 5;
  element('repeat-minutes').valueAsNumber = 5;
  element('repeat-mode').value = 'reverse';
  element('reverse-matching').value = 'soft';
  const uploadsBeforeRepeat = reverseUploads.length;
  const tabsBeforeRepeat = openedOcrTabs;
  const chatsBeforeRepeat = openedChats.length;
  let finishOcr;
  ocrGate = new Promise(resolve => { finishOcr = resolve; });
  const repeating = element('batch').listeners.submit({preventDefault() {}, submitter: element('run-repeat')});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(listRequest, ['Khác', 5, false]);
  assert.equal(repeatTimers.size, 0, 'Do not start the interval while the current scan is still processing');
  finishOcr();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(openedChats.slice(chatsBeforeRepeat), ['91', '93']);
  const [firstTimer] = repeatTimers.values();
  assert.equal(firstTimer.delay, 300000);
  assert.equal(element('stop-batch').disabled, false);
  assert.equal(windowChanges.length, 0);
  sourceWindow.state = 'minimized';
  firstTimer.fn();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(openedChats.slice(chatsBeforeRepeat), ['91', '93', '91', '93']);
  assert.deepEqual(reverseUploads.slice(uploadsBeforeRepeat), ['soft', 'soft']);
  assert.deepEqual(windowChanges, [], 'Repeated scans never restore the minimized Zalo window');
  assert.equal(sourceWindow.state, 'minimized');
  assert.equal(openedOcrTabs, tabsBeforeRepeat, 'Repeated scans never open OCR tabs');
  assert.equal(openedOcrTabs, 0, 'Manual and batch scans also run without OCR tabs');
  assert.equal(repeatTimers.size, 1);
  element('stop-batch').listeners.click();
  await repeating;
  assert.equal(repeatTimers.size, 0);
  assert.match(element('batch-status').textContent, /Đã dừng chạy liên tục/);
  assert.equal(element('run-repeat').disabled, false);

  await element('clear-draft').listeners.click();
  assert.equal(element('error-log').children.length, 0);
  assert.equal(element('error-log-empty').hidden, false);

  chrome.tabs.get = async () => { throw new Error('No tab with id: 7'); };
  chrome.tabs.query = async ({windowId}) => {
    assert.equal(windowId, 3);
    return [{id: 8, windowId, active: true, url: 'https://chat.zalo.me/'}];
  };
  await element('show-zalo').listeners.click();
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'].tabId, 8);
  assert.match(element('source').textContent, /kết nối lại/);

  await local.set({queuedScanOrigin: 'https://ocr.example.test', queuedScanToken: 'fixture-token'});
  context = await mountPanel(true);
  element('sender').value = 'Minh An';
  context.photo = {id: 'manual-1', sent: '2026-11-04T11:00'};
  context.fetch = async (url, options) => {
    assert.equal(url, 'https://ocr.example.test/api/nhan-anh/capabilities');
    assert.equal(options.headers.Authorization, 'Bearer fixture-token');
    return new Response('{"queued_upload":true}');
  };
  context.scanQueuedPhotos = async (run, batch) => {
    assert.ok(run.id);
    assert.equal(batch.scanBatch, '#OCR-051226-ZALO-AB');
    assert.equal(batch.closingMarker, batch.scanBatch);
    assert.equal(batch.photos[0].id, 'manual-1');
    return {added: 1, failures: 0, day: '2026-11-04', progress: 'Đã tải 1/1'};
  };
  context.retryQueuedUploads = async () => 0;
  vm.runInContext("preview = {photos: [photo], markers: ['old', '#OCR-051226-ZALO-AB']};", context);
  await element('scan').listeners.click();
  assert.doesNotMatch(element('status').textContent, /1 ảnh mới vào hàng đợi/);
  await context.requireScanServer();
  await element('scan').listeners.click();
  assert.match(element('status').textContent, /1 ảnh mới vào hàng đợi/);
  assert.equal(element('results-link').href, 'https://ocr.example.test/nhan-anh?day=2026-11-04');
  // Another panel can enable the schedule before this panel has seen its storage event.
  await local.set({autoScan: {sourceTabId: 8}});
  await element('scan').listeners.click();
  assert.match(element('status').textContent, /Tắt tự quét trước khi chạy thử/);
  await local.remove('autoScan');
  zaloLockAvailable = false;
  await element('find-markers').listeners.click();
  assert.match(element('status').textContent, /Zalo đang bận/);
  await element('scan').listeners.click();
  assert.match(element('status').textContent, /Zalo đang bận/);
  zaloLockAvailable = true;

  const pendingMarker = '#OCR-051226-NGUYENMANH-XY';
  await local.set({'scannerBoundary:g44': {
    invalid: [pendingMarker], work: pendingMarker,
    pending: {marker: pendingMarker, work: pendingMarker, tailId: 'stale-tail', confirmed: false}
  }});
  const recovery = [];
  context.runInZalo = async (fn, args) => {
    if (fn.name === 'readChatList') return {chats: [{id: 'g44', name: 'ctv 4'}]};
    if (fn.name === 'sendScanMarker') {
      recovery.push(args[2]);
      assert.equal(args[1], pendingMarker);
      assert.equal(args[3], true);
      if (args[2] === 'stale-tail') return {tailChanged: true, blocked: 'Chat đã có tin mới.'};
      return {sent: true};
    }
    if (fn.name === 'readChat') {
      recovery.push(args[3].checkPhotos ? 'rescan' : 'read');
      return {photos: [context.photo], tailId: 'new-tail', conversation: 'ctv 4', isGroup: true};
    }
    assert.fail('Unexpected Zalo action ' + fn.name);
  };
  context.scanQueuedPhotos = async (_run, batch) => {
    assert.equal(batch.scanBatch, pendingMarker);
    return {added: 1, duplicates: 0, blank: 0, failures: 0, day: '2026-11-04', progress: 'Đã tải 1/1'};
  };
  element('scan-mode').value = 'once';
  context.Event = Event;
  element('category').options = [{}];
  element('category').dispatchEvent = event => element('category').listeners[event.type]?.(event);
  element('category').value = 'current';
  element('skip-groups').checked = false;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(recovery, ['stale-tail', 'rescan', 'new-tail', 'read']);
  const recovered = (await local.get('scannerBoundary:g44'))['scannerBoundary:g44'];
  assert.equal(recovered.last, pendingMarker);
  assert.equal(recovered.pending, undefined);
  assert.match(element('batch-status').textContent, /1\/1 chat đã xử lý/);

  let elapsed = 0;
  let photoReads = 0;
  context.Date = class extends Date { static now() { return elapsed; } };
  context.setTimeout = (fn, ms) => { elapsed += ms; fn(); };
  context.runInZalo = async (_fn, args) => {
    assert.equal(args[4], 8, 'Pass the saved marker timeout to the Zalo tab');
    return {photos: ++photoReads === 2 ? [context.photo] : []};
  };
  await local.set({markerWaitSeconds: 8, photoWaitSeconds: 1});
  assert.equal((await context.readCurrentChat('old', 'new')).photos.length, 1);
  assert.equal(elapsed, 750);
  context.runInZalo = async () => ({photos: []});
  await context.readCurrentChat('old', 'new');
  assert.equal(elapsed, 1750, 'Stop waiting at the configured timeout');
  await local.set({photoWaitSeconds: 0});
  await context.readCurrentChat('old', 'new');
  assert.equal(elapsed, 1750, 'Skip image wait when configured to zero');
  const listsBeforeInvalidToken = sourceReads.length;
  context.fetch = async () => new Response('{}', {status: 401});
  element('category').value = 'current';
  await element('batch').listeners.submit({preventDefault() {}});
  assert.match(element('batch-status').textContent, /Mã kết nối máy quét không hợp lệ/);
  assert.equal(sourceReads.length, listsBeforeInvalidToken, 'Reject invalid credentials before reading Zalo');
  assert.equal(element('server-controls').inert, true);
}

async function testChatListSkipsGroupsBeforeCountingLimit() {
  const chatRow = (id, top) => ({
    closest: () => ({getAttribute: () => id}),
    querySelector: () => ({textContent: id}),
    getBoundingClientRect: () => ({top})
  });
  const rows = ['g11', '12', 'g13', '14'].map(chatRow);
  const tab = {
    getClientRects: () => [1],
    querySelectorAll: () => [{textContent: 'Khác'}],
    classList: {contains: () => true}
  };
  const list = {
    isConnected: true,
    contains: () => false,
    parentElement: {querySelectorAll: () => [tab]},
    querySelector: () => rows[0],
    querySelectorAll: () => rows
  };
  const context = vm.createContext({document: {getElementById: () => list}, setTimeout: fn => fn()});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/batch.js'), 'utf8'), context);
  const filtered = await context.readChatList('Khác', 2, true);
  assert.deepEqual(Array.from(filtered.chats, chat => chat.id), ['12', '14']);
  assert.equal(filtered.skippedGroups, 2);
  assert.deepEqual(Array.from(filtered.skippedGroupNames), ['g11', 'g13']);
  const unfiltered = await context.readChatList('Khác', 2, false);
  assert.deepEqual(Array.from(unfiltered.chats, chat => chat.id), ['g11', '12']);
  const current = await context.readChatList('current', 1, true);
  assert.equal(current.chats.length, 0);
  assert.equal(current.skippedGroups, 1);

  Object.assign(list, {
    clientHeight: 100, scrollHeight: 200, scrollTop: 0,
    querySelectorAll: () => list.scrollTop
      ? [chatRow('15', 0), chatRow('14', 1), chatRow('16', 2)]
      : rows
  });
  context.getComputedStyle = () => ({overflowY: 'auto'});
  const paged = await context.readChatList('Khác', 4, true);
  assert.deepEqual(Array.from(paged.chats, chat => chat.id), ['12', '14', '15', '16']);
}

async function testChatListActuallySwitchesCategory() {
  let active = 'Ưu tiên', clicks = 0, replaceOnClick = true, list;
  const tabFor = name => ({
    textContent: name,
    getClientRects: () => [1],
    querySelectorAll: () => [],
    classList: {contains: () => false},
    getAttribute: key => key === 'aria-selected' ? String(active === name) : null,
    click() {
      clicks++;
      if (!replaceOnClick) return;
      active = name;
      list.isConnected = false;
      list = makeList();
    }
  });
  const makeList = () => ({
    isConnected: true, contains: () => false,
    parentElement: {querySelectorAll: () => ['Ưu tiên', 'Khác'].map(tabFor)},
    querySelectorAll: () => [{
      closest: () => ({getAttribute: () => active === 'Khác' ? '202' : '101'}),
      querySelector: () => ({textContent: active}),
      getBoundingClientRect: () => ({top: 0})
    }]
  });
  list = makeList();
  const context = vm.createContext({document: {getElementById: () => list}, setTimeout: fn => fn()});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/batch.js'), 'utf8'), context);
  const other = await context.readChatList('Khác', 1, false);
  assert.equal(other.switched, true);
  assert.equal(other.chats[0].id, '202');
  assert.equal(clicks, 1);
  assert.equal((await context.readChatList('Khác', 1, false)).switched, false);
  assert.equal(clicks, 1);
  const priority = await context.readChatList('Ưu tiên', 1, false);
  assert.equal(priority.switched, true);
  assert.equal(priority.chats[0].id, '101');
  replaceOnClick = false;
  const blocked = await context.readChatList('Khác', 1, false);
  assert.match(blocked.error, /Chưa chuyển được/);
  assert.equal(blocked.chats, undefined);
}

async function testOpenListedChatWaitsForFreshMessagesInReusedContainer() {
  const original = ['bb_msg_id_1793780226398'];
  const replacement = ['bb_msg_id_1793780236398'];
  let ids = original;
  let selected = false;
  let waits = 0;
  let updateMessages = true;
  const row = {
    closest: () => ({getAttribute: () => '91'}),
    classList: {contains: () => selected},
    click() { selected = true; }
  };
  const list = {querySelectorAll: () => [row]};
  const messages = {querySelectorAll: () => ids.map(id => ({id}))};
  const context = vm.createContext({
    document: {getElementById: id => id === 'conversationList' ? list : messages},
    setTimeout(fn) {
      waits++;
      if (updateMessages && waits === 2) ids = [...original, ...replacement];
      if (updateMessages && waits === 3) ids = replacement;
      fn();
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/batch.js'), 'utf8'), context);
  assert.equal((await context.openListedChat({id: '91'})).opened, true);
  assert.equal(waits, 3, 'Wait until the old messages disappear from the reused container');
  selected = false;
  ids = original;
  updateMessages = false;
  assert.match((await context.openListedChat({id: '91'})).error, /Không xác nhận được chat/);
}

async function testAutomaticMarkersStayInsideChat() {
  const base = Date.now() - 60000;
  const photos = [1000, 4000, 7000, 10000].map(offset => {
    const image = {id: 'img-' + (base + offset) + '.91.91-MESSAGE_LIST', src: 'https://example.zdn.vn/p.jpg'};
    return {id: 'bb_msg_id_' + (base + offset), matches: () => false, querySelectorAll: () => [image]};
  });
  const marker = (offset, code, {own = true, quote = false} = {}) => ({
    id: 'bb_msg_id_' + (base + offset), matches: () => own, querySelectorAll: () => [],
    text: [{textContent: code, parentElement: {closest: () => quote ? {} : null}}]
  });
  const rows = [
    marker(0, '#OCR-000000000001'), photos[0], marker(2000, '#OCR-000000000002'),
    marker(3000, '#OCR-000000000003', {own: false}), photos[1],
    marker(5000, '#OCR-000000000005', {quote: true}), photos[2],
    marker(8000, '#OCR-000000000008'), photos[3]
  ];
  let selectedId = '91';
  let scrollHistory = false;
  let elapsed = 0;
  const chat = {isConnected: true, querySelectorAll: selector => selector.startsWith('[id^="bb_msg') ? rows : []};
  const document = {
    getElementById(id) { return rows.find(row => row.id === id); },
    querySelector(selector) {
      if (selector === '#messageViewScroll') return chat;
      if (selector === '#messageViewContainer' && scrollHistory) return {contains: node => node === chat};
      if (selector === '#conversationList .conv-item.selected') {
        return {closest: () => ({getAttribute: () => selectedId})};
      }
      return null;
    },
    createTreeWalker(row) {
      let index = 0;
      return {nextNode() { this.currentNode = row.text?.[index++]; return !!this.currentNode; }};
    }
  };
  const script = fs.readFileSync(path.join(__dirname, '../zalo_web_extension/popup.js'), 'utf8');
  const injected = script.slice(script.indexOf('async function readChat('), script.indexOf('async function runInZalo('));
  const context = vm.createContext({
    document, NodeFilter: {SHOW_TEXT: 4}, HTMLImageElement: Object,
    getComputedStyle: () => ({backgroundImage: 'none', overflowY: 'auto'}),
    performance: {now: () => elapsed},
    setTimeout(fn, delay) { elapsed += delay; fn(); }
  });
  vm.runInContext(injected, context);
  const result = await context.readChat('', '', '91');
  assert.deepEqual(Array.from(result.markers), ['#OCR-000000000002', '#OCR-000000000008']);
  assert.deepEqual(Array.from(result.photos, photo => photo.id),
    [base + 4000, base + 7000].map(time => time + '.91.91'));
  const batch = await context.readChat('', '', '91', {});
  assert.deepEqual(Array.from(batch.markers), ['#OCR-000000000008']);
  assert.equal(batch.tailId, photos[3].id);
  assert.equal(batch.photos.length, 1);
  const check = await context.readChat('', '', '91', {checkPhotos: true});
  assert.equal(check.baseline, false);
  assert.deepEqual(Array.from(check.photos, photo => photo.id), [(base + 10000) + '.91.91']);
  const lazyImage = {
    id: 'img-' + (base + 10000) + '.91.91-MESSAGE_LIST',
    src: 'data:image/gif;base64,placeholder',
    scrollIntoView() { this.currentSrc = 'https://example.zdn.vn/loaded.jpg'; }
  };
  photos[3].querySelectorAll = () => [lazyImage];
  const loaded = await context.readChat('', '', '91', {});
  assert.equal(loaded.photos[0].url, 'https://example.zdn.vn/loaded.jpg');
  const resume = await context.readChat('', '', '91', {afterTail: photos[3].id});
  assert.equal(resume.photos.length, 0, 'Do not OCR photos already saved before a failed marker send');
  const newerPhoto = {...photos[3], id: 'bb_msg_id_' + (base + 11000), querySelectorAll: () => [{
    id: 'img-' + (base + 11000) + '.91.91-MESSAGE_LIST', src: 'https://example.zdn.vn/new.jpg'
  }]};
  rows.push(newerPhoto);
  const catchUp = await context.readChat('', '', '91', {afterTail: photos[3].id});
  assert.equal(catchUp.tailId, newerPhoto.id);
  assert.deepEqual(Array.from(catchUp.photos, photo => photo.id), [(base + 11000) + '.91.91']);
  rows.pop();
  const recalled = marker(12000, '#OCR-000000000012');
  recalled.text.push({textContent: 'Tin nhắn đã được thu hồi'});
  rows.push(recalled);
  const afterRecall = await context.readChat('', '', '91', {});
  assert.deepEqual(Array.from(afterRecall.markers), ['#OCR-000000000008']);
  assert.equal(afterRecall.photos.length, 1);
  const badMarker = '#OCR-000000000013';
  const newMarker = '#OCR-000000000014';
  rows.push(marker(13000, badMarker), marker(13500, '#OCRERROR{' + badMarker + '}'),
    marker(14000, newMarker), {...newerPhoto, id: 'bb_msg_id_' + (base + 15000),
      querySelectorAll: () => [{id: 'img-' + (base + 15000) + '.91.91-MESSAGE_LIST',
        src: 'https://example.zdn.vn/late.jpg'}]});
  const bounded = await context.readChat('', '', '91', {newMarker});
  assert.deepEqual(Array.from(bounded.markers), ['#OCR-000000000008', newMarker]);
  assert.deepEqual(Array.from(bounded.photos, photo => photo.id), [(base + 10000) + '.91.91']);
  rows.splice(6, 0, marker(6000, '#OCR-000000000008'));
  rows.push(marker(16000, '#OCR-000000000008'));
  const repeatedOld = await context.readChat('', '', '91', {newMarker});
  assert.deepEqual(Array.from(repeatedOld.photos, photo => photo.id), [(base + 10000) + '.91.91']);
  assert.match((await context.readChat('#OCR-000000000008', newMarker, '91')).error, /đúng một tin nhắn/);
  rows.pop();
  const automaticCheck = await context.readChat('', '', '91', {checkPhotos: true, invalid: [newMarker, badMarker]});
  assert.equal(automaticCheck.baseline, false);
  assert.equal(automaticCheck.photos[0].id, (base + 10000) + '.91.91');
  rows.splice(0, rows.length, ...photos);
  assert.equal((await context.readChat('', '', '91', {})).baseline, true);
  const firstCheck = await context.readChat('', '', '91', {checkPhotos: true});
  assert.equal(firstCheck.baseline, true);
  assert.equal(firstCheck.photos.length, 0);
  const ownPhoto = {...photos[0], matches: selector => selector === '.chat-message.me'};
  const quotedPhoto = {...photos[1], querySelectorAll: () =>
    photos[1].querySelectorAll().map(image => ({...image, closest: () => ({})}))};
  rows.splice(0, rows.length, ownPhoto, quotedPhoto);
  assert.equal((await context.readChat('', '', '91', {checkPhotos: true})).photos.length, 0);
  rows.splice(0, rows.length, photos[0], marker(8000, '#OCR-000000000008'));
  const noNewPhotos = await context.readChat('', '', '91', {checkPhotos: true});
  assert.equal(noNewPhotos.baseline, false);
  assert.equal(noNewPhotos.photos.length, 0);
  rows.length = 0;
  assert.equal((await context.readChat('', '', '91', {checkPhotos: true})).photos.length, 0);
  assert.match((await context.readChat('', '', '92')).error, /đã đổi/);

  selectedId = 'g92';
  const groupPhoto = (offset, senderId, own = false, quotedName = '') => ({
    id: 'bb_msg_id_' + (base + offset) + '_' + senderId + '_g92',
    matches: selector => own && selector === '.chat-message.me',
    querySelectorAll: selector => selector.startsWith('.message-sender-name-content')
      ? (quotedName ? [{textContent: quotedName, closest: () => ({})}] : [])
      : [{id: 'img-' + (base + offset) + '.' + senderId + '.g92-MESSAGE_LIST',
      src: 'https://example.zdn.vn/group.jpg'}]
  });
  const namedMessage = {
    id: 'bb_msg_id_' + (base + 500) + '_42_g92',
    matches: () => false,
    querySelectorAll: selector => selector.startsWith('.message-sender-name-content')
      ? [{textContent: ' Minh An ', closest: () => null}] : []
  };
  rows.push(marker(0, '#OCR-000000000001'), namedMessage, groupPhoto(1000, '42'),
    marker(2000, '#OCR-000000000002', {own: false}), groupPhoto(3000, '43', false, 'Tên bị trích dẫn'),
    groupPhoto(4000, '44', true));
  const group = await context.readChat('', '', 'g92', {});
  assert.equal(group.isGroup, true);
  assert.deepEqual(Array.from(group.photos, photo => photo.senderId), ['42', '43']);
  assert.deepEqual(Array.from(group.photos, photo => photo.senderName), ['Minh An', undefined]);
  const groupCheck = await context.readChat('', '', 'g92', {checkPhotos: true});
  assert.equal(groupCheck.photos[0].senderName, 'Minh An');
  assert.deepEqual(Array.from(group.markers), ['#OCR-000000000001']);

  rows.splice(0, rows.length, marker(0, 'Tin nhắn không có mốc'));
  scrollHistory = true;
  Object.assign(chat, {scrollTop: 0, clientHeight: 400, scrollHeight: 90000});
  const start = elapsed;
  const timedOut = await context.readChat('', '', 'g92', {checkPhotos: true});
  assert.equal(elapsed - start, 25000);
  assert.equal(timedOut.markerTimedOut, true);
  assert.equal(timedOut.baseline, true);
  assert.equal(timedOut.photos.length, 0);
  assert.match((await context.readChat('', '', 'g92')).error, /Timeout sau 25 giây/);
  const customStart = elapsed;
  const custom = await context.readChat('', '', 'g92', {checkPhotos: true}, 4);
  assert.equal(elapsed - customStart, 4000);
  assert.equal(custom.markerTimeout, 4);
  assert.equal(custom.markerTimedOut, true);
  assert.match((await context.readChat('', '', 'g92', null, 4)).error, /Timeout sau 4 giây/);
}

async function testViewerDistinguishesMissingLayoutFromOverlay() {
  const photoId = '1793780226398.42.g91';
  const target = {
    id: 'img-' + photoId + '-MESSAGE_LIST',
    matches: () => true,
    scrollIntoView() {},
    getBoundingClientRect: () => ({left: 5, top: 5, width: 100, height: 100}),
    click() { assert.fail('Do not click when the target cannot be reached'); }
  };
  const chat = {querySelectorAll: () => [target], contains: element => element === target};
  let hit = null;
  const document = {
    images: [],
    getElementById: () => chat,
    querySelector: () => ({closest: () => ({getAttribute: () => 'g91'})}),
    querySelectorAll: () => [],
    elementFromPoint: () => hit
  };
  const script = fs.readFileSync(path.join(__dirname, '../zalo_web_extension/popup.js'), 'utf8');
  const context = vm.createContext({document});
  vm.runInContext(script.slice(script.indexOf('async function readZaloViewerPhoto('),
    script.indexOf('async function submitPhoto(')), context);
  assert.match((await context.readZaloViewerPhoto(photoId)).error, /Không xác định được vị trí ảnh/);
  hit = {};
  assert.equal((await context.readZaloViewerPhoto(photoId)).viewerBlocked, true);
}

async function testMarkerSendChecksChatAndDraft() {
  const marker = '#OCR-041226-QUANGNGUYEN-A1';
  let selected = '92', clicks = 0, pastes = 0, directInsertWorks = true, focusWorks = true;
  const messages = [];
  let latestId = 'tail';
  const chat = {querySelectorAll: selector => selector.endsWith('.me') ? messages : [{id: latestId}]};
  const editor = {
    textContent: 'Tin nháp của người dùng',
    isContentEditable: true,
    getClientRects: () => [1],
    focus() { if (focusWorks) document.activeElement = this; },
    dispatchEvent(event) {
      assert.equal(event.type, 'paste');
      pastes++;
      this.textContent = event.clipboardData.getData('text/plain');
    }
  };
  const send = {
    getClientRects: () => [1], getAttribute: () => null,
    click() {
      clicks++;
      assert.equal(editor.textContent, marker);
      messages.push({text: editor.textContent, classList: {contains: () => false}});
      editor.textContent = '';
    }
  };
  const content = {querySelectorAll: () => [editor]};
  const composer = {querySelector: selector => selector === '.send-msg-btn' ? send : content, querySelectorAll: () => []};
  const document = {
    getElementById: () => chat,
    querySelector(selector) {
      if (selector === '#chatViewContainer #chatInput') return composer;
      if (selector === '#conversationList .conv-item.selected') {
        return {closest: () => ({getAttribute: () => selected})};
      }
      return null;
    },
    getSelection: () => null,
    execCommand(command, ignored, text) {
      assert.equal(command, 'insertText');
      if (directInsertWorks) editor.textContent = text;
    },
    createTreeWalker(row) {
      let first = true;
      return {
        currentNode: {textContent: row.text},
        nextNode() { if (!first) return false; first = false; return true; }
      };
    }
  };
  const context = vm.createContext({
    document, NodeFilter: {SHOW_TEXT: 4}, setTimeout: fn => fn(),
    DataTransfer: class {
      data = new Map();
      setData(type, value) { this.data.set(type, value); }
      getData(type) { return this.data.get(type); }
    },
    ClipboardEvent: class {
      constructor(type, options) { Object.assign(this, {type}, options); }
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/batch.js'), 'utf8'), context);
  assert.match((await context.sendScanMarker('91', marker, 'tail')).blocked, /chat khác/);
  selected = '91';
  assert.match((await context.sendScanMarker('91', marker, 'tail')).blocked, /nội dung nháp/);
  assert.equal(editor.textContent, 'Tin nháp của người dùng');
  assert.equal(clicks, 0);
  editor.textContent = '';
  const moved = await context.sendScanMarker('91', marker, 'old-tail');
  assert.match(moved.blocked, /Chat đã có thay đổi/);
  assert.equal(moved.tailChanged, true);
  assert.equal(clicks, 0);
  selected = null;
  assert.match((await context.sendScanMarker('91', marker, 'old-tail')).blocked, /tin nhắn cuối/);
  assert.equal((await context.sendScanMarker('91', marker, 'tail')).sent, true);
  selected = '91';
  assert.equal((await context.sendScanMarker('91', marker, 'tail')).sent, true);
  assert.equal(clicks, 1);
  assert.equal(pastes, 0);
  messages.length = 0;
  directInsertWorks = false;
  assert.equal((await context.sendScanMarker('91', marker, 'tail')).sent, true);
  assert.equal(pastes, 1);
  assert.equal(clicks, 2);
  messages.length = 0;
  focusWorks = false;
  document.activeElement = null;
  editor.isContentEditable = false;
  assert.equal((await context.sendScanMarker('91', marker, 'tail')).sent, true);
  assert.equal(pastes, 2);
  assert.equal(clicks, 3);
  messages.length = 0;
  latestId = 'new-tail';
  editor.textContent = marker;
  assert.equal((await context.sendScanMarker('91', marker, 'new-tail', true)).sent, true);
  assert.equal(clicks, 4);
  messages.length = 0;
  selected = 'g92';
  assert.equal((await context.sendScanMarker('g92', marker, 'new-tail')).sent, true);
  assert.equal(clicks, 5);
}

async function testLocalReferralFilter() {
  const local = storageArea();
  await local.set({queuedScanOrigin: 'https://ocr.example.test', queuedScanToken: 'fixture-token'});
  const fields = new Map();
  let reply = () => new Response('{"queued_upload":true}');
  const context = vm.createContext({
    chrome: {storage: {local}},
    document: {addEventListener() {}, getElementById(id) {
      if (!fields.has(id)) fields.set(id, {addEventListener() {}, setAttribute() {}, dispatchEvent() {}});
      return fields.get(id);
    }},
    URL, URLSearchParams, AbortSignal, Event, location: {search: ''}, fetch: async (url, options) => {
      assert.equal(url, 'https://ocr.example.test/api/nhan-anh/capabilities');
      assert.equal(options.headers.Authorization, 'Bearer fixture-token');
      assert.equal(options.credentials, 'omit');
      assert.equal(options.redirect, 'error');
      return reply();
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/queued_scan.js'), 'utf8'), context);
  // Settings can resolve while the browser is still fetching popup.js.
  await vm.runInContext('scanSettingsReady', context);
  assert.equal(fields.get('scan-server').value, 'https://ocr.example.test');
  assert.equal(context.queuedScanHeaders().Authorization, 'Bearer fixture-token');
  assert.equal(context.mightHaveReferral('Mã giới thiệu', 95), true);
  assert.equal(context.mightHaveReferral('K380', 94), true);
  assert.equal(context.mightHaveReferral('Văn bản ảnh bị mờ', 45), true);
  assert.equal(context.mightHaveReferral('Hình ảnh sản phẩm', 95), false);
  const branchText = 'Chi nhánh quản lý\nPVcomBank Hoàng Văn Thụ';
  assert.equal(context.mightHaveReferral(branchText, 95, false), false);
  assert.equal(context.mightHaveReferral(branchText, 95, true), true);
  assert.equal(context.mightHaveReferral('ZFM', 95), true);
  for (const text of ['ZFM', 'Mã giới thiệu: ZFM', 'Mã giới thiệu\n\n zfm']) {
    assert.deepEqual(Array.from(context.localReferralCodes(text)), ['ZFM']);
  }
  for (const code of ['AB', 'A2', '2A', '007']) {
    assert.equal(context.mightHaveReferral(code, 95), true);
    assert.deepEqual(Array.from(context.localReferralCodes('Mã giới thiệu: ' + code)), [code]);
  }
  assert.equal(context.mightHaveReferral('12', 95), false);
  assert.deepEqual(Array.from(context.localReferralCodes('Mã giới thiệu: 12')), []);
  assert.deepEqual(Array.from(context.localReferralCodes(
    'K380\nThông tin người giới thiệu (nếu có): 090 643 1755\nSố tài khoản 1234567890\nfoo123@mail.test\nhttps://example.test/ZZ123'
  )), ['0906431755', 'K380']);
  assert.equal(context.parseScannerAddress(' webavc.vn ').origin, 'https://webavc.vn');
  assert.equal(context.parseScannerAddress('https://ocr.webavc.vn/').origin, 'https://ocr.webavc.vn');
  assert.equal(context.parseScannerAddress('127.0.0.1:8765').origin, 'http://127.0.0.1:8765');
  assert.throws(() => context.parseScannerAddress('http://webavc.vn'));
  assert.throws(() => context.parseScannerAddress('webavc.vn/api/nhan-anh'));
  assert.throws(() => context.parseScannerAddress('user:pass@webavc.vn'));
  await context.requireScanServer();
  assert.equal(fields.get('server-controls').inert, false);
  assert.equal(fields.get('enable-auto-scan').disabled, false);
  reply = () => new Response('{"queued_upload":false}');
  await assert.rejects(context.requireScanServer(), /chưa hỗ trợ nhận ảnh theo lượt/);
  assert.equal(fields.get('server-controls').inert, true);
  reply = () => { throw new Error('offline'); };
  await assert.rejects(context.requireScanServer(), /Không kết nối được/);
  assert.equal(fields.get('enable-auto-scan').disabled, true);
  reply = () => new Response('{"queued_upload":true}');
  await context.requireScanServer();
  assert.equal(fields.get('server-controls').inert, false, 'Unlock again after reconnecting');
  const originalFetch = context.fetch;
  const origin = 'https://ocr.example.test';
  const batch = '#OCR-051226-ZALO-AB';
  const route = origin + '/api/scan-batches/' + encodeURIComponent(batch);
  const photos = ['photo1', 'photo2'].map(id => ({id, sent: '2026-12-05T10:00'}));
  const entries = new Map();
  for (const photo of photos) {
    const key = [origin, batch, photo.id];
    entries.set(JSON.stringify(key), {key, blob: new Blob(['cached photo']), metadata: {zalo_photo_id: photo.id}});
  }
  context.FormData = FormData;
  context.IDBKeyRange = {bound() {}};
  context.scanStore = async (mode, operation) => {
    const result = operation({
      get: key => entries.get(JSON.stringify(key)),
      delete: key => entries.delete(JSON.stringify(key)),
      getAllKeys: () => [...entries.values()].map(entry => entry.key),
      openCursor: () => ({result: null})
    });
    result?.onsuccess?.();
    return result;
  };
  const uploads = [], updates = [];
  context.fetch = async (url, options) => {
    if (url === route + '/progress') {
      updates.push(JSON.parse(options.body));
      return new Response(null, {status: 204});
    }
    assert.equal(url, route);
    if (options.method !== 'POST') return Response.json({photos: []});
    const ids = JSON.parse(options.body.get('manifest')).map(item => item.zalo_photo_id);
    uploads.push(ids);
    return Response.json({photos: ids.map(id => ({source_id: id,
      status: id === 'photo2' && uploads.length === 1 ? 503 : 202}))});
  };
  const run = {};
  const first = await context.scanQueuedPhotos(run, {scanBatch: batch, photos}, {});
  assert.equal(first.added, 1);
  assert.equal(first.deferred, 1);
  assert.equal(first.failures, 0);
  assert.equal(entries.size, 1);
  assert.equal(updates.at(-1).gaps[0].stage, 'upload_failed');
  assert.equal(await context.retryQueuedUploads(run), 0, 'Do not retry again in the same scan');
  assert.equal(await context.retryQueuedUploads({}), 1);
  assert.deepEqual(uploads, [['photo1', 'photo2'], ['photo2']]);
  assert.equal(entries.size, 0);
  context.fetch = originalFetch;
  const category = context.document.getElementById('category');
  category.value = 'current';
  category.options = [{}];
  fields.get('scan-mode').value = 'auto';
  context.showAutoScanState();
  assert.equal(category.value, 'Ưu tiên');
  assert.equal(category.options[0].disabled, true);
  assert.equal(fields.get('scan-schedule').hidden, false);
  assert.equal(fields.get('auto-scan-controls').hidden, false);
  assert.equal(fields.get('manual-pane').hidden, true);
  fields.get('scan-mode').value = 'once';
  context.updateScanMode();
  assert.equal(category.options[0].disabled, false);
  assert.equal(fields.get('scan-once-actions').hidden, false);
  assert.equal(fields.get('auto-scan-controls').hidden, true);
  assert.equal(fields.get('repeat-minutes').disabled, true);
  fields.get('scan-mode').value = 'test';
  context.showAutoScanState({});
  assert.equal(fields.get('batch').hidden, true);
  assert.equal(fields.get('manual-pane').hidden, false);
  assert.equal(fields.get('manual-pane').inert, true, 'Scheduled scanning and a manual test cannot run together');
  assert.equal(fields.get('disable-auto-scan').disabled, false);
  assert.equal(fields.get('auto-scan-controls').hidden, false);
  assert.equal(fields.get('enable-auto-scan').hidden, true);
  context.showAutoScanState();
  assert.equal(fields.get('manual-pane').inert, false);
  assert.equal(fields.get('disable-auto-scan').disabled, true);
  fields.get('scan-token').value = 'draft';
  await assert.rejects(context.requireScanServer(), /dùng cấu hình mới/);
  assert.equal(fields.get('server-controls').inert, true);
  context.loadScanSettings({});
  await assert.rejects(context.requireScanServer(), /Nhập tên miền và mã kết nối/);
}

async function testNamedMarker() {
  const context = vm.createContext({
    Date, Intl, chrome: {storage: {local: storageArea()}},
    navigator: {locks: {request: async (_name, _options, fn) => fn()}},
    crypto: {getRandomValues: values => values}
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/batch.js'), 'utf8'), context);
  const name = '  Quang Nguyễn Đỗ ';
  const date = new Date('2026-12-04T06:00:00Z');
  assert.equal(await context.makeScanMarker(name, date), '#OCR-041226-QUANGNGUYENDO-AA');
  assert.equal(await context.makeScanMarker(name, date), '#OCR-041226-QUANGNGUYENDO-AB');
}

async function testScheduledRunnerRetriesAndWakesAfterNotification() {
  const local = storageArea();
  const session = storageArea();
  const origin = 'https://ocr.example.test';
  await local.set({queuedScanOrigin: origin, queuedScanToken: 'fixture', autoScan: {sourceTabId: 7,
    skipGroups: true, options: {category: 'Ưu tiên', 'repeat-minutes': '1', 'chat-limit': '6', 'repeat-mode': 'normal'}}});
  const fields = new Map();
  const alarms = [];
  const actions = [];
  let loaded, wake;
  let now = 100000;
  let lockAvailable = false;
  const context = vm.createContext({
    chrome: {
      storage: {local, session, onChanged: {addListener() {}}},
      runtime: {onMessage: {addListener(fn) { wake = fn; }}},
      alarms: {async create(name, info) { alarms.push([name, info.when]); }}
    },
    document: {
      getElementById(id) {
        if (!fields.has(id)) fields.set(id, {options: [{}], addEventListener() {}, setAttribute() {}, dispatchEvent() {}});
        return fields.get(id);
      },
      addEventListener(event, fn) { if (event === 'DOMContentLoaded') loaded = fn; }
    },
    Date: class extends Date { static now() { return now; } }, AbortSignal, URLSearchParams, Event,
    ready: Promise.resolve(), location: {search: '?auto=1'}, busy: false,
    fetch: async () => Response.json({queued_upload: true}),
    async runScheduledScan() {
      actions.push('scan');
      if (!lockAvailable) return false;
      if (!actions.includes('notice sent')) actions.push('notice sent');
      return true;
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/queued_scan.js'), 'utf8'), context);
  context.document.getElementById('scan-mode').value = 'auto';
  await loaded();
  const settle = () => new Promise(resolve => setImmediate(resolve));
  await settle();
  assert.deepEqual(actions, ['scan']);
  assert.deepEqual(alarms, [['zalo-scan-due', 160000]], 'Retry the schedule if the Zalo lock was unavailable');
  wake({type: 'zalo-auto-scan-tick'});
  await settle();
  assert.deepEqual(actions, ['scan'], 'Ignore a background wake before the next slot');
  now = 160000;
  lockAvailable = true;
  wake({type: 'zalo-auto-scan-tick'});
  await settle();
  assert.deepEqual(actions, ['scan', 'scan', 'notice sent']);
  assert.deepEqual(alarms.at(-1), ['zalo-scan-due', 220000]);
  now = 220000;
  wake({type: 'zalo-auto-scan-tick'});
  await settle();
  assert.deepEqual(actions, ['scan', 'scan', 'notice sent', 'scan']);
}

async function testFullNoticeRequiresRealMentionAndCorrectGroup() {
  let current = 'g123', menu = true, tagged = false, sent = 0;
  let blockSuffix = false, pasteWorks = true, pasteCalls = 0, wrapTag = false;
  const messages = [];
  const seen = () => [{}];
  const tag = {textContent: '@All'};
  const editor = {
    textContent: '', isContentEditable: true, childNodes: [], getClientRects: seen,
    focus() { doc.activeElement = this; }, contains() { return false; },
    querySelectorAll(selector) { return tagged && (!wrapTag || selector === 'span, a') ? [tag] : []; },
    dispatchEvent(event) {
      pasteCalls++;
      if (pasteWorks) this.textContent += event.clipboardData.getData('text/plain');
    }
  };
  const option = {
    textContent: 'Tất cả', getClientRects: seen, querySelectorAll() { return []; },
    click() { tagged = true; editor.textContent = '@All'; }
  };
  const button = {
    getClientRects: seen, getAttribute() { return null; },
    click() {
      sent++;
      messages.push({id: 'bb_msg_id_' + sent, textContent: editor.textContent, matches: () => true});
      editor.textContent = '';
      tagged = false;
    }
  };
  const chat = {querySelectorAll: () => messages};
  const doc = {
    getElementById(id) {
      return id === 'messageViewScroll' ? chat : {addEventListener() {}, replaceChildren() {}};
    },
    addEventListener() {},
    getSelection: () => ({collapse() {}}),
    querySelector(selector) {
      if (selector.includes('conv-item.selected')) {
        return {closest: () => ({getAttribute: () => current})};
      }
      return {querySelectorAll: selector => selector.startsWith('#chat-input') ? [editor] : [],
              querySelector: () => button};
    },
    querySelectorAll: () => menu ? [option] : [],
    execCommand(command, _ui, value) {
      if (blockSuffix && command === 'insertText' && value.startsWith(' ngưng ')) return false;
      if (command === 'delete') {
        editor.textContent = '';
        tagged = false;
      } else editor.textContent += value;
      return true;
    }
  };
  const context = vm.createContext({
    document: doc, chrome: {storage: {local: storageArea(), onChanged: {addListener() {}}}},
    scanSettingsReady: Promise.resolve(), queuedScanOrigin: '', setTimeout: fn => queueMicrotask(fn),
    DataTransfer: class {
      setData(_format, value) { this.value = value; }
      getData() { return this.value; }
    },
    ClipboardEvent: class {
      constructor(_type, options) { Object.assign(this, options); }
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/full_notice.js'), 'utf8'), context);
  assert.equal((await context.sendQuickCodeNotice('g123', 'Mục K380')).sent, true);
  assert.equal(messages[0].textContent, '@All ngưng Mục K380');
  current = 'g456';
  assert.ok((await context.sendQuickCodeNotice('g123', 'Mục K380')).blocked);
  current = 'g123';
  menu = false;
  assert.ok((await context.sendQuickCodeNotice('g123', 'Mục K380')).blocked);
  assert.equal(sent, 1);
  assert.equal(editor.textContent, '');
  menu = true;
  wrapTag = blockSuffix = true;
  assert.equal((await context.sendQuickCodeNotice('g123', 'mb BO15 80c')).sent, true);
  assert.equal(messages.at(-1).textContent, '@All ngưng mb BO15 80c');
  assert.equal(pasteCalls, 1);
  pasteWorks = false;
  assert.ok((await context.sendQuickCodeNotice('g123', 'mb BO15 80c')).blocked);
  assert.equal(editor.textContent, '', 'A failed send attempt must clean up its own mention');
  assert.equal(sent, 2);
  editor.textContent = '@All';
  assert.ok((await context.sendQuickCodeNotice('g123', 'mb BO15 80c')).blocked);
  assert.equal(editor.textContent, '@All', 'Leave existing drafts untouched');
}

async function testNoticeGroupsKeepLegacyConfigurationAndDeliverIndependently() {
  const origin = 'https://ocr.example.test';
  const local = storageArea();
  await local.set({fullNoticeGroups: {[origin]: {id: 'g123'}, 'https://other.example.test': {id: 'g111'}}});
  const elements = new Map();
  function createElement() {
    return {listeners: {}, addEventListener(event, fn) { this.listeners[event] = fn; }, setAttribute() {},
      append(...children) { this.children = children; }, replaceChildren(...children) { this.children = children; }};
  }
  function element(id) {
    if (!elements.has(id)) elements.set(id, createElement());
    return elements.get(id);
  }
  const enabled = [], sent = [], attempted = [], delivered = new Set();
  let selected = {id: 'g456', name: 'Nhóm dự phòng'};
  const context = vm.createContext({
    chrome: {storage: {local, onChanged: {addListener() {}}}, tabs: {async update() {}}},
    document: {getElementById: element, createElement, addEventListener() {}},
    navigator: {locks: {request: async (_name, fn) => fn()}},
    AbortSignal, scanSettingsReady: Promise.resolve(), ready: Promise.resolve(), busy: false,
    queuedScanOrigin: origin, scanServerConnected: true, queuedScanHeaders: () => ({Authorization: 'Bearer test'}),
    async requireScanServer() {}, async resolveZaloSource() {}, sourceTabId: 1,
    readChatList() {}, openListedChat() {}, log() {},
    async runInZalo(fn, args) {
      if (fn.name === 'readChatList') return {chats: [selected]};
      if (fn.name === 'openListedChat') return {opened: true};
      assert.equal(fn.name, 'sendQuickCodeNotice');
      sent.push(args[0]);
      return {sent: true};
    },
    async fetch(url, options) {
      const id = url.split('/').at(-1);
      assert.equal(options.headers.Authorization, 'Bearer test');
      if (options.method === 'GET') {
        attempted.push(id);
        if (id === 'g456') return Response.json({error: 'Lỗi tạm thời'}, {status: 503});
        return Response.json({records: delivered.has(id) ? [] : [{id: 'record'}]});
      }
      const {action} = JSON.parse(options.body);
      if (action === 'enable') enabled.push(id);
      if (action === 'claim') return Response.json({claimed: true, record: 'K380', claim: id + '-claim'});
      if (action === 'sent') delivered.add(id);
      return Response.json({ok: true});
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/full_notice.js'), 'utf8'), context);
  await context.refreshNoticeGroups();
  assert.equal(element('full-notice-groups').children[0].children[0].textContent, 'g123');
  await element('pick-notice-group').listeners.click();
  await element('save-notice-group').listeners.click();
  assert.equal(element('full-notice-groups').children[1].children[0].textContent, 'Nhóm dự phòng (g456)');
  element('full-notice-group').value = 'g456';
  await element('save-notice-group').listeners.click();
  assert.match(element('full-notice-status').textContent, /đã có trong danh sách/);
  element('full-notice-group').value = 'g789';
  await element('save-notice-group').listeners.click();
  assert.deepEqual(enabled, ['g456', 'g789']);

  const run = {id: 'test', controller: new AbortController()};
  await assert.rejects(context.deliverQuickCodeNotices(run), /Nhóm dự phòng: Lỗi tạm thời/);
  assert.deepEqual(attempted, ['g123', 'g456', 'g789']);
  assert.deepEqual(sent, ['g123', 'g789']);
  await context.removeNoticeGroups(origin, 'g456');
  await context.deliverQuickCodeNotices(run);
  assert.deepEqual(attempted.slice(-2), ['g123', 'g789']);
  assert.deepEqual(sent, ['g123', 'g789'], 'Already delivered notices must not be sent again');
  await context.removeNoticeGroups(origin);
  const {fullNoticeGroups} = await local.get('fullNoticeGroups');
  assert.deepEqual(fullNoticeGroups, {'https://other.example.test': {id: 'g111'}});
  assert.equal(element('full-notice-empty').hidden, false);
}

(async () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/manifest.json')));
  assert.equal(manifest.action.default_popup, undefined);
  assert.equal(manifest.background.service_worker, 'background.js');
  assert.equal(manifest.side_panel.default_path, 'popup.html');
  await testSidePanelActionKeepsSource();
  await testStoppingScheduleWhileRunnerOpensClosesRunner();
  await testSourceBindingAndErrorLog();
  await testChatListSkipsGroupsBeforeCountingLimit();
  await testChatListActuallySwitchesCategory();
  await testOpenListedChatWaitsForFreshMessagesInReusedContainer();
  await testAutomaticMarkersStayInsideChat();
  await testViewerDistinguishesMissingLayoutFromOverlay();
  await testMarkerSendChecksChatAndDraft();
  await testLocalReferralFilter();
  await testNamedMarker();
  await testScheduledRunnerRetriesAndWakesAfterNotification();
  await testFullNoticeRequiresRealMentionAndCorrectGroup();
  await testNoticeGroupsKeepLegacyConfigurationAndDeliverIndependently();
  console.log('Side panel, OCR, batch order, marker bounds, safe sending and retry passed.');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
