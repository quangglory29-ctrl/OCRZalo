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
  void chrome.storage.session.remove(['scannerSource:' + windowId, 'scannerState:' + windowId]);
});
