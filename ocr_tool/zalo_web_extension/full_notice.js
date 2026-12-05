const noticeGroupsKey = 'fullNoticeGroups';
const noticeGroupId = /^g[1-9]\d{0,24}$/;

async function quickCodeNoticeApi(origin, headers, group, signal, body) {
  const response = await fetch(origin + '/api/quickcode/full-notices/' + group, {
    method: body ? 'POST' : 'GET', headers: body ? {...headers, 'Content-Type': 'application/json'} : headers,
    body: body ? JSON.stringify(body) : undefined,
    signal, credentials: 'omit', cache: 'no-store', redirect: 'error'
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || 'Không kiểm tra được thông báo QuickCode.');
  return result;
}

function noticeGroupsFor(settings, origin) {
  const saved = settings[origin];
  const groups = Array.isArray(saved) ? saved : [saved];
  return groups.filter(group => noticeGroupId.test(group?.id || ''));
}

async function noticeSettings() {
  return (await chrome.storage.local.get(noticeGroupsKey))[noticeGroupsKey] || {};
}

const noticeGroupInput = document.getElementById('full-notice-group');
const noticeStatus = document.getElementById('full-notice-status');
const noticeList = document.getElementById('full-notice-groups');
const disableNotices = document.getElementById('disable-notice-group');
let pickedNoticeGroup;

async function refreshNoticeGroups() {
  await scanSettingsReady;
  const origin = queuedScanOrigin;
  const groups = noticeGroupsFor(await noticeSettings(), origin);
  if (origin !== queuedScanOrigin) return;
  noticeList.replaceChildren(...groups.map(group => {
    const item = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = group.name ? `${group.name} (${group.id})` : group.id;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = 'Gỡ';
    remove.setAttribute('aria-label', 'Gỡ nhóm ' + label.textContent);
    remove.addEventListener('click', () => void removeNoticeGroups(origin, group.id));
    item.append(label, remove);
    return item;
  }));
  document.getElementById('full-notice-empty').hidden = groups.length > 0;
  disableNotices.disabled = groups.length === 0;
}

function showNoticeError(error) {
  noticeStatus.textContent = error.message;
}

void refreshNoticeGroups().catch(showNoticeError);
document.addEventListener('scan-server-saved', () => {
  pickedNoticeGroup = undefined;
  noticeGroupInput.value = '';
  void refreshNoticeGroups().catch(showNoticeError);
});
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && changes[noticeGroupsKey]) void refreshNoticeGroups().catch(showNoticeError);
});

document.getElementById('pick-notice-group').addEventListener('click', async () => {
  try {
    await ready;
    if (busy) throw new Error('Dừng lượt quét trước khi chọn nhóm.');
    await resolveZaloSource();
    const result = await runInZalo(readChatList, ['current', 1, false]);
    const group = result.chats?.[0];
    if (!noticeGroupId.test(group?.id || '')) throw new Error('Hãy mở nhóm Zalo cần nhận thông báo.');
    pickedNoticeGroup = {id: group.id, name: group.name};
    noticeGroupInput.value = group.id;
    noticeStatus.textContent = 'Đã chọn nhóm ' + group.name + '. Bấm Thêm nhóm để lưu.';
  } catch (error) {
    noticeStatus.textContent = error.message;
  }
});

document.getElementById('save-notice-group').addEventListener('click', async () => {
  try {
    await scanSettingsReady;
    if (busy) throw new Error('Dừng lượt quét trước khi đổi nhóm thông báo.');
    const id = noticeGroupInput.value.trim();
    if (!noticeGroupId.test(id)) throw new Error('Nhập ID nhóm hoặc dùng nút Dùng nhóm đang mở.');
    const group = pickedNoticeGroup?.id === id ? pickedNoticeGroup : {id};
    await requireScanServer();
    const origin = queuedScanOrigin;
    const headers = queuedScanHeaders();
    await navigator.locks.request('zalo-ocr-notice-settings', async () => {
      const settings = await noticeSettings();
      const groups = noticeGroupsFor(settings, origin);
      if (groups.some(saved => saved.id === id)) throw new Error('Nhóm này đã có trong danh sách.');
      if (!scanServerConnected || origin !== queuedScanOrigin || headers.Authorization !== queuedScanHeaders().Authorization) {
        throw new Error('Kết nối máy chủ đã thay đổi. Hãy thêm lại nhóm.');
      }
      await quickCodeNoticeApi(origin, headers, id, AbortSignal.timeout(10000), {action: 'enable'});
      await chrome.storage.local.set({[noticeGroupsKey]: {...settings, [origin]: [...groups, group]}});
    });
    if (noticeGroupInput.value.trim() === id) noticeGroupInput.value = '';
    noticeStatus.textContent = 'Đã thêm nhóm ' + (group.name || group.id) + '.';
    await refreshNoticeGroups();
  } catch (error) {
    noticeStatus.textContent = error.message;
  }
});

async function removeNoticeGroups(origin, id) {
  try {
    await navigator.locks.request('zalo-ocr-notice-settings', async () => {
      const settings = await noticeSettings();
      const remaining = id ? noticeGroupsFor(settings, origin).filter(group => group.id !== id) : [];
      if (remaining.length) settings[origin] = remaining;
      else delete settings[origin];
      await chrome.storage.local.set({[noticeGroupsKey]: settings});
    });
    noticeStatus.textContent = id ? 'Đã gỡ nhóm ' + id + '.' : 'Đã tắt thông báo cho tất cả nhóm trên extension này.';
    await refreshNoticeGroups();
  } catch (error) {
    showNoticeError(error);
  }
}

disableNotices.addEventListener('click', () => void removeNoticeGroups(queuedScanOrigin));

async function deliverQuickCodeNotices(run) {
  if (!scanServerConnected || run.controller.signal.aborted) return;
  const origin = queuedScanOrigin;
  const headers = queuedScanHeaders();
  const connected = () => scanServerConnected && origin === queuedScanOrigin &&
    headers.Authorization === queuedScanHeaders().Authorization && !run.controller.signal.aborted;
  const errors = [];
  for (const group of noticeGroupsFor(await noticeSettings(), origin)) {
    if (!connected()) break;
    const isEnabled = async () => noticeGroupsFor(await noticeSettings(), origin).some(saved => saved.id === group.id);
    try {
      if (await isEnabled()) await deliverNoticeToGroup(run, group, origin, headers, connected, isEnabled);
    } catch (error) {
      errors.push((group.name || group.id) + ': ' + error.message);
    }
  }
  if (errors.length) {
    noticeStatus.textContent = errors.join(' · ');
    throw new Error(noticeStatus.textContent);
  }
}

async function deliverNoticeToGroup(run, group, origin, headers, connected, isEnabled) {
  const signal = AbortSignal.any([run.controller.signal, AbortSignal.timeout(20000)]);
  const {records} = await quickCodeNoticeApi(origin, headers, group.id, signal);
  if (!records.length || !connected()) return;
  await chrome.tabs.update(sourceTabId, {active: true});
  const openGroup = async target => {
    try { return (await runInZalo(openListedChat, [target, run.id])).opened === true; }
    catch { return false; }
  };
  let opened = await openGroup({id: group.id});
  if (!opened) {
    for (const category of ['Ưu tiên', 'Khác']) {
      if (!connected()) return;
      let list;
      try {
        list = await runInZalo(readChatList, [category, 100, false, run.id]);
      } catch {
        continue;
      }
      const target = list?.chats?.find(chat => chat.id === group.id);
      if (!target) continue;
      opened = await openGroup(target);
      if (opened) break;
    }
  }
  if (!opened) throw new Error('Không mở được nhóm đã cấu hình. Mở nhóm trong Zalo rồi thử lại.');

  for (const item of records) {
    if (!connected() || !await isEnabled()) break;
    const booking = await quickCodeNoticeApi(origin, headers, group.id, AbortSignal.timeout(10000), {action: 'claim', id: item.id});
    if (!booking.claimed) continue;
    let outcome;
    const canceled = !await isEnabled() || !connected();
    if (canceled) {
      outcome = {blocked: 'Đã dừng quét.'};
    } else {
      try {
        outcome = await runInZalo(sendQuickCodeNotice, [group.id, booking.record, run.id]);
      } catch {
        outcome = {uncertain: 'Chưa xác minh được thao tác gửi trên Zalo.'};
      }
    }
    const state = outcome?.sent ? 'sent' : outcome?.blocked ? 'release' : 'uncertain';
    const saved = await quickCodeNoticeApi(origin, headers, group.id, AbortSignal.timeout(10000), {
      action: state, id: item.id, claim: booking.claim
    });
    if (!saved.ok) throw new Error('Không lưu được kết quả gửi. Kiểm tra nhóm trước khi gửi lại.');
    if (canceled) return;
    if (state !== 'sent') throw new Error(outcome?.blocked || outcome?.uncertain || 'Kiểm tra nhóm trước khi gửi lại.');
    log('Đã báo ' + (group.name || group.id) + ': @All ngưng ' + booking.record);
    noticeStatus.textContent = 'Đã gửi thông báo tới ' + (group.name || group.id) + '.';
  }
}

document.addEventListener('DOMContentLoaded', () => {
  let lastError = '';
  setInterval(() => {
    if (busy || !scanServerConnected || autoScanEnabled) return;
    void navigator.locks.request('zalo-ocr-batch', {ifAvailable: true}, async lock => {
      if (!lock || busy) return;
      if (!noticeGroupsFor(await noticeSettings(), queuedScanOrigin).length) return;
      if ((await chrome.storage.local.get('autoScan')).autoScan || busy || !scanServerConnected) return;
      busy = true;
      try {
        await resolveZaloSource();
        await deliverQuickCodeNotices({id: crypto.randomUUID(), controller: new AbortController()});
        lastError = '';
      } catch (error) {
        if (lastError !== error.message) log('Thông báo QuickCode: ' + error.message);
        lastError = error.message;
      } finally {
        busy = false;
      }
    }).catch(error => { noticeStatus.textContent = error.message; });
  }, 30000);
}, {once: true});

async function sendQuickCodeNotice(chatId, record, runId) {
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = element => Boolean(element?.getClientRects().length);
  const normalize = text => (text || '').replace(/[\u200b\ufeff]/g, '').replace(/\s+/g, ' ').trim();
  const allLabel = text => /^@?(?:all|tất cả(?: thành viên)?|mọi người)$/i.test(normalize(text));
  const chat = document.getElementById('messageViewScroll');
  const isTarget = () => /^g[1-9]\d{0,24}$/.test(chatId) && chat &&
    document.getElementById('messageViewScroll') === chat &&
    document.querySelector('#conversationList .conv-item.selected')
      ?.closest('[anim-data-id]')?.getAttribute('anim-data-id') === chatId;
  const stopped = () => runId && globalThis.zaloOcrCancelledRun === runId;
  const composer = () => document.querySelector('#chatViewContainer #chatInput');
  const getEditor = () => [...(composer()?.querySelectorAll(
    '#chat-input-content-id #richInput, .chat-input-content [contenteditable], #chat-input-content-id [contenteditable]'
  ) || [])].find(element => element.isContentEditable && visible(element));
  const text = () => normalize(getEditor()?.textContent);
  const hasExtras = () => [...(composer()?.querySelectorAll('.quote-input, .input-preview-area, .chat-box-input__link-preview--icon') || [])].some(visible);
  function mention(editor) {
    if (!editor) return null;
    const token = '[contenteditable="false"], [data-mention-id], [data-mention], [data-type="mention"], [class*="mention" i]';
    return [...editor.querySelectorAll(token)].find(node => allLabel(node.textContent)) ||
      [...editor.querySelectorAll('span, a')].find(node => allLabel(node.textContent));
  }
  if (!isTarget() || stopped() || !getEditor() || text() || hasExtras()) {
    return {blocked: 'Chưa xác nhận được nhóm hoặc ô soạn có bản nháp.'};
  }
  function focusEnd(editor, tag) {
    editor.focus();
    const selection = document.getSelection();
    if (!selection || document.activeElement !== editor) return false;
    let tail = editor;
    while (tail.lastChild && tail !== tag && tail.lastChild.nodeName !== 'BR') tail = tail.lastChild;
    if (tail === tag && tag.parentNode) {
      selection.collapse(tag.parentNode, Array.from(tag.parentNode.childNodes).indexOf(tag) + 1);
    } else {
      selection.collapse(tail, tail.nodeType === 3 ? tail.length : tail.childNodes.length - (tail.lastChild?.nodeName === 'BR' ? 1 : 0));
    }
    return true;
  }
  const draftTexts = new Set(['@']);
  function clearOwnDraft() {
    const editor = getEditor();
    if (!isTarget() || !editor || !draftTexts.has(text()) || hasExtras() || !focusEnd(editor, mention(editor))) return;
    const selection = document.getSelection();
    if (!document.createRange) {
      document.execCommand('delete');
      return;
    }
    const range = document.createRange();
    range.selectNodeContents(editor);
    selection.removeAllRanges();
    selection.addRange(range);
    document.execCommand('delete');
  }
  if (focusEnd(getEditor())) document.execCommand('insertText', false, '@');
  let option;
  const optionSelector = '[role="option"], [class*="mention" i] [class*="item" i], [class*="mention-item" i]';
  for (let attempt = 0; attempt < 10 && isTarget() && !stopped() && text() === '@'; attempt++) {
    const candidates = [...document.querySelectorAll(optionSelector)].filter(node =>
      visible(node) && !getEditor()?.contains(node) &&
      (allLabel(node.textContent) || [...node.querySelectorAll('span,div')].some(label => allLabel(label.textContent))));
    const distinct = candidates.filter(node => !candidates.some(other => other !== node && other.contains(node)));
    if (distinct.length === 1) { option = distinct[0]; break; }
    await wait(180);
  }
  if (!option || !isTarget() || stopped() || text() !== '@') {
    clearOwnDraft();
    return {blocked: 'Không thấy một lựa chọn @All của Zalo. Kiểm tra quyền nhắc cả nhóm.'};
  }
  option.click();
  let tag;
  for (let attempt = 0; attempt < 12 && isTarget() && !stopped(); attempt++) {
    await wait(150);
    tag = mention(getEditor());
    if (tag && text() === normalize(tag.textContent)) break;
  }
  const tagText = text();
  if (allLabel(tagText)) draftTexts.add(tagText);
  if (!isTarget() || stopped() || !tag || tagText !== normalize(tag.textContent)) {
    clearOwnDraft();
    return {blocked: 'Zalo chưa tạo được thẻ @All thật trong ô soạn.'};
  }
  const suffix = ' ngưng ' + normalize(record);
  const expected = tagText + suffix;
  draftTexts.add(expected);
  if (focusEnd(getEditor(), tag)) document.execCommand('insertText', false, suffix);
  await wait(250);
  if (isTarget() && !stopped() && !hasExtras() && text() === tagText) {
    const editor = getEditor();
    const currentTag = mention(editor);
    if (currentTag && focusEnd(editor, currentTag)) {
      const data = new DataTransfer();
      data.setData('text/plain', suffix);
      editor.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
      await wait(350);
    }
  }
  const send = composer()?.querySelector('.send-msg-btn');
  if (!isTarget() || stopped() || !mention(getEditor()) || text() !== expected || hasExtras() ||
      !visible(send) || send.disabled || send.getAttribute('aria-disabled') === 'true') {
    clearOwnDraft();
    return {blocked: 'Tin nhắn chưa sẵn sàng. Kiểm tra ô soạn trước khi thử lại.'};
  }
  const messages = () => [...chat.querySelectorAll('[id^="bb_msg_id_"]')];
  const before = new Set(messages().map(row => row.id));
  send.click();
  for (let attempt = 0; attempt < 16; attempt++) {
    await wait(300);
    if (!isTarget()) break;
    if (!text() && messages().some(row => !before.has(row.id) &&
        row.matches('.chat-message.me:not(.failed)') && normalize(row.textContent).includes(expected))) {
      return {sent: true};
    }
  }
  return {uncertain: 'Đã bấm gửi nhưng chưa xác nhận tin xuất hiện. Kiểm tra nhóm, extension sẽ không tự gửi lặp.'};
}
