# SubNyx Local GUI Design System

The official SubNyx logo at `assets/logo.png` is the visual source of truth.

- Dimensions: 1254 x 1254
- SHA256: `e74ba08813eacc4848d7274301cf5c10e94ade7573d52ba77ef5ca9caddcdcba`
- Product promises carried into the interface: privacy, structure preserving,
  subtitle focused.

## Visual direction

The interface uses a quiet midnight workspace with precise electric-blue and
violet focus accents, plus teal for safe/healthy states. The logo is displayed
clearly in the navigation/first-run experience but is not stretched into a
background or repeated decoratively. Glows are restrained to focus, progress,
and primary actions so long subtitle jobs remain comfortable to monitor.

## Design tokens

```css
:root {
  --nyx-void: #030617;
  --nyx-night: #070b22;
  --nyx-panel: #0d1430;
  --nyx-panel-raised: #121b3d;
  --nyx-line: #253161;
  --nyx-line-soft: #192348;
  --nyx-text: #f6f8ff;
  --nyx-muted: #9ba7cf;
  --nyx-blue: #4e7dff;
  --nyx-cyan: #31c8ff;
  --nyx-violet: #8a62ff;
  --nyx-teal: #2de2ad;
  --nyx-warning: #ffc968;
  --nyx-danger: #ff6685;
  --nyx-radius-sm: 8px;
  --nyx-radius: 14px;
  --nyx-radius-lg: 20px;
}
```

## Typography and density

- Use offline system fonts: `Segoe UI Variable`, `Segoe UI`, `Inter`, sans-serif.
- Use tabular numbers for cue progress, tokens, cost, time, and track identifiers.
- Default body text is 15–16 px with comfortable line height.
- Avoid all-uppercase body copy; reserve spaced capitals for short section labels.
- Basic mode fits one translation decision per row. Advanced/Expert controls use
  progressive disclosure rather than compressed forms.

## Interaction language

- Blue/violet: selected navigation, focus, active translation.
- Teal: configured, structurally valid, completed successfully.
- Amber: completed with warnings, literal/free-provider quality, user attention.
- Rose: failed, unsafe, missing requirement, destructive action.
- Never communicate state through color alone; include an icon/label and text.
- Motion is limited to progress and short state changes and respects
  `prefers-reduced-motion`.

## Core components

- Persistent left navigation on desktop and compact top navigation on narrow
  screens.
- A focused Translate workspace, not a generic statistics dashboard.
- Provider/model selectors show readiness inline before a job starts.
- Track rows expose codec, language, title, default/forced state, and stable IDs.
- Basic, Advanced, and Expert control tiers.
- Durable job cards expose stage, progress, provider/model, usage, warnings, and
  clear pause/stop/resume actions.
- Source and translation review uses direction-aware panes so RTL display never
  mutates stored subtitle text.

## Accessibility baseline

- Visible keyboard focus with a cyan/violet outline independent of glow.
- Minimum 44 px primary pointer targets.
- Semantic labels and error summaries tied to fields.
- Contrast checked for text, disabled controls, badges, and focus states.
- Keyboard-only Translate workflow must be part of release acceptance.
