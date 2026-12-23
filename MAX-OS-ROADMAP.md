# MAX OS — Product feature roadmap

The product baseline supplied by Master E on 2026-12-23. Max OS is a native macOS companion and mobile PWA: Gemini Live stays the real-time voice/screen orchestrator, OpenCode runs operator and coding jobs, and Peekaboo is the native computer-use layer. The user chooses the operator model independently from the voice. Keep the existing amber-pink visual style, emergency stop, and single visible workspace. Do not modify unrelated codebases such as MTS.

Status legend: **Verified** = real deployed behavior tested; **Partial** = components exist but the complete requested experience is not implemented or tested; **Planned** = not yet implemented. A roadmap check is not a release claim.

## Existing foundations

- [x] Native macOS arm64 companion DMG v1.0 published; requires an existing Max backend and macOS grants.
- [x] Desktop workspace, collapsible sidebar, responsive mobile PWA, chat history, Gemini voice/independent operator picker.
- [x] Scheduled Tasks UI; five templates and genuine scheduler with Run/Pause/Resume/Remove; read-only Max workspace coding jobs.
- [x] OpenCode Tools settings: model integrations, compatible local skills discovery/import, MCP connectors, config/reload controls.
- [x] ChatGPT and Claude account integrations via official OpenCode flows; 19 MCP connector presets with independent authorization.
- [ ] Complete native OpenCode → Peekaboo tool bridge: macOS grants required; staged worker not deployed. Preserve stop behavior and fresh target verification.
- [ ] Consolidate deployed runtime differences and committed source before the next release; never replace the running backend wholesale with untested changes.

## Feature inventory and acceptance

| Feature | Status | Acceptance criteria |
|---|---|---|
| Multi-project window: one window, one project per codebase | Planned | Select and explicitly authorize repo roots; each native project window is scoped to its own repo, threads, settings, terminal, branch and artifacts. |
| Parallel tasks across projects | Partial | Independent OpenCode task queues exist, but only one authorized Max codebase currently. Concurrent jobs must isolate project/worktree context and show live progress and cancellation. |
| Worktree support | Planned | Create named Git worktrees for parallel changes, show actual branch/path/status, close only after dirty-state check; never discard changes implicitly. |
| Automations | Verified | Existing Scheduled Tasks runs daily/interval jobs, Pause/Resume/Remove and records results; extend to project-scoped tasks and execution history. |
| Built-in Git: diff pane, stage, commit, push | Planned | Real Git diffs, file/hunk staging, editable commit message, explicit push target and verification; no credential exposure. |
| PR feedback handling | Planned | Authorized provider connection, fetch PR/review comments, map to files, generate proposed fixes and verify before posting/pushing. |
| Code review | Partial | Read-only OpenCode review template works as a task path; add dedicated review findings pane, file/line evidence and severity. |
| Record & Replay (macOS) | Partial | Activity log can save action sequences as routines and replay them. Add user-demonstrated recording, redact secrets, verify each replay target, export compatible SKILL.md with user review. |
| Memory | Partial | Persistent chat/voice context exists; add visible preferences/corrections management, project scoping, edit/remove and privacy controls. |
| Skills shared across app, CLI and IDE extension | Partial | OpenCode-compatible local skills discovery and user-selected import implemented; verify cross-project/IDE sync, portable references and explicit reload. |
| IDE sync | Planned | Pair only selected IDE/project, sync authorized threads, active files, diff and session updates without duplicating changes. |
| Built-in browser with allowed/blocked lists | Planned | Native browser surface, domain policy enforced before navigation including redirects, per-project permissions and user-visible handoff. |
| Computer use installed as a plugin | Partial | Native Peekaboo bridge present; verify required OS grants, OpenCode tool restrictions and full observe-act-verify actions, interrupt/stop. |
| Chrome plugin for signed-in browser tasks | Planned | User-installed/approved browser extension with scoped tabs and permissions, no credential extraction or bypass; exact tab targeting. |
| Image generation | Planned | Provider-integrated generation, explicit user request, image preview/download and artifact persistence. |
| Sidebar with plans, sources, task summaries | Partial | Chat history and activity exist; add actual per-thread plan, attributed sources and task summaries linked to worker events. |
| Artifacts | Planned | Persist generated files, documents and code previews by project/thread; safe view, open, export and delete. |
| Integrated terminal | Partial | Operator can execute via OpenCode; add real terminal pane with selectable project/worktree cwd, process lifecycle, user-controlled approvals. |
| Markdown/code editing with inline annotations and selected-text revision | Planned | Real editor with diff, selection, anchored annotations and intentional apply/undo. |
| Editable goals in composer | Planned | Save goal per thread, display/edit it in composer, include in authorized model context, support clear and revisions. |
| Forked-conversation links | Planned | Fork immutable previous-turn reference, preserve source thread link and isolated context; verify navigation. |
| Personality settings: Friendly or Pragmatic | Partial | Natural Taglish voice prompt configured; add persistent user-selectable presets without changing model/voice identity. |
| Themes, accent/text colors, UI/code fonts | Partial | Current warm glass theme deployed; add persisted theme, accessible contrast and font controls. |
| Animated pets | Planned | Optional non-distracting UI companion; reduced-motion and disable options. |
| Command menu (Cmd+Shift+P or Cmd+K) | Verified in desktop web view | Search and invoke real existing commands, keyboard navigation, Escape closes menu without interrupting Live. |
| Thread search (Cmd/Ctrl+G) | Verified in desktop web view | Expand sidebar if collapsed, focus real history search, filter without changing history. |
| Settings (Cmd+,) | Verified in desktop web view | Open actual Settings, not a placeholder; existing integrations and permissions remain accessible. |
| config.toml advanced options | Planned | Max-specific validated TOML advanced configuration, map to existing OpenCode JSON where appropriate; secure values stored separately. |
| Deep links | Planned | Native maxos URL routing for new threads, existing thread, settings, skills, and authorized remote connections; validate route targets. |
| Slash commands including /goal flag | Planned | Command registry, explicit config gate for /goal, accurate thread-scoped goal handling, no conflicting speaker/operator semantics. |

## Implementation sequence

1. **Workspace navigation foundation:** command palette, thread search, and settings shortcut are implemented and browser-tested; native macOS shortcut retest remains. Mobile layout preserved.
2. **Project registry and isolation:** user-authorized repo picker, native per-codebase windows, thread/project IDs, parallel task queues, project/worktree locks. Keep the Max-only workspace boundary until this is verified.
3. **Git and collaboration workspace:** diff, stage, commit/push, worktrees, code review, PR feedback. Explicit destructive or external actions and permissions. Test on disposable repo first.
4. **Agent operation:** finish native Peekaboo plugin, browser policy and approved extension, record/replay-to-skill, robust stop/resume, parallel voice/screen/task reports.
5. **Context and content:** project memory, goals, forks, plans/sources/task summaries, artifacts, image generation, editor with inline annotations, terminal.
6. **IDE and experience:** authorized IDE sync, personality choices, themes/fonts, animated pets, config.toml, deep links, slash commands.

## Release gate

- No fake controls or fabricated progress. Verify a real task and persist actual outcomes.
- Existing Gemini Live, separate Operator Model, PWA, schedules, settings and protected remote access continue to work.
- Test macOS permissions and Stop before real computer actions; user retains control.
- Test project isolation and never infer authorization for unrelated project roots.
- Keep secrets and personal local MCP credentials out of source and release bundles.
- Update the source and release notes precisely; build and verify the DMG; publish only with user authorization.

## Implementation batch — 2026-12-23

The following components are now integrated in the local Max runtime and source. The new native app was built, ad-hoc signature verified, installed and reopened; the previously published v1.0 GitHub release has not been replaced.

| Feature | Result and remaining acceptance |
|---|---|
| Project registry and native per-project windows | Registry restricts jobs to user-authorized Git roots. Native project-window bridge and new DMG compile and run; two real temporary OpenCode projects passed independent marker reads. Native window activation and shared voice context still need hands-on user validation. |
| Parallel tasks | Two concurrent real jobs completed and returned only their own project evidence. Per-project queue and task cancellation integrated. |
| Git/worktrees | Real status, diff, stage/unstage, commit, explicit push, managed worktree create/remove; four synthetic Git tests passed. No real repository commits/pushes were performed in the test. |
| Code review/PR feedback | Dedicated read-only review requests and authorized GitHub PR feedback reader; controls tested. Private PR/account interaction requires user selection. |
| Memory | Existing long/short-term memory retained; edit correction now atomic and tested. Project-specific memory segmentation remains pending. |
| Artifacts & editor | Real scoped file editing, preview, diff, revision validation, selected-text replacement, anchored annotations, private artifact snapshots and download. Six backend and isolated browser tests passed. |
| Integrated terminal | Real local user-confirmed command runner, project working directory, streaming output and cancellation. Verified a harmless command. Not a full interactive PTY. |
| Browser | Native isolated WebKit browser with HTTPS allow/block policy and redirect checks; Swift and content-rule tests passed. |
| Chrome plugin | Extension source staged with selected-tab allow/block enforcement and tested policy logic; requires user installation/activation in Chrome. Full signed-in task bridge still awaits macOS grants and worker integration. |
| Image generation | Actual Gemini image model catalog verified; async image generation UI/private binary artifacts deployed and mock provider/storage test passed. Real generation is not automatically purchased; use explicit Generate action. |
| IDE sync | VS Code Project Sync extension installed; explicit registered workspace pairing, browse existing OpenCode threads and share selected text. Context API tested, full IDE UI interaction is user opt-in. |
| Forks and deep links | Real OpenCode fork and persistent original-thread link verified, project thread UI and web deep linking tested, native maxos URL scheme registered. Native per-window event handling still needs hands-on validation. |
| Goal/config/slash commands | Editable project goal, config.toml slash_goal flag, composer /goal interception and context added to authorized project coding work. TOML flag tested; goal is project-scoped, not yet separate for every voice thread. |
| Personality/themes/pets | Friendly/Pragmatic next-voice prompt, four themes, custom colors and fonts, optional animated pets. Tests passed. |
| Record & Replay | Existing successful-agent-action replay remains; saved-routine export to compatible OpenCode skill implemented. Manual demonstrated desktop recording is not yet implemented. |
| Sidebar plans/sources | Project task summaries and worker progress available; structured plan/source panels remain to be completed. |

Remaining critical gate: macOS Accessibility and Screen Recording grants for the actual Peekaboo worker. The read-only bridge answers, but the complete OpenCode → Peekaboo tool flow is not yet deployed/end-to-end. Do not label the whole roadmap fully shipped.


## v1.1.3 operator and native UI update (2026-12-23)
- Native Back navigation, edge-to-edge layout, Google Home and optional HTTPS-wide browsing, blocked sites still win. Desktop and compact composer slots verified. Phone QR points at the configured custom Cloudflare gateway; no credentials are encoded.
- Official Peekaboo MCP 4.9.12 registered as a dedicated OpenCode connector, with 17 scoped tools. The selected Max Computer Use 1 High model actually returned a permission tool result in the standalone test. The running voice path now delegates to the pinned operator instead of exposing legacy direct desktop tools. Guard refuses missing/expired task leases, uncertain targets, and stopped state. Tool results must be re-observed before claiming action success.
- Take Control separates foreground input ownership from background work; global emergency Stop remains. The first running-worker test was cancelled by user mouse takeover; subsequent foreground ownership fix compiled and passed isolated tests. Full post-fix end-to-end voice action remains pending explicit user Resume and live retest.
- ChatGPT and Claude account status refresh verified. GitHub local official OAuth connector is configured but needs user authorization.
- macOS companion DMG v1.1.3 is ad-hoc signed, not notarized; requires the existing Max backend, OpenCode and official Peekaboo CLI. qrencode is optional for QR image generation. Do not change macOS lock/sleep settings or TCC grants during installation.

## v1.1.4 — Ghost Max real cursor operator
- The user chose Ghost Max native desktop controls instead of Peekaboo. The selected OpenCode model remains the operator; Gemini is voice/orchestration only. Optional Peekaboo connector disabled; no fallback to direct Gemini desktop tools.
- New dedicated job-scoped Ghost Max tool schemas wrap actual desktop actions with existing approval, focus, Stop and Take Control guards. Mutating inputs require current target-app observations; documents use progressive typing.
- An actual running backend worker using maxos/max-computer-use-1#high completed ghost_task_computer_status and returned real cursor/accessibility readiness. Expanded user benchmark/voice-action acceptance is pending. Physical foreground input cannot run concurrently with the user's pointer; Take Control stops foreground input, without claiming independent background UI.
