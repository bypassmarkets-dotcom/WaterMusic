/* SING TOGETHER 2027 — แผงควบคุมผู้ดูแล (/admin/<room>)
   ใช้เซสชันผู้ดูแลจากคุกกี้ (POST /wm/admin/login) + SSE role=admin */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const segs = location.pathname.split("/").filter(Boolean);
  const idx = segs.indexOf("admin");
  const ROOM = decodeURIComponent(idx >= 0 && segs[idx + 1] ? segs[idx + 1] : "");
  let S = null, es = null, isAdmin = false, closed = false;
  const P = window.WMParty;
  const K = window.WMKaraoke;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function toast(msg, kind) {
    const t = document.createElement("div");
    t.className = "toast " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "info") + " show";
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(() => { t.classList.remove("show"); setTimeout(() => t.remove(), 400); }, 2400);
  }

  async function api(path, body) {
    const r = await fetch(path, body ? {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ room: ROOM, role: "admin", ...body }),
    } : undefined);
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || j.code === "staff_required") {
      setAdmin(false);
      throw Object.assign(new Error(j.error || "ต้องเข้าสู่ระบบผู้ดูแล"), { code: "staff_required" });
    }
    if (r.status === 410) { showClosed(j.reason); throw new Error(j.error || "ห้องถูกปิด"); }
    if (!r.ok) throw Object.assign(new Error(j.error || "เกิดข้อผิดพลาด"), { code: j.code });
    return j;
  }
  const post = (path, body) => api(path, body || {});

  function setAdmin(ok) {
    isAdmin = ok;
    $("#loginView").classList.toggle("hidden", ok);
    $("#panel").classList.toggle("hidden", !ok);
  }

  function showClosed(reason) {
    closed = true;
    stopStream();
    setAdmin(false);
    $("#loginError").textContent = reason === "admin" ? "ห้องนี้ถูกปิดแล้ว" : "ห้องนี้ถูกปิดหรือหมดอายุแล้ว";
  }

  // ------------------------------------------------------------ login
  $("#loginRoom").textContent = ROOM;
  $("#loginForm").onsubmit = async (e) => {
    e.preventDefault();
    $("#loginError").textContent = "";
    try {
      await api("/wm/admin/login", { password: $("#loginPw").value });
      $("#loginPw").value = "";
      setAdmin(true);
      connect();
    } catch (err) {
      $("#loginError").textContent = err.message;
    }
  };
  $("#btnLogout").onclick = async () => {
    try { await api("/wm/admin/logout", {}); } catch (_) {}
    stopStream();
    setAdmin(false);
  };

  // ------------------------------------------------------------ SSE
  let reconnect = null;
  function stopStream() { clearTimeout(reconnect); if (es) { es.close(); es = null; } }
  function connect() {
    if (closed) return;
    stopStream();
    const source = new EventSource("/wm/events?role=admin&room=" + encodeURIComponent(ROOM));
    es = source;
    source.addEventListener("state", (e) => {
      if (es !== source) return;
      S = JSON.parse(e.data);
      if (S.closed) return showClosed(S.closed);
      render();
    });
    source.addEventListener("closed", (e) => {
      if (es !== source) return;
      showClosed(JSON.parse(e.data).reason);
    });
    source.onerror = () => {
      if (es !== source) return;
      source.close(); es = null;
      if (closed) return;
      // session may have expired → verify by poking an admin endpoint
      fetch("/wm/admin/check?room=" + encodeURIComponent(ROOM))
        .then((r) => { if (r.status === 401) { setAdmin(false); return; } if (!closed) reconnect = setTimeout(connect, 2500); })
        .catch(() => { if (!closed) reconnect = setTimeout(connect, 2500); });
    };
    fetch("/wm/admin/check?room=" + encodeURIComponent(ROOM)).then((r) => {
      if (r.ok) setAdmin(true); else setAdmin(false);
    }).catch(() => {});
  }

  // ------------------------------------------------------------ render
  let lastCd = null;
  function render() {
    if (!S) return;
    $("#pillGuests").textContent = "ผู้เข้าร่วม " + (S.guests || 0);
    $("#pillNow").textContent = S.now ? ("▶ " + S.now.title) : "ยังไม่มีเพลง";
    $("#btnAccept").textContent = S.accepting === false ? "เปิดรับเพลง" : "หยุดรับเพลง";
    if (document.activeElement !== $("#limitInput")) $("#limitInput").value = S.songLimit || 0;

    const party = S.party || {};
    const settings = party.settings || {};
    document.querySelectorAll("[data-setting]").forEach((sw) => {
      sw.setAttribute("aria-pressed", String(settings[sw.dataset.setting] !== false));
    });

    // queue
    const queue = S.queue || [];
    $("#queueCount").textContent = String(queue.length);
    $("#adminQueue").innerHTML = queue.length ? queue.map((it, i) => `
      <div class="admin-item">
        <img src="${esc(it.thumb)}" alt="" loading="lazy">
        <div class="meta">
          <div class="t">${i + 1}. ${esc(it.title)}</div>
          <div class="s">${esc(it.avatar || "🎤")} ${esc(it.nickname || "")} · ${esc(it.mode || "solo")}${(it.members || []).length ? " · " + esc((it.members || []).join(", ")) : ""}</div>
        </div>
        <div class="tools">
          <button data-move="up" data-id="${esc(it.id)}" ${i === 0 ? "disabled" : ""}>↑</button>
          <button data-move="down" data-id="${esc(it.id)}" ${i === queue.length - 1 ? "disabled" : ""}>↓</button>
          <button data-move="top" data-id="${esc(it.id)}" ${i === 0 ? "disabled" : ""}>⤒</button>
          <button class="danger" data-remove="${esc(it.id)}">ลบ</button>
        </div>
      </div>`).join("") : '<div class="muted">ไม่มีคิว</div>';

    // leaderboard + lucky
    const lb = party.leaderboard || [];
    $("#adminLb").innerHTML = lb.length ? lb.slice(0, 10).map((r, i) =>
      `<div class="admin-item"><div class="meta"><div class="t">${i + 1}. ${esc(r.avatar || "🎤")} ${esc(r.nickname)}</div>
       <div class="s">ร้อง ${r.songs} · ข้าม ${r.skipped} · รีแอกชัน ${r.reactions}</div></div><span class="st-pill gold">${r.score}</span></div>`
    ).join("") : '<div class="muted">ยังไม่มีคะแนน</div>';
    const lucky = party.luckyWinners || [];
    $("#adminLucky").innerHTML = lucky.length ? lucky.map((w) => `<div class="admin-item"><div class="meta"><div class="t">🎁 ${esc(w.avatar || "🎤")} ${esc(w.nickname)}</div></div></div>`).join("") : "";

    // singer change form prefill (only when user hasn't typed)
    const now = S.now;
    $("#btnChangeSinger").disabled = !now;
    if (now && !$("#singerName").dataset.touched) {
      $("#singerName").value = now.nickname || "";
      $("#singerAvatar").value = now.avatar || "🎤";
      $("#singerMode").value = now.mode || "solo";
      $("#singerMembers").value = (now.members || []).join(", ");
    }
    if (now && document.activeElement !== $("#lyricsVideo") && !$("#lyricsVideo").dataset.touched) {
      $("#lyricsVideo").value = now.videoId || "";
    }
    loadGuests();
  }

  async function loadGuests() {
    try {
      const r = await fetch("/wm/participants?room=" + encodeURIComponent(ROOM) + "&role=admin");
      if (!r.ok) return;
      const data = await r.json();
      const list = data.participants || [];
      $("#adminGuests").innerHTML = list.length ? list.map((g) => `
        <div class="admin-item"><div class="meta"><div class="t">${esc(g.avatar || "🎤")} ${esc(g.nickname)}</div></div>
        <div class="tools"><button class="danger" data-kick="${esc(g.id)}">เตะออก</button></div></div>`).join("")
        : '<div class="muted">ยังไม่มีผู้เข้าร่วมออนไลน์</div>';
    } catch (_) {}
  }

  // countdown pill (real Bangkok time)
  if (P) P.bindCountdown({ onTick(st) { const el = $("#pillCd"); if (el) el.textContent = "🎆 " + P.countdownText(st); } });
  setInterval(() => { if (isAdmin && S) refreshState(); }, 5000);
  async function refreshState() {
    try {
      const r = await fetch("/wm/room?room=" + encodeURIComponent(ROOM));
      if (r.ok) { S = await r.json(); render(); }
    } catch (_) {}
  }

  // ------------------------------------------------------------ actions
  document.addEventListener("click", async (e) => {
    const t = e.target;
    const cmd = t.closest("[data-cmd]");
    const mv = t.closest("[data-move]");
    const rm = t.closest("[data-remove]");
    const kick = t.closest("[data-kick]");
    const sw = t.closest("[data-setting]");
    try {
      if (cmd) { await post("/wm/host/cmd", { action: cmd.dataset.cmd }); return; }
      if (mv) { await post("/wm/host/move", { id: mv.dataset.id, to: mv.dataset.move }); return; }
      if (rm) { await post("/wm/remove", { id: rm.dataset.remove }); return; }
      if (kick) {
        if (!confirm("เตะผู้เข้าร่วมนี้ออกและลบเพลงที่รออยู่ใช่ไหม?")) return;
        await post("/wm/admin/kick", { id: kick.dataset.kick });
        loadGuests();
        return;
      }
      if (sw) {
        const key = sw.dataset.setting;
        const value = sw.getAttribute("aria-pressed") !== "true";
        await post("/wm/party/setting", { key, value });
        sw.setAttribute("aria-pressed", String(value));
        return;
      }
    } catch (err) { toast(err.message, "err"); }
  });

  $("#btnSkip").onclick = async () => { try { await post("/wm/skip", S?.now ? { id: S.now.id } : {}); toast("ข้ามแล้ว", "ok"); } catch (e) { toast(e.message, "err"); } };
  $("#btnLimit").onclick = async () => {
    const limit = Number($("#limitInput").value);
    try { await post("/wm/host/song-limit", { limit }); toast("บันทึกจำนวนเพลงต่อคนแล้ว", "ok"); } catch (e) { toast(e.message, "err"); }
  };
  $("#btnAccept").onclick = async () => {
    if (!S) return;
    try { await post("/wm/host/accepting", { on: S.accepting === false }); } catch (e) { toast(e.message, "err"); }
  };
  $("#btnRandomSong").onclick = async () => { try { await post("/wm/party/random-song"); toast("สุ่มเพลงแล้ว", "ok"); } catch (e) { toast(e.message, "err"); } };
  $("#btnRandomSinger").onclick = async () => { try { await post("/wm/party/random-singer"); toast("สุ่มนักร้องแล้ว", "ok"); } catch (e) { toast(e.message, "err"); } };
  $("#btnLucky").onclick = async () => { try { await post("/wm/party/lucky-draw"); toast("จับฉลากแล้ว", "ok"); } catch (e) { toast(e.message, "err"); } };
  $("#btnClear").onclick = async () => {
    if (!confirm("ล้างคิวทั้งหมดของห้องนี้?")) return;
    try { await post("/wm/host/clear"); toast("ล้างคิวแล้ว", "ok"); } catch (e) { toast(e.message, "err"); }
  };
  $("#btnClose").onclick = async () => {
    if (!confirm("ปิดห้อง " + ROOM + " ?")) return;
    try { await post("/wm/admin/close"); toast("ปิดห้องแล้ว", "ok"); showClosed("admin"); } catch (e) { toast(e.message, "err"); }
  };
  $("#btnExport").onclick = async () => {
    try {
      const data = await post("/wm/admin/export");
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "sing-together-" + ROOM + "-summary.json";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      toast("ดาวน์โหลดสรุปงานแล้ว", "ok");
    } catch (e) { toast(e.message, "err"); }
  };
  $("#btnChangeSinger").onclick = async () => {
    if (!S?.now) return;
    try {
      await post("/wm/host/change-singer", {
        id: S.now.id,
        nickname: $("#singerName").value.trim(),
        avatar: $("#singerAvatar").value.trim() || "🎤",
        mode: $("#singerMode").value,
        members: $("#singerMembers").value.split(",").map((s) => s.trim()).filter(Boolean),
      });
      toast("เปลี่ยนนักร้องแล้ว", "ok");
    } catch (e) { toast(e.message, "err"); }
  };
  ["#singerName", "#singerAvatar", "#singerMode", "#singerMembers"].forEach((sel) => {
    $(sel).addEventListener("input", () => { $("#singerName").dataset.touched = "1"; });
  });
  $("#lyricsVideo").addEventListener("input", () => { $("#lyricsVideo").dataset.touched = "1"; });

  // ---- lyrics editor ----
  let lyricsLoaded = null;
  function setLyricsStatus(msg) { $("#lyricsStatus").textContent = msg; }
  $("#btnLyricsLoad").onclick = async () => {
    const vid = $("#lyricsVideo").value.trim();
    if (!/^[A-Za-z0-9_-]{11}$/.test(vid)) return setLyricsStatus("video ID ต้องมี 11 ตัวอักษร");
    try {
      const r = await fetch(`/wm/lyrics?room=${encodeURIComponent(ROOM)}&videoId=${encodeURIComponent(vid)}`);
      const data = await r.json();
      if (data.lyrics && data.lyrics.lines.length) {
        lyricsLoaded = data.lyrics;
        $("#lrcText").value = K.serializeLrc(data.lyrics.lines, data.lyrics.title, data.lyrics.artist);
        $("#offsetInput").value = data.lyrics.offsetMs || 0;
        setLyricsStatus("โหลดแล้ว: " + data.lyrics.lines.length + " บรรทัด (" + data.lyrics.source + ")");
      } else {
        lyricsLoaded = null;
        setLyricsStatus("ยังไม่มีเนื้อเพลงของเพลงนี้ — วาง LRC แล้วกดบันทึก");
      }
    } catch (e) { setLyricsStatus("โหลดไม่สำเร็จ"); }
  };
  $("#btnLyricsSave").onclick = async () => {
    const vid = $("#lyricsVideo").value.trim();
    if (!/^[A-Za-z0-9_-]{11}$/.test(vid)) return setLyricsStatus("video ID ต้องมี 11 ตัวอักษร");
    const text = $("#lrcText").value.trim();
    if (!text) return setLyricsStatus("ยังไม่มีเนื้อเพลง");
    let payload;
    if (/\[\d{1,3}:\d{1,2}/.test(text)) {
      const parsed = K.parseLrc(text);
      if (!parsed.lines.length) return setLyricsStatus("ไม่พบบรรทัดที่มีเวลา [mm:ss.xx]");
      payload = { videoId: vid, lrc: text, offsetMs: Number($("#offsetInput").value) || 0 };
    } else {
      // plain text, no timestamps: enter manually as untimed (time=0) is NOT allowed → tell user to add timings
      return setLyricsStatus("ต้องมีเวลา [mm:ss.xx] ต้นบรรทัด เช่น [00:10.00] ข้อความ");
    }
    try {
      await post("/wm/lyrics/set", payload);
      setLyricsStatus("บันทึกเนื้อเพลงแล้ว");
      toast("บันทึกเนื้อเพลงแล้ว", "ok");
    } catch (e) { setLyricsStatus(e.message); toast(e.message, "err"); }
  };
  $("#btnLyricsOffset").onclick = async () => {
    const vid = $("#lyricsVideo").value.trim();
    try {
      await post("/wm/lyrics/offset", { videoId: vid, offsetMs: Number($("#offsetInput").value) || 0 });
      setLyricsStatus("บันทึก offset แล้ว");
    } catch (e) { setLyricsStatus(e.message); toast(e.message, "err"); }
  };
  $("#btnLyricsDelete").onclick = async () => {
    const vid = $("#lyricsVideo").value.trim();
    if (!confirm("ลบเนื้อเพลงของเพลงนี้?")) return;
    try {
      await post("/wm/lyrics/delete", { videoId: vid });
      $("#lrcText").value = "";
      setLyricsStatus("ลบเนื้อเพลงแล้ว");
    } catch (e) { setLyricsStatus(e.message); toast(e.message, "err"); }
  };

  // ------------------------------------------------------------ boot
  if (!ROOM) {
    $("#loginError").textContent = "ไม่พบชื่อห้องใน URL (ต้องเป็น /admin/<ชื่อห้อง>)";
  } else {
    fetch("/wm/admin/check?room=" + encodeURIComponent(ROOM)).then((r) => {
      if (r.ok) { setAdmin(true); connect(); }
      else setAdmin(false);
    }).catch(() => setAdmin(false));
  }
})();
