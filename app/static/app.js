if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  });
}

document.addEventListener("focusin", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.classList.contains("copy-field")) {
    target.select();
  }
});

const desktop = window.matchMedia("(min-width: 64rem)");

function syncPanels(root = document) {
  root.querySelectorAll("details[data-responsive-panel]").forEach((panel) => {
    panel.open = desktop.matches;
  });
}

syncPanels();
desktop.addEventListener("change", () => syncPanels());

document.addEventListener("click", (event) => {
  const summary = event.target instanceof Element ? event.target.closest("summary") : null;
  if (summary && desktop.matches && summary.parentElement?.hasAttribute("data-responsive-panel")) {
    event.preventDefault();
  }
});

function markScrollableTables(root = document) {
  root.querySelectorAll(".table-scroll").forEach((wrapper) => {
    if (wrapper.scrollWidth > wrapper.clientWidth + 1) {
      wrapper.tabIndex = 0;
      wrapper.setAttribute("role", "region");
      wrapper.setAttribute("aria-label", "Scrollable table");
    } else {
      wrapper.removeAttribute("tabindex");
      wrapper.removeAttribute("role");
      wrapper.removeAttribute("aria-label");
    }
  });
}

markScrollableTables();
window.addEventListener("resize", () => markScrollableTables());

function openViewer(dialog) {
  const image = dialog.querySelector("img[data-src]");
  if (image && !image.getAttribute("src")) {
    image.src = image.dataset.src;
  }
  dialog.classList.remove("is-zoomed");
  dialog.querySelectorAll("[data-viewer-zoom]").forEach((button) => button.setAttribute("aria-pressed", "false"));
  dialog.showModal();
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  const opener = target.closest("[data-viewer-open]");
  if (opener) {
    const dialog = document.getElementById(opener.getAttribute("data-viewer-open"));
    if (dialog instanceof HTMLDialogElement && typeof dialog.showModal === "function") {
      event.preventDefault();
      openViewer(dialog);
    }
    return;
  }
  const dialog = target.closest("dialog.viewer");
  if (!(dialog instanceof HTMLDialogElement)) {
    return;
  }
  if (target.closest("[data-viewer-close]") || target === dialog) {
    dialog.close();
    return;
  }
  const zoom = target.closest("[data-viewer-zoom]");
  if (zoom) {
    const zoomed = dialog.classList.toggle("is-zoomed");
    zoom.setAttribute("aria-pressed", String(zoomed));
  }
});

function ownTabs(container) {
  const list = container.querySelector(":scope > .tabs__list");
  return list ? Array.from(list.querySelectorAll(':scope > [role="tab"]')) : [];
}

function selectTab(container, tab, focus) {
  ownTabs(container).forEach((item) => {
    const active = item === tab;
    item.setAttribute("aria-selected", String(active));
    item.tabIndex = active ? 0 : -1;
    const panel = document.getElementById(item.getAttribute("aria-controls"));
    if (panel) {
      panel.hidden = !active;
    }
  });
  const list = tab.parentElement;
  if (list) {
    const tabBox = tab.getBoundingClientRect();
    const listBox = list.getBoundingClientRect();
    if (tabBox.left < listBox.left) {
      list.scrollLeft -= listBox.left - tabBox.left + 16;
    } else if (tabBox.right > listBox.right) {
      list.scrollLeft += tabBox.right - listBox.right + 24;
    }
  }
  if (focus) {
    tab.focus();
  }
}

function revealTab(tab) {
  let current = tab;
  while (current) {
    const container = current.closest("[data-tabs]");
    if (!container) {
      return;
    }
    selectTab(container, current, false);
    const panel = container.closest('[role="tabpanel"]');
    current = panel ? document.querySelector(`[role="tab"][aria-controls="${CSS.escape(panel.id)}"]`) : null;
  }
}

function tabFromHash() {
  const key = window.location.hash.slice(1);
  return key ? document.querySelector(`[data-tabs] [role="tab"][data-tab="${CSS.escape(key)}"]`) : null;
}

function initTabs(root = document) {
  root.querySelectorAll("[data-tabs]").forEach(initTabContainer);
}

function initTabContainer(container) {
  const tabs = ownTabs(container);
  if (!tabs.length || container.dataset.tabsReady) {
    return;
  }
  container.dataset.tabsReady = "true";
  container.classList.add("tabs--ready");
  selectTab(container, tabs[0], false);
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      selectTab(container, tab, false);
      history.replaceState(null, "", `#${tab.dataset.tab}`);
    });
  });
  container.querySelector(":scope > .tabs__list").addEventListener("keydown", (event) => {
    const index = tabs.indexOf(document.activeElement);
    if (index < 0) {
      return;
    }
    const moves = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 };
    if (!(event.key in moves)) {
      return;
    }
    event.preventDefault();
    const next = tabs[(moves[event.key] + tabs.length) % tabs.length];
    selectTab(container, next, true);
    history.replaceState(null, "", `#${next.dataset.tab}`);
  });
}

initTabs();

function revealHashTarget() {
  const tab = tabFromHash();
  if (tab) {
    revealTab(tab);
    return;
  }
  const key = window.location.hash.slice(1);
  const target = key ? document.getElementById(key) : null;
  const panel = target ? target.closest('[role="tabpanel"]') : null;
  const owner = panel ? document.querySelector(`[data-tabs] [role="tab"][aria-controls="${CSS.escape(panel.id)}"]`) : null;
  if (!owner) {
    return;
  }
  revealTab(owner);
  if (target instanceof HTMLDetailsElement) {
    target.open = true;
  }
  target.scrollIntoView({ block: "start" });
}

revealHashTarget();
window.addEventListener("hashchange", revealHashTarget);

function visibleTreeItems(tree) {
  return Array.from(tree.querySelectorAll('[role="treeitem"]')).filter((item) => {
    let parent = item.parentElement ? item.parentElement.closest('[role="treeitem"]') : null;
    while (parent && tree.contains(parent)) {
      if (parent.getAttribute("aria-expanded") === "false") {
        return false;
      }
      parent = parent.parentElement ? parent.parentElement.closest('[role="treeitem"]') : null;
    }
    return true;
  });
}

function setTreeItemExpanded(item, expanded) {
  if (!item.hasAttribute("aria-expanded")) {
    return;
  }
  item.setAttribute("aria-expanded", String(expanded));
  const panel = item.querySelector(":scope > .tree__panel");
  if (panel) {
    panel.inert = !expanded;
  }
}

function focusTreeItem(tree, item) {
  tree.querySelectorAll('[role="treeitem"]').forEach((other) => {
    other.tabIndex = other === item ? 0 : -1;
  });
  item.focus();
}

function initTree(tree) {
  if (tree.dataset.ready) {
    return;
  }
  tree.dataset.ready = "true";
  const items = Array.from(tree.querySelectorAll('[role="treeitem"]'));
  if (!items.length) {
    return;
  }
  items.forEach((item, index) => {
    item.tabIndex = index === 0 ? 0 : -1;
  });
  tree.querySelectorAll("a").forEach((link) => {
    link.tabIndex = -1;
  });
  tree.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const item = target ? target.closest('[role="treeitem"]') : null;
    if (!item || !tree.contains(item) || target.closest("a")) {
      return;
    }
    if (!target.closest(".tree__row")) {
      return;
    }
    focusTreeItem(tree, item);
    if (item.hasAttribute("aria-expanded")) {
      setTreeItemExpanded(item, item.getAttribute("aria-expanded") !== "true");
    }
  });
  tree.addEventListener("keydown", (event) => {
    const item = document.activeElement instanceof Element ? document.activeElement.closest('[role="treeitem"]') : null;
    if (!item || !tree.contains(item) || event.altKey || event.ctrlKey || event.metaKey) {
      return;
    }
    const visible = visibleTreeItems(tree);
    const index = visible.indexOf(item);
    const expanded = item.getAttribute("aria-expanded");
    const parent = item.parentElement ? item.parentElement.closest('[role="treeitem"]') : null;
    let next = null;
    switch (event.key) {
      case "ArrowDown":
        next = visible[index + 1];
        break;
      case "ArrowUp":
        next = visible[index - 1];
        break;
      case "Home":
        next = visible[0];
        break;
      case "End":
        next = visible[visible.length - 1];
        break;
      case "ArrowRight":
        if (expanded === "false") {
          setTreeItemExpanded(item, true);
        } else if (expanded === "true") {
          next = item.querySelector('[role="group"] > [role="treeitem"]');
        }
        break;
      case "ArrowLeft":
        if (expanded === "true") {
          setTreeItemExpanded(item, false);
        } else if (parent && tree.contains(parent)) {
          next = parent;
        }
        break;
      case "Enter":
        if (item.dataset.href) {
          window.location.assign(item.dataset.href);
        } else if (expanded !== null) {
          setTreeItemExpanded(item, expanded !== "true");
        }
        break;
      case " ":
        if (expanded !== null) {
          setTreeItemExpanded(item, expanded !== "true");
        }
        break;
      case "*": {
        const group = item.parentElement;
        if (group) {
          Array.from(group.children).forEach((sibling) => setTreeItemExpanded(sibling, true));
        }
        break;
      }
      default:
        return;
    }
    event.preventDefault();
    if (next) {
      focusTreeItem(tree, next);
    }
  });
}

function initStructures(root = document) {
  root.querySelectorAll("[data-tree]").forEach(initTree);
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  const treeButton = target.closest("[data-tree-all]");
  if (treeButton) {
    const expanded = treeButton.getAttribute("data-tree-all") === "expand";
    (treeButton.getAttribute("aria-controls") || "").split(/\s+/).forEach((id) => {
      const tree = id ? document.getElementById(id) : null;
      if (tree) {
        tree.querySelectorAll('[role="treeitem"][aria-expanded]').forEach((item) => setTreeItemExpanded(item, expanded));
        const focused = tree.querySelector('[role="treeitem"][tabindex="0"]');
        if (focused && !visibleTreeItems(tree).includes(focused)) {
          tree.querySelectorAll('[role="treeitem"]').forEach((item, index) => {
            item.tabIndex = index === 0 ? 0 : -1;
          });
        }
      }
    });
    return;
  }
  const disclosureButton = target.closest("[data-disclosure-all]");
  if (disclosureButton) {
    const open = disclosureButton.getAttribute("data-disclosure-all") === "open";
    const container = document.getElementById(disclosureButton.getAttribute("aria-controls") || "");
    if (container) {
      container.querySelectorAll("details").forEach((details) => {
        details.open = open;
      });
    }
  }
});

initStructures();

document.addEventListener("submit", (event) => {
  const message = event.target.dataset ? event.target.dataset.confirm : undefined;
  if (message && !window.confirm(message)) {
    event.preventDefault();
  }
});

const HEX_COLOR = /^#[0-9a-f]{6}$/i;
const GEOMETRY = { x: "--x", w: "--w", lane: "--lane", ranges: "--range-lanes", lanes: "--point-lanes" };

function applyGeometry(root = document) {
  const scope = root instanceof Element || root instanceof Document ? root : document;
  const nodes = scope.querySelectorAll("[data-x], [data-w], [data-lane], [data-ranges], [data-lanes], [data-color]");
  const targets = scope instanceof Element ? [scope, ...nodes] : nodes;
  targets.forEach((node) => {
    Object.entries(GEOMETRY).forEach(([key, property]) => {
      const raw = node.dataset[key];
      if (raw === undefined) {
        return;
      }
      const value = Number.parseFloat(raw);
      if (Number.isFinite(value)) {
        node.style.setProperty(property, key === "x" || key === "w" ? `${value}px` : String(value));
      }
    });
    const color = node.dataset.color;
    if (color && HEX_COLOR.test(color)) {
      node.style.setProperty("--era", color);
    }
  });
}

const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function scrollFriseTo(viewport, x, center) {
  const left = center ? x - viewport.clientWidth / 2 : x - 16;
  viewport.scrollTo({ left: Math.max(0, left), behavior: prefersReducedMotion.matches ? "auto" : "smooth" });
}

function initFrise(root = document) {
  root.querySelectorAll("[data-frise]").forEach((frise) => {
    const viewport = frise.querySelector("[data-frise-viewport]");
    if (!viewport || frise.dataset.ready) {
      return;
    }
    frise.dataset.ready = "true";
    const selected = viewport.querySelector(".is-selected[data-x]");
    if (selected) {
      viewport.scrollLeft = Math.max(0, Number.parseFloat(selected.dataset.x) - viewport.clientWidth / 2);
    } else if (frise.hasAttribute("data-filtered")) {
      const positions = Array.from(viewport.querySelectorAll("[data-frise-marker]"), (marker) => Number.parseFloat(marker.dataset.x));
      if (positions.length) {
        viewport.scrollLeft = Math.max(0, Math.min(...positions) - 48);
      }
    }
    frise.addEventListener("click", (event) => {
      const target = event.target instanceof Element ? event.target : null;
      if (!target) {
        return;
      }
      const jump = target.closest("[data-frise-jump]");
      if (jump) {
        const band = document.getElementById(jump.getAttribute("data-frise-jump"));
        if (band) {
          event.preventDefault();
          scrollFriseTo(viewport, Number.parseFloat(band.dataset.x || "0"), false);
        }
        return;
      }
      const arrow = target.closest("[data-frise-scroll]");
      if (arrow) {
        const direction = Number.parseInt(arrow.getAttribute("data-frise-scroll"), 10);
        viewport.scrollBy({ left: direction * viewport.clientWidth * 0.75, behavior: prefersReducedMotion.matches ? "auto" : "smooth" });
        return;
      }
      const marker = target.closest("[data-frise-marker]");
      if (marker) {
        frise.querySelectorAll("[data-frise-marker].is-selected").forEach((item) => item.classList.remove("is-selected"));
        marker.classList.add("is-selected");
      }
    });
  });
}

const filtersDesktop = window.matchMedia("(min-width: 64rem)");

function syncFilterPanels() {
  document.querySelectorAll("details[data-filters-panel]").forEach((panel) => {
    panel.open = filtersDesktop.matches || panel.hasAttribute("data-active");
  });
}

document.addEventListener("click", (event) => {
  const summary = event.target instanceof Element ? event.target.closest("summary") : null;
  if (summary && filtersDesktop.matches && summary.parentElement?.hasAttribute("data-filters-panel")) {
    event.preventDefault();
  }
});
filtersDesktop.addEventListener("change", syncFilterPanels);

function measureHeader() {
  const header = document.querySelector(".site-header");
  if (header) {
    document.documentElement.style.setProperty("--header-offset", `${header.offsetHeight}px`);
  }
}

applyGeometry();
initFrise();
syncFilterPanels();
measureHeader();
window.addEventListener("resize", measureHeader);

function revealCurrentNavLink() {
  const currentNavLink = document.querySelector(".nav a[aria-current]");
  if (currentNavLink && currentNavLink.parentElement) {
    const nav = currentNavLink.parentElement;
    const overflow = currentNavLink.offsetLeft + currentNavLink.offsetWidth - nav.clientWidth;
    if (overflow > 0) {
      nav.scrollLeft = overflow + 24;
    }
  }
}

revealCurrentNavLink();

function initPage() {
  syncPanels();
  markScrollableTables();
  initTabs();
  revealHashTarget();
  initStructures();
  applyGeometry();
  initFrise();
  syncFilterPanels();
  measureHeader();
  revealCurrentNavLink();
}

document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  if (event.detail && event.detail.boosted) {
    hidePreview();
    previewIndexes.clear();
    initPage();
    const main = document.getElementById("contenu");
    if (main) {
      main.tabIndex = -1;
      main.focus({ preventScroll: true });
    }
    return;
  }
  applyGeometry(target);
  initStructures(target);
  if (target.id === "monster-browse") {
    syncFilterPanels();
  }
  if (target.hasAttribute("data-territory")) {
    const heading = target.querySelector("[data-territory-focus]");
    if (heading) {
      heading.focus({ preventScroll: true });
    }
    if (target.getBoundingClientRect().top < 0) {
      target.scrollIntoView({ block: "start", behavior: prefersReducedMotion.matches ? "auto" : "smooth" });
    }
  }
  if (target.id === "chrono-panel") {
    target.classList.remove("chrono-panel--idle");
    const heading = target.querySelector("h2[tabindex]");
    if (heading) {
      heading.focus({ preventScroll: true });
    }
    if (target.getBoundingClientRect().top < 0) {
      target.scrollIntoView({ block: "start", behavior: prefersReducedMotion.matches ? "auto" : "smooth" });
    }
  }
});

document.addEventListener("htmx:historyRestore", () => {
  hidePreview();
  document.querySelectorAll("[data-frise]").forEach((frise) => frise.removeAttribute("data-ready"));
  document.querySelectorAll("[data-tree]").forEach((tree) => tree.removeAttribute("data-ready"));
  document.querySelectorAll("[data-tabs]").forEach((container) => container.removeAttribute("data-tabs-ready"));
  initPage();
});

document.addEventListener("htmx:configRequest", (event) => {
  const source = event.detail ? event.detail.elt : null;
  if (!(source instanceof Element) || !source.hasAttribute("data-prune-empty")) {
    return;
  }
  const parameters = event.detail.parameters;
  Array.from(parameters.keys()).forEach((name) => {
    if (parameters.getAll(name).every((value) => value === "")) {
      parameters.delete(name);
    }
  });
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) {
    return;
  }
  const active = document.activeElement;
  if (active instanceof HTMLElement && (active.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName))) {
    return;
  }
  const search = document.querySelector("[data-search-shortcut]");
  if (search instanceof HTMLInputElement) {
    event.preventDefault();
    search.focus();
    search.select();
  }
});

function leaveBoostedRequest(event) {
  const link = event.detail ? event.detail.elt : null;
  if (event.detail && event.detail.boosted && link instanceof HTMLAnchorElement) {
    window.location.assign(link.href);
  }
}

document.addEventListener("htmx:beforeHistorySave", () => {
  hidePreview();
  const styled = Array.from(document.body.querySelectorAll("[style]"), (node) => [node, node.style.cssText]);
  styled.forEach(([node]) => node.removeAttribute("style"));
  window.setTimeout(() => styled.forEach(([node, css]) => {
    node.style.cssText = css;
  }), 0);
});
document.addEventListener("htmx:responseError", leaveBoostedRequest);
document.addEventListener("htmx:sendError", leaveBoostedRequest);

const FICHE_PATH = /^\/(mj|joueur)\/articles\/([0-9a-f-]{36})$/i;
const PREVIEW_KINDS = new Set(["personnage", "lieu", "objet", "organisation", "lore", "aventure"]);
const previewIndexes = new Map();
let previewTip = null;
let previewLink = null;
let previewTimer = 0;

function loadPreviews(scope) {
  if (!previewIndexes.has(scope)) {
    const request = fetch(`/${scope}/liens/apercus`, { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => (data && data.fiches) || {})
      .catch(() => {
        previewIndexes.delete(scope);
        return {};
      });
    previewIndexes.set(scope, request);
  }
  return previewIndexes.get(scope);
}

function previewElement() {
  if (!previewTip || !previewTip.isConnected) {
    previewTip = document.getElementById("apercu-fiche");
  }
  if (!previewTip) {
    previewTip = document.createElement("div");
    previewTip.id = "apercu-fiche";
    previewTip.setAttribute("role", "tooltip");
    previewTip.hidden = true;
    ["type", "title", "text"].forEach((part) => {
      const span = document.createElement("span");
      span.className = `link-preview__${part}`;
      previewTip.append(span);
    });
    document.documentElement.append(previewTip);
  }
  return previewTip;
}

function hidePreview() {
  window.clearTimeout(previewTimer);
  if (previewLink) {
    previewLink.removeAttribute("aria-describedby");
  }
  previewLink = null;
  if (previewTip) {
    previewTip.hidden = true;
  }
}

function placePreview(tip, link) {
  const box = link.getClientRects()[0] || link.getBoundingClientRect();
  tip.hidden = false;
  const left = Math.max(8, Math.min(box.left, window.innerWidth - tip.offsetWidth - 8));
  let top = box.bottom + 8;
  if (top + tip.offsetHeight > window.innerHeight - 8) {
    top = Math.max(8, box.top - tip.offsetHeight - 8);
  }
  tip.style.left = `${left}px`;
  tip.style.top = `${top}px`;
}

function showPreview(link) {
  const match = FICHE_PATH.exec(link.getAttribute("href") || "");
  if (!match) {
    return;
  }
  previewLink = link;
  loadPreviews(match[1].toLowerCase()).then((fiches) => {
    const key = match[2].toLowerCase();
    const fiche = Object.prototype.hasOwnProperty.call(fiches, key) ? fiches[key] : null;
    if (previewLink !== link || !fiche || !link.isConnected) {
      return;
    }
    const tip = previewElement();
    tip.className = PREVIEW_KINDS.has(fiche.kind) ? `link-preview link-preview--${fiche.kind}` : "link-preview";
    const [type, title, text] = tip.children;
    type.textContent = fiche.type || "";
    title.textContent = fiche.title || "";
    text.textContent = fiche.excerpt || "";
    placePreview(tip, link);
    link.setAttribute("aria-describedby", tip.id);
  });
}

function autolinkOf(node) {
  return node instanceof Element ? node.closest("a.autolink") : null;
}

document.addEventListener("mouseover", (event) => {
  const link = autolinkOf(event.target);
  if (!link || link === previewLink) {
    return;
  }
  window.clearTimeout(previewTimer);
  previewTimer = window.setTimeout(() => showPreview(link), 180);
});

document.addEventListener("mouseout", (event) => {
  const link = autolinkOf(event.target);
  if (!link || link.contains(event.relatedTarget)) {
    return;
  }
  window.clearTimeout(previewTimer);
  if (link === previewLink && document.activeElement !== link) {
    hidePreview();
  }
});

document.addEventListener("focusin", (event) => {
  const link = autolinkOf(event.target);
  if (link) {
    window.clearTimeout(previewTimer);
    showPreview(link);
  }
});

document.addEventListener("focusout", (event) => {
  if (previewLink && autolinkOf(event.target) === previewLink) {
    hidePreview();
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && previewLink) {
    hidePreview();
  }
});

window.addEventListener("scroll", hidePreview, { passive: true, capture: true });

const DICE_ICON =
  '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
  '<path d="M12 2.8 20 7.4v9.2L12 21.2 4 16.6V7.4z"/><path d="M12 2.8 7.6 14.6h8.8z"/>' +
  '<path d="M4 7.4l3.6 7.2M20 7.4l-3.6 7.2M7.6 14.6 12 21.2l4.4-6.6"/></svg>';
const DICE_MODES = [
  ["normal", "Normal"],
  ["advantage", "Advantage"],
  ["disadvantage", "Disadvantage"],
];
const DICE_LOG_SIZE = 8;
const D20_COLUMNS = [
  [/sauvegarde/i, "save"],
  [/toucher|attaque/i, "attack"],
  [/modificateur|bonus/i, "check"],
];
const MODIFIER_CELL = /^\s*([+\-−–]\s?\d{1,2})\s*(\(.*\))?\s*$/;
const DICE_TEXT = /(^|[^\w])(\d{1,3}\s*d\s*\d{1,4}(?:\s*[+\-−–]\s*\d{1,4}(?:\s*d\s*\d{1,4})?(?![\w]))*)/gi;

function csrfToken() {
  try {
    return JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-CSRF-Token"] || "";
  } catch (error) {
    return "";
  }
}

function storedDiceMode() {
  try {
    return window.sessionStorage.getItem("dice-mode") || "normal";
  } catch (error) {
    return "normal";
  }
}

function diceTray() {
  let tray = document.getElementById("dice-tray");
  if (tray) {
    return tray;
  }
  tray = document.createElement("aside");
  tray.id = "dice-tray";
  tray.className = "dice-tray";
  tray.setAttribute("aria-label", "Dice rolls");
  const current = storedDiceMode();
  const modes = DICE_MODES.map(
    ([value, label]) =>
      `<label class="dice-tray__mode"><input type="radio" name="dice-mode" value="${value}"${
        value === current ? " checked" : ""
      }><span>${label}</span></label>`,
  ).join("");
  tray.innerHTML =
    `<button type="button" class="dice-tray__toggle" aria-expanded="false" aria-controls="dice-tray-panel">${DICE_ICON}<span>Dice</span></button>` +
    '<div class="dice-tray__panel" id="dice-tray-panel" hidden>' +
    '<div class="dice-tray__head"><p class="dice-tray__title">Dice Rolls</p>' +
    '<button type="button" class="dice-tray__close" aria-label="Close dice rolls">×</button></div>' +
    `<fieldset class="dice-tray__modes"><legend class="visually-hidden">d20 rolls</legend>${modes}</fieldset>` +
    '<form class="dice-tray__free"><label class="visually-hidden" for="dice-tray-expression">Dice formula</label>' +
    '<input id="dice-tray-expression" name="expression" type="text" maxlength="60" placeholder="2d6+3" autocomplete="off" required>' +
    '<button type="submit" class="btn btn--small">Roll</button></form>' +
    '<ol class="dice-tray__log" aria-live="polite"></ol></div>';
  document.body.appendChild(tray);
  return tray;
}

function setDiceTrayOpen(open) {
  const tray = diceTray();
  const panel = tray.querySelector(".dice-tray__panel");
  const toggle = tray.querySelector(".dice-tray__toggle");
  panel.hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  tray.classList.toggle("dice-tray--open", open);
}

function diceMode() {
  const checked = diceTray().querySelector('input[name="dice-mode"]:checked');
  return checked ? checked.value : "normal";
}

function pushDiceLog(item) {
  const log = diceTray().querySelector(".dice-tray__log");
  log.prepend(item);
  while (log.children.length > DICE_LOG_SIZE) {
    log.lastElementChild.remove();
  }
  setDiceTrayOpen(true);
}

function pushDiceMessage(detail) {
  const item = document.createElement("li");
  item.className = `dice-result dice-result--message${detail.kind === "error" ? " dice-result--error" : ""}`;
  const text = document.createElement("p");
  text.className = "dice-result__note";
  text.textContent = detail.text || "";
  item.append(text);
  (detail.details || []).forEach((line) => {
    const row = document.createElement("p");
    row.className = "dice-result__detail";
    row.textContent = line;
    item.append(row);
  });
  pushDiceLog(item);
}

async function sendRoll(values) {
  const body = new URLSearchParams(values);
  body.set("mode", diceMode());
  try {
    const response = await fetch("/des", {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken(), "Content-Type": "application/x-www-form-urlencoded" },
      body,
      credentials: "same-origin",
    });
    const text = await response.text();
    const type = response.headers.get("content-type") || "";
    const template = document.createElement("template");
    template.innerHTML = type.startsWith("text/html") ? text.trim() : "";
    const item = template.content.firstElementChild;
    if (item && item.matches("li.dice-result")) {
      pushDiceLog(item);
      return;
    }
    pushDiceMessage({ text: "The roll could not be made.", kind: "error" });
  } catch (error) {
    pushDiceMessage({ text: "The roll could not be made (connection).", kind: "error" });
  }
}

function rollButton(text, expression, kind, label, damage) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "dice-roll";
  button.dataset.roll = expression;
  button.dataset.rollKind = kind;
  button.dataset.rollLabel = label;
  if (damage && damage.length) {
    button.dataset.rollDamage = damage.join(";");
  }
  button.title = `Roll ${expression}`;
  button.textContent = text;
  return button;
}

function diceInText(text) {
  return Array.from(text.matchAll(DICE_TEXT), (match) => match[2]);
}

function wrapDiceText(cell, label) {
  const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!node.parentElement.closest("a, button")) {
      nodes.push(node);
    }
  }
  nodes.forEach((node) => {
    const text = node.nodeValue;
    const parts = [];
    let position = 0;
    for (const match of text.matchAll(DICE_TEXT)) {
      const start = match.index + match[1].length;
      parts.push(document.createTextNode(text.slice(position, start)));
      parts.push(rollButton(match[2], match[2], "damage", label));
      position = start + match[2].length;
    }
    if (parts.length) {
      parts.push(document.createTextNode(text.slice(position)));
      node.replaceWith(...parts);
    }
  });
}

function d20Kind(header) {
  const found = D20_COLUMNS.find(([pattern]) => pattern.test(header));
  return found ? found[1] : null;
}

function enhanceDiceTables(root = document) {
  root.querySelectorAll("[data-dice-scope] table").forEach((table) => {
    if (table.dataset.diceReady) {
      return;
    }
    table.dataset.diceReady = "1";
    const headers = Array.from(table.querySelectorAll("thead th"), (cell) => cell.textContent.trim());
    table.querySelectorAll("tbody tr").forEach((row) => {
      const cells = Array.from(row.children);
      const name = cells.length ? cells[0].textContent.trim() : "";
      const damage = cells.flatMap((cell) => diceInText(cell.textContent));
      cells.forEach((cell, index) => {
        if (index === 0) {
          return;
        }
        const kind = d20Kind(headers[index] || "");
        const match = kind ? MODIFIER_CELL.exec(cell.textContent) : null;
        if (match) {
          const modifier = match[1].replace(/[−–]/, "-").replace(/\s/g, "");
          const label = kind === "save" ? `${name}, sauvegarde` : name;
          const button = rollButton(cell.textContent.trim(), modifier, kind, label, kind === "attack" ? damage : []);
          cell.replaceChildren(button);
        } else {
          wrapDiceText(cell, name);
        }
      });
    });
  });
}

function initDice(root = document) {
  enhanceDiceTables(root);
  if (document.querySelector("[data-roll], [data-dice-scope]")) {
    diceTray();
  }
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  if (!target) {
    return;
  }
  const button = target.closest("button[data-roll]");
  if (button) {
    event.preventDefault();
    sendRoll({
      expression: button.dataset.roll,
      kind: button.dataset.rollKind || "damage",
      label: button.dataset.rollLabel || "",
      damage: button.dataset.rollDamage || "",
      crit: button.dataset.rollCrit || "",
    });
    return;
  }
  if (target.closest(".dice-tray__toggle")) {
    setDiceTrayOpen(diceTray().querySelector(".dice-tray__panel").hidden);
  } else if (target.closest(".dice-tray__close")) {
    setDiceTrayOpen(false);
  }
});

document.addEventListener("change", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.name === "dice-mode") {
    try {
      window.sessionStorage.setItem("dice-mode", target.value);
    } catch (error) {
      // Storage can be unavailable: the choice still applies to this page.
    }
  }
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form instanceof HTMLFormElement && form.classList.contains("dice-tray__free")) {
    event.preventDefault();
    const input = form.elements.namedItem("expression");
    sendRoll({ expression: input.value, kind: "free", label: "" });
  }
});

document.addEventListener("play-message", (event) => {
  if (document.body.classList.contains("player")) {
    showToast(event.detail || {});
  } else {
    pushDiceMessage(event.detail || {});
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.querySelector(".dice-tray--open")) {
    setDiceTrayOpen(false);
  }
});

initDice();
document.addEventListener("htmx:afterSettle", (event) => {
  if (event.detail && event.detail.boosted) {
    initDice();
  }
});
document.addEventListener("htmx:historyRestore", () => initDice());

const TOKEN_COLOR = /^#[0-9a-fA-F]{6}$/;

function placeBattleTokens(root = document) {
  root.querySelectorAll("[data-battle-grid]").forEach((grid) => {
    const cols = Number.parseInt(grid.dataset.cols, 10);
    const rows = Number.parseInt(grid.dataset.rows, 10);
    if (!(cols > 0 && rows > 0)) {
      return;
    }
    grid.style.setProperty("--cell-width", `${grid.clientWidth / cols}px`);
    grid.querySelectorAll("[data-battle-token]").forEach((token) => {
      const col = Number.parseInt(token.dataset.col, 10);
      const row = Number.parseInt(token.dataset.row, 10);
      if (Number.isFinite(col) && Number.isFinite(row)) {
        token.style.left = `${((col + 0.5) / cols) * 100}%`;
        token.style.top = `${((row + 0.5) / rows) * 100}%`;
      }
    });
  });
  root.querySelectorAll("[data-battle-token][data-color], [data-token-swatch][data-color]").forEach((token) => {
    if (TOKEN_COLOR.test(token.dataset.color)) {
      token.style.setProperty("--token-color", token.dataset.color);
    }
  });
  root.querySelectorAll("[data-battle-token][data-facing]").forEach((token) => {
    const facing = Number.parseInt(token.dataset.facing, 10);
    if (facing >= 0 && facing < 8) {
      token.style.setProperty("--facing", `${facing * 45}deg`);
    }
  });
}

async function saveTokenFacing(board, token, facing) {
  const body = new URLSearchParams({ facing: String(facing) });
  try {
    const response = await fetch(`${board.dataset.moveUrl}${token.dataset.battleToken}/orientation`, {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken(), "Content-Type": "application/x-www-form-urlencoded" },
      body,
      credentials: "same-origin",
    });
    return response.ok;
  } catch (error) {
    return false;
  }
}

function battleCell(grid, x, y) {
  const rect = grid.getBoundingClientRect();
  if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) {
    return null;
  }
  const cols = Number.parseInt(grid.dataset.cols, 10);
  const rows = Number.parseInt(grid.dataset.rows, 10);
  return {
    col: Math.min(cols - 1, Math.floor(((x - rect.left) / rect.width) * cols)),
    row: Math.min(rows - 1, Math.floor(((y - rect.top) / rect.height) * rows)),
  };
}

function resetDraggedToken(token) {
  token.classList.remove("is-dragging");
  ["left", "top", "width", "height"].forEach((property) => token.style.removeProperty(property));
}

async function saveTokenCell(board, token, cell) {
  const body = new URLSearchParams({ col: String(cell.col), row: String(cell.row) });
  try {
    const response = await fetch(`${board.dataset.moveUrl}${token.dataset.battleToken}`, {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken(), "Content-Type": "application/x-www-form-urlencoded" },
      body,
      credentials: "same-origin",
    });
    return response.ok;
  } catch (error) {
    return false;
  }
}

document.addEventListener("pointerdown", (event) => {
  const token = event.target instanceof Element ? event.target.closest("[data-battle-dm] [data-battle-token]") : null;
  const board = token ? token.closest("[data-battle-dm]") : null;
  const grid = board ? board.querySelector("[data-battle-grid]") : null;
  if (!token || !grid || event.button !== 0) {
    return;
  }
  event.preventDefault();
  const start = { x: event.clientX, y: event.clientY };
  const size = token.getBoundingClientRect();
  token.style.width = `${size.width}px`;
  token.style.height = `${size.height}px`;
  token.classList.add("is-dragging");
  const follow = (moveEvent) => {
    token.style.left = `${moveEvent.clientX}px`;
    token.style.top = `${moveEvent.clientY}px`;
  };
  follow(event);
  token.setPointerCapture(event.pointerId);
  token.addEventListener("pointermove", follow);
  token.addEventListener(
    "pointercancel",
    () => {
      token.removeEventListener("pointermove", follow);
      resetDraggedToken(token);
      placeBattleTokens(board);
    },
    { once: true },
  );
  token.addEventListener(
    "pointerup",
    async (upEvent) => {
      token.removeEventListener("pointermove", follow);
      resetDraggedToken(token);
      const moved = Math.hypot(upEvent.clientX - start.x, upEvent.clientY - start.y) > 4;
      if (!moved && token.parentElement === grid) {
        const current = Number.parseInt(token.dataset.facing ?? "0", 10) || 0;
        const facing = (current + (upEvent.shiftKey ? 7 : 1)) % 8;
        if (await saveTokenFacing(board, token, facing)) {
          token.dataset.facing = String(facing);
        }
        placeBattleTokens(board);
        return;
      }
      const cell = battleCell(grid, upEvent.clientX, upEvent.clientY);
      if (cell && (await saveTokenCell(board, token, cell))) {
        if (token.parentElement !== grid) {
          token.parentElement.removeChild(token);
          grid.append(token);
        }
        token.dataset.col = String(cell.col);
        token.dataset.row = String(cell.row);
      }
      placeBattleTokens(board);
    },
    { once: true },
  );
});

placeBattleTokens();
document.addEventListener("htmx:afterSettle", () => placeBattleTokens());
window.addEventListener("resize", () => placeBattleTokens());
document.addEventListener("load", (event) => {
  if (event.target instanceof HTMLImageElement && event.target.closest(".battle-map")) {
    placeBattleTokens();
  }
}, true);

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

// Spell sub-groups (Cantrips, Level 1…, Rituals): the open ones are remembered for the session.
const SUBGROUP_KEY = "valhar-spell-groups";

function storedSubgroups() {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(SUBGROUP_KEY) || "null");
    return Array.isArray(value) ? value : null;
  } catch (error) {
    return null;
  }
}

function restoreSubgroups() {
  const open = storedSubgroups();
  if (!open) {
    return;
  }
  document.querySelectorAll("details[data-subgroup]").forEach((details) => {
    details.open = open.includes(details.dataset.subgroup);
  });
}

restoreSubgroups();

document.addEventListener(
  "toggle",
  (event) => {
    const details = event.target;
    if (!(details instanceof HTMLDetailsElement) || !details.hasAttribute("data-subgroup")) {
      return;
    }
    const board = details.closest("[data-action-board]");
    if (board && board.dataset.filter && board.dataset.filter !== "all") {
      return;
    }
    const open = [...document.querySelectorAll("details[data-subgroup][open]")].map(
      (item) => item.dataset.subgroup,
    );
    try {
      window.sessionStorage.setItem(SUBGROUP_KEY, JSON.stringify(open));
    } catch (error) {
      // Storage unavailable (private mode): the default open state applies.
    }
  },
  true,
);

// Shop (player Shop tab and DM shop page). Three views, driven by the URL hash so the phone's
// Back gesture works: the home (showcase + section tiles), one section (#shop-s<id>) or everything
// (#shop-all). Typing in the search or pressing a filter from the home searches the whole shop.
// Sorting by price or name flattens the result into one list. A tap on an item opens the one
// shared bottom sheet, filled from the item's row; players buy from there.
const SHOP_COINS = [
  ["GP", 100],
  ["SP", 10],
  ["CP", 1],
];

function coinsLabel(copper) {
  let rest = Math.max(copper, 0);
  const parts = [];
  SHOP_COINS.forEach(([coin, value]) => {
    const count = Math.floor(rest / value);
    rest -= count * value;
    if (count) {
      parts.push(`${count.toLocaleString("en-US")} ${coin}`);
    }
  });
  return parts.join(", ") || "0 GP";
}

function shopPurse() {
  const purse = document.querySelector("[data-shop-purse]");
  if (!purse || purse.dataset.copper === "") {
    return null;
  }
  return { copper: Number(purse.dataset.copper), label: purse.dataset.label || "" };
}

function shopScope() {
  const key = window.location.hash.slice(1);
  if (key === "shop-all") {
    return "all";
  }
  return /^shop-s\d+$/.test(key) ? key.slice(5) : "";
}

function shopFilters(shop) {
  const pressed = (name) =>
    Array.from(shop.querySelectorAll(`[data-shop-filter="${name}"][aria-pressed="true"]`));
  return {
    afford: pressed("afford").length > 0,
    magic: pressed("magic").length > 0,
    rarities: pressed("rarity").map((chip) => chip.dataset.rarity),
  };
}

function shopItemPrice(item) {
  return item.dataset.copper === "" ? null : Number(item.dataset.copper);
}

function refreshShopAfford(shop) {
  const purse = shopPurse();
  shop.querySelectorAll("[data-shop-item]").forEach((item) => {
    const price = shopItemPrice(item);
    if (purse && price !== null && price > purse.copper) {
      item.dataset.afford = "no";
    } else {
      delete item.dataset.afford;
    }
  });
  shop.querySelectorAll("[data-shop-show]").forEach((card) => {
    const item = document.getElementById(card.dataset.shopShow);
    card.toggleAttribute("data-sold", Boolean(item) && item.hasAttribute("data-sold"));
  });
}

function shopCompare(sort) {
  if (sort === "name") {
    return (a, b) => a.dataset.sortName.localeCompare(b.dataset.sortName);
  }
  const direction = sort === "price-desc" ? -1 : 1;
  return (a, b) => {
    const left = shopItemPrice(a);
    const right = shopItemPrice(b);
    if (left === null || right === null) {
      return (left === null ? 1 : 0) - (right === null ? 1 : 0);
    }
    return (left - right) * direction || a.dataset.sortName.localeCompare(b.dataset.sortName);
  };
}

function applyShop(shop) {
  const search = shop.querySelector("[data-shop-search]");
  const query = search ? search.value.trim().toLowerCase() : "";
  const filters = shopFilters(shop);
  const filtering = filters.afford || filters.magic || filters.rarities.length > 0;
  let scope = shopScope();
  const browsing = scope !== "" || query !== "" || filtering;
  if (scope === "" || !shop.querySelector(`[data-shop-section="${scope}"]`)) {
    scope = "all";
  }
  const sortField = shop.querySelector("[data-shop-sort]");
  const sort = sortField ? sortField.value : "shop";
  const flat = sort !== "shop";
  const purse = shopPurse();

  shop.querySelector("[data-shop-home]").hidden = browsing;
  shop.querySelector("[data-shop-results]").hidden = !browsing;
  shop.querySelector("[data-shop-back]").hidden = !browsing;
  shop.classList.toggle("shop--flat", flat);
  shop.querySelectorAll("[data-shop-jump] [data-shop-enter]").forEach((chip) => {
    if (chip.dataset.shopEnter === scope) {
      chip.setAttribute("aria-current", "true");
    } else {
      chip.removeAttribute("aria-current");
    }
  });
  if (!browsing) {
    return;
  }

  const matches = (item) => {
    if (query && !(item.dataset.name || "").includes(query)) {
      return false;
    }
    const rarity = item.dataset.rarity || "";
    if (filters.rarities.length ? !filters.rarities.includes(rarity) : filters.magic && !rarity) {
      return false;
    }
    if (filters.afford) {
      const price = shopItemPrice(item);
      if (!purse || price === null || price > purse.copper || item.hasAttribute("data-sold")) {
        return false;
      }
    }
    return true;
  };

  const flatList = shop.querySelector("[data-shop-flat]");
  const items = Array.from(shop.querySelectorAll("[data-shop-item]"));
  let shown = 0;
  let elsewhere = 0;
  items.forEach((item) => {
    const match = matches(item);
    const inScope = scope === "all" || item.dataset.section === scope;
    item.hidden = !(match && inScope);
    shown += match && inScope ? 1 : 0;
    elsewhere += match && !inScope ? 1 : 0;
  });
  // Each item goes back to its section in shop order, or into the one flat list when sorted.
  const ordered = flat
    ? items.slice().sort(shopCompare(sort))
    : items.slice().sort((a, b) => Number(a.dataset.pos) - Number(b.dataset.pos));
  ordered.forEach((item) => {
    const home = flat
      ? flatList
      : shop.querySelector(`[data-shop-section="${item.dataset.section}"] [data-shop-list]`);
    home.appendChild(item);
  });
  flatList.hidden = !flat || shown === 0;
  shop.querySelectorAll("[data-shop-section]").forEach((section) => {
    section.hidden = flat || !section.querySelector("[data-shop-item]:not([hidden])");
  });

  const count = shop.querySelector("[data-shop-count]");
  const noun = shown === 1 ? "item" : "items";
  const title = shop.querySelector(`#shop-title-${scope}`);
  const where = scope === "all" ? "in the whole shop" : `in ${title ? title.textContent : ""}`;
  count.textContent = `${shown} ${noun} ${where}`;
  const more = shop.querySelector("[data-shop-more]");
  more.hidden = elsewhere === 0;
  more.textContent = `${elsewhere} more in other sections`;
  shop.querySelector("[data-shop-empty]").hidden = shown > 0 || elsewhere > 0;
}

function resetShop(shop, keepScope) {
  const search = shop.querySelector("[data-shop-search]");
  if (search) {
    search.value = "";
  }
  shop.querySelectorAll("[data-shop-filter]").forEach((chip) => {
    chip.setAttribute("aria-pressed", "false");
  });
  if (!keepScope && shopScope() !== "") {
    // Leaving through the history keeps the Back gesture coherent; hashchange re-applies.
    history.pushState(null, "", window.location.pathname + window.location.search);
  }
  applyShop(shop);
}

function updateShopBuy(form) {
  const purse = shopPurse();
  const unit = form.dataset.copper === "" ? null : Number(form.dataset.copper);
  const field = form.querySelector("[data-buy-quantity]");
  const max = Math.max(Number(form.dataset.max) || 1, 1);
  const quantity = Math.min(Math.max(Number.parseInt(field.value, 10) || 1, 1), max);
  const total = unit === null ? null : unit * quantity;
  const after = form.querySelector("[data-buy-after]");
  const note = form.querySelector("[data-buy-note]");
  const submit = form.querySelector("[data-buy-submit]");
  let refusal = "";
  if (form.hasAttribute("data-sold")) {
    refusal = "Sold out.";
  } else if (total === null) {
    refusal = "This price cannot be paid in the app: ask your DM.";
  } else if (!purse) {
    refusal = "No coins are listed in your inventory: ask your DM.";
  } else if (total > purse.copper) {
    refusal = `Not enough coins: you are ${coinsLabel(total - purse.copper)} short.`;
  }
  form.querySelector("[data-buy-total]").textContent =
    total === null ? form.dataset.price || "" : coinsLabel(total);
  form.querySelector("[data-buy-purse]").textContent = purse ? purse.label : "—";
  after.textContent = refusal === "" ? coinsLabel(purse.copper - total) : "—";
  after.classList.toggle("is-short", refusal !== "");
  note.hidden = refusal === "";
  note.textContent = refusal;
  submit.disabled = refusal !== "";
  if (form.hasAttribute("data-sold")) {
    submit.textContent = "Sold out";
  } else {
    const label = total === null ? "" : ` for ${coinsLabel(total)}`;
    submit.textContent = quantity > 1 ? `Buy ${quantity}${label}` : `Buy${label}`;
  }
}

function openShopItem(item, opener) {
  const dialog = document.querySelector("[data-shop-sheet]");
  if (!dialog || !item) {
    return;
  }
  const read = (name) => {
    const part = item.querySelector(`[data-item-${name}]`);
    return part ? part.textContent.trim() : "";
  };
  dialog.querySelector("[data-sheet-name]").textContent = read("name");
  dialog.querySelector("[data-sheet-price]").textContent = read("price");
  dialog.querySelector("[data-sheet-text]").textContent = read("text");
  dialog.querySelector("[data-sheet-description]").hidden = read("text") === "";
  dialog.querySelector("[data-sheet-section]").textContent = item.dataset.sectionName || "";
  dialog.querySelector("[data-sheet-box]").classList.toggle(
    "shop-sheet--showcase",
    item.hasAttribute("data-showcase"),
  );
  const pills = dialog.querySelector("[data-sheet-pills]");
  pills.replaceChildren();
  if (read("category")) {
    const category = document.createElement("span");
    category.className = "pill pill--muted";
    category.textContent = read("category");
    pills.appendChild(category);
  }
  item.querySelectorAll("[data-item-pills] > .pill").forEach((pill) => {
    const copy = pill.cloneNode(true);
    if (copy.dataset.long) {
      copy.textContent = copy.dataset.long;
    }
    pills.appendChild(copy);
  });
  const form = dialog.querySelector("[data-shop-buy]");
  if (form) {
    const url = `${form.dataset.url}${item.dataset.shopItem}/acheter`;
    const max = Math.max(Number(item.dataset.max) || 1, 1);
    form.setAttribute("action", url);
    form.setAttribute("hx-post", url);
    form.dataset.copper = item.dataset.copper || "";
    form.dataset.price = read("price");
    form.dataset.max = String(max);
    form.toggleAttribute("data-sold", item.hasAttribute("data-sold"));
    const field = form.querySelector("[data-buy-quantity]");
    field.value = "1";
    field.max = String(max);
    form.querySelector("[data-buy-stepper]").hidden =
      max < 2 || item.dataset.copper === "" || item.hasAttribute("data-sold");
    updateShopBuy(form);
    if (window.htmx) {
      window.htmx.process(form);
    }
  }
  dialog.querySelector(".sheet__body").scrollTop = 0;
  openSheet(dialog, opener);
}

function currentShop() {
  return document.querySelector("[data-shop]");
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const shop = currentShop();
  if (!target || !shop) {
    return;
  }
  const step = target.closest("[data-step]");
  if (step) {
    const form = step.closest("[data-shop-buy]");
    const field = form ? form.querySelector("[data-buy-quantity]") : null;
    if (field) {
      const max = Number(form.dataset.max) || 1;
      const next = (Number.parseInt(field.value, 10) || 1) + Number(step.dataset.step);
      field.value = String(Math.min(Math.max(next, 1), max));
      updateShopBuy(form);
    }
    return;
  }
  const row = target.closest("[data-shop-open]");
  if (row) {
    openShopItem(row.closest("[data-shop-item]"), row);
    return;
  }
  const card = target.closest("[data-shop-show]");
  if (card) {
    openShopItem(document.getElementById(card.dataset.shopShow), card);
    return;
  }
  const chip = target.closest("[data-shop-filter]");
  if (chip) {
    chip.setAttribute("aria-pressed", chip.getAttribute("aria-pressed") === "true" ? "false" : "true");
    applyShop(shop);
    return;
  }
  if (target.closest("[data-shop-back]") || target.closest("[data-shop-reset]")) {
    resetShop(shop, false);
    window.scrollTo({ top: 0 });
    return;
  }
  if (target.closest("[data-shop-more]")) {
    window.location.hash = "shop-all";
  }
});

document.addEventListener("input", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const shop = currentShop();
  if (!target || !shop) {
    return;
  }
  if (target.closest("[data-shop-search]")) {
    applyShop(shop);
  } else if (target.closest("[data-buy-quantity]")) {
    updateShopBuy(target.closest("[data-shop-buy]"));
  }
});

document.addEventListener("change", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const shop = currentShop();
  if (shop && target && target.closest("[data-shop-sort]")) {
    applyShop(shop);
  }
});

function showShopScope() {
  const shop = currentShop();
  if (!shop) {
    return;
  }
  applyShop(shop);
  if (shopScope() !== "") {
    const header = document.querySelector(".site-header");
    const sticky = header && window.getComputedStyle(header).display !== "none";
    const top = shop.getBoundingClientRect().top + window.scrollY;
    window.scrollTo({ top: Math.max(top - (sticky ? header.offsetHeight + 8 : 0), 0) });
  }
}

window.addEventListener("hashchange", showShopScope);
window.addEventListener("popstate", showShopScope);

// After a purchase or an Undo the server swaps the purse and the item out of band.
let shopRefresh = 0;
document.addEventListener("htmx:oobAfterSwap", (event) => {
  const target = event.detail && event.detail.target;
  const shop = currentShop();
  if (!shop || !(target instanceof Element) || !target.matches("[data-shop-purse], [data-shop-item]")) {
    return;
  }
  window.cancelAnimationFrame(shopRefresh);
  shopRefresh = window.requestAnimationFrame(() => {
    refreshShopAfford(shop);
    applyShop(shop);
  });
});

if (currentShop()) {
  refreshShopAfford(currentShop());
  applyShop(currentShop());
}
