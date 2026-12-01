---
name: autolayout-fix
description: Apply auto layout safely to frames the audit classified as V-safe/H-safe (and V-check/H-check once the gap is confirmed), verified by clone-apply-measure. Use when the designer asks to convert, fix or apply auto layout. Run autolayout-audit first.
---

# Auto layout fix

Talk to the designer in the chat language. Needs the list from `autolayout-audit`; if
there is none for this scope, run that audit first.

## Rules

- Convert only `V-safe` / `H-safe`. `V-check` / `H-check` only after the designer confirms the gap
  (propose the median gap). Never touch `LAYERED` or `MIXED` without the designer: for MIXED, offer to
  wrap each group in its own frame first.
- Skip insides of instances, shape-only frames, icons, status bars.
- Ask before a large change (>50 frames) and say that Figma undo works per exec, so a
  chunk of <=25 frames undoes as one step.
- One exec = one transaction. Chunks of <=25, ~10 s, `h.ck()` each iteration. Name yourself with `FIGMOSHA_AGENT` if other agents may write.

## Per frame: clone, apply, measure

1. Clone the frame onto the page, away from the design: `const c = node.clone(); figma.currentPage.appendChild(c); c.x = -100000;`
   (not into the parent: an auto layout parent would reflow around the clone). Child positions are
   relative to the frame, so they compare the same anywhere. Remove every clone when you are done.
2. Record every child's `x, y, width, height` on the original.
3. Apply AL to the clone, in the right order (AGENTS.md): `layoutMode` first, then sizing, spacing, padding, alignment.
   Measure the values from real positions, do not guess:
   - gap = the (equal) gap between neighbours; padding = distance from the frame edge to the first/last child;
   - cross-axis alignment from the children: all at the start edge = `MIN`, centered = `CENTER`, end = `MAX`;
   - frame sizing: keep size (`FIXED`) unless it was clearly content-sized; text that was sized to its content hugs (`textAutoResize = "HEIGHT"` or `"WIDTH_AND_HEIGHT"`), never leave fixed text inside AL.
4. Compare each child's `x, y, width, height` with the recorded ones: max delta `<= 0.6` px = OK, 0.6-2.5 = NEAR, more = FAIL.
5. OK: keep the clone's settings and apply them to the original (or swap the clone in and remove the original). NEAR: ask the designer. FAIL: `clone.remove()`, leave the original, report it.

```js
// apply to a frame that is already in the tree; `kids` are sorted along the axis
async function applyAL(f, dir, gap, pad, cross) {      // dir "VERTICAL" | "HORIZONTAL"
  f.layoutMode = dir;                                   // 1. layoutMode first
  f.primaryAxisSizingMode = "FIXED";                    // keep the size
  f.counterAxisSizingMode = "FIXED";
  f.itemSpacing = gap;                                  // 2. spacing
  [f.paddingTop, f.paddingRight, f.paddingBottom, f.paddingLeft] = pad;
  f.primaryAxisAlignItems = "MIN";
  f.counterAxisAlignItems = cross;                      // "MIN" | "CENTER" | "MAX"
  for (const c of f.children) if (c.type === "TEXT" && c.textAutoResize === "NONE")
    c.textAutoResize = "HEIGHT";                        // fixed text becomes hug-height
}
const drift = (a, b) => Math.max(...a.map((r, i) =>
  Math.max(...["x", "y", "width", "height"].map(k => Math.abs(r[k] - b[i][k])))));
```

Set `layoutSizingHorizontal/Vertical = "FILL"` on a child only when its width/height matched the parent's inner size.

## Other fixes, only on request

- Odd gap/padding: round to the nearest integer (or token).
- Negative gap: ask; often overlapping cards that need `layoutPositioning = "ABSOLUTE"`.
- Detached status bar: replace with an instance of the file's component, picking the variant/mode that matches the parent (light/dark); confirm the component with the designer.
- Overflow: fix per case (child to FILL, hug text, or clip) and tell the designer what you chose.

## Report

Before/after counts per category (frames converted, NEAR, FAIL, skipped LAYERED/MIXED),
the FAIL ids, and anything you did beyond the plan. Verify by measuring (re-read the nodes),
not by screenshots. Tell the designer which ids to eyeball.
