const ocrPage = 'http://127.0.0.1:5000/nhan-anh';
const ocrTimeoutMinutes = 30;
const plannedMinutesPerPhoto = 2;
const form = document.getElementById('preview');
const scan = document.getElementById('scan');
const check = document.getElementById('check');
const clearDraft = document.getElementById('clear-draft');
const status = document.getElementById('status');
const groupSender = document.getElementById('group-sender');
const groupSenderField = document.getElementById('group-sender-field');
const sample = document.getElementById('sample');
const sourceLabel = document.getElementById('source');
const logs = document.getElementById('log');
const errorLog = document.getElementById('error-log');
const errorLogEmpty = document.getElementById('error-log-empty');
const draftFields = ['sender', 'conversation', 'older', 'newer'];
const findMarkers = document.getElementById('find-markers');
const runBatch = document.getElementById('run-batch');
const runReverse = document.getElementById('run-reverse');
const stopBatch = document.getElementById('stop-batch');
const batchStatus = document.getElementById('batch-status');
let panelWindowId;
let sourceTabId = null;
let busy = false;
let logEntries = [];
let errorEntries = [];
let scheduledScanState;
let preview = null;
let resultDay = '';
const scheduledLogPage = typeof location !== 'undefined' && new URLSearchParams(location.search).has('auto');

function scanStateKey() {
  return (scheduledLogPage ? 'scannerScheduleState:' : 'scannerState:') + panelWindowId;
}

function visibleScheduledScanState() {
  return !scheduledLogPage && document.getElementById('scan-mode').value === 'auto' ? scheduledScanState : null;
}

function markerValues() {
  return ['older', 'newer'].map(field => document.getElementById(field).value.trim());
}

function saveState() {
  if (panelWindowId === undefined) return;
  void chrome.storage.session.set({
    [scanStateKey()]: {
      sourceTabId, preview, markers: markerValues(), selectedSender: groupSender.value,
      status: status.textContent, batchStatus: batchStatus.textContent, resultDay, logEntries, errorEntries, interrupted: busy
    }
  }).catch(() => {});
}

function showLog() {
  const displayed = visibleScheduledScanState()?.logEntries || logEntries;
  document.getElementById('scan-log-title').textContent = visibleScheduledScanState() ? 'Nhật ký quét theo lịch' : 'Nhật ký quét';
  logs.replaceChildren(...[...displayed].reverse().map(entry => {
    const item = document.createElement('li');
    item.textContent = entry.time + ' · ' + entry.message;
    return item;
  }));
}

function showErrorLog() {
  const displayed = visibleScheduledScanState()?.errorEntries || errorEntries;
  errorLogEmpty.hidden = displayed.length > 0;
  errorLog.replaceChildren(...[...displayed].reverse().map(entry => {
    const item = document.createElement('li');
    const notice = entry.notice ? entry.notice + ' · ' + entry.delivery : 'Chưa có mã #OCRERROR.';
    const marker = !entry.notice && entry.marker ? '\nMốc liên quan ' + entry.marker : '';
    item.textContent = entry.time + ' · ' + entry.name + '\n' + entry.reason + '\n' + notice + marker;
    return item;
  }));
}

function refreshScanLogs() {
  showLog();
  showErrorLog();
}

function log(message, chatError) {
  const now = new Date();
  const time = new Intl.DateTimeFormat('vi-VN', {
    timeStyle: 'medium', timeZone: 'Asia/Ho_Chi_Minh'
  }).format(now);
  logEntries.push({time, message});
  logEntries = logEntries.slice(-150);
  if (chatError) {
    const dateTime = new Intl.DateTimeFormat('vi-VN', {
      dateStyle: 'short', timeStyle: 'medium', timeZone: 'Asia/Ho_Chi_Minh'
    }).format(now);
    errorEntries.push({...chatError, time: dateTime});
    errorEntries = errorEntries.slice(-150);
    showErrorLog();
  }
  showLog();
  saveState();
}

async function restoreDraft() {
  const tabId = sourceTabId;
  const key = 'scannerDraft:' + tabId;
  const saved = await chrome.storage.local.get(key);
  if (sourceTabId !== tabId || busy) return;
  for (const field of draftFields) {
    document.getElementById(field).value = saved[key]?.[field] || '';
  }
  sourceLabel.textContent = sourceTabId
    ? 'Đã gắn với tab Zalo nơi bạn bấm tiện ích.'
    : 'Mở tab Zalo rồi bấm biểu tượng tiện ích để gắn nguồn ảnh.';
}

function saveDraft() {
  const draft = {};
  for (const field of draftFields) draft[field] = document.getElementById(field).value;
  void chrome.storage.local.set({['scannerDraft:' + sourceTabId]: draft}).catch(() => {});
}

async function initialize() {
  if (typeof scanSettingsReady !== 'undefined') await scanSettingsReady;
  panelWindowId = (await chrome.windows.getCurrent()).id;
  const sourceKey = 'scannerSource:' + panelWindowId;
  const stateKey = scanStateKey();
  const scheduleKey = 'scannerScheduleState:' + panelWindowId;
  const saved = await chrome.storage.session.get([sourceKey, stateKey, scheduleKey]);
  const state = saved[stateKey];
  scheduledScanState = saved[scheduleKey];
  sourceTabId = saved[sourceKey]?.tabId ?? null;
  logEntries = state?.logEntries || [];
  errorEntries = state?.errorEntries || [];
  refreshScanLogs();
  await restoreDraft();
  setResultDay(state?.sourceTabId === sourceTabId ? state.resultDay : '');
  if (state?.sourceTabId !== sourceTabId) return;
  batchStatus.textContent = state.batchStatus || '';
  if (markerValues().every((value, index) => value === state.markers[index])) {
    if (state.preview) {
      preview = state.preview;
      showSenderOptions(state.selectedSender);
      renderPreview();
    }
    status.textContent = state.status || status.textContent;
  }
  if (state.interrupted) {
    status.textContent = 'Lượt trước bị gián đoạn khi bảng đóng. Quét lại để tiếp tục, ảnh đã lưu sẽ được bỏ qua.';
    saveState();
  }
}

async function switchSource(tabId) {
  if (tabId === sourceTabId) return;
  if (busy) {
    status.textContent = 'Thao tác hiện tại đang chạy. Để đổi nguồn, bấm lại biểu tượng ở tab Zalo mới sau khi hoàn tất.';
    return;
  }
  sourceTabId = tabId;
  clearPreview();
  batchStatus.textContent = '';
  setResultDay('');
  await restoreDraft();
  if (sourceTabId === tabId) log('Đã chuyển nguồn sang tab Zalo bạn vừa chọn.');
}

async function resolveZaloSource() {
  const isZalo = tab => tab?.url?.startsWith('https://chat.zalo.me/');
  const current = sourceTabId && await chrome.tabs.get(sourceTabId).catch(() => null);
  if (isZalo(current) && current.windowId === panelWindowId) return current;
  const candidates = (await chrome.tabs.query({windowId: panelWindowId})).filter(isZalo);
  const chosen = candidates.find(tab => tab.active) || (candidates.length === 1 ? candidates[0] : null);
  if (!chosen) throw new Error('Chọn tab Zalo Web rồi bấm biểu tượng tiện ích để gắn lại nguồn.');
  sourceTabId = chosen.id;
  clearPreview();
  sourceLabel.textContent = 'Đã kết nối lại với tab Zalo đang mở.';
  await chrome.storage.session.set({['scannerSource:' + panelWindowId]: {tabId: chosen.id}});
  return chosen;
}

document.getElementById('show-zalo').addEventListener('click', async () => {
  try {
    await ready;
    if (busy) return;
    const source = await resolveZaloSource();
    const tab = await chrome.tabs.update(source.id, {active: true});
    await chrome.windows.update(tab.windowId, {focused: true});
  } catch (error) {
    status.textContent = error.message;
  }
});

const ready = initialize().catch(error => { status.textContent = error.message; });
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== 'session') return;
  const schedule = changes['scannerScheduleState:' + panelWindowId];
  if (schedule && !scheduledLogPage) {
    scheduledScanState = schedule.newValue;
    refreshScanLogs();
  }
  const tabId = changes['scannerSource:' + panelWindowId]?.newValue?.tabId;
  if (!tabId) return;
  void ready.then(() => switchSource(tabId)).catch(error => { status.textContent = error.message; });
});

async function readChat(older, newer, expectedChatId = '', batch = null, markerWaitSeconds = 25) {
  try {
    const markerTimeout = Number.isInteger(markerWaitSeconds) && markerWaitSeconds >= 1 && markerWaitSeconds <= 120
      ? markerWaitSeconds : 25;
    const chat = document.querySelector('#messageViewScroll');
    if (!chat) throw new Error('Hãy mở một cuộc trò chuyện trên Zalo Web.');
    const automatic = !older && !newer;
    const selectedChatId = () => document.querySelector('#conversationList .conv-item.selected')
      ?.closest('[anim-data-id]')?.getAttribute('anim-data-id');
    const getRows = () => Array.from(chat.querySelectorAll('[id^="bb_msg_id_"]'));
    const header = document.querySelector('#chatViewContainer #header');
    const conversation = header?.querySelector('.header-title')?.textContent.trim() || '';
    const groupHeader = !!header?.querySelector('.threadChat.group')
      || /\d+\s+thành viên/.test(header?.textContent || '');
    let rows = getRows();
    let tailId = '';
    const checkingPhotos = batch?.checkPhotos === true;
    let markerTimedOut = false;
    let scroll;
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const outgoingMarker = /^#OCR-(?:[A-Z0-9]{12}|[0-9]{6}-[A-Z0-9]{1,40}-[A-Z0-9]{2})$/;
    function markerTexts(row) {
      const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
      const texts = [];
      while (walker.nextNode()) {
        const node = walker.currentNode;
        if (node.parentElement?.closest('.quote-banner')) continue;
        const text = node.textContent.trim();
        if (/^(?:tin nhắn (?:đã được|đã bị|đã) thu hồi|message (?:was |has been )?recalled)[.!]?$/i.test(text)) return [];
        texts.push(text);
      }
      return texts;
    }
    if (automatic) {
      const viewport = document.querySelector('#messageViewContainer');
      for (let element = chat; viewport?.contains(element); element = element.parentElement) {
        if (element.clientHeight > 0 && element.scrollHeight > element.clientHeight + 1 &&
            /auto|scroll|overlay/.test(getComputedStyle(element).overflowY)) {
          scroll = element;
          break;
        }
      }
      const newest = document.querySelector('#chatViewContainer .btn-jump-new-msg');
      const deadline = performance.now() + markerTimeout * 1000;
      if (newest?.getClientRects().length) newest.click();
      if (scroll) scroll.scrollTop = scroll.scrollHeight;
      await wait(450);
      let previousFirst = '', atTop = 0;
      for (let page = 0; ; page++) {
        if (batch?.runId && globalThis.zaloOcrCancelledRun === batch.runId) {
          throw new Error('Đã dừng khẩn cấp.');
        }
        if (!chat.isConnected || (expectedChatId && selectedChatId() !== expectedChatId)) {
          throw new Error('Cuộc trò chuyện đã đổi trong khi tìm mốc. Hãy thử lại.');
        }
        if (performance.now() >= deadline) {
          markerTimedOut = true;
          if (checkingPhotos && !tailId) return {photos: [], baseline: true, markerTimedOut, markerTimeout, tailId};
          break;
        }
        rows = getRows();
        if (batch) {
          if (page === 0) tailId = rows.at(-1)?.id || '';
          if (checkingPhotos && !tailId) return {photos: [], baseline: true, tailId};
          const tailIndex = rows.findIndex(row => row.id === tailId);
          if (tailIndex < 0) throw new Error('Chưa xác nhận được tin nhắn cuối chat.');
          rows = rows.slice(0, tailIndex + 1);
        }
        const markerRows = rows.map(row => row.matches('.chat-message.me:not(.failed)') ? markerTexts(row) : []);
        const invalid = new Set(batch?.invalid || []);
        for (const texts of markerRows) {
          for (const value of texts) {
            const failed = value.match(/^#OCRERROR\{([^{}]+)\}$/);
            if (failed && outgoingMarker.test(failed[1])) invalid.add(failed[1]);
          }
        }
        const upper = batch?.newMarker ? markerRows.findIndex(texts => texts.includes(batch.newMarker)) : -1;
        if (upper >= 0) newer = batch.newMarker;
        const markers = (batch?.newMarker ? markerRows.slice(0, Math.max(upper, 0)) : markerRows)
          .map(texts => texts.find(value => outgoingMarker.test(value) && !invalid.has(value))).filter(Boolean);
        if (batch?.afterTail && rows.some(row => row.id === batch.afterTail) && !markers.length) break;
        if (batch && markers.length) {
          older = markers.at(-1);
          break;
        } else if (!batch && markers.length >= 2) {
          [older, newer] = markers.slice(-2);
          break;
        }
        if (!scroll || !scroll.scrollHeight || !rows.length) break;
        const first = rows[0].id;
        atTop = scroll.scrollTop === 0 && first === previousFirst ? atTop + 1 : 0;
        if (atTop >= 3) break;
        const remaining = deadline - performance.now();
        if (remaining <= 0) {
          markerTimedOut = true;
          break;
        }
        previousFirst = first;
        scroll.scrollTop = Math.max(0, scroll.scrollTop - Math.max(1, scroll.clientHeight - 100));
        await wait(Math.min(600, remaining));
      }
      if (batch?.newMarker && !newer) throw new Error((markerTimedOut ? 'Timeout sau ' + markerTimeout + ' giây. ' : '')
        + 'Chưa thấy mốc vừa gửi trong chat.');
      if (batch && !older && !rows.some(row => row.id === batch.afterTail)) {
        return {photos: [], baseline: true, markerTimedOut, markerTimeout, tailId};
      }
      if (!batch && (!older || !newer)) {
        throw new Error(markerTimedOut ? 'Timeout sau ' + markerTimeout + ' giây. Chưa thấy đủ hai mốc #OCR- do bạn gửi.'
          : 'Chưa thấy đủ hai mốc #OCR- do bạn gửi trong vùng đã tải.');
      }
    }
    const groupMessageId = /^bb_msg_id_\d{13}_(\d+)_(g\d+)$/;
    const groupRow = rows.some(row => groupMessageId.test(row.id));
    const groupImage = Array.from(chat.querySelectorAll('[id^="img-"]'))
      .some(image => /^img-\d{13}\.\d+\.g\d+-/.test(image.id));
    const isGroup = expectedChatId.startsWith('g') || groupHeader || groupRow || groupImage;
    if (expectedChatId && isGroup && !expectedChatId.startsWith('g')) {
      throw new Error('Không xác nhận được ID của chat nhóm đã mở.');
    }
    function findMarker(text) {
      return rows.flatMap((row, index) =>
        (!automatic || row.matches('.chat-message.me:not(.failed)')) && markerTexts(row).includes(text)
          ? [index] : []);
    }
    const closingIndices = newer ? findMarker(newer) : [];
    const last = batch && !batch.newMarker ? [rows.length]
      : automatic && !batch ? closingIndices.slice(-1) : closingIndices;
    const olderIndices = older ? findMarker(older) : [];
    // The automatic search already found the nearest old mark before the closing message.
    const markerIndices = automatic ? olderIndices.filter(index => index < last[0]).slice(-1) : olderIndices;
    const checkpoint = batch?.afterTail ? rows.findIndex(row => row.id === batch.afterTail) : -1;
    const first = checkpoint >= 0 && (!markerIndices.length || checkpoint > markerIndices.at(-1))
      ? [checkpoint] : markerIndices;
    if ((!batch && !newer) || first.length !== 1 || last.length !== 1 || first[0] >= last[0]) {
      throw new Error('Cần thấy đúng một tin nhắn cho mỗi mốc, với mốc cũ ở phía trên.');
    }
    const markerTime = index => Number(rows[index].id.match(/^bb_msg_id_(\d{13})(?:_|$)/)?.[1]);
    const start = markerTime(first[0]);
    const end = batch && !batch.newMarker ? Infinity : markerTime(last[0]);
    if (!(start < end)) throw new Error('Không xác minh được giờ gửi của hai mốc.');
    // Zalo's image IDs can be a little ahead of this machine's clock.
    const latestAllowed = Date.now() + 2 * 60 * 1000;
    if (batch && start > latestAllowed) throw new Error('Mốc cũ có giờ gửi trong tương lai.');
    if (automatic && Number.isFinite(end) && end > latestAllowed) throw new Error('Mốc mới có giờ gửi trong tương lai.');
    const localTime = timestamp => new Date(timestamp + 7 * 3600000).toISOString();
    const photos = new Map();
    const photoRows = new Map();
    const chats = new Set();
    const future = new Set();
    let firstFuture = '';
    const graphics = row => row.querySelectorAll('[id^="img-"], [id^="image-mCntr_"]');
    const photoParts = graphic => graphic.id.match(/^img-(\d{13})\.(\d+)\.(g?\d+)-MESSAGE_LIST(?:_GROUP_PHOTO)?$/)
      || graphic.id.match(/^image-mCntr_\d+-(\d{13})-(\d+)-(g?\d+)$/);
    const messageSenderName = row => [...row.querySelectorAll('.message-sender-name-content .truncate')]
      .find(element => !element.closest('.quote-banner'))?.textContent.trim().slice(0, 200);
    const memberNames = new Map();
    if (isGroup) {
      for (const row of rows) {
        const author = row.id.match(groupMessageId);
        if (!author || author[1] === '0' || row.matches('.chat-message.me')) continue;
        const name = messageSenderName(row);
        if (name) memberNames.set(author[2] + ':' + author[1], name);
      }
    }
    const photoUrl = graphic => {
      const image = graphic instanceof HTMLImageElement ? graphic : graphic.querySelector('img');
      const background = getComputedStyle(graphic).backgroundImage.match(/^url\(["']?(.*?)["']?\)$/);
      const largerSources = (image?.srcset || '').split(',')
        .map(entry => entry.trim().match(/^(https:\/\/\S+)\s+(\d+(?:\.\d+)?)[wx]$/))
        .filter(Boolean).sort((a, b) => Number(b[2]) - Number(a[2])).map(entry => entry[1]);
      return [...largerSources, image?.currentSrc, image?.src, background?.[1]].find(url =>
        url?.startsWith('blob:https://chat.zalo.me/') || /^https:\/\/(?:[^/]+\.)?(?:zadn\.vn|zdn\.vn|zalo\.me)\//i.test(url)
      ) || '';
    };
    for (const row of rows.slice(first[0] + 1, last[0])) {
      if (row.matches('.chat-message.me')) continue;
      for (const graphic of graphics(row)) {
        if (graphic.closest?.('.quote-banner')) continue;
        const parsed = photoParts(graphic);
        if (!parsed) continue;
        const [, timestamp, senderId, chatId] = parsed;
        if (senderId === '0') continue;
        if (!chatId.startsWith('g') && senderId !== chatId) {
          throw new Error('Chưa xác định được người gửi ảnh trong chat riêng.');
        }
        const sentAt = Number(timestamp);
        if (sentAt <= start || sentAt >= end) continue;
        if (expectedChatId && chatId !== expectedChatId) {
          throw new Error('ID ảnh không khớp cuộc trò chuyện đã chọn.');
        }
        chats.add(chatId);
        const id = [timestamp, senderId, chatId].join('.');
        const sent = localTime(sentAt);
        if (sentAt > latestAllowed) {
          future.add(id);
          if (!firstFuture) firstFuture = sent.slice(0, 16);
          continue;
        }
        const url = checkingPhotos ? '' : photoUrl(graphic);
        const previous = photos.get(id);
        // ID img-* là phần tử ảnh thật. Khung album có thể giữ URL ảnh chờ.
        if (!previous || (url && (!previous.url || graphic.id.startsWith('img-')))) {
          let senderName;
          if (chatId.startsWith('g')) {
            senderName = memberNames.get(chatId + ':' + senderId);
            if (!groupMessageId.test(row.id)) senderName ||= messageSenderName(row);
          }
          photos.set(id, {id, sent: sent.slice(0, 16), url, senderId, chatId, senderName});
          photoRows.set(id, row);
        }
      }
    }
    if (batch && !checkingPhotos) {
      for (const photo of photos.values()) {
        if (photo.url) continue;
        const row = photoRows.get(photo.id);
        const matching = () => [...graphics(document.getElementById(row.id) || row)]
          .filter(graphic => photoParts(graphic)?.slice(1).join('.') === photo.id);
        const loadUrl = () => matching().map(photoUrl).find(Boolean);
        photo.url = loadUrl() || '';
        if (photo.url) continue;
        matching().at(-1)?.scrollIntoView({block: 'center', behavior: 'instant'});
        for (let attempt = 0; attempt < 4 && !photo.url; attempt++) {
          await new Promise(resolve => setTimeout(resolve, 250));
          if (batch.runId && globalThis.zaloOcrCancelledRun === batch.runId) throw new Error('Đã dừng khẩn cấp.');
          if (!chat.isConnected || selectedChatId() !== expectedChatId) {
            throw new Error('Cuộc trò chuyện đã đổi trong khi tải ảnh. Hãy thử lại.');
          }
          photo.url = loadUrl() || '';
        }
      }
    }
    if (chats.size > 1) throw new Error('Tìm thấy nhiều ID cuộc trò chuyện trong vùng quét.');
    if (checkingPhotos) {
      if (photos.size && scroll && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop > 1) {
        // The send step checks the last message again at the bottom of the chat.
        scroll.scrollTop = scroll.scrollHeight;
        await wait(450);
      }
      return {photos: Array.from(photos.values()), baseline: false, future: future.size, isGroup, conversation, tailId};
    }
    return {photos: Array.from(photos.values()), future: future.size, firstFuture, isGroup, conversation, tailId,
      markers: newer ? [older, newer] : [older],
      markerTimes: (Number.isFinite(end) ? [start, end] : [start]).map(timestamp => localTime(timestamp).slice(0, 16))};
  } catch (error) {
    return {error: error.message || 'Không thực hiện được thao tác.'};
  }
}

async function runInZalo(func, args) {
  if (!sourceTabId) throw new Error('Hãy mở tab Zalo và bấm biểu tượng tiện ích.');
  const tab = await chrome.tabs.get(sourceTabId);
  if (!tab?.url?.startsWith('https://chat.zalo.me/')) {
    throw new Error('Hãy bấm tiện ích khi đang ở tab Zalo Web.');
  }
  const [execution] = await chrome.scripting.executeScript({
    target: {tabId: tab.id}, func, args
  });
  if (!execution?.result) throw new Error(execution?.error?.message || 'Không đọc được vùng quét.');
  if (execution.result.error) throw new Error(execution.result.error);
  return execution.result;
}

async function readCurrentChat(older, newer, expectedChatId = '', batch = null, signal) {
  const queued = typeof requireScanServer === 'function';
  const {markerWaitSeconds = 25, photoWaitSeconds = 3} = queued
    ? await chrome.storage.local.get(['markerWaitSeconds', 'photoWaitSeconds']) : {};
  const read = () => runInZalo(readChat, [older, newer, expectedChatId, batch, markerWaitSeconds]);
  let range = await read();
  if (!queued || range.photos.length || range.baseline || range.future) return range;
  const deadline = Date.now() + photoWaitSeconds * 1000;
  while (!signal?.aborted && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, Math.min(750, deadline - Date.now())));
    if (signal?.aborted) break;
    range = await read();
    if (range.photos.length || range.baseline || range.future) return range;
  }
  return range;
}

async function readZaloBlob(url) {
  try {
    const address = new URL(url);
    if (location.origin !== 'https://chat.zalo.me' || address.protocol !== 'blob:' || address.origin !== location.origin) {
      throw new Error('Ảnh tạm phải thuộc tab Zalo đã chọn.');
    }
    let response;
    try {
      response = await fetch(address.href, {signal: AbortSignal.timeout(60000)});
    } catch {
      throw new Error('Ảnh tạm đã hết hiệu lực. Mở ảnh trong Zalo rồi bấm Xem trước lại.');
    }
    if (!response.ok) throw new Error('Zalo chưa tải được ảnh tạm.');
    const blob = await response.blob();
    if (!blob.size) throw new Error('Ảnh tạm chưa có dữ liệu.');
    if (blob.size > 12 * 1024 * 1024) throw new Error('Ảnh vượt 12 MB.');
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error('Không đọc được dữ liệu ảnh tạm.'));
      reader.readAsDataURL(blob);
    });
    return {dataUrl};
  } catch (error) {
    return {error: error.message || 'Không đọc được ảnh tạm từ Zalo.'};
  }
}

async function readPhotoData(photo, signal) {
  if (!photo.url) throw new Error('Zalo chưa tải đường dẫn ảnh. Cuộn qua album trong chat rồi thử quét lại.');
  const url = new URL(photo.url);
  if (url.protocol === 'blob:' && url.origin === 'https://chat.zalo.me') {
    const [execution] = await chrome.scripting.executeScript({
      target: {tabId: sourceTabId}, world: 'MAIN', func: readZaloBlob, args: [url.href]
    });
    const result = execution?.result;
    if (!result?.dataUrl) {
      throw new Error(result?.error || 'Không lấy được ảnh tạm. Hãy giữ tab Zalo nguồn mở và thử lại.');
    }
    return result.dataUrl;
  }
  if (url.protocol !== 'https:' || !/(^|\.)(zadn\.vn|zdn\.vn|zalo\.me)$/.test(url.hostname)) {
    const source = url.hostname ? url.protocol + '//' + url.hostname : url.protocol;
    throw new Error('Địa chỉ ảnh không được hỗ trợ (' + source + ').');
  }
  const timeout = AbortSignal.timeout(60000);
  const image = await fetch(url.href, {credentials: 'omit', redirect: 'error',
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout});
  if (!image.ok) throw new Error('Máy chủ ảnh trả về HTTP ' + image.status + '.');
  const blob = await image.blob();
  if (!blob.size) throw new Error('Ảnh chưa có dữ liệu.');
  if (blob.size > 12 * 1024 * 1024) throw new Error('Ảnh vượt 12 MB.');
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('Không đọc được dữ liệu ảnh.'));
    reader.readAsDataURL(blob);
  });
}

async function readZaloViewerPhoto(id, runId) {
  const chat = document.getElementById('messageViewScroll');
  const [, , chatId] = id.split('.');
  const stillInChat = () => chat && chat === document.getElementById('messageViewScroll') &&
    document.querySelector('#conversationList .conv-item.selected')
      ?.closest('[anim-data-id]')?.getAttribute('anim-data-id') === chatId;
  const cancelled = () => runId && globalThis.zaloOcrCancelledRun === runId;
  if (cancelled() || !stillInChat()) return {error: 'Chat đã đổi hoặc lượt quét đã dừng.'};
  const graphics = [...chat.querySelectorAll('[id^="img-"], [id^="image-mCntr_"]')];
  const target = graphics.find(node => node.id === 'img-' + id + '-MESSAGE_LIST'
    || node.id === 'img-' + id + '-MESSAGE_LIST_GROUP_PHOTO')
    || graphics.find(node => /^image-mCntr_\d+-/.test(node.id) && node.id.endsWith('-' + id.replaceAll('.', '-')));
  if (!target) return {error: 'Không tìm lại được ảnh trong album Zalo.'};
  const visibleImages = () => [...document.images].filter(img => !chat.contains(img) &&
    img.getClientRects().length && img.getBoundingClientRect().width >= 200 &&
    img.getBoundingClientRect().height >= 200);
  const originalImages = new Set(visibleImages());
  const thumbnail = target.matches('img') ? target : target.querySelector('img');
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const closeControls = () => [...document.querySelectorAll('button, [role="button"], [aria-label], [title]')]
    .filter(node => !chat.contains(node) && node.getClientRects().length &&
      /^(?:đóng(?: trình xem ảnh)?|close(?: image viewer)?)$/i.test(
        (node.getAttribute('aria-label') || node.title || '').trim()));
  const previousCloseControls = new Set(closeControls());
  let viewerOpened = false;
  let viewerBlocked = false;
  let viewerImage;
  async function readViewer() {
    target.scrollIntoView({block: 'center', behavior: 'instant'});
    if (cancelled() || !stillInChat()) return {error: 'Chat đã đổi hoặc lượt quét đã dừng.'};
    const rect = target.getBoundingClientRect();
    const hit = () => document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    const hitTarget = hit();
    if (!hitTarget) return {error: 'Không xác định được vị trí ảnh trong cửa sổ Zalo.'};
    if (!chat.contains(hitTarget)) return {viewerBlocked: true};
    (thumbnail || target).click();
    for (let attempt = 0; attempt < 80; attempt++) {
      await wait(250);
      if (cancelled() || !stillInChat()) return {error: 'Chat đã đổi hoặc lượt quét đã dừng.'};
      const pointTarget = hit();
      viewerOpened ||= Boolean(pointTarget && !chat.contains(pointTarget));
      const candidates = visibleImages().filter(img => !originalImages.has(img));
      if (candidates.length !== 1) continue;
      viewerImage = candidates[0];
      const url = viewerImage.currentSrc || viewerImage.src;
      if (Math.max(viewerImage.naturalWidth, viewerImage.naturalHeight) <= 320 || !url) continue;
      if (!url.startsWith('blob:https://chat.zalo.me/')) return {url};
      const response = await fetch(url, {signal: AbortSignal.timeout(30000)});
      if (!response.ok) throw new Error('Không tải được bản ảnh rõ trong Zalo.');
      const blob = await response.blob();
      if (!blob.size || blob.size > 12 * 1024 * 1024) throw new Error('Ảnh trống hoặc vượt 12 MB.');
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(new Error('Không đọc được bản ảnh rõ.'));
        reader.readAsDataURL(blob);
      });
      return {dataUrl};
    }
    return {error: viewerOpened
      ? 'Zalo đã mở trình xem nhưng chưa tải ảnh rõ để OCR. Nếu giữa màn hình chỉ có nút tải xuống, hãy tải ảnh về rồi quét tệp đã tải.'
      : 'Không mở được trình xem ảnh của Zalo.'};
  }
  let result;
  try {
    result = await readViewer();
  } finally {
    if ((viewerOpened || viewerImage) && stillInChat()) {
      const close = closeControls().filter(node => !previousCloseControls.has(node));
      if (close.length === 1) close[0].click();
      else (viewerImage || document.activeElement || document).dispatchEvent(
        new KeyboardEvent('keydown', {key: 'Escape', code: 'Escape', bubbles: true}));
      await wait(250);
      const rect = target.getBoundingClientRect();
      const pointTarget = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      viewerBlocked = Boolean(pointTarget && !chat.contains(pointTarget));
    }
  }
  return viewerBlocked ? {viewerBlocked: true} : result;
}

async function submitPhoto(photo, sender, dataUrl, signal) {
  const blob = await (await fetch(dataUrl)).blob();
  const form = new FormData();
  form.set('sender', sender);
  form.set('conversation', photo.conversation);
  form.set('sent_at', photo.sent);
  form.set('zalo_photo_id', photo.id);
  if (photo.scanBatch) form.set('scan_batch', photo.scanBatch);
  if (photo.closingMarker) form.set('closing_marker', photo.closingMarker);
  if (photo.reverseLookup) {
    form.set('reverse_lookup', 'true');
    form.set('reverse_matching', photo.reverseLookup);
  }
  form.set('image', blob, 'zalo.jpg');
  const timeout = AbortSignal.timeout(ocrTimeoutMinutes * 60000);
  try {
    const response = await fetch(new URL('/api/nhan-anh', ocrPage), {
      method: 'POST', headers: {'X-Zalo-OCR-Extension': '1'}, body: form, redirect: 'error',
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout
    });
    const result = await response.json();
    if (!response.ok && !result.thumbnail) throw new Error(result.error || 'Không quét được ảnh.');
    return result;
  } catch (error) {
    if (timeout.aborted && !signal?.aborted) {
      throw new Error('Máy chủ OCR chưa trả kết quả sau ' + ocrTimeoutMinutes + ' phút.');
    }
    throw error;
  }
}

function selectedPhotos() {
  if (!preview) return [];
  return preview.isGroup
    ? preview.photos.filter(photo => photo.senderId === groupSender.value)
    : preview.photos;
}

function setResultDay(day) {
  resultDay = day || '';
  const link = document.getElementById('results-link');
  if (typeof requireScanServer === 'function' && !queuedScanOrigin) {
    link.removeAttribute('href');
    return;
  }
  const resultsPage = typeof queuedScanOrigin !== 'undefined' && queuedScanOrigin
    ? queuedScanOrigin + '/nhan-anh' : ocrPage;
  link.href = resultDay ? resultsPage + '?day=' + resultDay : resultsPage;
}
document.addEventListener('scan-server-saved', () => setResultDay(resultDay));

function clearPreview() {
  preview = null;
  scan.disabled = true;
  groupSenderField.hidden = true;
  document.getElementById('sender-hint').hidden = true;
  sample.hidden = true;
  status.textContent = '';
}

clearDraft.addEventListener('click', async () => {
  await ready;
  if (busy) return;
  busy = clearDraft.disabled = check.disabled = true;
  const inputs = Array.from(form.querySelectorAll('input, select'));
  inputs.forEach(input => { input.disabled = true; });
  try {
    await Promise.all([
      chrome.storage.local.remove('scannerDraft:' + sourceTabId),
      chrome.storage.session.remove(scanStateKey())
    ]);
    for (const field of draftFields) document.getElementById(field).value = '';
    clearPreview();
    groupSender.replaceChildren();
    sample.removeAttribute('src');
    logEntries = [];
    errorEntries = [];
    showLog();
    showErrorLog();
    setResultDay('');
    document.getElementById('batch').reset();
    document.getElementById('generated-field').hidden = true;
    batchStatus.textContent = '';
    status.textContent = 'Đã xóa dữ liệu tạm.';
  } catch (error) {
    status.textContent = 'Không xóa được dữ liệu tạm. ' + error.message;
  } finally {
    inputs.forEach(input => { input.disabled = false; });
    busy = clearDraft.disabled = check.disabled = false;
  }
});

function showSenderOptions(selectedSender) {
  groupSender.replaceChildren();
  const senders = new Map();
  for (const photo of preview.photos) {
    senders.set(photo.senderId, (senders.get(photo.senderId) || 0) + 1);
  }
  if (senders.size > 1) groupSender.add(new Option('Chọn người theo ID và ảnh mẫu', ''));
  for (const [id, count] of senders) {
    groupSender.add(new Option('ID ' + id + ' · ' + count + ' ảnh', id));
  }
  if (senders.has(selectedSender)) groupSender.value = selectedSender;
  groupSenderField.hidden = !preview.isGroup || !senders.size;
  document.getElementById('sender-hint').hidden = groupSenderField.hidden;
}

function renderPreview() {
  if (!preview) return;
  const photos = selectedPhotos();
  const daily = new Map();
  for (const photo of photos) {
    const day = photo.sent.slice(0, 10);
    daily.set(day, (daily.get(day) || 0) + 1);
  }
  const days = Array.from(daily).sort().map(([day, count]) => day + ' · ' + count + ' ảnh');
  const needsSender = preview.isGroup && preview.photos.length && !groupSender.value;
  status.textContent = 'Vùng ' + preview.markerTimes.join(' đến ') + '. '
    + (needsSender ? 'Hãy chọn người gửi trong nhóm.' : photos.length + ' ảnh giữa hai mã mốc. ' + days.join(' / '))
    + (preview.future ? ' Có ' + preview.future + ' ảnh giờ tương lai đã bỏ qua.' : '');
  scan.disabled = !photos.length;
  sample.hidden = true;
  if (preview.isGroup && photos[0]?.url) {
    try {
      const url = new URL(photos[0].url);
      if (url.protocol === 'https:' && /(^|\.)(zadn\.vn|zdn\.vn|zalo\.me)$/.test(url.hostname)) {
        sample.src = url.href;
        sample.hidden = false;
      }
    } catch {
      sample.removeAttribute('src');
    }
  }
}

form.addEventListener('input', event => {
  if (draftFields.includes(event.target.id)) saveDraft();
  if (['sender', 'conversation', 'group-sender'].includes(event.target.id)) {
    renderPreview();
  } else {
    clearPreview();
  }
  saveState();
});

async function runManualScanOperation(operation) {
  try {
    await ready;
    await navigator.locks.request('zalo-ocr-batch', {ifAvailable: true}, async lock => {
      if (typeof requireScanServer === 'function') {
        if ((await chrome.storage.local.get('autoScan')).autoScan) {
          status.textContent = 'Tắt tự quét trước khi chạy thử.';
          return;
        }
        if (!scanServerConnected) return;
      }
      if (!lock || busy) {
        status.textContent = 'Zalo đang bận với lượt quét hoặc thông báo. Hãy thử lại khi xong.';
        return;
      }
      await operation();
    });
  } catch (error) {
    status.textContent = error.message;
  }
}

async function previewCurrentChat(automatic) {
  busy = true;
  clearPreview();
  const inputs = [...form.querySelectorAll('input, select')];
  inputs.forEach(input => { input.disabled = true; });
  check.disabled = clearDraft.disabled = findMarkers.disabled = runBatch.disabled = true;
  try {
    const [older, newer] = markerValues();
    const sender = document.getElementById('sender').value.trim();
    if (!sender && !automatic) throw new Error('Hãy nhập tên người gửi.');
    log('Đang đọc vùng giữa hai mã mốc.');
    await resolveZaloSource();
    const range = await readCurrentChat(automatic ? '' : older, automatic ? '' : newer);
    if (!markerValues().every((value, index) => value === [older, newer][index])) {
      throw new Error('Hai mã mốc đã thay đổi. Bấm Xem trước lại.');
    }
    if (automatic) {
      document.getElementById('older').value = range.markers[0];
      document.getElementById('newer').value = range.markers[1];
      document.getElementById('sender').value = range.isGroup ? '' : range.conversation;
      document.getElementById('conversation').value = range.conversation;
      saveDraft();
    }
    preview = range;
    showSenderOptions();
    renderPreview();
    log('Đã tìm thấy ' + preview.photos.length + ' ảnh trong vùng. ' + status.textContent);
  } catch (error) {
    status.textContent = error.message;
    log('Xem trước thất bại — ' + error.message);
  } finally {
    busy = false;
    inputs.forEach(input => { input.disabled = false; });
    check.disabled = clearDraft.disabled = findMarkers.disabled = runBatch.disabled = false;
    saveState();
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  return runManualScanOperation(() => previewCurrentChat(false));
});
findMarkers.addEventListener('click', () => runManualScanOperation(() => previewCurrentChat(true)));

async function checkOcrPage(requireBatch = false, reverseLookup = false) {
  if (typeof requireScanServer === 'function') return requireScanServer();
  let capabilities;
  try {
    const response = await fetch(new URL('/api/nhan-anh/capabilities', ocrPage), {
      signal: AbortSignal.timeout(15000), cache: 'no-store', redirect: 'error'
    });
    capabilities = response.ok ? await response.json().catch(() => null) : null;
  } catch {
    throw new Error('Không kết nối được máy chủ OCR ở cổng 5000. Mở chay_bot.cmd rồi quét lại.');
  }
  if (capabilities?.extension_upload !== true ||
      (requireBatch && (capabilities.scan_batch !== true || capabilities.thumbnail_guard !== true)) ||
      (reverseLookup && capabilities.reverse_lookup !== true) ||
      (reverseLookup === 'soft' && capabilities.reverse_soft_matching !== true)) {
    throw new Error('Máy chủ OCR đang chạy bản cũ. Hãy dừng cửa sổ OCR cũ rồi mở lại chay_bot.cmd.');
  }
}

async function scanPhotos(run, batch, output, signal) {
  if (typeof requireScanServer === 'function') {
    if (!batch.scanBatch) throw new Error('Chưa có mốc #OCR hợp lệ để gửi ảnh lên máy chủ.');
    return scanQueuedPhotos(run, batch, output, signal);
  }
  let added = 0, duplicates = 0, failures = 0, blank = 0;
  let firstError = '', day = '';
  for (const [index, photo] of batch.photos.entries()) {
    if (signal?.aborted) break;
    const photoDay = photo.sent.slice(0, 10);
    if (photoDay > day) day = photoDay;
    const label = 'Ảnh ' + (index + 1) + '/' + batch.photos.length + ' · ' + photo.sent.replace('T', ' ');
    const remaining = ' · Dự trù còn ' + (batch.photos.length - index) * plannedMinutesPerPhoto + ' phút';
    output.textContent = label + ' · Đang tải…' + remaining;
    log(label + ' · Đang tải ảnh.');
    try {
      const dataUrl = await readPhotoData(photo, signal);
      if (signal?.aborted) break;
      output.textContent = label + ' · Đang OCR và lưu bằng chứng…' + remaining;
      log(label + ' · Đã tải ảnh, đang OCR và lưu bằng chứng.');
      const upload = {
        id: photo.id, sent: photo.sent, conversation: batch.conversation, scanBatch: batch.scanBatch,
        closingMarker: batch.closingMarker,
        reverseLookup: batch.reverseLookup
      };
      const sender = batch.isGroup ? photo.senderName || 'Người gửi ' + photo.senderId : batch.sender;
      let result = await submitPhoto(upload, sender, dataUrl, signal);
      if (signal?.aborted) break;
      if (result.thumbnail) {
        output.textContent = label + ' · Đang tải bản ảnh rõ trong Zalo…' + remaining;
        log(output.textContent);
        try {
          const full = await runInZalo(readZaloViewerPhoto, [photo.id, run.id]);
          if (signal?.aborted) break;
          if (full.viewerBlocked) {
            failures++;
            const message = 'Trình xem Zalo đang che cuộc trò chuyện. Bấm X góc trên để đóng rồi quét lại. '
              + (batch.photos.length - index - 1) + ' ảnh sau chưa được thử.';
            firstError = message;
            log(label + ' · ' + message);
            break;
          }
          const temporaryCopy = full.dataUrl || await readPhotoData(full, signal);
          if (signal?.aborted) break;
          result = await submitPhoto(upload, sender, temporaryCopy, signal);
        } catch (error) {
          throw new Error(result.error + ' ' + error.message);
        }
        if (signal?.aborted) break;
      }
      if (result.error) throw new Error(result.error);
      if (result.duplicate) {
        if (batch.scanBatch) throw new Error('Máy chủ OCR trả kết quả cũ. Hãy khởi động lại chay_bot.cmd.');
        duplicates++;
        log(label + ' · Đã lưu từ trước, giữ nguyên số đếm.');
      } else if (result.code) {
        added++;
        log(label + ' · Có mã ' + result.code + ', đã lưu bằng chứng #' + result.id + '.');
        if (batch.reverseLookup && result.quickcode !== 'counted') {
          log(label + (result.quickcode === 'pending' ? ' · Chờ đồng bộ QuickCode.'
            : ' · QuickCode chưa có mục khớp duy nhất.'));
        }
      } else {
        blank++;
        log(label + ' · Chưa tìm thấy mã, đã lưu bằng chứng #' + result.id + '.');
      }
      batch.scanned?.add(photo.id);
    } catch (error) {
      if (signal?.aborted) break;
      failures++;
      if (!firstError) firstError = error.message || 'Không đọc được ảnh.';
      log(label + ' · Lỗi — ' + (error.message || 'Không đọc được ảnh.'));
    }
  }
  return {added, duplicates, failures, blank, firstError, day};
}

function photoSummary({added, duplicates, failures, blank}, batchScan = false) {
  return added + (batchScan ? ' ảnh có mã · ' : ' ảnh có mã mới · ' + duplicates + ' ảnh đã ghi · ')
    + blank + ' ảnh chưa có mã · ' + failures + ' ảnh lỗi.';
}

async function scanPreview() {
  const queued = typeof requireScanServer === 'function';
  if (!preview) return;
  const sender = document.getElementById('sender').value.trim();
  const conversation = document.getElementById('conversation').value.trim();
  if (!sender || (preview.isGroup && !conversation)) {
    status.textContent = 'Hãy nhập tên người gửi và tên nhóm hoặc cuộc trò chuyện.';
    return;
  }
  const closingMarker = preview.markers?.at(-1) || '';
  const batch = {
    photos: selectedPhotos(), sender, conversation: conversation || 'Zalo Web · ' + sender,
    closingMarker: /^#OCR-(?:[A-Z0-9]{12}|[0-9]{6}-[A-Z0-9]{1,40}-[A-Z0-9]{2})$/.test(closingMarker) ? closingMarker : ''
  };
  if (!batch.photos.length) return;
  if (queued) {
    if (!batch.closingMarker) {
      status.textContent = 'Mốc mới phải là mốc #OCR hợp lệ để gửi ảnh lên máy chủ.';
      return;
    }
    batch.scanBatch = batch.closingMarker;
  }
  busy = true;
  scan.disabled = check.disabled = clearDraft.disabled = findMarkers.disabled = runBatch.disabled = runReverse.disabled = true;
  const inputs = Array.from(form.querySelectorAll('input, select'));
  inputs.forEach(input => { input.disabled = true; });
  try {
    log('Bắt đầu quét ' + batch.photos.length + ' ảnh của ' + batch.sender + ' trong ' + batch.conversation + '.');
    await checkOcrPage();
    const run = queued ? {id: crypto.randomUUID()} : {};
    if (queued && typeof retryQueuedUploads === 'function') {
      const resent = await retryQueuedUploads(run);
      if (resent) log('Đã gửi lại ' + resent + ' ảnh từ lượt trước.');
    }
    const result = await scanPhotos(run, batch, status);
    setResultDay(result.day);
    status.textContent = (queued
      ? result.progress + ' · ' + result.added + ' ảnh mới vào hàng đợi · ' + result.failures + ' ảnh lỗi.'
        + (result.deferred ? ' ' + result.deferred + ' ảnh chờ gửi lại ở lượt sau.' : '')
      : photoSummary(result) + ' Bấm Số liệu OCR và QuickCode để xem bằng chứng.')
      + (result.firstError ? ' Lỗi đầu tiên — ' + result.firstError : '');
    log(status.textContent);
  } catch (error) {
    status.textContent = error.message;
    log('Lượt quét dừng — ' + status.textContent);
  } finally {
    busy = false;
    inputs.forEach(input => { input.disabled = false; });
    check.disabled = clearDraft.disabled = findMarkers.disabled = runBatch.disabled = runReverse.disabled = false;
    scan.disabled = !selectedPhotos().length;
    saveState();
  }
}

scan.addEventListener('click', () => runManualScanOperation(scanPreview));

const runScheduledScan = setupBatchScanner();
