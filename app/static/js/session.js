// The player's Session pages: accordions, bottom sheets, press and hold, toast, play forms.

// Exclusive accordions (Jets tab): opening one ability closes the others, also on browsers that
// ignore the `name` attribute of <details>.
document.addEventListener(
  "toggle",
  (event) => {
    const details = event.target;
    if (!(details instanceof HTMLDetailsElement) || !details.open || !details.dataset.exclusive) {
      return;
    }
    const group = CSS.escape(details.dataset.exclusive);
    document.querySelectorAll(`details[data-exclusive="${group}"][open]`).forEach((other) => {
      if (other !== details) {
        other.open = false;
      }
    });
  },
  true,
);

// Player Session mode: old hash links, bottom sheets, status toast with Undo, pending play forms,
// Short Rest line, cast options, roll finder and action filter. Players roll physical dice: nothing
// here rolls.

const PLAYER_HASHES = {
  stats: "/joueur/fiche",
  jets: "/joueur/jets",
  rolls: "/joueur/jets",
  actions: "/joueur/actions",
  inventaire: "/joueur/fiche#inventaire",
  inventory: "/joueur/fiche#inventaire",
  relations: "/joueur/profil/relations",
  relationships: "/joueur/profil/relations",
  histoire: "/joueur/profil/histoire",
  story: "/joueur/profil/histoire",
  evenements: "/joueur/profil/histoire#evenements",
};
const SAVE_FAILED = "Could not save. Check your connection and try again.";
const TOAST_DELAY = 6000;

function redirectPlayerHash() {
  if (!document.body.classList.contains("player")) {
    return;
  }
  const key = window.location.hash.slice(1);
  if (!key || tabFromHash() || document.getElementById(key)) {
    return;
  }
  let target = PLAYER_HASHES[key];
  if (!target && /^evenement-\d+$/.test(key)) {
    target = `/joueur/profil/histoire#${key}`;
  }
  if (!target) {
    return;
  }
  const url = new URL(target, window.location.origin);
  if (url.pathname === window.location.pathname && !url.hash) {
    history.replaceState(null, "", window.location.pathname + window.location.search);
    return;
  }
  window.location.replace(url.href);
}

redirectPlayerHash();
window.addEventListener("hashchange", redirectPlayerHash);

// Bottom sheets are non-modal dialogs: the bottom bar stays visible and usable above them.
let sheetOpener = null;

function sheetBackdrop() {
  let backdrop = document.querySelector("[data-sheet-backdrop]");
  if (!backdrop) {
    backdrop = document.createElement("div");
    backdrop.className = "sheet-backdrop";
    backdrop.dataset.sheetBackdrop = "";
    backdrop.hidden = true;
    document.body.appendChild(backdrop);
  }
  return backdrop;
}

function closeSheets() {
  const open = document.querySelectorAll("dialog.sheet[open]");
  open.forEach((dialog) => dialog.close());
  sheetBackdrop().hidden = true;
  document.body.classList.remove("has-sheet");
  if (open.length && sheetOpener && document.contains(sheetOpener)) {
    sheetOpener.focus({ preventScroll: true });
  }
  sheetOpener = null;
}

function openSheet(dialog, opener) {
  closeSheets();
  if (dialog.parentElement !== document.body) {
    document.body.appendChild(dialog);
  }
  sheetOpener = opener;
  sheetBackdrop().hidden = false;
  document.body.classList.add("has-sheet");
  dialog.show();
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  const opener = target.closest("[data-sheet-open]");
  if (opener) {
    const dialog = document.getElementById(opener.dataset.sheetOpen);
    if (dialog instanceof HTMLDialogElement) {
      event.preventDefault();
      openSheet(dialog, opener);
    }
    return;
  }
  if (
    target.closest("[data-sheet-close]") ||
    target.closest("[data-sheet-backdrop]") ||
    target.closest(".bottom-nav__item")
  ) {
    closeSheets();
  }
});

// DM rules search (header field): the answer is swapped into the « Rules Search » sheet, which
// then opens over the page the DM is on.
document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail && event.detail.target;
  if (!(target instanceof Element) || target.id !== "rules-sheet-body") {
    return;
  }
  const dialog = document.getElementById("rules-sheet");
  if (dialog instanceof HTMLDialogElement) {
    openSheet(dialog, document.getElementById("rules-quick-q"));
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.querySelector("dialog.sheet[open]")) {
    closeSheets();
  }
});

// Actions strip: press and hold a chip (about half a second) to read its description. The hold is
// cancelled by a move or a scroll, and the click that follows a hold is swallowed. The context menu
// (long press on some phones, right click, keyboard menu key) opens the description too.
const HOLD_DELAY = 500;
const HOLD_SLOP = 10;
let holdTimer = null;
let holdStart = null;
let holdFired = false;

function cancelHold() {
  window.clearTimeout(holdTimer);
  holdTimer = null;
  holdStart = null;
}

function openHeldSheet(chip) {
  const dialog = document.getElementById(chip.dataset.holdSheet);
  if (dialog instanceof HTMLDialogElement) {
    openSheet(dialog, chip);
  }
}

document.addEventListener("pointerdown", (event) => {
  const chip = event.target instanceof Element ? event.target.closest("[data-hold-sheet]") : null;
  cancelHold();
  holdFired = false;
  if (!chip || (event.pointerType === "mouse" && event.button !== 0)) {
    return;
  }
  holdStart = { x: event.clientX, y: event.clientY };
  holdTimer = window.setTimeout(() => {
    holdFired = true;
    cancelHold();
    openHeldSheet(chip);
  }, HOLD_DELAY);
});

document.addEventListener("pointermove", (event) => {
  if (
    holdStart &&
    Math.hypot(event.clientX - holdStart.x, event.clientY - holdStart.y) > HOLD_SLOP
  ) {
    cancelHold();
  }
});

["pointerup", "pointercancel", "pointerleave"].forEach((name) => {
  document.addEventListener(name, cancelHold);
});
window.addEventListener("scroll", cancelHold, { passive: true, capture: true });

document.addEventListener("contextmenu", (event) => {
  const chip = event.target instanceof Element ? event.target.closest("[data-hold-sheet]") : null;
  if (chip) {
    event.preventDefault();
    cancelHold();
    holdFired = true;
    openHeldSheet(chip);
  }
});

document.addEventListener(
  "click",
  (event) => {
    const chip = event.target instanceof Element ? event.target.closest("[data-hold-sheet]") : null;
    if (!chip) {
      return;
    }
    if (holdFired) {
      holdFired = false;
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (chip.dataset.emptyToast) {
      event.preventDefault();
      event.stopPropagation();
      showToast({ text: chip.dataset.emptyToast, kind: "error" });
    }
  },
  true,
);

let toastTimer = null;

function hideToast() {
  const panel = document.querySelector("[data-toast-panel]");
  if (panel) {
    panel.hidden = true;
  }
  window.clearTimeout(toastTimer);
}

function showToast(detail) {
  const panel = document.querySelector("[data-toast-panel]");
  if (!panel) {
    return;
  }
  const message = panel.querySelector("[data-toast-message]");
  const undo = panel.querySelector("[data-toast-undo]");
  message.textContent = [detail.text || "", ...(detail.details || [])].join(" ");
  panel.classList.toggle("toast__panel--error", detail.kind === "error");
  if (detail.undo && detail.undo.url) {
    undo.hidden = false;
    undo.disabled = false;
    undo.dataset.url = detail.undo.url;
    undo.dataset.amount = String(detail.undo.amount || 1);
  } else {
    undo.hidden = true;
    delete undo.dataset.url;
  }
  panel.hidden = false;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(hideToast, TOAST_DELAY);
  if (detail.close && detail.kind !== "error") {
    closeSheets();
  }
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  if (target.closest("[data-toast-close]")) {
    hideToast();
    return;
  }
  const undo = target.closest("[data-toast-undo]");
  if (undo && undo.dataset.url && window.htmx) {
    window.clearTimeout(toastTimer);
    window.htmx.ajax("POST", undo.dataset.url, {
      source: undo,
      swap: "none",
      values: { amount: undo.dataset.amount || "1", csrf_token: csrfToken() },
    });
  }
});

function playElement(event) {
  const elt = event.detail && event.detail.elt;
  if (!(elt instanceof Element)) {
    return null;
  }
  return elt.closest("[data-play-form], [data-toast-undo]");
}

document.addEventListener("htmx:beforeRequest", (event) => {
  const form = playElement(event);
  if (!form) {
    return;
  }
  form.classList.add("is-pending");
  form.setAttribute("aria-busy", "true");
  const buttons = form.matches("button") ? [form] : Array.from(form.querySelectorAll("button"));
  buttons.forEach((button) => {
    if (!button.disabled) {
      button.disabled = true;
      button.dataset.pending = "1";
    }
  });
});

document.addEventListener("htmx:afterRequest", (event) => {
  const form = playElement(event);
  if (!form) {
    return;
  }
  form.classList.remove("is-pending");
  form.removeAttribute("aria-busy");
  const buttons = form.matches("button") ? [form] : Array.from(form.querySelectorAll("button"));
  buttons.forEach((button) => {
    if (button.dataset.pending) {
      button.disabled = false;
      delete button.dataset.pending;
    }
  });
  if (form.matches("[data-toast-undo]") && event.detail.successful) {
    form.hidden = true;
  }
  if (!event.detail.successful && document.body.classList.contains("player")) {
    showToast({ text: SAVE_FAILED, kind: "error" });
  }
});

document.addEventListener("htmx:timeout", (event) => {
  if (playElement(event) && document.body.classList.contains("player")) {
    showToast({ text: SAVE_FAILED, kind: "error" });
  }
});

function updateRestLine(input) {
  const form = input.closest("[data-short-rest]");
  if (!form) {
    return;
  }
  const line = form.querySelector("[data-rest-roll]");
  const expression = form.querySelector("[data-rest-expression]");
  const regained = form.querySelector('input[name="regained"]');
  const count = Number.parseInt(input.value, 10) || 0;
  const die = form.dataset.hitDie;
  const bonus = (Number.parseInt(form.dataset.bonus, 10) || 0) * count;
  if (line && expression && die && count > 0) {
    const sign = bonus < 0 ? " \u2212 " : " + ";
    expression.textContent = `${count}d${die}${bonus ? sign + Math.abs(bonus) : ""}`;
    line.hidden = false;
  } else if (line) {
    line.hidden = true;
  }
  if (regained) {
    regained.required = count > 0;
  }
}

function updateCastButton(radio) {
  const form = radio.closest("form");
  const submit = form ? form.querySelector("[data-cast-submit]") : null;
  if (submit && radio.dataset.castButton) {
    submit.textContent = radio.dataset.castButton;
    submit.disabled = false;
  }
}

function filterRolls(input) {
  const finder = input.closest("[data-finder]");
  if (!finder) {
    return;
  }
  const query = input.value.trim().toLowerCase();
  const list = finder.querySelector("[data-finder-results]");
  const empty = finder.querySelector("[data-finder-empty]");
  let shown = 0;
  list.querySelectorAll("[data-finder-name]").forEach((row) => {
    const match = query === "" || row.dataset.finderName.includes(query);
    row.hidden = !match;
    shown += match ? 1 : 0;
  });
  list.hidden = shown === 0;
  empty.hidden = shown > 0;
}

document.addEventListener("input", (event) => {
  const target = event.target;
  if (!(target instanceof HTMLInputElement)) {
    return;
  }
  if (target.matches("[data-rest-dice]")) {
    updateRestLine(target);
  } else if (target.matches("[data-finder-input]")) {
    filterRolls(target);
  }
});

document.addEventListener("change", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.matches("[data-cast-button]")) {
    updateCastButton(target);
  }
});

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const chip = target ? target.closest("[data-action-filter] [data-filter]") : null;
  if (!chip) {
    return;
  }
  const group = chip.closest("[data-action-filter]");
  group.querySelectorAll("[data-filter]").forEach((item) => {
    item.setAttribute("aria-pressed", String(item === chip));
  });
  const board = document.querySelector("[data-action-board]");
  if (board) {
    const filtered = chip.dataset.filter !== "all";
    const wasFiltered = Boolean(board.dataset.filter) && board.dataset.filter !== "all";
    board.dataset.filter = chip.dataset.filter;
    // A filter shows every matching tile: the spell sub-groups open, and get their state back after.
    board.querySelectorAll("details[data-subgroup]").forEach((details) => {
      if (filtered && !wasFiltered) {
        details.dataset.wasOpen = String(details.open);
      }
      if (filtered) {
        details.open = true;
      } else if (details.dataset.wasOpen) {
        details.open = details.dataset.wasOpen === "true";
        delete details.dataset.wasOpen;
      }
    });
  }
});

