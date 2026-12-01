---
name: layer-naming
description: Audit layer names against the project's naming rules (or the file's dominant convention) and, on request, rename in chunks. Use when the designer asks to check, clean up or rename layers, or to find default names like "Frame 123".
---

# Layer naming

Talk to the designer in the chat language.

## 1. Find the rules

```js
const ctx = h.project().context || "";   // look for a Rules / Naming section
return ctx;
```

Follow the rules the designer wrote (language, case, separators, prefixes, how screens,
components and variants are named). If there are none, infer the dominant convention from
the file (sample names per page and per node type: case, separator such as `/` or `-`,
language) and **ask before renaming anything**: state the convention you inferred and
let the designer confirm or correct it. Offer to save the confirmed rule in the project
context (`h.projectSet`) only if they agree.

## 2. Audit (read-only, `--parallel`)

Scope: selection, page or file as the message says; default selection, else current page.
Chunk per page or <=25 top-level frames, `h.ck()` each iteration, skip insides of
instances (their names come from the main component), return counts and ids only.

Flag:
- **Default names**: `/^(Frame|Group|Rectangle|Ellipse|Vector|Line|Text|Component|Instance|Section|Polygon|Star)\s?\d*$/`. Text layers
  that follow their content are fine; flag them only if the rules say so.
- **Mixed language** (e.g. some Vietnamese, some English) and **mixed case/separators** against the rule.
- Duplicates among siblings where names should be unique (screens, variants).
- Names that contradict the content (a frame called "Button" holding an image).

```js
const DEF = /^(Frame|Group|Rectangle|Ellipse|Vector|Line|Polygon|Star|Component|Section)\s?\d*$/;
const hits = scope.findAll(n => !isInsideInstance(n) && DEF.test(n.name)).map(n => ({ id: n.id, name: n.name }));
```

(Write `isInsideInstance` as a loop over `n.parent` up to the page checking `type === "INSTANCE"`.)

Report in the chat: a small table (counts per kind of problem, per page for big scopes), top
offenders with ids, and the proposed names for a sample. Offer to rename.

## 3. Rename (only when asked)

- Propose the mapping first for anything non-mechanical: a name derived from the role
  (parent name, content, layout, text), never a blind counter. Confirm with the designer.
- Rename in chunks of <=25 per exec, `h.ck()` each iteration, one exec = one transaction
  (Figma undo works per exec). Ask before changing >50 layers.
- Only change `name`. Do not rename main components or variant properties without asking:
  they propagate to instances and may break scripts and handoff.
- Report renamed vs skipped counts and the ids you left alone.
