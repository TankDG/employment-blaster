chrome.runtime.onMessage.addListener((msg, sender) => {
  fetch("http://127.0.0.1:8731/api/format-from-browser", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(msg)
  }).catch(() => {}).finally(() => {
    // leave the tab open when Google asks for a check, so you can do it
    if (!msg.captcha && sender.tab && sender.tab.id) {
      setTimeout(() => chrome.tabs.remove(sender.tab.id).catch(() => {}), 800);
    }
  });
});
