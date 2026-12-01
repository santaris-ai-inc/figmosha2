---
name: project-context
description: Draft or refresh the shared project context of the open Figma file (pages, variables, styles, components, naming), then save it with h.projectSet. Use when the designer asks to set up, draft or update the project context.
---

# Project context

The project context is a short brief stored in the Figma file. Every agent that opens the
file reads it before it starts, so it should hold what an agent would otherwise have to
rediscover each time. Keep it under ~8 kB: facts and rules, not an inventory.

## 1. Read what is there

```js
return h.project()   // {context, skills, meta}
```

If a context exists, update it: keep what the designer wrote, fix what the file now
contradicts, add what is missing. Never drop a rule the designer wrote by hand.

## 2. Survey the file (read-only, chunked)

Run small read-only execs with `--parallel`, each returning only counts and names:

- Pages: name and what each one is for (screens, components, foundations, archive…).
- Variables: collections, their modes, how variables are named (`color/bg/primary`…).
- Styles: text and color styles that are still used.
- Components: the component sets that matter (buttons, inputs, status bar…), and the
  library they come from if they are remote (`getMainComponentAsync()` → `remote`).
- Naming: how frames and layers are named (language, case, separators).
- Layout habits: auto layout or not, spacing values that recur, grids.

Do not dump trees. Sample a few frames per page when pages are large.

## 3. Write the brief

Markdown, in the designer's chat language, with these sections when they apply:

```markdown
## File
What this file is, which product, which pages hold what.

## Design system
Library and local collections; which variables to bind for color, spacing, radius;
text styles to use.

## Components
Key components and how to use them (variants, which property does what).

## Rules
Naming, auto layout, things to always or never do. Only rules the file shows or
the designer stated.

## Open questions
What you could not tell from the file.
```

## 4. Save, then report

```js
await h.projectSet({ context: TEXT })
```

The designer can open it under Settings → Project context and edit it. Tell them in two
or three lines what you wrote and what is in Open questions. No secrets in the context:
everyone with the file can read it.
