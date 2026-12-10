// Runs only on a Google results page the Employment Blaster app opened (it carries
// bjc=<company> in the URL). Collects the RocketReach results as shown and
// hands them to the app. Never clicks, types or opens anything.
(function () {
  const params = new URLSearchParams(location.search);
  const company = params.get("bjc");
  if (!company) return;
  function collect() {
    const items = [];
    const seen = new Set();
    document.querySelectorAll('a[href*="rocketreach.co/"]').forEach(a => {
      const link = a.href;
      if (seen.has(link)) return;
      seen.add(link);
      const block = a.closest('div.MjjYud, div.g, div[data-hveid], div[data-sokoban-container]') || a.parentElement;
      items.push({ link, text: (block ? block.innerText : a.innerText).replace(/\s+/g, " ").slice(0, 600) });
    });
    // Google sometimes shows only a redirect link; the visible text still
    // carries the "most common ... format is" sentence, so send the page text too.
    const page = (document.querySelector('#search') || document.body).innerText.replace(/\s+/g, " ").slice(0, 8000);
    return { items, page };
  }
  let tries = 0;
  const timer = setInterval(() => {
    tries += 1;
    const data = collect();
    const captcha = /unusual traffic|not a robot|sorry\/index/i.test(document.body.innerText + location.href);
    if (data.items.length || tries >= 10 || captcha) {
      clearInterval(timer);
      chrome.runtime.sendMessage({ company, url: location.href, captcha, ...data });
    }
  }, 700);
})();
