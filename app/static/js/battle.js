// Battles: tokens, routes, the DM's board and its sync, the player's move.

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
// « Token icon style » of battle.css decides how it is drawn.
const TOKEN_ICON = /^\/(mj|joueur)\/combat\/icones\/\d+\?v=[0-9a-f]{6,64}$/;

// Pictures of tokens by address: true once downloaded (or given up), else the <img> fetching it.
const tokenPictures = new Map();

// A token is drawn only once its picture is downloaded (`is-unpainted`: the CSS hides a figure and
// the shadow under its feet), at once and for good when this page has had that picture before.
function waitForTokenPicture(element, url) {
  const state = url ? tokenPictures.get(url) : true;
  element.classList.toggle("is-unpainted", state !== true);
  if (state !== undefined) {
    return;
  }
  const picture = new Image();
  const done = () => {
    tokenPictures.set(url, true);
    document.querySelectorAll("[data-battle-token].is-unpainted").forEach((token) => {
      token.classList.toggle("is-unpainted", token.dataset.icon !== url);
    });
  };
  picture.addEventListener("load", done);
  picture.addEventListener("error", done); // no picture to wait for: the token shows as it can
  tokenPictures.set(url, picture);
  picture.src = url;
}

function applyTokenIcon(element) {
  const url = TOKEN_ICON.test(element.dataset.icon || "") ? element.dataset.icon : "";
  const value = url ? `url("${url}")` : "";
  if (element.style.getPropertyValue("--token-icon") !== value) {
    element.style.setProperty("--token-icon", value);
  }
  if (element.hasAttribute("data-battle-token")) {
    waitForTokenPicture(element, url);
  }
}

function copyTokenIcon(element, state) {
  if (state.dataset.icon) {
    element.dataset.icon = state.dataset.icon;
  } else {
    delete element.dataset.icon;
  }
  // `disc` = a round portrait, `figure` = a cut-out standing on its square.
  if (state.dataset.icon && state.dataset.iconShape) {
    element.dataset.iconShape = state.dataset.iconShape;
  } else {
    delete element.dataset.iconShape;
  }
  applyTokenIcon(element);
}

// Where each token stood at the last drawing (this page only).
const tokenStood = new Map();

// A figure: a lower row passes in front, and it hops when it lands on another square (`data-side`,
// from the server, mirrors it).
function poseToken(grid, token, cell) {
  const id = token.dataset.battleToken;
  token.style.setProperty("--z", String(10 + cell.row + tokenSquares(token)));
  const stands = `${cell.col},${cell.row}`;
  if (tokenStood.has(id) && tokenStood.get(id) !== stands && token.dataset.iconShape === "figure") {
    token.classList.add("is-stepping");
    token.addEventListener("animationend", () => token.classList.remove("is-stepping"), { once: true });
  }
  tokenStood.set(id, stands);
}

// `data-covered`: a figure stands just below, its head hides the middle of this token.
function markCoveredTokens(grid) {
  const tokens = Array.from(grid.querySelectorAll("[data-battle-token]")).filter(tokenCell);
  const figures = tokens.filter((token) => token.dataset.iconShape === "figure");
  tokens.forEach((token) => {
    const { col, row } = tokenCell(token);
    const size = tokenSquares(token);
    const covered = figures.some((figure) => {
      const other = tokenCell(figure);
      return other.row === row + size && other.col < col + size && col < other.col + tokenSquares(figure);
    });
    token.toggleAttribute("data-covered", covered);
  });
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
        poseToken(grid, token, cell);
      }
    });
    markCoveredTokens(grid);
  });
  const discs = ["[data-battle-token]", "[data-token-swatch]", "[data-icon-preview]"];
  root.querySelectorAll(discs.map((disc) => `${disc}[data-color]`).join(", ")).forEach((token) => {
    if (TOKEN_COLOR.test(token.dataset.color)) {
      token.style.setProperty("--token-color", token.dataset.color);
    }
    applyTokenIcon(token);
  });
  const board = battleBoard();
  if (board) {
    markTurnButtons(board);
  }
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

// Side by side with nothing in the way: the DM's count when there is no route.
function straightSquares(from, to) {
  return Math.abs(to.col - from.col) + Math.abs(to.row - from.row);
}

// --- Routes: the twin of `app/services/battle/battle_paths.py` (tests/test_battle_paths.py runs both) ---

// What stands on a square or between two: nothing (0), or one of these. All of them stop a move.
// LOW is told apart on the DM's pages only; UNSEEN (« ? ») is a square out of the player's sight.
const TALL = 1;
const LOW = 2;
const UNSEEN = 3;
const SQUARE_MARKS = { ".": 0, "#": TALL, o: LOW, "?": UNSEEN };

// What the map blocks: `blocked` per square, `right` / `below` = a thin wall on that side of the
// square. `walls` is written « v 5 2-6;h 3 0-9 low » (the form of `services/battle/obstacles.py`).
function parseTerrain(cols, rows, blockedText, wallsText) {
  const size = cols * rows;
  const terrain = {
    cols,
    rows,
    blocked: new Uint8Array(size),
    right: new Uint8Array(size),
    below: new Uint8Array(size),
  };
  if (blockedText.length === size) {
    for (let index = 0; index < size; index += 1) {
      terrain.blocked[index] = SQUARE_MARKS[blockedText[index]] ?? TALL;
    }
  }
  for (const [, kind, line, first, last, low] of wallsText.matchAll(/([vh]) (\d+) (\d+)-(\d+)( low)?/g)) {
    for (let at = Number(first); at <= Number(last); at += 1) {
      if (kind === "v") {
        terrain.right[at * cols + Number(line) - 1] = low ? LOW : TALL;
      } else {
        terrain.below[(Number(line) - 1) * cols + at] = low ? LOW : TALL;
      }
    }
  }
  return terrain;
}

// Every route of a creature `side` squares wide from `start`. `held` / `slow` = a byte per square:
// creatures that stop it, creatures it crosses as Difficult Terrain; `double` = all of it is.
// `cost(cell)` in squares (null = no route), `fits(cell)` = the terrain lets it stand there,
// `path(cell)` = the squares of the route, both ends included.
function findRoutes(terrain, start, side, { held = null, slow = null, double = false } = {}) {
  const { cols, rows } = terrain;
  const blocked = terrain.blocked.slice();
  const right = terrain.right.slice();
  const below = terrain.below.slice();
  for (let dr = 0; dr < side; dr += 1) {
    for (let dc = 0; dc < side; dc += 1) {
      const index = (start.row + dr) * cols + start.col + dc;
      blocked[index] = 0; // what it already stands on never holds it back
      if (dc < side - 1) {
        right[index] = 0;
      }
      if (dr < side - 1) {
        below[index] = 0;
      }
    }
  }
  const touches = (mask, col, row) => {
    for (let dr = 0; dr < side; dr += 1) {
      for (let dc = 0; dc < side; dc += 1) {
        if (mask[(row + dr) * cols + col + dc]) {
          return true;
        }
      }
    }
    return false;
  };
  const inside = (col, row) => col >= 0 && row >= 0 && col + side <= cols && row + side <= rows;
  const stands = (col, row) => {
    if (!inside(col, row) || touches(blocked, col, row)) {
      return false;
    }
    for (let line = 0; line < side - 1; line += 1) {
      for (let at = 0; at < side; at += 1) {
        if (right[(row + at) * cols + col + line] || below[(row + line) * cols + col + at]) {
          return false;
        }
      }
    }
    return true;
  };
  const walled = (col, row, dc, dr) => {
    for (let at = 0; at < side; at += 1) {
      const wall = dc
        ? right[(row + at) * cols + (dc > 0 ? col + side - 1 : col - 1)]
        : below[(dr > 0 ? row + side - 1 : row - 1) * cols + col + at];
      if (wall) {
        return true;
      }
    }
    return false;
  };
  const price = (col, row) => (double || (slow !== null && touches(slow, col, row)) ? 2 : 1);
  const steps = [[1, 0], [-1, 0], [0, 1], [0, -1]];
  const home = start.row * cols + start.col;
  const stops = (index, col, row) => index !== home && held !== null && touches(held, col, row);
  const costs = new Int32Array(cols * rows).fill(-1);
  costs[home] = 0;
  const waves = [[home]]; // the squares at each cost: a step costs 1 or 2
  for (let cost = 0; cost < waves.length; cost += 1) {
    for (const index of waves[cost] || []) {
      const col = index % cols;
      const row = (index - col) / cols;
      if (costs[index] !== cost || stops(index, col, row)) {
        continue;
      }
      for (const [dc, dr] of steps) {
        if (!stands(col + dc, row + dr) || walled(col, row, dc, dr)) {
          continue;
        }
        const target = (row + dr) * cols + col + dc;
        const total = cost + price(col + dc, row + dr);
        if (costs[target] < 0 || total < costs[target]) {
          costs[target] = total;
          waves[total] = waves[total] || [];
          waves[total].push(target);
        }
      }
    }
  }
  const cost = ({ col, row }) => {
    const found = inside(col, row) ? costs[row * cols + col] : -1;
    return found < 0 ? null : found;
  };
  // Backwards from the end, straight on whenever that is as short: the fewest bends to read.
  const path = (cell) => {
    if (cost(cell) === null) {
      return null;
    }
    const cells = [cell];
    let heading = null;
    while (cells[0].col !== start.col || cells[0].row !== start.row) {
      const { col, row } = cells[0];
      const before = costs[row * cols + col] - price(col, row);
      heading = (heading ? [heading, ...steps] : steps).find(([dc, dr]) => {
        const index = (row - dr) * cols + col - dc;
        return (
          inside(col - dc, row - dr) &&
          costs[index] === before &&
          !stops(index, col - dc, row - dr) &&
          !walled(col - dc, row - dr, dc, dr)
        );
      });
      if (!heading) {
        return null;
      }
      cells.unshift({ col: col - heading[0], row: row - heading[1] });
    }
    return cells;
  };
  return { cost, fits: ({ col, row }) => stands(col, row), path };
}

// --- End of the routes ---

function gridTerrain(grid) {
  const { cols, rows, blocked = "", walls = "" } = grid.dataset;
  return parseTerrain(Number(cols), Number(rows), blocked, walls);
}

const TOKEN_SIZES = ["tiny", "small", "medium", "large", "huge", "gargantuan"];

// `movement.crosses`: a creature of one's own side or a Tiny one never stops a move, one two sizes
// apart is crossed as Difficult Terrain, any other one stops it.
function tokenCrossing(mover, other) {
  const sameSide = mover.hasAttribute("data-enemy") === other.hasAttribute("data-enemy");
  if (sameSide || other.dataset.size === "tiny") {
    return "free";
  }
  const [own, its] = [mover, other].map((token) => TOKEN_SIZES.indexOf(token.dataset.size));
  return Math.abs(own - its) >= 2 ? "slow" : "held";
}

function tokensOverlap(cell, size, other, otherSize) {
  return (
    cell.col < other.col + otherSize &&
    other.col < cell.col + size &&
    cell.row < other.row + otherSize &&
    other.row < cell.row + size
  );
}

// The routes of a token among the tokens of its grid (`movement.routes_of`). A hidden enemy never
// changes a character's route.
function tokenRoutes(grid, token, double = false) {
  const terrain = gridTerrain(grid);
  const { cols, rows } = terrain;
  const start = tokenCell(token);
  const side = tokenSquares(token);
  const masks = { held: new Uint8Array(cols * rows), slow: new Uint8Array(cols * rows) };
  grid.querySelectorAll("[data-battle-token]").forEach((other) => {
    const cell = other === token ? null : tokenCell(other);
    const size = tokenSquares(other);
    const unseen = other.hasAttribute("data-hidden") && !token.hasAttribute("data-enemy");
    if (!cell || unseen || tokensOverlap(start, side, cell, size)) {
      return;
    }
    const mask = masks[tokenCrossing(token, other)];
    for (let row = cell.row; mask && row < Math.min(cell.row + size, rows); row += 1) {
      mask.fill(1, row * cols + cell.col, row * cols + Math.min(cell.col + size, cols));
    }
  });
  return findRoutes(terrain, start, side, { ...masks, double });
}

// The square a dragged token would land on; null = none.
function markTarget(grid, cell, side = 1) {
  const mark = grid.querySelector("[data-battle-target]");
  if (!mark) {
    return;
  }
  mark.hidden = !cell;
  if (cell) {
    mark.style.left = `${(cell.col / Number(grid.dataset.cols)) * 100}%`;
    mark.style.top = `${(cell.row / Number(grid.dataset.rows)) * 100}%`;
    mark.style.setProperty("--squares", String(side));
  }
}

// The route as a thin dotted line from centre to centre; null = none.
function drawRoute(grid, cells, side = 1, bad = false) {
  const layer = grid.querySelector("[data-battle-route]");
  if (!layer) {
    return;
  }
  const shown = cells !== null && cells.length > 1;
  layer.toggleAttribute("hidden", !shown);
  if (!shown) {
    return;
  }
  layer.setAttribute("viewBox", `0 0 ${grid.dataset.cols} ${grid.dataset.rows}`);
  layer.setAttribute("preserveAspectRatio", "none");
  layer.classList.toggle("is-illegal", bad);
  const points = cells.map(({ col, row }) => `${col + side / 2},${row + side / 2}`).join(" ");
  layer.querySelectorAll("polyline").forEach((line) => line.setAttribute("points", points));
}

// Blocked squares and thin walls over the map: the editor, and the board's « Show Obstacles ».
function drawObstacles(grid, terrain) {
  const layer = grid.querySelector("[data-obstacle-layer]");
  const { cols, rows, blocked, right, below } = terrain;
  const heights = { [TALL]: { squares: "", walls: "" }, [LOW]: { squares: "", walls: "" } };
  const add = (value, kind, path) => {
    if (value) {
      heights[value][kind] += path;
    }
  };
  for (let row = 0; row < rows; row += 1) {
    for (let col = 0; col < cols; col += 1) {
      const index = row * cols + col;
      add(blocked[index], "squares", `M${col} ${row}h1v1h-1z`);
      add(right[index], "walls", `M${col + 1} ${row}v1`);
      add(below[index], "walls", `M${col} ${row + 1}h1`);
    }
  }
  layer.setAttribute("viewBox", `0 0 ${cols} ${rows}`);
  layer.setAttribute("preserveAspectRatio", "none");
  [["tall", TALL], ["low", LOW]].forEach(([name, value]) => {
    layer.querySelector(`[data-obstacle-squares="${name}"]`).setAttribute("d", heights[value].squares);
    layer.querySelector(`[data-obstacle-walls="${name}"]`).setAttribute("d", heights[value].walls);
  });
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

// « Turn Left » / « Turn Right » / « Automatic » of the panel. A choice lasts until the figure
// moves; the server finds the automatic side (`movement.sides_of`), the sync brings it.
async function turnBattleToken(board, token, side) {
  const before = { side: token.dataset.side, turned: token.dataset.turned || "" };
  token.dataset.turned = side === "auto" ? "" : side;
  token.dataset.side = side === "auto" ? before.side : side;
  markTurnButtons(board);
  if (!(await postToken(board, token, "/orientation", { side }))) {
    Object.assign(token.dataset, before);
    markTurnButtons(board);
  }
  requestBattleSync();
}

// The panel's group says which of the three is active.
function markTurnButtons(board) {
  const group = board.querySelector("[data-token-turn]");
  const token = group ? boardToken(board, group.dataset.tokenTurn) : null;
  if (token) {
    group.hidden = token.dataset.iconShape !== "figure" || !tokenCell(token);
    const active = token.dataset.turned || "auto";
    group.querySelectorAll("[data-turn]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.turn === active));
    });
  }
}

// Shown at once, saved behind, put back when the save fails. The sync then brings the numbers.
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
  }
  requestBattleSync();
}

// « 6 m · 3 m left » beside the pointer while a placed token is dragged, with its route drawn.
// `routes` = what it could reach when the drag began. Without a route the squares are counted
// straight, side by side: the DM moves where he wants.
function showDistance(board, grid, token, from, routes, x, y) {
  const label = grid.querySelector("[data-battle-distance]");
  if (!label) {
    return;
  }
  const side = tokenSquares(token);
  const cell = battleCell(grid, x, y, side);
  if (!cell) {
    label.hidden = true;
    drawRoute(grid, null);
    return;
  }
  const route = routes.cost(cell);
  const distance = route ?? straightSquares(from, cell);
  const left = Number.parseInt(token.dataset.moveLeft ?? "", 10);
  const counted = token.hasAttribute("data-move-counted") && Number.isFinite(left) && !isFreeMove();
  const over = counted && distance > left;
  let text = route === null ? `No route · ${metres(distance, board)} straight` : metres(distance, board);
  if (over) {
    text += ` · ${metres(distance - left, board)} over`;
  } else if (counted) {
    text += ` · ${metres(left - distance, board)} left`;
  }
  label.textContent = text;
  label.classList.toggle("is-over", over);
  label.hidden = false;
  const half = label.offsetWidth / 2 + 4; // whole on a narrow screen too
  label.style.left = `${Math.max(half, Math.min(window.innerWidth - half, x))}px`;
  label.style.top = `${y}px`;
  drawRoute(grid, routes.path(cell), side, over);
}

// One selection: `#battle-panel[data-selected-token]` says which token (empty: the panel is the
// « Add Enemies » picker); this marks it on the map, in the strip and in the roster.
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

// A square belongs to the token standing on it: a figure's head over another token's square never
// steals the tap. Over an empty square it stays the figure's.
function tokenUnderPointer(element, x, y) {
  const token = element.closest("[data-battle-dm] [data-battle-token]");
  const grid = token ? token.closest("[data-battle-grid]") : null;
  if (!grid || isOnToken(grid, token, { x, y })) {
    return token;
  }
  const tokens = Array.from(grid.querySelectorAll("[data-battle-token]"));
  return tokens.find((other) => isOnToken(grid, other, { x, y })) || token;
}

document.addEventListener("pointerdown", (event) => {
  const token = event.target instanceof Element ? tokenUnderPointer(event.target, event.clientX, event.clientY) : null;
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
  let routes = null; // found at the first real move, once for the whole drag
  const follow = (moveEvent) => {
    pointer.x = moveEvent.clientX;
    pointer.y = moveEvent.clientY;
    token.style.left = `${pointer.x}px`;
    token.style.top = `${pointer.y}px`;
    if (!pointer.frame) {
      pointer.frame = window.requestAnimationFrame(() => {
        pointer.frame = 0;
        if (dmBoard.dragging !== token) {
          return;
        }
        markTarget(grid, battleCell(grid, pointer.x, pointer.y, tokenSquares(token)), tokenSquares(token));
        if (from) {
          routes ??= tokenRoutes(grid, token);
          showDistance(board, grid, token, from, routes, pointer.x, pointer.y);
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
    drawRoute(grid, null);
    markTarget(grid, null);
    placeBattleTokens(board);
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
      } else if (selectedTokenId() !== token.dataset.battleToken) {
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
  const obstacles = target.closest("[data-obstacles-toggle]");
  if (obstacles) {
    const grid = board.querySelector("[data-battle-grid]");
    const shown = obstacles.getAttribute("aria-pressed") !== "true";
    obstacles.setAttribute("aria-pressed", String(shown));
    document.querySelector("[data-obstacles-edit]").hidden = !shown;
    drawObstacles(grid, gridTerrain(grid));
    grid.querySelector("[data-obstacle-layer]").toggleAttribute("hidden", !shown);
    return;
  }
  const turn = target.closest("[data-token-turn] [data-turn]");
  if (turn) {
    const turned = boardToken(board, turn.parentElement.dataset.tokenTurn);
    if (turned) {
      turnBattleToken(board, turned, turn.dataset.turn);
    }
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
  token.dataset.size = size;
  const hidden = state.hasAttribute("data-hidden");
  token.toggleAttribute("data-hidden", hidden);
  // Concentration badge (DM board only): what the creature concentrates on, in the title too.
  const focus = state.dataset.concentrating || "";
  if (focus) {
    token.dataset.concentrating = focus;
  } else {
    delete token.dataset.concentrating;
  }
  token.title = (hidden ? `${label} (hidden)` : label) + (focus ? ` · Concentrating on ${focus}` : "");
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
  let outOfStep = ["round", "paused", "sight", "obstacles"].some((key) => sync.dataset[key] !== board.dataset[key]);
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
    token.dataset.side = state.dataset.side;
    token.dataset.turned = state.dataset.turned || "";
  });
  // Another screen added, removed, defeated or reset something, changed the round or the obstacles: start again
  // from the page, but never under the DM's hand (the next sync tries again).
  if (outOfStep && !dmBoard.dragging && !hasFocusedField(document)) {
    window.location.reload();
    return;
  }
  placeBattleTokens(board);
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

// The player's own move (`[data-battle-player]`): Move, then a tap on any square drops a ghost and
// shows the route or why not, Move Here sends it. Never a drag: a drag moves the map
// (battle-stage.js, which also says what is a tap). The server decides (`movement.player_move`);
// this only guides the thumb, from the data of the own token, the tokens and the squares in sight.
const playerMove = { on: false, cell: null, stamp: "" };

function playerBoard() {
  const view = document.querySelector("[data-battle-player][data-vision]");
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
  return [data.vision, data.selfCol, data.selfRow, board.left, board.counted].join("|");
}

function squareIsTaken(board, cell) {
  return Array.from(board.grid.querySelectorAll("[data-battle-token]")).some((token) => {
    const other = token === board.own ? null : tokenCell(token);
    return other !== null && tokensOverlap(cell, tokenSquares(board.own), other, tokenSquares(token));
  });
}

function squareIsDark(terrain, cell, side) {
  for (let row = cell.row; row < cell.row + side; row += 1) {
    for (let col = cell.col; col < cell.col + side; col += 1) {
      if (terrain.blocked[row * terrain.cols + col] === UNSEEN) {
        return true;
      }
    }
  }
  return false;
}

// The line of the move bar for a tapped square, the route to draw and whether it can be made.
function plannedMove(board, cell) {
  const { view, left, counted } = board;
  const refused = (text) => ({ text, path: null, legal: false });
  if (squareIsDark(gridTerrain(board.grid), cell, tokenSquares(board.own))) {
    return refused("You cannot see that square: get closer first.");
  }
  if (squareIsTaken(board, cell)) {
    return refused("That square is occupied.");
  }
  const routes = tokenRoutes(board.grid, board.own, board.double);
  if (!routes.fits(cell)) {
    return refused("That square is blocked.");
  }
  const path = routes.path(cell);
  if (!path) {
    return refused("No way there from here, as far as you can see.");
  }
  const cost = routes.cost(cell);
  const squares = path.length - 1;
  const length = metres(squares, view);
  const costs = cost > squares ? ` (costs ${metres(cost, view)})` : "";
  if (cost > left) {
    const limit = counted ? `you have ${metres(left, view)} left` : `at most ${metres(left, view)} per move`;
    return { text: `Too far: the way there is ${length}${costs}, ${limit}.`, path, legal: false };
  }
  const after = counted ? ` · ${metres(left - cost, view)} left after` : "";
  return { text: `Move ${length}${costs}${after}`, path, legal: true };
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
  const { view, grid, own, from, counted } = board;
  const { on, cell } = playerMove;
  const ghost = grid.querySelector("[data-battle-ghost]");
  const toggle = document.querySelector("[data-move-toggle]");
  if (toggle) {
    toggle.textContent = on ? "Done" : "Move";
    toggle.setAttribute("aria-pressed", String(on));
  }
  view.classList.toggle("is-moving", on);
  ghost.hidden = !cell;
  if (!on) {
    drawRoute(grid, null);
    return;
  }
  bar.querySelector("[data-move-double-row]").hidden = !counted;
  bar.hidden = false;
  const text = bar.querySelector("[data-move-text]");
  const confirm = bar.querySelector("[data-move-confirm]");
  if (!cell) {
    text.textContent = "Tap the square you want to reach.";
    confirm.disabled = true;
    drawRoute(grid, null);
    return;
  }
  const { text: message, path, legal } = plannedMove(board, cell);
  text.textContent = message;
  drawRoute(grid, path, tokenSquares(own), !legal);
  const half = tokenSquares(own) / 2;
  ghost.style.left = `${((cell.col + half) / Number(grid.dataset.cols)) * 100}%`;
  ghost.style.top = `${((cell.row + half) / Number(grid.dataset.rows)) * 100}%`;
  ghost.style.setProperty("--squares", String(tokenSquares(own)));
  ghost.classList.toggle("is-illegal", !legal);
  confirm.disabled = !legal;
  const fields = { col: cell.col, row: cell.row, de_col: from.col, de_row: from.row, vision: view.dataset.vision };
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
});

// A tap on the player's map, told by battle-stage.js (`element` = what the finger touched first).
function tapPlayerMap(element, x, y) {
  const board = playerBoard();
  if (!board) {
    return;
  }
  if (!playerMove.on) {
    if (element.closest("[data-self]") || isOnToken(board.grid, board.own, { x, y })) {
      playerMove.on = true;
      renderPlayerMove();
    }
    return;
  }
  const cell = battleCell(board.grid, x, y, tokenSquares(board.own));
  if (cell && straightSquares(board.from, cell) > 0) {
    playerMove.cell = cell;
    renderPlayerMove();
  }
}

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

