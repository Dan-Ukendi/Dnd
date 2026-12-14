// Shops: the player's Shop tab and the DM's shop page.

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

