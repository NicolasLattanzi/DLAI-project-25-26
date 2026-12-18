import { AutoTokenizer, env } from "https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.7.0";

const CELL = 16, ROWS = 8, COLS = 10, N = 80, D = 1536;
const $ = (id) => document.getElementById(id);
const status = (s) => ($("status").textContent = s);

env.allowRemoteModels = false;
env.allowLocalModels = true;
env.useBrowserCache = false;
env.localModelPath = new URL("./models/", location.href).href;

ort.env.wasm.wasmPaths = "https://cdn.jsdelivr.net/npm/onnxruntime-web@1.22.0/dist/";

let tok, sPerc, sMod, sT5, meta, rooms, tipi, feats, images, niente, tau, presets, presetVec, tilesMeta, tilesBin;
let t5Loading = null;
let lastAfter = null;

function half2float(h) {
  const s = (h & 0x8000) >> 15, e = (h & 0x7c00) >> 10, f = h & 0x03ff;
  if (e === 0) return (s ? -1 : 1) * Math.pow(2, -14) * (f / 1024);
  if (e === 0x1f) return f ? NaN : (s ? -Infinity : Infinity);
  return (s ? -1 : 1) * Math.pow(2, e - 15) * (1 + f / 1024);
}

async function fetchBuf(url, label) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return new Uint8Array(await r.arrayBuffer());
}

async function loadT5() {
  const parts = [];
  for (let i = 0; ; i++) {
    const r = await fetch(`models/t5_encoder.onnx.part${i}`);
    if (!r.ok) break;
    status(`Loading text model, part ${i + 1}...`);
    parts.push(new Uint8Array(await r.arrayBuffer()));
  }
  const total = parts.reduce((a, p) => a + p.length, 0);
  const all = new Uint8Array(total);
  let o = 0;
  for (const p of parts) { all.set(p, o); o += p.length; }
  return ort.InferenceSession.create(all, { executionProviders: ["wasm"] });
}

async function init() {
  const opts = { executionProviders: ["wasm"] };
  status("Loading data...");
  const r = await (await fetch("data/rooms.json")).json();
  rooms = r.rooms; tipi = r.tipi; niente = tipi.length;
  const f16 = new Uint16Array((await fetchBuf("data/feats.bin")).buffer);
  feats = new Float32Array(f16.length);
  for (let i = 0; i < f16.length; i++) feats[i] = half2float(f16[i]);
  images = await fetchBuf("data/images.bin");
  tilesMeta = await (await fetch("data/tiles.json?v=3")).json();
  tilesBin = await fetchBuf("data/tiles.bin?v=3");
  meta = await (await fetch("models/meta.json")).json();
  tau = meta.tau;

  status("Loading models...");
  sPerc = await ort.InferenceSession.create("models/percezione.onnx", opts);
  sMod = await ort.InferenceSession.create("models/modifica.onnx", opts);

  presets = await (await fetch("data/presets.json")).json();
  const p16 = new Uint16Array((await fetchBuf("data/presets.bin")).buffer);
  presetVec = new Float32Array(p16.length);
  for (let i = 0; i < p16.length; i++) presetVec[i] = half2float(p16[i]);
  const ps = $("preset");
  presets.texts.forEach((t, i) => {
    const o = document.createElement("option");
    o.value = i; o.textContent = t;
    ps.appendChild(o);
  });

  const sel = $("room");
  rooms.forEach((rm, i) => {
    const o = document.createElement("option");
    o.value = i; o.textContent = `${rm.id} (${rm.biome})`;
    sel.appendChild(o);
  });
  for (const id of ["room", "preset", "go", "free", "open-legend"]) $(id).disabled = false;
  sel.onchange = () => drawBefore(+sel.value);
  $("go").onclick = run;
  $("free").onchange = toggleFree;
  $("highlight").onchange = renderAfter;
  drawBefore(0);
  status("Ready.");
}

async function ensureT5() {
  if (sT5) return;
  if (!t5Loading) {
    t5Loading = (async () => {
      tok = await AutoTokenizer.from_pretrained("tok2");
      sT5 = await loadT5();
    })();
  }
  await t5Loading;
}

async function toggleFree() {
  const free = $("free").checked;
  $("preset").classList.toggle("hidden", free);
  $("text").classList.toggle("hidden", !free);
  if (!free) { status("Ready."); return; }
  $("go").disabled = true; $("free").disabled = true;
  try {
    await ensureT5();
    $("text").disabled = false;
    if (!$("text").value) $("text").value = $("preset").selectedOptions[0].textContent;
    status("Ready (free text).");
  } catch (e) {
    console.error(e);
    status("Failed to load the text encoder: " + e.message);
    $("free").checked = false; toggleFree();
  }
  $("go").disabled = false; $("free").disabled = false;
}

async function textFeatures() {
  if ($("free").checked) {
    const text = $("text").value.trim();
    if (!text) return null;
    await ensureT5();
    const enc = tok(text);
    const ids = Array.from(enc.input_ids.data, (v) => BigInt(v));
    const L = ids.length;
    return (await sT5.run({
      input_ids: new ort.Tensor("int64", BigInt64Array.from(ids), [1, L]),
      attention_mask: new ort.Tensor("int64", new BigInt64Array(L).fill(1n), [1, L]),
    })).last_hidden_state;
  }
  const k = +$("preset").value, a = presets.offsets[k], b = presets.offsets[k + 1], d = presets.dim;
  return new ort.Tensor("float32", presetVec.slice(a * d, b * d), [1, b - a, d]);
}

function roomImage(i) {
  const sz = 128 * 160 * 3;
  return images.subarray(i * sz, (i + 1) * sz);
}

function paint(canvas, rgb) {
  const ctx = canvas.getContext("2d");
  const img = ctx.createImageData(160, 128);
  for (let p = 0, q = 0; p < 160 * 128; p++) {
    img.data[q++] = rgb[p * 3]; img.data[q++] = rgb[p * 3 + 1]; img.data[q++] = rgb[p * 3 + 2]; img.data[q++] = 255;
  }
  ctx.putImageData(img, 0, 0);
}

function drawBefore(i) {
  lastAfter = null;
  paint($("before"), roomImage(i));
  paint($("after"), roomImage(i));
  $("info").textContent = "";
}

function renderAfter() {
  if (!lastAfter) return;
  paint($("after"), lastAfter.img);
  if ($("highlight").checked) {
    const ctx = $("after").getContext("2d");
    ctx.strokeStyle = "#ff2828"; ctx.lineWidth = 1;
    for (const c of lastAfter.changed) {
      ctx.strokeRect((c % COLS) * CELL + .5, Math.floor(c / COLS) * CELL + .5, CELL - 1, CELL - 1);
    }
  }
}

// pixel [1,80,3,16,16] float 0..255, stessa convenzione di celle_pixel()
function pixelTensor(i) {
  const im = roomImage(i);
  const out = new Float32Array(N * 3 * CELL * CELL);
  for (let y = 0; y < ROWS; y++) for (let x = 0; x < COLS; x++) {
    const c = y * COLS + x;
    for (let ch = 0; ch < 3; ch++) for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
      out[((c * 3 + ch) * CELL + py) * CELL + px] = im[((y * CELL + py) * 160 + (x * CELL + px)) * 3 + ch];
    }
  }
  return new ort.Tensor("float32", out, [1, N, 3, CELL, CELL]);
}

function sigmoid(x) { return 1 / (1 + Math.exp(-x)); }

async function infer(i, h) {
  const celle = new ort.Tensor("float32", feats.subarray(i * N * D, (i + 1) * N * D), [1, N, D]);
  const pl = (await sPerc.run({ celle, pixel: pixelTensor(i) })).perc_logits;
  const T = pl.dims[2];
  const perc = new Array(N);
  for (let c = 0; c < N; c++) {
    let b = 0;
    for (let k = 1; k < T; k++) if (pl.data[c * T + k] > pl.data[c * T + b]) b = k;
    perc[c] = b;
  }
  const L = h.dims[1];
  const pad = new ort.Tensor("bool", new Uint8Array(L), [1, L]);
  const bozza = new BigInt64Array(N).fill(BigInt(niente));
  let giri = 0;
  for (;;) {
    const out = await sMod.run({ celle, perc_logits: pl, testo: h, pad, bozza: new ort.Tensor("int64", bozza, [1, N]) });
    let best = -1, bs = -1;
    for (let c = 0; c < N; c++) {
      if (bozza[c] !== BigInt(niente)) continue;
      const s = sigmoid(out.mod_logits.data[c]);
      if (s > bs) { bs = s; best = c; }
    }
    if (!(bs > tau && giri < 80)) break;
    let b = 0;
    for (let k = 1; k < T; k++) if (out.nuovo_logits.data[best * T + k] > out.nuovo_logits.data[best * T + b]) b = k;
    bozza[best] = BigInt(b);
    giri++;
  }
  const dopo = perc.map((p, c) => (bozza[c] !== BigInt(niente) ? Number(bozza[c]) : p));
  return { perc, dopo, giri };
}

// come model.render.ridisegna: copia il tile della cella piu' vicina dello stesso tipo, poi libreria (gfx_group -> biome -> global), altrimenti colore piatto
const COLORI = { "#": [90, 90, 90], "~": [40, 90, 200], ".": [120, 170, 90], "=": [150, 110, 60], D: [160, 90, 30],
  B: [140, 100, 50], E: [200, 200, 60], K: [230, 200, 30], M: [200, 40, 40], _: [0, 0, 0] };

function libTile(group, biome, code) {
  const idx = tilesMeta.by_group?.[group]?.[code]
    ?? tilesMeta.by_biome?.[biome]?.[code]
    ?? tilesMeta.global?.[code];
  if (idx === undefined) return null;
  const sz = CELL * CELL * 3;
  return tilesBin.subarray(idx * sz, (idx + 1) * sz);
}

function doorBorder(y, x) {
  if (y === 0 && x > 0 && x < COLS - 1) return ["T", 0, x * CELL + 8];
  if (y === ROWS - 1 && x > 0 && x < COLS - 1) return ["B", (ROWS - 1) * CELL, x * CELL + 8];
  if (x === 0 && y > 0 && y < ROWS - 1) return ["L", y * CELL + 8, 0];
  if (x === COLS - 1 && y > 0 && y < ROWS - 1) return ["R", y * CELL + 8, (COLS - 1) * CELL];
  return null;
}

function tilesEqual(im, y1, x1, y2, x2) {
  for (let py = 0; py < CELL; py++) {
    const a = ((y1 * CELL + py) * 160 + x1 * CELL) * 3;
    const b = ((y2 * CELL + py) * 160 + x2 * CELL) * 3;
    for (let k = 0; k < CELL * 3; k++) if (im[a + k] !== im[b + k]) return false;
  }
  return true;
}

function isHalfShiftedDoor(im, vero, y, x, side) {
  const pyNb = side === "T" || side === "B" ? y : y + 1;
  const pxNb = side === "T" || side === "B" ? x + 1 : x;
  if (vero[pyNb * COLS + pxNb] !== "#W") return false;
  const cur = vero[y * COLS + x];
  if (cur !== ".O" && cur !== "DK") return true;
  if (side === "T" || side === "B") {
    for (let cx = 1; cx < COLS - 1; cx++) {
      if (cx === x || cx === pxNb) continue;
      const prev = vero[y * COLS + cx - 1];
      if (vero[y * COLS + cx] === "#W" && prev !== ".O" && prev !== "DK") {
        if (tilesEqual(im, pyNb, pxNb, y, cx)) return false;
      }
    }
  } else {
    for (let cy = 1; cy < ROWS - 1; cy++) {
      if (cy === y || cy === pyNb) continue;
      const prev = vero[(cy - 1) * COLS + x];
      if (vero[cy * COLS + x] === "#W" && prev !== ".O" && prev !== "DK") {
        if (tilesEqual(im, pyNb, pxNb, cy, x)) return false;
      }
    }
  }
  return true;
}

function libDoor(group, biome, code, side) {
  const d = tilesMeta.doors;
  const idx = d?.by_group?.[group]?.[code]?.[side]
    ?? d?.by_biome?.[biome]?.[code]?.[side]
    ?? d?.global?.[code]?.[side];
  if (idx === undefined) return null;
  const sz = CELL * CELL * 3;
  return tilesBin.subarray(idx * sz, (idx + 1) * sz);
}

const REGIONS = new Set([".F", ".G", ".S", ".T", "~W", "~L", "~H", "=B"]);
const OVERLAY = new Set(["MM", "KK", "BV", "BU", "BC", "BP", "#P", "#S", "#F", "#X", "#R"]);

function rgbKey(buf, o) { return (buf[o] << 16) | (buf[o + 1] << 8) | buf[o + 2]; }

function fixOverlayBackgrounds(im, out, vero, dopoCodes, changedSet) {
  for (let c = 0; c < N; c++) {
    if (changedSet.has(c) || !OVERLAY.has(vero[c])) continue;
    const y = Math.floor(c / COLS), x = c % COLS;
    const nbs = [];
    if (y > 0) nbs.push(c - COLS);
    if (y < ROWS - 1) nbs.push(c + COLS);
    if (x > 0) nbs.push(c - 1);
    if (x < COLS - 1) nbs.push(c + 1);
    const chNbs = nbs.filter((k) => changedSet.has(k) && REGIONS.has(vero[k]) && REGIONS.has(dopoCodes[k]) && vero[k] !== dopoCodes[k]);
    if (!chNbs.length) continue;

    // Raccogli i colori RGB presenti nei vecchi tile dei vicini cambiati e scegli il nuovo terreno piu' frequente
    const oldColors = new Set();
    const counts = new Map();
    let bestNb = chNbs[0], bestCount = 0;
    for (const k of chNbs) {
      const ky = Math.floor(k / COLS), kx = k % COLS;
      for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
        oldColors.add(rgbKey(im, ((ky * CELL + py) * 160 + kx * CELL + px) * 3));
      }
      const n = (counts.get(dopoCodes[k]) || 0) + 1;
      counts.set(dopoCodes[k], n);
      if (n > bestCount) { bestCount = n; bestNb = k; }
    }

    // Flood-fill dai bordi del tile 16x16 sui soli pixel che appartengono al vecchio sfondo
    const vis = new Uint8Array(CELL * CELL);
    const queue = [];
    const tryPush = (py, px) => {
      const idx = py * CELL + px;
      if (vis[idx]) return;
      const o = ((y * CELL + py) * 160 + x * CELL + px) * 3;
      if (!oldColors.has(rgbKey(im, o))) return;
      vis[idx] = 1;
      queue.push(idx);
    };
    for (let p = 0; p < CELL; p++) {
      tryPush(0, p); tryPush(CELL - 1, p); tryPush(p, 0); tryPush(p, CELL - 1);
    }
    for (let head = 0; head < queue.length; head++) {
      const idx = queue[head], py = Math.floor(idx / CELL), px = idx % CELL;
      if (py > 0) tryPush(py - 1, px);
      if (py < CELL - 1) tryPush(py + 1, px);
      if (px > 0) tryPush(py, px - 1);
      if (px < CELL - 1) tryPush(py, px + 1);
    }
    const ny = Math.floor(bestNb / COLS), nx = bestNb % COLS;
    for (const idx of queue) {
      const py = Math.floor(idx / CELL), px = idx % CELL;
      const o = ((y * CELL + py) * 160 + x * CELL + px) * 3;
      const s = ((ny * CELL + py) * 160 + nx * CELL + px) * 3;
      out[o] = out[s]; out[o + 1] = out[s + 1]; out[o + 2] = out[s + 2];
    }
  }
}

function pasteTileAtPx(out, py0, px0, tile) {
  for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
    const o = ((py0 + py) * 160 + (px0 + px)) * 3;
    const s = (py * CELL + px) * 3;
    out[o] = tile[s]; out[o + 1] = tile[s + 1]; out[o + 2] = tile[s + 2];
  }
}

function nearestTileRgb(im, vero, code, y, x, rm) {
  let src = null, bd = Infinity;
  for (let k = 0; k < N; k++) {
    if (vero[k] !== code) continue;
    const d = (Math.floor(k / COLS) - y) ** 2 + ((k % COLS) - x) ** 2;
    if (d < bd) { bd = d; src = k; }
  }
  if (src !== null) {
    const sy = Math.floor(src / COLS), sx = src % COLS;
    const out = new Uint8Array(CELL * CELL * 3);
    for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
      const s = ((sy * CELL + py) * 160 + sx * CELL + px) * 3;
      const o = (py * CELL + px) * 3;
      out[o] = im[s]; out[o + 1] = im[s + 1]; out[o + 2] = im[s + 2];
    }
    return out;
  }
  return libTile(rm.gfx_group, rm.biome, code);
}

const DOOR_GROUND = new Set([".F", ".S", ".G", ".T"]);

function doorOpenTileRgb(im, vero, y, x, side, shifted, rm) {
  const inside = side === "T" ? (shifted ? [[1, x], [1, x + 1]] : [[1, x]])
    : side === "B" ? (shifted ? [[ROWS - 2, x], [ROWS - 2, x + 1]] : [[ROWS - 2, x]])
    : side === "L" ? (shifted ? [[y, 1], [y + 1, 1]] : [[y, 1]])
    : (shifted ? [[y, COLS - 2], [y + 1, COLS - 2]] : [[y, COLS - 2]]);
  for (const [iy, ix] of inside) {
    if (DOOR_GROUND.has(vero[iy * COLS + ix])) {
      const out = new Uint8Array(CELL * CELL * 3);
      for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
        const s = ((iy * CELL + py) * 160 + ix * CELL + px) * 3;
        const o = (py * CELL + px) * 3;
        out[o] = im[s]; out[o + 1] = im[s + 1]; out[o + 2] = im[s + 2];
      }
      return out;
    }
  }
  return nearestTileRgb(im, vero, ".F", y, x, rm);
}

function redraw(i, vero, dopoCodes, changed) {
  const im = roomImage(i);
  const rm = rooms[i];
  const out = new Uint8Array(im);
  const changedSet = new Set(changed);
  for (const c of changed) {
    const y = Math.floor(c / COLS), x = c % COLS;
    const code = dopoCodes[c];
    if (code === ".O" || code === "DK") {
      const border = doorBorder(y, x);
      if (border) {
        const [side, shiftY, shiftX] = border;
        const shifted = isHalfShiftedDoor(im, vero, y, x, side);
        const py0 = shifted ? shiftY : y * CELL;
        const px0 = shifted ? shiftX : x * CELL;
        const sprite = code === ".O"
          ? doorOpenTileRgb(im, vero, y, x, side, shifted, rm)
          : libDoor(rm.gfx_group, rm.biome, code, side);
        if (sprite) { pasteTileAtPx(out, py0, px0, sprite); continue; }
      }
    }
    let src = null, bd = Infinity;
    for (let k = 0; k < N; k++) {
      if (vero[k] !== code) continue;
      const d = (Math.floor(k / COLS) - y) ** 2 + ((k % COLS) - x) ** 2;
      if (d < bd) { bd = d; src = k; }
    }
    const tile = src === null ? libTile(rm.gfx_group, rm.biome, code) : null;
    for (let py = 0; py < CELL; py++) for (let px = 0; px < CELL; px++) {
      const o = ((y * CELL + py) * 160 + x * CELL + px) * 3;
      if (src !== null) {
        const sy = Math.floor(src / COLS), sx = src % COLS;
        const s = ((sy * CELL + py) * 160 + sx * CELL + px) * 3;
        out[o] = im[s]; out[o + 1] = im[s + 1]; out[o + 2] = im[s + 2];
      } else if (tile !== null) {
        const s = (py * CELL + px) * 3;
        out[o] = tile[s]; out[o + 1] = tile[s + 1]; out[o + 2] = tile[s + 2];
      } else {
        const col = COLORI[code[0]] || [255, 0, 255];
        out[o] = col[0]; out[o + 1] = col[1]; out[o + 2] = col[2];
      }
    }
  }
  fixOverlayBackgrounds(im, out, vero, dopoCodes, changedSet);
  return out;
}

async function run() {
  const i = +$("room").value;
  $("go").disabled = true;
  status("Running the model...");
  const t0 = performance.now();
  try {
    const h = await textFeatures();
    if (!h) { $("go").disabled = false; status("Write an instruction first."); return; }
    const { perc, dopo, giri } = await infer(i, h);
    const vero = rooms[i].types;
    const changed = [];
    for (let c = 0; c < N; c++) if (dopo[c] !== perc[c]) changed.push(c);
    const dopoCodes = dopo.map((k) => tipi[k]);
    const img = redraw(i, vero, dopoCodes, changed);
    lastAfter = { img, changed };
    renderAfter();
    $("info").textContent = `${changed.length} cell(s) changed, ${giri} step(s), ${((performance.now() - t0) / 1000).toFixed(1)} s.`;
    status($("free").checked ? "Ready (free text)." : "Ready.");
  } catch (e) {
    console.error(e);
    status("Error: " + e.message);
  }
  $("go").disabled = false;
}

init().catch((e) => { console.error(e); status("Failed to load: " + e.message); });

// --- Modals: Tile legend & Example prompts ---
const TILE_SECTIONS = [
  {
    title: "Modifiable items & objects",
    items: [
      ["MM", "enemy / monster"],
      ["KK", "key"],
      ["BP", "block"],
      ["BV", "pot / vase"],
      ["BU", "bush"],
      ["BC", "crystal"],
      ["#P", "pillar / stone pillar"],
      ["#S", "statue"],
      ["#F", "torch"],
      ["#X", "chest"],
      ["DK", "locked door"],
      [".O", "doorway"],
      ["ES", "stairs"],
      ["ED", "entrance"],
    ],
  },
  {
    title: "Modifiable terrain & regions",
    items: [
      [".F", "floor"],
      [".G", "tall grass"],
      [".S", "shallow water"],
      [".T", "steps"],
      ["~W", "water"],
      ["~L", "lava"],
      ["~H", "pit / hole"],
      ["=B", "bridge"],
    ],
  },
  {
    title: "Fixed landmarks (reference in instructions)",
    items: [
      ["#W", "wall"],
      ["#C", "cliff"],
      ["#T", "tree"],
      ["#H", "building"],
      ["#U", "cabinet"],
      ["#R", "boulder"],
    ],
  },
];

const EXAMPLE_GROUPS = [
  {
    title: "Remove",
    items: [
      "Remove all the enemies",
      "Get rid of the leftmost bush",
      "Remove a statue",
      "Remove the keys",
    ],
  },
  {
    title: "Add",
    items: [
      "Add a key",
      "Make a pit in the top-right corner",
      "Add a pit next to the stairs",
      "Place two pots next to the bottom wall",
      "Add a block next to the wall",
      "Put a chest in the middle of the room",
    ],
  },
  {
    title: "Replace & Fill",
    items: [
      "Replace the water with floor",
      "Replace the floor with lava",
      "Fill all the pits",
      "Turn all the vases into blocks",
      "Replace the tall grass with floor",
    ],
  },
  {
    title: "Move",
    items: [
      "Move one of the monsters next to the right wall",
      "Shift the key near the pit",
      "Shift the bush next to the bottom wall",
    ],
  },
  {
    title: "Doors & Terrain",
    items: [
      "Lock the doorway",
      "Unlock every locked door",
      "Dig a 2x2 pit in the top-left corner",
      "Extend the water to the left",
    ],
  },
  {
    title: "Compound (2 actions)",
    items: [
      "Remove all the enemies and replace the floor with lava",
      "Get rid of every bush and place a key in the middle of the room",
      "Remove one of the monsters, then replace the water with floor",
      "Fill the hole, then put a key next to the top wall",
    ],
  },
];

function drawSpriteCanvas(canvas, tile, code) {
  const ctx = canvas.getContext("2d");
  const img = ctx.createImageData(CELL, CELL);
  const col = COLORI[code[0]] || [255, 0, 255];
  for (let p = 0, q = 0; p < CELL * CELL; p++) {
    if (tile) {
      img.data[q++] = tile[p * 3]; img.data[q++] = tile[p * 3 + 1]; img.data[q++] = tile[p * 3 + 2];
    } else {
      img.data[q++] = col[0]; img.data[q++] = col[1]; img.data[q++] = col[2];
    }
    img.data[q++] = 255;
  }
  ctx.putImageData(img, 0, 0);
}

function buildLegend() {
  const box = $("legend-content");
  box.innerHTML = "";
  const rm = rooms ? rooms[+$("room").value || 0] : null;
  for (const sec of TILE_SECTIONS) {
    const h = document.createElement("h3");
    h.textContent = sec.title;
    box.appendChild(h);
    const grid = document.createElement("div");
    grid.className = "tile-grid";
    for (const [code, name] of sec.items) {
      const card = document.createElement("div");
      card.className = "tile-card";
      const cv = document.createElement("canvas");
      cv.width = CELL; cv.height = CELL;
      const tile = rm ? libTile(rm.gfx_group, rm.biome, code) : null;
      drawSpriteCanvas(cv, tile, code);
      const txt = document.createElement("div");
      txt.innerHTML = `<div class="tile-name">${name}</div><div class="tile-code">${code}</div>`;
      card.append(cv, txt);
      grid.appendChild(card);
    }
    box.appendChild(grid);
  }
}

function buildExamples() {
  const box = $("examples-content");
  box.innerHTML = "";
  for (const grp of EXAMPLE_GROUPS) {
    const h = document.createElement("h3");
    h.textContent = grp.title;
    box.appendChild(h);
    const ul = document.createElement("ul");
    ul.className = "ex-list";
    for (const phrase of grp.items) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ex-btn";
      btn.textContent = phrase;
      btn.onclick = () => {
        $("text").value = phrase;
        if (navigator.clipboard) navigator.clipboard.writeText(phrase).catch(() => {});
        closeModals();
        if ($("free").checked) {
          $("text").focus();
        } else {
          status(`Copied: "${phrase}" (enable Free-text instruction to run it).`);
        }
      };
      li.appendChild(btn);
      ul.appendChild(li);
    }
    box.appendChild(ul);
  }
}

function openModal(id) { $(id).classList.remove("hidden"); }
function closeModals() {
  for (const el of document.querySelectorAll(".modal-backdrop")) el.classList.add("hidden");
}

$("open-legend").onclick = () => { buildLegend(); openModal("modal-legend"); };
$("open-examples").onclick = () => { buildExamples(); openModal("modal-examples"); };
for (const el of document.querySelectorAll(".modal-backdrop")) {
  el.addEventListener("click", (e) => {
    if (e.target === el || e.target.closest("[data-close]")) closeModals();
  });
}
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModals(); });
