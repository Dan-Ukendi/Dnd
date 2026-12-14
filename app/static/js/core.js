// Every page: service worker, panels, image viewer, tabs, #hash links, trees, filters, HTMX life cycle.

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

