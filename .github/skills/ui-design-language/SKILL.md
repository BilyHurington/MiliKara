---
name: ui-design-language
description: "Apply the MiliKara frontend UI design language when changing pages, components, layout, spacing, typography, color, tabs, buttons, cards or dialogs. Use when the user references VoltAgent/awesome-design-md, Linear DESIGN.md, or asks for a UI restyle/consistency pass."
user-invocable: true
---

# MiliKara UI Design Language

## Purpose

Keep every MiliKara frontend change visually consistent. The project follows the
**Linear** design analysis from
[VoltAgent/awesome-design-md](https://github.com/VoltAgent/awesome-design-md):

- Collection: https://github.com/VoltAgent/awesome-design-md
- Source DESIGN.md: https://github.com/VoltAgent/awesome-design-md/blob/main/design-md/linear.app/DESIGN.md

That repo is a **reference only** — do not add it as a runtime dependency, fetch it at
runtime, or copy proprietary fonts/assets. MiliKara already has the same token shape in
`frontend/src/index.css`; apply the rules through those semantic tokens.

## Token Mapping

MiliKara's semantic tokens (`frontend/src/index.css`) are the implementation of the
Linear surface ladder:

| Linear role | MiliKara token / utility |
| --- | --- |
| canvas #010102 / inverse white | `bg-canvas` |
| surface-1 … surface-4 | `bg-surface`, `bg-surface-2`, `bg-surface-3` |
| hairline / hairline-strong | `border-line`, `border-line-strong` |
| ink / ink-muted / ink-subtle | `text-fg`, `text-muted`, `text-subtle` |
| single lavender accent | `--c-accent` via `text-accent`, `bg-accent`, `bg-accent-soft` |
| success | `text-ok`, `bg-ok-soft` |
| 12px card radius | `rounded-xl` (cards/panels) |
| 8px control radius | `rounded-lg` (buttons/inputs) |
| mono for IDs/times | `font-mono` + `.tabular` |

Never write literal hex colors in components. Never add a second brand color.
Semantic colors (`ok` / `warn` / `danger` / `info`) are only for status.

## Rules

1. **Single accent, used scarcely.** Accent is for the primary CTA, focus rings and the
   active tab/selection. Ordinary toolbar actions use `secondary`, `outline` or `ghost`.
2. **Surface + hairline instead of decoration.** Hierarchy comes from the canvas →
   surface → surface-2 ladder and 1px borders. No gradients, spotlight cards or large
   drop shadows on the app canvas.
3. **4px spacing scale.** Prefer 4 / 8 / 12 / 16 / 24. Dense toolbars use 6–8px gaps.
4. **Radius scale.** 8px for buttons/inputs, 12px for panels/cards, 6–8px for
   tabs/segmented bars. Never pill-shaped buttons.
5. **Dense typography.**
   - Body 12.5–13px; captions 11–12px.
   - Titles 17px/600 with `tracking-[-0.01em]`.
   - Meta labels 11px/500 with `tracking-[0.06em]`–`[0.08em]`.
   - Times/IDs use `font-mono` + `tabular`; mono is not for prose.
6. **Quiet chrome.** Toolbars and secondary panels are neutral; the content (waveform,
   lyrics, timing data) should stand out, not the surrounding controls.
7. **Responsive by wrapping, not squeezing.** Toolbars use `flex-wrap`; labels get
   `whitespace-nowrap`; long rows scroll or wrap instead of compressing text. Hide
   non-essential topbar actions below `lg` rather than letting them overflow the viewport.
8. **Compose primitives.** Use `frontend/src/components/ui` (`Button`, `Tabs`, `Badge`,
   `Card`, `Progress`, `Dialog` …). Add a variant to the primitive instead of one-off
   styles. `Tabs variant="solid"` is the Linear-like segmented bar used in 人工检查.

## References In The App

- `frontend/src/index.css` — tokens, light/dark themes, focus ring.
- `frontend/src/components/ui/index.tsx` — primitives and variants.
- `frontend/src/components/shell/Topbar.tsx` — Log/progress popover, responsive topbar.
- `frontend/src/pages/Review.tsx` and `pages/review/*` — dense review workspace
  (solid tabs, two-row left-aligned action toolbar, metadata grid, progress banner).

## Workflow For A UI Change

1. Read the target component and the primitives it already uses; reuse tokens/variants.
2. Change spacing/typography/color through utility classes backed by tokens.
3. Check both light and dark themes (no hard-coded colors).
4. Check a narrow width (~820px) and a wide width (~1440px): controls must not overflow;
   text must not be squeezed; popovers stay inside the viewport.
5. Verify with:
   - `cd frontend && npx tsc -b --noEmit` (or `npm run typecheck`)
   - the related Vitest files, e.g. `src/pages/pages.test.tsx`, `src/components/ui/ui.test.tsx`
   - `npm run build` / `node_modules/vite/bin/vite.js build` — rebuilds
     `kara_align/web/static`, which `milikara serve` serves.
6. If the served app is already running, reload it; Python changes need a service
   restart, static asset changes do not.
