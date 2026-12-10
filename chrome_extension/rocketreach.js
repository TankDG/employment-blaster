// Only on a RocketReach email-format page the Employment Blaster app opened
// (bjc=<company> in the URL). Reads the "most common ... format" sentence.
(function () {
  const company = new URLSearchParams(location.search).get("bjc");
  if (!company) return;
  let tries = 0;
  const timer = setInterval(() => {
    tries += 1;
    const t = document.body ? document.body.innerText.replace(/\s+/g, " ") : "";
    const i = t.toLowerCase().indexOf("most common");
    const challenge = /just a moment|verify you are human|checking your browser/i.test(t.slice(0, 2000));
    if (i >= 0 || tries >= 15) {
      clearInterval(timer);
      chrome.runtime.sendMessage({
        company, url: location.href, captcha: challenge && i < 0,
        items: [{ link: location.href.split("?")[0], text: i >= 0 ? t.slice(i, i + 400) : "" }],
        page: ""
      });
    }
  }, 800);
})();
