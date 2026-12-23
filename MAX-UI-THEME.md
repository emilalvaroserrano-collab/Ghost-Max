# Max OS UI theme contract
Use the existing main workspace as the single source of visual truth. Import `web/max-theme.css` after page CSS. Keep the existing theme and use semantic variables (`--bg`, `--panel-solid`, `--panel-2`, `--text`, `--muted`, `--line`, `--accent`) instead of page-specific colors.

| Component | Desktop | Mobile |
|---|---:|---:|
| Header height | 44 px | 56 px |
| Header title | 14 px, semibold | 14 px, semibold |
| Header control height/width | 30 px | 38 px (34 px below 350 px) |
| Header icon | 16 px | 18 px (17 px below 350 px) |
| Body / captions | 13 / 12 px | 13 / 12 px |
| Panel corner / gap | 11 / 12 px | 11 / 12 px |

New pages: use `.max-theme-header`, `.max-theme-title`, `.max-theme-icon`, `.max-theme-button`, `.max-theme-panel` and `.max-theme-caption`. Use consistent sizes even as state changes. Bound long content with panels rather than stretching typography or cards. On phones use a single column and 16 px editable fields to avoid browser auto-zoom. Keep icons individually meaningful and add accessible labels. Do not show an enabled control for an unimplemented action.

Example:
```html
<header class="max-theme-header">
  <h2 class="max-theme-title">Page name</h2>
  <button type="button" class="max-theme-icon" aria-label="Back">←</button>
</header>
<section class="max-theme-panel">
  <p class="max-theme-caption">Current status</p>
  <button type="button" class="max-theme-button">Action</button>
</section>
```
Verify at 320, 390, 500, 820, 1150 and 1440 px. Keep the emergency Stop red, and do not change action affordances or focus/keyboard behavior solely to match the theme.
