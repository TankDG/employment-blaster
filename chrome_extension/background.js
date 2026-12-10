// Employment Blaster reader.
//
// 1. Asks the app for the next page to read and opens it as a BACKGROUND
//    tab, so a lookup never jumps in front of what you are doing.
// 2. When the page's reader script sends back what it found, passes it to
//    the app and closes the tab.
// Does nothing when the app is not running.

const APP = "http://127.0.0.1:8731";
let waiting = false;

async function listen() {
  if (waiting) return;
  waiting = true;
  try {
    while (true) {
      const r = await fetch(APP + "/api/lookup-next");   // the app answers within 20 s
      const j = await r.json();
      if (j.url) await chrome.tabs.create({ url: j.url, active: false });
    }
  } catch (e) {
    // the app is closed: try again at the next alarm
  }
  waiting = false;
}

chrome.alarms.create("listen", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(listen);
chrome.runtime.onStartup.addListener(listen);
chrome.runtime.onInstalled.addListener(listen);
listen();

chrome.runtime.onMessage.addListener((msg, sender) => {
  fetch(APP + "/api/format-from-browser", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(msg)
  }).catch(() => {}).finally(() => {
    // leave the tab open when the site asks for a human check, so you can do it
    if (!msg.captcha && sender.tab && sender.tab.id) {
      setTimeout(() => chrome.tabs.remove(sender.tab.id).catch(() => {}), 800);
    }
  });
});
