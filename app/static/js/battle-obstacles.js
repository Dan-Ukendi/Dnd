// The obstacle editor of a battle map (DM).

// --- Obstacle editor (the DM's map page) -----------------------------------------------------------
// `[data-obstacle-bar]` is the toolbar and the form, `[data-obstacle-grid]` the squares. Squares: the
// first square touched says whether the stroke blocks or frees. Thin Walls: the nearest side of the
// touched square, then along that line. « Low » changes what both draw: an obstacle one sees over
// (`LOW` of battle.js). Save sends the whole drawing (`dm_map_obstacles`).

const OBSTACLE_HINTS = {
  squares: "Tap a square to block it or free it, or drag over several.",
  walls: "Tap the line between two squares to add or remove a thin wall, or drag along it.",
  move: "Drag to move the view.",
};
const OBSTACLE_ZOOMS = [1, 1.5, 2, 3, 4, 5];
const obstacleEditor = { terrain: null, tool: "squares", low: false, zoom: 0, undo: [], stroke: null, dirty: false };

function obstacleParts() {
  const bar = document.querySelector("[data-obstacle-bar]");
  const grid = document.querySelector("[data-obstacle-grid]");
  return bar && grid ? { bar, grid, view: grid.closest("[data-obstacle-view]") } : null;
}

function copyTerrain(terrain) {
  const { blocked, right, below } = terrain;
  return { ...terrain, blocked: blocked.slice(), right: right.slice(), below: below.slice() };
}

function renderObstacleEditor() {
  const { bar, grid } = obstacleParts();
  const { terrain, tool, low, undo, zoom } = obstacleEditor;
  bar.querySelectorAll("[data-obstacle-tool]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.obstacleTool === tool));
  });
  bar.querySelector("[data-obstacle-low]").setAttribute("aria-pressed", String(low));
  bar.querySelector("[data-obstacle-hint]").textContent = OBSTACLE_HINTS[tool];
  bar.querySelector("[data-obstacle-undo]").disabled = undo.length === 0;
  bar.querySelector('[data-obstacle-zoom="-1"]').disabled = zoom === 0;
  bar.querySelector('[data-obstacle-zoom="1"]').disabled = zoom === OBSTACLE_ZOOMS.length - 1;
  grid.dataset.tool = tool;
  drawObstacles(grid, terrain);
}

// The middle of the view stays in the middle.
function zoomObstacles(level) {
  const { view } = obstacleParts();
  const x = view.scrollLeft + view.clientWidth / 2;
  const y = view.scrollTop + view.clientHeight / 2;
  const ratio = OBSTACLE_ZOOMS[level] / OBSTACLE_ZOOMS[obstacleEditor.zoom];
  obstacleEditor.zoom = level;
  view.style.setProperty("--zoom", String(OBSTACLE_ZOOMS[level]));
  view.scrollLeft = x * ratio - view.clientWidth / 2;
  view.scrollTop = y * ratio - view.clientHeight / 2;
  placeBattleTokens(view);
}

function openObstacleEditor() {
  const { bar, grid, view } = obstacleParts();
  Object.assign(obstacleEditor, { terrain: gridTerrain(grid), tool: "squares", low: false, undo: [], stroke: null, dirty: false });
  bar.hidden = false;
  view.classList.add("is-editing");
  grid.querySelector("[data-obstacle-layer]").removeAttribute("hidden");
  // Squares large enough for a finger from the start, from the top-left corner.
  const wanted = 24 / (grid.clientWidth / Number(grid.dataset.cols));
  const level = OBSTACLE_ZOOMS.findIndex((zoom) => zoom >= wanted);
  zoomObstacles(level < 0 ? OBSTACLE_ZOOMS.length - 1 : level);
  view.scrollTo(0, 0);
  renderObstacleEditor();
  bar.scrollIntoView({ block: "start" });
}

function closeObstacleEditor() {
  const { bar, grid, view } = obstacleParts();
  zoomObstacles(0);
  obstacleEditor.terrain = null;
  obstacleEditor.dirty = false;
  bar.hidden = true;
  view.classList.remove("is-editing");
  delete grid.dataset.tool;
  grid.querySelector("[data-obstacle-layer]").setAttribute("hidden", "");
}

// The thin wall nearest to the pointer; inside a stroke, the one of its line beside the pointer.
function wallUnder(grid, event, stroke) {
  const rect = grid.getBoundingClientRect();
  const { cols, rows } = obstacleEditor.terrain;
  const x = ((event.clientX - rect.left) / rect.width) * cols;
  const y = ((event.clientY - rect.top) / rect.height) * rows;
  const upright = stroke ? stroke.kind === "v" : Math.abs(x - Math.round(x)) <= Math.abs(y - Math.round(y));
  const line = stroke ? stroke.line : Math.round(upright ? x : y);
  const at = Math.floor(upright ? y : x);
  const [width, length] = upright ? [cols, rows] : [rows, cols];
  const found = line > 0 && line < width && at >= 0 && at < length;
  return found ? { kind: upright ? "v" : "h", line, at } : null;
}

// What a stroke that begins on `value` draws: with « Low », low obstacles (a tall one becomes low) or
// nothing over a low one; without it, tall ones or nothing over any.
function strokeValue(value) {
  if (obstacleEditor.low) {
    return value === LOW ? 0 : LOW;
  }
  return value ? 0 : TALL;
}

function paintWalls(grid, event) {
  const { terrain, stroke } = obstacleEditor;
  const wall = wallUnder(grid, event, stroke);
  if (!wall) {
    return;
  }
  const { kind, line } = wall;
  const mask = kind === "v" ? terrain.right : terrain.below;
  const index = (at) => (kind === "v" ? at * terrain.cols + line - 1 : (line - 1) * terrain.cols + at);
  const { at, value } = stroke || { at: wall.at, value: strokeValue(mask[index(wall.at)]) };
  for (let step = Math.min(at, wall.at); step <= Math.max(at, wall.at); step += 1) {
    mask[index(step)] = value;
  }
  obstacleEditor.stroke = { ...wall, value };
}

function paintSquares(grid, event) {
  const { terrain, stroke } = obstacleEditor;
  const cell = battleCell(grid, event.clientX, event.clientY);
  if (!cell) {
    return;
  }
  const index = (col, row) => row * terrain.cols + col;
  const { cell: last, value } = stroke || { cell, value: strokeValue(terrain.blocked[index(cell.col, cell.row)]) };
  // Every square between two events: a fast finger skips none.
  const steps = Math.max(Math.abs(cell.col - last.col), Math.abs(cell.row - last.row), 1);
  for (let step = 0; step <= steps; step += 1) {
    const col = Math.round(last.col + ((cell.col - last.col) * step) / steps);
    const row = Math.round(last.row + ((cell.row - last.row) * step) / steps);
    terrain.blocked[index(col, row)] = value;
  }
  obstacleEditor.stroke = { cell, value };
}

function paintObstacles(grid, event) {
  if (obstacleEditor.tool === "walls") {
    paintWalls(grid, event);
  } else {
    paintSquares(grid, event);
  }
  drawObstacles(grid, obstacleEditor.terrain);
}

// The written form of `services/battle/obstacles.py`.
function writeObstacles({ cols, rows, blocked, right, below }) {
  const lines = [];
  const walls = [];
  const height = (value) => (value === LOW ? " low" : "");
  for (let row = 0; row < rows; row += 1) {
    const squares = blocked.subarray(row * cols, (row + 1) * cols);
    lines.push(Array.from(squares, (value) => ".#o"[value]).join(""));
    for (let col = 0; col < cols; col += 1) {
      if (right[row * cols + col]) {
        walls.push(`v ${col + 1} ${row}${height(right[row * cols + col])}`);
      }
      if (below[row * cols + col]) {
        walls.push(`h ${row + 1} ${col}${height(below[row * cols + col])}`);
      }
    }
  }
  return { grid: lines.join(" "), walls: walls.join(";") };
}

document.addEventListener("pointerdown", (event) => {
  const grid = event.target instanceof Element ? event.target.closest("[data-obstacle-grid]") : null;
  if (!grid || !obstacleEditor.terrain || event.button !== 0 || !event.isPrimary) {
    return;
  }
  const { view } = obstacleParts();
  const pan = obstacleEditor.tool === "move";
  if (pan && event.pointerType !== "mouse") {
    return; // a finger scrolls the view by itself
  }
  event.preventDefault();
  const before = copyTerrain(obstacleEditor.terrain);
  let last = { x: event.clientX, y: event.clientY };
  const draw = (moveEvent) => {
    if (pan) {
      view.scrollBy(last.x - moveEvent.clientX, last.y - moveEvent.clientY);
      last = { x: moveEvent.clientX, y: moveEvent.clientY };
    } else {
      paintObstacles(grid, moveEvent);
    }
  };
  const finish = (endEvent) => {
    grid.removeEventListener("pointermove", draw);
    grid.removeEventListener("pointerup", finish);
    grid.removeEventListener("pointercancel", finish);
    if (endEvent.type === "pointercancel") {
      obstacleEditor.terrain = before;
    } else if (obstacleEditor.stroke) {
      obstacleEditor.undo.push(before);
      obstacleEditor.dirty = true;
    }
    obstacleEditor.stroke = null;
    renderObstacleEditor();
  };
  grid.setPointerCapture(event.pointerId);
  grid.addEventListener("pointermove", draw);
  grid.addEventListener("pointerup", finish);
  grid.addEventListener("pointercancel", finish);
  if (!pan) {
    paintObstacles(grid, event);
  }
});

document.addEventListener("click", (event) => {
  const button = event.target instanceof Element ? event.target.closest("button") : null;
  if (!button || !obstacleParts()) {
    return;
  }
  if (!obstacleEditor.terrain) {
    if (button.matches("[data-obstacle-open]")) {
      openObstacleEditor();
    }
    return;
  }
  const { obstacleTool, obstacleZoom } = button.dataset;
  if (button.matches("[data-obstacle-cancel]")) {
    closeObstacleEditor();
    return;
  }
  if (obstacleTool) {
    obstacleEditor.tool = obstacleTool;
  } else if (button.matches("[data-obstacle-low]")) {
    obstacleEditor.low = !obstacleEditor.low;
  } else if (obstacleZoom) {
    const level = obstacleEditor.zoom + Number(obstacleZoom);
    zoomObstacles(Math.max(0, Math.min(OBSTACLE_ZOOMS.length - 1, level)));
  } else if (button.matches("[data-obstacle-undo]")) {
    obstacleEditor.terrain = obstacleEditor.undo.pop() || obstacleEditor.terrain;
  } else if (button.matches("[data-obstacle-clear]")) {
    obstacleEditor.undo.push(copyTerrain(obstacleEditor.terrain));
    ["blocked", "right", "below"].forEach((mask) => obstacleEditor.terrain[mask].fill(0));
    obstacleEditor.dirty = true;
  } else {
    return;
  }
  renderObstacleEditor();
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form instanceof HTMLFormElement && form.matches("[data-obstacle-bar]") && obstacleEditor.terrain) {
    const written = writeObstacles(obstacleEditor.terrain);
    form.elements.namedItem("grille").value = written.grid;
    form.elements.namedItem("murs").value = written.walls;
    obstacleEditor.dirty = false;
  }
});

window.addEventListener("beforeunload", (event) => {
  if (obstacleEditor.dirty) {
    event.preventDefault();
  }
});

if (obstacleParts() && new URLSearchParams(window.location.search).has("obstacles")) {
  openObstacleEditor();
}

