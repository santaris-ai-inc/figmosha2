---
name: autolayout-audit
description: Read-only audit of auto layout in a selection, a page or the whole Figma file, classifying frames by how safely they can convert. Use when the designer asks to check, audit or review auto layout, overflow, spacing or detached status bars. Never changes the file.
---

# Auto layout audit (read-only)

Talk to the designer in the chat language. This skill never writes to the file: no
`appendChild`, no property sets, no clones. Fixing is the `autolayout-fix` skill.

## 1. Scope

Use what the message says: the selection, a page, or the whole file. Default: the
selection (`h.sel()`), else the current page. For the whole file, loop over pages and load
each with `await page.loadAsync()`. Say which scope you took.

## 2. Survey (chunks, `--parallel`)

Read-only scripts only, so pass `--parallel`. Keep each exec ~10 s: walk one page or <=25
top-level frames per call, call `h.ck()` each iteration, and return counts plus ids, never
trees. Collect candidates with `findAll` over the scope.

Skip, do not count:
- anything inside an INSTANCE (`n.parent` chain contains an instance);
- frames that only hold shapes/vectors, icons, and status bars (see below);
- frames with fewer than 2 children (except overflow checks).

## 3. Categories

1. **Overflow**: a child sticks out of its parent (`child.x < 0`, `x + w > parent.width`, same for y; not for absolute children or scroll rails), or a fixed-size frame clips its content.
2. **Negative gap**: `layoutMode !== "NONE"` and `itemSpacing < 0`.
3. **Root frames without AL**: top-level screens/boards (parent is a page) with `layoutMode === "NONE"`.
4. **Frames without AL**: non-root frames, 2+ children, `layoutMode === "NONE"`.
5. **Fixed text inside AL**: TEXT in an AL frame with `textAutoResize === "NONE"` (should hug height, or fill width + hug height).
6. **Odd gap / odd padding**: decimal `itemSpacing` or `padding*` (e.g. 7.5, 0.33).
7. **Absolute children**: `child.layoutPositioning === "ABSOLUTE"` in an AL frame (list them; often intentional).
8. **Groups that should be frames**: GROUP with 2+ children whose children line up in a row/column.
9. **Detached status bars**: frames named like a status bar (5-ish stacked children, device width) that are not instances. Recommend replacing with a real instance with the right variant/mode (light/dark) of the file's component.

## 4. Classify the frames without AL

From the real child positions (sort by y for a column, by x for a row):

- `V-safe` / `H-safe`: children form one column/row, no overlap, equal gaps. Safe to convert.
- `V-check` / `H-check`: one column/row but gaps differ. Convertible after choosing the gap.
- `MIXED`: grid, wrap, or nested groups (e.g. text left + value right in a column). Needs grouping into sub-frames first.
- `LAYERED`: children overlap (background + content, badge on photo, camera, widgets). Usually keep absolute.

```js
// returns the axis and gaps for a frame without AL, or the reason it is not linear
const kids = node.children.filter(c => c.visible);
const col = [...kids].sort((a, b) => a.y - b.y), row = [...kids].sort((a, b) => a.x - b.x);
const gaps = (s, p, d) => s.slice(1).map((c, i) => +(c[p] - s[i][p] - s[i][d]).toFixed(1));
const gv = gaps(col, "y", "height"), gh = gaps(row, "x", "width");
const linear = g => g.every(v => v >= 0);          // negative = overlap = LAYERED
// V if gv is linear; H if gh is linear; both linear only for 1 child.
// "safe" when max(g) - min(g) <= 0.6, else "check".
```

## 5. Report

Short, in the chat: a table of counts per category (and per page when the scope is large),
then the top ~10 offenders with node ids and a one-line note each (`need 178 have 170`,
`gap -14`, `9 kids 370x150`). Add the classification split (V-safe, H-safe, V-check, H-check,
MIXED, LAYERED). Do not paste every row: offer to list a category in full.

Then offer next steps: convert the safe ones (`autolayout-fix`), review overflow items by
hand, replace detached status bars. Call out items that look wrong in the design itself
(clipped text, pills over edges) separately from AL status.

Only if the designer agrees, record findings worth keeping (counts, known intentional
exceptions) in the project context with `h.projectSet`; never write it unasked.
