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
    storage: {session},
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

async function testSourceBindingAndErrorLog() {
  const elements = new Map();
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      value: '', disabled: false, hidden: false, textContent: '', listeners: {},
      addEventListener(type, fn) { this.listeners[type] = fn; },
      replaceChildren(...children) { this.children = children; this.value = ''; },
      removeAttribute() {},
      add(option) {
        if (!this.children.length) this.value = option.value;
        this.children.push(option);
      }
    });
    return elements.get(id);
  }
  const document = {
    getElementById: element,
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
  const batchSteps = [];
  let failBatchPhoto = true;
  let baselineHasPhoto = false;
  let removeOcrFrame = false;
  let returnThumbnail = false;
  let viewerReads = 0;
  let openedOcrTabs = 0;
  let stopDuringOcr = false;
  let currentGroup = false;
  const removedTabs = [];
  let listRequest;
  let onStorageChange;
  const chrome = {
    storage: {session, local, onChanged: {addListener(fn) { onStorageChange = fn; }}},
    windows: {async getCurrent() { return {id: 3}; }, async update() {}},
    tabs: {
      async query() { throw new Error('Must not read the active extension window as Zalo'); },
      async get(id) {
        sourceReads.push(id);
        return {id, windowId: 3, url: 'https://chat.zalo.me/', status: 'complete'};
      },
      async update(id) { return {id, windowId: 3}; },
      async create() { openedOcrTabs++; return {id: 99}; },
      async remove(id) { removedTabs.push(id); }
    },
    scripting: {
      async executeScript(options) {
        if (options.func.name === 'readChatList') {
          listRequest = Array.from(options.args);
          if (options.args[0] === 'current' && currentGroup) {
            assert.equal(options.args[2], true);
            return [{result: {chats: [], skippedGroups: 1}}];
          }
          if (options.args[0] === 'current') return [{result: {chats: [{id: '93', name: 'Chat B'}]}}];
          return [{result: {chats: [
            {id: '91', name: 'Chat A'}, {id: 'g92', name: 'Nhóm'}, {id: '93', name: 'Chat B'}
          ]}}];
        }
        if (options.func.name === 'openListedChat') {
          openedChats.push(options.args[0].id);
          return [{result: {opened: true}}];
        }
        if (options.func.name === 'sendScanMarker') {
          sendAttempts.push(Array.from(options.args));
          batchSteps.push('send:' + options.args[0]);
          return [{result: {sent: true}}];
        }
        if (options.func.name === 'readChat' && options.args[3]) {
          const checking = options.args[3].checkPhotos;
          batchSteps.push((checking ? 'check:' : 'read:') + options.args[2]);
          if (options.args[2] === '91') {
            if (checking) assert.equal(options.args[3].newMarker, undefined);
            else assert.equal(options.args[3].newMarker, sendAttempts.at(-1)[1]);
            return [{result: {
              markers: ['#OCR-000000000001'], tailId: 'tail-91',
              photos: [{id: 'photo-91', url: 'https://example.zdn.vn/photo.jpg', sent: '2026-11-04T11:00'}]
            }}];
          }
          assert.equal(checking, true);
          return [{result: {baseline: true, tailId: 'tail-93', photos: baselineHasPhoto ? [{id: 'photo-93'}] : []}}];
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
        if (options.func.name === 'submitPhoto') {
          if (options.args[0].id === 'photo-91') {
            if (removeOcrFrame) {
              removeOcrFrame = false;
              throw new Error('Frame with ID 0 was removed.');
            }
            if (returnThumbnail) {
              returnThumbnail = false;
              return [{result: {thumbnail: true, error: '225 × 300 px'}}];
            }
            if (viewerReads && !stopDuringOcr) assert.equal(options.args[2], 'data:image/png;base64,HD');
            batchSteps.push('ocr:91');
            if (stopDuringOcr) {
              element('stop-batch').listeners.click();
              return [{result: {error: 'OCR tab closed'}}];
            }
            if (!failBatchPhoto) return [{result: {id: 1, code: 'K380'}}];
          }
          return [{result: {error: 'OCR đang lỗi thử nghiệm'}}];
        }
        return [{result: {photos: [], isGroup: false, markerTimes: ['old', 'new']}}];
      }
    }
  };
  class FileReader {
    readAsDataURL() {
      this.result = 'data:image/png;base64,AAAA';
      this.onload();
    }
  }
  async function mountPanel() {
    elements.clear();
    element('scan').disabled = true;
    element('preview').querySelectorAll = () =>
      ['sender', 'conversation', 'older', 'newer', 'group-sender'].map(element);
    element('batch').querySelectorAll = () => ['category', 'chat-limit', 'skip-groups', 'generated-marker'].map(element);
    element('batch').reset = () => { element('generated-marker').value = ''; };
    const panel = vm.createContext({
      chrome, document, URL, AbortSignal, AbortController, FileReader, crypto: require('node:crypto').webcrypto,
      navigator: {locks: {request: async (name, options, fn) => fn({name})}},
      Option: function (text, value) { Object.assign(this, {text, value}); },
      fetch: async () => ({ok: true, json: async () => ({scan_batch: true, thumbnail_guard: true}), blob: async () => ({size: 4})}),
      console
    });
    for (const script of ['batch.js', 'popup.js']) {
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
  assert.equal((await session.get('scannerState:3'))['scannerState:3'], undefined);
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'].tabId, 7);
  assert.equal((await local.get('scannerDraft:8'))['scannerDraft:8'].sender, 'Another tab');
  context = await mountPanel();
  assert.equal(element('sender').value, '');
  assert.equal(element('scan').disabled, true);
  assert.equal(element('log').children.length, 0);
  element('category').value = 'Khác';
  element('chat-limit').valueAsNumber = 3;
  element('skip-groups').checked = false;
  await local.set({'scannerBoundary:91': {pending: '#OCR-000000000002'}});
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(listRequest, ['Khác', 3, false]);
  assert.deepEqual(openedChats, ['91', '93']);
  assert.deepEqual(batchSteps, ['check:91', 'send:91', 'read:91', 'ocr:91', 'send:91', 'check:93']);
  assert.equal(sendAttempts[0][2], 'tail-91');
  assert.match(sendAttempts[0][1], /^#OCR-[A-Z0-9]{12}$/);
  assert.equal(sendAttempts[1][1], '#OCRERROR{' + sendAttempts[0][1] + '}');
  assert.match(element('batch-status').textContent, /0\/3 chat đã xử lý · 0 chat đặt mốc đầu · 1 chat không có ảnh · 2 chat bỏ qua/);
  assert.match(element('batch-status').textContent, /Còn ảnh lỗi/);
  assert.deepEqual(Array.from((await local.get('scannerBoundary:91'))['scannerBoundary:91'].invalid), [sendAttempts[0][1]]);
  assert.equal((await local.get('scannerBoundary:93'))['scannerBoundary:93'], undefined);
  failBatchPhoto = false;
  removeOcrFrame = true;
  returnThumbnail = true;
  const tabsBeforeRecovery = openedOcrTabs;
  element('chat-limit').valueAsNumber = 1;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(batchSteps.slice(6, 10), ['check:91', 'send:91', 'read:91', 'ocr:91']);
  assert.equal(openedOcrTabs - tabsBeforeRecovery, 2);
  assert.equal(viewerReads, 1);
  assert.notEqual(sendAttempts[2][1], sendAttempts[0][1]);

  const openedCount = openedChats.length;
  element('category').value = 'current';
  element('category').listeners.change();
  assert.equal(element('chat-limit').disabled, true);
  baselineHasPhoto = true;
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(listRequest, ['current', 1, false]);
  assert.equal(openedChats.length, openedCount);
  assert.deepEqual(batchSteps.slice(-2), ['check:93', 'send:93']);
  assert.equal(sendAttempts.at(-1)[2], 'tail-93');
  assert.equal((await local.get('scannerBoundary:93'))['scannerBoundary:93'].last, sendAttempts.at(-1)[1]);
  assert.match(element('batch-status').textContent, /1 chat đặt mốc đầu/);

  const sendCount = sendAttempts.length;
  await local.set({'scannerBoundary:91': {pending: '#OCR-000000000002'}});
  stopDuringOcr = true;
  element('category').value = 'Khác';
  element('category').listeners.change();
  await element('batch').listeners.submit({preventDefault() {}});
  assert.deepEqual(removedTabs, [99]);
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

  chrome.tabs.get = async () => { throw new Error('No tab with id: 7'); };
  chrome.tabs.query = async ({windowId}) => {
    assert.equal(windowId, 3);
    return [{id: 8, windowId, active: true, url: 'https://chat.zalo.me/'}];
  };
  await element('show-zalo').listeners.click();
  assert.equal((await session.get('scannerSource:3'))['scannerSource:3'].tabId, 8);
  assert.match(element('source').textContent, /kết nối lại/);
}

async function testChatListSkipsGroupsBeforeCountingLimit() {
  const rows = ['g11', '12', 'g13', '14'].map((id, top) => ({
    closest: () => ({getAttribute: () => id}),
    querySelector: () => ({textContent: id}),
    getBoundingClientRect: () => ({top})
  }));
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
  const unfiltered = await context.readChatList('Khác', 2, false);
  assert.deepEqual(Array.from(unfiltered.chats, chat => chat.id), ['g11', '12']);
  const current = await context.readChatList('current', 1, true);
  assert.equal(current.chats.length, 0);
  assert.equal(current.skippedGroups, 1);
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
  const chat = {isConnected: true, querySelectorAll: selector => selector.startsWith('[id^="bb_msg') ? rows : []};
  const document = {
    getElementById(id) { return rows.find(row => row.id === id); },
    querySelector(selector) {
      if (selector === '#messageViewScroll') return chat;
      if (selector === '#conversationList .conv-item.selected') {
        return {closest: () => ({getAttribute: () => '91'})};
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
    getComputedStyle: () => ({backgroundImage: 'none'}),
    setTimeout: fn => fn()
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
  rows.splice(0, rows.length, ...photos);
  assert.equal((await context.readChat('', '', '91', {})).baseline, true);
  const firstCheck = await context.readChat('', '', '91', {checkPhotos: true});
  assert.equal(firstCheck.baseline, true);
  assert.equal(firstCheck.photos.length, photos.length);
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
}

async function testMarkerSendChecksChatAndDraft() {
  const marker = '#OCR-ABCDEF123456';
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
}

(async () => {
  const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, '../zalo_web_extension/manifest.json')));
  assert.equal(manifest.action.default_popup, undefined);
  assert.equal(manifest.background.service_worker, 'background.js');
  assert.equal(manifest.side_panel.default_path, 'popup.html');
  await testSidePanelActionKeepsSource();
  await testSourceBindingAndErrorLog();
  await testChatListSkipsGroupsBeforeCountingLimit();
  await testOpenListedChatWaitsForFreshMessagesInReusedContainer();
  await testAutomaticMarkersStayInsideChat();
  await testMarkerSendChecksChatAndDraft();
  console.log('Side panel, OCR, batch order, marker bounds, safe sending and retry passed.');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
