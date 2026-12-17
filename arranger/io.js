"use strict";
function saveAs(parts, name, type) {
  const url = URL.createObjectURL(new Blob(parts, { type })),
    link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
function project() {
  return {
    format: "mixable-arrangement",
    version: 1,
    tempo,
    lock,
    tracks: tracks.map(({ id, file, peaks, ...data }) => data),
  };
}
$("save").onclick = () => {
  saveAs(
    [JSON.stringify(project(), null, 2)],
    "MixAble.json",
    "application/json",
  );
  msg("編集内容を保存　・　元の音源は別途保管してください");
};
$("plan").onclick = () => {
  $("outputs").close();
  $("save").click();
};
$("export").onclick = () => {
  $("size").textContent =
    "WAV 1 本あたり 約 " + ((total * 4) / 1e6).toFixed(1) + " MB";
  $("outputs").showModal();
};
$("close").onclick = () => $("outputs").close();
let aborted = false;
$("cancel").onclick = () => (aborted = true);
$("busy").oncancel = (e) => {
  e.preventDefault();
  aborted = true;
};
async function task(work) {
  if ($("busy").open) return;
  pause();
  aborted = false;
  $("busy").showModal();
  const check = () => {
    if (aborted) throw new Error("中止しました");
  };
  const status = (s, n) => {
    $("task").textContent = s;
    document.querySelector("progress").value = n;
  };
  try {
    await work(check, status);
  } catch (e) {
    msg(e.message || String(e));
  } finally {
    $("busy").close();
  }
}
async function bounce(mode) {
  $("outputs").close();
  if (!ready()) return;
  if (total * 4 > 0xffffffff - 36)
    return msg("WAV の上限を超えています。セットを分割してください");
  const name = "MixAble-" + mode + ".wav";
  let writer = null;
  if (total * 4 > 320000000) {
    if (!window.showSaveFilePicker)
      return msg("大きな書き出しには PC 版 Chrome / Edge が必要です");
    try {
      const h = await window.showSaveFilePicker({
        suggestedName: name,
        types: [{ description: "WAV", accept: { "audio/wav": [".wav"] } }],
      });
      if (tracks.some((t) => t.filename === h.name))
        throw Error("元の曲と違う名前を指定してください");
      writer = await h.createWritable();
    } catch (e) {
      msg(e.message);
      return;
    }
  }
  await task(async (check, status) => {
    const chunks = [];
    const push = (part) => (writer ? writer.write(part) : chunks.push(part));
    try {
      await push(wavHeader(total));
      for (let at = 0; at < total; at += 5 * SR) {
        status(
          "WAV　" + mode + "　" + Math.floor((at * 100) / total) + "%",
          at / total,
        );
        await wait();
        check();
        let pcm = await render(
          set,
          tempo,
          lock,
          at,
          Math.min(total - at, 5 * SR),
          mode,
          check,
        );
        check();
        await push(pcm16(pcm));
      }
      check();
      if (writer) await writer.close();
      else saveAs(chunks, name, "audio/wav");
      msg(name + "　・　書き出し完了");
    } catch (e) {
      if (writer) await writer.abort();
      throw e;
    }
  });
}
for (let b of document.querySelectorAll("[data-mode]"))
  b.onclick = () => bounce(b.dataset.mode);
function loadProject(data) {
  if (
    data?.format !== "mixable-arrangement" ||
    data.version !== 1 ||
    !Array.isArray(data.tracks) ||
    data.tracks.length > 100 ||
    !Number.isFinite(data.tempo) ||
    data.tempo < 70 ||
    data.tempo > 180 ||
    typeof data.lock !== "boolean"
  )
    throw Error("MixAble の編集プロジェクトを選択してください");
  const old = tracks;
  let next = data.tracks.map((t) => {
    if (
      !t ||
      !["bpm", "duration", "cue", "bars", "gain", "fade", "swap"].every((k) =>
        Number.isFinite(t[k]),
      ) ||
      t.bpm < 40 ||
      t.bpm > 250 ||
      t.cue < 0 ||
      t.duration > 1800 ||
      !Number.isInteger(t.bars) ||
      t.bars < 1 ||
      t.bars > maxBars(t) ||
      t.gain < -24 ||
      t.gain > 6 ||
      ![8, 16, 32, 64].includes(t.fade) ||
      t.swap < 10 ||
      t.swap > 90 ||
      typeof t.title !== "string" ||
      typeof t.key !== "string"
    )
      throw Error("プロジェクトの曲情報が不正です");
    if (t.demo != null) {
      if (![0, 1, 2].includes(t.demo)) throw Error("デモ番号が不正です");
      let d = demo(t.demo);
      if (d.duration !== t.duration) throw Error("デモ長が不正です");
      return { ...t, id: d.id, file: null, peaks: d.peaks };
    }
    if (
      typeof t.filename !== "string" ||
      !Number.isSafeInteger(t.bytes) ||
      t.bytes < 1
    )
      throw Error("音源情報が不足しています");
    let match = old.find(
      (o) =>
        o.file &&
        o.filename === t.filename &&
        o.bytes === t.bytes &&
        o.duration === t.duration,
    );
    return {
      ...t,
      id: ++serial,
      file: match?.file,
      peaks: match?.peaks || new Float32Array(1),
    };
  });
  edit(
    () => {
      tracks = next;
      sel = next.length > 1 ? 1 : 0;
      tempo = data.tempo;
      lock = data.lock;
      head = 0;
      zoom = false;
    },
    next.some((t) => t.demo == null && !t.file)
      ? "「曲を追加」で保存時と同じ音源をまとめて選択してください"
      : "プロジェクトを復元しました",
  );
}
function parseXml(text) {
  const doc = new DOMParser().parseFromString(text, "application/xml");
  if (!doc.querySelector("COLLECTION") || doc.querySelector("parsererror"))
    throw Error("rekordbox XML の COLLECTION が見つかりません");
  const map = new Map();
  for (let tr of doc.querySelectorAll("COLLECTION > TRACK[Location]")) {
    let name;
    try {
      name = decodeURIComponent(tr.getAttribute("Location").split("/").pop());
    } catch {
      continue;
    }
    const grid = tr.querySelector("TEMPO"),
      cue = tr.querySelector('POSITION_MARK[Num="0"]');
    const bpm =
      Number(tr.getAttribute("AverageBpm")) ||
      Number(grid?.getAttribute("Bpm"));
    const from = Number(
      cue?.getAttribute("Start") ?? grid?.getAttribute("Inizio") ?? 0,
    );
    map.set(
      name,
      map.has(name)
        ? null
        : { bpm, cue: from, key: tr.getAttribute("Tonality") },
    );
  }
  return map;
}
function useMeta(t, m) {
  if (!m) return t;
  const bpm = m.bpm >= 40 && m.bpm <= 250 ? m.bpm : t.bpm;
  if (t.duration < bar(bpm)) return t;
  const cue = m.cue >= 0 && m.cue + bar(bpm) <= t.duration ? m.cue : 0;
  let result = { ...t, bpm, cue, key: m.key || t.key };
  result.bars = maxBars(result);
  return result;
}
function addFiles(files) {
  if (!files.length) return;
  return task(async (check, status) => {
    let next = tracks.every((t) => t.demo != null) ? [] : tracks.slice(),
      added = 0,
      missing = 0,
      assumed = 0;
    for (const [i, file] of files.entries()) {
      status("解析中　" + (i + 1) + " / " + files.length, i / files.length);
      await wait();
      check();
      try {
        if (!file.size || file.size > 650e6) throw Error();
        const pcm = await decode(file),
          duration = pcm[0].length / SR;
        if (duration > 1800 || duration < 3.5) throw Error();
        let peaks = peaksOf(pcm[0]),
          linked = false;
        next = next.map((t) => {
          if (
            !t.file &&
            t.filename === file.name &&
            t.bytes === file.size &&
            Math.abs(t.duration - duration) < 0.01 &&
            t.bars <= Math.floor((duration - t.cue) / bar(t.bpm) + 1e-6)
          ) {
            linked = true;
            return { ...t, file, peaks, duration, id: ++serial };
          }
          return t;
        });
        if (!linked) {
          if (
            next.length >= 100 ||
            next.some((t) => t.filename === file.name && t.bytes !== file.size)
          )
            throw Error();
          const meta = xml.get(file.name),
            guess = analyse(pcm[0]);
          if (!guess.bpm && !meta?.bpm) assumed++;
          const bpm = guess.bpm || tempo,
            cue = guess.cue || 0;
          let t = {
            file,
            id: ++serial,
            filename: file.name,
            bytes: file.size,
            title: file.name.replace(/\.[^.]+$/, ""),
            duration,
            peaks,
            bpm,
            key: meta?.key || estimateKey(pcm[0]),
            cue,
            gain: 0,
            fade: 32,
            swap: 50,
          };
          t.bars = maxBars(t);
          t = useMeta(t, meta);
          if (t.bars < 1) throw Error();
          next.push(t);
        }
        added++;
      } catch {
        missing++;
      }
    }
    check();
    const result =
      added +
      " ファイル読込" +
      (missing ? "　" + missing + " 件対象外" : "") +
      (assumed ? "　" + assumed + " 件は仮BPM" : "") +
      "　・　BPMと頭出しを確認してください";
    if (added)
      edit(() => {
        tracks = next;
        sel = next.length > 1 ? 1 : 0;
        head = 0;
      }, result);
    else msg(result);
  });
}
for (let [btn, id] of [
  ["open", "project"],
  ["add", "files"],
  ["xml", "metadata"],
]) {
  $(btn).onclick = () => {
    $(id).value = "";
    $(id).click();
  };
  $(id).onchange = async () => {
    const files = Array.from($(id).files);
    if (!files.length) return;
    try {
      if (id === "files") return await addFiles(files);
      if (files[0].size > (id === "project" ? 2e6 : 80e6))
        throw Error("ファイルが大きすぎます");
      const text = await files[0].text();
      if (id === "project") return loadProject(JSON.parse(text));
      const map = parseXml(text),
        hits = tracks.filter((t) => map.get(t.filename)).length;
      if (
        hits &&
        !confirm(hits + " 曲の BPM・キー・頭出し・長さを XML に合わせますか？")
      )
        return;
      xml = map;
      edit(
        () => (tracks = tracks.map((t) => useMeta(t, map.get(t.filename)))),
        hits + " 曲に適用。追加曲にも同名の XML 情報を使います",
      );
    } catch (e) {
      msg("読込エラー　" + e.message);
    }
  };
}
document.ondragover = (e) => {
  e.preventDefault();
  document.body.classList.add("drag");
};
document.ondragleave = (e) => {
  if (!e.relatedTarget) document.body.classList.remove("drag");
};
document.ondrop = (e) => {
  e.preventDefault();
  document.body.classList.remove("drag");
  if (!document.querySelector("dialog[open]"))
    addFiles(Array.from(e.dataTransfer.files));
};
reset();
document.fonts.ready.then(draw);
