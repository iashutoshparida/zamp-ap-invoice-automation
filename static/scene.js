/* The street scene, particles and sound effects. This file only draws: it knows nothing about invoices. */

const Sound = (() => {
  const KEY = "veripay-sound";
  let audio = null;
  let on = false;
  try {
    on = localStorage.getItem(KEY) === "on";
  } catch {
    /* Storage can be blocked. Sound then simply starts off. */
  }

  function tone(freq, at, length, type = "triangle", volume = 0.1, slideTo = freq) {
    const t = audio.currentTime + at;
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t);
    osc.frequency.exponentialRampToValueAtTime(slideTo, t + length);
    gain.gain.setValueAtTime(volume, t);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + length);
    osc.connect(gain).connect(audio.destination);
    osc.start(t);
    osc.stop(t + length);
  }

  const EFFECTS = {
    ride: () => tone(120, 0, 0.35, "sawtooth", 0.035, 210),
    stop: (n) => tone([523, 587, 659, 784, 880][n - 1], 0, 0.18),
    PASS: () => tone(1046, 0, 0.07, "square", 0.03),
    WARN: () => tone(440, 0, 0.12, "square", 0.05),
    FAIL: () => tone(170, 0, 0.18, "sawtooth", 0.07, 110),
    good: () => [523, 659, 784, 1046].forEach((f, i) => tone(f, i * 0.09, 0.28)),
    warn: () => [659, 494].forEach((f, i) => tone(f, i * 0.16, 0.26, "square", 0.05)),
    bad: () => {
      tone(150, 0, 0.35, "square", 0.1, 45);
      tone(98, 0.14, 0.5, "sawtooth", 0.06, 60);
    },
    trophy: () => [784, 988, 1175, 1568].forEach((f, i) => tone(f, i * 0.07, 0.3)),
  };

  return {
    get on() {
      return on;
    },
    toggle() {
      on = !on;
      try {
        localStorage.setItem(KEY, on ? "on" : "off");
      } catch {
        /* Not remembered, still works for this visit. */
      }
      if (on) this.play("stop", 5);
      return on;
    },
    play(name, arg) {
      if (!on) return;
      audio ??= new AudioContext();
      if (audio.state === "suspended") audio.resume();
      EFFECTS[name]?.(arg);
    },
  };
})();

const Scene = (() => {
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const hero = document.getElementById("hero");
  const world = document.getElementById("world");
  const pop = document.getElementById("tower-pop");
  const canvas = document.getElementById("fx");
  const wait = (ms) => new Promise((done) => setTimeout(done, calm.matches ? 0 : ms));
  const stop = (n) => world.querySelector(`[data-stop="${n}"]`);

  // Nine windows on the tower, one per check.
  document.getElementById("tower-windows").innerHTML = Array.from({ length: 9 }, (_, i) => {
    const x = 42 + (i % 3) * 42;
    const y = 74 + Math.floor(i / 3) * 43;
    return `<g class="win" transform="translate(${x} ${y})"><rect width="32" height="35" rx="7"/>
      <path class="m-pass" d="m9 18 5 5 9-11"/><path class="m-warn" d="M16 9v10M16 25.5h.01"/><path class="m-fail" d="m10 11 12 12M22 11 10 23"/><path class="m-skip" d="M10 17.5h12"/></g>`;
  }).join("");
  const windows = [...world.querySelectorAll(".win")];

  function reset() {
    hero.removeAttribute("data-tone");
    hero.classList.remove("shake");
    world.querySelectorAll("[data-state]").forEach((el) => el.removeAttribute("data-state"));
    windows.forEach((w) => w.removeAttribute("data-s"));
    pop.classList.remove("show");
    delete world.dataset.lamp;
    stop(2).removeAttribute("data-ok");
    // Jump back to the start of the street without driving backwards.
    world.classList.add("jump");
    world.dataset.at = "away";
    void world.offsetWidth;
    world.classList.remove("jump");
  }

  async function rideTo(n) {
    world.classList.add("riding");
    world.dataset.at = n;
    Sound.play("ride");
    await wait(440);
    world.classList.remove("riding");
    stop(n).dataset.state = "active";
    await wait(110);
  }

  function leave(n) {
    stop(n).dataset.state = "done";
    Sound.play("stop", n);
  }

  async function lightWindows(statuses) {
    for (const [i, status] of statuses.entries()) {
      if (windows[i]) windows[i].dataset.s = status;
      Sound.play(status);
      await wait(65);
    }
  }

  function tickShop(matched) {
    stop(2).toggleAttribute("data-ok", matched);
  }

  function setLamp(tone) {
    world.dataset.lamp = tone;
  }

  function shout(text) {
    pop.textContent = text;
    pop.dataset.text = text;
    pop.classList.add("show");
  }

  function finale(tone) {
    hero.dataset.tone = tone;
    Sound.play(tone);
    if (tone === "bad" && !calm.matches) {
      hero.classList.remove("shake");
      void hero.offsetWidth;
      hero.classList.add("shake");
    }
    burst(tone);
  }

  /* ---- particles: receipts and coins for good news, warning triangles or shards otherwise ---- */

  const KINDS = {
    good: { count: 110, shapes: ["slip", "coin", "chip"], colors: ["#0b7f31", "#ffffff", "#ff8b5e", "#37b6e9"] },
    warn: { count: 46, shapes: ["tri"], colors: ["#f07a13", "#ffffff", "#1c1a12"] },
    bad: { count: 60, shapes: ["shard"], colors: ["#d62f1f", "#1c1a12", "#ffffff"] },
  };
  let bits = [];
  let frame = 0;

  function burst(tone) {
    if (calm.matches) return;
    const kind = KINDS[tone];
    const { width, height } = hero.getBoundingClientRect();
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = width * scale;
    canvas.height = height * scale;
    const spread = Math.min(width, 900);
    bits = Array.from({ length: kind.count }, (_, i) => {
      const angle = -Math.PI / 2 + (Math.random() - 0.5) * 1.9;
      const speed = 320 + Math.random() * 520;
      return {
        x: Math.min(width * 0.26, 340) + (Math.random() - 0.5) * 160,
        y: height * 0.42,
        vx: Math.cos(angle) * speed * (spread / 900) + 60,
        vy: Math.sin(angle) * speed,
        spin: Math.random() * 6,
        turn: (Math.random() - 0.5) * 12,
        size: 6 + Math.random() * 8,
        shape: kind.shapes[i % kind.shapes.length],
        color: kind.colors[i % kind.colors.length],
        life: 1.5 + Math.random() * 0.7,
      };
    });
    cancelAnimationFrame(frame);
    const g = canvas.getContext("2d");
    let last = performance.now();
    const step = (now) => {
      const dt = Math.min((now - last) / 1000, 0.04);
      last = now;
      g.setTransform(scale, 0, 0, scale, 0, 0);
      g.clearRect(0, 0, width, height);
      bits = bits.filter((b) => (b.life -= dt) > 0 && b.y < height + 30);
      for (const b of bits) {
        b.vy += 980 * dt;
        b.x += b.vx * dt;
        b.y += b.vy * dt;
        b.spin += b.turn * dt;
        draw(g, b);
      }
      if (bits.length) frame = requestAnimationFrame(step);
      else g.clearRect(0, 0, width, height);
    };
    frame = requestAnimationFrame(step);
  }

  function draw(g, b) {
    g.save();
    g.translate(b.x, b.y);
    g.rotate(b.spin);
    g.globalAlpha = Math.min(1, b.life * 2.5);
    g.fillStyle = b.color;
    const s = b.size;
    if (b.shape === "slip") {
      g.scale(Math.cos(b.spin * 1.7), 1);
      g.fillStyle = "#fff";
      g.fillRect(-s * 0.7, -s, s * 1.4, s * 2);
      g.fillStyle = "#0b7f31";
      g.fillRect(-s * 0.45, -s * 0.6, s * 0.9, s * 0.3);
      g.fillStyle = "#c9c1a4";
      g.fillRect(-s * 0.45, 0, s * 0.9, s * 0.18);
      g.fillRect(-s * 0.45, s * 0.4, s * 0.6, s * 0.18);
    } else if (b.shape === "coin") {
      g.scale(Math.cos(b.spin * 1.4), 1);
      g.fillStyle = "#1c1a12";
      g.beginPath();
      g.arc(0, 0, s, 0, 7);
      g.fill();
      g.fillStyle = "#ffd21f";
      g.beginPath();
      g.arc(0, 0, s * 0.72, 0, 7);
      g.fill();
    } else if (b.shape === "tri") {
      g.beginPath();
      g.moveTo(0, -s);
      g.lineTo(s, s * 0.8);
      g.lineTo(-s, s * 0.8);
      g.fill();
    } else if (b.shape === "shard") {
      g.beginPath();
      g.moveTo(-s, -s * 0.3);
      g.lineTo(s * 1.2, -s * 0.6);
      g.lineTo(s * 0.2, s * 0.9);
      g.fill();
    } else {
      g.fillRect(-s * 0.5, -s * 0.25, s, s * 0.5);
    }
    g.restore();
  }

  return { wait, reset, rideTo, leave, lightWindows, tickShop, setLamp, shout, finale };
})();
