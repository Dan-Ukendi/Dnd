// The player's map (`battle/_stage.html`): the box one moves and zooms the map in, and its pictures.
//
// The poll replaces `#battle-view` only: the box, the canvas and the two pictures stay. The picture is
// made by the server for what the character sees. An answer that needs another picture waits for it
// (`STAGE.wait` at most): tokens and ground then change in the same frame, the new picture fading in
// over the old one, so nothing out of sight ever shows in between.

const STAGE = {
  columns: 11, // squares across a phone when the page opens
  wide: 640, // from this width of the box on, the page opens on the whole map
  square: 72, // pixels of a square at the closest
  tap: 8, // a finger that moved less than this only tapped
  step: 1.5, // of the zoom buttons
  wait: 1500, // an answer of the server waits this long at most for its picture
  fade: 250, // of a picture over the one before (`stage-fade` in battle.css)
  retry: 3000, // before a picture that failed is asked for again
  tries: 3, // failures before the token layer is asked for again and the retries slow down
  slow: 15000,
};
// `x`, `y`, `zoom`: where the canvas stands in the box (1 = the map as wide as the box). `width`,
// `height`, `whole`: the box and the view at the last drawing. `back`: the view « Whole Map » returns to.
const stageView = { x: 0, y: 0, zoom: 1, width: 0, height: 0, whole: false, back: null, ground: "", own: "" };
// Addresses of pictures. `shown`: on screen. `wanted`: asked for by the token layer of the page.
// `loading`: being downloaded, one at a time (`tried`, `tries`: the last one asked for and how often it
// failed). `ready`: decoded in the second <img>, not shown yet. `busy`: the second <img> is on screen
// until the first has taken its picture over. `known`: the tokens drawn with the picture shown.
const stagePicture = { shown: "", wanted: "", loading: "", ready: "", tried: "", tries: 0, busy: false, timer: 0, known: new Set() };
// `pending`: an answer of the server held back until its picture is in. `incoming`: what the swap
// under way brings. `missed`: an answer of the poll was dropped under a finger.
const stageSwap = { pending: null, incoming: null, missed: false };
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
    next: stage.querySelector("[data-battle-next]"),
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
  Object.assign(stageView, { width: sizes.width, height: sizes.height, whole });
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
  const { box, image, next, cols, rows } = parts;
  box.style.setProperty("--stage-ratio", String(cols / rows));
  [image, next].forEach((picture) => {
    picture.width = cols * 64;
    picture.height = rows * 64;
  });
  const sizes = stageSizes(parts);
  if (!sizes) {
    return;
  }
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

// --- The pictures --------------------------------------------------------------------------------
//
// Two <img> one over the other. The first (`image`) is the picture at rest. The second (`next`) is
// the only loader: a new picture is downloaded and decoded in it unseen, fades in over the first,
// and the first then takes it over (from the cache), which frees the second for the next one.

// Nothing shown and nothing on its way: the dark box.
function resetPictures({ stage, image, next }) {
  window.clearTimeout(stagePicture.timer);
  Object.assign(stagePicture, { shown: "", wanted: "", loading: "", ready: "", tried: "", tries: 0, busy: false, known: new Set() });
  stage.classList.add("is-dark");
  image.classList.add("is-blank");
  image.classList.remove("is-fading");
  next.classList.remove("is-shown", "is-fading");
  next.removeAttribute("src");
}

// Only when a picture is late (`STAGE.wait`): the tokens that come into sight wait for their ground.
function hideArrivingTokens({ grid }) {
  grid?.querySelectorAll("[data-battle-token]").forEach((token) => {
    const known = token.hasAttribute("data-self") || stagePicture.known.has(token.dataset.battleToken);
    token.classList.toggle("is-arriving", !known);
  });
}

// The tokens of the picture now on screen; with `fade` a newcomer comes in as the picture does.
function revealTokens({ stage, grid }, fade = false) {
  stage.classList.remove("is-dark");
  const tokens = Array.from(grid?.querySelectorAll("[data-battle-token]") ?? []);
  tokens.forEach((token) => {
    const known = token.hasAttribute("data-self") || stagePicture.known.has(token.dataset.battleToken);
    if (fade && !known) {
      token.classList.add("is-entering");
    }
    token.classList.remove("is-arriving");
  });
  stagePicture.known = new Set(tokens.map((token) => token.dataset.battleToken));
}

// The picture the page needs next: the one of the answer held back, else the one of its token layer.
function neededPicture() {
  return stageSwap.pending?.incoming.url || stagePicture.wanted;
}

// Makes sure the needed picture is on its way, and that no other one is still being downloaded.
function fetchPicture() {
  const url = neededPicture();
  const parts = stageParts();
  if (!url || !parts || stagePicture.busy || url === stagePicture.loading || url === stagePicture.ready) {
    return;
  }
  window.clearTimeout(stagePicture.timer);
  if (url === stagePicture.shown) {
    if (stagePicture.loading || stagePicture.ready) {
      Object.assign(stagePicture, { loading: "", ready: "" });
      parts.next.removeAttribute("src"); // gives the download up
    }
    return;
  }
  if (url !== stagePicture.tried) {
    Object.assign(stagePicture, { tried: url, tries: 0 });
  }
  Object.assign(stagePicture, { loading: url, ready: "" });
  // Whatever it was downloading is given up: a browser goes on with the old download when only
  // the address changes, hence the empty <img> first.
  parts.next.removeAttribute("src");
  parts.next.src = url;
  parts.next.decode().then(() => pictureLoaded(url), () => pictureFailed(url));
}

function pictureLoaded(url) {
  if (stagePicture.loading !== url) {
    return; // given up for another one
  }
  Object.assign(stagePicture, { loading: "", ready: url, tries: 0 });
  const parts = stageParts();
  if (stageSwap.pending?.incoming.url === url) {
    commitSwap(); // tokens and picture in the same frame
  } else if (parts && stagePicture.wanted === url) {
    showPicture(parts, true); // the answer could not wait: its picture follows
  } else {
    fetchPicture(); // something else is wanted by now
  }
}

// A few tries, then the token layer is asked for again (the address is out of date when the
// character was moved meanwhile) and the tries go on slowly: the site may be unreachable. « See as »
// has no poll: its page is loaded again, once (`?again=1`; its « Refresh » link starts afresh).
function pictureFailed(url) {
  if (stagePicture.loading !== url) {
    return;
  }
  stagePicture.loading = "";
  stagePicture.tries += 1;
  const view = document.getElementById("battle-view");
  if (view && stagePicture.tries === STAGE.tries) {
    if (view.hasAttribute("hx-get")) {
      htmx.trigger(view, "stage-free");
    } else if (!window.location.search.includes("again=1")) {
      window.location.replace(`${window.location.pathname}?again=1`);
      return;
    }
  }
  window.clearTimeout(stagePicture.timer);
  stagePicture.timer = window.setTimeout(fetchPicture, stagePicture.tries < STAGE.tries ? STAGE.retry : STAGE.slow);
}

// The picture decoded in the second <img> comes over the one shown. Never the two fading at once:
// the old one stays whole under it, so the map never dips towards black.
function showPicture(parts, fade) {
  const { next } = parts;
  const url = stagePicture.ready;
  Object.assign(stagePicture, { shown: url, ready: "", busy: true });
  next.classList.remove("is-fading");
  if (fade) {
    next.getBoundingClientRect(); // the animation starts again
    next.classList.add("is-fading");
  }
  next.classList.add("is-shown");
  revealTokens(parts, fade);
  window.setTimeout(() => takePictureOver(url), STAGE.fade + 50); // a timer: no `animationend` to rely on
}

// The first <img> takes the picture now shown by the second, which is hidden only once it is in.
function takePictureOver(url) {
  const parts = stageParts();
  const live = () => stagePicture.busy && stagePicture.shown === url;
  if (!parts || !live()) {
    return; // the map was reset meanwhile
  }
  const { image, next } = parts;
  const done = () => {
    if (live()) {
      image.classList.remove("is-blank", "is-fading");
      next.classList.remove("is-shown", "is-fading");
      stagePicture.busy = false;
      fetchPicture();
    }
  };
  const again = () => {
    if (image.complete && image.naturalWidth > 0) {
      done();
    } else {
      window.setTimeout(() => takePictureOver(url), STAGE.retry);
    }
  };
  // Also when it holds this address but could not load it: the same address is asked for again.
  if (image.getAttribute("src") !== url || (image.complete && image.naturalWidth === 0)) {
    image.src = url;
  }
  image.decode().then(done, again);
}

// The picture the page itself came with: its own <img> holds it or is downloading it, so no second
// request. Shown at once when it is there before anything was painted, else it fades in.
function adoptPicture({ image }, url) {
  Object.assign(stagePicture, { loading: url, tried: url, tries: 0 });
  const done = (fade) => {
    const parts = stageParts();
    if (!parts || stagePicture.loading !== url) {
      return;
    }
    Object.assign(stagePicture, { loading: "", shown: url });
    image.classList.toggle("is-fading", fade);
    image.classList.remove("is-blank");
    if (stagePicture.wanted === url) {
      revealTokens(parts);
    } else {
      parts.stage.classList.remove("is-dark");
    }
    fetchPicture();
  };
  if (image.complete && image.naturalWidth > 0) {
    done(performance.getEntriesByType("paint").length > 0);
  } else {
    image.decode().then(() => done(true), () => pictureFailed(url));
  }
}

function refreshStage() {
  const parts = stageParts();
  if (!parts) {
    return;
  }
  const { stage, view, own, image } = parts;
  const url = view.dataset.picture || "";
  stage.hidden = !url;
  if (!url) {
    dropPendingSwap();
    Object.assign(stageView, { ground: "", own: "" });
    resetPictures(parts);
    return;
  }
  const stands = `${own?.dataset.col},${own?.dataset.row}`;
  if (view.dataset.ground !== stageView.ground) {
    if (url !== stagePicture.shown) {
      resetPictures(parts); // the first map, or another one: never the old picture under it
    }
    stageView.ground = view.dataset.ground;
    frameStage(parts);
  } else if (stands !== stageView.own) {
    followOwn(parts);
  }
  stageView.own = stands;
  stagePicture.wanted = url;
  if (url === stagePicture.shown) {
    revealTokens(parts);
    fetchPicture();
    return;
  }
  if (url === stagePicture.ready) {
    showPicture(parts, true);
    return;
  }
  hideArrivingTokens(parts);
  const untouched = !stagePicture.shown && !stagePicture.loading && !stagePicture.busy && stagePicture.tried !== url;
  if (untouched && image.getAttribute("src") === url) {
    adoptPicture(parts, url);
  } else {
    fetchPicture();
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

function stageBusy() {
  return stageGesture.pointers.size > 0 || stageGesture.pressed;
}

// Nothing is under a finger any more: the answer of the poll dropped meanwhile is asked for again.
function releaseStage() {
  const view = document.getElementById("battle-view");
  if (view && stageSwap.missed && !stageBusy()) {
    stageSwap.missed = false;
    htmx.trigger(view, "stage-free");
  }
}

document.addEventListener("pointerdown", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (event.isPrimary) {
    stageGesture.pointers.clear(); // a finger whose lift was never told is forgotten here
  }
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
  if (stageGesture.pointers.delete(event.pointerId)) {
    if (stageGesture.pointers.size > 0) {
      startGestureLeg(); // the finger that stays goes on moving the map
    } else if (event.type === "pointerup" && !stageGesture.moved) {
      tapPlayerMap(stageGesture.touched, event.clientX, event.clientY);
    }
  }
  releaseStage();
}

// The browser does not always tell that a finger lifted (a system gesture, another application
// coming over the page): every way it has of saying so ends the gesture, without a tap.
function forgetStagePointers() {
  stageGesture.pointers.clear();
  stageGesture.pressed = false;
  releaseStage();
}

document.addEventListener("pointerup", endStagePointer);
document.addEventListener("pointercancel", endStagePointer);
document.addEventListener("lostpointercapture", (event) => {
  if (stageGesture.pointers.delete(event.pointerId)) {
    if (stageGesture.pointers.size > 0) {
      startGestureLeg();
    }
    releaseStage();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    forgetStagePointers();
  }
});
window.addEventListener("blur", forgetStagePointers);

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

// --- Answers of the server -----------------------------------------------------------------------

// `aria-busy` on the move bar while an answer waits: « Move Here » is drawn as not ready.
function holdSwap(pending) {
  window.clearTimeout(stageSwap.pending?.timer);
  stageSwap.pending = pending;
  const bar = document.querySelector("[data-battle-move-bar]");
  if (pending) {
    bar?.setAttribute("aria-busy", "true");
  } else {
    bar?.removeAttribute("aria-busy");
  }
}

function dropPendingSwap() {
  holdSwap(null);
}

// The picture and the map of the token layer an answer brings (read apart, nothing is drawn).
function incomingView(html) {
  const view = new DOMParser().parseFromString(String(html), "text/html").getElementById("battle-view");
  return view ? { url: view.dataset.picture || "", ground: view.dataset.ground || "" } : null;
}

// The answer held back goes in now, as htmx would have done it (the status out of band too).
function commitSwap() {
  const { pending } = stageSwap;
  const target = document.getElementById("battle-view");
  dropPendingSwap();
  if (!pending || !target) {
    return;
  }
  if (pending.poll && stageBusy()) {
    stageSwap.missed = true; // a finger came down meanwhile: asked for again when it lifts
    return;
  }
  stageSwap.incoming = pending.incoming;
  const { detail } = pending;
  detail.target = target;
  const options = { eventInfo: detail };
  if (detail.elt instanceof Element && detail.elt.isConnected) {
    options.contextElement = detail.elt;
  }
  const spec = { swapStyle: "outerHTML", swapDelay: 0, settleDelay: htmx.config.defaultSettleDelay };
  htmx.swap(target, detail.serverResponse, spec, options);
}

// An answer for `#battle-view`. The poll never replaces anything under a finger: it is asked for
// again when the finger lifts. An answer that needs another picture than the one shown waits for
// it, so that the figure and the dark change together; a newer answer takes its place.
document.addEventListener("htmx:beforeSwap", (event) => {
  const { detail } = event;
  if (detail.target?.id !== "battle-view") {
    return;
  }
  const poll = detail.requestConfig?.verb === "get";
  if (poll && stageBusy()) {
    stageSwap.missed = stageSwap.missed || detail.shouldSwap;
    detail.shouldSwap = false;
    return;
  }
  const before = stageSwap.pending;
  if (detail.xhr?.status === 204) {
    // Nothing changed for the page as it is: what was held back is out of date.
    dropPendingSwap();
    if (before) {
      fetchPicture();
    }
    return;
  }
  if (!detail.shouldSwap) {
    return;
  }
  dropPendingSwap();
  const incoming = incomingView(detail.serverResponse);
  stageSwap.incoming = incoming;
  const { shown, ready } = stagePicture;
  if (!incoming || !incoming.url || !shown || incoming.url === shown || incoming.url === ready) {
    return; // nothing to wait for: htmx swaps it now
  }
  detail.shouldSwap = false;
  const now = performance.now();
  const deadline = before?.incoming.url === incoming.url ? before.deadline : now + STAGE.wait;
  const timer = window.setTimeout(commitSwap, Math.max(0, deadline - now));
  holdSwap({ detail, incoming, poll, deadline, timer });
  fetchPicture();
});

// While an answer waits for its picture the page shows the state before it: a move made from that
// state would be refused, so « Move Here » sends nothing for that moment.
document.addEventListener("htmx:beforeRequest", (event) => {
  if (stageSwap.pending && event.detail.elt?.id === "battle-move") {
    event.preventDefault();
  }
});

// At once, before anything is painted: the new tokens on their squares, and the picture they
// waited for. The attributes of `#battle-view` itself are the new ones only once htmx has settled
// it, hence `incoming`.
document.addEventListener("htmx:afterSwap", (event) => {
  const parts = event.detail.target?.id === "battle-view" ? stageParts() : null;
  if (!parts?.grid) {
    return;
  }
  placeBattleTokens(parts.canvas);
  const { incoming } = stageSwap;
  if (incoming && incoming.url === stagePicture.shown) {
    return;
  }
  if (incoming && incoming.url === stagePicture.ready) {
    showPicture(parts, true);
    return;
  }
  if (incoming && incoming.ground !== stageView.ground) {
    resetPictures(parts); // another map and its picture is late: the dark, never the old map
  }
  hideArrivingTokens(parts);
});
document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail.target?.id === "battle-view") {
    stageSwap.incoming = null;
    refreshStage();
  }
});

// The box changed width (a turned phone, a window): the squares keep their size on the screen and
// the middle of the view its place. Another height alone moves nothing.
window.addEventListener("resize", () => {
  const parts = stageParts();
  const sizes = parts ? stageSizes(parts) : null;
  if (!sizes) {
    return;
  }
  const { width, height, zoom, whole } = stageView;
  if (width && sizes.width !== width) {
    const square = (width / parts.cols) * zoom;
    const middle = { x: (width / 2 - stageView.x) / square, y: (height / 2 - stageView.y) / square };
    const wished = whole ? sizes.least : square / sizes.cell;
    stageView.back = null;
    stageView.zoom = Math.max(sizes.least, Math.min(sizes.most, wished));
    stageView.x = sizes.width / 2 - middle.x * sizes.cell * stageView.zoom;
    stageView.y = sizes.height / 2 - middle.y * sizes.cell * stageView.zoom;
  }
  placeStage(parts);
});

refreshStage();
