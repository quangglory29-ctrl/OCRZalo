async function readChatList(category, limit, skipGroups, runId) {
  try {
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const getList = () => document.getElementById('conversationList');
    const list = getList();
    if (!list) throw new Error('Hãy mở danh sách trò chuyện trên Zalo Web.');
    if (runId && globalThis.zaloOcrCancelledRun === runId) throw new Error('Đã dừng khẩn cấp.');
    if (category === 'current') {
      const row = list.querySelector('.conv-item.selected');
      const id = row?.closest('[anim-data-id]')?.getAttribute('anim-data-id');
      const name = row?.querySelector('.conv-item-title__name')?.textContent.trim();
      if (!id || !name) throw new Error('Hãy mở cuộc trò chuyện muốn quét trên Zalo Web.');
      if (skipGroups && id.startsWith('g')) return {chats: [], skippedGroups: 1};
      return {chats: [{id, name}]};
    }
    let categoryTab;
    for (let section = list.parentElement; section && section !== document.body; section = section.parentElement) {
      const candidates = [...section.querySelectorAll('.tab-main .tab-item')]
        .filter(tab => !list.contains(tab) && tab.getClientRects().length)
        .filter(tab => [...tab.querySelectorAll('div-b14')].some(label => label.textContent.trim() === category));
      if (candidates.length === 1) {
        categoryTab = candidates[0];
        break;
      }
      if (candidates.length > 1) break;
    }
    if (!categoryTab) throw new Error('Không xác định được mục ' + category + ' trên Zalo Web.');
    if (!categoryTab.classList.contains('selected')) categoryTab.click();
    await wait(650);

    const activeList = getList();
    if (!categoryTab.classList.contains('selected')) throw new Error('Chưa chuyển được sang mục ' + category + '.');
    if (!activeList) throw new Error('Zalo chưa tải danh sách của mục ' + category + '.');
    const scrollNodes = [];
    for (let node = activeList; node && node !== document.body; node = node.parentElement) {
      if (node.clientHeight > 0 && /auto|scroll|overlay/.test(getComputedStyle(node).overflowY)) {
        scrollNodes.push(node);
      }
    }
    const scroll = scrollNodes.find(node => node.scrollHeight > node.clientHeight + 1) || scrollNodes[0];
    if (scroll) scroll.scrollTop = 0;
    await wait(350);
    const chats = new Map();
    const groups = new Set();
    const rowId = row => row.closest('[anim-data-id]').getAttribute('anim-data-id');
    let stagnant = 0;
    for (let page = 0; page < limit + 4; page++) {
      if (runId && globalThis.zaloOcrCancelledRun === runId) throw new Error('Đã dừng khẩn cấp.');
      if (!activeList.isConnected || !categoryTab.classList.contains('selected')) {
        throw new Error('Danh sách chat đã đổi. Hãy thử lại.');
      }
      const offset = scroll?.scrollTop || 0;
      const countBefore = chats.size;
      const rows = [...activeList.querySelectorAll('[anim-data-id] .conv-item')];
      rows.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
      // Ignore chats that move above the last row already collected while the list scrolls.
      const lastCollected = rows.findLastIndex(row => chats.has(rowId(row)));
      for (const row of rows.slice(lastCollected + 1)) {
        const id = rowId(row);
        const name = row.querySelector('.conv-item-title__name')?.textContent.trim();
        if (!/^(?:g)?\d+$/.test(id) || !name || chats.has(id)) continue;
        if (skipGroups && id.startsWith('g')) {
          groups.add(id);
          continue;
        }
        chats.set(id, {id, name, offset});
        if (chats.size === limit) break;
      }
      if (chats.size === limit || !scroll) break;
      stagnant = countBefore === chats.size && offset >= scroll.scrollHeight - scroll.clientHeight - 1
        ? stagnant + 1 : 0;
      if (stagnant >= 2) break;
      scroll.scrollTop = offset + Math.max(1, Math.floor(scroll.clientHeight * 0.75));
      await wait(350);
    }
    return {chats: [...chats.values()], skippedGroups: groups.size};
  } catch (error) {
    return {error: error.message};
  }
}

async function openListedChat(target, runId) {
  try {
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const getList = () => document.getElementById('conversationList');
    const list = getList();
    if (!list) throw new Error('Danh sách chat không còn mở.');
    const rowForTarget = () => [...(getList()?.querySelectorAll('[anim-data-id] .conv-item') || [])].find(row =>
      row.closest('[anim-data-id]').getAttribute('anim-data-id') === target.id);
    if (!rowForTarget()) {
      for (let node = list; node && node !== document.body; node = node.parentElement) {
        if (node.scrollHeight > node.clientHeight + 1 &&
            /auto|scroll|overlay/.test(getComputedStyle(node).overflowY)) {
          node.scrollTop = target.offset;
          break;
        }
      }
      await wait(350);
      if (!rowForTarget()) {
        // Sending a marker moves that chat to the top and can shift later rows.
        for (let node = list; node && node !== document.body; node = node.parentElement) {
          if (node.scrollHeight <= node.clientHeight + 1 ||
              !/auto|scroll|overlay/.test(getComputedStyle(node).overflowY)) continue;
          for (let page = 0; page < 100 && !rowForTarget(); page++) {
            if (runId && globalThis.zaloOcrCancelledRun === runId) return {error: 'Đã dừng khẩn cấp.'};
            const previousOffset = node.scrollTop;
            node.scrollTop = page === 0 ? 0 : previousOffset + Math.max(1, node.clientHeight * 0.75);
            await wait(200);
            if (page > 0 && node.scrollTop === previousOffset) break;
          }
          break;
        }
      }
    }
    const row = rowForTarget();
    if (!row) throw new Error('Không tìm thấy chat đã chọn trong danh sách.');
    const alreadySelected = row.classList.contains('selected');
    const messageIds = () => Array.from(
      document.getElementById('messageViewScroll')?.querySelectorAll('[id^="bb_msg_id_"]') || [], message => message.id
    );
    const previousIds = new Set(messageIds());
    if (runId && globalThis.zaloOcrCancelledRun === runId) return {error: 'Đã dừng khẩn cấp.'};
    if (!alreadySelected) row.click();
    for (let attempt = 0; attempt < 24; attempt++) {
      await wait(250);
      if (runId && globalThis.zaloOcrCancelledRun === runId) return {error: 'Đã dừng khẩn cấp.'};
      const ids = messageIds();
      // Zalo can reuse the message container when switching conversations.
      if (rowForTarget()?.classList.contains('selected') && ids.length &&
          (alreadySelected || ids.every(id => !previousIds.has(id)))) {
        return {opened: true};
      }
    }
    throw new Error('Không xác nhận được chat đã mở và tải tin nhắn.');
  } catch (error) {
    return {error: error.message};
  }
}

async function sendScanMarker(chatId, marker, tailId, reuseDraft = false, runId) {
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const cancelled = () => runId && globalThis.zaloOcrCancelledRun === runId;
  const requireUnchangedTail = tailId !== null;
  const chat = document.getElementById('messageViewScroll');
  const selectedChatId = () => document.querySelector('#conversationList .conv-item.selected')
    ?.closest('[anim-data-id]')?.getAttribute('anim-data-id');
  const messageRows = () => [...chat.querySelectorAll('[id^="bb_msg_id_"]')];
  const isTarget = () => {
    if (!chat || chat !== document.getElementById('messageViewScroll')) return false;
    const selected = selectedChatId();
    if (selected) return selected === chatId;
    // The sidebar can unmount its selected row while OCR runs. The exact
    // message already verified in this conversation can still identify it.
    return Boolean(tailId && messageRows().some(row => row.id === tailId));
  };
  const markerRow = () => [...chat.querySelectorAll('[id^="bb_msg_id_"].chat-message.me')].find(row => {
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    let found = false;
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (node.parentElement?.closest('.quote-banner')) continue;
      const text = node.textContent.trim();
      if (/^(?:tin nhắn (?:đã được|đã bị|đã) thu hồi|message (?:was |has been )?recalled)[.!]?$/i.test(text)) return false;
      if (text === marker) found = true;
    }
    return found;
  });
  const visible = element => element?.getClientRects().length > 0;
  if (cancelled()) return {blocked: 'Đã dừng khẩn cấp.'};
  if (!/^g?\d+$/.test(chatId) || !/^(?:#OCR-[A-Z0-9]{12}|#OCRERROR\{#OCR-[A-Z0-9]{12}\})$/.test(marker)) {
    return {blocked: 'ID chat hoặc mã mốc không hợp lệ.'};
  }
  if (!isTarget()) {
    return {blocked: selectedChatId()
      ? 'Zalo đang mở chat khác với chat đã quét. Mốc chưa được gửi.'
      : 'Zalo không còn hiển thị tin nhắn cuối đã quét. Mốc chưa được gửi.'};
  }
  const newest = document.querySelector('#chatViewContainer .btn-jump-new-msg');
  if (visible(newest)) {
    newest.click();
    await wait(600);
  }
  if (cancelled()) return {blocked: 'Đã dừng khẩn cấp.'};
  if (!isTarget()) return {blocked: 'Chat đã đổi trước khi gửi mốc.'};
  if (tailId === null) tailId = messageRows().at(-1)?.id;
  const existing = markerRow();
  if (existing && !existing.classList.contains('failed')) return {sent: true};
  if (existing) {
    return {uncertain: 'Chưa xác nhận được mốc ' + marker + '. Kiểm tra tin nhắn trong chat và gửi lại đúng mốc nếu cần.'};
  }
  const atScannedTail = () => isTarget() && messageRows().at(-1)?.id === tailId;
  const chatChanged = 'Chat đã có thay đổi sau khi quét. Chạy lại để kiểm tra phần mới trước khi gửi mốc.';
  if (!tailId || (requireUnchangedTail && !atScannedTail())) return {blocked: chatChanged, tailChanged: true};
  const composer = document.querySelector('#chatViewContainer #chatInput');
  const getEditor = () => {
    const content = composer?.querySelector('#chat-input-content-id, .chat-input-content');
    return [...(content?.querySelectorAll('#richInput, [contenteditable="true"], [contenteditable="plaintext-only"]') || [])]
      .find(visible);
  };
  const hasExtras = () => [...(composer?.querySelectorAll('.quote-input, .input-preview-area, .chat-box-input__link-preview--icon') || [])]
    .some(visible);
  const editorText = () => getEditor()?.textContent.replace(/[\u200b\ufeff]/g, '').trim();
  const emptyEditor = () => isTarget() && !editorText() && !hasExtras() ? getEditor() : null;
  const existingDraft = reuseDraft && editorText() === marker && !hasExtras();
  const editor = existingDraft ? getEditor() : emptyEditor();
  if (!editor) {
    return {blocked: getEditor()
      ? 'Ô soạn có nội dung nháp hoặc chat đã đổi.'
      : 'Không tìm thấy ô soạn tin của Zalo trong chat này.'};
  }
  if (!existingDraft) {
    editor.focus();
    if (emptyEditor() === editor && document.activeElement === editor && editor.isContentEditable) {
      const selection = document.getSelection();
      if (selection && (!editor.contains(selection.anchorNode) || !selection.isCollapsed)) {
        selection.collapse(editor, 0);
      }
      document.execCommand('insertText', false, marker);
      await wait(250);
    }
  }
  const pasteTarget = emptyEditor();
  if (cancelled()) return {blocked: 'Đã dừng khẩn cấp.'};
  if (pasteTarget) {
    // Zalo can handle paste even when the side panel keeps keyboard focus.
    const data = new DataTransfer();
    data.setData('text/plain', marker);
    pasteTarget.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
    await wait(350);
  }
  const send = composer.querySelector('.send-msg-btn');
  if (isTarget() && getEditor() && !editorText()) {
    return {blocked: 'Zalo chưa nhận mã vào ô soạn tin. Bạn có thể gửi mốc thủ công và dùng Tự tìm hai mốc.'};
  }
  if (!isTarget() || editorText() !== marker || hasExtras() || !visible(send) ||
      send.disabled || send.getAttribute('aria-disabled') === 'true') {
    return {uncertain: 'Tiện ích chưa bấm gửi mốc ' + marker + '. Nếu mốc đang ở ô soạn, hãy gửi nó rồi chạy lại.'};
  }
  if (requireUnchangedTail && !atScannedTail()) return {blocked: chatChanged, tailChanged: true};
  if (cancelled()) return {blocked: 'Đã dừng khẩn cấp.'};
  send.click();
  for (let attempt = 0; attempt < 20; attempt++) {
    await wait(300);
    if (!isTarget()) break;
    const row = markerRow();
    if (row?.classList.contains('failed')) break;
    if (row && !editorText() && attempt >= 2) return {sent: true};
  }
  return {uncertain: 'Chưa xác nhận Zalo đã gửi mốc ' + marker + '. Kiểm tra chat rồi chạy lại.'};
}

function makeScanMarker() {
  const date = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Ho_Chi_Minh', day: '2-digit', month: '2-digit', year: 'numeric'
  }).format(new Date()).replaceAll('/', '');
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let suffix = '';
  while (suffix.length < 4) {
    for (const byte of crypto.getRandomValues(new Uint8Array(4))) {
      if (byte < 252) suffix += alphabet[byte % alphabet.length];
      if (suffix.length === 4) break;
    }
  }
  return '#OCR-' + date + suffix;
}

function setupBatchScanner() {
  let stopRequested = false;
  let activeSession;
  let activeRun;
  const batchForm = document.getElementById('batch');
  const categoryInput = document.getElementById('category');
  const limitInput = document.getElementById('chat-limit');
  const skipGroupsInput = document.getElementById('skip-groups');
  const reverseMatchingInput = document.getElementById('reverse-matching');
  const repeatModeInput = document.getElementById('repeat-mode');
  const repeatMinutesInput = document.getElementById('repeat-minutes');
  const runRepeat = document.getElementById('run-repeat');
  function updateBatchScope() {
    const currentOnly = categoryInput.value === 'current';
    document.getElementById('chat-limit-field').hidden = currentOnly;
    limitInput.disabled = currentOnly;
    runRepeat.disabled = currentOnly;
  }
  categoryInput.addEventListener('change', updateBatchScope);
  batchForm.addEventListener('reset', () => queueMicrotask(updateBatchScope));
  updateBatchScope();
  const markerInput = document.getElementById('generated-marker');
  document.getElementById('new-marker').addEventListener('click', async () => {
    if (busy) return;
    markerInput.value = makeScanMarker();
    document.getElementById('generated-field').hidden = false;
    try {
      await navigator.clipboard.writeText(markerInput.value);
      batchStatus.textContent = 'Đã sao chép. Dán và gửi riêng mốc này trong chat cần quét.';
    } catch {
      markerInput.select();
      batchStatus.textContent = 'Bấm Ctrl+C để sao chép mốc đang chọn.';
    }
  });
  stopBatch.addEventListener('click', () => {
    if (!activeSession || stopRequested) return;
    stopRequested = true;
    activeSession.controller.abort();
    stopBatch.disabled = true;
    if (!activeRun) {
      batchStatus.textContent += '\nĐã dừng chạy liên tục.';
      log('Đã dừng chạy liên tục.');
      return;
    }
    batchStatus.textContent = 'Đã yêu cầu dừng khẩn cấp.';
    if (sourceTabId) {
      void chrome.scripting.executeScript({
        target: {tabId: sourceTabId},
        func: id => { globalThis.zaloOcrCancelledRun = id; },
        args: [activeRun.id]
      }).catch(() => {});
    }
  });
  batchForm.addEventListener('submit', async event => {
    event.preventDefault();
    await ready;
    if (busy) return;
    const category = categoryInput.value;
    const currentOnly = category === 'current';
    const limit = currentOnly ? 1 : limitInput.valueAsNumber;
    const skipGroups = skipGroupsInput.checked;
    const repeat = event.submitter === runRepeat;
    const reverse = event.submitter === runReverse || (repeat && repeatModeInput.value === 'reverse');
    const reverseLookup = reverse ? reverseMatchingInput.value : '';
    const minutes = repeatMinutesInput.valueAsNumber;
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) return;
    if (repeat && (currentOnly || !Number.isInteger(minutes) || minutes < 1 || minutes > 1440)) {
      batchStatus.textContent = 'Chọn mục Ưu tiên hoặc Khác và nhập số phút từ 1 đến 1440.';
      return;
    }
    await navigator.locks.request('zalo-ocr-batch', {ifAvailable: true}, async lock => {
      if (!lock) {
        batchStatus.textContent = 'Một cửa sổ khác đang quét Zalo.';
        return;
      }
      if (busy) return;
      busy = true;
      stopRequested = false;
      const session = {controller: new AbortController(), source: null};
      activeSession = session;
      const controls = [...form.querySelectorAll('input, select'), ...batchForm.querySelectorAll('input, select'),
        check, findMarkers, runBatch, runReverse, runRepeat, clearDraft];
      controls.forEach(control => { control.disabled = true; });
      stopBatch.disabled = false;
      if (repeat) stopBatch.textContent = 'Dừng chạy liên tục';
      try {
        do {
          await scanListedChats({category, currentOnly, limit, skipGroups, reverseLookup}, session);
          if (!repeat || stopRequested) break;
          const waiting = 'Chờ ' + minutes + ' phút trước lượt quét tiếp theo.';
          batchStatus.textContent += '\n' + waiting;
          log(waiting);
          await waitForNextScan(minutes * 60000, session.controller.signal);
        } while (!stopRequested);
      } finally {
        busy = false;
        activeSession = null;
        controls.forEach(control => { control.disabled = false; });
        updateBatchScope();
        stopBatch.disabled = true;
        stopBatch.textContent = 'Dừng khẩn cấp';
        saveState();
      }
    });
  });

  function waitForNextScan(delay, signal) {
    if (signal.aborted) return Promise.resolve();
    return new Promise(resolve => {
      const finish = () => {
        clearTimeout(timer);
        signal.removeEventListener('abort', finish);
        resolve();
      };
      const timer = setTimeout(finish, delay);
      signal.addEventListener('abort', finish, {once: true});
    });
  }

  async function scanListedChats({category, currentOnly, limit, skipGroups, reverseLookup}, session) {
    const run = {id: crypto.randomUUID(), controller: session.controller};
    activeRun = run;
    clearPreview();
    const totals = {added: 0, duplicates: 0, failures: 0, blank: 0};
    let completed = 0, empty = 0, skipped = 0, groups = 0, found = 0, day = '', firstSkip = '';
    let ocrReady = false;
    batchStatus.className = '';
    try {
      if (reverseLookup) {
        log('Đọc ngược · So khớp ' + (reverseLookup === 'soft' ? 'mềm' : 'cứng') + ' với QuickCode.');
      }
      batchStatus.textContent = currentOnly ? 'Đang xác định chat đang mở…'
        : 'Đang lấy ' + limit + ' chat đầu ở mục ' + category + '…';
      log(batchStatus.textContent);
      session.source ??= await resolveZaloSource();
      if (stopRequested) return;
      await chrome.tabs.update(session.source.id, {active: true});
      const {chats, skippedGroups = 0} = await runInZalo(readChatList, [category, limit, skipGroups, run.id]);
      found = chats.length;
      groups = skippedGroups;
      if (!found && !groups) throw new Error('Không tìm thấy chat nào trong mục ' + category + '.');
      if (found || !currentOnly) {
        log(currentOnly ? 'Chat đang mở: ' + chats[0].name + '.'
          : 'Đã lấy ' + chats.length + '/' + limit + ' chat trong mục ' + category + '.');
      }
      const anchor = chats[0];
      if (!currentOnly && anchor) {
        log('Mốc danh sách: ' + anchor.name + ' · Quét theo thứ tự từ trên xuống đã chốt.');
      }
      const jobs = chats.map((target, index) => ({target, index, scanned: new Set(), failures: 0}));
      const queue = jobs.slice();
      let retryStarted = false;
      for (const job of queue) {
        if (stopRequested) break;
        if (job.retry && !retryStarted) {
          retryStarted = true;
          batchStatus.textContent = 'Đang chờ thử lại các chat gặp lỗi…';
          log(batchStatus.textContent);
          await new Promise(resolve => setTimeout(resolve, 1000));
          if (stopRequested) break;
        }
        const {target, index} = job;
        const label = 'Chat ' + (index + 1) + '/' + chats.length + ' · ' + target.name
          + (job.retry ? ' · Thử lại' : '');
        batchStatus.textContent = label + ' · Đang mở chat…';
        log(batchStatus.textContent);
        const isGroup = target.id.startsWith('g');
        if (isGroup && skipGroups) {
          groups++;
          found--;
          log(label + ' · Bỏ qua chat nhóm.');
          continue;
        }
        let opened = false;
        let missingMarker = false;
        const requireOldMarker = range => {
          if (!range.baseline) return;
          missingMarker = true;
          throw new Error(range.markerTimedOut ? 'Timeout sau 25 giây. Chưa tìm thấy mốc #OCR cũ.'
            : 'Chưa tìm thấy mốc #OCR cũ trong lịch sử chat.');
        };
        try {
          if (!currentOnly || job.retry) await runInZalo(openListedChat, [target, run.id]);
          opened = true;
          if (stopRequested) break;
          const key = 'scannerBoundary:' + target.id;
          const saved = (await chrome.storage.local.get(key))[key] || {};
          const invalid = [...new Set(saved.invalid || [])].filter(marker => marker !== job.marker);
          if (!job.sent) {
            batchStatus.textContent = label + ' · Đang kiểm tra ảnh trước khi gửi mốc…';
            log(batchStatus.textContent);
            const candidate = await readCurrentChat('', '', target.id, {
              runId: run.id, checkPhotos: true, invalid: saved.invalid || []
            });
            if (stopRequested) break;
            requireOldMarker(candidate);
            if (candidate.future) throw new Error(candidate.future + ' ảnh có giờ gửi vượt quá giờ máy hơn 2 phút.');
            if (!candidate.photos.length) {
              empty++;
              log(label + ' · Không có ảnh trong phạm vi quét. Không gửi mốc.');
              continue;
            }
            if (!ocrReady) {
              await checkOcrPage(true, reverseLookup);
              ocrReady = true;
              if (stopRequested) break;
            }
            const reuseDraft = Boolean(job.marker);
            job.marker ??= makeScanMarker();
            job.work = saved.work || saved.closing || job.marker;
            // Persist before sending so an interrupted run cannot leave a valid boundary.
            await chrome.storage.local.set({[key]: {invalid: [...invalid, job.marker], work: job.work}});
            batchStatus.textContent = label + ' · Đang gửi mốc ' + job.marker + '…';
            log(batchStatus.textContent);
            const confirmation = await runInZalo(sendScanMarker, [target.id, job.marker, candidate.tailId, reuseDraft, run.id]);
            job.sent = confirmation.sent;
            if (!job.sent) throw new Error(confirmation.blocked || confirmation.uncertain || 'Chưa xác nhận được mốc.');
            markerInput.value = job.marker;
            document.getElementById('generated-field').hidden = false;
            if (stopRequested) break;
          }

          batchStatus.textContent = label + ' · Đang chờ Zalo tải ảnh giữa hai mốc…';
          log(batchStatus.textContent);
          const range = await readCurrentChat('', '', target.id, {runId: run.id, newMarker: job.marker, invalid});
          if (stopRequested) break;
          requireOldMarker(range);
          if (range.future) throw new Error(range.future + ' ảnh có giờ gửi vượt quá giờ máy hơn 2 phút.');
          if (!range.photos.length) throw new Error('Không còn xác nhận được ảnh giữa hai mốc.');
          const sender = range.conversation || target.name;
          const result = await scanPhotos(run, {
            photos: range.photos.filter(photo => !job.scanned.has(photo.id)),
            sender, conversation: sender, isGroup, scanBatch: job.work, closingMarker: job.marker,
            reverseLookup, scanned: job.scanned
          }, batchStatus, run.controller.signal);
          for (const key of ['added', 'duplicates', 'blank']) totals[key] += result[key];
          job.failures = result.failures;
          if (result.day > day) day = result.day;
          log(label + ' · ' + photoSummary(result, true));
          if (stopRequested) break;
          if (result.failures) throw new Error('Còn ảnh lỗi. ' + result.firstError);
          await chrome.storage.local.set({[key]: {invalid, last: job.marker}});
          completed++;
          log(label + ' · Đã quét xong đến ' + job.marker + '.');
        } catch (error) {
          if (stopRequested) break;
          if (!missingMarker && !job.retry) {
            job.retry = true;
            queue.push(job);
            log(label + ' · Tạm bỏ qua, sẽ thử lại sau. ' + error.message);
            continue;
          }
          const notice = job.sent && !missingMarker ? '#OCRERROR{' + job.marker + '}' : '';
          let delivery = 'Chưa gửi vì không mở lại được chat.';
          if (notice && opened) {
            try {
              const confirmation = await runInZalo(sendScanMarker, [target.id, notice, null, false, run.id]);
              delivery = confirmation.sent ? 'Đã gửi' : confirmation.uncertain ? 'Chưa xác nhận đã gửi' : 'Chưa gửi';
              log(label + (confirmation.sent ? ' · Đã gửi ' + notice
                : ' · Chưa gửi được báo lỗi. Tiện ích đã lưu mốc lỗi để bỏ qua.'));
            } catch {
              delivery = 'Chưa xác nhận đã gửi';
              log(label + ' · Chưa gửi được báo lỗi. Tiện ích đã lưu mốc lỗi để bỏ qua.');
            }
          }
          skipped++;
          const reason = (job.retry ? 'Thử lại vẫn lỗi. ' : '') + error.message;
          if (!firstSkip) firstSkip = target.name + ' — ' + reason;
          log(label + ' · Bỏ qua: ' + reason, {
            name: target.name, reason, notice, delivery, marker: job.marker
          });
        }
      }
      totals.failures = jobs.reduce((total, job) => total + job.failures, 0);
      if (day && !stopRequested) setResultDay(day);
      batchStatus.textContent = (stopRequested ? 'Đã dừng khẩn cấp. ' : '')
        + completed + '/' + found + ' chat đã xử lý · '
        + empty + ' chat không có ảnh · ' + skipped + ' chat bỏ qua.'
        + (groups ? ' Đã bỏ qua ' + groups + ' nhóm theo tùy chọn.' : '')
        + '\n' + photoSummary(totals, true)
        + (firstSkip ? '\nChưa hoàn tất: ' + firstSkip : '');
      if (firstSkip) batchStatus.className = 'scan-error';
    } catch (error) {
      batchStatus.textContent = stopRequested ? 'Đã dừng khẩn cấp.' : 'Lượt quét dừng. ' + error.message;
      if (!stopRequested) batchStatus.className = 'scan-error';
    } finally {
      activeRun = null;
      log(batchStatus.textContent);
    }
  }
}
