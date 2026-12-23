---
name: max-visible-browser-use
description: Operate the user's actual browser through visible, natural, efficient interactions using the session's existing browser and computer-use tools. Use this skill whenever the user requests actual browser interaction: opening or navigating to a website, searching, clicking, hovering, scrolling, selecting text, typing into web forms, uploading or downloading, capturing a browser screenshot, or working inside a signed-in browser session, even when the user does not name the skill or say computer use.
metadata:
  opencode/autoinvoke: true
---

# Max Visible Browser Use

Use the max-visible-browser-use skill whenever the user requests actual browser interaction.

This skill coordinates tools the session already has. It is not a browser controller or a new agent: do not build scripts, daemons, or parallel automation stacks that duplicate existing browser or computer-use capabilities. Visibility matters because the user can watch, intervene, and take over. Real pointer and keyboard actions are slower than APIs, so use them only where the user's actual browser must be driven, and use direct tools everywhere else.

## 1. Discover the tools you actually have

- Prefer a connected browser tool or connector when the session exposes one (for example OpenCode's browser capability, a browser MCP server, or an extension bridge). Use it for DOM-aware steps such as reading page text, navigating, filling forms, and waiting for load state when it operates the right browser and tab. Follow that tool's own instructions and permission model.
- For visible native input, use the computer-use tool that is actually available. In this OpenCode setup on macOS, the Peekaboo CLI (`/opt/homebrew/bin/peekaboo`) is installed and provides screenshots, accessibility inspection, pointer movement, clicks, scrolling, typing, key presses, and app/window control. At first use, check `peekaboo --version` and `peekaboo permissions`.
- Load existing browser or computer-use skills only when they are exposed in the current session. If a tool name from another harness is not present, do not pretend it is; use the equivalent tool that is present. Do not invent capabilities.
- Use native OpenCode tools, connectors, MCP servers, or direct file operations for steps that do not need visible browser interaction: parsing downloaded files, moving or compressing files, reading public APIs, or calculations. Use the browser when the task depends on the rendered page, a signed-in session, or the user's own browser state.
- If no available tool can reach the requested browser or window, say so plainly. Never simulate browser activity or invent results.

## 2. Workflow

### Step 1: Identify the website and the right window or tab

- Confirm the target site, starting point, desired end state, and any action with real-world side effects before acting.
- Inspect the running apps and windows, for example `peekaboo app list --json` and `peekaboo window list --app "Google Chrome" --json`, or the browser tool's tab list. Record the browser window bounds and tab strip so screen coordinates are anchored to the right window.
- Reuse the user's existing signed-in session when the task is authorized for that account. Do not sign out, switch accounts, or change credentials.
- Work in a new tab that you open unless the user pointed to a specific existing tab or asked you to use it. Keep a list of tabs and windows you opened; leave pre-existing tabs, windows, and unsaved work untouched.
- Verify which app is frontmost before sending keyboard input. Bring the intended app forward deliberately when needed (for example `peekaboo app focus "Google Chrome" --foreground --json`).

### Step 2: Observe the actual page before acting

- Capture a fresh screenshot, and pair it with accessibility, DOM, or OCR information when available. With Peekaboo:
  - Whole display including the front window: `peekaboo see --mode screen --no-elements --path "$WORK/before.png" --json`
  - Accessibility tree for a specific app or window: `peekaboo see --app "Google Chrome" --tree --json` (add `--ocr` for text recognition, `--window-title` to target a window)
  - Save screenshots to a task temp directory, then inspect the saved image. A screenshot is evidence, not decoration.
- Read the layout and locate the exact target. Check that clicking there cannot hit a neighboring control (for example a tab's close button instead of the tab title, or a destructive icon next to a link).
- If the target is not visible or not found, reassess: scroll, expand, or focus the right area and look again. Do not click guessed coordinates repeatedly.

### Step 3: Move, click, scroll, select, and type

- When the user should see pointer interaction, move with smooth motion to the target before clicking: `peekaboo move --at X,Y --smooth --foreground --json`, then `peekaboo click --at X,Y --foreground --json`. The click supports `--double`, `--triple`, `--right`, and `--modifiers`.
- Know the coordinate basis. With no `--app` or `--window-*` target, `--at X,Y` is a global display point; with a target window, Peekaboo treats coordinates as target-relative unless `--global` is used. Derive coordinates from a fresh capture or window listing rather than hardcoding them.
- Hover where a menu or tooltip must open; scroll the page area and confirm the result. Example: `peekaboo scroll --direction down --amount 6 --foreground --json`. Scroll units vary by route, so inspect the next screenshot instead of assuming a fixed distance.
- Use normal browser keyboard shortcuts where they are clearer and faster: `cmd+t` for a new tab, `cmd+l` to focus the address bar, `cmd+w` to close the current task-owned tab, `cmd+f` to find, `Return` and `Escape` for submission and dismissal. Send them with `peekaboo press "cmd+l" --foreground --json`.
- Verify focus before typing. Click the intended field, then confirm the visible caret, selection highlight, or active outline and that the correct window is frontmost. Type with `peekaboo type "text" --foreground --json`, or use `peekaboo paste "text" --foreground --json` when a clipboard paste is appropriate (it restores the previous clipboard content).
- To replace existing field content, select it first (for example `cmd+a`) instead of appending blindly. For a known URL, a new tab plus `cmd+l`, typing the URL, and `Return` is usually more reliable than hunting for a link.
- Keep foreground actions sequential. After each click, key press, or scroll, look at the result before deciding the next action.

### Step 4: Wait for real page changes and verify outcomes

- Wait for an actual loading signal: a browser tool's load state, a URL or title change, an expected element appearing, or the loading indicator disappearing in a fresh screenshot. Avoid arbitrary sleeps; when a short pause is unavoidable, keep it bounded and observe afterward.
- After navigation or any significant change, take a fresh screenshot or page snapshot and verify the outcome against the intent before continuing. Confirm that new tabs, dialogs, permission prompts, or redirects are what you expect.
- Foreground `type`, `press`, and `click` calls can return `success: false` or `outcome.state: dispatched_unverified` because global events cannot be acknowledged by the target. That is not proof of failure. Verify in the screenshot or accessibility/DOM state first; retry only after re-observing so you do not duplicate text or clicks.
- If a step fails, reassess from fresh evidence: dismiss an overlay with `Escape`, scroll to bring the target into view, check for a newly opened tab or dialog, or navigate directly via the address bar. Never blind-retry the same click. Try at most a small number of alternative approaches (up to three), logging what changed each time.
- Read concrete values from the actual rendered page or page text, not from memory. If you need page text, use the browser tool, or select and copy the visible text and read the clipboard. Capture a requested screenshot only after the correct page has fully loaded and is visible.
- Finish by verifying every requested artifact or state: URL, title, values, saved files, open tabs, and folder structure. Report what was actually observed.

### Step 5: Respect the user, permissions, and the website

- The user may move the mouse while you are reasoning or working in the background. Do not fight the pointer. If the user says Stop or takes control of the mouse or keyboard, pause foreground input immediately; resume the same task only when control is returned. Before resuming, re-observe the screen and confirm the page state.
- Respect permission prompts, sign-in walls, two-factor prompts, CAPTCHAs, and protected information. Ask the user to complete credentials or verification when needed; never bypass authentication or anti-automation controls. Do not fabricate activity, impersonate a human, or claim unverified success.
- Treat links from email, messages, or unknown documents as suspicious. Inspect the real destination before following a link, never send credentials to an unexpected host, and respect site approvals or refusals.
- Ask before destructive, financial, or externally visible actions unless the user has already authorized them. Stay within the requested site, account, and files; do not modify unrelated files or settings.
- Once the required information and artifacts from a task-owned tab are verified and no further use is planned, close that tab rather than accumulating unused tabs. Keep any tab the user explicitly requested, still needs, or has unsaved work. Close only the tabs and windows you opened for the task. On macOS, activate the right browser window and press `cmd+w` on each task-owned tab, checking the tab strip after each close. Do not quit apps that were already running before the task; quit only apps you launched yourself. Leave the desktop in the state the user expects.

## 3. Peekaboo quick reference (macOS)

| Goal | Command |
| --- | --- |
| Check permissions | `peekaboo permissions` |
| List apps | `peekaboo app list --json` |
| List windows for an app | `peekaboo window list --app "Google Chrome" --json` |
| Bring an app forward | `peekaboo app focus "Google Chrome" --foreground --json` |
| Capture the full screen | `peekaboo see --mode screen --no-elements --path "$WORK/screen.png" --json` |
| Read an app's accessibility tree | `peekaboo see --app "Google Chrome" --tree --json` |
| Move the pointer smoothly | `peekaboo move --at X,Y --smooth --foreground --json` |
| Click | `peekaboo click --at X,Y --foreground --json` |
| Scroll | `peekaboo scroll --direction down --amount 6 --foreground --json` |
| Press keys | `peekaboo press "cmd+l" --foreground --json` |
| Type text | `peekaboo type "text" --foreground --json` |
| Paste text | `peekaboo paste "text" --foreground --json` |

Notes:
- Screen Recording, Accessibility, and Event Synthesizing permissions are needed for the full toolset. If a permission is missing, report it and ask the user; do not try to bypass it.
- Use `--json` when you need structured delivery evidence, and always confirm the real effect with a fresh observation.
- Store working screenshots and logs in a temporary task directory, not in the user's folders. Write final artifacts only where the user asked.

## 4. Report actual results

When the task is done, state what was actually observed: the site and URL or title, actions taken, key values with their source, and full paths of files created. Report failed actions, recovery attempts, and anything left unresolved. If an action was not performed or its outcome could not be verified, say so instead of presenting it as complete.
