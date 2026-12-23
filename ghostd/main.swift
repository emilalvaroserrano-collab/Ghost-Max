// ghostd — Ghost Pointer agent for macOS
//
// Runs inside the GUI session (launched by Terminal so it inherits Terminal's
// Accessibility + Screen Recording grants). Listens on a unix socket for
// newline-delimited JSON commands, drives the real pointer / keyboard / scroll,
// takes screenshots, and draws a click-through "ghost pointer" overlay.
//
//   ghostd              run the daemon
//   ghostd ctl-json     read JSON commands from stdin, write JSON replies to stdout
//
// Build: swiftc -O -swift-version 5 -o ghostd main.swift

import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import QuartzCore
import Darwin
import Vision
import ImageIO

// MARK: - Paths & logging

let fm = FileManager.default
let HOME_DIR = fm.homeDirectoryForCurrentUser.path
let BASE_DIR = ProcessInfo.processInfo.environment["GHOSTD_HOME"] ?? (HOME_DIR + "/.ghostpointer")  // override: tests
let SOCK_PATH = BASE_DIR + "/ghost.sock"
let LOG_PATH = BASE_DIR + "/ghostd.log"
let VERSION = "1.4.0"

let logQueue = DispatchQueue(label: "ghost.log")
let logFmt: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
    return f
}()

func glog(_ msg: String) {
    let line = "[\(logFmt.string(from: Date()))] \(msg)\n"
    logQueue.async {
        if let d = line.data(using: .utf8) {
            if !fm.fileExists(atPath: LOG_PATH) { fm.createFile(atPath: LOG_PATH, contents: nil) }
            if let h = FileHandle(forWritingAtPath: LOG_PATH) {
                h.seekToEndOfFile()
                h.write(d)
                h.closeFile()
            }
        }
    }
}

// MARK: - Shared state

final class GhostState {
    static let shared = GhostState()
    private let lock = NSLock()
    private var _overlayEnabled = false
    var overlayEnabled: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _overlayEnabled }
        set { lock.lock(); _overlayEnabled = newValue; lock.unlock() }
    }
    // false (default) = use the real macOS cursor; the overlay only draws
    // click ripples and action badges. true = also draw a ghost pointer that
    // mirrors the real cursor (arrow / I-beam).
    private var _pointerOverlay = false
    var pointerOverlay: Bool {
        get { lock.lock(); defer { lock.unlock() }; return _pointerOverlay }
        set { lock.lock(); _pointerOverlay = newValue; lock.unlock() }
    }
}

// MARK: - Safety controller (emergency stop, physical takeover, focus binding)
//
// Enforced here, in the process that owns the mouse and keyboard, so it works
// whatever model, client or worker sent the command:
//  - Every event ghostd posts carries GHOST_EVENT_TAG; a session event tap (and,
//    as a fallback, a watchdog thread) sees the user's own input as untagged.
//  - The user pressing Escape while automation is active, the user moving the
//    mouse / clicking / typing while a command runs, a stop from the UI
//    (`estop`), or the keyboard focus leaving the app being typed into LATCH a
//    stop: the command in progress ends at once and every later input command
//    is refused until the user resumes (`arm`). Nothing resumes by itself.
//  - `abort` ends the command in progress without latching (a cancelled task).
//  - A client that hangs up mid-command aborts it (its controller is gone).
//  - Once halted, ghostPost drops every press/move, gsleep stops waiting, and
//    every key and mouse button ghostd holds down is released.

let GHOST_EVENT_TAG: Int64 = 0x47_484F_5354_44   // "GHOSTD"
let ESCAPE_KEYCODE: Int64 = 53
let MODIFIER_MASKS: [Int64: CGEventFlags] = [
    54: .maskCommand, 55: .maskCommand, 56: .maskShift, 60: .maskShift,
    58: .maskAlternate, 61: .maskAlternate, 59: .maskControl, 62: .maskControl, 63: .maskSecondaryFn,
]
let INPUT_COMMANDS: Set<String> = [
    "move", "moveby", "click", "down", "drag", "scroll", "type", "key", "clicktext", "wait",
    "winmove", "winresize", "winframe", "winmax", "winrestore", "wincenter", "winfull", "winmin", "winraise",
]
let CONTROL_COMMANDS: Set<String> = ["ping", "status", "pos", "safety", "estop", "arm", "abort", "busy", "takeover_busy"]

func epochNow() -> Double { Date().timeIntervalSince1970 }

func frontmostAppInfo() -> (pid: pid_t, name: String, bundle: String) {
    guard let app = NSWorkspace.shared.frontmostApplication else { return (0, "", "") }
    return (app.processIdentifier, app.localizedName ?? "", app.bundleIdentifier ?? "")
}

/// AX queries made while typing must never stall the loop: a hung app would otherwise
/// block each call for the 6 s default messaging timeout.
let AX_GUARD_TIMEOUT: Float = 0.25

func axFocusedAppPid() -> pid_t? {
    var v: CFTypeRef?
    let sys = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(sys, AX_GUARD_TIMEOUT)
    guard AXUIElementCopyAttributeValue(sys, kAXFocusedApplicationAttribute as CFString, &v) == .success,
          let raw = v, CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
    var pid: pid_t = 0
    return AXUIElementGetPid(raw as! AXUIElement, &pid) == .success ? pid : nil
}

func axFocusedWindow(_ pid: pid_t) -> AXUIElement? {
    var v: CFTypeRef?
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, AX_GUARD_TIMEOUT)
    guard AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &v) == .success,
          let raw = v, CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
    return (raw as! AXUIElement)
}

func appName(_ pid: pid_t) -> String {
    NSRunningApplication(processIdentifier: pid)?.localizedName ?? "pid \(pid)"
}

final class Safety {
    static let shared = Safety()
    private let lock = NSLock()

    // latched stop
    private var latched = false
    private var latchReason = ""
    private var latchDetail = ""
    private var latchAt = 0.0
    private var stopSeq = 0
    // command in progress
    private var running: String? = nil
    private var runningSince = 0.0
    private var abortReason: String? = nil
    private var abortDetail = ""
    private var clientFD: Int32 = -1
    private var lastClientCheck = 0.0
    private var lastInputEnd = 0.0
    private var busyUntil = 0.0
    private var takeoverUntil = 0.0
    private var typed = 0
    // user input
    private var lastUserInput = 0.0
    private var lastUserKind = ""
    private var physMove = 0.0
    private var physMoveAt = 0.0
    // what ghostd holds down / where it left the pointer
    private var modsDown = Set<Int64>()
    private var buttonsDown = Set<Int64>()
    private var lastSynthPos: CGPoint? = nil
    private var lastSynthAt = 0.0
    private var synthEscapeAt = 0.0
    // focus binding while typing
    private var focusPid: pid_t = 0
    private var focusIsFront = false   // the bound app is also NSWorkspace's frontmost app (not e.g. Spotlight)
    private var focusApp = ""
    private var focusWindow: AXUIElement? = nil
    private var focusRebindAt = 0.0
    private var lastFocusCheck = 0.0
    // monitors
    private var tapMode = "none"
    private var tapSeesKeys = false
    private var tapSeesMouse = false

    static let automationWindow = 10.0  // s after an input command during which Escape still stops
    static let takeoverTail = 0.6       // s after a command in which user input still counts as takeover
    static let moveThreshold = 6.0      // points of physical pointer travel that count as takeover

    var halted: Bool { lock.lock(); defer { lock.unlock() }; return latched || abortReason != nil }

    // -- command lifecycle (input queue) --

    func begin(_ cmd: String, fd: Int32) -> [String: Any]? {
        lock.lock(); defer { lock.unlock() }
        if latched { return refusalLocked() }
        running = cmd
        runningSince = epochNow()
        abortReason = nil
        abortDetail = ""
        clientFD = fd
        lastClientCheck = 0
        typed = 0
        lastSynthPos = CGEvent(source: nil)?.location
        lastSynthAt = epochNow()
        return nil
    }

    /// Ends the command; returns the reason it was halted, if it was.
    func end() -> (reason: String, detail: String, typed: Int)? {
        lock.lock()
        var out: (String, String, Int)? = nil
        if let r = abortReason { out = (r, abortDetail, typed) }
        running = nil
        abortReason = nil
        clientFD = -1
        focusPid = 0
        focusWindow = nil
        lastInputEnd = epochNow()
        lock.unlock()
        if out != nil { releaseAll() }
        return out
    }

    private func refusalLocked() -> [String: Any] {
        return ["ok": false, "stopped": true, "reason": latchReason, "detail": latchDetail, "since": latchAt,
                "error": "Max is stopped (\(Safety.describe(latchReason))). Mouse and keyboard input is blocked "
                    + "until the user resumes Max. Do not retry; wait for the user's next instruction."]
    }

    static func describe(_ reason: String) -> String {
        switch reason {
        case "escape": return "the user pressed Escape"
        case "user_mouse": return "the user took over the mouse"
        case "user_keyboard": return "the user started typing"
        case "focus_lost": return "the window being typed into lost focus"
        case "ui": return "the user pressed the stop button"
        case "client_disconnected": return "the controlling session disconnected"
        case "cancelled": return "the task was cancelled"
        default: return reason.isEmpty ? "emergency stop" : reason
        }
    }

    /// Halted reply for a command that was stopped part-way.
    func haltedReply(_ r: (reason: String, detail: String, typed: Int), cmd: String) -> [String: Any] {
        lock.lock(); let isLatched = latched; lock.unlock()
        var msg = "Stopped part-way: \(Safety.describe(r.reason))."
        if !r.detail.isEmpty { msg += " (\(r.detail))" }
        if cmd == "type" { msg += " \(r.typed) character(s) were typed before stopping." }
        msg += isLatched ? " Input is blocked until the user resumes Max. Do not retry." : " The task was cancelled."
        var out: [String: Any] = ["ok": false, "aborted": true, "stopped": isLatched, "reason": r.reason,
                                  "detail": r.detail, "error": msg]
        if cmd == "type" { out["typed"] = r.typed }
        return out
    }

    // -- control (any thread) --

    func latch(_ reason: String, detail: String = "") {
        lock.lock()
        let fresh = !latched
        if fresh {
            latched = true
            latchReason = reason
            latchDetail = detail
            latchAt = epochNow()
            stopSeq += 1
        }
        if running != nil && abortReason == nil {
            abortReason = reason
            abortDetail = detail
        }
        let cmd = running
        lock.unlock()
        if fresh {
            glog("SAFETY stop latched: \(reason) \(detail) running=\(cmd ?? "-")")
            GhostUI.shared.badge("Max stopped")
        }
        releaseAll()
    }

    func abort(_ reason: String, detail: String = "") -> Bool {
        lock.lock()
        let cmd = running
        if cmd != nil && abortReason == nil {
            abortReason = reason
            abortDetail = detail
        }
        lock.unlock()
        if let c = cmd { glog("SAFETY abort \(c): \(reason) \(detail)") }
        return cmd != nil
    }

    func arm() {
        lock.lock()
        let was = latched ? latchReason : nil
        latched = false
        latchReason = ""
        latchDetail = ""
        lock.unlock()
        if let w = was { glog("SAFETY resumed by user (was: \(w))") }
    }

    func busy(_ seconds: Double) {
        lock.lock()
        busyUntil = max(busyUntil, epochNow() + min(max(seconds, 0), 30))
        lock.unlock()
    }
    func takeoverBusy(_ seconds: Double) {
        lock.lock()
        takeoverUntil = seconds <= 0 ? 0 : max(takeoverUntil, epochNow() + min(seconds, 30))
        lock.unlock()
    }

    func state() -> [String: Any] {
        lock.lock(); defer { lock.unlock() }
        let now = epochNow()
        return ["stopped": latched, "reason": latchReason, "detail": latchDetail, "since": latchAt,
                "stop_seq": stopSeq, "running": running ?? NSNull(), "running_since": running != nil ? runningSince : 0,
                "automation_active": running != nil || now - lastInputEnd < Safety.automationWindow || now < busyUntil,
                "last_user_input": lastUserInput, "last_user_kind": lastUserKind,
                "tap": tapMode, "tap_sees_keys": tapSeesKeys, "tap_sees_mouse": tapSeesMouse,
                "listen_access": CGPreflightListenEventAccess(), "now": now]
    }

    // -- checkpoints inside input loops (input queue) --

    /// false = stop now. Also checks the client connection and the focus binding.
    func checkpoint() -> Bool {
        let now = epochNow()
        lock.lock()
        if latched || abortReason != nil { lock.unlock(); return false }
        let fd = clientFD
        let checkClient = fd >= 0 && now - lastClientCheck > 0.05
        if checkClient { lastClientCheck = now }
        let pid = focusPid
        let isFront = focusIsFront
        var win = focusWindow
        let checkWindow = pid != 0 && now - lastFocusCheck > 0.12
        if checkWindow { lastFocusCheck = now }
        let rebind = pid != 0 && win == nil && focusRebindAt > 0 && now >= focusRebindAt
        lock.unlock()

        if checkClient && clientGone(fd) {
            _ = abort("client_disconnected")
            return false
        }
        if pid != 0 {
            if isFront {
                let front = frontmostAppInfo()
                if front.pid != pid {
                    latch("focus_lost", detail: "frontmost app changed to \(front.name)")
                    return false
                }
            }
            if checkWindow {
                if let axPid = axFocusedAppPid(), axPid != pid {
                    latch("focus_lost", detail: "keyboard focus moved to \(appName(axPid))")
                    return false
                }
                if rebind {
                    win = axFocusedWindow(pid)
                    lock.lock(); focusWindow = win; focusRebindAt = 0; lock.unlock()
                } else if let bound = win, let cur = axFocusedWindow(pid), !CFEqual(bound, cur) {
                    latch("focus_lost", detail: "another \(appName(pid)) window took focus")
                    return false
                }
            }
        }
        return true
    }

    private func clientGone(_ fd: Int32) -> Bool {
        var p = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
        if poll(&p, 1, 0) <= 0 { return false }
        if p.revents & Int16(POLLHUP | POLLERR | POLLNVAL) != 0 { return true }
        var b: UInt8 = 0
        return recv(fd, &b, 1, MSG_PEEK | MSG_DONTWAIT) == 0
    }

    /// Bind typing to the app (and window) that has focus now. Returns an error if
    /// `expect` is given and a different app is frontmost.
    func bindFocus(expect: String, expectWindow: String = "") -> String? {
        let front = frontmostAppInfo()
        // Keyboard focus is the truth (Spotlight and similar panels take it without becoming frontmost).
        let target = axFocusedAppPid() ?? front.pid
        if target == 0 { return "no app has keyboard focus; focus the target field first" }
        let app = NSRunningApplication(processIdentifier: target)
        let name = app?.localizedName ?? front.name
        let bundle = app?.bundleIdentifier ?? ""
        let want = expect.trimmingCharacters(in: .whitespaces).lowercased()
        if !want.isEmpty && want != "front" {
            func matches(_ n: String, _ b: String) -> Bool {
                let n = n.lowercased(), b = b.lowercased()
                return n.contains(want) || b.contains(want) || (!n.isEmpty && want.contains(n))
            }
            if !matches(name, bundle) {
                return "refusing to type: keyboard focus is in \(name), not \(expect). Focus the right field first."
            }
        }
        let win = axFocusedWindow(target)
        let wantWin = expectWindow.trimmingCharacters(in: .whitespaces).lowercased()
        if !wantWin.isEmpty {
            let title = win.map { axTitleOf($0) } ?? ""
            if !title.lowercased().contains(wantWin) {
                return "refusing to type: focused window is \"\(title)\", not \"\(expectWindow)\"."
            }
        }
        lock.lock()
        focusPid = target
        focusIsFront = target == front.pid
        focusApp = name
        focusWindow = win
        focusRebindAt = 0
        lastFocusCheck = epochNow()
        lock.unlock()
        return nil
    }

    /// Return/Tab may legitimately move focus to another window of the same app.
    func focusMayMove() {
        lock.lock()
        if focusPid != 0 { focusWindow = nil; focusRebindAt = epochNow() + 0.3 }
        lock.unlock()
    }

    func countTyped() { lock.lock(); typed += 1; lock.unlock() }

    // -- what ghostd posts --

    func noteSynthetic(_ e: CGEvent) {
        let t = e.type
        let code = e.getIntegerValueField(.keyboardEventKeycode)
        lock.lock(); defer { lock.unlock() }
        switch t {
        case .keyDown, .keyUp, .flagsChanged:
            if let mask = MODIFIER_MASKS[code] {
                if t != .keyUp && e.flags.contains(mask) { modsDown.insert(code) } else { modsDown.remove(code) }
            } else if t == .keyDown && code == ESCAPE_KEYCODE {
                synthEscapeAt = epochNow()
            }
        case .leftMouseDown, .rightMouseDown, .otherMouseDown:
            buttonsDown.insert(e.getIntegerValueField(.mouseEventButtonNumber))
            lastSynthPos = e.location; lastSynthAt = epochNow()
        case .leftMouseUp, .rightMouseUp, .otherMouseUp:
            buttonsDown.remove(e.getIntegerValueField(.mouseEventButtonNumber))
            lastSynthPos = e.location; lastSynthAt = epochNow()
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
            lastSynthPos = e.location; lastSynthAt = epochNow()
        default:
            break
        }
    }

    /// Release every modifier key and mouse button ghostd is holding down.
    func releaseAll() {
        lock.lock()
        let mods = modsDown, buttons = buttonsDown
        modsDown.removeAll(); buttonsDown.removeAll()
        lock.unlock()
        if mods.isEmpty && buttons.isEmpty { return }
        let src = CGEventSource(stateID: .hidSystemState)
        for code in mods {
            if let e = CGEvent(keyboardEventSource: src, virtualKey: CGKeyCode(code), keyDown: false) {
                e.flags = []
                e.setIntegerValueField(.eventSourceUserData, value: GHOST_EVENT_TAG)
                e.post(tap: .cghidEventTap)
            }
        }
        let p = CGEvent(source: nil)?.location ?? .zero
        for b in buttons {
            let type: CGEventType = b == 0 ? .leftMouseUp : (b == 1 ? .rightMouseUp : .otherMouseUp)
            let btn = CGMouseButton(rawValue: UInt32(max(0, b))) ?? .left
            if let e = CGEvent(mouseEventSource: src, mouseType: type, mouseCursorPosition: p, mouseButton: btn) {
                e.setIntegerValueField(.eventSourceUserData, value: GHOST_EVENT_TAG)
                e.post(tap: .cghidEventTap)
            }
        }
        glog("SAFETY released held input: keys=\(mods.sorted()) buttons=\(buttons.sorted())")
    }

    // -- the user's own input (event tap / watchdog threads) --

    func userInput(_ kind: String, keycode: Int64 = -1, dx: Double = 0, dy: Double = 0) {
        let now = epochNow()
        lock.lock()
        lastUserInput = now
        lastUserKind = kind
        let active = running != nil || now - lastInputEnd < Safety.takeoverTail || now < takeoverUntil
        let automation = active || now - lastInputEnd < Safety.automationWindow || now < busyUntil
        var takeover: String? = nil
        if kind == "key" && keycode == ESCAPE_KEYCODE {
            if automation && now - synthEscapeAt > 0.4 { takeover = "escape" }
        } else if active {
            if kind == "move" {
                if now - physMoveAt > 0.4 { physMove = 0 }
                physMove += hypot(dx, dy)
                physMoveAt = now
                if physMove >= Safety.moveThreshold { takeover = "user_mouse" }
            } else {
                takeover = kind == "key" ? "user_keyboard" : "user_mouse"
            }
        }
        let cmd = running
        lock.unlock()
        if let t = takeover { latch(t, detail: "\(kind) during \(cmd ?? "automation")") }
    }

    func tapEvent(_ type: CGEventType, _ e: CGEvent) {
        let synthetic = e.getIntegerValueField(.eventSourceUserData) == GHOST_EVENT_TAG
            || e.getIntegerValueField(.eventSourceUnixProcessID) == Int64(getpid())
        switch type {
        case .keyDown:
            lock.lock(); tapSeesKeys = true; lock.unlock()
            if !synthetic { userInput("key", keycode: e.getIntegerValueField(.keyboardEventKeycode)) }
        case .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
            if !synthetic { lock.lock(); tapSeesMouse = true; lock.unlock() }
            if !synthetic {
                userInput("move", dx: Double(e.getIntegerValueField(.mouseEventDeltaX)),
                          dy: Double(e.getIntegerValueField(.mouseEventDeltaY)))
            }
        case .leftMouseDown, .rightMouseDown, .otherMouseDown:
            if !synthetic { lock.lock(); tapSeesMouse = true; lock.unlock() }
            if !synthetic { userInput("click") }
        case .scrollWheel:
            if !synthetic { userInput("scroll") }
        default:
            break
        }
    }

    func setTapMode(_ m: String) { lock.lock(); tapMode = m; lock.unlock() }

    /// Watchdog fallback when the event tap cannot see the pointer: the pointer
    /// moving away from where ghostd left it while a command runs is the user.
    func checkDrift() {
        let now = epochNow()
        lock.lock()
        let check = running != nil && !tapSeesMouse && lastSynthPos != nil && now - lastSynthAt > 0.15
        let expected = lastSynthPos
        lock.unlock()
        guard check, let exp = expected, let cur = CGEvent(source: nil)?.location else { return }
        if hypot(cur.x - exp.x, cur.y - exp.y) > 12 {
            lock.lock(); lastSynthPos = cur; lastSynthAt = now; lock.unlock()
            userInput("drift")
        }
    }
}

/// Every event ghostd posts goes through here: tagged as ghostd's, tracked so it
/// can be released, and dropped (except releases) once the command is halted.
func ghostPost(_ e: CGEvent) {
    let t = e.type
    let release = t == .keyUp || t == .leftMouseUp || t == .rightMouseUp || t == .otherMouseUp
    if !release && Safety.shared.halted { return }
    e.setIntegerValueField(.eventSourceUserData, value: GHOST_EVENT_TAG)
    Safety.shared.noteSynthetic(e)
    e.post(tap: .cghidEventTap)
}

/// usleep that wakes up (and returns at once) when the command is halted.
func gsleep(_ us: UInt32) {
    var left = Int(us)
    while left > 0 {
        if !Safety.shared.checkpoint() { return }
        let step = min(left, 20_000)
        usleep(UInt32(step))
        left -= step
    }
}

var safetyTap: CFMachPort? = nil

func safetyTapCallback(proxy: CGEventTapProxy, type: CGEventType, event: CGEvent,
                       refcon: UnsafeMutableRawPointer?) -> Unmanaged<CGEvent>? {
    if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
        if let t = safetyTap { CGEvent.tapEnable(tap: t, enable: true) }
        return Unmanaged.passUnretained(event)
    }
    Safety.shared.tapEvent(type, event)
    return Unmanaged.passUnretained(event)
}

func startSafetyMonitors() {
    Thread {
        let types: [CGEventType] = [.keyDown, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
                                    .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel]
        let mask = types.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << CGEventMask($1.rawValue)) }
        // Listen-only taps need Input Monitoring to see keys; an Accessibility-trusted
        // process can see them through an (always pass-through) active tap instead.
        let listenFirst = CGPreflightListenEventAccess() || !AXIsProcessTrusted()
        var mode = listenFirst ? "listen" : "active"
        var tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap,
                                    options: listenFirst ? .listenOnly : .defaultTap,
                                    eventsOfInterest: mask, callback: safetyTapCallback, userInfo: nil)
        if tap == nil {
            mode = listenFirst ? "active" : "listen"
            tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap,
                                    options: listenFirst ? .defaultTap : .listenOnly,
                                    eventsOfInterest: mask, callback: safetyTapCallback, userInfo: nil)
        }
        guard let t = tap else {
            Safety.shared.setTapMode("none")
            glog("SAFETY event tap unavailable; using the Escape/pointer watchdog only")
            return
        }
        safetyTap = t
        let src = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, t, 0)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), src, .commonModes)
        CGEvent.tapEnable(tap: t, enable: true)
        Safety.shared.setTapMode(mode)
        glog("SAFETY event tap active (\(mode))")
        CFRunLoopRun()
    }.start()

    // Watchdog: independent of the tap and of every client. Polls the hardware
    // Escape key state and the pointer position.
    Thread {
        var escDown = false
        while true {
            Thread.sleep(forTimeInterval: 0.025)
            let esc = CGEventSource.keyState(.hidSystemState, key: CGKeyCode(ESCAPE_KEYCODE))
            if esc && !escDown { Safety.shared.userInput("key", keycode: ESCAPE_KEYCODE) }
            escDown = esc
            Safety.shared.checkDrift()
        }
    }.start()
}

// MARK: - Event synthesis

func postMouse(_ type: CGEventType, _ p: CGPoint, button: CGMouseButton = .left,
               clickState: Int64 = 1, flags: CGEventFlags = []) {
    guard let e = CGEvent(mouseEventSource: CGEventSource(stateID: .hidSystemState),
                          mouseType: type, mouseCursorPosition: p, mouseButton: button) else { return }
    if clickState > 0 { e.setIntegerValueField(.mouseEventClickState, value: clickState) }
    e.flags = flags
    ghostPost(e)
}

func mouseTypes(_ button: String) -> (down: CGEventType, up: CGEventType, drag: CGEventType, btn: CGMouseButton) {
    switch button.lowercased() {
    case "right": return (.rightMouseDown, .rightMouseUp, .rightMouseDragged, .right)
    case "middle", "center": return (.otherMouseDown, .otherMouseUp, .otherMouseDragged, .center)
    default: return (.leftMouseDown, .leftMouseUp, .leftMouseDragged, .left)
    }
}

func notifyMove(_ p: CGPoint) {
    GhostUI.shared.moved(p)
}

func moveCursor(to p: CGPoint, duration: Double) {
    if duration <= 0 {
        postMouse(.mouseMoved, p)
        notifyMove(p)
        GhostUI.shared.refreshHoverKind(at: p)
        return
    }
    let start = CGEvent(source: nil)?.location ?? p
    let steps = max(1, Int(duration * 60.0))
    for i in 1...steps {
        let t = Double(i) / Double(steps)
        let e = t * t * (3.0 - 2.0 * t)
        let q = CGPoint(x: start.x + (p.x - start.x) * e, y: start.y + (p.y - start.y) * e)
        if Safety.shared.halted { break }
        postMouse(.mouseMoved, q)
        notifyMove(q)
        gsleep(UInt32(1_000_000 / 60))
    }
    GhostUI.shared.refreshHoverKind(at: p)
}

func clickMouse(at p: CGPoint, button: String, count: Int, holdMs: Double) {
    let t = mouseTypes(button)
    for i in 1...max(1, count) {
        postMouse(t.down, p, button: t.btn, clickState: Int64(i))
        if holdMs > 0 { gsleep(UInt32(holdMs * 1000.0)) } else { gsleep(18000) }
        postMouse(t.up, p, button: t.btn, clickState: Int64(i))
        if i < count { gsleep(45000) }
    }
    GhostUI.shared.refreshHoverKind(at: p)
}

func dragMouse(from: CGPoint, to: CGPoint, button: String, duration: Double) {
    let t = mouseTypes(button)
    moveCursor(to: from, duration: 0)
    gsleep(25000)
    postMouse(t.down, from, button: t.btn)
    gsleep(25000)
    let steps = max(4, Int(duration * 60.0))
    for i in 1...steps {
        let u = Double(i) / Double(steps)
        let e = u * u * (3.0 - 2.0 * u)
        let q = CGPoint(x: from.x + (to.x - from.x) * e, y: from.y + (to.y - from.y) * e)
        if Safety.shared.halted { break }
        postMouse(t.drag, q, button: t.btn)
        notifyMove(q)
        gsleep(UInt32(1_000_000 / 60))
    }
    gsleep(25000)
    postMouse(t.up, to, button: t.btn)
}

func scrollWheel(dx: Double, dy: Double, unit: String) {
    // CLI convention: positive dy = scroll down (reveal content below),
    // positive dx = scroll right. CG wheel1/wheel2 are the opposite sign.
    let u: CGScrollEventUnit = (unit == "line") ? .line : .pixel
    let maxStep: Double = (u == .line) ? 3.0 : 30.0
    let total = max(abs(dx), abs(dy))
    if total <= 0 { return }
    let steps = min(60, max(1, Int(ceil(total / maxStep))))
    let src = CGEventSource(stateID: .hidSystemState)
    var sentX = 0.0
    var sentY = 0.0
    for i in 1...steps {
        let targetY = -dy * Double(i) / Double(steps)
        let targetX = -dx * Double(i) / Double(steps)
        let iy = Int32((targetY - sentY).rounded())
        let ix = Int32((targetX - sentX).rounded())
        sentY += Double(iy)
        sentX += Double(ix)
        if iy != 0 || ix != 0 {
            if let e = CGEvent(scrollWheelEvent2Source: src, units: u, wheelCount: 2,
                               wheel1: iy, wheel2: ix, wheel3: 0) {
                ghostPost(e)
            }
        }
        gsleep(7000)
    }
}

let keyCodeMap: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27,
    "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35,
    "return": 36, "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "delete": 51, "backspace": 51, "escape": 53, "esc": 53, "+": 24,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "f16": 106, "f17": 64, "f18": 79, "f19": 80, "f20": 90,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117, "del": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "arrowleft": 123, "arrowright": 124, "arrowdown": 125, "arrowup": 126,
    "help": 114, "insert": 114, "capslock": 57,
    "cmd": 55, "command": 55, "shift": 56, "alt": 58, "option": 58, "opt": 58,
    "ctrl": 59, "control": 59, "fn": 63,
]

let modTable: [String: (code: CGKeyCode, flag: CGEventFlags)] = [
    "cmd": (55, .maskCommand), "command": (55, .maskCommand), "meta": (55, .maskCommand),
    "shift": (56, .maskShift),
    "alt": (58, .maskAlternate), "opt": (58, .maskAlternate), "option": (58, .maskAlternate),
    "ctrl": (59, .maskControl), "control": (59, .maskControl),
    "fn": (63, .maskSecondaryFn),
]

/// Returns nil on success or an error string.
func pressCombo(_ combo: String) -> String? {
    let raw = combo.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if raw.isEmpty { return "empty key combo" }
    var parts = raw.components(separatedBy: "+").map { $0.trimmingCharacters(in: .whitespaces) }
    var keyName: String
    if raw.hasSuffix("++") {
        keyName = "+"
        parts.removeLast(2)
    } else if raw == "+" {
        keyName = "+"
        parts = []
    } else {
        keyName = parts.removeLast()
    }
    var mods: [(code: CGKeyCode, flag: CGEventFlags)] = []
    for p in parts where !p.isEmpty {
        guard let m = modTable[p] else { return "unknown modifier: \(p)" }
        if !mods.contains(where: { $0.code == m.code }) { mods.append(m) }
    }
    let keyCode: CGKeyCode
    if let kc = keyCodeMap[keyName] {
        keyCode = kc
    } else if let n = UInt16(keyName) {
        keyCode = CGKeyCode(n)
    } else {
        return "unknown key: \(keyName)"
    }

    let src = CGEventSource(stateID: .hidSystemState)
    var acc = CGEventFlags()
    for m in mods {
        acc.formUnion(m.flag)
        if let e = CGEvent(keyboardEventSource: src, virtualKey: m.code, keyDown: true) {
            e.flags = acc
            ghostPost(e)
        }
        gsleep(4000)
    }
    if let kd = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: true) {
        kd.flags = acc
        ghostPost(kd)
    }
    gsleep(10000)
    if let ku = CGEvent(keyboardEventSource: src, virtualKey: keyCode, keyDown: false) {
        ku.flags = acc
        ghostPost(ku)
    }
    gsleep(4000)
    for m in mods.reversed() {
        acc.subtract(m.flag)
        if let e = CGEvent(keyboardEventSource: src, virtualKey: m.code, keyDown: false) {
            e.flags = acc
            ghostPost(e)
        }
        gsleep(4000)
    }
    return nil
}

func typeText(_ text: String, delayMs: Double) {
    let src = CGEventSource(stateID: .hidSystemState)
    let pause = UInt32(max(0, delayMs) * 1000.0)
    for ch in text {
        if !Safety.shared.checkpoint() { return }
        if ch == "\n" {
            if let kd = CGEvent(keyboardEventSource: src, virtualKey: 36, keyDown: true) { ghostPost(kd) }
            gsleep(8000)
            if let ku = CGEvent(keyboardEventSource: src, virtualKey: 36, keyDown: false) { ghostPost(ku) }
            Safety.shared.focusMayMove()
        } else if ch == "\t" {
            if let kd = CGEvent(keyboardEventSource: src, virtualKey: 48, keyDown: true) { ghostPost(kd) }
            gsleep(8000)
            if let ku = CGEvent(keyboardEventSource: src, virtualKey: 48, keyDown: false) { ghostPost(ku) }
            Safety.shared.focusMayMove()
        } else {
            let units = Array(String(ch).utf16)
            units.withUnsafeBufferPointer { buf in
                guard let ptr = buf.baseAddress else { return }
                if let down = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: true) {
                    down.keyboardSetUnicodeString(stringLength: units.count, unicodeString: ptr)
                    ghostPost(down)
                }
                if let up = CGEvent(keyboardEventSource: src, virtualKey: 0, keyDown: false) {
                    up.keyboardSetUnicodeString(stringLength: units.count, unicodeString: ptr)
                    ghostPost(up)
                }
            }
        }
        if !Safety.shared.halted { Safety.shared.countTyped() }
        if pause > 0 { gsleep(pause) }
    }
}

// MARK: - Human-like input

func rand01() -> Double { Double.random(in: 0.0...1.0) }
func randRange(_ a: Double, _ b: Double) -> Double { Double.random(in: a...b) }

func randn() -> Double {
    let u1 = max(1e-12, Double.random(in: 0.0...1.0))
    let u2 = Double.random(in: 0.0...1.0)
    return sqrt(-2.0 * log(u1)) * cos(2.0 * Double.pi * u2)
}

func pressRawKey(_ code: CGKeyCode) {
    let src = CGEventSource(stateID: .hidSystemState)
    if let kd = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: true) { ghostPost(kd) }
    gsleep(8000)
    if let ku = CGEvent(keyboardEventSource: src, virtualKey: code, keyDown: false) { ghostPost(ku) }
}

/// Minimum-jerk-ish easing (smooth acceleration, long deceleration).
func easeSmooth(_ t: Double) -> Double {
    let u = min(max(t, 0.0), 1.0)
    return u * u * u * (u * (u * 6.0 - 15.0) + 10.0)
}

func bezierPoint(_ s: CGPoint, _ c: CGPoint, _ e: CGPoint, _ t: Double) -> CGPoint {
    let u = 1.0 - t
    let a = u * u, b = 2.0 * u * t, d = t * t
    return CGPoint(x: a * s.x + b * c.x + d * e.x, y: a * s.y + b * c.y + d * e.y)
}

/// Human-like pointer travel: curved path, ease-in/out, optional overshoot
/// + correction, tiny tremor. Leaves the real cursor exactly at `goal`.
func humanMove(to goal: CGPoint, speed: Double = 1.0) {
    let start = CGEvent(source: nil)?.location ?? goal
    let dx = goal.x - start.x
    let dy = goal.y - start.y
    let dist = sqrt(dx * dx + dy * dy)
    if dist < 1.5 {
        postMouse(.mouseMoved, goal)
        notifyMove(goal)
        return
    }
    let dir = CGPoint(x: dx / dist, y: dy / dist)
    let perp = CGPoint(x: -dir.y, y: dir.x)
    let spd = max(0.25, speed)

    // Overshoot & correct (only for longer travels)
    let willOvershoot = dist > 170 && rand01() < 0.36
    var via = goal
    if willOvershoot {
        let amt = randRange(3.0, min(12.0, dist * 0.06))
        let lateral = randRange(-4.0, 4.0)
        via = CGPoint(x: goal.x + dir.x * amt + perp.x * lateral,
                      y: goal.y + dir.y * amt + perp.y * lateral)
    }

    // Bow the path sideways: a quadratic bezier whose control point is pushed
    // off the straight line by a random fraction of the distance.
    let bow = randRange(-0.16, 0.16) * min(dist, 700.0)
    let mid = CGPoint(x: (start.x + via.x) / 2, y: (start.y + via.y) / 2)
    let ctrl = CGPoint(x: mid.x + perp.x * bow, y: mid.y + perp.y * bow)

    // Fitts-ish duration: base + distance term, plus random variance
    var dur = (0.13 + Double(dist) / 1500.0) * randRange(0.82, 1.25) / spd
    dur = min(max(dur, 0.10), 1.8)
    let steps = max(8, Int(dur * 75.0))
    let phase = randRange(0.0, 6.28)
    let tremor = min(0.9, 0.25 + dist / 1200.0)
    for i in 1...steps {
        let t = Double(i) / Double(steps)
        let e = easeSmooth(t)
        var q = bezierPoint(start, ctrl, via, e)
        let damp = (1.0 - e)
        q.x += sin(t * 13.0 + phase) * tremor * 0.5 * damp + randn() * 0.25 * damp
        q.y += cos(t * 11.0 + phase) * tremor * 0.5 * damp + randn() * 0.25 * damp
        if Safety.shared.halted { break }
        postMouse(.mouseMoved, q)
        notifyMove(q)
        gsleep(UInt32(1_000_000.0 / 75.0))
    }

    if willOvershoot {
        gsleep(UInt32(randRange(0.03, 0.08) * 1_000_000))
        let cur = CGEvent(source: nil)?.location ?? via
        let cdx = goal.x - cur.x, cdy = goal.y - cur.y
        let cdist = sqrt(cdx * cdx + cdy * cdy)
        let cdur = min(max(randRange(0.09, 0.20) / spd, 0.06), 0.30)
        let csteps = max(4, Int(cdur * 75.0))
        let cperp = CGPoint(x: -cdy / max(cdist, 0.001), y: cdx / max(cdist, 0.001))
        let cbow = randRange(-0.12, 0.12) * cdist
        let cmid = CGPoint(x: (cur.x + goal.x) / 2, y: (cur.y + goal.y) / 2)
        let cctrl = CGPoint(x: cmid.x + cperp.x * cbow, y: cmid.y + cperp.y * cbow)
        for i in 1...csteps {
            let t = Double(i) / Double(csteps)
            let q = bezierPoint(cur, cctrl, goal, easeSmooth(t))
            if Safety.shared.halted { break }
            postMouse(.mouseMoved, q)
            notifyMove(q)
            gsleep(UInt32(1_000_000.0 / 75.0))
        }
    }
    // Land exactly on the target, then a tiny relax micro-movement.
    postMouse(.mouseMoved, goal)
    notifyMove(goal)
    if rand01() < 0.45 {
        gsleep(UInt32(randRange(0.02, 0.05) * 1_000_000))
        let q = CGPoint(x: goal.x + randRange(-0.8, 0.8), y: goal.y + randRange(-0.8, 0.8))
        postMouse(.mouseMoved, q)
        notifyMove(q)
        gsleep(UInt32(randRange(0.015, 0.04) * 1_000_000))
        postMouse(.mouseMoved, goal)
        notifyMove(goal)
    }
    GhostUI.shared.refreshHoverKind(at: goal)
}

/// Human click: travel there naturally, hover a beat, press ~45-105ms, release.
func humanClick(at goal: CGPoint, button: String, count: Int, holdMs: Double, speed: Double = 1.0) {
    if let cur = CGEvent(source: nil)?.location, hypot(goal.x - cur.x, goal.y - cur.y) > 2.0 {
        humanMove(to: goal, speed: speed)
    }
    gsleep(UInt32(randRange(70, 230) * 1000))
    // Micro settle-nudge before pressing (very common in real hover-then-click)
    if rand01() < 0.5 {
        let p = CGEvent(source: nil)?.location ?? goal
        let q = CGPoint(x: p.x + randRange(-1.2, 1.2), y: p.y + randRange(-1.2, 1.2))
        postMouse(.mouseMoved, q)
        notifyMove(q)
        gsleep(UInt32(randRange(20, 60) * 1000))
        postMouse(.mouseMoved, goal)
        notifyMove(goal)
        gsleep(UInt32(randRange(30, 80) * 1000))
    }
    let t = mouseTypes(button)
    let p = CGEvent(source: nil)?.location ?? goal
    for i in 1...max(1, count) {
        postMouse(t.down, p, button: t.btn, clickState: Int64(i))
        let hold = holdMs > 0 ? holdMs : randRange(45, 105)
        gsleep(UInt32(hold * 1000))
        postMouse(t.up, p, button: t.btn, clickState: Int64(i))
        if i < count { gsleep(UInt32(randRange(65, 135) * 1000)) }
    }
    GhostUI.shared.refreshHoverKind(at: p)
}

/// Human drag: travel to start, press, glide along a slightly bowed path,
/// pause at the destination, release.
func humanDrag(from: CGPoint, to: CGPoint, button: String, duration: Double, speed: Double = 1.0) {
    humanMove(to: from, speed: speed)
    gsleep(UInt32(randRange(70, 180) * 1000))
    let t = mouseTypes(button)
    let p0 = CGEvent(source: nil)?.location ?? from
    postMouse(t.down, p0, button: t.btn)
    gsleep(UInt32(randRange(60, 110) * 1000))
    let dx = to.x - from.x, dy = to.y - from.y
    let dist = sqrt(dx * dx + dy * dy)
    let dir = CGPoint(x: dx / max(dist, 0.001), y: dy / max(dist, 0.001))
    let perp = CGPoint(x: -dir.y, y: dir.x)
    let bow = randRange(-0.10, 0.10) * min(dist, 800.0)
    let mid = CGPoint(x: (from.x + to.x) / 2, y: (from.y + to.y) / 2)
    let ctrl = CGPoint(x: mid.x + perp.x * bow, y: mid.y + perp.y * bow)
    var dur = duration > 0 ? duration : (0.22 + Double(dist) / 800.0) * randRange(0.85, 1.2) / max(0.25, speed)
    dur = min(max(dur, 0.14), 4.0)
    let steps = max(8, Int(dur * 70.0))
    let phase = randRange(0.0, 6.28)
    var last = from
    for i in 1...steps {
        let u = Double(i) / Double(steps)
        let e = easeSmooth(u)
        var q = bezierPoint(from, ctrl, to, e)
        let damp = 1.0 - e
        q.x += sin(u * 12.0 + phase) * 0.5 * damp
        q.y += cos(u * 10.0 + phase) * 0.5 * damp
        if Safety.shared.halted { break }
        postMouse(t.drag, q, button: t.btn)
        notifyMove(q)
        last = q
        gsleep(UInt32(1_000_000.0 / 70.0))
    }
    postMouse(t.drag, to, button: t.btn)
    notifyMove(to)
    _ = last
    gsleep(UInt32(randRange(50, 130) * 1000))
    postMouse(t.up, to, button: t.btn)
}

/// Human typing: log-normal key intervals, slower for shifted/symbol keys,
/// pauses at word/sentence boundaries, occasional "thinking" pauses and
/// optional realistic typos that get backspaced and corrected.
func humanType(_ text: String, wpm: Double = 62.0, typoRate: Double = 0.0, speed: Double = 1.0) {
    let chars = Array(text)
    let effWPM = max(12.0, wpm * max(0.3, speed))
    let baseInterval = 60.0 / effWPM / 5.0   // seconds per character (5 chars = 1 word)
    var i = 0
    var sinceWordStart = 0
    while i < chars.count {
        if !Safety.shared.checkpoint() { return }
        let ch = chars[i]
        let s = String(ch)
        if ch == "\n" {
            typeText("\n", delayMs: 0)
            gsleep(UInt32(randRange(0.18, 0.48) * 1_000_000))
            i += 1
            sinceWordStart = 0
            continue
        }
        if ch == "\t" {
            typeText("\t", delayMs: 0)
            gsleep(UInt32(randRange(0.15, 0.35) * 1_000_000))
            i += 1
            continue
        }
        // Typo + correction (only on letters, never first char of a field)
        if typoRate > 0 && i > 0 && ch.isLetter && sinceWordStart > 0 && rand01() < typoRate {
            let wrong = "abcdefghijklmnopqrstuvwxyz".randomElement()!
            typeText(String(wrong), delayMs: 0)
            gsleep(UInt32(randRange(110, 260) * 1000))
            pressRawKey(51)   // backspace
            gsleep(UInt32(randRange(90, 220) * 1000))
        }
        typeText(s, delayMs: 0)
        i += 1
        sinceWordStart += 1

        // Interval to next key
        var delay = baseInterval * exp(randn() * 0.32)
        if ch == " " {
            delay *= randRange(0.55, 0.90)
        } else if ch.isUppercase || "!@#$%^&*()_+{}|:\"<>?~".contains(ch) {
            delay += randRange(0.03, 0.085)      // reaching for shift
        } else if ch.isPunctuation || ch.isSymbol {
            delay += randRange(0.03, 0.12)
        } else if ch.isNumber {
            delay += randRange(0.01, 0.05)
        }
        // Pauses
        if ch == " " && rand01() < 0.10 { delay += randRange(0.15, 0.50) }
        if (ch == "." || ch == "!" || ch == "?") && rand01() < 0.55 { delay += randRange(0.25, 0.90); sinceWordStart = 0 }
        if (ch == "," || ch == ";" || ch == ":") && rand01() < 0.25 { delay += randRange(0.12, 0.35) }
        if rand01() < 0.015 { delay += randRange(0.50, 1.40) }   // "thinking"
        delay = min(max(delay, 0.018), 2.5)
        gsleep(UInt32(delay * 1_000_000))
    }
}

/// Human scrolling: a few "flicks" of several wheel events with a
/// bell-shaped velocity profile, pauses between flicks and an occasional
/// tiny overscroll settling back.
func humanScroll(dy: Double, dx: Double, unit: String, speed: Double = 1.0) {
    let u: CGScrollEventUnit = (unit == "line") ? .line : .pixel
    let src = CGEventSource(stateID: .hidSystemState)
    if abs(dy) < 0.5 && abs(dx) < 0.5 { return }
    let spd = max(0.3, speed)
    var remY = dy
    var remX = dx
    var first = true
    var guardCount = 0
    while (abs(remY) > 1.2 || abs(remX) > 1.2) && guardCount < 12 {
        guardCount += 1
        if !first { gsleep(UInt32(randRange(0.16, 0.55) / spd * 1_000_000)) }
        first = false
        // Flick size: 30-62% of what's left, occasionally the rest
        let frac = rand01() < 0.22 ? 1.0 : randRange(0.30, 0.62)
        let flickY = abs(remY) > 1.2 ? remY * frac : 0.0
        let flickX = abs(remX) > 1.2 ? remX * frac : 0.0
        remY -= flickY
        remX -= flickX
        let mag = max(abs(flickY), abs(flickX))
        let perEventMax: Double = (u == .line) ? 2.2 : 26.0
        let n = min(32, max(4, Int(mag / perEventMax) + Int(randRange(3, 7))))
        var sentY = 0.0
        var sentX = 0.0
        for i in 1...n {
            let t = Double(i) / Double(n)
            // Slightly front-loaded bell: quick start, fast middle, momentum tail
            let f = easeSmooth(t)
            let targetY = flickY * f
            let targetX = flickX * f
            let iy = Int32((targetY - sentY).rounded())
            let ix = Int32((targetX - sentX).rounded())
            sentY += Double(iy)
            sentX += Double(ix)
            if iy != 0 || ix != 0 {
                if let ev = CGEvent(scrollWheelEvent2Source: src, units: u, wheelCount: 2,
                                    wheel1: -iy, wheel2: -ix, wheel3: 0) {
                    ghostPost(ev)
                }
            }
            gsleep(UInt32(randRange(0.011, 0.024) / spd * 1_000_000))
        }
        // Occasional tiny overscroll that settles back
        if mag > 25 && rand01() < 0.30 {
            let back = (flickY >= 0 ? -1.0 : 1.0) * randRange(3.0, 9.0)
            gsleep(UInt32(randRange(0.04, 0.10) * 1_000_000))
            if let ev = CGEvent(scrollWheelEvent2Source: src, units: u, wheelCount: 2,
                                wheel1: Int32((-back).rounded()), wheel2: 0, wheel3: 0) {
                ghostPost(ev)
            }
            if abs(flickY) > 20 { remY -= back }
        }
    }
    // flush any tiny remainder
    if abs(remY) >= 0.5 || abs(remX) >= 0.5 {
        if let ev = CGEvent(scrollWheelEvent2Source: src, units: u, wheelCount: 2,
                            wheel1: Int32((-remY).rounded()), wheel2: Int32((-remX).rounded()), wheel3: 0) {
            ghostPost(ev)
        }
    }
}

// MARK: - OCR (Vision) for visual text search & browser clicking

func ocrItems(region: CGRect?) -> [String: Any] {
    let main = CGDisplayBounds(CGMainDisplayID())
    let r = region ?? main
    let ts = Int(Date().timeIntervalSince1970 * 1000)
    let path = "/tmp/ghost-ocr-\(ts)-\(Int.random(in: 1000...9999)).png"
    let args = ["-x", "-R", "\(Int(r.origin.x.rounded())),\(Int(r.origin.y.rounded())),\(Int(r.width.rounded())),\(Int(r.height.rounded()))", path]
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    proc.arguments = args
    do {
        try proc.run()
        proc.waitUntilExit()
    } catch {
        return ["ok": false, "error": "screencapture failed: \(error.localizedDescription)"]
    }
    defer { try? fm.removeItem(atPath: path) }
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        return ["ok": false, "error": "could not read screenshot for OCR"]
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = ["en-US"]
    let handler = VNImageRequestHandler(cgImage: img, options: [:])
    do {
        try handler.perform([req])
    } catch {
        return ["ok": false, "error": "Vision OCR failed: \(error.localizedDescription)"]
    }
    var items: [[String: Any]] = []
    for obs in (req.results ?? []) {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox   // normalized, origin bottom-left
        let x = Double(r.origin.x + bb.minX * r.width)
        let y = Double(r.origin.y + (1.0 - bb.maxY) * r.height)
        let w = Double(bb.width * r.width)
        let h = Double(bb.height * r.height)
        items.append(["text": cand.string, "conf": Double(cand.confidence),
                      "x": x, "y": y, "w": w, "h": h,
                      "cx": x + w / 2.0, "cy": y + h / 2.0])
    }
    // Reading order: top-to-bottom, then left-to-right
    items.sort { a, b in
        let ay = (a["y"] as? Double) ?? 0, by = (b["y"] as? Double) ?? 0
        if abs(ay - by) > 8 { return ay < by }
        return ((a["x"] as? Double) ?? 0) < ((b["x"] as? Double) ?? 0)
    }
    return ["ok": true,
            "region": [Double(r.origin.x), Double(r.origin.y), Double(r.width), Double(r.height)],
            "items": items]
}

func matchText(_ query: String, items: [[String: Any]], exact: Bool) -> (best: [String: Any]?, matches: [[String: Any]]) {
    let q = query.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
    var scored: [([String: Any], Int)] = []
    for it in items {
        let t = ((it["text"] as? String) ?? "").lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty { continue }
        var s = -1
        if t == q { s = 4 }
        else if !exact && t.contains(q) { s = 3 }
        else if !exact && q.contains(t) && t.count >= 3 { s = 1 }
        if s >= 0 {
            var m = it
            m["score"] = s
            scored.append((m, s))
        }
    }
    // Best score first, then reading order
    let sorted = scored.sorted { a, b in
        if a.1 != b.1 { return a.1 > b.1 }
        let ay = (a.0["y"] as? Double) ?? 0, by = (b.0["y"] as? Double) ?? 0
        if abs(ay - by) > 8 { return ay < by }
        return ((a.0["x"] as? Double) ?? 0) < ((b.0["x"] as? Double) ?? 0)
    }.map { $0.0 }
    return (sorted.first, sorted)
}

// MARK: - Accessibility: is the pointer over a text field / form?

func axElementAt(_ p: CGPoint) -> AXUIElement? {
    let sys = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(sys, 0.25)
    var el: AXUIElement?
    let err = AXUIElementCopyElementAtPosition(sys, Float(p.x), Float(p.y), &el)
    if err == .success, let e = el { return e }
    return nil
}

func axAttr(_ el: AXUIElement, _ attr: String) -> CFTypeRef? {
    var ref: CFTypeRef?
    if AXUIElementCopyAttributeValue(el, attr as CFString, &ref) == .success { return ref }
    return nil
}

func axString(_ el: AXUIElement, _ attr: String) -> String? {
    axAttr(el, attr) as? String
}

func axBool(_ el: AXUIElement, _ attr: String) -> Bool? {
    if let b = axAttr(el, attr) as? Bool { return b }
    if let n = axAttr(el, attr) as? NSNumber { return n.boolValue }
    return nil
}

let TEXT_INPUT_ROLES: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"]

/// True when the element under `p` is a text field / text area / editable
/// form field (native or web contenteditable), i.e. the real cursor would be
/// an I-beam.
func isTextInputAt(_ p: CGPoint) -> Bool {
    guard var el = axElementAt(p) else { return false }
    for depth in 0..<5 {
        let role = axString(el, kAXRoleAttribute) ?? ""
        if TEXT_INPUT_ROLES.contains(role) { return true }
        // Web contenteditable / rich editors: editable containers or editable text nodes
        if axBool(el, "AXEditable") == true {
            if role == "AXGroup" || role == "AXWebArea" || role == "AXStaticText" || role == "AXGenericElement" || role == "AXParagraph" {
                return true
            }
        }
        // Inside an editable host: a static text whose parent chain is editable
        if depth >= 1 && role == "AXStaticText" {
            // keep walking up; the editable host will match above
        }
        guard let pref = axAttr(el, kAXParentAttribute), CFGetTypeID(pref) == AXUIElementGetTypeID() else { break }
        el = pref as! AXUIElement
    }
    return false
}

// MARK: - Ground-truth cursor shape detection (arrow vs I-beam)

func captureRegion(_ r: CGRect, cursor: Bool) -> (bytes: [UInt8], w: Int, h: Int)? {
    let path = "/tmp/ghost-hover-\(Int.random(in: 0..<1_000_000))-\(Int(Date().timeIntervalSince1970 * 1000) % 100000).png"
    var args = ["-x", "-R", "\(Int(r.origin.x)),\(Int(r.origin.y)),\(Int(r.width)),\(Int(r.height))"]
    if cursor { args.append("-C") }
    args.append(path)
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    proc.arguments = args
    do {
        try proc.run()
        proc.waitUntilExit()
    } catch { return nil }
    defer { try? fm.removeItem(atPath: path) }
    guard proc.terminationStatus == 0,
          let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else { return nil }
    let w = img.width, h = img.height
    if w == 0 || h == 0 { return nil }
    var data = [UInt8](repeating: 0, count: w * h * 4)
    let cs = CGColorSpaceCreateDeviceRGB()
    let ok: Bool = data.withUnsafeMutableBytes { buf -> Bool in
        guard let ctx = CGContext(data: buf.baseAddress, width: w, height: h,
                                  bitsPerComponent: 8, bytesPerRow: w * 4, space: cs,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
        ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))
        return true
    }
    if !ok { return nil }
    return (data, w, h)
}

/// Compare a tiny screen region captured WITH and WITHOUT the system cursor.
/// The difference isolates the cursor's own pixels, independent of background.
/// Dark ink above the hotspot => I-beam; ink only below the hotspot => arrow.
/// Returns nil when it cannot tell (e.g. cursor hidden or capture failed).
func detectCursorIsIBeam(at p: CGPoint) -> Bool? {
    let half: CGFloat = 28
    let r = CGRect(x: (p.x - half).rounded(.down), y: (p.y - half).rounded(.down),
                   width: half * 2, height: half * 2)
    guard let a = captureRegion(r, cursor: false), let b = captureRegion(r, cursor: true),
          a.w == b.w, a.h == b.h, a.w > 0 else { return nil }
    let w = a.w, h = a.h
    let scale = CGFloat(w) / r.width
    let hx = (p.x - r.origin.x) * scale
    let hy = (p.y - r.origin.y) * scale
    // Only consider changed pixels in a tight box around the hotspot.
    let x0 = max(0, Int(hx - 16 * scale)), x1 = min(w - 1, Int(hx + 16 * scale))
    let y0 = max(0, Int(hy - 14 * scale)), y1 = min(h - 1, Int(hy + 22 * scale))
    var count = 0, above = 0, below = 0
    var minX = w, maxX = -1, minY = h, maxY = -1
    for y in y0...y1 {
        for x in x0...x1 {
            let i = (y * w + x) * 4
            let diff = abs(Int(a.bytes[i]) - Int(b.bytes[i]))
                     + abs(Int(a.bytes[i + 1]) - Int(b.bytes[i + 1]))
                     + abs(Int(a.bytes[i + 2]) - Int(b.bytes[i + 2]))
            if diff < 60 { continue }
            count += 1
            if x < minX { minX = x }
            if x > maxX { maxX = x }
            if y < minY { minY = y }
            if y > maxY { maxY = y }
            if CGFloat(y) < hy - 2.5 * scale { above += 1 }
            if CGFloat(y) > hy + 2.5 * scale { below += 1 }
        }
    }
    if count < 35 || maxX < 0 { return nil }
    let topPt = (CGFloat(minY) - hy) / scale
    let bottomPt = (CGFloat(maxY) - hy) / scale
    let widthPt = CGFloat(maxX - minX + 1) / scale
    let heightPt = CGFloat(maxY - minY + 1) / scale
    // I-beam: ink well above and below the hotspot, narrow (<= ~8pt), tall (>= ~12pt)
    if above >= 15 && below >= 15 && topPt <= -4.5 && heightPt >= 12 && widthPt <= 9 {
        return true
    }
    // Arrow: tip at the hotspot, body only below/right of it
    if above <= 6 && bottomPt >= 8 {
        return false
    }
    return nil
}

/// Ask an app's accessibility tree to expose itself (browsers, Electron apps
/// lazily enable their AX tree only when an assistive client asks).
func axEnableApp(_ nameContains: String) -> [String: Any] {
    let needle = nameContains.lowercased()
    for app in NSWorkspace.shared.runningApplications {
        guard let n = app.localizedName?.lowercased() else { continue }
        if n.contains(needle) {
            let ax = AXUIElementCreateApplication(app.processIdentifier)
            AXUIElementSetMessagingTimeout(ax, 0.5)
            let e1 = AXUIElementSetAttributeValue(ax, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
            let e2 = AXUIElementSetAttributeValue(ax, "AXManualAccessibility" as CFString, kCFBooleanTrue)
            return ["ok": true, "app": app.localizedName ?? "", "pid": Int(app.processIdentifier),
                    "enhanced": Int(e1.rawValue), "manual": Int(e2.rawValue)]
        }
    }
    return ["ok": false, "error": "app not found: \(nameContains)"]
}

/// Debug helper: full AX info about whatever is under a point.
func axInfoAt(_ p: CGPoint) -> [String: Any] {
    guard let el = axElementAt(p) else { return ["ok": false, "error": "no element at point"] }
    var out: [String: Any] = ["ok": true]
    if let r = axString(el, kAXRoleAttribute) { out["role"] = r }
    if let r = axString(el, kAXSubroleAttribute) { out["subrole"] = r }
    if let r = axString(el, kAXTitleAttribute) { out["title"] = String(r.prefix(80)) }
    if let r = axString(el, kAXDescriptionAttribute) { out["desc"] = String(r.prefix(80)) }
    if let r = axString(el, kAXValueAttribute) { out["value"] = String(r.prefix(80)) }
    if let b = axBool(el, "AXEditable") { out["editable"] = b }
    if let b = axBool(el, kAXEnabledAttribute) { out["enabled"] = b }
    var settable = DarwinBoolean(false)
    if AXUIElementIsAttributeSettable(el, kAXValueAttribute as CFString, &settable) == .success {
        out["valueSettable"] = settable.boolValue
    }
    var names: CFArray?
    if AXUIElementCopyAttributeNames(el, &names) == .success, let arr = names as? [String] {
        out["attrs"] = arr
    }
    // parent chain roles
    var chain: [String] = []
    var cur: AXUIElement? = el
    for _ in 0..<5 {
        guard let c = cur else { break }
        chain.append(axString(c, kAXRoleAttribute) ?? "?")
        if let pref = axAttr(c, kAXParentAttribute), CFGetTypeID(pref) == AXUIElementGetTypeID() {
            cur = (pref as! AXUIElement)
        } else { break }
    }
    out["chain"] = chain
    out["isTextInput"] = isTextInputAt(p)
    return out
}

// MARK: - Ghost pointer overlay

final class GhostView: NSView {
    let accent = NSColor(srgbRed: 0.20, green: 0.60, blue: 1.0, alpha: 1.0)
    var currentCG: CGPoint = .zero
    var trail: [(CGPoint, CFTimeInterval)] = []
    var pulseTime: CFTimeInterval = -10
    var badgeText: String?
    var badgeTime: CFTimeInterval = -10
    var dragging = false
    var hiddenRing = false
    var drawPointer = false      // false = real system cursor is used
    var cursorKind = "arrow"     // "arrow" | "ibeam"

    // Exact macOS arrow pointer silhouette, traced from the real cursor bitmap
    // (device pixels / 2). Hotspot (tip) is at (0,0); y grows downward on screen.
    static let arrowPts: [(CGFloat, CGFloat)] = [
        (0.00, 0.00), (8.00, 8.00), (7.50, 8.50), (5.00, 8.50), (4.50, 9.00),
        (5.00, 9.50), (5.00, 10.50), (5.50, 11.00), (5.50, 11.50), (6.00, 12.00),
        (6.00, 13.00), (6.50, 13.50), (6.00, 14.00), (5.00, 14.00), (4.50, 13.50),
        (4.50, 12.50), (4.00, 12.00), (4.00, 11.50), (3.50, 11.00), (3.50, 10.50),
        (2.50, 9.50), (1.00, 11.00), (0.00, 11.00),
    ]

    // Exact macOS I-beam (text) cursor silhouette, traced from the real cursor
    // bitmap. Hotspot is the centre (0,0); 5.5 x 15.5 pt.
    static let ibeamPts: [(CGFloat, CGFloat)] = [
        (-2.75, -7.75), (2.75, -7.75), (2.75, -7.25), (1.75, -7.25), (1.25, -7.25),
        (0.75, -6.75), (0.75, -6.25), (0.25, -5.75), (0.25, 5.75), (0.75, 6.25),
        (0.75, 6.75), (1.25, 7.25), (1.75, 7.25), (2.75, 7.25), (2.75, 7.75),
        (-2.75, 7.75), (-2.75, 7.25), (-1.75, 7.25), (-1.25, 7.25), (-0.75, 6.75),
        (-0.75, 6.25), (-0.25, 5.75), (-0.25, -5.75), (-0.75, -6.25), (-0.75, -6.75),
        (-1.25, -7.25), (-1.75, -7.25), (-2.75, -7.25),
    ]

    func ringRect(_ c: CGPoint, _ r: CGFloat) -> CGRect {
        CGRect(x: c.x - r, y: c.y - r, width: r * 2, height: r * 2)
    }

    /// Builds the cursor outline at hotspot `c` (view coords are y-up, so flip).
    func cursorPath(at c: CGPoint, kind: String) -> CGPath {
        let pts = (kind == "ibeam") ? GhostView.ibeamPts : GhostView.arrowPts
        let path = CGMutablePath()
        for (i, p) in pts.enumerated() {
            let q = CGPoint(x: c.x + p.0, y: c.y - p.1)
            if i == 0 { path.move(to: q) } else { path.addLine(to: q) }
        }
        path.closeSubpath()
        return path
    }

    override func draw(_ dirtyRect: NSRect) {
        guard let ctx = NSGraphicsContext.current?.cgContext else { return }
        let c = CGPoint(x: bounds.midX, y: bounds.midY)
        let t = CACurrentMediaTime()

        // Motion trail (only when drawing the ghost pointer)
        if drawPointer && !hiddenRing {
            for (p, ts) in trail {
                let age = t - ts
                if age < 0.38 {
                    let k = max(0, 1.0 - age / 0.38)
                    let vp = CGPoint(x: c.x + (p.x - currentCG.x), y: c.y - (p.y - currentCG.y))
                    let r = 2.0 + 6.0 * k
                    ctx.setFillColor(accent.withAlphaComponent(0.24 * k).cgColor)
                    ctx.fillEllipse(in: ringRect(vp, r))
                }
            }
        }

        // Click / action ripples from the pointer hotspot
        for k in 0..<2 {
            let age = t - pulseTime - Double(k) * 0.09
            if age >= 0 && age < 0.55 {
                let u = age / 0.55
                let ease = 1.0 - pow(1.0 - u, 3.0)
                let r = 8.0 + 34.0 * CGFloat(ease)
                ctx.setLineWidth(3.0 * CGFloat(1.0 - u) + 0.5)
                ctx.setStrokeColor(accent.withAlphaComponent(0.85 * CGFloat(1.0 - u)).cgColor)
                ctx.strokeEllipse(in: ringRect(c, r))
            }
        }

        // Drawn ghost pointer (opt-in). By default the real system cursor is
        // used, so nothing is drawn on top of it.
        if drawPointer && !hiddenRing {
            let path = cursorPath(at: c, kind: cursorKind)

            // Soft accent halo — the "ghost" aura.
            ctx.saveGState()
            ctx.setShadow(offset: .zero, blur: 7, color: accent.withAlphaComponent(0.75).cgColor)
            ctx.addPath(path)
            ctx.setLineJoin(.round)
            ctx.setLineWidth(1.2)
            ctx.setStrokeColor(accent.withAlphaComponent(0.85).cgColor)
            ctx.strokePath()
            ctx.restoreGState()

            // White border (native cursor border), with a faint drop shadow
            ctx.saveGState()
            ctx.setShadow(offset: CGSize(width: 0, height: -0.4), blur: 1.4,
                          color: NSColor.black.withAlphaComponent(0.40).cgColor)
            ctx.addPath(path)
            ctx.setLineJoin(.round)
            ctx.setLineWidth(1.7)
            ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.98).cgColor)
            ctx.strokePath()
            ctx.restoreGState()

            // Black body, native size and shape
            ctx.addPath(path)
            ctx.setFillColor(NSColor(calibratedWhite: 0.04, alpha: 0.98).cgColor)
            ctx.fillPath()
        }

        drawBadge(ctx: ctx, c: c, t: t)
    }

    /// Badge labels can contain on-screen OCR text. Some characters make CoreText's
    /// font fallback abort (NSDictionary nil insert) when measured with the
    /// monospaced system font, so only draw plain Latin text.
    static func safeBadgeText(_ raw: String) -> String {
        var out = ""
        for scalar in raw.unicodeScalars {
            let v = scalar.value
            if (0x20...0x7E).contains(v) || (0xA0...0x17F).contains(v) {
                out.unicodeScalars.append(scalar)
            } else if v == 0x201C || v == 0x201D {
                out.append("\"")
            } else if v == 0x2018 || v == 0x2019 {
                out.append("'")
            } else if !CharacterSet.controlCharacters.contains(scalar) {
                out.append("?")
            }
        }
        return out.isEmpty ? "action" : out
    }

    func drawBadge(ctx: CGContext, c: CGPoint, t: CFTimeInterval) {
        guard let raw = badgeText else { return }
        let text = GhostView.safeBadgeText(raw)
        let age = t - badgeTime
        if age >= 1.25 { return }
        let alpha = age < 0.95 ? 1.0 : max(0.0, 1.0 - (age - 0.95) / 0.30)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .semibold),
            .foregroundColor: NSColor.white.withAlphaComponent(CGFloat(alpha)),
        ]
        let str = NSAttributedString(string: text, attributes: attrs)
        let sz = str.size()
        let padX: CGFloat = 8
        let padY: CGFloat = 4
        let bw = sz.width + padX * 2
        let bh = sz.height + padY * 2
        // Place the action badge below the pointer (above it if clipped).
        let lift: CGFloat = drawPointer ? 38 : 18
        var origin = CGPoint(x: c.x + (drawPointer ? 6 : 12), y: c.y - lift - bh)
        if origin.y < 6 { origin.y = c.y + 10 }
        if origin.x + bw > bounds.maxX - 6 { origin.x = bounds.maxX - 6 - bw }
        if origin.x < 6 { origin.x = 6 }
        let rect = CGRect(origin: origin, size: CGSize(width: bw, height: bh))
        let path = CGPath(roundedRect: rect, cornerWidth: bh / 2, cornerHeight: bh / 2, transform: nil)
        ctx.addPath(path)
        ctx.setFillColor(accent.withAlphaComponent(0.90 * CGFloat(alpha)).cgColor)
        ctx.fillPath()
        ctx.addPath(path)
        ctx.setStrokeColor(NSColor.white.withAlphaComponent(0.35 * CGFloat(alpha)).cgColor)
        ctx.setLineWidth(1.0)
        ctx.strokePath()
        str.draw(at: CGPoint(x: origin.x + padX, y: origin.y + padY))
    }
}

final class GhostUI: NSObject, NSApplicationDelegate {
    static let shared = GhostUI()
    var window: NSWindow!
    var view: GhostView!
    var timer: Timer?
    var started = false
    let winSize: CGFloat = 320

    func applicationDidFinishLaunching(_ notification: Notification) {
        setup()
    }

    func setup() {
        guard window == nil else { return }
        let rect = NSRect(x: -2000, y: -2000, width: winSize, height: winSize)
        let w = NSWindow(contentRect: rect, styleMask: [.borderless], backing: .buffered, defer: false)
        w.isOpaque = false
        w.backgroundColor = .clear
        w.hasShadow = false
        w.ignoresMouseEvents = true
        w.level = .screenSaver
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        w.isReleasedWhenClosed = false
        w.title = "ghost-pointer-overlay"
        let v = GhostView(frame: NSRect(x: 0, y: 0, width: winSize, height: winSize))
        w.contentView = v
        window = w
        view = v
        v.drawPointer = GhostState.shared.pointerOverlay
        let p = CGEvent(source: nil)?.location ?? CGPoint(x: 100, y: 100)
        view.currentCG = p
        place(p)
        if GhostState.shared.overlayEnabled {
            w.orderFrontRegardless()
            startSync()
        }
        started = true
    }

    // MARK: live pointer sync
    // Keeps the overlay window centred on the real system cursor, including
    // when the user moves their own mouse. In real-cursor mode this only
    // positions the overlay; in ghost-pointer mode it also moves the drawn
    // pointer so it always sits exactly on the real cursor (never a duplicate).

    var syncTimer: Timer?

    func startSync() {
        guard syncTimer == nil else { return }
        let t = Timer(timeInterval: 1.0 / 30.0, target: self, selector: #selector(syncSel), userInfo: nil, repeats: true)
        RunLoop.main.add(t, forMode: .common)
        syncTimer = t
    }

    func stopSync() {
        syncTimer?.invalidate()
        syncTimer = nil
    }

    @objc func syncSel() { syncPointer() }

    func syncPointer() {
        guard started, let v = view else { return }
        let p = CGEvent(source: nil)?.location ?? v.currentCG
        if abs(p.x - v.currentCG.x) < 0.01 && abs(p.y - v.currentCG.y) < 0.01 { return }
        let now = CACurrentMediaTime()
        let t = now
        let trailActive = v.trail.contains(where: { t - $0.1 < 0.40 })
        v.currentCG = p
        if v.drawPointer {
            v.trail.append((p, now))
            if v.trail.count > 24 { v.trail.removeFirst(v.trail.count - 24) }
            ensureTimer()
            v.needsDisplay = true
        } else if trailActive || (t - v.pulseTime < 1.15) || (t - v.badgeTime < 1.30) {
            v.needsDisplay = true
        }
        place(p)
    }

    func mainScreenHeight() -> CGFloat {
        // The screen whose frame origin is (0,0) is the CG main display.
        for s in NSScreen.screens {
            if s.frame.origin == .zero { return s.frame.height }
        }
        return NSScreen.screens.first?.frame.height ?? 1117
    }

    func place(_ p: CGPoint) {
        guard let w = window else { return }
        let h = mainScreenHeight()
        w.setFrameOrigin(NSPoint(x: p.x - winSize / 2, y: h - p.y - winSize / 2))
    }

    // MARK: animation timer

    func ensureTimer() {
        guard timer == nil else { return }
        let t = Timer(timeInterval: 1.0 / 60.0, target: self, selector: #selector(tickSel), userInfo: nil, repeats: true)
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    @objc func tickSel() { tick() }

    func tick() {
        guard let v = view else { return }
        let t = CACurrentMediaTime()
        let trailActive = v.trail.contains(where: { t - $0.1 < 0.40 })
        let active = (t - v.pulseTime < 1.15) || (t - v.badgeTime < 1.30) || trailActive || v.dragging
        v.needsDisplay = true
        if !active {
            timer?.invalidate()
            timer = nil
        }
    }

    // MARK: commands (callable from any thread)

    func moved(_ p: CGPoint) {
        DispatchQueue.main.async {
            guard self.started else { return }
            let now = CACurrentMediaTime()
            self.view.currentCG = p
            if self.view.drawPointer {
                self.view.trail.append((p, now))
                if self.view.trail.count > 24 { self.view.trail.removeFirst(self.view.trail.count - 24) }
                self.ensureTimer()
                self.view.needsDisplay = true
            }
            self.place(p)
        }
    }

    func pulse(label: String?) {
        guard GhostState.shared.overlayEnabled else { return }
        DispatchQueue.main.async {
            guard self.started else { return }
            if let real = CGEvent(source: nil)?.location {
                self.view.currentCG = real
                self.place(real)
            }
            let now = CACurrentMediaTime()
            self.view.pulseTime = now
            if let l = label {
                self.view.badgeText = String(l.prefix(24))
                self.view.badgeTime = now
            }
            self.ensureTimer()
            self.view.needsDisplay = true
        }
    }

    func badge(_ text: String) {
        guard GhostState.shared.overlayEnabled else { return }
        DispatchQueue.main.async {
            guard self.started else { return }
            if let real = CGEvent(source: nil)?.location {
                self.view.currentCG = real
                self.place(real)
            }
            self.view.badgeText = String(text.prefix(24))
            self.view.badgeTime = CACurrentMediaTime()
            self.ensureTimer()
            self.view.needsDisplay = true
        }
    }

    func setDragging(_ on: Bool) {
        DispatchQueue.main.async {
            guard self.started else { return }
            self.view.dragging = on
            if on { self.ensureTimer() }
            self.view.needsDisplay = true
        }
    }

    func setEnabled(_ on: Bool) {
        GhostState.shared.overlayEnabled = on
        DispatchQueue.main.async {
            guard self.started, let w = self.window else { return }
            if on {
                w.orderFrontRegardless()
                self.startSync()
                self.syncPointer()
                if GhostState.shared.pointerOverlay {
                    let p = CGEvent(source: nil)?.location ?? .zero
                    self.refreshHoverKind(at: p)
                }
            } else {
                w.orderOut(nil)
                self.stopSync()
            }
        }
    }

    /// real = use the actual macOS cursor (default; no duplicate pointer)
    /// ghost = draw a ghost pointer that mirrors the real cursor (arrow/I-beam)
    func setPointerOverlay(_ on: Bool) {
        GhostState.shared.pointerOverlay = on
        setEnabled(on)
        DispatchQueue.main.async {
            guard self.started else { return }
            self.view.drawPointer = on
            if on {
                let p = CGEvent(source: nil)?.location ?? .zero
                self.view.currentCG = p
                self.place(p)
                self.refreshHoverKind(at: p)
            } else {
                self.hoverSeq += 1
                self.view.trail.removeAll()
            }
            self.view.needsDisplay = true
        }
    }

    // MARK: hover cursor kind (arrow vs I-beam over text fields)

    private var hoverSeq = 0
    private let hoverQueue = DispatchQueue(label: "ghost.hover", qos: .userInitiated)
    private var lastHoverKind = "arrow"   // only touched on hoverQueue

    /// Asynchronously figure out whether the real macOS cursor at `p` is an
    /// I-beam (text field / form) or the arrow, and mirror it in the overlay.
    func refreshHoverKind(at p: CGPoint) {
        guard GhostState.shared.pointerOverlay else { return }
        hoverSeq += 1
        let seq = hoverSeq
        // Wait briefly: lets the window under the pointer update the real
        // cursor shape and lets the ghost motion trail fade out.
        hoverQueue.asyncAfter(deadline: .now() + 0.36) {
            let current: Int = DispatchQueue.main.sync { self.hoverSeq }
            if seq != current { return }
            let kind: String
            if let isBeam = detectCursorIsIBeam(at: p) {
                kind = isBeam ? "ibeam" : "arrow"
            } else {
                // Could not read the real cursor (hidden / capture failed):
                // fall back to asking Accessibility about the element.
                kind = isTextInputAt(p) ? "ibeam" : self.lastHoverKind
            }
            self.lastHoverKind = kind
            DispatchQueue.main.async {
                guard seq == self.hoverSeq, self.started else { return }
                if self.view.cursorKind != kind {
                    self.view.cursorKind = kind
                    self.view.needsDisplay = true
                }
            }
        }
    }

    /// kind: "arrow" | "ibeam" | "auto" (auto = mirror the real cursor shape)
    func setCursorKind(_ kind: String) {
        if kind == "auto" {
            let p = CGEvent(source: nil)?.location ?? .zero
            refreshHoverKind(at: p)
            return
        }
        hoverSeq += 1
        hoverQueue.async { self.lastHoverKind = kind }
        DispatchQueue.main.async {
            guard self.started else { return }
            if self.view.cursorKind != kind {
                self.view.cursorKind = kind
                self.view.needsDisplay = true
            }
        }
    }
}

// MARK: - Window management (Accessibility + visible pointer gestures)

struct WinFrame {
    var x: CGFloat
    var y: CGFloat
    var w: CGFloat
    var h: CGFloat
}

struct AXWinRef {
    let app: NSRunningApplication
    let element: AXUIElement
    let title: String
    var pid: Int32 { app.processIdentifier }
    var appName: String { app.localizedName ?? "" }
}

func axCopyRaw(_ el: AXUIElement, _ attr: String) -> CFTypeRef? {
    var ref: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(el, attr as CFString, &ref)
    return err == .success ? ref : nil
}

func axAppWindows(_ app: NSRunningApplication) -> [AXUIElement] {
    let ax = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(ax, 1.0)
    guard let ref = axCopyRaw(ax, kAXWindowsAttribute as String) else { return [] }
    return (ref as? [AXUIElement]) ?? []
}

func axTitleOf(_ el: AXUIElement) -> String {
    (axCopyRaw(el, kAXTitleAttribute as String) as? String) ?? ""
}

func axIsFullScreen(_ el: AXUIElement) -> Bool {
    (axCopyRaw(el, "AXFullScreen") as? NSNumber)?.boolValue ?? false
}

func axIsMinimized(_ el: AXUIElement) -> Bool {
    (axCopyRaw(el, kAXMinimizedAttribute as String) as? NSNumber)?.boolValue ?? false
}

func axWindowFrame(_ el: AXUIElement) -> WinFrame? {
    guard let pRef = axCopyRaw(el, kAXPositionAttribute as String),
          let sRef = axCopyRaw(el, kAXSizeAttribute as String),
          CFGetTypeID(pRef) == AXValueGetTypeID(),
          CFGetTypeID(sRef) == AXValueGetTypeID() else { return nil }
    var pt = CGPoint.zero
    var sz = CGSize.zero
    guard AXValueGetValue(pRef as! AXValue, .cgPoint, &pt),
          AXValueGetValue(sRef as! AXValue, .cgSize, &sz) else { return nil }
    return WinFrame(x: pt.x, y: pt.y, w: sz.width, h: sz.height)
}

@discardableResult
func axSetPos(_ el: AXUIElement, _ x: CGFloat, _ y: CGFloat) -> Bool {
    var pt = CGPoint(x: x, y: y)
    guard let v = AXValueCreate(.cgPoint, &pt) else { return false }
    return AXUIElementSetAttributeValue(el, kAXPositionAttribute as CFString, v) == .success
}

@discardableResult
func axSetSize(_ el: AXUIElement, _ w: CGFloat, _ h: CGFloat) -> Bool {
    var sz = CGSize(width: w, height: h)
    guard let v = AXValueCreate(.cgSize, &sz) else { return false }
    return AXUIElementSetAttributeValue(el, kAXSizeAttribute as CFString, v) == .success
}

/// Find an on-screen window by app name (substring, or "" / "front" for the
/// frontmost app), optional title substring, and index among matches.
func resolveAXWindow(app appArg: String, title titleArg: String, nth: Int) -> AXWinRef? {
    let needle = appArg.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    let regular = NSWorkspace.shared.runningApplications.filter {
        $0.activationPolicy == .regular && $0.processIdentifier != getpid()
    }
    var candidates: [NSRunningApplication] = []
    if needle.isEmpty || needle == "front" || needle == "frontmost" || needle == "active" {
        if let f = NSWorkspace.shared.frontmostApplication, f.processIdentifier != getpid() {
            candidates = [f]
        }
        if candidates.isEmpty { candidates = regular }
    } else {
        let exact = regular.filter { ($0.localizedName ?? "").lowercased() == needle }
        if !exact.isEmpty {
            candidates = exact
        } else {
            let sub = regular.filter { ($0.localizedName ?? "").lowercased().contains(needle) }
            if !sub.isEmpty {
                candidates = sub
            } else {
                candidates = regular.filter { ($0.bundleIdentifier ?? "").lowercased().contains(needle) }
            }
        }
    }
    let tn = titleArg.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    var matches: [AXWinRef] = []
    for app in candidates {
        for el in axAppWindows(app) {
            guard let fr = axWindowFrame(el), fr.w >= 60, fr.h >= 40 else { continue }
            let t = axTitleOf(el)
            if !tn.isEmpty && !t.lowercased().contains(tn) { continue }
            matches.append(AXWinRef(app: app, element: el, title: t))
        }
    }
    if matches.isEmpty { return nil }
    return matches[max(0, min(nth, matches.count - 1))]
}

func cgRectFromCocoa(_ r: CGRect, mainH: CGFloat) -> CGRect {
    CGRect(x: r.origin.x, y: mainH - (r.origin.y + r.height), width: r.width, height: r.height)
}

/// Visible frame (excludes menu bar + Dock) in CG top-left coordinates of the
/// screen containing `p`.
func screenVisibleCGFrame(containing p: CGPoint) -> CGRect {
    let H = GhostUI.shared.mainScreenHeight()
    let screens = NSScreen.screens
    var chosen: NSScreen?
    for s in screens {
        let full = cgRectFromCocoa(s.frame, mainH: H)
        if full.contains(p) { chosen = s; break }
    }
    if chosen == nil {
        chosen = screens.first(where: { $0.frame.origin == .zero }) ?? screens.first
    }
    guard let s = chosen else { return CGRect(x: 0, y: 0, width: 1728, height: 1117) }
    return cgRectFromCocoa(s.visibleFrame, mainH: H)
}

let FRAMES_PATH = BASE_DIR + "/frames.json"

func savedFrameKey(_ w: AXWinRef) -> String {
    "\(w.appName.lowercased())|\(w.title)"
}

func loadSavedFrames() -> [String: [String: Double]] {
    guard let data = fm.contents(atPath: FRAMES_PATH),
          let obj = try? JSONSerialization.jsonObject(with: data),
          let dict = obj as? [String: [String: Double]] else { return [:] }
    return dict
}

func storeSavedFrames(_ d: [String: [String: Double]]) {
    if let data = try? JSONSerialization.data(withJSONObject: d, options: [.prettyPrinted]) {
        try? data.write(to: URL(fileURLWithPath: FRAMES_PATH), options: .atomic)
    }
}

func smoothEase(_ t: Double) -> Double {
    let x = min(max(t, 0), 1)
    return x * x * x * (x * (x * 6 - 15) + 10)
}

// MARK: pointer-visible window gestures

func raiseAXWindow(_ win: AXWinRef) {
    win.app.activate(options: [.activateIgnoringOtherApps])
    AXUIElementPerformAction(win.element, kAXRaiseAction as CFString)
    gsleep(300_000)
}

func axWindowButton(_ el: AXUIElement, _ attrs: [String]) -> AXUIElement? {
    for a in attrs {
        if let ref = axCopyRaw(el, a), CFGetTypeID(ref) == AXUIElementGetTypeID() {
            return unsafeBitCast(ref, to: AXUIElement.self)
        }
    }
    return nil
}

func axButtonCenter(_ el: AXUIElement, _ attrs: [String]) -> CGPoint? {
    guard let b = axWindowButton(el, attrs), let f = axWindowFrame(b),
          f.w >= 4, f.h >= 4 else { return nil }
    let p = CGPoint(x: f.x + f.w / 2, y: f.y + f.h / 2)
    if p.x < -20 || p.y < -20 { return nil }
    return p
}

/// Where the pointer visually "grips" a window frame: title bar for moving, or
/// the bottom-right corner for resizing.
func grabPoint(for f: WinFrame, anchor: String) -> CGPoint {
    if anchor == "corner" {
        return CGPoint(x: f.x + f.w - 2, y: f.y + f.h - 2)
    }
    return CGPoint(x: f.x + f.w * 0.5, y: f.y + 13)
}

/// Animate an AX window to `target`. When `pointer` is true the real mouse
/// cursor travels to the grab point and then rides along with the window (as
/// if holding the title bar or dragging the resize corner).
@discardableResult
func animateAXWindow(_ el: AXUIElement, to target: WinFrame, move: Bool, resize: Bool,
                     speed: Double = 1.0, pointer: Bool = false, anchor: String = "title",
                     label: String? = nil) -> Bool {
    guard let start = axWindowFrame(el) else { return false }
    if pointer {
        humanMove(to: grabPoint(for: start, anchor: anchor), speed: speed)
        gsleep(UInt32(randRange(70, 160) * 1000))
        GhostUI.shared.badge(label ?? "drag")
    }
    let sp = max(0.15, speed)
    let dx = target.x - start.x, dy = target.y - start.y
    let dist = sqrt(dx * dx + dy * dy)
    let base: Double = resize ? ((move && dist > 40) ? 0.46 : 0.36) : (0.32 + Double(dist) / 2800.0)
    let duration = min(1.6, max(0.25, base / sp))
    let steps = max(6, Int(duration * 60.0))
    var bow: CGFloat = 0
    if move && !resize && dist > 90 {
        bow = min(14.0, max(3.0, dist * 0.02)) * (Bool.random() ? 1 : -1)
    }
    let nx: CGFloat = dist > 0 ? -dy / dist : 0
    let ny: CGFloat = dist > 0 ? dx / dist : 0
    for i in 1...steps {
        if Safety.shared.halted { return false }
        let e = smoothEase(Double(i) / Double(steps))
        let b = bow * CGFloat(sin(Double.pi * e))
        let fx = start.x + dx * CGFloat(e) + nx * b
        let fy = start.y + dy * CGFloat(e) + ny * b
        let fw = start.w + (target.w - start.w) * CGFloat(e)
        let fh = start.h + (target.h - start.h) * CGFloat(e)
        if resize { axSetSize(el, fw.rounded(), fh.rounded()) }
        if move { axSetPos(el, fx.rounded(), fy.rounded()) }
        if pointer {
            let pp = anchor == "corner"
                ? CGPoint(x: fx + fw - 2, y: fy + fh - 2)
                : CGPoint(x: fx + fw * 0.5, y: fy + 13)
            postMouse(.mouseMoved, pp)
            notifyMove(pp)
        }
        gsleep(15_500)
    }
    if Safety.shared.halted { return false }
    if resize { axSetSize(el, target.w.rounded(), target.h.rounded()) }
    if move { axSetPos(el, target.x.rounded(), target.y.rounded()) }
    if pointer {
        let pp = grabPoint(for: target, anchor: anchor)
        postMouse(.mouseMoved, pp)
        notifyMove(pp)
    }
    gsleep(90_000)
    return true
}

func handleWindowCommand(_ cmd: String, _ a: [String: Any]) -> [String: Any] {
    let appArg = (a["app"] as? String) ?? ""
    let titleArg = (a["title"] as? String) ?? ""
    let nth = Int(num(a, "nth", 0))
    guard let win = resolveAXWindow(app: appArg, title: titleArg, nth: nth) else {
        var msg = "window not found for app \"\(appArg.isEmpty ? "front" : appArg)\""
        if !titleArg.isEmpty { msg += " with title containing \"\(titleArg)\"" }
        return ["ok": false, "error": msg]
    }
    let el = win.element
    guard let cur0 = axWindowFrame(el) else {
        return ["ok": false, "error": "could not read frame of window \"\(win.title)\""]
    }
    let speed = max(0.15, num(a, "speed", 1.0))
    let raw = (a["raw"] as? NSNumber)?.boolValue ?? false
    let pointerFlag = (a["pointer"] as? NSNumber)?.boolValue ?? true
    let usePointer = pointerFlag && !raw
    var out: [String: Any] = ["app": win.appName, "title": win.title, "pid": Int(win.pid)]
    let fullscreenError = "window \"\(win.title)\" is fullscreen; exit fullscreen first (ghost win full <app> off)"

    // Window-changing gestures bring the window to the front and put the
    // pointer on it, so the user can actually see what is being moved.
    if usePointer && cmd != "winraise" {
        if axIsMinimized(el) {
            AXUIElementSetAttributeValue(el, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
            gsleep(400_000)
        }
        raiseAXWindow(win)
    }
    let cur = axWindowFrame(el) ?? cur0

    func finish() -> [String: Any] {
        let fin = axWindowFrame(el) ?? cur
        out["ok"] = true
        out["x"] = Double(fin.x); out["y"] = Double(fin.y)
        out["w"] = Double(fin.w); out["h"] = Double(fin.h)
        return out
    }

    switch cmd {
    case "winmove":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let center = CGPoint(x: cur.x + cur.w / 2, y: cur.y + cur.h / 2)
        let sf = screenVisibleCGFrame(containing: center)
        var tx = CGFloat(num(a, "x")), ty = CGFloat(num(a, "y"))
        if cur.w <= sf.width { tx = min(max(tx, sf.minX), sf.maxX - cur.w) }
        if cur.h <= sf.height { ty = min(max(ty, sf.minY), sf.maxY - cur.h) }
        let target = WinFrame(x: tx.rounded(), y: ty.rounded(), w: cur.w, h: cur.h)
        if raw {
            axSetPos(el, target.x, target.y)
            gsleep(80_000)
        } else {
            animateAXWindow(el, to: target, move: true, resize: false, speed: speed,
                            pointer: usePointer, anchor: "title", label: "move")
        }
        return finish()

    case "winresize":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let center = CGPoint(x: cur.x + cur.w / 2, y: cur.y + cur.h / 2)
        let sf = screenVisibleCGFrame(containing: center)
        var nw = max(160, CGFloat(num(a, "w", Double(cur.w))))
        var nh = max(100, CGFloat(num(a, "h", Double(cur.h))))
        nw = min(nw, sf.width); nh = min(nh, sf.height)
        let anchor = (a["anchor"] as? String) ?? "topleft"
        var nx = cur.x, ny = cur.y
        if anchor == "center" {
            nx = cur.x + (cur.w - nw) / 2
            ny = cur.y + (cur.h - nh) / 2
        }
        nx = min(max(nx, sf.minX), max(sf.minX, sf.maxX - nw))
        ny = min(max(ny, sf.minY), max(sf.minY, sf.maxY - nh))
        let target = WinFrame(x: nx.rounded(), y: ny.rounded(), w: nw.rounded(), h: nh.rounded())
        let moving = anchor == "center" && (abs(target.x - cur.x) > 1 || abs(target.y - cur.y) > 1)
        if raw {
            axSetSize(el, target.w, target.h)
            if moving { axSetPos(el, target.x, target.y) }
            gsleep(80_000)
        } else {
            animateAXWindow(el, to: target, move: moving, resize: true, speed: speed,
                            pointer: usePointer, anchor: "corner", label: "resize")
        }
        return finish()

    case "winframe":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let center = CGPoint(x: cur.x + cur.w / 2, y: cur.y + cur.h / 2)
        let sf = screenVisibleCGFrame(containing: center)
        let nw = min(max(160, CGFloat(num(a, "w", Double(cur.w)))), sf.width)
        let nh = min(max(100, CGFloat(num(a, "h", Double(cur.h)))), sf.height)
        var nx = CGFloat(num(a, "x", Double(cur.x))), ny = CGFloat(num(a, "y", Double(cur.y)))
        nx = min(max(nx, sf.minX), max(sf.minX, sf.maxX - nw))
        ny = min(max(ny, sf.minY), max(sf.minY, sf.maxY - nh))
        let target = WinFrame(x: nx.rounded(), y: ny.rounded(), w: nw.rounded(), h: nh.rounded())
        let resizing = abs(target.w - cur.w) > 2 || abs(target.h - cur.h) > 2
        if raw {
            axSetSize(el, target.w, target.h)
            axSetPos(el, target.x, target.y)
            gsleep(80_000)
        } else {
            animateAXWindow(el, to: target, move: true, resize: true, speed: speed,
                            pointer: usePointer, anchor: resizing ? "corner" : "title", label: "frame")
        }
        return finish()

    case "winmax":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let center = CGPoint(x: cur.x + cur.w / 2, y: cur.y + cur.h / 2)
        let sf = screenVisibleCGFrame(containing: center)
        let target = WinFrame(x: sf.minX, y: sf.minY, w: sf.width, h: sf.height)
        let already = abs(cur.x - target.x) < 4 && abs(cur.y - target.y) < 4 &&
                      abs(cur.w - target.w) < 4 && abs(cur.h - target.h) < 4
        if !already {
            var saved = loadSavedFrames()
            saved[savedFrameKey(win)] = ["x": Double(cur.x), "y": Double(cur.y),
                                         "w": Double(cur.w), "h": Double(cur.h)]
            storeSavedFrames(saved)
        }
        if already { out["saved"] = true; return finish() }
        if raw {
            axSetSize(el, target.w, target.h)
            axSetPos(el, target.x, target.y)
            gsleep(80_000)
            out["saved"] = true
            return finish()
        }
        if !usePointer {
            animateAXWindow(el, to: target, move: true, resize: true, speed: speed)
            out["saved"] = true
            return finish()
        }
        // Visible gesture: move pointer to the green button and Option-click
        // it (macOS "zoom" = maximize to the work area).
        if let gp = axButtonCenter(el, ["AXZoomButton"]) {
            humanMove(to: gp, speed: speed)
            gsleep(UInt32(randRange(70, 170) * 1000))
            GhostUI.shared.pulse(label: "maximize")
            let p = CGEvent(source: nil)?.location ?? gp
            postMouse(.leftMouseDown, p, button: .left, flags: [.maskAlternate])
            gsleep(UInt32(randRange(55, 100) * 1000))
            postMouse(.leftMouseUp, p, button: .left, flags: [.maskAlternate])
            GhostUI.shared.refreshHoverKind(at: p)
            var zoomed = false
            for _ in 0..<20 {
                gsleep(80_000)
                if axIsFullScreen(el) { break }
                if let f = axWindowFrame(el),
                   abs(f.x - target.x) < 12, abs(f.y - target.y) < 12,
                   abs(f.w - target.w) < 12, abs(f.h - target.h) < 12 {
                    zoomed = true
                    break
                }
            }
            if axIsFullScreen(el) {
                // Some apps ignored Option and went fullscreen; back out.
                AXUIElementSetAttributeValue(el, "AXFullScreen" as CFString, kCFBooleanFalse)
                gsleep(800_000)
            }
            if zoomed {
                gsleep(150_000)
                out["saved"] = true
                return finish()
            }
        }
        // Fallback: pointer grabs the title bar while the window expands.
        animateAXWindow(el, to: target, move: true, resize: true, speed: speed,
                        pointer: true, anchor: "title", label: "maximize")
        out["saved"] = true
        return finish()

    case "winrestore":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let key = savedFrameKey(win)
        let saved = loadSavedFrames()
        var f = saved[key]
        if f == nil {
            let prefix = (win.appName.lowercased()) + "|"
            let cands = saved.filter { $0.key.hasPrefix(prefix) }
            if cands.count == 1 { f = cands.first?.value }
        }
        guard let sfDict = f,
              let sx = sfDict["x"], let sy = sfDict["y"],
              let sw = sfDict["w"], let sh = sfDict["h"] else {
            return ["ok": false, "error": "no saved frame for \"\(win.title)\" (\(win.appName)); maximize it first"]
        }
        let sc = screenVisibleCGFrame(containing: CGPoint(x: sx + sw / 2, y: sy + sh / 2))
        let nw = min(max(160, sw), sc.width), nh = min(max(100, sh), sc.height)
        let nx = min(max(sx, sc.minX), max(sc.minX, sc.maxX - nw))
        let ny = min(max(sy, sc.minY), max(sc.minY, sc.maxY - nh))
        let target = WinFrame(x: nx.rounded(), y: ny.rounded(), w: nw.rounded(), h: nh.rounded())
        let resizing = abs(target.w - cur.w) > 2 || abs(target.h - cur.h) > 2
        if raw {
            axSetSize(el, target.w, target.h)
            axSetPos(el, target.x, target.y)
            gsleep(80_000)
        } else {
            animateAXWindow(el, to: target, move: true, resize: true, speed: speed,
                            pointer: usePointer, anchor: resizing ? "corner" : "title", label: "restore")
        }
        return finish()

    case "wincenter":
        if axIsFullScreen(el) { return ["ok": false, "error": fullscreenError] }
        let center = CGPoint(x: cur.x + cur.w / 2, y: cur.y + cur.h / 2)
        let sf = screenVisibleCGFrame(containing: center)
        let target = WinFrame(x: (sf.midX - cur.w / 2).rounded(), y: (sf.midY - cur.h / 2).rounded(),
                              w: cur.w, h: cur.h)
        if raw {
            axSetPos(el, target.x, target.y)
            gsleep(80_000)
        } else {
            animateAXWindow(el, to: target, move: true, resize: false, speed: speed,
                            pointer: usePointer, anchor: "title", label: "center")
        }
        return finish()

    case "winfull":
        let mode = (a["state"] as? String) ?? "toggle"
        let curFS = axIsFullScreen(el)
        let want: Bool
        switch mode {
        case "on": want = true
        case "off": want = false
        default: want = !curFS
        }
        if want == curFS {
            out["ok"] = true
            out["fullscreen"] = want
            return out
        }
        // Visible gesture: real click on the green button. In fullscreen the
        // traffic lights hide at the top-left until the pointer moves there,
        // so hover briefly before clicking.
        if !raw && usePointer, let gp = axButtonCenter(el, ["AXFullScreenButton", "AXZoomButton"]) {
            humanMove(to: gp, speed: speed)
            gsleep(UInt32(randRange(120, 220) * 1000))
            if !want { gsleep(350_000) } // let the hidden fullscreen bar reveal
            GhostUI.shared.pulse(label: want ? "fullscreen" : "exit full")
            let p = CGEvent(source: nil)?.location ?? gp
            postMouse(.leftMouseDown, p, button: .left)
            gsleep(UInt32(randRange(55, 100) * 1000))
            postMouse(.leftMouseUp, p, button: .left)
            GhostUI.shared.refreshHoverKind(at: p)
            for _ in 0..<25 {
                gsleep(90_000)
                if axIsFullScreen(el) == want { break }
            }
            if axIsFullScreen(el) == want {
                out["ok"] = true
                out["fullscreen"] = want
                return out
            }
        }
        var settable = DarwinBoolean(false)
        let e0 = AXUIElementIsAttributeSettable(el, "AXFullScreen" as CFString, &settable)
        if e0 != .success || !settable.boolValue {
            return ["ok": false, "error": "window \"\(win.title)\" does not support fullscreen"]
        }
        let err = AXUIElementSetAttributeValue(el, "AXFullScreen" as CFString,
                                               want ? kCFBooleanTrue : kCFBooleanFalse)
        if err != .success {
            return ["ok": false, "error": "fullscreen change failed (AX error \(err.rawValue))"]
        }
        gsleep(350_000)
        out["ok"] = true
        out["fullscreen"] = want
        return out

    case "winmin":
        if !raw && usePointer, let gp = axButtonCenter(el, ["AXMinimizeButton"]) {
            humanMove(to: gp, speed: speed)
            gsleep(UInt32(randRange(70, 170) * 1000))
            GhostUI.shared.pulse(label: "minimize")
            let p = CGEvent(source: nil)?.location ?? gp
            postMouse(.leftMouseDown, p, button: .left)
            gsleep(UInt32(randRange(55, 100) * 1000))
            postMouse(.leftMouseUp, p, button: .left)
            GhostUI.shared.refreshHoverKind(at: p)
            gsleep(400_000)
            if axIsMinimized(el) {
                out["ok"] = true
                out["minimized"] = true
                return out
            }
        }
        let err = AXUIElementSetAttributeValue(el, kAXMinimizedAttribute as CFString, kCFBooleanTrue)
        if err != .success {
            return ["ok": false, "error": "minimize failed (AX error \(err.rawValue))"]
        }
        out["ok"] = true
        out["minimized"] = true
        return out

    case "winraise":
        raiseAXWindow(win)
        gsleep(80_000)
        out["ok"] = true
        return out

    default:
        return ["ok": false, "error": "unknown window command: \(cmd)"]
    }
}

// MARK: - Command execution

func jsonString(_ obj: Any) -> String {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
          let s = String(data: data, encoding: .utf8) else { return "{\"ok\":false,\"error\":\"encode failed\"}" }
    return s
}

func num(_ a: [String: Any], _ k: String, _ def: Double = 0) -> Double {
    (a[k] as? NSNumber)?.doubleValue ?? def
}

func pointArg(_ v: Any?) -> CGPoint? {
    guard let arr = v as? [Any], arr.count >= 2,
          let x = (arr[0] as? NSNumber)?.doubleValue,
          let y = (arr[1] as? NSNumber)?.doubleValue else { return nil }
    return CGPoint(x: x, y: y)
}

func regionArg(_ a: [String: Any]) -> CGRect? {
    guard let r = a["region"] as? [Any], r.count == 4 else { return nil }
    let v = r.map { (($0 as? NSNumber)?.doubleValue ?? 0) }
    return CGRect(x: v[0], y: v[1], width: v[2], height: v[3])
}

let serverRef = SocketServer()

func execute(_ cmd: String, _ a: [String: Any]) -> [String: Any] {
    switch cmd {
    case "ping":
        return ["ok": true, "pong": true, "pid": getpid(), "trusted": AXIsProcessTrusted(), "version": VERSION,
                "safety": Safety.shared.state()]

    case "status":
        let p = CGEvent(source: nil)?.location ?? .zero
        let front = NSWorkspace.shared.frontmostApplication?.localizedName ?? ""
        var screens: [[String: Any]] = []
        for s in NSScreen.screens {
            let f = s.frame
            let h = GhostUI.shared.mainScreenHeight()
            screens.append(["x": f.origin.x, "y": h - f.maxY, "w": f.width, "h": f.height,
                            "scale": s.backingScaleFactor, "main": f.origin == .zero])
        }
        return ["ok": true, "pid": getpid(), "version": VERSION, "safety": Safety.shared.state(),
                "trusted": AXIsProcessTrusted(), "x": p.x, "y": p.y,
                "overlay": GhostState.shared.overlayEnabled, "frontmost": front,
                "pointer": GhostState.shared.pointerOverlay ? "ghost" : "real",
                "screens": screens]

    case "pos":
        let p = CGEvent(source: nil)?.location ?? .zero
        return ["ok": true, "x": p.x, "y": p.y]

    case "move":
        let mWant = (a["expect_app"] as? String) ?? ""
        let mWin = (a["expect_window"] as? String) ?? ""
        if !mWant.isEmpty || !mWin.isEmpty {
            if let err = Safety.shared.bindFocus(expect: mWant, expectWindow: mWin) {
                return ["ok": false, "error": err, "focus_mismatch": true]
            }
        }
        let p = CGPoint(x: num(a, "x"), y: num(a, "y"))
        if (a["human"] as? NSNumber)?.boolValue == true {
            humanMove(to: p, speed: num(a, "speed", 1.0))
        } else {
            moveCursor(to: p, duration: num(a, "duration", 0))
        }
        return ["ok": true, "x": p.x, "y": p.y]

    case "moveby":
        let cur = CGEvent(source: nil)?.location ?? .zero
        let p = CGPoint(x: cur.x + num(a, "dx"), y: cur.y + num(a, "dy"))
        if (a["human"] as? NSNumber)?.boolValue == true {
            humanMove(to: p, speed: num(a, "speed", 1.0))
        } else {
            moveCursor(to: p, duration: num(a, "duration", 0))
        }
        return ["ok": true, "x": p.x, "y": p.y]

    case "click":
        let cWant = (a["expect_app"] as? String) ?? ""
        let cWin = (a["expect_window"] as? String) ?? ""
        if !cWant.isEmpty || !cWin.isEmpty {
            if let err = Safety.shared.bindFocus(expect: cWant, expectWindow: cWin) {
                return ["ok": false, "error": err.replacingOccurrences(of: "refusing to type", with: "refusing to click"),
                        "focus_mismatch": true]
            }
        }
        let button = (a["button"] as? String) ?? "left"
        let count = max(1, Int(num(a, "count", 1)))
        let human = (a["human"] as? NSNumber)?.boolValue ?? false
        let target: CGPoint
        if let pt = pointArg(a["at"]) {
            target = pt
        } else {
            target = CGEvent(source: nil)?.location ?? .zero
        }
        if human {
            humanClick(at: target, button: button, count: count, holdMs: num(a, "hold", 0), speed: num(a, "speed", 1.0))
        } else {
            if pointArg(a["at"]) != nil {
                moveCursor(to: target, duration: num(a, "duration", 0))
                gsleep(25000)
            }
            clickMouse(at: target, button: button, count: count, holdMs: num(a, "hold", 0))
        }
        var label = "click"
        if button == "right" { label = "right click" }
        if button == "middle" { label = "middle click" }
        if count == 2 { label = (button == "left" ? "double click" : label + " x2") }
        if count > 2 { label += " x\(count)" }
        GhostUI.shared.pulse(label: label)
        return ["ok": true, "x": target.x, "y": target.y]

    case "down":
        let button = (a["button"] as? String) ?? "left"
        let t = mouseTypes(button)
        let p = CGEvent(source: nil)?.location ?? .zero
        postMouse(t.down, p, button: t.btn)
        GhostUI.shared.setDragging(true)
        GhostUI.shared.badge("drag")
        return ["ok": true]

    case "up":
        let button = (a["button"] as? String) ?? "left"
        let t = mouseTypes(button)
        let p = CGEvent(source: nil)?.location ?? .zero
        postMouse(t.up, p, button: t.btn)
        GhostUI.shared.setDragging(false)
        return ["ok": true]

    case "drag":
        guard let from = pointArg(a["from"]), let to = pointArg(a["to"]) else {
            return ["ok": false, "error": "drag needs from:[x,y] and to:[x,y]"]
        }
        let dWant = (a["expect_app"] as? String) ?? ""
        let dWin = (a["expect_window"] as? String) ?? ""
        if !dWant.isEmpty || !dWin.isEmpty {
            if let err = Safety.shared.bindFocus(expect: dWant, expectWindow: dWin) {
                return ["ok": false, "error": err.replacingOccurrences(of: "refusing to type", with: "refusing to drag"),
                        "focus_mismatch": true]
            }
        }
        let button = (a["button"] as? String) ?? "left"
        GhostUI.shared.setDragging(true)
        GhostUI.shared.badge("drag")
        if (a["human"] as? NSNumber)?.boolValue == true {
            humanDrag(from: from, to: to, button: button, duration: num(a, "duration", 0), speed: num(a, "speed", 1.0))
        } else {
            dragMouse(from: from, to: to, button: button, duration: num(a, "duration", 0.35))
        }
        GhostUI.shared.setDragging(false)
        return ["ok": true, "x": to.x, "y": to.y]

    case "scroll":
        let scWant = (a["expect_app"] as? String) ?? ""
        let scWin = (a["expect_window"] as? String) ?? ""
        if !scWant.isEmpty || !scWin.isEmpty {
            if let err = Safety.shared.bindFocus(expect: scWant, expectWindow: scWin) {
                return ["ok": false, "error": err.replacingOccurrences(of: "refusing to type", with: "refusing to scroll"),
                        "focus_mismatch": true]
            }
        }
        let human = (a["human"] as? NSNumber)?.boolValue ?? false
        if let pt = pointArg(a["at"]) {
            if human {
                humanMove(to: pt, speed: num(a, "speed", 1.0))
            } else {
                moveCursor(to: pt, duration: 0)
            }
            gsleep(25000)
        }
        let dy = num(a, "dy")
        let dx = num(a, "dx")
        let unit = (a["unit"] as? String) ?? "pixel"
        if human {
            humanScroll(dy: dy, dx: dx, unit: unit, speed: num(a, "speed", 1.0))
        } else {
            scrollWheel(dx: dx, dy: dy, unit: unit)
        }
        var label = "scroll"
        if abs(dy) >= abs(dx) && dy != 0 { label += dy > 0 ? " down" : " up" }
        else if dx != 0 { label += dx > 0 ? " right" : " left" }
        GhostUI.shared.badge(label)
        return ["ok": true]

    case "type":
        let text = (a["text"] as? String) ?? ""
        if let err = Safety.shared.bindFocus(expect: (a["expect_app"] as? String) ?? "",
                                             expectWindow: (a["expect_window"] as? String) ?? "") {
            return ["ok": false, "error": err, "focus_mismatch": true]
        }
        if (a["human"] as? NSNumber)?.boolValue == true {
            humanType(text, wpm: num(a, "wpm", 62.0), typoRate: num(a, "typos", 0.0), speed: num(a, "speed", 1.0))
        } else {
            typeText(text, delayMs: num(a, "delay", 0.0012))
        }
        if !Safety.shared.halted { GhostUI.shared.badge("type \(text.count) chars") }
        return ["ok": true, "chars": text.count]

    case "ocr":
        return ocrItems(region: regionArg(a))

    case "axat":
        return axInfoAt(CGPoint(x: num(a, "x"), y: num(a, "y")))

    case "axenable":
        return axEnableApp((a["app"] as? String) ?? "")

    case "cursor":
        GhostUI.shared.setCursorKind((a["kind"] as? String) ?? "auto")
        return ["ok": true, "kind": (a["kind"] as? String) ?? "auto"]

    case "pointer":
        let ghost = ((a["mode"] as? String) ?? "real") == "ghost"
        GhostUI.shared.setPointerOverlay(ghost)
        return ["ok": true, "mode": ghost ? "ghost" : "real"]

    case "find":
        let query = (a["text"] as? String) ?? ""
        if query.isEmpty { return ["ok": false, "error": "find needs text"] }
        let res = ocrItems(region: regionArg(a))
        guard res["ok"] as? Bool == true, let items = res["items"] as? [[String: Any]] else { return res }
        let exact = (a["exact"] as? NSNumber)?.boolValue ?? false
        let (best, matches) = matchText(query, items: items, exact: exact)
        var out: [String: Any] = ["ok": true, "query": query, "matches": matches]
        if let b = best { out["best"] = b }
        return out

    case "clicktext":
        let query = (a["text"] as? String) ?? ""
        if query.isEmpty { return ["ok": false, "error": "clicktext needs text"] }
        let ctWant = (a["expect_app"] as? String) ?? ""
        let ctWin = (a["expect_window"] as? String) ?? ""
        func ctBind() -> [String: Any]? {
            if ctWant.isEmpty && ctWin.isEmpty { return nil }
            if let err = Safety.shared.bindFocus(expect: ctWant, expectWindow: ctWin) {
                return ["ok": false, "error": err.replacingOccurrences(of: "refusing to type", with: "refusing to click"),
                        "focus_mismatch": true]
            }
            return nil
        }
        if let bad = ctBind() { return bad }
        let res = ocrItems(region: regionArg(a))
        guard res["ok"] as? Bool == true, let items = res["items"] as? [[String: Any]] else { return res }
        let exact = (a["exact"] as? NSNumber)?.boolValue ?? false
        let (_, matches) = matchText(query, items: items, exact: exact)
        let nth = max(0, Int(num(a, "nth", 0)))
        if matches.isEmpty { return ["ok": false, "error": "text not found on screen: \(query)"] }
        if nth >= matches.count { return ["ok": false, "error": "only \(matches.count) match(es) for: \(query)"] }
        let m = matches[nth]
        var tx = (m["cx"] as? Double) ?? 0
        var ty = (m["cy"] as? Double) ?? 0
        if let o = a["offset"] as? [Any], o.count >= 2 {
            tx += (o[0] as? NSNumber)?.doubleValue ?? 0
            ty += (o[1] as? NSNumber)?.doubleValue ?? 0
        }
        if let bad = ctBind() { return bad }
        if !Safety.shared.checkpoint() {
            return ["ok": false, "error": "focus or safety changed before click", "focus_mismatch": true]
        }
        let button = (a["button"] as? String) ?? "left"
        let count = max(1, Int(num(a, "count", 1)))
        let human = (a["human"] as? NSNumber)?.boolValue ?? true
        let target = CGPoint(x: tx, y: ty)
        if human {
            humanClick(at: target, button: button, count: count, holdMs: num(a, "hold", 0), speed: num(a, "speed", 1.0))
        } else {
            moveCursor(to: target, duration: 0)
            gsleep(25000)
            clickMouse(at: target, button: button, count: count, holdMs: num(a, "hold", 0))
        }
        let foundText = (m["text"] as? String) ?? query
        let label = (count == 2 ? "double click " : "click ") + "\"\(String(foundText.prefix(18)))\""
        GhostUI.shared.pulse(label: label)
        var out: [String: Any] = ["ok": true, "x": tx, "y": ty, "text": foundText,
                                  "matches": matches.count, "nth": nth]
        if let c = m["conf"] { out["conf"] = c }
        return out

    case "wait":
        let ms = min(max(0, num(a, "ms", 0)), 600000)
        let until = epochNow() + ms / 1000.0
        while epochNow() < until && Safety.shared.checkpoint() { usleep(20_000) }
        return ["ok": true]

    case "safety":
        return ["ok": true, "safety": Safety.shared.state()]

    case "estop":
        let reason = (a["reason"] as? String) ?? "ui"
        Safety.shared.latch(reason.isEmpty ? "ui" : reason, detail: (a["detail"] as? String) ?? "")
        return ["ok": true, "safety": Safety.shared.state()]

    case "arm":
        Safety.shared.arm()
        return ["ok": true, "safety": Safety.shared.state()]

    case "abort":
        let was = Safety.shared.abort((a["reason"] as? String) ?? "cancelled", detail: (a["detail"] as? String) ?? "")
        return ["ok": true, "aborted": was, "safety": Safety.shared.state()]

    case "busy":
        Safety.shared.busy(num(a, "seconds", 3))
        return ["ok": true]
    case "takeover_busy":
        Safety.shared.takeoverBusy(num(a, "seconds", 0))
        return ["ok": true]

    case "key":
        let keys = (a["keys"] as? String) ?? ""
        let kWant = (a["expect_app"] as? String) ?? ""
        let kWin = (a["expect_window"] as? String) ?? ""
        if !kWant.isEmpty || !kWin.isEmpty {
            if let err = Safety.shared.bindFocus(expect: kWant, expectWindow: kWin) {
                return ["ok": false, "error": err.replacingOccurrences(of: "refusing to type", with: "refusing to press keys"),
                        "focus_mismatch": true]
            }
        }
        if let err = pressCombo(keys) { return ["ok": false, "error": err] }
        GhostUI.shared.badge("key \(keys.lowercased())")
        return ["ok": true]

    case "overlay":
        let on = (a["enabled"] as? NSNumber)?.boolValue ?? true
        GhostUI.shared.setEnabled(on)
        return ["ok": true, "overlay": on]

    case "screenshot":
        let path = (a["path"] as? String) ?? "/tmp/ghost-shot-\(Int(Date().timeIntervalSince1970 * 1000)).png"
        var args = ["-x"]
        if (a["cursor"] as? NSNumber)?.boolValue == true { args.append("-C") }
        if let region = a["region"] as? [Any], region.count == 4 {
            let r = region.map { (($0 as? NSNumber)?.doubleValue ?? 0).rounded() }
            args += ["-R", "\(Int(r[0])),\(Int(r[1])),\(Int(r[2])),\(Int(r[3]))"]
        }
        args.append(path)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        proc.arguments = args
        do {
            try proc.run()
            proc.waitUntilExit()
        } catch {
            return ["ok": false, "error": "screencapture failed: \(error.localizedDescription)"]
        }
        return fm.fileExists(atPath: path)
            ? ["ok": true, "path": path]
            : ["ok": false, "error": "screencapture rc=\(proc.terminationStatus)"]

    case "windows":
        let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
        let list = (CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]]) ?? []
        var out: [[String: Any]] = []
        for w in list {
            let layer = (w[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
            if layer > 30 { continue }
            let owner = (w[kCGWindowOwnerName as String] as? String) ?? ""
            if owner.isEmpty { continue }
            let name = (w[kCGWindowName as String] as? String) ?? ""
            let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.intValue ?? 0
            guard let b = w[kCGWindowBounds as String] as? [String: Any] else { continue }
            let x = (b["X"] as? NSNumber)?.doubleValue ?? 0
            let y = (b["Y"] as? NSNumber)?.doubleValue ?? 0
            let ww = (b["Width"] as? NSNumber)?.doubleValue ?? 0
            let hh = (b["Height"] as? NSNumber)?.doubleValue ?? 0
            if ww < 2 || hh < 2 { continue }
            out.append(["owner": owner, "name": name, "pid": pid, "layer": layer,
                        "x": x, "y": y, "w": ww, "h": hh])
        }
        return ["ok": true, "windows": out]

    case "winmove", "winresize", "winframe", "winmax", "winrestore", "wincenter",
         "winfull", "winmin", "winraise":
        return handleWindowCommand(cmd, a)

    case "wininfo":
        let appArg = (a["app"] as? String) ?? ""
        let titleArg = (a["title"] as? String) ?? ""
        let nth = Int(num(a, "nth", 0))
        guard let win = resolveAXWindow(app: appArg, title: titleArg, nth: nth),
              let f = axWindowFrame(win.element) else {
            return ["ok": false, "error": "window not found"]
        }
        var buttons: [String: [Double]] = [:]
        for (name, attr) in [("close", "AXCloseButton"), ("minimize", "AXMinimizeButton"),
                             ("zoom", "AXZoomButton"), ("fullscreen", "AXFullScreenButton")] {
            if let b = axWindowButton(win.element, [attr]), let bf = axWindowFrame(b) {
                buttons[name] = [Double(bf.x), Double(bf.y), Double(bf.w), Double(bf.h)]
            }
        }
        return ["ok": true, "app": win.appName, "title": win.title, "pid": Int(win.pid),
                "x": Double(f.x), "y": Double(f.y), "w": Double(f.w), "h": Double(f.h),
                "fullscreen": axIsFullScreen(win.element), "minimized": axIsMinimized(win.element),
                "buttons": buttons]

    case "quit":
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.20) {
            glog("quit command received")
            unlink(SOCK_PATH)
            exit(0)
        }
        return ["ok": true, "bye": true]

    default:
        return ["ok": false, "error": "unknown command: \(cmd)"]
    }
}

/// Input commands run one at a time on this queue; control commands (stop,
/// resume, status) are answered immediately on the client's own thread, so a
/// stop is never stuck behind the typing it is meant to stop.
let inputQueue = DispatchQueue(label: "ghost.commands")

func handleLine(_ line: String, fd: Int32 = -1) -> String {
    let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty { return jsonString(["ok": false, "error": "empty request"]) }
    guard let data = trimmed.data(using: .utf8),
          let parsed = try? JSONSerialization.jsonObject(with: data),
          let obj = parsed as? [String: Any],
          let cmd = obj["cmd"] as? String else {
        return jsonString(["ok": false, "error": "invalid json request"])
    }
    if CONTROL_COMMANDS.contains(cmd) { return jsonString(execute(cmd, obj)) }
    return inputQueue.sync { () -> String in
        guard INPUT_COMMANDS.contains(cmd) else { return jsonString(execute(cmd, obj)) }
        if let refusal = Safety.shared.begin(cmd, fd: fd) { return jsonString(refusal) }
        let res = execute(cmd, obj)
        if let halted = Safety.shared.end() { return jsonString(Safety.shared.haltedReply(halted, cmd: cmd)) }
        return jsonString(res)
    }
}

// MARK: - Unix socket server

final class SocketServer {
    private var listenFD: Int32 = -1
    let clientQueue = DispatchQueue(label: "ghost.clients", attributes: .concurrent)

    func start() {
        try? fm.createDirectory(atPath: BASE_DIR, withIntermediateDirectories: true)
        unlink(SOCK_PATH)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        if fd < 0 { glog("socket() failed errno=\(errno)"); return }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(SOCK_PATH.utf8CString)
        withUnsafeMutablePointer(to: &addr.sun_path) { p in
            p.withMemoryRebound(to: CChar.self, capacity: 104) { dst in
                for (i, b) in bytes.enumerated() where i < 104 { dst[i] = b }
            }
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let br = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) }
        }
        if br != 0 { glog("bind failed errno=\(errno)"); close(fd); return }
        chmod(SOCK_PATH, 0o600)
        if listen(fd, 32) != 0 { glog("listen failed errno=\(errno)"); close(fd); return }
        listenFD = fd
        glog("listening on \(SOCK_PATH)")
        let t = Thread { [weak self] in self?.acceptLoop(fd) }
        t.start()
    }

    private func acceptLoop(_ fd: Int32) {
        while true {
            let c = accept(fd, nil, nil)
            if c < 0 {
                if errno == EINTR { continue }
                break
            }
            clientQueue.async { [weak self] in self?.handleClient(c) }
        }
    }

    private func handleClient(_ fd: Int32) {
        defer { close(fd) }
        var buf = [UInt8]()
        var chunk = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = chunk.withUnsafeMutableBytes { read(fd, $0.baseAddress, $0.count) }
            if n <= 0 { break }
            buf.append(contentsOf: chunk[0..<n])
            while let nl = buf.firstIndex(of: 0x0A) {
                let lineBytes = Array(buf[0..<nl])
                buf.removeFirst(nl + 1)
                let line = String(decoding: lineBytes, as: UTF8.self)
                let resp = handleLine(line, fd: fd)
                let out = Array((resp + "\n").utf8)
                _ = out.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            }
            if buf.count > 20_000_000 { break }
        }
    }
}

// MARK: - CLI client (ctl-json)

func connectSocket() -> Int32 {
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    if fd < 0 { return -1 }
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(SOCK_PATH.utf8CString)
    withUnsafeMutablePointer(to: &addr.sun_path) { p in
        p.withMemoryRebound(to: CChar.self, capacity: 104) { dst in
            for (i, b) in bytes.enumerated() where i < 104 { dst[i] = b }
        }
    }
    let len = socklen_t(MemoryLayout<sockaddr_un>.size)
    let r = withUnsafePointer(to: &addr) { ptr in
        ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, len) }
    }
    if r != 0 { close(fd); return -1 }
    return fd
}

func readLineFrom(_ fd: Int32) -> String? {
    var bytes = [UInt8]()
    var ch: UInt8 = 0
    while true {
        let n = read(fd, &ch, 1)
        if n <= 0 {
            if bytes.isEmpty { return nil }
            break
        }
        if ch == 0x0A { break }
        bytes.append(ch)
        if bytes.count > 50_000_000 { break }
    }
    return String(decoding: bytes, as: UTF8.self)
}

func runCtl() -> Never {
    let sfd = connectSocket()
    if sfd < 0 {
        FileHandle.standardError.write(Data("ghostd is not running (cannot connect to \(SOCK_PATH))\n".utf8))
        exit(2)
    }
    var inBuf = [UInt8]()
    var chunk = [UInt8](repeating: 0, count: 65536)
    while true {
        let n = chunk.withUnsafeMutableBytes { read(0, $0.baseAddress, $0.count) }
        if n <= 0 { break }
        inBuf.append(contentsOf: chunk[0..<n])
        while let nl = inBuf.firstIndex(of: 0x0A) {
            let lineBytes = Array(inBuf[0..<nl])
            inBuf.removeFirst(nl + 1)
            let line = String(decoding: lineBytes, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
            if line.isEmpty { continue }
            let payload = Array((line + "\n").utf8)
            _ = payload.withUnsafeBytes { write(sfd, $0.baseAddress, $0.count) }
            if let resp = readLineFrom(sfd) {
                print(resp)
                fflush(stdout)
            } else {
                FileHandle.standardError.write(Data("connection closed by ghostd\n".utf8))
                exit(3)
            }
        }
    }
    close(sfd)
    exit(0)
}

// MARK: - Daemon entry

func daemonAlreadyRunning() -> Bool {
    let fd = connectSocket()
    if fd >= 0 { close(fd); return true }
    return false
}

func runDaemon() -> Never {
    try? fm.createDirectory(atPath: BASE_DIR, withIntermediateDirectories: true)
    if daemonAlreadyRunning() {
        glog("daemon already running; exiting")
        exit(0)
    }
    signal(SIGHUP, SIG_IGN)
    signal(SIGPIPE, SIG_IGN)
    if ProcessInfo.processInfo.environment["GHOSTD_HEADLESS"] == "1" {
        // Control plane only (no overlay, event tap or watchdog): for automated tests.
        glog("starting headless pid=\(getpid()) version=\(VERSION)")
        serverRef.start()
        dispatchMain()
    }
    glog("starting pid=\(getpid()) trusted=\(AXIsProcessTrusted()) version=\(VERSION)")
    serverRef.start()
    startSafetyMonitors()
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.delegate = GhostUI.shared
    app.run()
    exit(0)
}

let cliArgs = CommandLine.arguments
if cliArgs.count > 1 && cliArgs[1] == "ctl-json" {
    runCtl()
}
runDaemon()
