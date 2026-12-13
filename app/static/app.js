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

// `details.fiche-panel[data-responsive-panel]`: a static, always readable panel from 64rem (its
// summary does not fold it, and session.css shows its content before this script runs), a fold
// that starts CLOSED on phones (DM rule 2026-12-05). Works whether or not the markup writes
// `open`; templates should NOT write it (no flash of an open panel on phones). A `#hash` aimed
// inside still opens it (revealHashTarget runs after this).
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

// The one allowed way a fold opens without a click (DM rule 2026-12-05: every fold starts
// closed): a `#hash` that targets something. Contract: `#<tab key>` selects that tab (and its
// parent tabs); `#<id>` of an element selects the tab that holds it, opens every `<details>`
// that holds it, opens it too when it is itself a `<details>`, then scrolls it into view. A
// hash that matches nothing changes nothing.
function openDetailsAround(target) {
  let details = target instanceof HTMLDetailsElement ? target : target.parentElement?.closest("details");
  while (details) {
    details.open = true;
    details = details.parentElement ? details.parentElement.closest("details") : null;
  }
}

function revealHashTarget() {
  const tab = tabFromHash();
  if (tab) {
    revealTab(tab);
    return;
  }
  let key = window.location.hash.slice(1);
  try {
    key = decodeURIComponent(key);
  } catch (error) {
    // A malformed escape: use the hash as written.
  }
  const target = key ? document.getElementById(key) : null;
  if (!target) {
    return;
  }
  const panel = target.closest('[role="tabpanel"]');
  const owner = panel ? document.querySelector(`[data-tabs] [role="tab"][aria-controls="${CSS.escape(panel.id)}"]`) : null;
  if (owner) {
    revealTab(owner);
  }
  const folded = target instanceof HTMLDetailsElement || Boolean(target.parentElement?.closest("details"));
  if (!owner && !folded) {
    return; // the browser already scrolled to a plain anchor
  }
  openDetailsAround(target);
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
  const submitter = event.submitter;
  const message =
    submitter && submitter.dataset && submitter.dataset.confirm
      ? submitter.dataset.confirm
      : event.target.dataset
        ? event.target.dataset.confirm
        : undefined;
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

// Filter panels (chronology, monsters): static from 64rem, a fold that starts CLOSED on phones,
// even when filters are set (DM rule 2026-12-05: the summary says « N active » instead).
function syncFilterPanels() {
  document.querySelectorAll("details[data-filters-panel]").forEach((panel) => {
    panel.open = filtersDesktop.matches;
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
  // Encounter: a creature picked in the roster. On a phone its sheet sits under the roster, off
  // screen: bring its heading into view and give it the focus (only for a pick, not after a
  // Damage or Heal posted from the roster, which keeps the DM where he is).
  // (`detail.elt` is the swapped element; the element that asked is `requestConfig.elt`.)
  const picker = event.detail && event.detail.requestConfig ? event.detail.requestConfig.elt : null;
  if (target.id === "encounter-play" && picker instanceof Element && picker.matches("[data-creature-pick]")) {
    const heading = target.querySelector("[data-creature-heading]");
    if (heading) {
      heading.focus({ preventScroll: true });
      const top = heading.getBoundingClientRect().top;
      if (top < 0 || top > window.innerHeight - 96) {
        heading.scrollIntoView({ block: "start", behavior: prefersReducedMotion.matches ? "auto" : "smooth" });
      }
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
    event.preventDefault(); // one Escape closes one thing: the battle board keeps its selection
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

// --- Battle board ------------------------------------------------------------------------------

function tokenSquares(token) {
  return Math.max(1, Number.parseInt(token.dataset.squares ?? "1", 10) || 1);
}

function tokenCell(token) {
  const col = Number.parseInt(token.dataset.col, 10);
  const row = Number.parseInt(token.dataset.row, 10);
  return Number.isFinite(col) && Number.isFinite(row) ? { col, row } : null;
}

function setTokenCell(token, cell) {
  if (cell) {
    token.dataset.col = String(cell.col);
    token.dataset.row = String(cell.row);
  } else {
    delete token.dataset.col;
    delete token.dataset.row;
  }
}

// The picture of a token's kind (`data-icon`), given to the CSS as `--token-icon`: the block
// « Token icon style » of app.css decides how it is drawn.
const TOKEN_ICON = /^\/(mj|joueur)\/combat\/icones\/\d+\?v=[0-9a-f]{6,64}$/;

function applyTokenIcon(element) {
  const url = element.dataset.icon || "";
  const value = TOKEN_ICON.test(url) ? `url("${url}")` : "";
  if (element.style.getPropertyValue("--token-icon") !== value) {
    element.style.setProperty("--token-icon", value);
  }
}

function copyTokenIcon(element, state) {
  if (state.dataset.icon) {
    element.dataset.icon = state.dataset.icon;
  } else {
    delete element.dataset.icon;
  }
  applyTokenIcon(element);
}

// A token is drawn at the centre of the squares it occupies; `data-col` / `data-row` is its
// top-left square. A token being dragged follows the pointer: never touched here.
function placeBattleTokens(root = document) {
  root.querySelectorAll("[data-battle-grid]").forEach((grid) => {
    const cols = Number.parseInt(grid.dataset.cols, 10);
    const rows = Number.parseInt(grid.dataset.rows, 10);
    if (!(cols > 0 && rows > 0)) {
      return;
    }
    grid.style.setProperty("--cell-width", `${grid.clientWidth / cols}px`);
    // The grid the app draws over a map without a printed one (`data-grid-overlay`, CSS).
    grid.style.setProperty("--grid-cols", String(cols));
    grid.style.setProperty("--grid-rows", String(rows));
    grid.querySelectorAll("[data-battle-token]").forEach((token) => {
      const cell = tokenCell(token);
      if (cell && !token.classList.contains("is-dragging")) {
        const half = tokenSquares(token) / 2;
        token.style.left = `${((cell.col + half) / cols) * 100}%`;
        token.style.top = `${((cell.row + half) / rows) * 100}%`;
      }
    });
  });
  const discs = ["[data-battle-token]", "[data-token-swatch]", "[data-icon-preview]"];
  root.querySelectorAll(discs.map((disc) => `${disc}[data-color]`).join(", ")).forEach((token) => {
    if (TOKEN_COLOR.test(token.dataset.color)) {
      token.style.setProperty("--token-color", token.dataset.color);
    }
    applyTokenIcon(token);
  });
  root.querySelectorAll("[data-battle-token][data-facing]").forEach((token) => {
    const facing = Number.parseInt(token.dataset.facing, 10);
    if (facing >= 0 && facing < 8) {
      token.style.setProperty("--facing", `${facing * 45}deg`);
    }
  });
}

// The square under the pointer, as the top-left square of a token `squares` wide centred on the
// pointer and kept on the map. Null outside the grid.
function battleCell(grid, x, y, squares = 1) {
  const rect = grid.getBoundingClientRect();
  if (x < rect.left || x >= rect.right || y < rect.top || y >= rect.bottom) {
    return null;
  }
  const cols = Number.parseInt(grid.dataset.cols, 10);
  const rows = Number.parseInt(grid.dataset.rows, 10);
  const anchor = (share, count) =>
    Math.max(0, Math.min(count - squares, Math.round(share * count - squares / 2)));
  return {
    col: anchor((x - rect.left) / rect.width, cols),
    row: anchor((y - rect.top) / rect.height, rows),
  };
}

function isOnToken(grid, token, point) {
  const touched = battleCell(grid, point.x, point.y);
  const cell = tokenCell(token);
  const squares = tokenSquares(token);
  return Boolean(
    touched &&
      cell &&
      touched.col >= cell.col &&
      touched.col < cell.col + squares &&
      touched.row >= cell.row &&
      touched.row < cell.row + squares,
  );
}

function metres(squares, root) {
  const value = squares * Number(root.dataset.squareM || 0);
  return `${Math.round(value * 10) / 10} m`;
}

function squaresBetween(from, to) {
  return Math.max(Math.abs(to.col - from.col), Math.abs(to.row - from.row));
}

// The reach of a token `squares` away from its cell: one rectangle (a diagonal costs the same as
// a straight step), cut by the edges of the grid.
function drawRange(grid, cell, squares) {
  const range = grid.querySelector("[data-battle-range]");
  if (!range) {
    return;
  }
  const cols = Number.parseInt(grid.dataset.cols, 10);
  const rows = Number.parseInt(grid.dataset.rows, 10);
  const left = Math.max(0, cell.col - squares);
  const top = Math.max(0, cell.row - squares);
  const right = Math.min(cols, cell.col + squares + 1);
  const bottom = Math.min(rows, cell.row + squares + 1);
  range.style.left = `${(left / cols) * 100}%`;
  range.style.top = `${(top / rows) * 100}%`;
  range.style.width = `${((right - left) / cols) * 100}%`;
  range.style.height = `${((bottom - top) / rows) * 100}%`;
  range.hidden = false;
}

function hideRange(grid) {
  const range = grid ? grid.querySelector("[data-battle-range]") : null;
  if (range) {
    range.hidden = true;
  }
}

// The DM's board: drag a token, or select it (tap) then tap a square. Nothing is ever refused.
// `writes` / `lastWrite` date the DM's own saves, so that an older sync answer never moves a token
// back.
const dmBoard = { dragging: null, dragEnd: 0, writes: 0, lastWrite: 0, syncStarted: 0, panelTop: 0, panelToken: "" };

function battleBoard() {
  return document.querySelector("[data-battle-dm]");
}

function boardToken(board, id) {
  return id ? board.querySelector(`[data-battle-token="${CSS.escape(String(id))}"]`) : null;
}

function selectedTokenId() {
  return document.getElementById("battle-panel")?.dataset.selectedToken || "";
}

function isFreeMove() {
  return Boolean(document.querySelector("[data-battle-free]")?.checked);
}

async function postToken(board, token, path, values) {
  dmBoard.writes += 1;
  try {
    const response = await fetch(`${board.dataset.moveUrl}${token.dataset.battleToken}${path}`, {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken(), "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams(values),
      credentials: "same-origin",
    });
    return response.ok;
  } catch (error) {
    return false;
  } finally {
    dmBoard.writes -= 1;
    dmBoard.lastWrite = performance.now();
  }
}

function requestBattleSync() {
  if (window.htmx) {
    window.htmx.trigger(document.body, "battle-sync");
  }
}

async function turnBattleToken(board, token, step) {
  const current = Number.parseInt(token.dataset.facing ?? "0", 10) || 0;
  const facing = (current + step) % 8;
  if (await postToken(board, token, "/orientation", { facing: String(facing) })) {
    token.dataset.facing = String(facing);
  }
  placeBattleTokens(board);
}

// Shown at once, saved behind, put back when the save fails. The sync then brings the facing and
// the figures.
async function moveBattleToken(board, grid, token, cell) {
  const before = tokenCell(token);
  const home = token.parentElement;
  const next = token.nextSibling;
  if (home !== grid) {
    grid.append(token);
    token.id = `battle-token-${token.dataset.battleToken}`;
  }
  setTokenCell(token, cell);
  placeBattleTokens(board);
  drawSelectedRange();
  const values = { col: String(cell.col), row: String(cell.row) };
  if (isFreeMove()) {
    values.libre = "1";
  }
  if (!(await postToken(board, token, "", values))) {
    setTokenCell(token, before);
    if (home !== grid) {
      token.removeAttribute("id");
      token.style.removeProperty("left");
      token.style.removeProperty("top");
      home.insertBefore(token, next);
    }
    placeBattleTokens(board);
    drawSelectedRange();
  }
  requestBattleSync();
}

// « 6 m · 3 m left » beside the pointer while a placed token is dragged.
function showDistance(board, grid, token, from, x, y) {
  const label = grid.querySelector("[data-battle-distance]");
  if (!label) {
    return;
  }
  const cell = battleCell(grid, x, y, tokenSquares(token));
  if (!cell) {
    label.hidden = true;
    return;
  }
  const distance = squaresBetween(from, cell);
  const left = Number.parseInt(token.dataset.moveLeft ?? "", 10);
  const counted = token.hasAttribute("data-move-counted") && Number.isFinite(left) && !isFreeMove();
  const over = counted && distance > left;
  let text = metres(distance, board);
  if (over) {
    text += ` · ${metres(distance - left, board)} over`;
  } else if (counted) {
    text += ` · ${metres(left - distance, board)} left`;
  }
  label.textContent = text;
  label.classList.toggle("is-over", over);
  label.style.left = `${x}px`;
  label.style.top = `${y}px`;
  label.hidden = false;
}

function showTokenRange(grid, token) {
  const cell = tokenCell(token);
  const left = Number.parseInt(token.dataset.moveLeft ?? "", 10);
  if (cell && token.parentElement === grid && Number.isFinite(left)) {
    drawRange(grid, cell, left);
  } else {
    hideRange(grid);
  }
}

function drawSelectedRange() {
  const board = battleBoard();
  const grid = board ? board.querySelector("[data-battle-grid]") : null;
  if (!grid || dmBoard.dragging) {
    return;
  }
  const token = boardToken(board, selectedTokenId());
  if (token) {
    showTokenRange(grid, token);
  } else {
    hideRange(grid);
  }
}

// One selection: `#battle-panel[data-selected-token]` says which token (empty: the panel is the
// « Add Enemies » picker); this marks it on the map, in the strip and in the roster and draws its
// reach.
function markSelectedToken() {
  const board = battleBoard();
  if (!board) {
    return;
  }
  const id = selectedTokenId();
  board.querySelectorAll("[data-battle-token]").forEach((token) => {
    if (id && token.dataset.battleToken === id) {
      token.setAttribute("aria-pressed", "true");
    } else {
      token.removeAttribute("aria-pressed");
    }
  });
  board.querySelectorAll("[data-token-row]").forEach((row) => {
    row.classList.toggle("is-selected", Boolean(id) && row.dataset.tokenRow === id);
  });
  drawSelectedRange();
}

function setSelectionUrl(id) {
  const url = new URL(window.location.href);
  if (id) {
    url.searchParams.set("pion", id);
  } else {
    url.searchParams.delete("pion");
  }
  window.history.replaceState(window.history.state, "", url);
}

// A panel asked for from the roster or a button may be off screen (phones): scroll to it. A tap on
// the map never scrolls.
function revealBattlePanel(panel, adding) {
  const heading = panel.querySelector("[data-panel-heading]");
  const top = heading ? heading.getBoundingClientRect().top : 0;
  if (heading && (top < 0 || top > window.innerHeight * 0.7)) {
    panel.scrollIntoView({ block: "start" });
  }
  const field = adding ? panel.querySelector("#battle-search") : heading;
  if (field) {
    field.focus({ preventScroll: true });
  }
}

function selectBattleToken(id, { reveal = false } = {}) {
  const board = battleBoard();
  const panel = document.getElementById("battle-panel");
  if (!board || !panel || !window.htmx) {
    return;
  }
  setSelectionUrl(id);
  if (!id) {
    panel.dataset.selectedToken = ""; // at once: a tap on the map no longer moves the token
    markSelectedToken();
  }
  window.htmx
    .ajax("GET", id ? `${board.dataset.panelUrl}${id}/fiche` : board.dataset.adderUrl, {
      target: "#battle-panel",
      swap: "outerHTML",
    })
    .then(() => {
      const fresh = document.getElementById("battle-panel");
      if (reveal && fresh && fresh.dataset.selectedToken === id) {
        revealBattlePanel(fresh, !id);
      }
    });
}

document.addEventListener("pointerdown", (event) => {
  const token = event.target instanceof Element ? event.target.closest("[data-battle-dm] [data-battle-token]") : null;
  const board = token ? token.closest("[data-battle-dm]") : null;
  const grid = board ? board.querySelector("[data-battle-grid]") : null;
  if (!token || !grid || event.button !== 0 || dmBoard.dragging) {
    return;
  }
  event.preventDefault();
  const start = { x: event.clientX, y: event.clientY };
  const pointer = { x: start.x, y: start.y, frame: 0 };
  const from = token.parentElement === grid ? tokenCell(token) : null;
  const size = token.getBoundingClientRect();
  token.style.width = `${size.width}px`;
  token.style.height = `${size.height}px`;
  token.style.left = `${start.x}px`;
  token.style.top = `${start.y}px`;
  token.classList.add("is-dragging");
  dmBoard.dragging = token;
  if (from) {
    showTokenRange(grid, token);
  }
  const follow = (moveEvent) => {
    pointer.x = moveEvent.clientX;
    pointer.y = moveEvent.clientY;
    token.style.left = `${pointer.x}px`;
    token.style.top = `${pointer.y}px`;
    if (from && !pointer.frame) {
      pointer.frame = window.requestAnimationFrame(() => {
        pointer.frame = 0;
        if (dmBoard.dragging === token) {
          showDistance(board, grid, token, from, pointer.x, pointer.y);
        }
      });
    }
  };
  const finish = (endEvent) => {
    token.removeEventListener("pointermove", follow);
    token.removeEventListener("pointerup", finish);
    token.removeEventListener("pointercancel", finish);
    token.classList.remove("is-dragging");
    ["left", "top", "width", "height"].forEach((property) => token.style.removeProperty(property));
    dmBoard.dragging = null;
    dmBoard.dragEnd = performance.now();
    const label = grid.querySelector("[data-battle-distance]");
    if (label) {
      label.hidden = true;
    }
    placeBattleTokens(board);
    drawSelectedRange();
    if (endEvent.type === "pointercancel") {
      return;
    }
    const moved = Math.hypot(endEvent.clientX - start.x, endEvent.clientY - start.y) > 4;
    if (!moved && !from) {
      // A token of the strip: select it, then a tap on a square puts it there.
      const id = token.dataset.battleToken;
      selectBattleToken(id === selectedTokenId() ? "" : id);
      return;
    }
    if (!moved) {
      // A phone gives a tap beside a token to that token: the square really touched decides.
      const selected = boardToken(board, selectedTokenId());
      if (selected && !isOnToken(grid, token, start)) {
        const square = battleCell(grid, start.x, start.y, tokenSquares(selected));
        if (square) {
          moveBattleToken(board, grid, selected, square);
        }
      } else if (selectedTokenId() === token.dataset.battleToken) {
        turnBattleToken(board, token, endEvent.shiftKey ? 7 : 1);
      } else {
        selectBattleToken(token.dataset.battleToken);
      }
      return;
    }
    const cell = battleCell(grid, endEvent.clientX, endEvent.clientY, tokenSquares(token));
    if (cell) {
      moveBattleToken(board, grid, token, cell);
    }
  };
  token.setPointerCapture(event.pointerId);
  token.addEventListener("pointermove", follow);
  token.addEventListener("pointerup", finish);
  token.addEventListener("pointercancel", finish);
});

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const board = target ? battleBoard() : null;
  if (!board) {
    return;
  }
  const name = target.closest("[data-token-select]"); // the roster, or « Add Enemies » (empty id)
  if (name) {
    const id = name.dataset.tokenSelect;
    selectBattleToken(id === selectedTokenId() ? "" : id, { reveal: true });
    return;
  }
  const token = target.closest("[data-battle-token]");
  if (token) {
    if (event.detail === 0) {
      selectBattleToken(token.dataset.battleToken); // Enter or Space on a focused token
    }
    return;
  }
  // A tap on a square of the map itself: the selected token goes there (the phone way).
  if (target.matches("[data-battle-grid]") && performance.now() - dmBoard.dragEnd > 80) {
    const selected = boardToken(board, selectedTokenId());
    const cell = selected ? battleCell(target, event.clientX, event.clientY, tokenSquares(selected)) : null;
    if (cell) {
      moveBattleToken(board, target, selected, cell);
    }
  }
});

document.addEventListener("keydown", (event) => {
  const typing = event.target instanceof Element && event.target.matches("input, select, textarea");
  if (event.key === "Escape" && !event.defaultPrevented && !typing && battleBoard() && selectedTokenId()) {
    selectBattleToken("");
  }
});

// The board's sync: the hidden `#battle-sync` polls every 3 s and is copied onto the tokens. The
// grid itself is never swapped, so a drag is never cut.
function hasFocusedField(root) {
  const focused = document.activeElement;
  return (
    focused instanceof Element &&
    root.contains(focused) &&
    focused.matches('input:not([type="checkbox"]), select, textarea')
  );
}

// An answer that left the server before the DM's last save: the next one is right.
function syncIsStale() {
  return dmBoard.writes > 0 || dmBoard.syncStarted < dmBoard.lastWrite;
}

// Mark, name, size, picture and « hidden » of a token: adding, renaming, resizing or hiding an enemy
// changes tokens that stand on the map, and the map is never sent again.
function copyTokenLook(token, state) {
  const { mark, label, size, squares } = state.dataset;
  token.dataset.mark = mark;
  token.toggleAttribute("data-mark-long", mark.length > 1);
  token.dataset.squares = squares;
  const hidden = state.hasAttribute("data-hidden");
  token.toggleAttribute("data-hidden", hidden);
  token.title = hidden ? `${label} (hidden)` : label;
  token.setAttribute("aria-label", token.title);
  copyTokenIcon(token, state);
  Array.from(token.classList)
    .filter((name) => name.startsWith("battle-token--"))
    .forEach((name) => token.classList.remove(name));
  token.classList.add(`battle-token--${size}`);
}

function applyBattleSync() {
  if (syncIsStale()) {
    return;
  }
  const board = battleBoard();
  const sync = document.getElementById("battle-sync");
  const grid = board ? board.querySelector("[data-battle-grid]") : null;
  if (!sync || !grid) {
    return;
  }
  const states = new Map();
  sync.querySelectorAll("[data-token-state]").forEach((state) => states.set(state.dataset.tokenState, state));
  let outOfStep = sync.dataset.round !== board.dataset.round || sync.dataset.paused !== board.dataset.paused;
  grid.querySelectorAll("[data-battle-token]").forEach((token) => {
    const state = states.get(token.dataset.battleToken);
    if (token !== dmBoard.dragging && (!state || !tokenCell(state))) {
      outOfStep = true;
    }
  });
  states.forEach((state, id) => {
    board.querySelectorAll(`[data-move-readout="${id}"]`).forEach((readout) => {
      readout.textContent = state.dataset.readout;
      readout.classList.toggle("is-over", state.hasAttribute("data-over"));
    });
    board.querySelectorAll(`[data-token-swatch="${id}"]`).forEach((swatch) => copyTokenIcon(swatch, state));
    const token = boardToken(board, id);
    const cell = tokenCell(state);
    const onMap = token !== null && token.parentElement === grid;
    if (cell && !onMap && (token === null || token !== dmBoard.dragging)) {
      outOfStep = true;
    }
    if (!token) {
      return;
    }
    copyTokenLook(token, state);
    ["moveLeft", "moveBudget", "moveCounted"].forEach((key) => {
      if (key in state.dataset) {
        token.dataset[key] = state.dataset[key];
      } else {
        delete token.dataset[key];
      }
    });
    if (token === dmBoard.dragging || !onMap || !cell) {
      return;
    }
    setTokenCell(token, cell);
    if ("facing" in state.dataset) {
      token.dataset.facing = state.dataset.facing;
    } else {
      delete token.dataset.facing;
    }
  });
  // Another screen added, removed, defeated or reset something, or changed the round: start again
  // from the page, but never under the DM's hand (the next sync tries again).
  if (outOfStep && !dmBoard.dragging && !hasFocusedField(document)) {
    window.location.reload();
    return;
  }
  placeBattleTokens(board);
  drawSelectedRange();
  const controls = document.getElementById("battle-move-controls");
  const state = controls ? states.get(controls.dataset.token) : null;
  if (state && window.htmx && state.dataset.moveKey !== controls.dataset.moveKey && !hasFocusedField(controls)) {
    window.htmx.ajax("GET", `${board.dataset.panelUrl}${controls.dataset.token}/mouvement`, {
      target: "#battle-move-controls",
      swap: "outerHTML",
    });
  }
}

document.addEventListener("htmx:beforeRequest", (event) => {
  if (event.detail.elt?.id === "battle-sync") {
    dmBoard.syncStarted = performance.now();
  }
});

document.addEventListener("htmx:beforeSwap", (event) => {
  const target = event.detail.target;
  if (target?.id === "battle-sync" && syncIsStale()) {
    event.detail.shouldSwap = false;
  }
  // The panel scrolls on its own on wide screens: an action on the same token keeps its place.
  if (target?.id === "battle-panel") {
    dmBoard.panelTop = target.scrollTop;
    dmBoard.panelToken = target.dataset.selectedToken;
  }
});

// The player's own move (`[data-battle-player]`): Move tints the reach, a tap on a square drops a
// ghost, Move Here sends it. Never a drag: the page keeps scrolling under the thumb. The server
// decides (`movement.player_move`); this only guides the thumb, from the data of the own token and
// the tokens already in view.
const playerMove = { on: false, cell: null, stamp: "" };

function playerBoard() {
  const view = document.querySelector("[data-battle-player][data-window]");
  const bar = document.querySelector("[data-battle-move-bar]");
  const grid = view ? view.querySelector("[data-battle-grid]") : null;
  const own = grid ? grid.querySelector("[data-self]") : null;
  if (!bar || !own) {
    return null;
  }
  const left = Number.parseInt(view.dataset.moveLeft ?? "0", 10) || 0;
  const counted = view.hasAttribute("data-move-counted");
  const double = counted && bar.querySelector("[data-move-double]").checked;
  return { view, bar, grid, own, from: tokenCell(own), left, counted, double };
}

function playerStamp(board) {
  const data = board.view.dataset;
  return [data.window, data.selfCol, data.selfRow, board.left, board.counted].join("|");
}

function squareIsTaken(board, cell) {
  const size = tokenSquares(board.own);
  return Array.from(board.grid.querySelectorAll("[data-battle-token]")).some((token) => {
    const other = token === board.own ? null : tokenCell(token);
    const otherSize = tokenSquares(token);
    return (
      other !== null &&
      cell.col < other.col + otherSize &&
      other.col < cell.col + size &&
      cell.row < other.row + otherSize &&
      other.row < cell.row + size
    );
  });
}

function rangeIsCut(board, reach) {
  const cols = Number.parseInt(board.grid.dataset.cols, 10);
  const rows = Number.parseInt(board.grid.dataset.rows, 10);
  const edges = board.view.dataset.mapEdge || "";
  const { col, row } = board.from;
  return (
    (row - reach < 0 && !edges.includes("n")) ||
    (col + reach >= cols && !edges.includes("e")) ||
    (row + reach >= rows && !edges.includes("s")) ||
    (col - reach < 0 && !edges.includes("w"))
  );
}

function moveText(board, squares, cost, taken) {
  const { view, left, counted, double } = board;
  if (taken) {
    return "That square is occupied.";
  }
  if (cost > left) {
    return counted
      ? `Too far: ${metres(cost, view)}, you have ${metres(left, view)} left.`
      : `Too far: ${metres(cost, view)}, at most ${metres(left, view)} per move.`;
  }
  const costs = double ? ` (costs ${metres(cost, view)})` : "";
  const after = counted ? ` · ${metres(left - cost, view)} left after` : "";
  return `Move ${metres(squares, view)}${costs}${after}`;
}

function renderPlayerMove() {
  const bar = document.querySelector("[data-battle-move-bar]");
  if (!bar) {
    return;
  }
  const board = playerBoard();
  if (!board || !board.left) {
    playerMove.on = false;
  }
  if (!playerMove.on) {
    playerMove.cell = null;
    bar.hidden = true;
  }
  if (!board) {
    return;
  }
  const { view, grid, own, from, left, counted, double } = board;
  const { on, cell } = playerMove;
  const ghost = grid.querySelector("[data-battle-ghost]");
  const cut = view.querySelector("[data-move-cut]");
  const toggle = view.querySelector("[data-move-toggle]");
  if (toggle) {
    toggle.textContent = on ? "Done" : "Move";
    toggle.setAttribute("aria-pressed", String(on));
  }
  view.classList.toggle("is-moving", on);
  ghost.hidden = !cell;
  if (!on) {
    hideRange(grid);
    cut.hidden = true;
    return;
  }
  const reach = double ? Math.floor(left / 2) : left;
  drawRange(grid, from, reach);
  cut.hidden = !rangeIsCut(board, reach);
  bar.querySelector("[data-move-double-row]").hidden = !counted;
  bar.hidden = false;
  const text = bar.querySelector("[data-move-text]");
  const confirm = bar.querySelector("[data-move-confirm]");
  if (!cell) {
    text.textContent = "Tap a highlighted square.";
    confirm.disabled = true;
    return;
  }
  const squares = squaresBetween(from, cell);
  const cost = squares * (double ? 2 : 1);
  const taken = squareIsTaken(board, cell);
  const legal = cost <= left && !taken;
  text.textContent = moveText(board, squares, cost, taken);
  const half = tokenSquares(own) / 2;
  ghost.style.left = `${((cell.col + half) / Number(grid.dataset.cols)) * 100}%`;
  ghost.style.top = `${((cell.row + half) / Number(grid.dataset.rows)) * 100}%`;
  ghost.style.setProperty("--squares", String(tokenSquares(own)));
  ghost.classList.toggle("is-illegal", !legal);
  confirm.disabled = !legal;
  const fields = { col: cell.col, row: cell.row, de_col: from.col, de_row: from.row, fenetre: view.dataset.window };
  Object.entries(fields).forEach(([name, value]) => {
    bar.elements.namedItem(name).value = String(value);
  });
}

// After a swap of the map: the same own token with the same movement keeps the ghost, anything
// else drops it (and stays in move mode while movement is left, ready for the next leg).
function refreshPlayerMove() {
  const board = playerBoard();
  const stamp = board ? playerStamp(board) : "";
  if (stamp !== playerMove.stamp) {
    playerMove.stamp = stamp;
    playerMove.cell = null;
    const double = document.querySelector("[data-move-double]");
    if (double) {
      double.checked = false;
    }
  }
  renderPlayerMove();
}

document.addEventListener("click", (event) => {
  const target = event.target instanceof Element ? event.target : null;
  const board = target ? playerBoard() : null;
  if (!board) {
    return;
  }
  if (target.closest("[data-move-toggle]")) {
    playerMove.on = !playerMove.on;
    renderPlayerMove();
    return;
  }
  if (target.closest("[data-move-cancel]")) {
    playerMove.on = playerMove.cell !== null; // first the ghost, then the mode
    playerMove.cell = null;
    renderPlayerMove();
    return;
  }
  if (target.closest("[data-battle-grid]") !== board.grid) {
    return;
  }
  if (!playerMove.on) {
    if (target.closest("[data-self]")) {
      playerMove.on = true;
      renderPlayerMove();
    }
    return;
  }
  const cell = battleCell(board.grid, event.clientX, event.clientY, tokenSquares(board.own));
  if (cell && squaresBetween(board.from, cell) > 0) {
    playerMove.cell = cell;
    renderPlayerMove();
  }
});

document.addEventListener("change", (event) => {
  if (event.target instanceof Element && event.target.matches("[data-move-double]")) {
    renderPlayerMove();
  }
});

placeBattleTokens();
markSelectedToken();
refreshPlayerMove();
document.addEventListener("htmx:afterSettle", (event) => {
  placeBattleTokens();
  const target = event.detail.target?.id;
  if (target === "battle-view") {
    refreshPlayerMove();
  } else if (target === "battle-sync") {
    applyBattleSync();
  } else if (target === "battle-panel") {
    const panel = document.getElementById("battle-panel");
    if (panel && panel.dataset.selectedToken === dmBoard.panelToken) {
      panel.scrollTop = dmBoard.panelTop;
    }
    markSelectedToken();
  }
});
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

// Spell sub-groups (Cantrips, Level 1…, Rituals) start CLOSED on every page load (DM rule,
// 2026-12-05: only the user opens menus); no open state is remembered or reopened. The key
// the app used to keep before that rule is dropped once.
try {
  window.sessionStorage.removeItem("valhar-spell-groups");
} catch (error) {
  // Storage unavailable (private mode): nothing was stored.
}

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
