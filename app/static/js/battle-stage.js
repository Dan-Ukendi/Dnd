// The player's map (`battle/_stage.html`): the box one moves and zooms the map in, and its picture.
//
// The poll replaces `#battle-view` only: the box, the canvas and the picture stay, and a swap waits
// for the end of a gesture. The picture is made by the server for what the character sees; the old
// one stays until the new one is ready, so nothing out of sight ever shows in between.

const STAGE = {
  columns: 11, // squares across a phone when the page opens
  wide: 640, // from this width of the box on, the page opens on the whole map
  square: 72, // pixels of a square at the closest
  tap: 8, // a finger that moved less than this only tapped
  step: 1.5, // of the zoom buttons
  retry: 3000, // before a picture that failed is asked for again
};
// `x`, `y`, `zoom`: where the canvas stands in the box (1 = the map as wide as the box). `back`: the
// view « Whole Map » returns to. `shown` / `wanted`: addresses of pictures; `known`: the tokens drawn
// with the one shown.
const stageView = { x: 0, y: 0, zoom: 1, width: 0, back: null, ground: "", own: "" };
const stagePicture = { shown: "", wanted: "", known: new Set() };
const stageGesture = { pointers: new Map(), moved: false, touched: null, from: null, pressed: false };

function stageParts() {
  const stage = document.querySelector("[data-battle-stage]");
  const view = document.getElementById("battle-view");
  if (!stage || !view) {
    return null;
  }
  const grid = view.querySelector("[data-battle-grid]");
  return {
    stage,
    view,
    grid,
    box: stage.querySelector("[data-stage-box]"),
    canvas: stage.querySelector("[data-stage-canvas]"),
    image: stage.querySelector("[data-battle-picture]"),
    own: grid ? grid.querySelector("[data-self]") : null,
    cols: grid ? Number(grid.dataset.cols) : 0,
    rows: grid ? Number(grid.dataset.rows) : 0,
  };
}

// --- Where the map stands ------------------------------------------------------------------------

// Sizes in the box's pixels; null while the box is not on screen.
function stageSizes({ box, cols, rows }) {
  const width = box.clientWidth;
  const height = box.clientHeight;
  if (!width || !height || !cols) {
    return null;
  }
  const cell = width / cols;
  const least = Math.min(1, height / (cell * rows));
  return { width, height, cell, rows, least, most: Math.max(least, STAGE.square / cell) };
}

function placeStage(parts, { glide = false } = {}) {
  const sizes = stageSizes(parts);
  if (!sizes) {
    return;
  }
  stageView.zoom = Math.max(sizes.least, Math.min(sizes.most, stageView.zoom));
  const { zoom } = stageView;
  const across = sizes.width * zoom;
  const down = sizes.cell * sizes.rows * zoom;
  const head = 1.2 * sizes.cell * zoom; // a figure of the first row rises over the map
  const fit = (value, size, room, before) =>
    size <= room + 0.5 ? (room - size) / 2 : Math.max(room - size, Math.min(before, value));
  stageView.x = fit(stageView.x, across, sizes.width, 0);
  stageView.y = fit(stageView.y, down, sizes.height, head);
  parts.canvas.classList.toggle("is-gliding", glide);
  parts.canvas.style.transform = `translate(${stageView.x}px, ${stageView.y}px) scale(${zoom})`;
  parts.canvas.style.setProperty("--stage-zoom", String(zoom));
  const whole = zoom <= sizes.least * 1.001;
  parts.stage.querySelector("[data-stage-whole]").setAttribute("aria-pressed", String(whole));
  parts.stage.querySelector('[data-stage-zoom="-1"]').disabled = whole;
  parts.stage.querySelector('[data-stage-zoom="1"]').disabled = zoom >= sizes.most * 0.999;
}

// Another zoom; the point (x, y) of the box keeps showing the same place.
function zoomStage(parts, zoom, x, y, options) {
  const sizes = stageSizes(parts);
  if (!sizes) {
    return;
  }
  const next = Math.max(sizes.least, Math.min(sizes.most, zoom));
  stageView.x = x - ((x - stageView.x) * next) / stageView.zoom;
  stageView.y = y - ((y - stageView.y) * next) / stageView.zoom;
  stageView.zoom = next;
  placeStage(parts, options);
}

function ownPoint({ own }, sizes) {
  const { col, row } = tokenCell(own);
  const half = tokenSquares(own) / 2;
  return { x: (col + half) * sizes.cell, y: (row + half) * sizes.cell };
}

function centreOnOwn(parts, options) {
  const sizes = stageSizes(parts);
  if (!sizes || !parts.own) {
    return;
  }
  const point = ownPoint(parts, sizes);
  stageView.x = sizes.width / 2 - point.x * stageView.zoom;
  stageView.y = sizes.height / 2 - point.y * stageView.zoom;
  placeStage(parts, options);
}

function nearZoom(sizes) {
  return Math.min(sizes.most, sizes.width / (STAGE.columns * sizes.cell));
}

// The first view: the squares around the own token on a phone, the whole map on a wide screen.
function frameStage(parts) {
  const { box, image, cols, rows } = parts;
  box.style.setProperty("--stage-ratio", String(cols / rows));
  image.width = cols * 64;
  image.height = rows * 64;
  const sizes = stageSizes(parts);
  if (!sizes) {
    return;
  }
  stageView.width = sizes.width;
  stageView.back = null;
  stageView.zoom = sizes.width < STAGE.wide ? nearZoom(sizes) : sizes.least;
  centreOnOwn(parts);
  placeBattleTokens(parts.canvas);
}

// The own token went to another square: the view follows only when it comes near the edge.
function followOwn(parts) {
  const sizes = stageSizes(parts);
  if (!sizes || !parts.own) {
    return;
  }
  const point = ownPoint(parts, sizes);
  const margin = 2 * sizes.cell * stageView.zoom;
  const x = stageView.x + point.x * stageView.zoom;
  const y = stageView.y + point.y * stageView.zoom;
  if (x < margin || y < margin || x > sizes.width - margin || y > sizes.height - margin) {
    centreOnOwn(parts, { glide: true });
  }
}

// --- The picture ---------------------------------------------------------------------------------

// Tokens that come into sight wait for the picture of the ground they stand on.
function hideArrivingTokens({ grid }) {
  grid?.querySelectorAll("[data-battle-token]").forEach((token) => {
    const known = token.hasAttribute("data-self") || stagePicture.known.has(token.dataset.battleToken);
    token.classList.toggle("is-arriving", !known);
  });
}

function revealTokens({ stage, grid }) {
  stage.classList.remove("is-dark");
  const tokens = Array.from(grid?.querySelectorAll("[data-battle-token]") ?? []);
  stagePicture.known = new Set(tokens.map((token) => token.dataset.battleToken));
  tokens.forEach((token) => token.classList.remove("is-arriving"));
}

async function loadStagePicture(url) {
  const next = new Image();
  next.src = url;
  try {
    await next.decode();
    const parts = stageParts();
    if (parts && stagePicture.wanted === url) {
      parts.image.src = url;
      await parts.image.decode(); // ready already: no blank in between
      if (stagePicture.wanted === url) {
        stagePicture.shown = url;
        revealTokens(stageParts());
      }
    }
  } catch (error) {
    // The character moved again (the next poll brings another address), or the site was slow.
    window.setTimeout(() => {
      if (stagePicture.wanted === url && stagePicture.shown !== url) {
        loadStagePicture(url);
      }
    }, STAGE.retry);
  }
}

function refreshStage() {
  const parts = stageParts();
  if (!parts) {
    return;
  }
  const { stage, view, own } = parts;
  const url = view.dataset.picture || "";
  stage.hidden = !url;
  if (!url) {
    Object.assign(stageView, { ground: "", own: "" });
    Object.assign(stagePicture, { shown: "", wanted: "", known: new Set() });
    return;
  }
  const stands = `${own?.dataset.col},${own?.dataset.row}`;
  if (view.dataset.ground !== stageView.ground) {
    // The first map, or another one: never the old picture under it.
    stage.classList.add("is-dark");
    Object.assign(stagePicture, { shown: "", wanted: "", known: new Set() });
    stageView.ground = view.dataset.ground;
    frameStage(parts);
  } else if (stands !== stageView.own) {
    followOwn(parts);
  }
  stageView.own = stands;
  if (url === stagePicture.shown) {
    stagePicture.wanted = url;
    revealTokens(parts);
    return;
  }
  hideArrivingTokens(parts);
  if (url !== stagePicture.wanted) {
    stagePicture.wanted = url;
    loadStagePicture(url);
  }
}

// --- Fingers, mouse and buttons ------------------------------------------------------------------

function boxPoint(box, event) {
  const rect = box.getBoundingClientRect();
  return { x: event.clientX - rect.left - box.clientLeft, y: event.clientY - rect.top - box.clientTop };
}

// One finger: the point under it. Two: the point between them, and how far apart they are.
function gestureNow() {
  const [first, second] = Array.from(stageGesture.pointers.values());
  return second
    ? { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2, apart: Math.hypot(first.x - second.x, first.y - second.y) }
    : { ...first, apart: 0 };
}

function startGestureLeg() {
  stageGesture.from = { ...gestureNow(), view: { x: stageView.x, y: stageView.y, zoom: stageView.zoom } };
}

document.addEventListener("pointerdown", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  stageGesture.pressed = Boolean(target?.closest("[data-battle-status]"));
  const box = target ? target.closest("[data-stage-box]") : null;
  if (!box || event.button !== 0 || stageGesture.pointers.size > 1) {
    return;
  }
  event.preventDefault();
  // The box keeps the gesture even when the token under the finger is replaced.
  box.setPointerCapture(event.pointerId);
  if (stageGesture.pointers.size === 0) {
    stageGesture.moved = false;
    stageGesture.touched = target;
  } else {
    stageGesture.moved = true;
  }
  stageGesture.pointers.set(event.pointerId, boxPoint(box, event));
  startGestureLeg();
});

document.addEventListener("pointermove", (event) => {
  const parts = stageGesture.pointers.has(event.pointerId) ? stageParts() : null;
  if (!parts) {
    return;
  }
  stageGesture.pointers.set(event.pointerId, boxPoint(parts.box, event));
  const now = gestureNow();
  const { from } = stageGesture;
  if (!stageGesture.moved && Math.hypot(now.x - from.x, now.y - from.y) < STAGE.tap) {
    return;
  }
  stageGesture.moved = true;
  stageView.back = null;
  const sizes = stageSizes(parts);
  const wished = from.apart ? (from.view.zoom * now.apart) / from.apart : from.view.zoom;
  stageView.zoom = sizes ? Math.max(sizes.least, Math.min(sizes.most, wished)) : wished;
  const grown = stageView.zoom / from.view.zoom;
  stageView.x = now.x - (from.x - from.view.x) * grown;
  stageView.y = now.y - (from.y - from.view.y) * grown;
  placeStage(parts);
});

function endStagePointer(event) {
  stageGesture.pressed = false;
  if (!stageGesture.pointers.delete(event.pointerId)) {
    return;
  }
  if (stageGesture.pointers.size > 0) {
    startGestureLeg(); // the finger that stays goes on moving the map
  } else if (event.type === "pointerup" && !stageGesture.moved) {
    tapPlayerMap(stageGesture.touched, event.clientX, event.clientY);
  }
}

document.addEventListener("pointerup", endStagePointer);
document.addEventListener("pointercancel", endStagePointer);

document.addEventListener("wheel", (event) => {
  const box = event.target instanceof Element ? event.target.closest("[data-stage-box]") : null;
  const parts = box ? stageParts() : null;
  const sizes = parts ? stageSizes(parts) : null;
  if (!sizes || (event.deltaY > 0 && stageView.zoom <= sizes.least * 1.001)) {
    return; // the whole map shows: the page scrolls
  }
  event.preventDefault();
  stageView.back = null;
  const { x, y } = boxPoint(box, event);
  const pixels = event.deltaMode === 1 ? event.deltaY * 16 : event.deltaY;
  zoomStage(parts, stageView.zoom * Math.exp(-pixels * 0.002), x, y);
}, { passive: false });

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-battle-stage] button") : null;
  const parts = button ? stageParts() : null;
  const sizes = parts ? stageSizes(parts) : null;
  if (!sizes) {
    return;
  }
  const glide = { glide: true };
  if (button.dataset.stageZoom) {
    stageView.back = null;
    const factor = button.dataset.stageZoom === "1" ? STAGE.step : 1 / STAGE.step;
    zoomStage(parts, stageView.zoom * factor, sizes.width / 2, sizes.height / 2, glide);
  } else if (button.matches("[data-stage-whole]")) {
    if (stageView.zoom > sizes.least * 1.001) {
      const { x, y, zoom } = stageView;
      stageView.zoom = sizes.least;
      placeStage(parts, glide);
      stageView.back = { x, y, zoom };
    } else if (stageView.back) {
      Object.assign(stageView, stageView.back, { back: null });
      placeStage(parts, glide);
    } else {
      stageView.zoom = nearZoom(sizes);
      centreOnOwn(parts, glide);
    }
  } else if (button.matches("[data-stage-find]")) {
    stageView.back = null;
    stageView.zoom = Math.max(stageView.zoom, nearZoom(sizes));
    centreOnOwn(parts, glide);
  }
});

// The poll never replaces anything under a finger: it brings the same change 3 seconds later.
document.addEventListener("htmx:beforeSwap", (event) => {
  const { target, requestConfig } = event.detail;
  const busy = stageGesture.pointers.size > 0 || stageGesture.pressed;
  if (target?.id === "battle-view" && busy && requestConfig?.verb === "get") {
    event.detail.shouldSwap = false;
  }
});

// At once, before anything is painted: the new tokens on their squares, the newcomers unseen. The
// attributes of `#battle-view` itself are the new ones only once htmx has settled it.
document.addEventListener("htmx:afterSwap", (event) => {
  const parts = event.detail.target?.id === "battle-view" ? stageParts() : null;
  if (parts?.grid) {
    placeBattleTokens(parts.canvas);
    hideArrivingTokens(parts);
  }
});
document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target?.id === "battle-view") {
    refreshStage();
  }
});

// The box changed width (a turned phone): the same zoom on the own token.
window.addEventListener("resize", () => {
  const parts = stageParts();
  const sizes = parts ? stageSizes(parts) : null;
  if (sizes && sizes.width !== stageView.width) {
    frameStage(parts);
  } else if (sizes) {
    placeStage(parts);
  }
});

refreshStage();
