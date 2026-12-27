/* SING TOGETHER 2027 — หน้าแรก: สร้างห้อง / เข้าห้อง / สแกน QR + นับถอยหลังปีใหม่ */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} },
  };

  // ชื่อห้อง case-sensitive: เก็บตามที่พิมพ์ ตัดเฉพาะช่องว่างหัวท้ายและความยาวเกิน 40
  const cleanName = (v) => (v || "").trim().slice(0, 40);

  const TIC = {
    ok: '<svg class="tic" viewBox="0 0 24 24"><path d="M5 13l4.5 4.5L19 7.5"/></svg>',
    err: '<svg class="tic" viewBox="0 0 24 24"><path d="M6 6l12 12"/><path d="M18 6L6 18"/></svg>',
    info: '<svg class="tic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 7.5v.7"/></svg>',
  };
  const activeToasts = new Set();

  function dismissToast(t) {
    if (!t || t.classList.contains("dismiss")) return;
    clearTimeout(t._kill);
    activeToasts.delete(t);
    t.classList.remove("show");
    t.classList.add("dismiss");
    t.addEventListener("transitionend", (e) => {
      if (e.propertyName === "opacity") t.remove();
    }, { once: true });
    setTimeout(() => t.remove(), 700);
  }

  function toast(msg, kind) {
    for (const old of activeToasts) dismissToast(old);
    const k = kind === "ok" ? "ok" : kind === "err" ? "err" : "info";
    const t = document.createElement("div");
    t.className = "toast " + k;
    t.innerHTML = TIC[k] + "<span></span>";
    t.lastChild.textContent = window.t ? window.t(msg) : msg;
    document.body.appendChild(t);
    activeToasts.add(t);
    requestAnimationFrame(() => requestAnimationFrame(() => t.classList.add("show")));
    t._kill = setTimeout(() => dismissToast(t), 2800);
  }

  /* ---------------------------------------------------- sparkles background */
  (function sparkles() {
    const box = document.querySelector(".st-sparkles");
    if (!box) return;
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduce) return;
    for (let i = 0; i < 26; i++) {
      const s = document.createElement("i");
      s.style.left = (Math.random() * 100).toFixed(2) + "%";
      s.style.top = (Math.random() * 100).toFixed(2) + "%";
      s.style.animationDelay = (Math.random() * 3.6).toFixed(2) + "s";
      s.style.opacity = (0.25 + Math.random() * 0.5).toFixed(2);
      box.appendChild(s);
    }
  })();

  /* ---------------------------------------------------- countdown (real clock) */
  const P = window.WMParty;
  if (P) {
    P.bindCountdown({
      days: $("#cdDays"), hours: $("#cdHours"), minutes: $("#cdMinutes"), seconds: $("#cdSeconds"),
      year: $("#heroYear"), clock: $("#cdClock"), root: $("#countdown"),
      onTick(st) {
        const target = $("#cdTarget");
        if (target) target.textContent = "1 ม.ค. " + st.year + " · 00:00";
        const box = $("#cdSecondsBox");
        if (box) box.classList.toggle("is-newyear", st.phase === "celebration");
      },
      onCelebrate(year) {
        toast("🎉 สุขสันต์วันปีใหม่ " + year + "!", "ok");
      },
      onPhase(phase, year) {
        if (phase === "celebration") document.getElementById("cdTarget") && (document.getElementById("cdTarget").textContent = "🎉 สุขสันต์วันปีใหม่ " + year);
      },
    });
  }

  /* ---------------------------------------------------- create room (Host) */
  const createForm = $("#createForm");
  if (createForm) {
    createForm.onsubmit = (e) => {
      e.preventDefault();
      const key = cleanName($("#createKey").value);
      if (!key) { $("#createKey").focus(); return; }
      store.set("wm.lastRoom", key);
      location.href = "/host/" + encodeURIComponent(key);
    };
  }

  /* ---------------------------------------------------- join existing room */
  const joinForm = $("#joinForm");
  if (joinForm) {
    const last = store.get("wm.lastRoom") || "";
    if ($("#joinKey") && last && !$("#joinKey").value) $("#joinKey").value = last;
    joinForm.onsubmit = (e) => {
      e.preventDefault();
      const key = cleanName($("#joinKey").value);
      if (!key) return $("#joinKey").focus();
      store.set("wm.lastRoom", key);
      location.href = "/r/" + encodeURIComponent(key);
    };
  }

  /* ---------------------------------------------------- scan-QR help */
  const scanBtn = $("#scanBtn");
  if (scanBtn) {
    scanBtn.onclick = () => {
      const help = document.createElement("dialog");
      help.className = "st-card";
      help.style.cssText = "max-width:440px;border:1px solid var(--glass-line);color:var(--text)";
      const t = window.t || ((s) => s);
      help.innerHTML = `
        <h2>${t("สแกน QR จากจอใหญ่")}</h2>
        <p>${t("เปิดแอปกล้องมือถือ แล้วเล็งไปที่ QR บนจอใหญ่ แตะลิงก์ที่ขึ้นเพื่อเข้าห้อง ระบบจะพาไปหน้าผู้ฟังพร้อมรหัสเชิญโดยอัตโนมัติ")}</p>
        <p class="muted">${t("หากสแกนไม่ได้ ให้พิมพ์ชื่อห้องด้านบนแทน แล้วใส่รหัสเข้าห้อง 6 หลักที่แสดงบนจอใหญ่")}</p>
        <form method="dialog"><button class="btn" type="submit">${t("ตกลง")}</button></form>`;
      document.body.appendChild(help);
      if (typeof help.showModal === "function") help.showModal(); else help.setAttribute("open", "");
      help.addEventListener("close", () => help.remove(), { once: true });
    };
  }

  /* ---------------------------------------------------- legacy host button corner */
  const hostBtn = $("#hostBtn");
  const hostForm = $("#hostForm");
  if (hostBtn && hostForm) {
    const showHostForm = (open) => {
      hostForm.toggleAttribute("inert", !open);
      hostBtn.setAttribute("aria-expanded", String(open));
    };
    hostBtn.onclick = () => {
      const open = hostForm.hasAttribute("inert");
      showHostForm(open);
      if (open) {
        $("#hostKey").value = ($("#joinKey") && $("#joinKey").value) || store.get("wm.lastRoom") || "";
        $("#hostKey").focus();
      }
    };
    hostForm.onsubmit = (e) => {
      e.preventDefault();
      const key = cleanName($("#hostKey").value);
      if (!key) return $("#hostKey").focus();
      store.set("wm.lastRoom", key);
      location.href = "/host/" + encodeURIComponent(key);
    };
  }
})();
