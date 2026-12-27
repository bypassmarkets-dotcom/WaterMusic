// Create a room, join by phone, search, add, play, skip and open the admin page,
// through the shipped Caddyfile. YouTube is replaced by a stand-in player.
const { chromium, devices } = require("playwright");
const URL_ = process.env.WM_URL, SHOTS = process.env.WM_SHOTS;
const PLAYER = `(() => {
  const PlayerState = { UNSTARTED: -1, ENDED: 0, PLAYING: 1, PAUSED: 2, BUFFERING: 3, CUED: 5 };
  class Player {
    constructor(id, o) {
      this.o = o; this.s = -1; this.f = document.createElement("iframe"); this.f.id = id;
      this.f.width = o.width; this.f.height = o.height; this.show(o.videoId);
      document.getElementById(id).replaceWith(this.f);
      setTimeout(() => o.events.onReady({ target: this }), 100);
    }
    show(v) { this.f.src = "https://www.youtube.com/embed/" + v; }
    go(s) { this.s = s; setTimeout(() => this.o.events.onStateChange({ target: this, data: s }), 10); }
    loadVideoById(v) { this.show(v.videoId || v); this.go(1); }
    playVideo() { this.go(1); } pauseVideo() { this.go(2); } stopVideo() { this.go(5); }
    getPlayerState() { return this.s; } getCurrentTime() { return 5; } getDuration() { return 212; }
    getVolume() { return 100; } isMuted() { return false; } destroy() { this.f.remove(); }
    setVolume() {} mute() {} unMute() {} seekTo() {} unloadModule() {}
  }
  window.YT = { Player, PlayerState }; window.onYouTubeIframeAPIReady();
})()`;

(async () => {
  const browser = await chromium.launch();
  const errors = [];
  const open = async (name, options) => {
    const context = await browser.newContext({ ...options, ignoreHTTPSErrors: true });
    await context.route("https://www.youtube.com/**", (r) => r.request().url().includes("iframe_api")
      ? r.fulfill({ contentType: "text/javascript", body: PLAYER })
      : r.fulfill({ contentType: "text/html", body: "<body style='background:#a00;color:#fff;font:40px sans-serif'>VIDEO" }));
    await context.route(/ytimg|googleapis|gstatic/, (r) => r.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(6000);
    page.on("pageerror", (e) => errors.push(`${name}: ${e.stack}`));
    return page;
  };
  const shot = (page, name) => SHOTS && page.screenshot({ path: `${SHOTS}/${name}.png` });
  try {
    const host = await open("host", { viewport: { width: 1366, height: 768 } });
    await host.goto(URL_);
    await host.fill("#createKey", "ปาร์ตี้ทดสอบ");
    await host.press("#createKey", "Enter");
    await host.waitForURL("**/host/**");
    await host.fill("#pw", "test1234");
    await host.click("#startBtn");
    const pin = (await host.locator("#pinBig strong").filter({ hasText: /^\d{6}$/ }).textContent()).trim();

    const guest = await open("guest", devices["iPhone 13"]);
    await guest.goto(`${URL_}/r/${encodeURIComponent("ปาร์ตี้ทดสอบ")}`);
    await guest.fill("#joinNickname", "นัท");
    await guest.fill("#joinPin", pin);
    await shot(guest, "guest-join");
    await guest.click("#accessBtn");
    await guest.fill("#q", "song");
    await guest.click("#shootBtn");
    await guest.click("#results .song[data-id=aaaaaaaaaaa] .add");
    // The song must reach the big screen by itself, through the live updates.
    await host.locator("#nowTitle", { hasText: "Song One" }).waitFor();
    await host.locator("#stage iframe[src$=aaaaaaaaaaa]").waitFor();
    await guest.fill("#q", "song two");
    await guest.click("#shootBtn");
    await guest.click("#results .song[data-id=bbbbbbbbbbb] .add");
    await host.locator("#queue", { hasText: "Song Two" }).waitFor();
    await guest.locator("#now", { hasText: "Song One" }).waitFor();
    await shot(host, "host-playing"); await shot(guest, "guest-queue");
    await host.click("#cSkip");
    await host.locator("#stage iframe[src$=bbbbbbbbbbb]").waitFor();

    const admin = await open("admin", { viewport: { width: 1366, height: 768 } });
    await admin.goto(`${URL_}/admin/${encodeURIComponent("ปาร์ตี้ทดสอบ")}`);
    await admin.fill("#loginPw", "test1234");
    await admin.press("#loginPw", "Enter");
    await admin.locator("#pillNow", { hasText: "Song Two" }).waitFor();
    await shot(admin, "admin");
  } catch (e) { errors.push(e.message); }
  await browser.close();
  if (errors.length) { console.error("FAILED\n" + errors.join("\n")); process.exit(1); }
  console.log("browser smoke test: ok");
})();
