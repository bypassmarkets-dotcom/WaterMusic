/* SING TOGETHER 2027 — shared party helpers (countdown, FX, reactions)
   No dependencies. Exposes window.WMParty. */
(function () {
  "use strict";

  const BKK_OFFSET_MS = 7 * 3600 * 1000;

  /* ---- Bangkok New Year countdown (computed from the real system clock) ---- */
  function nextNewYear(nowMs) {
    const year = new Date(nowMs + BKK_OFFSET_MS).getUTCFullYear();
    let target = Date.UTC(year, 0, 1) - BKK_OFFSET_MS; // Bangkok 00:00 Jan 1
    if (nowMs >= target) target = Date.UTC(year + 1, 0, 1) - BKK_OFFSET_MS;
    return target;
  }

  function splitRemaining(ms) {
    let total = Math.max(0, Math.floor(ms / 1000));
    const days = Math.floor(total / 86400); total -= days * 86400;
    const hours = Math.floor(total / 3600); total -= hours * 3600;
    const minutes = Math.floor(total / 60);
    const seconds = total - minutes * 60;
    return { days, hours, minutes, seconds };
  }

  const CELEBRATION_MS = 15 * 60 * 1000; // matches the server's 15-minute window

  function countdownState(nowMs) {
    const target = nextNewYear(nowMs);
    const left = target - nowMs;
    const year = new Date(target + BKK_OFFSET_MS).getUTCFullYear();
    if (left > 0) return { phase: "before", target, year, leftMs: left, parts: splitRemaining(left) };
    if (nowMs - target <= CELEBRATION_MS) {
      return { phase: "celebration", target, year, leftMs: 0, parts: splitRemaining(0) };
    }
    return { phase: "after", target, year, leftMs: 0, parts: splitRemaining(0) };
  }

  const TH_MONTHS = [];
  function bangkokTimeString(nowMs) {
    const d = new Date(nowMs + BKK_OFFSET_MS);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
  }

  /* Tick a countdown into a set of <b> elements. Returns a stop() function. */
  function bindCountdown(els, opts) {
    const o = opts || {};
    let raf = null, stopped = false;
    function paint() {
      if (stopped) return;
      const now = Date.now();
      const st = countdownState(now);
      if (o.onPhase && st.phase !== o.lastPhase) {
        if (o.lastPhase === "before" && st.phase === "celebration") {
          if (o.onCelebrate) o.onCelebrate(st.year);
        }
        if (o.onPhase) o.onPhase(st.phase, st.year);
        o.lastPhase = st.phase;
      }
      if (els.days) els.days.textContent = String(st.parts.days);
      if (els.hours) els.hours.textContent = String(st.parts.hours);
      if (els.minutes) els.minutes.textContent = String(st.parts.minutes);
      if (els.seconds) els.seconds.textContent = String(st.parts.seconds).padStart(2, "0");
      if (els.year) els.year.textContent = String(st.year);
      if (els.clock) els.clock.textContent = bangkokTimeString(now);
      if (els.root) els.root.dataset.phase = st.phase;
      if (els.onTick) els.onTick(st);
      raf = setTimeout(paint, 250);
    }
    paint();
    return () => { stopped = true; clearTimeout(raf); };
  }

  /* Short text for compact chips: "4 วัน 10:43:32" / "12:03:59" / "🎉 HAPPY NEW YEAR" */
  function countdownText(st) {
    if (st.phase === "celebration") return "🎉 " + st.year;
    if (st.phase === "after") return "🎉 " + st.year;
    const p = st.parts;
    const hh = String(p.hours).padStart(2, "0");
    const mm = String(p.minutes).padStart(2, "0");
    const ss = String(p.seconds).padStart(2, "0");
    return p.days > 0 ? `${p.days} วัน ${hh}:${mm}:${ss}` : `${hh}:${mm}:${ss}`;
  }

  /* ---------------------------------------------------------------- FX layer */

  function createFX(container) {
    const root = container;
    if (!root) return { float() {}, fireworks() {}, confetti() {}, applause() {}, clear() {} };
    root.classList.add("st-fx");
    let canvas = root.querySelector("canvas");
    if (!canvas) {
      canvas = document.createElement("canvas");
      root.appendChild(canvas);
    }
    const ctx = canvas.getContext("2d");
    const particles = [];
    let running = false, last = 0, dpr = 1;
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    function size() {
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.floor(window.innerWidth * dpr);
      canvas.height = Math.floor(window.innerHeight * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    size();
    window.addEventListener("resize", size);

    const GOLD = ["#f2d08a", "#ffe9b8", "#d9b258", "#ffffff"];
    const NEON = ["#c084fc", "#4f8cff", "#38bdf8", "#f2d08a"];

    function burst(x, y, colors, count, power) {
      for (let i = 0; i < count; i++) {
        const a = Math.random() * Math.PI * 2;
        const v = (0.4 + Math.random() * 0.9) * power;
        particles.push({
          x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v,
          life: 1, decay: 0.008 + Math.random() * 0.012,
          color: colors[Math.floor(Math.random() * colors.length)],
          size: 1.4 + Math.random() * 2.2, gravity: 0.035,
        });
      }
      if (particles.length > 1400) particles.splice(0, particles.length - 1400);
      start();
    }

    function shootFirework(x, y, colors) {
      const color = (colors || NEON)[Math.floor(Math.random() * (colors || NEON).length)];
      burst(x, y, [color, ...GOLD], 46, 5.4);
    }

    function start() {
      if (running || reduce) return;
      running = true;
      last = performance.now();
      requestAnimationFrame(frame);
    }

    function frame(t) {
      const dt = Math.min(3, (t - last) / 16.6);
      last = t;
      ctx.clearRect(0, 0, canvas.width / dpr, canvas.height / dpr);
      for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        p.vy += p.gravity * dt;
        p.vx *= 0.985;
        p.life -= p.decay * dt;
        if (p.life <= 0) { particles.splice(i, 1); continue; }
        ctx.globalAlpha = Math.max(0, p.life);
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
      if (particles.length) {
        requestAnimationFrame(frame);
      } else {
        running = false;
        ctx.clearRect(0, 0, canvas.width / dpr, canvas.height / dpr);
      }
    }

    function floatEmoji(emoji, opts) {
      const o = opts || {};
      const node = document.createElement("span");
      node.className = "st-float";
      node.textContent = emoji;
      const spread = o.spread || 0.6;
      const left = 30 + Math.random() * 40 + (Math.random() - 0.5) * spread * 100;
      node.style.left = Math.max(2, Math.min(92, left)) + "%";
      node.style.setProperty("--spin", (Math.random() * 40 - 20) + "deg");
      node.style.fontSize = (o.size || 30) + Math.random() * 14 + "px";
      root.appendChild(node);
      setTimeout(() => node.remove(), 2500);
    }

    function fireworkShow(count) {
      if (reduce) return;
      const n = count || 4;
      for (let i = 0; i < n; i++) {
        setTimeout(() => {
          shootFirework(
            window.innerWidth * (0.15 + Math.random() * 0.7),
            window.innerHeight * (0.15 + Math.random() * 0.45)
          );
        }, i * 180 + Math.random() * 90);
      }
    }

    function confettiShow(count) {
      if (reduce) return;
      const n = count || 90;
      const w = window.innerWidth;
      for (let i = 0; i < n; i++) {
        const x = Math.random() * w;
        particles.push({
          x, y: -10 - Math.random() * 120,
          vx: (Math.random() - 0.5) * 1.6, vy: 1.6 + Math.random() * 2.6,
          life: 1, decay: 0.004 + Math.random() * 0.004,
          color: (i % 3 ? GOLD : NEON)[Math.floor(Math.random() * 3)],
          size: 2.5 + Math.random() * 2.8, gravity: 0.012,
        });
      }
      start();
    }

    return {
      float: floatEmoji,
      fireworks: fireworkShow,
      shoot: shootFirework,
      confetti: confettiShow,
      clear() { particles.length = 0; },
    };
  }

  /* Reaction kind → emoji (mirrors backend.party.REACTIONS) */
  const REACTION_EMOJI = {
    clap: "👏", heart: "❤️", fire: "🔥", firework: "🎆",
    confetti: "🎉", bravo: "🙌", love: "😍", cheer: "🥳",
  };

  /* Play a reaction effect on an FX layer (Host screen). */
  function playReaction(fx, event) {
    if (!fx || !event) return;
    const effect = event.effect || "applause";
    const emoji = event.emoji || REACTION_EMOJI[event.kind] || "✨";
    if (effect === "fireworks") {
      fx.fireworks(3);
      fx.float(emoji, { size: 34 });
    } else if (effect === "confetti") {
      fx.confetti(120);
      fx.float(emoji, { size: 30 });
    } else if (effect === "hearts") {
      for (let i = 0; i < 5; i++) setTimeout(() => fx.float(emoji, { size: 30 }), i * 90);
    } else if (effect === "fire") {
      for (let i = 0; i < 3; i++) setTimeout(() => fx.float(emoji, { size: 32 }), i * 100);
    } else {
      for (let i = 0; i < 4; i++) setTimeout(() => fx.float(emoji, { size: 30, spread: 0.9 }), i * 120);
    }
  }

  function celebrate(fx) {
    if (!fx) return;
    fx.fireworks(6);
    fx.confetti(160);
    setTimeout(() => fx.fireworks(5), 900);
    setTimeout(() => fx.confetti(140), 1400);
  }

  /* Optional tiny WebAudio "ding" for the celebration (no external files). */
  let audioCtx = null;
  function chime(kind) {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audioCtx = audioCtx || new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      const notes = kind === "newyear" ? [523.25, 659.25, 783.99, 1046.5] : [783.99, 1046.5];
      notes.forEach((freq, i) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.0001, now + i * 0.14);
        gain.gain.exponentialRampToValueAtTime(0.18, now + i * 0.14 + 0.03);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.14 + 0.6);
        osc.connect(gain).connect(audioCtx.destination);
        osc.start(now + i * 0.14);
        osc.stop(now + i * 0.14 + 0.65);
      });
    } catch (_) {}
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  window.WMParty = {
    REACTION_EMOJI, REACTIONS: [
      { kind: "clap", emoji: "👏", label: "ปรบมือ" },
      { kind: "heart", emoji: "❤️", label: "หัวใจ" },
      { kind: "fire", emoji: "🔥", label: "ไฟ" },
      { kind: "firework", emoji: "🎆", label: "ดอกไม้ไฟ" },
      { kind: "confetti", emoji: "🎉", label: "คอนเฟตตี" },
    ],
    nextNewYear, splitRemaining, countdownState, countdownText, bangkokTimeString,
    bindCountdown, createFX, playReaction, celebrate, chime, esc,
  };
})();
