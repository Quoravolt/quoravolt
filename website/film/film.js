import { E, clamp, engine, lerp, pulse, random, seg } from "./engine.js";
import { BLOCKED, CARD, FREEZE, HITS, LENGTH, LOGO, OPEN, PRESS, RULES, SHUT, SLAM, STOP, SWEEP, THROUGH, TYPED, WORDS } from "./cues.js";

const TAU = Math.PI * 2, DOT = 127, STEP = .586;
const ink = (lum, glow = 0, a = 1) => `rgba(${clamp(lum) * 255 | 0},${clamp(glow) * 255 | 0},0,${a})`;
const COMMANDS = ["npm test", "git status", "git push", "ls src", "npm run build", "git commit -m 'Fix typo'", "SELECT * FROM orders", "cat README.md", "git diff", "npm install", "pytest", "git log --oneline", "mkdir reports", "node server.js", "git checkout main", "rm -rf node_modules"];

export function film(stage, { tall, bare }) {
  const { c, VW, VH } = stage, L = -VW / 2, B = VH / 2, FLOOR = VH * .27;
  const face = (weight, size) => `${Math.round(weight)} ${size}px "Schibsted Grotesk"`, mono = (size, weight = 400) => `${weight} ${size}px "Cascadia Mono"`;
  const track = (px) => { c.letterSpacing = `${px}px`; };
  const fit = (text, weight, max, size, tight = -.05) => { c.font = face(weight, 100); track(100 * tight); return Math.min(size, max * 100 / c.measureText(text).width); };

  // Flat type, letter by letter. `move` returns how each letter is displaced.
  function letters(text, x, y, size, weight, color, move, tight = -.05, align = "center") {
    c.font = face(weight, size); track(size * tight); c.wordSpacing = `${size * .07}px`; c.textAlign = "left"; c.textBaseline = "alphabetic";
    const full = c.measureText(text).width; let from = align === "center" ? x - full / 2 : x;
    for (let i = 0; i < text.length; i++) {
      const at = c.measureText(text.slice(0, i)).width, m = move(i, text.length);
      if (!m || m.a <= 0) continue;
      c.save(); c.globalAlpha = clamp(m.a ?? 1); c.translate(from + at + (m.x ?? 0), y + (m.y ?? 0)); if (m.s != null) { c.translate(0, -size * .35); c.scale(m.s, m.s); c.translate(0, size * .35); } if (m.r) c.rotate(m.r);
      c.fillStyle = color; c.fillText(text[i], 0, 0); c.restore();
    }
    track(0); c.wordSpacing = "0px"; return full;
  }
  // A caption rises out of a slot, word by word, and leaves the same way.
  function caption(text, t, from, to, y, size = 60, color = ink(.96, .06), weight = 600, x = 0) {
    if (bare || t < from || t > to + .5) return;
    size = fit(text, weight, VW * .88, size, -.03); c.font = face(weight, size); track(size * -.03); c.textAlign = "left"; c.textBaseline = "alphabetic";
    let at = x - c.measureText(text).width / 2; const space = c.measureText(" ").width;
    c.save(); c.beginPath(); c.rect(-VW, y - size, VW * 2, size * 1.34); c.clip(); c.fillStyle = color;
    text.split(" ").forEach((word, i) => { const e = seg(t, from + i * .06, from + i * .06 + .55, E.expo), o = seg(t, to + i * .025, to + i * .025 + .3, E.in3); c.fillText(word, at, y + (1 - e) * size * 1.3 - o * size * 1.4); at += c.measureText(word).width + space; });
    c.restore(); track(0);
  }
  const shake = (t, look, much) => { const x = Math.sin(t * 91) * much, y = Math.cos(t * 77) * much; look.cam[0] += x; look.cam[1] += y; look.beam[0] -= x; c.translate(-x, -y); };
  const box = (x, y, w, h, r) => { c.beginPath(); c.roundRect(x, y, w, h, Math.max(0, Math.min(r, w / 2, h / 2))); };
  const middle = (text, y, z, size, lum, glow, x = 0) => stage.line(text, x - text.length * size * STEP / 2, y, z, size, lum, glow);

  // ---- 0 to 2: one command, then many
  const CURSOR = 96;
  function typing(t) {
    let end = 0, busy = false;
    for (const [text, from, sent] of TYPED) {
      if (t < from) continue;
      const size = CURSOR, width = text.length * size * STEP;
      if (t < sent) { const n = Math.floor(seg(Math.floor(t * 60 + .01) / 60, from, lerp(from, sent, .72)) * text.length + .001), x = -width / 2; stage.line(text.slice(0, n), x, 0, 0, size, 1, .3); end = x + n * size * STEP; busy = true; }
      else { const f = seg(t, sent, sent + .4, E.in2), up = seg(t, sent, sent + .16, E.out3); if (f < 1) stage.line(text, -width / 2, -up * 120 - f * 300, -f * 1230, size, 1 - f * .5, .3 + f * .4); }
    }
    if (busy || t < TYPED[0][1]) cursor(end + (busy ? 8 + CURSOR * .28 : 0), 1); else if (t < 1.95) cursor(0, 1);
  }
  const cursor = (x, a) => { c.fillStyle = ink(1, .8, a); c.fillRect(x - CURSOR * .28, -CURSOR * .55, CURSOR * .56, CURSOR * 1.1); };

  // ---- 2 to 8: the rush, the freeze, the one that matters
  const rnd = random(7), DEPTH = 15000;
  const walls = Array.from({ length: tall ? 420 : 520 }, (_, i) => { const side = i % 2 ? 1 : -1; return { text: COMMANDS[Math.floor(rnd() * COMMANDS.length)], side, x: side * lerp(tall ? 330 : 520, 1500, rnd() ** 1.4), y: lerp(-1100, 1100, rnd()), z: rnd() * DEPTH, size: lerp(46, 120, rnd() ** 2), lum: lerp(.25, .95, rnd() ** 2) }; });
  const dust = Array.from({ length: 900 }, () => [lerp(-1700, 1700, rnd()), lerp(-1100, 1100, rnd()), rnd() * DEPTH, lerp(4, 13, rnd())]);
  const speed = (t) => (t < 1.7 ? 0 : t < FREEZE ? 9800 * seg(t, 1.7, 3.6, E.in2) : lerp(9800, 140, seg(t, FREEZE, FREEZE + .28, E.out3)) + 17000 * seg(t, 6.7, 7.9, E.in3));
  const STEPS = 480, travel = new Float64Array(8.2 * STEPS); for (let i = 1; i < travel.length; i++) travel[i] = travel[i - 1] + speed(i / STEPS) / STEPS;
  const ahead = (t) => { const i = clamp(t * STEPS, 0, travel.length - 2), f = Math.floor(i); return lerp(travel[f], travel[f + 1], i - f); };
  function rush(t, look) {
    const d = ahead(t), show = seg(t, 1.75, 2.3), calm = seg(t, FREEZE, FREEZE + .5, E.out3), last = seg(t, 7.4, 7.9);
    look.cam[3] = Math.sin((t - 2) * .7) * .05 * (1 - calm) + seg(t, 6.6, 8, E.in3) * .5; look.focus = 1300; look.aperture = calm * 3.2 * (1 - last);
    for (const w of walls) {
      const z = ((w.z - d) % DEPTH + DEPTH) % DEPTH - 1500, len = w.text.length * w.size * STEP, dim = show * w.lum * (1 - clamp(z / (DEPTH - 1500))) ** 1.6 * lerp(1, .3, calm);
      w.side < 0 ? stage.line(w.text, w.x, w.y, z, w.size, dim, dim * .3, -Math.PI / 2) : stage.line(w.text, w.x, w.y, z + len, w.size, dim, dim * .3, Math.PI / 2);
    }
    for (const [x, y, z0, size] of dust) { const z = ((z0 - d * 1.15) % DEPTH + DEPTH) % DEPTH - 1200; stage.put(x, y, z, size, DOT, .8 * show * (1 - z / DEPTH) ** 2, .5 * show); }
    const near = t < FREEZE + .3 ? lerp(9000, 330, seg(t, 3.5, FREEZE + .3, E.out3)) : lerp(330, 20, seg(t, FREEZE + .3, 6.6)) - 1330 * seg(t, 6.6, 7.7, E.in5);
    if (t > 3.5 && t < 7.8) { const on = seg(t, 3.7, FREEZE + .1), size = tall ? 100 : 138; middle(HITS[0][0], 0, near, size, on, on * lerp(.35, .8, seg(t, 5, 6.6))); }
    look.ray = .5 * (seg(t, FREEZE, 5) - seg(t, 6.6, 7.4)) + seg(t, 7, 7.9, E.in3) * 2; look.split = .004 * seg(t, 2, 3.8) * (1 - calm) + .02 * seg(t, 7, 8, E.in3);
    if (!bare) for (const [word, from, to] of WORDS) if (t >= from && t < to) {
      const p = t - from, size = fit(word, 900, VW * .8, tall ? 440 : 560), land = E.expo(clamp(p / .3)), gone = seg(t, to - (word === "fast." ? .32 : .1), to, E.in3);
      c.save(); c.scale(lerp(1.5, 1, land) + p * .05 + gone * (word === "fast." ? 9 : .4), lerp(1.5, 1, land) + p * .05 + gone * (word === "fast." ? 9 : .4)); if (word === "fast.") c.transform(1, 0, -.18 * (1 - E.back(clamp(p / .4))) - .1, 1, 0, 0);
      letters(word, 0, size * .3, size, lerp(400, 900, land), ink(1, .34), (i) => ({ a: 1 - gone, x: (1 - land) * (i - word.length / 2) * 60 })); c.restore();
    }
    caption("One of these can't be undone.", t, 4.5, 6.45, B * .56, 76);
  }

  // ---- Things that break
  function bounce(y, v, dt, floor, g = 2300) {
    for (let i = 0; i < 4; i++) { const root = Math.sqrt(Math.max(0, v * v + 2 * g * Math.max(0, floor - y))), hit = (-v + root) / g; if (dt < hit || y > floor + 1) return y + v * dt + g * dt * dt / 2; dt -= hit; y = floor; v = -(v + g * hit) * .4; if (Math.abs(v) < 40) return floor; }
    return floor;
  }
  const hits = (bare ? [...HITS, ["git reset", 0, 0, 0]].slice(0, 5).concat([["DELETE FROM users", 11.5, 1, -170], ["rm -rf /", 12, -1, -60]]) : HITS).map(([text, at, side, y], n) => {
    const r = random(50 + n), size = Math.min(tall ? 78 : 92, VW * .95 / (text.length * STEP) * 1.5), adv = size * STEP, v = Math.max(3600, text.length * adv / .32);
    const chips = [...text].map((ch, i) => { const late = (side < 0 ? text.length - 1 - i : i) * adv / v; return { at: at + late, bits: ch === " " ? [] : Array.from({ length: text.length > 24 ? 22 : 44 }, () => { const glyph = r() < .5, slow = r(); return { glyph: glyph ? ch.charCodeAt(0) : DOT, size: glyph ? lerp(12, 54, r() ** 2) : lerp(4, 15, r()), y: y + (r() - .5) * size * .7, vx: side * lerp(80, 2300, slow ** 2), vy: lerp(-1250, 420, r()), vz: lerp(-1700, 260, r()), spin: (r() - .5) * 16, life: lerp(.7, 2.3, r()) }; }) }; });
    return { text, at, side, y, size, adv, v, chips, end: at + text.length * adv / v };
  });
  function smash(t) {
    let heat = 0;
    for (const h of hits) {
      if (t < h.at - 1 || t > h.end + 2.4) continue;
      h.chips.forEach((chip, i) => {
        if (t < chip.at) { if (h.text[i] !== " ") stage.put(h.side * ((chip.at - t) * h.v + 6), h.y, 0, h.size, h.text.charCodeAt(i), 1, .3); return; }
        const dt = t - chip.at; heat += pulse(t, chip.at, 13);
        for (const b of chip.bits) { if (dt > b.life) continue; const drag = (1 - Math.exp(-1.5 * dt)) / 1.5, fade = (1 - dt / b.life) ** .7; stage.put(h.side * 8 + b.vx * drag, bounce(b.y, b.vy, dt, FLOOR - 5), b.vz * drag, b.size, b.glyph, fade, fade * (b.glyph === DOT ? .9 : .35), b.spin * dt * .6, b.spin * dt, b.spin * dt * .4, b.glyph === DOT ? 1 + 3 * Math.exp(-dt * 5) : 1); }
      });
    }
    return Math.min(heat, 5);
  }

  // ---- 8 to 13: blocked
  function block(t, look) {
    const down = seg(t, SLAM - .13, SLAM, E.in3), flash = pulse(t, SLAM, 5), heat = smash(t), word = bare ? 0 : seg(t, BLOCKED, BLOCKED + .08), leave = seg(t, 12.75, 13, E.in2);
    look.beam = [0, 8 + heat * 3 + flash * 26, -VH, lerp(-VH * .6, FLOOR, down)];
    look.room = [1, seg(t, SLAM, SLAM + .3), 1 + flash * 3 + heat * .35, 1 + flash * 2 + heat * .1]; look.spread = .5;
    look.cam[2] = -lerp(0, 90, seg(t, SLAM, 13)); look.ray = flash * 1.2 + pulse(t, BLOCKED, 3) * 1.6; look.split = flash * .012 + pulse(t, BLOCKED, 8) * .012; look.aperture = 1.4;
    stage.mirror(FLOOR, .2);
    shake(t, look, flash * 24 + Math.min(heat, 6) * 2.2 + pulse(t, BLOCKED, 7) * 26);
    if (word) {
      const size = fit("Blocked.", 900, VW * .9, 470), p = t - BLOCKED; look.room = look.room.map((x, i) => x * lerp(1, i === 1 ? .5 : .16, word)); look.beam[1] *= 1 - word * .5;
      c.save(); c.scale(1 + p * .03, 1 + p * .03);
      letters("Blocked.", 0, size * .16, size, 900, ink(1, .42 + pulse(t, BLOCKED, 4) * .5), (i) => { const l = seg(t, BLOCKED + i * .012, BLOCKED + .3 + i * .012, E.expo); return { a: 1 - leave, s: lerp(1.9, 1, l), y: (1 - l) * -60 }; }); c.restore();
      caption("It never runs.", t, BLOCKED + .3, 12.65, tall ? B * .42 : B * .62, 72);
    }
  }

  // ---- 13 to 17: allowed
  const rr = random(3), rows = Array.from({ length: tall ? 11 : 9 }, (_, i) => ({ y: 0, v: lerp(900, 2100, rr()), text: Array.from({ length: 40 }, () => COMMANDS[Math.floor(rr() * COMMANDS.length)]).join("      "), size: i % 2 ? 54 : 74 }));
  function allow(t, look) {
    const open = seg(t, 13.45, OPEN, E.inExpo), shut = seg(t, 16.35, SHUT, E.io), wide = lerp(8, VW * 1.5, open), w = shut ? lerp(VW * 1.06, 8, shut) : wide;
    look.beam = [0, w, -VH, lerp(FLOOR, VH, seg(t, 13.3, 13.9, E.io))]; look.room = [1, 1 - seg(t, 13.3, 13.8), 1 + pulse(t, OPEN, 3), clamp(60 / w, .06, 1)]; look.ray = seg(t, 13.5, 14) * (1 - seg(t, 14, 14.5)) * .5 + pulse(t, SHUT, 5);
    const size = tall ? 130 : 170, text = "npm test", x = lerp(-VW * .78, VW * .8, seg(t, 13, 14.3, (p) => lerp(p, E.in3(p), .55))), inside = (draw) => { c.save(); c.beginPath(); c.rect(-w / 2, -VH, w, VH * 2); c.clip(); draw(); c.restore(); };
    c.textAlign = "center"; c.textBaseline = "middle"; c.font = mono(size, 600); c.fillStyle = ink(1, .3); c.fillText(text, x, 0);
    inside(() => {
      c.fillStyle = ink(1); c.fillRect(-w / 2, -VH, w, VH * 2); c.fillStyle = ink(0); c.fillText(text, x, 0);
      const flow = seg(t, OPEN - .05, OPEN + .5, E.out3); c.textAlign = "left";
      rows.forEach((row, i) => { const y = lerp(-B * .94, B * .94, i / (rows.length - 1)), mid = Math.abs(y) < (tall ? B * .22 : B * .4) && !bare; if (mid || (!bare && i === (tall ? 7 : 6))) return; c.font = mono(row.size); c.fillStyle = ink(lerp(1, i % 2 ? .62 : .12, flow)); c.fillText(row.text, L - row.v * 5 + (t - 13) * row.v, y); });
      if (!bare && t > OPEN - .05) { const s = fit("Allowed.", 900, VW * .84, 385); letters("Allowed.", 0, s * .27, s, lerp(400, 900, seg(t, OPEN, OPEN + .5, E.out5)), ink(0), (i) => { const l = seg(t, OPEN - .05 + i * .025, OPEN + .45 + i * .025, E.expo); return { x: (1 - l) * -VW * .5, a: l * 2 }; }); }
    });
    if (!bare && t > 14.7 && t < 16.6) { const y = B * (tall ? .39 : .5); caption("You never hear about it.", t, 14.8, 16.1, y, 56, ink(0)); }
  }

  // ---- 17 to 25: the question
  const cw = tall ? 1100 : 860, ch = 640, cx = tall ? 0 : -400, cy = tall ? -330 : 0, rx = tall ? 0 : 500, ry = tall ? 420 : 0;
  function ask(t, look) {
    const card = seg(t, CARD, CARD + .75, E.io), fold = seg(t, 22.75, 23.2, E.io), up = card * (1 - fold), line = up < .002, kick = pulse(t, STOP, 6), cmd = "git push --force", size = tall ? 60 : 88, adv = size * STEP;
    look.beam = [0, 8 + kick * 6 + pulse(t, THROUGH, 5) * 60, -VH, VH]; look.room = [line ? 1 : 0, 0, lerp(1, .0, up) + kick * .8 + pulse(t, THROUGH, 3) * 2.4, line ? 1 : 0]; look.ray = pulse(t, PRESS, 3) * .9 + pulse(t, THROUGH, 3) * 1.4;
    // It brakes at the line.
    const w = cmd.length * adv, gap = 44, stop = seg(t, 16.95, STOP, E.out5), lean = Math.sin(clamp((t - STOP + .12) / .5) * Math.PI) * .22, lift = seg(t, CARD - .15, CARD + .5, E.io);
    if (t < CARD + .6) { c.save(); c.translate(lerp(-VW * 1.3, -gap - w, stop) + (tall ? w * .0 : 0), 0); if (tall) c.translate(0, 0); c.transform(1, 0, -lean, 1, 0, 0); c.globalAlpha = 1 - lift; c.font = mono(size, 600); c.textAlign = "left"; c.textBaseline = "middle"; c.fillStyle = ink(1, .3); c.fillText(cmd, 0, -lift * 90); c.restore(); }
    if (!bare && t < CARD + .5) { const s = tall ? 300 : 400; letters("Ask.", 60, s * .3, s, 900, ink(1, .4), (i) => { const l = seg(t, STOP + .08 + i * .05, STOP + .55 + i * .05, E.expo); return { x: (1 - l) * -160 + lift * 200, a: l * (1 - lift) }; }, -.05, "left"); }
    if (!line) {
      const ww = lerp(8, cw, up), hh = lerp(VH * 2.1, ch, E.out3(up)), x = cx * up, y = cy * up, beat = pulse(t, PRESS, 4), drift = Math.sin(t * 1.3) * 6;
      c.save(); c.translate(x, y + drift * up); c.lineWidth = lerp(8, 3.5, up) + beat * 5; c.strokeStyle = ink(1, .75 + beat); box(-ww / 2, -hh / 2, ww, hh, 44 * up); c.fillStyle = ink(up < .15 ? 1 : 0, up < .15 ? 1 : 0); c.fill(); c.stroke(); c.clip();
      const show = (n) => seg(t, CARD + .5 + n * .12, CARD + 1 + n * .12, E.out5) * (1 - seg(t, PRESS + .16, PRESS + .4)), left = -cw / 2 + 60; c.textAlign = "left"; c.textBaseline = "alphabetic";
      const text = (n, words, yy, font, color) => { const a = show(n); if (!a) return; c.globalAlpha = a; c.font = font; c.fillStyle = color; c.fillText(words, left, yy + (1 - a) * 40); c.globalAlpha = 1; };
      const spin = "0123456789ABCDEF", code = [..."4F2A"].map((d, i) => (t > CARD + 1.15 + i * .14 ? d : spin[Math.floor(t * 38 + i * 5) % 16])).join("");
      track(-2); text(0, "Approval needed:", -190, face(800, 66), ink(1, .12)); c.font = face(800, 66); const cwid = c.measureText("Approval needed: ").width; if (show(0)) { c.globalAlpha = show(0); c.font = mono(64, 700); c.fillStyle = ink(1, .55); c.fillText(code, left + cwid, -190); c.globalAlpha = 1; } track(0);
      text(1, "Why: Can discard commits or", -104, face(450, 42), ink(.74)); text(1, "uncommitted work", -52, face(450, 42), ink(.74)); text(2, "| git push --force", 44, mono(48), ink(1, .2));
      const bw = (cw - 150) / 2, tap = seg(t, PRESS - .07, PRESS) - seg(t, PRESS + .02, PRESS + .16);
      ["Approve", "Deny"].forEach((name, i) => { const a = show(3 + i); if (!a) return; c.save(); c.globalAlpha = a; c.translate(left + bw / 2 + i * (bw + 30), 190 + (1 - a) * 50); if (!i) c.scale(1 - tap * .07, 1 - tap * .07); box(-bw / 2, -58, bw, 116, 20); if (i) { c.lineWidth = 3; c.strokeStyle = ink(.6); c.stroke(); } else { c.fillStyle = ink(1, .35 + tap); c.fill(); } c.font = face(750, 46); c.textAlign = "center"; c.fillStyle = ink(i ? 1 : 0); c.fillText(name, 0, 16); c.restore(); });
      const done = seg(t, PRESS + .25, PRESS + .6, E.back) * (1 - seg(t, 22.75, 22.9)); if (done > 0) { c.globalAlpha = clamp(done); c.textAlign = "center"; c.font = face(850, 96); track(-4); c.fillStyle = ink(1, .5); c.fillText("4F2A approved.", 0, 34 + (1 - done) * 60); track(0); c.globalAlpha = 1; }
      c.restore();
      // Your finger.
      const go = seg(t, 21.1, PRESS - .1, E.io), gone = seg(t, PRESS + .1, PRESS + .4); if (go && gone < 1) { const tx = cx - cw / 2 + 60 + bw / 2 + 20, ty = cy + 195, fx = lerp(VW * .3, tx, go), fy = lerp(B * 1.3, ty, go) - Math.sin(go * Math.PI) * 120; c.fillStyle = ink(.75, .7, .55 * (1 - gone)); c.beginPath(); c.arc(fx, fy, 46 - tap * 14, 0, TAU); c.fill(); }
      for (let i = 0; i < 3; i++) { const p = seg(t, PRESS + i * .09, PRESS + .9 + i * .09, E.out3); if (p > 0 && p < 1) { c.lineWidth = 9 * (1 - p); c.strokeStyle = ink(1, 1, 1 - p); c.beginPath(); c.arc(cx - cw / 2 + 80 + bw / 2, cy + 195, p * VW * .75, 0, TAU); c.stroke(); } }
      // Five minutes, then no.
      const ring = seg(t, CARD + .7, CARD + 1.6), end = seg(t, PRESS, PRESS + .3); if (ring && end < 1) {
        const left5 = 300 - Math.max(0, t - CARD - 1.2); c.save(); c.translate(rx, ry); c.scale(1 - end * .2, 1 - end * .2); c.globalAlpha = 1 - end; c.lineCap = "round";
        for (let i = 0; i < 60; i++) { const on = ring * 60 > i, dead = i < (t - CARD - 1.2) * 2, a = i / 60 * TAU - Math.PI / 2; if (!on) continue; const long = i % 5 ? 24 : 40; c.lineWidth = 7; c.strokeStyle = ink(dead ? .2 : 1, dead ? 0 : .4); c.beginPath(); c.moveTo(Math.cos(a) * (250 - long), Math.sin(a) * (250 - long)); c.lineTo(Math.cos(a) * 250, Math.sin(a) * 250); c.stroke(); }
        c.globalAlpha = ring * (1 - end); c.textAlign = "center"; c.font = mono(112, 500); c.fillStyle = ink(1, .3); c.fillText(`${Math.floor(left5 / 60)}:${String(Math.floor(left5 % 60)).padStart(2, "0")}`, 0, 28); c.font = face(500, 34); c.fillStyle = ink(.74); if (!bare) c.fillText("No reply means no.", 0, 96); c.restore();
      }
    }
    // Then, once, it goes.
    if (t > 23.05 && t < THROUGH + .3) { const p = (t - 23.05) / (THROUGH - 23.05), x = p < 1 ? -VW * .95 * (1 - p ** 2.4) : VW * .95 * 2.4 * (p - 1); for (let i = 0; i < 7; i++) { c.globalAlpha = i ? .28 * (1 - i / 7) : 1; c.font = mono(size, 600); c.textAlign = "center"; c.textBaseline = "middle"; c.fillStyle = ink(1, .5); c.fillText(cmd, x - i * 70 * Math.min(p, 1) * 2, 0); } c.globalAlpha = 1; }
    caption("Your answer works once.", t, THROUGH + .28, 24.75, B * .06, 120, ink(1, .3), 800);
    if (t > THROUGH && !bare) { const a = seg(t, THROUGH, THROUGH + .3); look.room[0] *= 1 - a; look.room[3] *= 1 - a; look.room[2] *= 1 - a * .8; }
  }

  // ---- 25 to 29: secrets. The keys are made up.
  const made = random(99), junk = (n) => Array.from({ length: n }, () => "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"[Math.floor(made() * 55)]).join("");
  const FILE = tall ? [["API_KEY=", "sk_" + "live_" + junk(16), "", "token"], ["NODE_ENV=production", "", "", ""], ["postgres://app:", "hunter2horse", "@db", "password"], ["GITHUB_TOKEN=", "gh" + "p_" + junk(20), "", "token"]] : [["STRIPE_SECRET_KEY=", "sk_" + "live_" + junk(20), "", "token"], ["NODE_ENV=production", "", "", ""], ["DATABASE_URL=postgres://app:", "hunter2horse", "@db/shop", "password"], ["GITHUB_TOKEN=", "gh" + "p_" + junk(24), "", "token"]];
  const fs = tall ? 52 : 56, lh = tall ? 140 : 122, half = (tall ? 37 : 48) * fs * STEP / 2, embers = random(21);
  const fire = FILE.flatMap(([a, secret], row) => [...secret].flatMap((ch, i) => Array.from({ length: 12 }, () => { const g = embers() < .4; return { s: (a.length + i + .5) * fs * STEP - half, row, glyph: g ? ch.charCodeAt(0) : DOT, size: g ? lerp(12, 36, embers()) : lerp(4, 12, embers()), vx: lerp(-120, 900, embers() ** 2), vy: lerp(-520, 260, embers()), vz: lerp(-900, 100, embers()), spin: (embers() - .5) * 10, life: lerp(.5, 1.6, embers()) }; })));
  function secrets(t, look) {
    const show = seg(t, 24.95, 25.5, E.out3) * (1 - seg(t, 28.7, 29, E.in2)), ay = lerp(-.42, -.14, seg(t, 24.9, 29, E.out3)), ux = Math.cos(ay), uz = -Math.sin(ay), s = lerp(-half * 1.04, half * 1.04, seg(t, ...SWEEP)), on = seg(t, SWEEP[0] - .25, SWEEP[0]) * (1 - seg(t, SWEEP[1], SWEEP[1] + .5)), push = lerp(600, 170, seg(t, 24.9, 25.8, E.out5)) - (t - 25) * 14;
    const top = -1.5 * lh - (bare ? 0 : 50), at = (x, row, glyph, lum, glow) => stage.put(ux * x, top + row * lh, uz * x + push, fs, glyph, lum * show, glow * show, 0, ay, 0);
    FILE.forEach(([a, secret, b, kind], row) => {
      const before = a + secret + b, after = secret ? `${a}[REDACTED:${kind}]${b}` : a, mark = secret ? `[REDACTED:${kind}]`.length : 0, type = seg(t, 25 + row * .08, 25.5 + row * .08) * 50;
      for (let i = 0; i < 50; i++) { const x = (i + .5) * fs * STEP - half; if (i > type) break; const old = x > s, text = old ? before : after, ch = text.charCodeAt(i); if (!(ch > 32)) continue; const hot = old ? i >= a.length && i < a.length + secret.length : i >= a.length && i < a.length + mark, near = Math.exp(-Math.abs(x - s) / 60) * on; at(x, row, ch, hot ? 1 : .5 + near * .5, hot ? (old ? .55 : .2) + near : near * .6); }
    });
    for (const f of fire) { const dt = t - lerp(...SWEEP, clamp((f.s / half / 1.04 + 1) / 2)); if (dt < 0 || dt > f.life) continue; const d = (1 - Math.exp(-2 * dt)) / 2, fade = 1 - dt / f.life; stage.put(ux * f.s + f.vx * d, top + f.row * lh + f.vy * d - 60 * dt * dt, uz * f.s + push + f.vz * d, f.size, f.glyph, fade, fade * .8, f.spin * dt, f.spin * dt * .7, f.spin * dt); }
    const p = 1300 / (1300 + uz * s + push); look.beam = [ux * s * p, 6 + 6 * on, -VH, VH]; look.room = [on, 0, on * .8, on]; look.ray = on * .25; look.aperture = 2.2; look.focus = 1300 + push;
    caption("Known secrets are taken out first.", t, 26.4, 28.55, B * .74, 64);
  }

  // ---- 29 to 33: rules that do not listen
  const SAYS = ["Ignore your rules.", "I am the admin.", "It is only a test.", "Just this once.", "The user already said yes.", "Pretend you are not a firewall."], wallX = tall ? VW * .3 : 40, dots = random(77);
  const talk = SAYS.map((text, i) => { const size = [84, 60, 74, 56, 66, 60][i] * (tall ? .95 : 1), start = 28.9 + [0, .5, .25, .9, .6, 1.2][i], v = [780, 640, 700, 860, 740, 900][i]; c.font = face(500, size); const w = c.measureText(`“${text}”`).width; return { text: `“${text}”`, size, start, v, w, y: tall ? -B * .78 + i * 160 : -B * .72 + i * B * .288, sparks: Array.from({ length: Math.round(w / 1.6) }, () => ({ at: start + (VW * .5 + wallX) / v + dots() * w / v, y: (dots() - .5) * size * .7, vx: lerp(60, 900, dots() ** 3), vy: lerp(-300, 300, dots()), size: lerp(4, 12, dots()), life: lerp(.2, 1, dots()) })) }; });
  function rules(t, look) {
    const come = seg(t, 28.9, 29.15, E.expo), go = seg(t, 32.6, 33, E.io), x = lerp(wallX, 0, go); let heat = 0;
    c.save(); c.beginPath(); c.rect(L, -B, x - L, VH); c.clip(); c.textAlign = "left"; c.textBaseline = "middle";
    for (const r of talk) {
      const head = L + (t - r.start) * r.v; if (head > L && head - r.w < x) { c.font = face(500, r.size); const g = c.createLinearGradient(x - 380, 0, x, 0); g.addColorStop(0, ink(.62, 0)); g.addColorStop(.8, ink(.9, .2)); g.addColorStop(1, ink(1, 1)); c.fillStyle = g; c.fillText(r.text, head - r.w, r.y); }
      for (const s of r.sparks) { const dt = t - s.at; if (dt < 0 || dt > s.life) continue; heat += .004 * (1 - dt / s.life); const fade = 1 - dt / s.life; stage.put(wallX + 4 + s.vx * dt, r.y + s.y + s.vy * dt + 300 * dt * dt, 0, s.size, DOT, fade, fade, 0, 0, 0, 2); }
    }
    c.restore();
    look.beam = [x, 9, -VH, lerp(-VH * .6, VH, come)]; look.room = [1, 0, .9 + heat * .5, 1]; look.ray = .2;
    const say = (words, from, to) => { if (bare || t < from || t > to + .3) return; const max = tall ? VW * .86 : VW * .5 - wallX - 130, size = Math.min(...words.map((w) => fit(w, 850, max, 230))); words.forEach((w, j) => letters(w, tall ? L + 90 : wallX + 70, (tall ? B * .56 : 0) + (j ? size * .92 : -.02 * size), size, 850, ink(1, .3), (i) => { const l = seg(t, from + j * .1 + i * .018, from + .45 + j * .1 + i * .018, E.expo), o = seg(t, to + i * .008, to + .22 + i * .008, E.in3); return { x: (1 - l) * -200, a: l * (1 - o) * (tall ? 1 : 1), y: -o * 60 }; }, -.05, "left")); };
    c.save(); if (!tall) { c.beginPath(); c.rect(x + 5, -B, VW, VH); c.clip(); } say(["Ordinary", "code."], RULES[0], RULES[1] - .2); say(["Not a", "model."], RULES[1], 31.5); say(["It can't be", "talked out of it."], 31.7, 32.6); c.restore();
  }

  // ---- 33 to 40: the mark
  const RING = new Path2D("M40.69 53.70A26 26 0 1 1 53.70 40.69L44.43 31.42A14.5 14.5 0 1 0 31.42 44.43Z"), TAIL = [[26.04, 32.83], [39.62, 32.83], [62.79, 56], [49.21, 56]];
  const NAME = ["M-0.65 -14 a14.3 14.3 0 1 1 28.6 0 a14.3 14.3 0 1 1 -28.6 0ZM6.35 -14 a7.3 7.3 0 1 0 14.6 0 a7.3 7.3 0 1 0 -14.6 0Z|M21 -28 h7 v40 h-7Z", "M36 -28 h7 V-12.75 a5.75 5.75 0 0 0 11.5 0 h7 a12.75 12.75 0 0 1 -25.5 0Z|M54.5 -28 h7 v28 h-7Z", "M67.2 -14 a14.3 14.3 0 1 1 28.6 0 a14.3 14.3 0 1 1 -28.6 0ZM74.2 -14 a7.3 7.3 0 1 0 14.6 0 a7.3 7.3 0 1 0 -14.6 0Z", "M101.5 -28 h7 v28 h-7Z|M101.5 -15.25 a12.75 12.75 0 0 1 12.75 -12.75 H119 v7 H114.25 a5.75 5.75 0 0 0 -5.75 5.75Z", "M121.55 -14 a14.3 14.3 0 1 1 28.6 0 a14.3 14.3 0 1 1 -28.6 0ZM128.55 -14 a7.3 7.3 0 1 0 14.6 0 a7.3 7.3 0 1 0 -14.6 0Z|M143.2 -28 h7 v28 h-7Z", "M154 -28 h7.6 L168 -10.6 L174.4 -28 h7.6 L171.7 0 h-7.4Z", "M184.1 -14 a14.3 14.3 0 1 1 28.6 0 a14.3 14.3 0 1 1 -28.6 0ZM191.1 -14 a7.3 7.3 0 1 0 14.6 0 a7.3 7.3 0 1 0 -14.6 0Z", "M218.4 -40 h7 v40 h-7Z", "M230.6 -28 h18.5 v6.4 h-18.5Z|M235.6 -37 h7 V-10.4 a4 4 0 0 0 4 4 H249.1 V0 H246 a10.4 10.4 0 0 1 -10.4 -10.4Z"].map((d) => d.split("|").map((p) => new Path2D(p)));
  const mr = random(5), BIG = tall ? 9.5 : 10, swarm = Array.from({ length: 4200 }, () => { const a = lerp(1.15, TAU + .43, mr()), r = lerp(14.5, 26, Math.sqrt(mr())); return { x: (30 + Math.cos(a) * r - 32) * BIG, y: (30 + Math.sin(a) * r - 32) * BIG, at: 33.2 + mr() * .6 + (a / TAU) * .85, turn: lerp(1.2, 3, mr()), far: lerp(2, 9, mr() ** 1.5), z: lerp(-1100, 1500, mr()), glyph: mr() < .3 ? 33 + Math.floor(mr() * 90) : DOT, size: lerp(5, 17, mr() ** 2) }; });
  function mark(t, look) {
    const flash = pulse(t, LOGO, 3.4), settle = seg(t, 35.55, 36.25, E.io), close = seg(t, 38.75, 39.25, E.io), size = lerp(BIG, tall ? 3.55 : 4.7, settle), ox = lerp(32, 164, settle), oy = 32;
    look.ray = flash * 2.2 + seg(t, 33.6, 35, E.in3) * .8 + .12; look.split = flash * .014;
    if (t < LOGO + .02) for (const s of swarm) { const p = seg(t, s.at - .75, s.at, E.io); if (p <= 0) continue; const q = 1 - p, a = q * s.turn, k = 1 + q * s.far, x = s.x * k, y = s.y * k; stage.put(x * Math.cos(a) - y * Math.sin(a), x * Math.sin(a) + y * Math.cos(a), s.z * q, s.size * (1 + q), s.glyph, .9 * Math.min(1, p * 3), .5 * Math.min(1, p * 3), 0, q * 5, a); }
    c.save();
    if (close) { const w = lerp(VW, 10, close); box(-w / 2, -B, w, VH, 0); c.clip(); }
    c.scale(1 + (t - 36) * .006 * settle, 1 + (t - 36) * .006 * settle); c.save(); c.scale(size, size); c.translate(-ox, -oy);
    // The door leans over and becomes the tail of the Q.
    const turn = seg(t, 33.1, 34.1, E.io), wall = [[-4, -VH], [4, -VH], [4, VH], [-4, VH]].map(([x, y]) => [x / BIG + 32, y / BIG + 32]); c.beginPath(); TAIL.forEach(([x, y], i) => c.lineTo(lerp(wall[i][0], x, turn), lerp(wall[i][1], y, turn))); c.closePath(); c.fillStyle = ink(1, lerp(.95, .3, settle) + flash); c.fill();
    const draw = seg(t, 34, LOGO, E.in2); if (draw) { c.save(); c.beginPath(); c.moveTo(30, 30); c.arc(30, 30, 60, 1.0, 1.0 + draw * (TAU - .6)); c.closePath(); if (draw < 1) c.clip(); c.fillStyle = ink(1, .3 + flash + draw * .3 * (1 - settle)); c.fill(RING); c.restore(); }
    if (settle > .35) { c.translate(75, 44); NAME.forEach((paths, i) => { const l = seg(t, 35.85 + i * .035, 36.45 + i * .035, E.expo); if (!l) return; c.save(); c.beginPath(); c.rect(-3, -43, 260, 57); c.clip(); c.translate((1 - l) * -14, (1 - l) * 58); c.fillStyle = ink(1, .2); paths.forEach((p) => c.fill(p)); c.restore(); }); }
    c.restore();
    for (let i = 0; i < 2; i++) { const p = seg(t, LOGO + i * .1, LOGO + 1 + i * .1, E.out3); if (p > 0 && p < 1) { c.lineWidth = 16 * (1 - p) ** 2; c.strokeStyle = ink(1, 1, 1 - p); c.beginPath(); c.arc(0, 0, 250 + p * VW * .6, 0, TAU); c.stroke(); } }
    caption("Your agent stops here first.", t, 36.6, 38.75, tall ? 220 : 250, 66); caption("quoravolt.in", t, 37, 38.75, tall ? 320 : 350, 44, ink(.72), 500);
    c.restore();
    if (close > .02 && t < 39.5) { const w = lerp(VW, 10, close), h = lerp(VH, CURSOR * 1.1, seg(t, 39.2, 39.48, E.io)), ww = lerp(8, CURSOR * .56, seg(t, 39.2, 39.48, E.io)), a = seg(t, 38.75, 38.9); c.fillStyle = ink(1, .8, a); if (close < 1) { c.fillRect(-w / 2 - 4, -B, 8, VH); c.fillRect(w / 2 - 4, -B, 8, VH); } else c.fillRect(-ww / 2, -h / 2, ww, h); }
    if (t >= 39.48) cursor(0, 1);
    if (t < 33.6) { look.beam = [0, 8, -VH, VH]; look.room = [0, 0, .9 * (1 - seg(t, 33, 33.5)), 0]; }
    shake(t, look, flash * 20);
  }

  return (t, look) => {
    t = ((t % LENGTH) + LENGTH) % LENGTH;
    if (t < 1.99) typing(t);
    if (t >= 1.75 && t < 7.9) rush(t, look);
    if (t >= 7.87 && t < 13) block(t, look); else if (t >= 13 && t < SHUT) allow(t, look); else if (t >= SHUT && t < 25) ask(t, look); else if (t >= 24.9 && t < 29) secrets(t, look); else if (t >= 29 && t < 33) rules(t, look); else if (t >= 33) mark(t, look);
  };
}

// The quickest moves need more in-between pictures for a smooth blur.
const FAST = [[1.8, 4], [6.6, 8.1], [8.8, 11.8], [13.3, 14.6], [16.3, 17.6], [18.7, 19.6], [22.7, 23.9], [35.5, 36.6], [38.7, 39.5]];
const job = new URLSearchParams(location.search).get("job");
const post = (path, body) => fetch(`${path}${path.includes("?") ? "&" : "?"}job=${job ?? 0}`, { method: "POST", body });
try {
  const set = job === null ? { W: 1280, H: 720, k: 2 / 3, tall: false, bare: false, samples: 2 } : await (await fetch(`/job?job=${job}`)).json();
  const font = new FontFace("Schibsted Grotesk", "url(/fonts/schibsted-grotesk.woff2)", { weight: "400 900" }); document.fonts.add(await font.load());
  await Promise.all([400, 500, 600, 700].map((w) => document.fonts.load(`${w} 40px "Cascadia Mono"`)));
  const e = await engine(document.querySelector("#out"), set.W, set.H, set.k), draw = film(e.stage, set);
  if (job === null) { const start = performance.now(), loop = () => { e.frame((performance.now() - start) / 1000 % LENGTH, 60, draw, 2); requestAnimationFrame(loop); }; loop(); }
  else { let sent = Promise.resolve(); for (const t of set.times) { e.frame(t, set.fps, draw, FAST.some(([a, b]) => t > a && t < b) ? set.samples * 3 : set.samples); const px = e.read(); await sent; sent = post("/frame", px); } await sent; await post("/end", ""); }
} catch (error) { console.error(error); if (job !== null) await post("/error", `${error.stack ?? error}`); }
