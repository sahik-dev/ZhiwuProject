// 吱鼯計畫前端：純 JS，沒有框架
const LANGS = ["zh-TW", "zh-CN", "ja", "ko", "en"];
const HTML_LANG = { "zh-TW": "zh-Hant-TW", "zh-CN": "zh-Hans-CN", ja: "ja", ko: "ko", en: "en" };
const DEFAULT_AVATAR = "/assets/avatar.svg";

const $ = (id) => document.getElementById(id);
const HOME_TITLE = document.title; // 「吱鼯計畫 — 你今天吱吱了嗎」
const SITE_TITLE = HOME_TITLE.split(" — ")[0]; // 其他頁面的標題只接站名
// 伺服器填入的檔案版本，語言檔網址也帶上，改版後不會拿到快取的舊檔
const ASSET_V = document.querySelector('meta[name="asset-version"]')?.content || "";
const VIDEO_MAX_MS = 4000;   // 吱吱影片約 1.6 秒；ended 沒觸發（例如播放失敗）時的保險時間
const ZHI_GAP_MS = 1550;     // 伺服器一個帳號 1.5 秒只收一下；補送沒送成功的次數時，每下隔這麼久
const ZHI_COOL_MS = 10000;   // 太頻繁被伺服器要求冷靜的時間
const SUBMIT_MAX_BYTES = 5 * 1024 * 1024;

const state = {
  lang: "zh-TW",
  dict: {},
  me: null,
  today: null,
  email: "",
  cardBust: Date.now(),
  resendTimer: null,
  resetTimer: null,
  guest: null,        // 訪客紀錄 {code, clicks}，只存在這個瀏覽器（localStorage），伺服器不記
  guestOn: false,     // 現在是訪客吱吱的畫面（沒登入）
  installPrompt: null, // Android Chrome 的安裝事件
  zhiMode: null,      // null = 沒開 / "checkin" = 簽到那一下 / "guest" = 訪客那一下 / "more" = 繼續吱吱
  zhiBusy: false,     // 影片播放中：不接受點擊（簽到和繼續吱吱都一樣）
  zhiSkipped: false,  // 今天還沒簽到，但使用者按了「等等再吱」
  zhiPending: 0,      // 還沒送到伺服器的點擊次數
  zhiTimer: null,
  zhiAuto: false,     // 全自動吱吱開著：播完自動接下一次
  zhiAutoTimer: null,
  zhiCoolUntil: 0,    // 冷靜到什麼時候
  noticePage: 1,      // 通知匣：現在第幾頁、共幾頁
  noticePages: 1,
  sysTimer: null,     // 系統資訊的自動更新
  gallery: [],        // 管理圖片：圖庫清單
  uploadFile: null,   // 圖庫：選好、還沒按確認的投稿
  uploading: false,
  uploadLeft: 0,      // 今天還能投稿幾張
  picsTab: "all",     // 圖庫現在看的是 all（所有圖片）/ mine（我的投稿）
  picsAll: [],
  picsMine: [],
  galleryHidden: false, // 管理圖片：現在看的是已下架的
  zhiLastAt: 0,       // 上一次繼續吱吱的時間
  zhiSentAt: 0,       // 上一次把吱吱送給伺服器的時間
  zhiPlay: 0,         // 第幾次播放；離開再進來時，舊的那次播完不能動到新的
  zhiFlush: null,     // 正在送次數的 Promise（離開時等它送完）
};

// ---------- i18n ----------

function detectLang() {
  const saved = localStorage.getItem("lang");
  if (LANGS.includes(saved)) return saved;
  for (const raw of navigator.languages || [navigator.language || ""]) {
    const l = raw.toLowerCase();
    if (/^zh-(tw|hk|mo|hant)/.test(l)) return "zh-TW";
    if (l.startsWith("zh")) return "zh-CN";
    if (l.startsWith("ja")) return "ja";
    if (l.startsWith("ko")) return "ko";
    if (l.startsWith("en")) return "en";
  }
  return "en";
}

async function loadLang(lang) {
  const res = await fetch(`/assets/i18n/${lang}.json?v=${ASSET_V}`);
  state.dict = await res.json();
  state.lang = lang;
  localStorage.setItem("lang", lang);
  document.documentElement.lang = HTML_LANG[lang];
  $("lang").value = lang;
  document.querySelectorAll("[data-i18n]").forEach((el) => { el.textContent = t(el.dataset.i18n); });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.placeholder = t(el.dataset.i18nPlaceholder);
  });
  document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    el.setAttribute("aria-label", t(el.dataset.i18nAria));
  });
}

function t(key, vars = {}) {
  let s = state.dict[key] ?? key;
  for (const [k, v] of Object.entries(vars)) s = s.replaceAll(`{${k}}`, v);
  return s;
}

// ---------- API ----------

class ApiError extends Error {
  constructor(code, status) { super(code); this.code = code; this.status = status; }
}

async function api(method, path, body) {
  const opt = { method, headers: { "X-ZHIWU": "1" }, credentials: "same-origin" };
  if (body instanceof FormData) {
    opt.body = body;
  } else if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opt);
  } catch {
    throw new ApiError("network", 0);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : "unknown", res.status);
  return data;
}

function errText(e) {
  const key = `err.${e?.code || "unknown"}`;
  return (key in state.dict ? t(key) : t("err.unknown")) + (e?.hint ? ` (${e.hint})` : "");
}

function showError(el, e) {
  if (e) { el.textContent = errText(e); el.hidden = false; } else { el.hidden = true; }
}

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2500);
}

// ---------- 側邊欄：登入 / 個人資訊 ----------

// 底色上要用深色字還是白字（和 server/app/titles.py 的 text_on() 同一條公式）
function textOn(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  return (r * 299 + g * 587 + b * 114) / 1000 >= 150 ? "#2a1400" : "#ffffff";
}

// UID 與稱號。管理員指定的顏色（title_color）優先，其次是 uid_tier（管理員、全服總榜前三名）
function showUid(el, user) {
  const uid = document.createElement("span");
  uid.textContent = `UID ${user.uid_str}`;
  uid.className = "uid";
  const parts = [uid];
  let title = null;
  if (user.title) {
    title = document.createElement("span");
    title.textContent = user.title;
    title.className = "title-badge";
    parts.push(title);
  }
  if (user.title_color) {
    for (const p of parts) {
      p.classList.add("badge");
      p.style.background = user.title_color;
      p.style.color = textOn(user.title_color);
    }
  } else if (user.uid_tier) {
    for (const p of parts) p.classList.add("badge", `tier-${user.uid_tier}`);
  }
  el.className = "uid-wrap";
  el.replaceChildren(...parts);
}

function renderSidebar() {
  const me = state.me;
  $("auth-box").hidden = !!me;
  $("me-box").hidden = !me;
  $("site-nav").hidden = !!me;
  if (!me) return;
  $("me-avatar").src = me.avatar_url || DEFAULT_AVATAR;
  $("me-name").textContent = me.display_name;
  showUid($("me-uid"), me);
  $("me-link").href = `/u/${me.uid_str}`;
  $("review-link").hidden = !me.is_admin;
  $("notices-link").hidden = !me.is_admin;
  if (me.is_admin) {
    $("review-link").textContent = t("nav.review", { n: me.pending_reviews ?? 0 });
    $("notices-link").textContent = t("nav.notices", { n: me.unread_notices ?? 0 });
  }
}

function showCodeStep(show) {
  $("email-form").hidden = show;
  $("code-form").hidden = !show;
  showError($("auth-error"), null);
  if (show) {
    $("code-sent-msg").textContent = t("auth.sent", { email: state.email });
    $("code").value = "";
    $("code").focus();
  }
}

function startResendCountdown(seconds) {
  clearInterval(state.resendTimer);
  const btn = $("resend");
  let left = seconds;
  const tick = () => {
    btn.disabled = left > 0;
    btn.textContent = left > 0 ? t("auth.resend_wait", { s: left }) : t("auth.resend");
    if (left-- <= 0) clearInterval(state.resendTimer);
  };
  tick();
  state.resendTimer = setInterval(tick, 1000);
}

// 真人驗證（Cloudflare Turnstile）。伺服器沒有設定時 key 是空的，直接略過
const TURNSTILE_KEY = document.querySelector('meta[name="turnstile-key"]')?.content || "";
let turnstileLoad = null;

function loadTurnstile() {
  turnstileLoad ??= new Promise((resolve, reject) => {
    const s = document.createElement("script");
    const fail = () => { turnstileLoad = null; s.remove(); reject(new ApiError("captcha_load", 0)); };
    s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
    s.onload = () => (window.turnstile ? resolve(window.turnstile) : fail());
    s.onerror = fail;
    document.head.append(s);
  });
  return turnstileLoad;
}

/** 在 anchor 上面做真人驗證，需要使用者動手時才會顯示框框（onWait(true)）。每次都重新驗證（token 只能用一次）。 */
async function humanToken(anchor, onWait) {
  if (!TURNSTILE_KEY) return "";
  const ts = await loadTurnstile();
  const box = document.createElement("div");
  anchor.before(box);
  let id;
  try {
    return await new Promise((resolve, reject) => {
      const fail = (code) => {
        // 110xxx、400xxx 是設定錯（金鑰、網域沒加進 Turnstile），重新整理也沒用
        const err = new ApiError(/^(110|400)\d{3}$/.test(code) ? "captcha_config" : "captcha_failed", 0);
        err.hint = code;
        reject(err);
        return true;
      };
      id = ts.render(box, {
        sitekey: TURNSTILE_KEY,
        language: state.lang.toLowerCase(),
        theme: "dark",
        size: box.clientWidth >= 300 ? "flexible" : "compact", // 電腦的側欄放不下一般大小
        appearance: "interaction-only",
        retry: "never",
        "before-interactive-callback": () => onWait(true),
        "after-interactive-callback": () => onWait(false),
        callback: resolve,
        "error-callback": fail,
        "timeout-callback": () => fail("timeout"),
        "unsupported-callback": () => fail("unsupported"),
      });
    });
  } finally {
    if (id !== undefined) ts.remove(id);
    box.remove();
  }
}

/** 按鈕變成「文字＋三個跳動的點」；結束時自己拿掉 loading、填回原本的字。 */
function showDots(button, text) {
  const dots = document.createElement("span");
  dots.className = "dots";
  dots.append(...[0, 1, 2].map(() => document.createElement("i")));
  button.replaceChildren(text, dots);
  button.classList.add("loading");
}

async function sendCode(button, anchor = button) {
  showError($("auth-error"), null);
  const text = button.textContent;
  const loading = (waiting) => { // 「寄送中」＋三個跳動的點；等使用者勾選時不跳
    if (!waiting) { showDots(button, t("auth.sending")); return; }
    button.classList.remove("loading");
    button.textContent = t("auth.check_box");
  };
  loading(false);
  let r;
  try {
    const captcha = await humanToken(anchor, loading);
    loading(false);
    r = await api("POST", "/api/auth/request-code", { email: state.email, lang: state.lang, captcha });
  } finally {
    button.classList.remove("loading");
    button.textContent = text;
  }
  showCodeStep(true);
  startResendCountdown(r.resend_in);
  if (!$("sent-dialog").open) $("sent-dialog").showModal();
}

async function withBusy(button, fn) {
  button.disabled = true;
  try { await fn(); } finally { button.disabled = false; }
}

function bindAuth() {
  $("email-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    state.email = $("email").value.trim();
    withBusy(ev.submitter || $("email-form").querySelector("button"), async () => {
      try { await sendCode($("email-form").querySelector("button")); } catch (e) { showError($("auth-error"), e); }
    });
  });
  $("email").addEventListener("focus", () => { if (TURNSTILE_KEY) loadTurnstile().catch(() => {}); }, { once: true });

  $("code-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const code = $("code").value.replace(/\D/g, "");
    withBusy(ev.submitter || $("code-form").querySelector("button[type=submit]"), async () => {
      try {
        const r = await api("POST", "/api/auth/verify", { email: state.email, code, lang: state.lang });
        state.me = r.user;
        state.guestOn = false;
        clearInterval(state.resendTimer);
        showCodeStep(false);
        $("email").value = "";
        if (r.user.lang !== state.lang) await loadLang(r.user.lang);
        renderSidebar();
        closeMenu();
        await route();
      } catch (e) {
        showError($("auth-error"), e);
        if (e.code === "expired" || e.code === "not_requested") $("code").value = "";
      }
    });
  });

  $("resend").addEventListener("click", async () => {
    $("resend").disabled = true;
    try {
      await sendCode($("resend"), $("resend").parentElement);
    } catch (e) {
      $("resend").disabled = false;
      showError($("auth-error"), e);
    }
  });

  $("sent-dialog").addEventListener("close", () => $("code").focus());

  $("change-email").addEventListener("click", () => {
    clearInterval(state.resendTimer);
    showCodeStep(false);
    $("email").focus();
  });

  $("logout").addEventListener("click", async () => {
    try { await api("POST", "/api/auth/logout"); } catch { /* 已經登出也沒關係 */ }
    state.me = null;
    state.today = null;
    state.zhiSkipped = false;
    renderSidebar();
    await route();
  });

  for (const id of ["guest-login", "done-login"]) {
    $(id).addEventListener("click", () => {
      openMenu();
      $("email").focus();
    });
  }
}

// ---------- 簽到 ----------

function showCheckinPart(part) {
  for (const id of ["checkin-guest", "checkin-ready", "checkin-done"]) $(id).hidden = id !== part;
}

function statsText(d) {
  return [
    t("checkin.total", { n: d.total_days }),
    t("checkin.streak", { n: d.streak }),
    t("checkin.clicks", { n: fmtNum(d.clicks ?? 0) }),
  ].join("　·　");
}

function fmtNum(n) { return Number(n).toLocaleString("en-US"); }

// 小卡上有吱吱次數，網址帶 c=<次數>，次數變了才會重新下載
function cardSrc(d) { return `${d.card_url}?v=${state.cardBust}&c=${d.clicks}`; }

function renderToday(justChecked) {
  const d = state.today;
  state.guestOn = false;
  $("share-btn").hidden = false;
  $("done-login").hidden = true;
  if (!d.checked_in) {
    showCheckinPart("checkin-ready");
    $("ready-stats").textContent = d.total_days || d.clicks ? statsText(d) : "";
    // 還沒簽到：直接蓋上全螢幕的吱吱畫面（除非使用者剛剛選了等等再吱）
    if (!state.zhiSkipped && state.zhiMode !== "checkin") openStage("checkin");
  } else {
    if (state.zhiMode === "checkin") closeStage(); // 例如在另一個分頁簽到了
    showCheckinPart("checkin-done");
    $("checkin-msg").textContent = justChecked ? t("checkin.success") : t("checkin.done_today");
    const src = cardSrc(d);
    if ($("card-img").getAttribute("src") !== src) $("card-img").src = src;
    $("download-btn").href = src;
    $("download-btn").setAttribute("download", `zhiwu-${d.day}.png`);
    $("done-stats").textContent = statsText(d);
    updateInstallHint();
  }
  startResetCountdown();
}

function fmtDuration(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
}

function startResetCountdown() {
  clearInterval(state.resetTimer);
  const el = $("next-reset");
  if (!state.today) { el.hidden = true; return; }
  const target = Date.parse(state.today.next_reset);
  // 伺服器以台灣時間 04:00 換日，這裡換算成裝置的當地時間顯示
  const when = new Intl.DateTimeFormat(HTML_LANG[state.lang], {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(new Date(target));
  el.hidden = false;
  const tick = async () => {
    const left = target - Date.now();
    el.textContent = t("checkin.next", { time: when, t: fmtDuration(left) });
    if (left <= 0) {
      clearInterval(state.resetTimer);
      if (state.zhiMode === "more") return; // 正在繼續吱吱就不打斷，回到小卡時會重新整理
      state.zhiSkipped = false;
      await refreshToday(); // 換日了
    }
  };
  tick();
  state.resetTimer = setInterval(tick, 1000);
}

async function refreshToday() {
  try {
    state.today = await api("GET", "/api/checkin/today");
    renderToday(false);
  } catch (e) {
    if (e.status === 401) { state.me = null; renderSidebar(); showGuest(); } else toast(errText(e));
  }
}

function showGuest() {
  clearInterval(state.resetTimer);
  $("next-reset").hidden = true;
  if (state.guestOn) { // 正在看訪客小卡（例如換了語言）
    if (state.zhiMode !== "more") renderGuestCard(false);
    return;
  }
  closeStage();
  showCheckinPart("checkin-guest");
  const g = loadGuest();
  $("guest-stats").hidden = !g;
  if (g) $("guest-stats").textContent = guestStatsText(g);
}

// ---------- 訪客吱吱 ----------
// 不用登入。代號（訪客 #XXXX）和吱吱次數只存在這個瀏覽器，伺服器什麼都不記；
// 小卡由伺服器照網址上的代號和次數即時畫出來，沒有 UID、沒有分享連結。

const GUEST_KEY = "zhiwu_guest";
const GUEST_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"; // 去掉容易看錯的 0 O 1 I

function loadGuest() {
  if (state.guest) return state.guest;
  try {
    const g = JSON.parse(localStorage.getItem(GUEST_KEY));
    if (g && /^[A-Z0-9]{4}$/.test(g.code) && Number.isInteger(g.clicks) && g.clicks >= 0) state.guest = g;
  } catch { /* 沒有紀錄或壞掉了：當作新訪客 */ }
  return state.guest;
}

function ensureGuest() {
  if (loadGuest()) return state.guest;
  const rnd = crypto.getRandomValues(new Uint8Array(4));
  state.guest = { code: [...rnd].map((b) => GUEST_CHARS[b % GUEST_CHARS.length]).join(""), clicks: 0 };
  saveGuest();
  return state.guest;
}

function saveGuest() {
  try { localStorage.setItem(GUEST_KEY, JSON.stringify(state.guest)); } catch { /* 無痕模式存不了就只留在這次 */ }
}

function addGuestClick() {
  state.guest.clicks = Math.min(state.guest.clicks + 1, 9999999);
  saveGuest();
}

function guestStatsText(g) {
  return `${t("guest.name", { code: g.code })}　·　${t("checkin.clicks", { n: fmtNum(g.clicks) })}`;
}

function guestCardSrc(g) {
  return `/card/guest.png?code=${g.code}&n=${g.clicks}&lang=${state.lang}`;
}

function renderGuestCard(just) {
  const g = state.guest;
  showCheckinPart("checkin-done");
  $("checkin-msg").textContent = t(just ? "guest.success" : "guest.card");
  const src = guestCardSrc(g);
  if ($("card-img").getAttribute("src") !== src) $("card-img").src = src;
  $("download-btn").href = src;
  $("download-btn").setAttribute("download", `zhiwu-guest-${g.code}.png`);
  $("share-btn").hidden = true;   // 伺服器沒有訪客紀錄，沒有可以分享的連結
  $("done-login").hidden = false;
  $("done-stats").textContent = guestStatsText(g);
  updateInstallHint();
}

// 訪客的那一下：播影片、次數 +1（存在本機），播完而且小卡下載好才亮出小卡
async function zhiGuest(x, y) {
  if (state.zhiBusy) return;
  state.zhiBusy = true;
  $("zhi-exit").disabled = true;
  playVideo();
  burst(x, y);
  const ended = waitVideoEnd();
  addGuestClick();
  state.zhiLastAt = Date.now();
  await Promise.all([ended, preloadImage(guestCardSrc(state.guest))]);
  if (state.zhiMode !== "guest") return;
  closeStage();
  renderGuestCard(true);
}

// ---------- 手機：提示安裝到桌面 ----------

const INSTALL_KEY = "zhiwu_install_dismissed";

function canHintInstall() {
  const mobile = window.matchMedia("(pointer: coarse)").matches && window.matchMedia("(max-width: 760px)").matches;
  const installed = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  let dismissed = false;
  try { dismissed = localStorage.getItem(INSTALL_KEY) === "1"; } catch { /* 讀不到就當作沒關過 */ }
  return mobile && !installed && !dismissed;
}

// 小卡下方的提示：Android Chrome 有安裝按鈕；iPhone 只能教他從分享選單加入主畫面
function updateInstallHint() {
  const el = $("install-hint");
  if (!canHintInstall()) { el.hidden = true; return; }
  const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
  $("install-text").textContent = t(ios ? "install.ios" : state.installPrompt ? "install.android" : "install.generic");
  $("install-btn").hidden = !state.installPrompt;
  el.hidden = false;
}

function bindInstall() {
  window.addEventListener("beforeinstallprompt", (ev) => {
    ev.preventDefault(); // 不要讓瀏覽器自己跳橫幅，改由提示上的按鈕觸發
    state.installPrompt = ev;
    if (!$("checkin-done").hidden) updateInstallHint();
  });
  window.addEventListener("appinstalled", () => { state.installPrompt = null; $("install-hint").hidden = true; });
  $("install-btn").addEventListener("click", async () => {
    const ev = state.installPrompt;
    if (!ev) return;
    state.installPrompt = null;
    ev.prompt();
    await ev.userChoice.catch(() => {});
    $("install-hint").hidden = true;
  });
  $("install-close").addEventListener("click", () => {
    try { localStorage.setItem(INSTALL_KEY, "1"); } catch { /* 存不了就只關這次 */ }
    $("install-hint").hidden = true;
  });
}

async function showCheckin() {
  showView("view-checkin");
  if (!state.me) return showGuest();
  await refreshToday();
}

async function shareCard() {
  const d = state.today;
  const text = `${d.share_text} ${d.share_url}`;
  try {
    const blob = await fetch($("card-img").src).then((r) => r.blob());
    const file = new File([blob], `zhiwu-${d.day}.png`, { type: "image/png" });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      await navigator.share({ files: [file], text });
      return;
    }
    if (navigator.share) {
      await navigator.share({ text: d.share_text, url: d.share_url });
      return;
    }
  } catch (e) {
    if (e.name === "AbortError") return; // 使用者自己取消
  }
  try {
    await navigator.clipboard.writeText(text);
    toast(t("share.copied"));
  } catch {
    window.prompt("", text);
  }
}

// 從點擊的位置噴出粒子（橘色系，夾幾個「吱」字）
function burst(x, y, count = 28) {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const spread = Math.min(window.innerWidth, window.innerHeight) * 0.28;
  const colors = ["#ff8a1f", "#ffd166", "#ffb347", "#fff6ea", "#ff6a00"];
  for (let i = 0; i < count; i++) {
    const p = document.createElement("span");
    const word = i % 5 === 0;
    p.className = word ? "particle digit" : "particle";
    if (word) p.textContent = "吱";
    const angle = (i / count) * Math.PI * 2 + Math.random() * 0.5;
    const dist = spread * 0.5 + Math.random() * spread;
    const size = word ? 22 + Math.random() * 18 : 6 + Math.random() * 9;
    p.style.cssText = [
      `--x:${x}px`, `--y:${y}px`,
      `--dx:${(Math.cos(angle) * dist).toFixed(1)}px`, `--dy:${(Math.sin(angle) * dist).toFixed(1)}px`,
      `--s:${size.toFixed(1)}px`, `--c:${colors[i % colors.length]}`,
      `--r:${Math.round(Math.random() * 360 - 180)}deg`, `--d:${(0.7 + Math.random() * 0.4).toFixed(2)}s`,
    ].join(";");
    p.addEventListener("animationend", () => p.remove());
    document.body.appendChild(p);
  }
}

// 先把小卡下載好，切換畫面時才不會看到空白
function preloadImage(src, maxMs = 6000) {
  return new Promise((resolve) => {
    const img = new Image();
    const timer = setTimeout(resolve, maxMs);
    img.onload = img.onerror = () => { clearTimeout(timer); resolve(); };
    img.src = src;
  });
}

// ---------- 全螢幕吱吱 ----------
// 還沒點擊時停在影片第一幀，中間寫「點擊吱吱」。
//   簽到模式（checkin）：點一下 → 有聲播到完 → 送出簽到 → 亮出小卡
//   繼續吱吱（more）：點一下播一次、吱吱次數 +1，播完才能再點（播放中點了沒反應），不會跳去小卡
//     中下方的「全自動吱吱」打開後，播完會自動接著吱下一次，直到關掉或回到小卡

// 影片回到第一幀並暫停，重新顯示「點擊吱吱」
function resetVideo() {
  const video = $("zhi-video");
  video.pause();
  try { video.currentTime = 0; } catch { /* 還沒載入 metadata */ }
  $("zhi-stage").classList.remove("playing");
}

// 從頭播放（一定要在點擊事件裡呼叫，瀏覽器才允許有聲播放）
function playVideo() {
  const video = $("zhi-video");
  $("zhi-stage").classList.add("playing");
  try { video.currentTime = 0; } catch { /* 還沒載入 metadata */ }
  video.muted = false;
  const p = video.play();
  if (p) p.catch(() => { /* 真的不能播就只剩粒子 */ });
}

// 等影片播完（或保險時間到）
function waitVideoEnd() {
  const video = $("zhi-video");
  return new Promise((resolve) => {
    const done = () => { clearTimeout(timer); video.removeEventListener("ended", done); resolve(); };
    const timer = setTimeout(done, VIDEO_MAX_MS);
    video.addEventListener("ended", done);
  });
}

function showZhiCount(bump) {
  const el = $("zhi-count");
  const n = state.guestOn ? state.guest.clicks : state.today?.clicks ?? 0;
  el.textContent = t("zhi.count", { n: fmtNum(n) });
  if (bump) { el.classList.remove("bump"); void el.offsetWidth; el.classList.add("bump"); }
}

function openStage(mode) {
  state.zhiMode = mode;
  state.zhiBusy = false;
  state.zhiPlay++;
  resetVideo();
  $("zhi-exit").textContent = t(mode === "more" ? "zhi.back" : "zhi.later");
  $("zhi-exit").disabled = false;
  $("zhi-count").hidden = mode !== "more";
  $("zhi-auto").hidden = mode !== "more";
  setZhiAuto(false);
  if (mode === "more") showZhiCount(false);
  $("zhi-stage").hidden = false;
  document.body.classList.add("zhi-on");
  closeMenu();
}

function closeStage() {
  if (!state.zhiMode) return;
  setZhiAuto(false);
  state.zhiMode = null;
  state.zhiBusy = false;
  resetVideo();
  $("zhi-stage").hidden = true;
  document.body.classList.remove("zhi-on");
}

// 簽到：播影片、噴粒子，同時送出簽到；影片播完而且小卡下載好才亮出小卡
async function zhiCheckin(x, y) {
  if (state.zhiBusy) return;
  state.zhiBusy = true;
  $("zhi-exit").disabled = true;
  playVideo();
  burst(x, y);
  const ended = waitVideoEnd();
  try {
    const today = await api("POST", "/api/checkin");
    await Promise.all([ended, today.card_url ? preloadImage(cardSrc(today)) : null]);
    state.today = today;
    state.zhiSkipped = false;
    closeStage();
    renderToday(!today.already);
    loadMe();
  } catch (e) {
    if (state.zhiMode === "checkin") {
      state.zhiBusy = false;
      $("zhi-exit").disabled = false;
      resetVideo();
    }
    toast(errText(e));
  }
}

// 繼續吱吱：播放中再點沒有反應；播完回到第一幀才能點下一次
function zhiMore(x, y) {
  if (state.zhiBusy) return;
  if (Date.now() < state.zhiCoolUntil) { toast(t("err.cooldown")); return; }
  // 一個帳號 1.5 秒只能吱一次（伺服器也會擋）。影片比 1.5 秒長，只有離開再馬上進來時會遇到
  if (Date.now() - state.zhiLastAt < ZHI_GAP_MS) return;
  state.zhiLastAt = Date.now();
  state.zhiBusy = true;
  const play = ++state.zhiPlay;
  playVideo();
  burst(x, y, 12);
  if (state.guestOn) {
    addGuestClick(); // 訪客：只記在本機，不送伺服器
  } else {
    state.zhiPending++;
    state.today.clicks++;
    flushZhi();
  }
  showZhiCount(true);
  waitVideoEnd().then(() => {
    if (state.zhiMode !== "more" || state.zhiPlay !== play) return; // 播到一半按了回到小卡（或離開後又進來）
    resetVideo();
    state.zhiBusy = false;
    zhiAutoTick(); // 全自動開著就接著吱下一次
  });
}

// ---------- 全自動吱吱 ----------

function setZhiAuto(on) {
  state.zhiAuto = on;
  clearTimeout(state.zhiAutoTimer);
  state.zhiAutoTimer = null;
  const btn = $("zhi-auto");
  btn.textContent = t(on ? "zhi.auto_on" : "zhi.auto");
  btn.classList.toggle("on", on);
  btn.setAttribute("aria-pressed", String(on));
  if (on) zhiAutoTick();
}

// 可以吱就吱一下（從畫面中央）；正在播就等它播完再被叫一次；離上一下太近就等滿再吱
function zhiAutoTick() {
  if (!state.zhiAuto || state.zhiMode !== "more" || state.zhiBusy) return;
  const wait = ZHI_GAP_MS - (Date.now() - state.zhiLastAt);
  if (wait > 0) {
    clearTimeout(state.zhiAutoTimer);
    state.zhiAutoTimer = setTimeout(zhiAutoTick, wait);
    return;
  }
  zhiMore(window.innerWidth / 2, window.innerHeight / 2);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// 把還沒送的次數一下一下送給伺服器（伺服器一個帳號 1.5 秒只收一下）
function flushZhi() {
  clearTimeout(state.zhiTimer);
  state.zhiTimer = null;
  if (!state.zhiFlush) state.zhiFlush = sendZhi().finally(() => { state.zhiFlush = null; });
  return state.zhiFlush;
}

async function sendZhi() {
  let retried = false;
  while (state.zhiPending > 0) {
    // 和上一次送出（包括重送）隔滿才送，不然網路卡一下之後會一直太早送、被伺服器要求冷靜
    const gap = ZHI_GAP_MS - (Date.now() - state.zhiSentAt);
    if (gap > 0) { await sleep(gap); continue; } // 等完重新檢查還有沒有要送的
    state.zhiSentAt = Date.now();
    try {
      const r = await api("POST", "/api/zhi", { n: 1 });
      // 網路抖動讓兩下太近、伺服器沒算到：重送一次。再失敗或已經積了幾下就放棄（例如兩台裝置同時在吱）
      if (r.added || retried || state.zhiPending > 2) { state.zhiPending--; retried = false; } else retried = true;
      // 以伺服器的數字為準，再加上還沒送出的
      if (state.today) state.today.clicks = r.clicks + state.zhiPending;
    } catch (e) {
      if (e.status === 401 || e.status === 400) { state.zhiPending = 0; return; } // 登出了：這幾下就不算
      if (e.code === "cooldown") return coolDown();
      state.zhiTimer = setTimeout(flushZhi, ZHI_GAP_MS * 3); // 網路問題：留著等一下再送
      return;
    }
  }
  if (state.zhiMode === "more") showZhiCount(false);
}

// 太頻繁：伺服器要求冷靜 10 秒。沒送出的不算，畫面上的次數改回伺服器的數字
async function coolDown() {
  state.zhiPending = 0;
  state.zhiCoolUntil = Date.now() + ZHI_COOL_MS;
  setZhiAuto(false);
  toast(t("err.cooldown"));
  try { state.today = await api("GET", "/api/checkin/today"); } catch { /* 下次重新整理會更新 */ }
  if (state.zhiMode === "more") showZhiCount(false);
}

// 關掉分頁前把還沒送的那一下送出去（keepalive 讓請求在頁面關閉後繼續完成）
function flushZhiOnLeave() {
  if (state.zhiPending <= 0 || state.zhiFlush) return; // 正在送的那個請求會自己完成
  state.zhiPending--;
  fetch("/api/zhi", {
    method: "POST",
    headers: { "X-ZHIWU": "1", "Content-Type": "application/json" },
    credentials: "same-origin",
    keepalive: true,
    body: JSON.stringify({ n: 1 }),
  }).catch(() => {});
}

async function exitStage() {
  const mode = state.zhiMode;
  closeStage();
  if (mode === "guest") {
    state.guestOn = false; // 訪客按了等等再吱：回到首頁
    showGuest();
  } else if (mode === "more" && state.guestOn) {
    renderGuestCard(false); // 小卡換成新的吱吱次數
  } else if (mode === "more") {
    $("done-stats").textContent = statsText(state.today); // 數字先更新，小卡等伺服器收到次數後再換
    await flushZhi();
    await refreshToday(); // 小卡換成新的吱吱次數
    loadMe();
  } else {
    state.zhiSkipped = true; // 等等再吱：留在頁面上，可以用側欄
  }
}

function bindCheckin() {
  const stage = $("zhi-stage");

  stage.addEventListener("click", (ev) => {
    if (ev.target.closest("#zhi-exit, #zhi-auto")) return;
    // 鍵盤觸發的 click 沒有座標，改從畫面中央噴
    const x = ev.clientX || window.innerWidth / 2;
    const y = ev.clientY || window.innerHeight / 2;
    if (state.zhiMode === "checkin") zhiCheckin(x, y);
    else if (state.zhiMode === "guest") zhiGuest(x, y);
    else if (state.zhiMode === "more") zhiMore(x, y);
  });
  $("zhi-exit").addEventListener("click", exitStage);
  $("zhi-auto").addEventListener("click", () => setZhiAuto(!state.zhiAuto));
  $("zhi-open").addEventListener("click", () => { state.zhiSkipped = false; openStage("checkin"); });
  $("zhi-more").addEventListener("click", () => openStage("more"));
  $("guest-zhi").addEventListener("click", () => { ensureGuest(); state.guestOn = true; openStage("guest"); });
  $("share-btn").addEventListener("click", shareCard);

  window.addEventListener("pagehide", flushZhiOnLeave);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushZhiOnLeave();
  });
}

// ---------- 畫面切換 ----------

function showView(id) {
  for (const v of ["view-checkin", "view-user", "view-upload", "view-images", "view-notices", "view-leaderboard"]) $(v).hidden = v !== id;
  if (id !== "view-notices") clearInterval(state.sysTimer);
  if (id !== "view-checkin") { clearInterval(state.resetTimer); closeStage(); state.guestOn = false; }
}

// ---------- 圖庫：投稿（一次一張，按確認才上傳）、所有圖片、我的投稿 ----------

function setUploadFile(file) {
  const img = $("upload-preview");
  if (img.src) URL.revokeObjectURL(img.src);
  img.removeAttribute("src");
  state.uploadFile = file;
  if (file) img.src = URL.createObjectURL(file);
  img.hidden = !file;
  updateUploadButton();
}

function updateUploadButton() {
  const left = state.uploadLeft > 0;
  $("upload-pick").classList.toggle("busy", state.uploading || !left);
  $("upload-send").disabled = state.uploading || !left || !state.uploadFile;
}

async function sendUpload() {
  if (!state.uploadFile || state.uploading) return;
  const btn = $("upload-send");
  state.uploading = true;
  updateUploadButton();
  showError($("upload-error"), null);
  showDots(btn, t("upload.sending"));
  const fd = new FormData();
  fd.append("file", state.uploadFile);
  fd.append("source", $("upload-source").value);
  try {
    await api("POST", "/api/submissions", fd);
    toast(t("upload.done"));
    setUploadFile(null);
    $("upload-source").value = "";
    state.picsTab = "mine";
  } catch (e) { // 圖和出處留著，可以再按一次
    showError($("upload-error"), e);
  } finally {
    state.uploading = false;
    btn.classList.remove("loading");
    btn.textContent = t("upload.confirm");
    updateUploadButton();
  }
  await loadPics();
}

async function loadPics() {
  try {
    const [all, mine] = await Promise.all([api("GET", "/api/gallery"), api("GET", "/api/submissions")]);
    state.picsAll = all.items;
    state.picsMine = mine.items;
    state.uploadLeft = mine.remaining;
    $("upload-quota").textContent = t("upload.remaining", { n: mine.remaining, max: mine.limit });
    updateUploadButton();
    renderPics();
  } catch (e) {
    if (e.status === 401) { location.replace("/"); return; }
    toast(errText(e));
  }
}

function renderPics() {
  const mine = state.picsTab === "mine";
  $("pics-all").textContent = t("pics.all", { n: fmtNum(state.picsAll.length) });
  $("pics-mine").textContent = t("pics.mine", { n: fmtNum(state.picsMine.length) });
  for (const [id, on] of [["pics-all", !mine], ["pics-mine", mine]]) {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  }
  const items = mine ? state.picsMine : state.picsAll;
  $("pics-empty").textContent = t(mine ? "upload.empty" : "pics.empty");
  $("pics-empty").hidden = items.length > 0;
  $("pics-grid").replaceChildren(...items.map(mine ? minePic : allPic));
}

function picTile(thumb, label, onClick) {
  const box = document.createElement("button");
  box.type = "button";
  box.className = "sub-item";
  box.setAttribute("aria-label", label);
  if (thumb) {
    const img = document.createElement("img");
    img.src = thumb;
    img.alt = "";
    img.loading = "lazy";
    box.append(img);
  }
  box.addEventListener("click", onClick);
  return box;
}

function allPic(m) {
  return picTile(m.thumb_url, m.name, () => {
    const a = document.createElement("a");
    a.className = "button primary";
    a.href = `${m.image_url}&download=1`;
    a.download = m.name;
    a.textContent = t("pics.download");
    openPic(m.image_url, "", m.source, a);
  });
}

function minePic(it) {
  const label = t(`upload.status.${it.state}`);
  const url = `/api/submissions/${it.id}`;
  const box = picTile(it.thumb_url, label, () => {
    let action = null;
    if (it.state === "pending") action = twiceButton("pics.cancel", () => picAction("DELETE", url, "pics.canceled"));
    else if (it.state === "approved") action = twiceButton("pics.takedown", () => picAction("POST", `${url}/takedown`, "pics.requested"));
    else if (it.state === "rejected") action = twiceButton("pics.delete", () => picAction("DELETE", url, "pics.deleted"));
    else if (it.state === "denied") {
      action = document.createElement("button");
      action.type = "button";
      action.disabled = true;
      action.textContent = t("pics.denied");
    }
    openPic(it.image_url, it.state === "rejected" ? t("pics.rejected") : label, it.source, action);
  });
  const badge = document.createElement("span");
  badge.className = `sub-status ${it.state}`;
  badge.textContent = label;
  box.append(badge);
  return box;
}

/** 要按兩次才會執行的按鈕，避免誤觸。 */
function twiceButton(key, run) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.textContent = t(key);
  let armed = false;
  btn.addEventListener("click", () => {
    if (armed) { withBusy(btn, run); return; }
    armed = true;
    btn.textContent = t("pics.again");
    btn.classList.add("danger");
  });
  return btn;
}

async function picAction(method, url, doneKey) {
  try {
    await api(method, url);
    toast(t(doneKey));
  } catch (e) {
    // 管理員剛好審完或下架：重新載入就會看到新的狀態
    if (e.code !== "already_reviewed" && e.code !== "not_found") { toast(errText(e)); return; }
  }
  $("pic-dialog").close();
  await loadPics();
}

function openPic(src, text, source, action) {
  const img = $("pic-img");
  img.removeAttribute("src"); // 不要閃一下上一張
  if (src) img.src = src;
  img.hidden = !src;
  $("pic-text").textContent = text;
  $("pic-text").hidden = !text;
  $("pic-source").textContent = source ? t("pics.source", { source }) : "";
  $("pic-source").hidden = !source;
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = t("install.close");
  close.addEventListener("click", () => $("pic-dialog").close());
  $("pic-actions").replaceChildren(...(action ? [action] : []), close);
  $("pic-dialog").showModal();
}

async function showUpload() {
  if (location.pathname !== "/gallery") history.replaceState(null, "", "/gallery"); // 1.3 以前的 /upload
  showView("view-upload");
  document.title = `${t("nav.gallery")} · ${SITE_TITLE}`;
  if (!state.me) { location.replace("/"); return; }
  await loadPics();
}

function bindUpload() {
  $("upload-file").addEventListener("change", (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    showError($("upload-error"), file.size > SUBMIT_MAX_BYTES ? { code: "file_too_large" } : null);
    if (file.size <= SUBMIT_MAX_BYTES) setUploadFile(file);
  });
  $("upload-form").addEventListener("submit", (ev) => { ev.preventDefault(); sendUpload(); });
  for (const tab of ["all", "mine"]) {
    $(`pics-${tab}`).addEventListener("click", () => { state.picsTab = tab; renderPics(); });
  }
  // 點框外面（背景）就關；Esc 是 dialog 內建的
  $("pic-dialog").addEventListener("click", (ev) => { if (ev.target === $("pic-dialog")) $("pic-dialog").close(); });
}

// ---------- 管理圖片：審核投稿（一張一張）、新增、圖庫 ----------

async function loadReview() {
  try {
    const r = await api("GET", "/api/admin/submissions");
    $("review-left").textContent = t("review.left", { n: r.pending });
    state.me.pending_reviews = r.pending;
    renderSidebar();
    const it = r.item;
    $("review-item").hidden = !it;
    $("review-empty").hidden = !!it;
    if (!it) return;
    $("review-item").dataset.id = it.id;
    $("review-img").src = it.image_url;
    $("review-name").textContent = it.uploader.display_name;
    $("review-name").href = `/u/${it.uploader.uid_str}`;
    showUid($("review-uid"), it.uploader);
    $("review-time").textContent = new Date(it.created_at).toLocaleString(HTML_LANG[state.lang]);
    $("review-source").value = it.source || "";
    const takedown = it.kind === "takedown"; // 投稿者申請下架
    $("review-item").dataset.kind = it.kind;
    $("review-kind").hidden = !takedown;
    $("review-source-field").hidden = takedown;
    $("review-approve").textContent = t(takedown ? "review.takedown_ok" : "review.approve");
    $("review-reject").textContent = t(takedown ? "review.takedown_no" : "review.reject");
  } catch (e) {
    if (e.status === 401 || e.status === 403) { location.replace("/"); return; }
    toast(errText(e));
  }
}

async function showImages() {
  if (location.pathname !== "/images") history.replaceState(null, "", "/images"); // 1.0 的 /review
  showView("view-images");
  document.title = `${t("images.heading")} · ${SITE_TITLE}`;
  if (!state.me?.is_admin) { location.replace("/"); return; }
  await Promise.all([loadReview(), loadGallery()]);
}

async function loadGallery() {
  try {
    state.gallery = (await api("GET", "/api/admin/memes")).items;
    renderGallery();
  } catch (e) {
    if (e.status === 401 || e.status === 403) { location.replace("/"); return; }
    toast(errText(e));
  }
}

function renderGallery() {
  const hidden = state.galleryHidden;
  const shown = state.gallery.filter((m) => !m.hidden);
  $("gallery-shown").textContent = t("images.shown", { n: shown.length });
  $("gallery-hidden").textContent = t("images.hidden", { n: state.gallery.length - shown.length });
  for (const [id, on] of [["gallery-shown", !hidden], ["gallery-hidden", hidden]]) {
    $(id).classList.toggle("on", on);
    $(id).setAttribute("aria-pressed", String(on));
  }
  const items = state.gallery.filter((m) => m.hidden === hidden);
  $("gallery-empty").hidden = items.length > 0;
  $("gallery").replaceChildren(...items.map(galleryItem));
}

// 一條一條：縮圖、出處（下面小字抽過幾次）、下架/上架、預覽
function galleryItem(m) {
  const box = document.createElement("div");
  box.className = "meme-row";
  const img = document.createElement("img");
  img.src = m.thumb_url;
  img.alt = m.name;
  img.loading = "lazy";
  img.title = m.name;
  const field = document.createElement("div");
  field.className = "meme-source";
  const used = document.createElement("span");
  used.className = "hint";
  used.textContent = `${m.name} · ${t("images.used", { n: fmtNum(m.used) })}`;
  const source = document.createElement("input");
  source.maxLength = 40;
  source.value = m.source;
  source.placeholder = t("source.placeholder");
  source.setAttribute("aria-label", t("source.label"));
  source.addEventListener("change", () => updateMeme(m.name, { source: source.value }, source));
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.textContent = t(m.hidden ? "images.show" : "images.hide");
  toggle.addEventListener("click", () => updateMeme(m.name, { hidden: !m.hidden }, toggle));
  const preview = document.createElement("button");
  preview.type = "button";
  preview.textContent = t("images.preview");
  preview.addEventListener("click", () => {
    const now = state.gallery.find((x) => x.name === m.name) ?? m; // 出處可能剛改過
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = toggle.textContent;
    btn.addEventListener("click", async () => {
      if (await updateMeme(m.name, { hidden: !m.hidden }, btn)) $("pic-dialog").close();
    });
    openPic(now.image_url, "", now.source, btn);
  });
  field.append(source, used);
  box.append(img, field, toggle, preview);
  return box;
}

async function updateMeme(name, body, el) {
  el.disabled = true;
  try {
    const m = await api("PUT", `/api/admin/memes/${encodeURIComponent(name)}`, body);
    state.gallery = state.gallery.map((x) => (x.name === name ? m : x));
    toast(t("images.saved"));
    if ("hidden" in body) renderGallery();
    return true;
  } catch (e) {
    toast(errText(e));
    return false;
  } finally {
    el.disabled = false;
  }
}

async function addImages(files) {
  const total = files.length;
  $("add-pick").classList.add("busy");
  showError($("add-error"), null);
  let ok = 0;
  for (const [i, file] of files.entries()) { // 一張一張傳
    $("add-progress").textContent = t("images.progress", { i: i + 1, n: total });
    if (file.size > SUBMIT_MAX_BYTES) { showError($("add-error"), { code: "file_too_large" }); continue; }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("source", $("add-source").value);
    try {
      await api("POST", "/api/admin/memes", fd);
      ok++;
    } catch (e) {
      showError($("add-error"), e);
      if (e.code === "too_frequent" || e.code === "source_too_long") break;
    }
  }
  $("add-progress").textContent = "";
  $("add-pick").classList.remove("busy");
  if (ok) { toast(t("images.added", { n: ok })); $("add-source").value = ""; }
  state.galleryHidden = false;
  await loadGallery();
}

function bindReview() {
  const buttons = [$("review-approve"), $("review-reject")];
  const decide = async (action) => {
    const sid = $("review-item").dataset.id;
    buttons.forEach((b) => { b.disabled = true; });
    try {
      if ($("review-item").dataset.kind === "takedown") {
        await api("POST", `/api/admin/submissions/${sid}/takedown`, { approve: action === "approve" });
        toast(t(action === "approve" ? "review.takedown_done" : "review.takedown_denied"));
      } else {
        const body = action === "approve" ? { source: $("review-source").value } : undefined;
        await api("POST", `/api/admin/submissions/${sid}/${action}`, body);
        toast(t(action === "approve" ? "review.approved" : "review.rejected"));
      }
      if (action === "approve") loadGallery();
    } catch (e) {
      // 已經審過（例如另一個分頁）就直接跳下一張
      if (e.code !== "already_reviewed" && e.code !== "not_found") toast(errText(e));
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
    await loadReview();
  };
  $("review-approve").addEventListener("click", () => decide("approve"));
  $("review-reject").addEventListener("click", () => decide("reject"));
  $("add-file").addEventListener("change", (ev) => {
    const files = [...ev.target.files];
    ev.target.value = "";
    if (files.length) addImages(files);
  });
  for (const [id, hidden] of [["gallery-shown", false], ["gallery-hidden", true]]) {
    $(id).addEventListener("click", () => { state.galleryHidden = hidden; renderGallery(); });
  }
}

// ---------- 管理員的「系統」頁：通知匣 ----------

// 收起來是一行：標題 ×次數 帳號 時間；點開才看 detail 和完整時間
function noticeItem(n) {
  const li = document.createElement("li");
  li.classList.toggle("unread", n.unread);
  const box = document.createElement("details");
  const summary = document.createElement("summary");
  const main = document.createElement("span");
  main.className = "notice-main";
  const title = document.createElement("b");
  title.textContent = t(`notice.${n.kind}`);
  main.append(title);
  if (n.count > 1) main.append(` ×${fmtNum(n.count)}`);
  if (n.uid_str) main.append(`　${n.display_name} (UID ${n.uid_str})`);
  const updated = new Date(n.updated_at);
  const short = document.createElement("span");
  short.className = "hint notice-time";
  short.textContent = updated.toLocaleString(HTML_LANG[state.lang],
    { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
  summary.append(main, short);

  const body = document.createElement("div");
  body.className = "notice-body";
  if (n.uid_str) {
    const a = document.createElement("a");
    a.href = `/u/${n.uid_str}`;
    a.textContent = `${n.display_name} (UID ${n.uid_str})`;
    body.append(a);
  }
  if (n.detail) {
    const d = document.createElement("div");
    d.textContent = n.detail;
    body.append(d);
  }
  const help = `notice_help.${n.kind}`;
  if (state.dict[help]) { // 要怎麼處理
    const d = document.createElement("div");
    d.textContent = t(help);
    body.append(d);
  }
  const time = document.createElement("div");
  time.className = "hint";
  const created = new Date(n.created_at).toLocaleString(HTML_LANG[state.lang]);
  const last = updated.toLocaleString(HTML_LANG[state.lang]);
  time.textContent = n.count > 1 && created !== last ? `${created} – ${last}` : last;
  body.append(time);
  box.append(summary, body);
  li.append(box);
  return li;
}

// ---------- 管理員的「系統」頁：資訊 ----------

function fmtBytes(n) {
  if (n == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1024; i++; }
  return `${i && n < 10 ? n.toFixed(1) : Math.round(n)} ${units[i]}`;
}

/** 用掉的 / 上限，一律用 MB。 */
function fmtMB(n) { return n == null ? "—" : `${Math.round(n / 1048576)} MB`; }

/** 幾顆核心 → %（一顆 = 100%）。 */
function fmtCores(n) { return n == null ? "—" : `${Math.round(n * 100)}%`; }

function fmtRate(n) { return n == null ? "—" : n.toFixed(n < 100 ? 1 : 0); }

function fmtUptime(secs) {
  const d = Math.floor(secs / 86400), h = Math.floor(secs / 3600) % 24, m = Math.floor(secs / 60) % 60;
  return d ? t("sys.days", { d, h }) : t("sys.hours", { h, m });
}

// 一列 = [名稱, 目前的值…]；放在 { note } 裡的是總數這類次要的，用淡色小字
function renderSystem(s) {
  const r = s.rate;
  const mail = [t("sys.mail_v", { used: fmtNum(s.mail.used), limit: fmtNum(s.mail.limit) }), { note: s.mail.account }];
  if (s.mail.resume_at) {
    mail.push(t("sys.mail_full", { time: new Date(s.mail.resume_at * 1000).toLocaleString(HTML_LANG[state.lang],
      { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }) }));
  }
  const rows = [
    ["sys.zhi", t("sys.zhi_rate", { n: fmtRate(r.zhi) }), { note: t("sys.zhi_unsaved", { n: fmtNum(s.zhi_unsaved) }) }],
    ["sys.active", `${fmtNum(s.zhi_users)} / ${fmtNum(s.players)}`],
    ["sys.req", t("sys.req_rate", { n: fmtRate(r.requests) })],
    ["sys.cpu", `${fmtCores(r.cpu)} / ${fmtCores(s.cpu_limit)}`],
    ["sys.mem", `${fmtMB(s.memory)} / ${fmtMB(s.memory_limit)}`],
    ["sys.space", ...s.disk.map((d) => `${d.path}: ${fmtBytes(d.size)}`)],
    ["sys.disk", t("sys.disk_rate", { r: fmtBytes(r.read), w: fmtBytes(r.write) }),
      { note: t("sys.disk_total", { r: fmtBytes(s.total.read), w: fmtBytes(s.total.write) }) }],
    ["sys.net", t("sys.net_rate", { r: fmtBytes(r.rx), w: fmtBytes(r.tx) }),
      { note: t("sys.net_total", { r: fmtBytes(s.total.rx), w: fmtBytes(s.total.tx) }) }],
    ["sys.mail", ...mail],
  ];
  $("sys-rows").replaceChildren(...rows.flatMap(([key, ...values]) => {
    const dt = document.createElement("dt");
    dt.textContent = t(key);
    const dd = document.createElement("dd");
    for (const v of values) {
      const el = document.createElement("span");
      el.textContent = v.note ?? v;
      if (v.note) el.className = "hint";
      dd.append(el);
    }
    return [dt, dd];
  }));
  $("sys-up").textContent = t("sys.up", { v: s.version, time: fmtUptime(s.uptime) });
  $("sys").hidden = false;
}

async function loadSystem() {
  if (document.visibilityState === "hidden") return; // 切到別的分頁時不用更新
  try { renderSystem(await api("GET", "/api/admin/system")); } catch { /* 下次再試 */ }
}

async function loadNotices(page) {
  $("notices-prev").disabled = $("notices-next").disabled = true;
  try {
    const r = await api("GET", `/api/admin/notices?page=${page}`);
    state.noticePage = r.page;
    state.noticePages = r.pages;
    $("notices-list").replaceChildren(...r.items.map(noticeItem));
    $("notices-empty").hidden = r.total > 0;
    if (r.page === 1 && r.items.length) { // 打開就算看過了
      state.me.unread_notices = (await api("POST", "/api/admin/notices/read", { upto: r.upto })).unread;
      renderSidebar();
    }
  } catch (e) {
    if (e.status === 401 || e.status === 403) { location.replace("/"); return; }
    toast(errText(e));
  }
  renderPager();
}

function renderPager() {
  $("notices-pager").hidden = state.noticePages <= 1;
  $("notices-page").textContent = `${state.noticePage} / ${state.noticePages}`;
  $("notices-prev").disabled = state.noticePage <= 1;
  $("notices-next").disabled = state.noticePage >= state.noticePages;
}

async function turnNotices(step) {
  await loadNotices(state.noticePage + step);
  $("notices-heading").scrollIntoView();
}

async function showNotices() {
  showView("view-notices");
  document.title = `${t("system.heading")} · ${SITE_TITLE}`;
  if (!state.me?.is_admin) { location.replace("/"); return; }
  clearInterval(state.sysTimer);
  state.sysTimer = setInterval(loadSystem, 5000);
  await Promise.all([loadSystem(), loadNotices(1)]);
}

function bindNotices() {
  $("notices-prev").addEventListener("click", () => turnNotices(-1));
  $("notices-next").addEventListener("click", () => turnNotices(1));
  $("flag-clear").addEventListener("click", () => withBusy($("flag-clear"), async () => {
    try {
      const uid = $("flag-box").dataset.uid;
      await api("DELETE", `/api/admin/users/${uid}/flag`);
      toast(t("flag.cleared"));
      await showUser(uid);
    } catch (e) { toast(errText(e)); }
  }));
}

// ---------- 全服總榜 ----------

// 一列：名次（0 次沒有名次，顯示 –）、大頭貼、名稱與 UID、數值（unit 是 lb.days / lb.clicks）
function lbRow(e, unit) {
  const li = document.createElement("li");
  li.className = "lb-row";
  if (e.rank && e.rank <= 3) li.classList.add(`top${e.rank}`);
  if (state.me?.uid === e.uid) li.classList.add("me");
  const rank = document.createElement("span");
  rank.className = "lb-rank";
  rank.textContent = e.rank ?? "–";
  const avatar = document.createElement("img");
  avatar.className = "avatar lb-avatar";
  avatar.alt = "";
  avatar.width = avatar.height = 40;
  avatar.src = e.avatar_url || DEFAULT_AVATAR;
  const who = document.createElement("span");
  who.className = "lb-who";
  const name = document.createElement("a");
  name.className = "lb-name";
  name.href = `/u/${e.uid_str}`;
  name.textContent = e.display_name;
  const uid = document.createElement("span");
  showUid(uid, e);
  who.append(name, uid);
  const value = document.createElement("span");
  value.className = "lb-value";
  value.textContent = t(unit, { n: fmtNum(e.value) });
  li.append(rank, avatar, who, value);
  return li;
}

// me = 自己不在榜上時自己那一列，接在最後一名的「⋮」下面
function renderLbList(listId, emptyId, items, me, unit) {
  const rows = items.map((e) => lbRow(e, unit));
  if (me && items.length) {
    const gap = document.createElement("li");
    gap.className = "lb-gap";
    gap.textContent = "⋮";
    gap.setAttribute("aria-hidden", "true");
    rows.push(gap, lbRow(me, unit));
  }
  $(listId).replaceChildren(...rows);
  $(emptyId).hidden = items.length > 0;
}

async function showLeaderboard() {
  showView("view-leaderboard");
  document.title = `${t("lb.heading")} · ${SITE_TITLE}`;
  try {
    const r = await api("GET", "/api/leaderboard");
    $("lb-total-checkins").textContent = fmtNum(r.total_checkins);
    $("lb-total-clicks").textContent = fmtNum(r.total_clicks);
    renderLbList("lb-days", "lb-days-empty", r.by_days, r.me_days, "lb.days");
    renderLbList("lb-clicks", "lb-clicks-empty", r.by_clicks, r.me_clicks, "lb.clicks");
  } catch (e) {
    toast(errText(e));
  }
}

// ---------- 個人頁 ----------

async function showUser(uid) {
  showView("view-user");
  try {
    const u = await api("GET", `/api/users/${uid}?lang=${state.lang}`);
    $("user-card").hidden = false;
    $("user-missing").hidden = true;
    $("user-avatar").src = u.avatar_url || DEFAULT_AVATAR;
    $("user-name").textContent = u.display_name;
    showUid($("user-uid"), u);
    // 管理員：下面多一個設定這個 UID 顏色與稱號的表單
    const form = $("title-form");
    form.hidden = !state.me?.is_admin;
    $("user-edit").hidden = state.me?.uid !== u.uid; // 只能改自己的
    $("flag-box").hidden = !u.flagged;
    $("flag-box").dataset.uid = u.uid;
    form.dataset.uid = u.uid;
    $("title-text").value = u.title || "";
    $("title-color").value = u.title_color || "#ff8a1f";
    showError($("title-error"), null);
    $("user-stats").textContent = statsText(u);
    const bio = $("user-bio");
    if (u.bio_md.trim()) {
      bio.innerHTML = u.bio_html; // 伺服器端已關閉原始 HTML
      bio.classList.remove("empty");
    } else {
      bio.textContent = t("user.no_bio");
      bio.classList.add("empty");
    }
    const joined = new Date(u.created_at).toLocaleDateString(HTML_LANG[state.lang]);
    $("user-joined").textContent = t("user.joined", { d: joined });
    document.title = `${u.display_name} · ${SITE_TITLE}`;
  } catch {
    $("user-card").hidden = true;
    $("user-missing").hidden = false;
  }
}

// ---------- 管理員：指定 UID 的顏色與稱號 ----------

function bindTitle() {
  const form = $("title-form");
  const save = async (body) => {
    try {
      const u = await api("PUT", `/api/admin/users/${form.dataset.uid}/title`, body);
      state.cardBust = Date.now();
      toast(t("title.saved"));
      if (state.me && u.uid === state.me.uid) await loadMe();
      await showUser(u.uid_str);
    } catch (e) {
      showError($("title-error"), e);
    }
  };
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    withBusy($("title-save"), () => save({ title: $("title-text").value, color: $("title-color").value }));
  });
  $("title-clear").addEventListener("click", () => withBusy($("title-clear"), () => save({ title: "", color: "" })));
}

// ---------- 編輯個人資料 ----------

function bindProfile() {
  const dialog = $("profile-dialog");

  $("user-edit").addEventListener("click", () => {
    const me = state.me;
    $("edit-avatar").src = me.avatar_url || DEFAULT_AVATAR;
    $("edit-name").value = me.display_name;
    $("edit-bio").value = me.bio_md;
    setPreview(false);
    showError($("profile-error"), null);
    closeMenu();
    dialog.showModal();
  });

  $("profile-cancel").addEventListener("click", () => dialog.close());

  $("avatar-file").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    ev.target.value = "";
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) return showError($("profile-error"), { code: "file_too_large" });
    const fd = new FormData();
    fd.append("file", file);
    try {
      state.me = await api("PUT", "/api/me/avatar", fd);
      state.cardBust = Date.now();
      $("edit-avatar").src = state.me.avatar_url;
      showError($("profile-error"), null);
      renderSidebar();
    } catch (e) {
      showError($("profile-error"), e);
    }
  });

  $("preview-toggle").addEventListener("click", async () => {
    if (!$("edit-preview").hidden) return setPreview(false);
    try {
      const r = await api("POST", "/api/markdown", { md: $("edit-bio").value });
      $("edit-preview").innerHTML = r.html;
      setPreview(true);
    } catch (e) {
      showError($("profile-error"), e);
    }
  });

  $("profile-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    withBusy($("profile-save"), async () => {
      try {
        state.me = await api("PATCH", "/api/me", {
          display_name: $("edit-name").value,
          bio_md: $("edit-bio").value,
        });
        state.cardBust = Date.now();
        dialog.close();
        toast(t("profile.saved"));
        renderSidebar();
        await route();
      } catch (e) {
        showError($("profile-error"), e);
      }
    });
  });
}

function setPreview(on) {
  $("edit-preview").hidden = !on;
  $("edit-bio").hidden = on;
  $("preview-toggle").textContent = on ? t("profile.edit_back") : t("profile.preview");
}

// ---------- UID 搜尋 ----------

function bindSearch() {
  $("uid-search").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const n = $("uid-input").value.trim();
    if (!/^\d{1,8}$/.test(n)) return toast(t("search.invalid"));
    location.href = `/u/${n.padStart(8, "0")}`;
  });
}

// ---------- 手機選單 ----------

function openMenu() { $("sidebar").classList.add("open"); }
function closeMenu() { $("sidebar").classList.remove("open"); }

// ---------- 啟動 ----------

async function loadMe() {
  try {
    state.me = await api("GET", "/api/me");
  } catch {
    state.me = null;
  }
  renderSidebar();
}

async function route() {
  document.title = HOME_TITLE;
  const m = location.pathname.match(/^\/u\/(\d+)$/);
  if (m) return showUser(m[1]);
  if (location.pathname === "/gallery" || location.pathname === "/upload") return showUpload();
  if (location.pathname === "/images" || location.pathname === "/review") return showImages();
  if (location.pathname === "/notices") return showNotices();
  if (location.pathname === "/leaderboard") return showLeaderboard();
  return showCheckin();
}

async function init() {
  await loadLang(detectLang());
  bindAuth();
  bindCheckin();
  bindProfile();
  bindTitle();
  bindInstall();
  bindUpload();
  bindReview();
  bindNotices();
  bindSearch();

  $("menu-toggle").addEventListener("click", () => $("sidebar").classList.toggle("open"));

  $("lang").addEventListener("change", async (ev) => {
    await loadLang(ev.target.value);
    if (state.me) {
      try {
        // 語言也會用在信件、小卡與分享文字，所以同步到伺服器
        state.me = await api("PATCH", "/api/me", { lang: state.lang });
        state.cardBust = Date.now();
      } catch { /* 介面已經切換，伺服器同步失敗就算了 */ }
    }
    renderSidebar();
    if (!$("code-form").hidden) $("code-sent-msg").textContent = t("auth.sent", { email: state.email });
    if (state.zhiMode) { // 全螢幕畫面上的按鈕文字不是 data-i18n，換語言時重填
      $("zhi-exit").textContent = t(state.zhiMode === "more" ? "zhi.back" : "zhi.later");
      $("zhi-auto").textContent = t(state.zhiAuto ? "zhi.auto_on" : "zhi.auto");
      showZhiCount(false);
    }
    await route();
  });

  await loadMe();
  await route();
}

init();
