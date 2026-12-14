// Scene Images: the scene form, place search, the TV Display, voice dictation.

// Scene Images (DM): form helpers, the Remote's spotlight, and the full-screen Display.

// A form marked data-once is sent once: a second tap cannot buy a second image.
document.addEventListener("submit", (event) => {
  const form = event.target instanceof HTMLFormElement ? event.target : null;
  if (!form || !form.matches("[data-once]") || event.defaultPrevented) {
    return;
  }
  if (form.classList.contains("is-pending")) {
    event.preventDefault();
    return;
  }
  form.classList.add("is-pending");
  window.setTimeout(() => {
    onceButtons(form).forEach((button) => {
      button.disabled = true;
    });
  }, 0);
});

// The submit buttons of a form: those inside it and those bound to it from elsewhere (`form=`).
function onceButtons(form) {
  const inside = Array.from(form.querySelectorAll("button[type='submit']"));
  const bound = form.id
    ? Array.from(document.querySelectorAll(`button[type='submit'][form="${CSS.escape(form.id)}"]`))
    : [];
  return inside.concat(bound.filter((button) => !inside.includes(button)));
}

// Back from the page cache: give the buttons back.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) {
    return;
  }
  document.querySelectorAll("form.is-pending[data-once]").forEach((form) => {
    form.classList.remove("is-pending");
    onceButtons(form).forEach((button) => {
      button.disabled = false;
    });
  });
});

// Ctrl + Enter (or Cmd + Enter) in the scene form generates: the Generate button only, never
// another submit button that happens to sit in the form.
document.addEventListener("keydown", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const form = target ? target.closest("[data-scene-form]") : null;
  if (!form || event.key !== "Enter" || !(event.ctrlKey || event.metaKey)) {
    return;
  }
  const button = form.querySelector("[data-generate]");
  if (button && !button.disabled) {
    event.preventDefault();
    form.requestSubmit(button);
  }
});

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  // « None » / « Defaults » above the list of people usually present.
  const shortcut = target.closest("[data-pick-all]");
  if (shortcut) {
    const group = shortcut.closest("[data-picks]");
    if (group) {
      group.querySelectorAll("input[data-pick]").forEach((box) => {
        box.checked = shortcut.dataset.pickAll === "default" && box.dataset.default === "1";
      });
    }
    return;
  }
  // Remote: the point tapped on the picture becomes the spotlight of the Display.
  const picture = target.closest("[data-spotlight]");
  if (picture) {
    const form = picture.closest("form");
    const box = picture.getBoundingClientRect();
    const pointed = event.clientX || event.clientY;
    const x = pointed && box.width ? ((event.clientX - box.left) / box.width) * 100 : 50;
    const y = pointed && box.height ? ((event.clientY - box.top) / box.height) * 100 : 50;
    const clamp = (value) => String(Math.round(Math.min(Math.max(value, 0), 100)));
    if (form) {
      form.querySelector("[data-spotlight-x]").value = clamp(x);
      form.querySelector("[data-spotlight-y]").value = clamp(y);
    }
  }
});

function placeSpotlightDots(root = document) {
  root.querySelectorAll("[data-spotlight][data-focus]").forEach((picture) => {
    const match = /^(\d{1,3}),(\d{1,3})$/.exec(picture.dataset.focus || "");
    if (match) {
      picture.style.setProperty("--dot-x", `${match[1]}%`);
      picture.style.setProperty("--dot-y", `${match[2]}%`);
    }
  });
}

placeSpotlightDots();
document.addEventListener("htmx:afterSwap", () => placeSpotlightDots());

// Scene desk, « Add NPC » / « Add Monster ». Opening one focuses its search field and closes the
// other; Enter adds the first result, the arrows walk the list, Escape folds it; once something
// is added the field is emptied and keeps the focus for the next one.
document.addEventListener(
  "toggle",
  (event) => {
    const box = event.target instanceof Element ? event.target : null;
    if (!box || !box.matches("[data-extra-add-box]") || !box.open) {
      return;
    }
    document.querySelectorAll("[data-extra-add-box][open]").forEach((other) => {
      if (other !== box) {
        other.open = false;
      }
    });
    const field = box.querySelector("[data-extra-search]");
    if (field) {
      field.focus();
    }
  },
  true,
);

document.addEventListener("keydown", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const box = target ? target.closest("[data-extra-add-box]") : null;
  if (!box || event.ctrlKey || event.metaKey || event.altKey) {
    return;
  }
  const field = box.querySelector("[data-extra-search]");
  const results = Array.from(box.querySelectorAll(".desk-result"));
  if (event.key === "Escape") {
    box.open = false;
    box.querySelector("summary").focus();
    return;
  }
  if (target === field && event.key === "Enter") {
    event.preventDefault();
    if (results.length) {
      results[0].click();
    }
    return;
  }
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
    return;
  }
  if (!results.length) {
    return;
  }
  event.preventDefault();
  const at = results.indexOf(target);
  const next = event.key === "ArrowDown" ? at + 1 : at - 1;
  if (next < 0) {
    field.focus();
  } else {
    results[Math.min(next, results.length - 1)].focus();
  }
});

// Already added: no second row. The row is ticked again and its count (or note) takes the focus.
document.addEventListener("htmx:beforeRequest", (event) => {
  const button = event.target instanceof Element ? event.target.closest("[data-extra-add]") : null;
  const row = button ? document.getElementById(button.dataset.extraAdd) : null;
  if (!row) {
    return;
  }
  event.preventDefault();
  const box = row.querySelector("input[type='checkbox']");
  if (box) {
    box.checked = true;
  }
  const next = row.querySelector(".desk-extra__count, .desk-extra__note");
  if (next) {
    next.focus();
    next.select();
  }
  const results = button.closest(".desk-results");
  if (results) {
    results.replaceChildren();
  }
  document.querySelectorAll("[data-extra-search]").forEach((field) => {
    field.value = "";
  });
});

document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail && event.detail.target;
  if (target instanceof Element && target.id === "scene-extras") {
    document.querySelectorAll("[data-extra-search]").forEach((field) => {
      field.value = "";
    });
    const open = document.querySelector("[data-extra-add-box][open] [data-extra-search]");
    if (open) {
      open.focus();
    }
  }
});

// Folds that start closed but hold values (scene desk « Other caption », « Right now »): the
// summary's `[data-fold-value]` says what is set inside (« · set », « · Wounded, note »), since a
// value hidden in a closed fold still goes into the paid generation. Ticked boxes give their
// label; a filled text field gives its `data-fold-name`. The server writes the first state.
function foldValue(details) {
  const parts = [];
  details.querySelectorAll("input").forEach((input) => {
    if (input.type === "checkbox" && input.checked) {
      const text = input.closest("label")?.textContent.trim();
      if (text) {
        parts.push(text);
      }
    } else if (input.dataset.foldName && input.value.trim()) {
      parts.push(input.dataset.foldName);
    }
  });
  return parts.length ? ` · ${parts.join(", ")}` : "";
}

["input", "change"].forEach((type) => {
  document.addEventListener(type, (event) => {
    const details = event.target instanceof Element ? event.target.closest("details[data-fold-summary]") : null;
    const value = details ? details.querySelector(":scope > summary [data-fold-value]") : null;
    if (value) {
      value.textContent = foldValue(details);
    }
  });
});

// Scenes home: Enter in the search field opens the first place found, once the results on the
// page are those of what is typed (else it waits for them). Type, Enter, type the message,
// Ctrl + Enter: a scene without the mouse.
(function initPlaceSearch() {
  let waiting = false;
  const first = (field) => {
    const places = document.getElementById("scene-places");
    if (!places || (places.dataset.q || "") !== field.value.trim()) {
      return null;
    }
    return places.querySelector(field.dataset.firstResult);
  };
  // Only the place asked for (`?dans=`) is scrolled into view inside the tree's own box (the
  // page itself does not move); the current place alone never moves anything (every node
  // starts closed, DM rule 2026-12-05). Runs at load and after a swap of `#scene-places` only
  // (see the afterSettle listener below), never on a timer.
  const showSelected = () => {
    const node = document.querySelector("#scene-places .place-tree__node--selected");
    const body = node ? node.closest(".place-tree__body") : null;
    const row = node ? node.querySelector(":scope > summary") || node : null;
    // A row inside a folded branch has no box: never move the tree for it.
    if (!row || !body || !row.getClientRects().length) {
      return;
    }
    if (body.scrollHeight <= body.clientHeight) {
      // Phones: the tree flows in the page (no box of its own): bring the page to it.
      row.scrollIntoView({ block: "center" });
      return;
    }
    const top = row.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop;
    if (top < body.scrollTop || top + row.offsetHeight > body.scrollTop + body.clientHeight) {
      body.scrollTop = Math.max(0, top - body.clientHeight / 3);
    }
  };
  showSelected();
  document.addEventListener("keydown", (event) => {
    const field = event.target instanceof HTMLInputElement ? event.target : null;
    if (!field || !field.matches("[data-first-result]")) {
      return;
    }
    if (event.key !== "Enter") {
      waiting = false;
      return;
    }
    if (!field.value.trim()) {
      return;
    }
    const link = first(field);
    if (link) {
      event.preventDefault();
      window.location.assign(link.href);
      return;
    }
    const places = document.getElementById("scene-places");
    if (places && (places.dataset.q || "") !== field.value.trim()) {
      // The results of these words are on their way.
      event.preventDefault();
      waiting = true;
    }
  });
  // Only a swap of the places themselves (search, « Show all places ») may move the tree or
  // touch the search field: the strip and the other polls settle every few seconds, and the
  // DM may be scrolling the tree right then (2026-12-05: it snapped back every 5 s).
  document.addEventListener("htmx:afterSettle", (event) => {
    const swapped = event.detail && event.detail.target;
    if (!(swapped instanceof Element) || swapped.id !== "scene-places") {
      return;
    }
    const field = document.querySelector("[data-first-result]");
    const shown = document.getElementById("scene-places");
    showSelected();
    if (field && shown && !shown.dataset.q && field.value && field !== document.activeElement) {
      // The tree is back (« Show all places »): no stale words left.
      field.value = "";
    }
    if (!waiting || !field) {
      return;
    }
    const link = first(field);
    if (link) {
      waiting = false;
      window.location.assign(link.href);
    }
  });
})();

// Scene Display (DM, full-screen page for a TV): poll the state, preload the next picture, swap
// the stage only when it changes, rotate the slides of the idle gallery and of the journey reel,
// apply curtain / mood filter / spotlight, keep the screen awake, say when the page is cut off.
(function initDisplay() {
  const root = document.querySelector("[data-display]");
  if (!root) {
    return;
  }
  const url = root.dataset.displayUrl || "/mj/display/etat";
  const POLL_MS = 3000;
  const CURSOR_MS = 4000;
  const LOST_AFTER = 10; // failed polls in a row, about 30 seconds
  const LOAD_TIMEOUT_MS = 20000;
  const LEAVE_MS = 5000;
  const lost = root.querySelector("[data-display-lost]");
  let current = (root.querySelector("[data-display-key]") || {}).dataset?.displayKey || "";
  let busy = false;
  let failures = 0;
  let rotation = 0;

  root.style.setProperty("--zoom", root.dataset.zoom || "2.2");

  function applyState(curtain, filter, focus) {
    root.dataset.curtain = curtain === "1" ? "1" : "0";
    root.dataset.filter = filter || "";
    const match = /^(\d{1,3}),(\d{1,3})$/.exec(focus || "");
    if (match) {
      root.style.setProperty("--focus-x", `${match[1]}%`);
      root.style.setProperty("--focus-y", `${match[2]}%`);
    }
    root.dataset.focus = match ? focus : "";
    root.classList.toggle("display--spotlight", Boolean(match));
  }

  function loadImage(src) {
    return new Promise((resolve) => {
      if (!src) {
        resolve();
        return;
      }
      const image = new Image();
      const timer = window.setTimeout(resolve, LOAD_TIMEOUT_MS);
      const done = () => {
        window.clearTimeout(timer);
        resolve();
      };
      image.onload = done;
      image.onerror = done;
      image.src = src;
    });
  }

  // A slide other than the first has no src until it is about to be shown.
  function fill(slide) {
    const src = slide.dataset.src || "";
    return loadImage(src).then(() => {
      slide.querySelectorAll("img:not([src])").forEach((image) => {
        image.setAttribute("src", src);
      });
    });
  }

  function startRotation(stage) {
    window.clearInterval(rotation);
    const slides = stage ? Array.from(stage.querySelectorAll("[data-slide]")) : [];
    const seconds = stage ? Number(stage.dataset.interval) || 0 : 0;
    if (slides.length < 2 || !seconds) {
      return;
    }
    let index = 0;
    let turning = false;
    fill(slides[1]);
    rotation = window.setInterval(async () => {
      if (document.hidden || turning) {
        return;
      }
      turning = true;
      const next = (index + 1) % slides.length;
      await fill(slides[next]);
      slides[index].classList.remove("is-active");
      slides[next].classList.add("is-active");
      index = next;
      fill(slides[(next + 1) % slides.length]);
      turning = false;
    }, seconds * 1000);
  }

  async function swap(html, key) {
    const holder = document.createElement("div");
    holder.innerHTML = html.trim();
    const next = holder.firstElementChild;
    if (!next) {
      return;
    }
    // The new picture is loaded before it replaces the old stage: never an empty frame.
    const first = next.querySelector(".display__image[src]");
    await loadImage(first ? first.getAttribute("src") : "");
    root.querySelectorAll(".display__stage--leaving").forEach((node) => node.remove());
    const old = root.querySelector(".display__stage");
    if (old) {
      old.after(next);
      old.classList.add("display__stage--leaving");
      const wait = next.classList.contains("display__stage--cut") ? 0 : LEAVE_MS;
      window.setTimeout(() => old.remove(), wait);
    } else {
      root.prepend(next);
    }
    current = key;
    startRotation(next);
  }

  function fail() {
    failures += 1;
    if (lost && failures >= LOST_AFTER) {
      lost.hidden = false;
    }
  }

  async function poll() {
    if (busy || document.hidden) {
      return;
    }
    busy = true;
    try {
      const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
      // A logged-out session answers with the login page: no key header.
      const key = response.ok ? response.headers.get("X-Display-Key") : null;
      if (!key) {
        fail();
        return;
      }
      failures = 0;
      if (lost) {
        lost.hidden = true;
      }
      applyState(
        response.headers.get("X-Display-Curtain"),
        response.headers.get("X-Display-Filter"),
        response.headers.get("X-Display-Focus"),
      );
      if (key !== current) {
        await swap(await response.text(), key);
      }
    } catch (error) {
      // Offline or asleep: keep the current picture and try again.
      fail();
    } finally {
      busy = false;
    }
  }

  applyState(root.dataset.curtain, root.dataset.filter, root.dataset.focus);
  startRotation(root.querySelector(".display__stage"));
  window.setInterval(poll, POLL_MS);

  // Keep the TV laptop awake while this tab is visible.
  async function keepAwake() {
    try {
      if ("wakeLock" in navigator && !document.hidden) {
        await navigator.wakeLock.request("screen");
      }
    } catch (error) {
      // Refused (battery saver, old browser): nothing to do.
    }
  }
  keepAwake();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      keepAwake();
      poll();
    }
  });

  const button = root.querySelector("[data-display-fullscreen]");
  if (button) {
    button.addEventListener("click", () => {
      if (document.fullscreenElement) {
        document.exitFullscreen();
      } else if (document.documentElement.requestFullscreen) {
        document.documentElement.requestFullscreen().catch(() => {});
      }
    });
    document.addEventListener("fullscreenchange", () => {
      button.hidden = Boolean(document.fullscreenElement);
    });
  }

  let cursorTimer = 0;
  function wake() {
    root.classList.remove("display--quiet");
    window.clearTimeout(cursorTimer);
    cursorTimer = window.setTimeout(() => root.classList.add("display--quiet"), CURSOR_MS);
  }
  document.addEventListener("mousemove", wake);
  document.addEventListener("keydown", wake);
  document.addEventListener("focusin", wake);
  wake();
})();

// Voice dictation (DM scene form): a « Dictate » button next to a text field
// (`button[data-dictate="<field id>"]`, rendered hidden) listens in French through the browser's
// speech recognition and writes what is heard into the field, live. Final results are added to
// the text already there; the words still being recognised show at the end and are replaced,
// never duplicated. A second press, submitting the form or hiding the page stops it. It never
// submits anything: the DM still presses Generate. Browsers without the API show no button.
(() => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const ERRORS = {
    "not-allowed": "Microphone access was refused. Allow it in the browser's site settings.",
    "service-not-allowed": "Speech recognition is not allowed in this browser.",
    "no-speech": "No speech heard. Press Dictate and speak again.",
    network: "Speech recognition needs an internet connection. Type the message instead.",
    "audio-capture": "No microphone found.",
    "language-not-supported": "French speech recognition is not available in this browser.",
  };
  let session = null;

  function reveal(root) {
    if (!Recognition || !root || !root.querySelectorAll) {
      return;
    }
    root.querySelectorAll("button[data-dictate][hidden]").forEach((button) => {
      button.hidden = false;
    });
  }

  function statusOf(button) {
    return document.querySelector(
      `[data-dictate-status="${CSS.escape(button.dataset.dictate || "")}"]`,
    );
  }

  function say(button, text, error) {
    const status = statusOf(button);
    if (!status) {
      return;
    }
    status.textContent = text;
    status.hidden = !text;
    status.classList.toggle("dictate-status--error", Boolean(error));
  }

  function join(...parts) {
    return parts
      .map((part) => part.trim())
      .filter(Boolean)
      .join(" ");
  }

  // The base text (what was there, plus what earlier recognition sessions committed) followed by
  // this session's final results and its interim words.
  function render(current) {
    const field = current.field;
    let dictated = join(current.finals, current.interim);
    if (dictated && (!current.base.trim() || /[.!?…]\s*$/.test(current.base))) {
      dictated = dictated.charAt(0).toUpperCase() + dictated.slice(1);
    }
    const limit = field.maxLength > 0 ? field.maxLength : undefined;
    field.value = join(current.base, dictated).slice(0, limit);
    // The words still being recognised, as written at the end of the field.
    const pending = current.interim.trim();
    current.tail = pending && field.value.endsWith(dictated) ? dictated.slice(-pending.length) : "";
    field.selectionStart = field.selectionEnd = field.value.length;
    field.scrollTop = field.scrollHeight;
  }

  function label(button, listening) {
    const text = button.querySelector("[data-dictate-label]");
    if (text) {
      text.textContent = listening ? "Listening… · Stop" : "Dictate";
    }
    button.classList.toggle("is-listening", listening);
    button.setAttribute("aria-pressed", listening ? "true" : "false");
  }

  function finish(current) {
    if (session !== current) {
      return;
    }
    session = null;
    label(current.button, false);
    current.field.classList.remove("is-dictating");
  }

  function listen(current) {
    const recognition = new Recognition();
    recognition.lang = "fr-FR";
    recognition.interimResults = true;
    recognition.continuous = true;
    current.recognition = recognition;
    current.finals = "";
    current.interim = "";
    current.started = Date.now();
    recognition.onresult = (event) => {
      if (session !== current) {
        return;
      }
      const finals = [];
      const interim = [];
      for (let i = current.skip; i < event.results.length; i += 1) {
        const result = event.results[i];
        (result.isFinal ? finals : interim).push(result[0].transcript);
      }
      current.count = event.results.length;
      current.finalCount = 0;
      for (let i = 0; i < event.results.length && event.results[i].isFinal; i += 1) {
        current.finalCount = i + 1;
      }
      current.finals = finals.join(" ");
      current.interim = interim.join(" ");
      render(current);
    };
    recognition.onerror = (event) => {
      if (session !== current || event.error === "aborted") {
        return;
      }
      current.keepGoing = false;
      say(current.button, ERRORS[event.error] || `Dictation stopped (${event.error}).`, true);
    };
    recognition.onend = () => {
      if (session !== current) {
        return;
      }
      // Phones end a session after each pause: carry on while the DM has not pressed Stop.
      current.base = current.field.value;
      current.skip = 0;
      current.finals = "";
      current.interim = "";
      if (current.keepGoing && Date.now() - current.started > 1000) {
        try {
          listen(current);
          return;
        } catch {
          // Fall through: show the button as stopped.
        }
      }
      finish(current);
    };
    current.skip = 0;
    recognition.start();
  }

  function start(button) {
    const field = document.getElementById(button.dataset.dictate || "");
    if (!field) {
      return;
    }
    const current = { button, field, base: field.value, keepGoing: true, skip: 0 };
    session = current;
    say(button, "", false);
    label(button, true);
    field.classList.add("is-dictating");
    try {
      listen(current);
    } catch {
      say(button, "Dictation could not start in this browser.", true);
      finish(current);
    }
  }

  function stop(abort) {
    const current = session;
    if (!current) {
      return;
    }
    current.keepGoing = false;
    try {
      if (abort) {
        current.recognition.abort();
      } else {
        current.recognition.stop();
      }
    } catch {
      // Already stopped.
    }
    if (abort) {
      finish(current);
    }
  }

  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const button = target ? target.closest("button[data-dictate]") : null;
    if (!button || !Recognition) {
      return;
    }
    event.preventDefault();
    if (session && session.button === button) {
      label(button, false);
      stop(false);
      return;
    }
    stop(true);
    start(button);
  });

  // The DM fixes a word while it listens: keep the edit, the next results go after it.
  document.addEventListener("input", (event) => {
    const current = session;
    if (!current || event.target !== current.field || !event.isTrusted) {
      return;
    }
    let value = current.field.value;
    if (current.tail && value.endsWith(current.tail)) {
      // Those words are still to come as results: do not keep them twice.
      value = value.slice(0, -current.tail.length);
    }
    current.base = value;
    current.tail = "";
    current.skip = current.finalCount || 0;
    current.finals = "";
    current.interim = "";
  });

  // Submitting stops listening, so nothing is added after the text was sent.
  document.addEventListener(
    "submit",
    (event) => {
      const form = event.target instanceof HTMLFormElement ? event.target : null;
      if (session && form && form.contains(session.field)) {
        stop(true);
      }
    },
    true,
  );

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stop(true);
    }
  });
  window.addEventListener("pagehide", () => stop(true));

  document.addEventListener("htmx:afterSettle", (event) => {
    reveal(event.target instanceof Element ? event.target : null);
    if (session && !session.field.isConnected) {
      stop(true);
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => reveal(document));
  } else {
    reveal(document);
  }
})();
