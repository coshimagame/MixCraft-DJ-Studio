"use strict";
const $ = (id) => document.getElementById(id),
  msg = (s) => ($("message").textContent = s),
  clock = (s) =>
    [Math.floor(s / 60), Math.floor(s % 60)]
      .map((x) => String(x).padStart(2, "0"))
      .join(":");
let tracks = [],
  sel = 0,
  tempo = 122,
  lock = true,
  set = [],
  total = 0,
  head = 0,
  zoom = false,
  historyStack = [],
  serial = 0,
  xml = new Map();
const pair = () => Math.max(1, sel),
  current = () => tracks[sel],
  fields = ["bpm", "cue", "bars", "gain", "swap"];
function demo(i) {
  const audio = synth(i, 16);
  return {
    id: ++serial,
    demo: i,
    title: ["Low Tide", "Glass Garden", "Northbound"][i],
    duration: Math.ceil(256 * (60 / 122) * SR) / SR,
    peaks: peaksOf(audio[0]),
    bpm: 122,
    key: "Am",
    cue: 0,
    bars: 64,
    gain: 0,
    fade: 32,
    swap: 50,
  };
}
function reset() {
  tracks = [0, 1, 2].map(demo);
  sel = 1;
  tempo = 122;
  lock = true;
  head = 0;
  zoom = false;
  update("デモ 3 曲　・　波形で移動、縦線をドラッグして低音を交代");
}
function remember() {
  pause();
  historyStack.push({
    tracks: tracks.map((t) => ({ ...t })),
    sel,
    tempo,
    lock,
    head,
  });
  if (historyStack.length > 16) historyStack.shift();
}
$("undo").onclick = () => {
  if (!historyStack.length) return;
  pause();
  ({ tracks, sel, tempo, lock, head } = historyStack.pop());
  update("取り消しました");
};
function maxBars(t) {
  return Math.floor((t.duration - t.cue) / bar(t.bpm) + 1e-6);
}
function edit(fn, info) {
  remember();
  fn();
  sel = clamp(sel, 0, Math.max(0, tracks.length - 1));
  update(info);
}
function update(info) {
  set = layout(tracks, tempo);
  total = set.at(-1)?.until || 0;
  head = clamp(head, 0, total);
  $("tempo").value = tempo;
  $("lock").checked = lock;
  $("length").textContent = "/ " + clock(total / SR);
  $("count").textContent = String(set.length).padStart(2, "0") + " TRACKS";
  $("summary").textContent = (set.at(-1)?.end || 0) + " BARS";
  for (let k of ["play", "stop", "save", "export", "clear", "remove"])
    $(k).disabled = !total;
  for (let k of ["preview", "zoom", "swap"]) $(k).disabled = set.length < 2;
  $("undo").disabled = !historyStack.length;
  $("up").disabled = !sel;
  $("down").disabled = sel >= set.length - 1;
  if (set.length < 2) zoom = false;
  $("zoom").classList.toggle("on", zoom);
  $("whole").classList.toggle("on", !zoom);
  const t = current(),
    p = set[pair()];
  $("clip").textContent = t
    ? "#" + String(sel + 1).padStart(2, "0") + "　DECK " + set[sel].deck
    : "—";
  for (let k of fields) {
    $(k).value = (k === "swap" ? p : t)?.[k] ?? "";
    $(k).disabled = k === "swap" ? !p : !t;
  }
  $("swaptxt").textContent = p ? p.swap + "%" : "—";
  $("pair").textContent = p
    ? "曲 " + pair() + " → " + (pair() + 1) + "　重なり"
    : "2曲でつなぎを編集";
  $("actual").textContent = p ? "実際 " + p.in + " 小節" : "";
  $("options").replaceChildren();
  for (let n of [8, 16, 32, 64]) {
    const b = document.createElement("button");
    b.textContent = n;
    b.classList.toggle("active", p?.fade === n);
    b.disabled = !p;
    b.onclick = () =>
      edit(() => (tracks[pair()].fade = n), "重なりを " + n + " 小節に設定");
    $("options").append(b);
  }
  $("tracks").replaceChildren();
  for (const [i, tr] of set.entries()) {
    const row = document.createElement("button");
    row.className = "row" + (i === sel ? " selected" : "");
    row.title = tr.title;
    for (const text of [
      String(i + 1).padStart(2, "0"),
      tr.title,
      null,
      tr.bpm,
      tr.key,
      clock(tr.duration),
    ]) {
      const el = document.createElement(text == null ? "canvas" : "span");
      if (text == null) {
        el.className = "mini";
        el.width = 420;
        el.height = 66;
        mini(el, tr.peaks, i === sel);
      } else el.textContent = text;
      row.append(el);
    }
    row.onclick = () => {
      sel = i;
      update();
      $("tracks").children[i].scrollIntoView({ block: "nearest" });
    };
    row.ondblclick = () => seek(tr.at);
    $("tracks").append(row);
  }
  if (!total) msg("音源をここにドロップ、または「曲を追加」");
  else if (info) msg(info);
  else
    msg(
      t.title +
        "　・　" +
        (t.demo != null
          ? "デモ"
          : t.file
            ? "音源リンク済み"
            : "音源を再選択してください"),
    );
  if (p && p.fade !== p.in)
    msg(
      $("message").textContent + "　曲の長さに合わせ " + p.in + " 小節に短縮",
    );
  draw();
}
for (let k of fields) {
  $(k).oninput = () => {
    if (k === "swap") $("swaptxt").textContent = $("swap").value + "%";
  };
  $(k).onchange = () => {
    let v = $(k).valueAsNumber;
    if (!Number.isFinite(v)) return update();
    const t = { ...(k === "swap" ? tracks[pair()] : current()) };
    if (k === "bpm") v = clamp(v, 40, 250);
    if (k === "cue") v = clamp(v, 0, Math.max(0, t.duration - bar(t.bpm)));
    if (k === "gain") v = clamp(v, -24, 6);
    const full = t.bars === maxBars(t);
    t[k] = v;
    let cap = maxBars(t);
    if (cap < 1) return update("1小節以上の長さが必要です");
    t.bars = full && k !== "bars" ? cap : clamp(Math.round(t.bars), 1, cap);
    edit(() => (tracks[k === "swap" ? pair() : sel] = t));
  };
}
$("tempo").onchange = () =>
  edit(() => (tempo = clamp(+$("tempo").value || tempo, 70, 180)));
$("lock").onchange = () =>
  edit(
    () => (lock = $("lock").checked),
    $("lock").checked ? "音程保持 ON" : "音程保持 OFF　速度と音程が連動します",
  );
for (let [k, d] of [
  ["up", -1],
  ["down", 1],
])
  $(k).onclick = () => {
    edit(() => {
      tracks.splice(sel + d, 0, ...tracks.splice(sel, 1));
      sel += d;
    });
    $("tracks").children[sel].scrollIntoView({ block: "nearest" });
  };
$("remove").onclick = () => edit(() => tracks.splice(sel, 1));
$("clear").onclick = () =>
  edit(() => {
    tracks = [];
    head = 0;
  });
$("demo").onclick = () => {
  remember();
  reset();
};
$("whole").onclick = () => {
  zoom = false;
  update();
};
$("zoom").onclick = () => {
  zoom = true;
  update();
};
function mini(canvas, a, selected) {
  let c = canvas.getContext("2d");
  c.fillStyle = selected ? "#26352a" : "#a7b5ac";
  for (let i = 0; i < 420; i++) {
    let h = peak(a, i / 420, (i + 1) / 420) * 31;
    c.fillRect(i, 33 - h, 1, 2 * h);
  }
}
function peak(a, from, to) {
  let v = 0.03;
  for (
    let j = Math.floor(from * a.length);
    j < Math.min(a.length, Math.ceil(to * a.length));
    j++
  )
    v = Math.max(v, a[j] || 0);
  return Math.min(1, Math.sqrt(v));
}
function view() {
  let p = set[pair()];
  return zoom && p
    ? [Math.max(0, p.start - 2), Math.min(set.at(-1).end, p.start + p.in + 2)]
    : [0, set.at(-1)?.end || 32];
}
function draw() {
  let canvas = $("wave"),
    D = window.devicePixelRatio || 1,
    w = canvas.clientWidth,
    h = canvas.clientHeight;
  if (!w) return;
  if (
    canvas.width !== Math.round(w * D) ||
    canvas.height !== Math.round(h * D)
  ) {
    canvas.width = Math.round(w * D);
    canvas.height = Math.round(h * D);
  }
  let c = canvas.getContext("2d");
  c.setTransform(D, 0, 0, D, 0, 0);
  c.clearRect(0, 0, w, h);
  const [a, b] = view(),
    dx = (w - 50) / (b - a),
    X = (u) => 40 + (u - a) * dx,
    H = (h - 30) / 2;
  c.fillStyle = "#263929";
  c.font = "12px Dot, monospace";
  let step = 1;
  while (step * dx < 42) step *= 2;
  for (let i = Math.ceil(a / step) * step; i < b; i += step) {
    let x = X(i);
    c.fillStyle = "#344535";
    c.fillText(i + 1, x + 2, 17);
    c.fillStyle = "#283e2829";
    c.fillRect(x, 23, 1, h - 24);
  }
  c.fillStyle = "#243725";
  c.font = "19px Dot, monospace";
  c.fillText("A", 12, H * 0.5 + 33);
  c.fillText("B", 12, H * 1.5 + 33);
  c.fillStyle = "#23342240";
  c.fillRect(0, H + 26, w, 1);
  for (let [i, t] of set.entries()) {
    if (t.start >= b || t.end <= a) continue;
    let x = X(t.start),
      right = X(t.end),
      y = 29 + (i % 2) * H,
      W = right - x,
      mid = y + H * 0.57;
    c.save();
    c.beginPath();
    c.rect(
      Math.max(40, x),
      y,
      Math.min(w - 10, right) - Math.max(40, x),
      H - 7,
    );
    c.clip();
    c.fillStyle = i === sel ? "#d8eab587" : "#60816c40";
    c.fillRect(x, y, W, H - 7);
    c.strokeStyle = "#314736";
    c.lineWidth = i === sel ? 2 : 1;
    c.strokeRect(x + 1, y + 1, W - 2, H - 9);
    c.fillStyle = "#273b2e";
    c.font = "13px Dot, monospace";
    c.fillText(
      String(i + 1).padStart(2, "0") + "  " + t.title,
      Math.max(x, 40) + 6,
      y + 16,
    );
    for (let xx = Math.max(40, x); xx < Math.min(right, w); xx += 1 / D) {
      const start = (t.cue + ((xx - x) / dx) * bar(t.bpm)) / t.duration;
      let height =
        peak(t.peaks, start, start + bar(t.bpm) / (D * dx * t.duration)) *
        (H - 32) *
        0.51;
      c.fillRect(xx, mid - height, 1 / D, 2 * height);
    }
    c.beginPath();
    for (let j = 0; j <= 120; j++) {
      let s = (t.bars * j) / 120,
        vol =
          s < t.in
            ? Math.sin(((s / t.in) * PI) / 2)
            : t.bars - s < t.out
              ? Math.sin((((t.bars - s) / t.out) * PI) / 2)
              : 1;
      c.lineTo(x + (W * j) / 120, y + H - 14 - vol * (H - 39));
    }
    c.strokeStyle = "#e6ffbb";
    c.lineWidth = 1.6;
    c.stroke();
    c.restore();
  }
  let p = set[pair()];
  if (p?.in) {
    let x = X(p.start);
    c.fillStyle = "#364b2919";
    c.fillRect(x, 23, p.in * dx, h - 23);
    c.fillStyle = "#253827";
    c.fillRect(x, 21, p.in * dx, 3);
    let mark = X(p.start + (p.in * p.swap) / 100);
    c.fillRect(mark, 21, 1, h - 21);
    c.fillRect(mark - 4, 19, 9, 8);
  }
  if (!total) {
    c.font = "16px Dot";
    c.fillStyle = "#263729";
    c.fillText("＋ 音源をドロップ", w / 2 - 70, h / 2);
  }
  let pos = X(head / SR / bar(tempo));
  if (pos >= 39 && pos <= w - 9) {
    c.fillStyle = "#993f20";
    c.fillRect(pos - 1, 0, 2, h);
    c.beginPath();
    c.moveTo(pos - 6, 0);
    c.lineTo(pos + 6, 0);
    c.lineTo(pos, 10);
    c.fill();
  }
  $("now").textContent = clock(head / SR);
}
let drag = null,
  ignoreClick = false;
function bassHandle(e) {
  const p = set[pair()],
    [a, b] = view();
  if (!p?.in) return null;
  const u = a + ((e.offsetX - 40) * (b - a)) / ($("wave").clientWidth - 50);
  return {
    pos: ((u - p.start) / p.in) * 100,
    near:
      (Math.abs(u - (p.start + (p.in * p.swap) / 100)) *
        ($("wave").clientWidth - 50)) /
        (b - a) <
      9,
  };
}
$("wave").onpointerdown = (e) => {
  ignoreClick = false;
  if (!bassHandle(e)?.near) return;
  drag = { start: e.clientX, prev: set[pair()].swap, id: e.pointerId };
  $("wave").setPointerCapture(e.pointerId);
};
$("wave").onpointermove = (e) => {
  const hit = bassHandle(e);
  $("wave").style.cursor = hit?.near || drag ? "ew-resize" : "crosshair";
  if (
    !drag ||
    !hit ||
    drag.id !== e.pointerId ||
    (!ignoreClick && Math.abs(drag.start - e.clientX) < 3)
  )
    return;
  ignoreClick = true;
  const value = clamp(Math.round(hit.pos / 5) * 5, 10, 90);
  set[pair()].swap = value;
  $("swap").value = value;
  $("swaptxt").textContent = value + "%";
  draw();
};
$("wave").onpointerup = () => {
  if (!drag) return;
  let value = set[pair()].swap;
  if (ignoreClick && value !== drag.prev)
    edit(() => (tracks[pair()].swap = value), "低音の交代位置を変更しました");
  drag = null;
};
$("wave").onpointercancel = () => {
  drag = null;
  update();
};
$("wave").onclick = (e) => {
  if (ignoreClick) {
    ignoreClick = false;
    return;
  }
  let [a, b] = view(),
    u = clamp(
      a + ((e.offsetX - 40) / ($("wave").clientWidth - 50)) * (b - a),
      a,
      b,
    );
  let i = set.findIndex(
    (t, j) =>
      j % 2 === +(e.offsetY > 26 + ($("wave").clientHeight - 30) / 2) &&
      u >= t.start &&
      u < t.end,
  );
  if (i >= 0 && !zoom) {
    sel = i;
    update();
  }
  seek(Math.round(u * bar(tempo) * SR));
};
window.addEventListener("resize", draw);
let context,
  master,
  meter,
  running = false,
  token = 0,
  sources = new Set(),
  origin = 0,
  limit = 0;
function pause() {
  ++token;
  running = false;
  for (let s of sources) {
    try {
      s.stop();
    } catch {}
  }
  sources.clear();
  $("play").textContent = "▶";
  $("meter").getContext("2d").clearRect(0, 0, 124, 18);
}
function seek(v) {
  let playing = running;
  pause();
  head = clamp(v, 0, total);
  draw();
  if (playing && head < total) play();
}
function ready() {
  if (tracks.some((t) => !t.file && t.demo == null)) {
    msg("「曲を追加」で保存時と同じ音源を再選択してください");
    return false;
  }
  return total > 0;
}
async function play(from = head >= total ? 0 : head, to = total) {
  if (!ready()) return;
  pause();
  let job = token;
  const check = () => {
    if (job !== token) throw new Error("cancel");
  };
  try {
    if (!context) {
      context = new AudioContext();
      master = context.createGain();
      meter = context.createAnalyser();
      master.connect(meter).connect(context.destination);
    }
    master.gain.value = +$("vol").value;
    running = true;
    $("play").textContent = "Ⅱ";
    msg("再生を準備中…");
    await context.resume();
    check();
    let at = from;
    limit = to;
    head = from;
    while (at < to) {
      check();
      if (at > from && origin + at / SR - context.currentTime > 8) {
        await new Promise((r) => setTimeout(r, 120));
        continue;
      }
      let n = Math.min(4 * SR, to - at),
        pcm = await render(set, tempo, lock, at, n, "mix", check);
      check();
      let buffer = context.createBuffer(2, n, SR);
      pcm.forEach((a, i) => buffer.copyToChannel(a, i));
      if (at === from) {
        origin = context.currentTime + 0.06 - from / SR;
        msg(to === total ? "再生中" : "つなぎを試聴中");
        tick(job);
      }
      if (origin + at / SR < context.currentTime) {
        origin = context.currentTime + 0.05 - at / SR;
        msg("読み込みのため再開位置を調整しました");
      }
      let s = context.createBufferSource();
      s.buffer = buffer;
      s.connect(master);
      sources.add(s);
      s.onended = () => sources.delete(s);
      s.start(origin + at / SR);
      at += n;
      await wait();
    }
  } catch (e) {
    if (job === token) {
      pause();
      msg("再生エラー　" + e.message);
    }
  }
}
function tick(job) {
  if (job !== token) return;
  head = clamp(Math.round((context.currentTime - origin) * SR), head, limit);
  draw();
  let data = new Float32Array(meter.fftSize);
  meter.getFloatTimeDomainData(data);
  let peak = data.reduce((m, x) => Math.max(m, Math.abs(x)), 0);
  let c = $("meter").getContext("2d");
  for (let i = 0; i < 20; i++) {
    c.fillStyle = peak > i / 24 ? (i < 17 ? "#cdf876" : "#ffa45c") : "#414545";
    c.fillRect(i * 6, 0, 4, 18);
  }
  if (head >= limit) {
    pause();
    msg("再生終了");
    return;
  }
  requestAnimationFrame(() => tick(job));
}
$("vol").oninput = () => {
  if (master)
    master.gain.setTargetAtTime(+$("vol").value, context.currentTime, 0.01);
};
$("play").onclick = () => {
  if (running) {
    pause();
    msg("一時停止");
  } else play();
};
$("stop").onclick = () => {
  pause();
  head = 0;
  draw();
  msg("停止");
};
$("preview").onclick = () => {
  let [a, b] = [set[pair()].start, set[pair()].in];
  play(
    Math.max(0, Math.round((a - 2) * bar(tempo) * SR)),
    Math.min(total, Math.round((a + b + 2) * bar(tempo) * SR)),
  );
};
document.onkeydown = (e) => {
  if (e.target.matches("input") || document.querySelector("dialog[open]"))
    return;
  if (e.code === "Space") {
    e.preventDefault();
    $("play").click();
  }
  if (e.ctrlKey && e.key === "z") $("undo").click();
};
