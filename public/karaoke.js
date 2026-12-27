/* SING TOGETHER 2027 — karaoke lyric engine (browser side)
   Mirrors backend/lyrics.py: milliseconds, grouping equal timestamps,
   offset adjustment, LRC parse/serialise for the admin editor.
   Exposes window.WMKaraoke. */
(function () {
  "use strict";

  const MAX_LINES = 500;
  const MAX_OFFSET = 10000;

  function parseLrc(text) {
    const lines = [];
    let offsetMs = 0, title = "", artist = "";
    const src = String(text || "").replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
    for (const raw of src.split("\n")) {
      const line = raw.trim();
      if (!line) continue;
      const meta = line.match(/^\[(ti|ar|offset)\s*:\s*(.*?)\]\s*$/i);
      if (meta) {
        const k = meta[1].toLowerCase(), v = meta[2].trim();
        if (k === "offset") { const n = parseInt(v, 10); offsetMs = Number.isFinite(n) ? n : 0; }
        else if (k === "ti") title = v.slice(0, 200);
        else if (k === "ar") artist = v.slice(0, 200);
        continue;
      }
      const tags = [...line.matchAll(/\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g)];
      if (!tags.length) continue;
      const body = line.replace(/\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g, "")
        .replace(/<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>/g, "").trim();
      if (!body) continue;
      for (const t of tags) {
        const ms = (parseInt(t[1], 10) * 60 + parseInt(t[2], 10)) * 1000
          + parseInt(((t[3] || "") + "000").slice(0, 3), 10);
        lines.push({ time: Math.max(0, ms + offsetMs), text: body.slice(0, 300) });
      }
    }
    lines.sort((a, b) => a.time - b.time);
    if (lines.length > MAX_LINES) lines.length = MAX_LINES;
    return { lines, offsetMs, title, artist };
  }

  function serializeLrc(lines, title, artist) {
    const out = [];
    if (title) out.push("[ti:" + title + "]");
    if (artist) out.push("[ar:" + artist + "]");
    for (const l of lines || []) {
      if (l.time == null) continue;
      const t = Math.max(0, Math.round(l.time));
      const m = Math.floor(t / 60000), s = Math.floor((t % 60000) / 1000), ms = t % 1000;
      out.push("[" + String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0") + "." + String(ms).padStart(3, "0") + "] " + (l.text || ""));
    }
    return out.join("\n");
  }

  /* Return {start, end} index pair of the active timestamp group, or null. */
  function activeGroup(lines, posMs) {
    if (!lines || !lines.length) return null;
    let active = -1;
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].time == null) continue;
      if (lines[i].time <= posMs) active = i; else break;
    }
    if (active < 0) return null;
    const t = lines[active].time;
    let start = active, end = active + 1;
    while (start > 0 && lines[start - 1].time === t) start--;
    while (end < lines.length && lines[end].time === t) end++;
    return { start, end };
  }

  /* Create a lyric renderer bound to a layer element.
     opts = { layer, getLines(), getOffset(), getFontSize?() }
     Call update(posMs) on every animation frame / tick. */
  function create(opts) {
    const layer = opts.layer;
    let lastKey = "";
    let nodes = { prev: null, active: [], next: null };

    function build() {
      layer.innerHTML = "";
      nodes = { prev: document.createElement("div"), active: [], next: document.createElement("div") };
      nodes.prev.className = "lyr-slot";
      nodes.next.className = "lyr-slot";
      const prev = document.createElement("div");
      prev.className = "lyr-line is-prev";
      nodes.prev.appendChild(prev);
      nodes.prev._line = prev;
      const activeSlot = document.createElement("div");
      activeSlot.className = "lyr-slot lyr-active-slot";
      const next = document.createElement("div");
      next.className = "lyr-line is-next";
      nodes.next.appendChild(next);
      nodes.next._line = next;
      layer.appendChild(nodes.prev);
      layer.appendChild(activeSlot);
      layer.appendChild(nodes.next);
      nodes.activeSlot = activeSlot;
    }

    function render(activeIdx, lines) {
      const key = activeIdx === null ? "none" : String(activeIdx) + "|" + lines.length;
      if (key !== lastKey) {
        lastKey = key;
        if (activeIdx === null) {
          nodes.prev._line.textContent = "";
          nodes.next._line.textContent = "";
          nodes.activeSlot.innerHTML = "";
          const first = lines && lines.length ? lines[0].text : "";
          nodes.next._line.textContent = first || "";
          return;
        }
        // previous timed line (excluding the active group)
        let p = activeIdx - 1;
        while (p >= 0 && lines[p].time === null) p--;
        nodes.prev._line.textContent = p >= 0 ? lines[p].text : "";
        // active group lines (same timestamp)
        const t = lines[activeIdx].time;
        let s = activeIdx, e = activeIdx + 1;
        while (s > 0 && lines[s - 1].time === t) s--;
        while (e < lines.length && lines[e].time === t) e++;
        nodes.activeSlot.innerHTML = "";
        for (let i = s; i < e; i++) {
          const div = document.createElement("div");
          div.className = "lyr-line is-active";
          div.textContent = lines[i].text;
          nodes.activeSlot.appendChild(div);
        }
        // next timed line
        let n = e;
        while (n < lines.length && lines[n].time === null) n++;
        nodes.next._line.textContent = n < lines.length ? lines[n].text : "";
      }
    }

    build();

    return {
      update(posMs) {
        const lines = opts.getLines ? opts.getLines() : [];
        if (!lines || !lines.length) {
          if (lastKey !== "empty") {
            lastKey = "empty";
            layer.innerHTML = '<div class="lyr-empty">♪ ยังไม่มีเนื้อเพลงของเพลงนี้ — ผู้ดูแลสามารถเพิ่ม LRC ได้ที่หน้าผู้ดูแล</div>';
            layer.hidden = false;
          }
          return;
        }
        if (lastKey === "empty" || !layer.querySelector(".lyr-slot")) { build(); lastKey = ""; }
        const offset = opts.getOffset ? opts.getOffset() : 0;
        const group = activeGroup(lines, posMs - offset);
        render(group ? group.start : null, lines);
      },
      reset() { lastKey = ""; build(); },
      layer,
      nodes,
    };
  }

  window.WMKaraoke = { parseLrc, serializeLrc, activeGroup, create, MAX_OFFSET };
})();
