import AppKit
import SwiftUI

// The original workspace remains alive while its window is minimized.
// The orb restores that exact window, never creates a new chat or voice session.
@MainActor final class MaxOrbController {
    static let shared = MaxOrbController()
    private let windows = NSHashTable<NSWindow>.weakObjects()
    private weak var minimizedWindow: NSWindow?
    private var panel: NSPanel?
    private var observers: [NSObjectProtocol] = []

    private init() {
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName:NSWindow.didMiniaturizeNotification,object:nil,queue:.main) { [weak self] note in
            guard let w=note.object as? NSWindow else {return}
            Task { @MainActor in self?.didMinimize(w) }
        })
        observers.append(center.addObserver(forName:NSWindow.didDeminiaturizeNotification,object:nil,queue:.main) { [weak self] note in
            guard let w=note.object as? NSWindow else {return}
            Task { @MainActor in self?.didRestore(w) }
        })
        observers.append(center.addObserver(forName:NSWindow.willCloseNotification,object:nil,queue:.main) { [weak self] note in
            guard let w=note.object as? NSWindow else {return}
            Task { @MainActor in self?.didRestore(w) }
        })
    }

    func register(_ window: NSWindow) { windows.add(window) }
    func minimize(_ window: NSWindow?) {
        guard let window, windows.contains(window) else {return}
        window.miniaturize(nil)
    }
    func minimizeCurrent() { minimize(NSApp.keyWindow) }

    private func didMinimize(_ window:NSWindow) {
        guard windows.contains(window) else {return}
        minimizedWindow=window
        if panel == nil {
            let p=NSPanel(contentRect:NSRect(x:0,y:0,width:84,height:84),
                          styleMask:[.borderless,.nonactivatingPanel],
                          backing:.buffered,defer:false)
            p.level = .floating
            p.isOpaque=false
            p.backgroundColor = .clear
            p.hasShadow=false
            p.hidesOnDeactivate=false
            p.isReleasedWhenClosed=false
            p.isMovableByWindowBackground=true
            p.collectionBehavior=[.canJoinAllSpaces,.fullScreenAuxiliary,.ignoresCycle]
            p.contentView=NSHostingView(rootView:MaxFloatingOrb { [weak self] in self?.restore() })
            let screen=window.screen ?? NSScreen.main
            if let frame=screen?.visibleFrame {
                p.setFrameOrigin(NSPoint(x:frame.maxX-100,y:frame.minY+24))
            }
            panel=p
        }
        panel?.orderFrontRegardless()
    }
    private func didRestore(_ window:NSWindow) {
        guard minimizedWindow === window else {return}
        minimizedWindow=nil
        panel?.orderOut(nil)
    }
    private func restore() {
        guard let window=minimizedWindow else {panel?.orderOut(nil);return}
        panel?.orderOut(nil)
        minimizedWindow=nil
        NSApp.activate(ignoringOtherApps:true)
        window.deminiaturize(nil)
        window.makeKeyAndOrderFront(nil)
    }
}

private struct MaxFloatingOrb: View {
    let restore: ()->Void
    var body: some View {
        Button(action:restore) {
            ZStack {
                Circle().fill(RadialGradient(colors:[Color(red:1,green:0.8,blue:0.48),Color(red:0.95,green:0.35,blue:0.48),Color(red:0.28,green:0.10,blue:0.17)],center:.topLeading,startRadius:1,endRadius:65))
                Image(nsImage:NSApp.applicationIconImage).resizable().scaledToFill()
                    .frame(width:64,height:64).clipShape(Circle())
                Circle().strokeBorder(.white.opacity(0.17),lineWidth:1)
            }.frame(width:64,height:64)
            .shadow(color:Color(red:1,green:0.4,blue:0.25).opacity(0.35),radius:12,y:3)
        }.buttonStyle(.plain).help("Restore Max workspace").accessibilityLabel("Restore Max workspace")
        .frame(width:84,height:84)
    }
}

struct MaxWindowRegistration: NSViewRepresentable {
    final class Probe: NSView {
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let window { MaxOrbController.shared.register(window) }
        }
    }
    func makeNSView(context:Context)->Probe { Probe(frame:.zero) }
    func updateNSView(_ view:Probe,context:Context) {}
}
