import AppKit
import SwiftUI
import WebKit

// The original workspace remains alive while its window is minimized.
// The orb restores that exact window, never creates a new chat or voice session.
@MainActor final class MaxOrbController {
    static let shared = MaxOrbController()
    private let windows = NSHashTable<NSWindow>.weakObjects()
    private weak var minimizedWindow: NSWindow?
    private var panel: NSPanel?
    private let controls=MaxFloatingControls()
    private var timer: Timer?
    private var reading=false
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
            let p=NSPanel(contentRect:NSRect(x:0,y:0,width:248,height:102),
                          styleMask:[.borderless,.nonactivatingPanel],
                          backing:.buffered,defer:false)
            p.level = .floating
            p.isOpaque=false
            p.backgroundColor = .clear
            p.hasShadow=true
            p.hidesOnDeactivate=false
            p.isReleasedWhenClosed=false
            p.isMovableByWindowBackground=true
            p.collectionBehavior=[.canJoinAllSpaces,.fullScreenAuxiliary,.ignoresCycle]
            p.contentView=NSHostingView(rootView:MaxFloatingOrb(controls:controls, action:{ [weak self] action in self?.control(action) }, restore:{ [weak self] in self?.restore() }))
            let screen=window.screen ?? NSScreen.main
            if let frame=screen?.visibleFrame {
                p.setFrameOrigin(NSPoint(x:frame.midX-p.frame.width/2,y:frame.maxY-p.frame.height-12))
            }
            panel=p
        }
        controls.reset()
        panel?.orderFrontRegardless()
        refresh()
        timer?.invalidate()
        timer=Timer.scheduledTimer(withTimeInterval:0.6,repeats:true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }
    private func didRestore(_ window:NSWindow) {
        guard minimizedWindow === window else {return}
        minimizedWindow=nil
        timer?.invalidate(); timer=nil
        panel?.orderOut(nil)
    }
    private func restore() {
        guard let window=minimizedWindow else {panel?.orderOut(nil);return}
        panel?.orderOut(nil)
        timer?.invalidate(); timer=nil
        minimizedWindow=nil
        NSApp.activate(ignoringOtherApps:true)
        window.deminiaturize(nil)
        window.makeKeyAndOrderFront(nil)
    }
    private func findWebView(_ view:NSView?) -> WKWebView? {
        guard let view else{return nil}
        if let web=view as? WKWebView{return web}
        for child in view.subviews {if let web=findWebView(child){return web}}
        return nil
    }
    private var trustedWebView: WKWebView? {
        guard let web=findWebView(minimizedWindow?.contentView),let url=web.url,
              url.host=="127.0.0.1",url.port==8765 else{return nil}
        return web
    }
    private func control(_ action:String) {
        let ids=["mic":"stripMic","speaker":"speaker","captions":"stripCaptions"]
        guard let id=ids[action],let web=trustedWebView else{return}
        web.evaluateJavaScript("(() => { const b=document.getElementById('"+id+"'); if(b&&!b.disabled)b.click(); })()"){[weak self] _,_ in
            Task { @MainActor in self?.refresh() }
        }
    }
    private func refresh() {
        guard !reading,let web=trustedWebView else{return}
        reading=true
        web.evaluateJavaScript("""
        (() => {
          const s=window.MaxLiveState||{}, a=window.MaxApp, captions=document.querySelector('#stripCaptions')?.getAttribute('aria-pressed')==='true';
          const cards=Array.from(document.querySelectorAll('.max-task-card'));
          const task=cards.filter(x=>['running','waiting','queued','failed','disconnected'].includes(x.dataset.state)).at(-1);
          const state=task?.dataset.state||'';
          const text=task?.querySelector('.max-task-title')?.textContent||'';
          return {active:!!(s.active||a?.active?.()),mic:!!(s.micOn||document.querySelector('#micButton')?.classList.contains('recording')),speaker:document.querySelector('#speaker')?.getAttribute('aria-pressed')==='true',captions,caption:captions&&!document.querySelector('#captionLayer')?.classList.contains('hidden')?document.querySelector('#captionText')?.textContent||'':'',status:text,state};
        })()
        """) { [weak self] value,_ in
            Task { @MainActor in
                guard let self else{return};self.reading=false
                guard self.minimizedWindow != nil,let state=value as? [String:Any] else{return}
                self.controls.update(state)
                self.resizePanel()
            }
        }
    }
    private func resizePanel(){
        guard let panel else{return}
        let height:CGFloat=controls.caption.isEmpty ? (controls.status.isEmpty ? 66 : 88) : 126
        let prior=panel.frame
        if abs(prior.height-height)>1{
            panel.setFrame(NSRect(x:prior.minX,y:prior.maxY-height,width:prior.width,height:height),display:true)
        }
    }

}

@MainActor private final class MaxFloatingControls: ObservableObject {
    @Published var active=false
    @Published var mic=false
    @Published var speaker=false
    @Published var captions=false
    @Published var status=""
    @Published var state=""
    @Published var caption=""
    func reset(){active=false;mic=false;speaker=false;captions=false;status="";state="";caption=""}
    func update(_ value:[String:Any]){
        active=value["active"] as? Bool ?? false
        mic=value["mic"] as? Bool ?? false
        speaker=value["speaker"] as? Bool ?? false
        captions=value["captions"] as? Bool ?? false
        status=String((value["status"] as? String ?? "").prefix(90))
        state=value["state"] as? String ?? ""
        caption=String((value["caption"] as? String ?? "").suffix(180))
    }
}

private struct MaxOrbDragGrip:NSViewRepresentable {
    final class DragView:NSView{
        override func mouseDown(with event:NSEvent){window?.performDrag(with:event)}
    }
    func makeNSView(context:Context)->DragView{DragView()}
    func updateNSView(_ nsView:DragView,context:Context){}
}

private struct MaxFloatingOrb: View {
    @ObservedObject var controls:MaxFloatingControls
    let action:(String)->Void
    let restore:()->Void
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var breathe=false
    private let accent=Color(red:1,green:0.60,blue:0.28)
    var body: some View {
        VStack(spacing:5) {
            ZStack {
                HStack(spacing:3){ForEach(0..<3){_ in Circle().fill(.white.opacity(0.24)).frame(width:3,height:3)}}
                MaxOrbDragGrip()
            }.frame(height:9).help("Drag Max")
            HStack(spacing:10) {
                circle(controls.mic ? "mic.fill":"mic.slash.fill", name:controls.mic ? "Mute microphone":"Unmute microphone", on:controls.mic, enabled:controls.active, control:"mic")
                circle(controls.speaker ? "speaker.wave.2.fill":"speaker.slash.fill",name:controls.speaker ? "Mute Max":"Unmute Max",on:controls.speaker,enabled:true,control:"speaker")
                circle("captions.bubble",name:controls.captions ? "Hide captions":"Show captions",on:controls.captions,enabled:true,control:"captions")
                Button(action:restore){
                    Image(nsImage:NSApp.applicationIconImage).resizable().scaledToFill().frame(width:34,height:34).clipShape(Circle())
                        .overlay(Circle().strokeBorder(accent.opacity(0.45),lineWidth:1))
                        .scaleEffect(breathe && !reduceMotion ? 1.07:0.97)
                        .shadow(color:accent.opacity(0.35),radius:5)
                }.buttonStyle(.plain).frame(width:38,height:38).help("Restore Max workspace").accessibilityLabel("Restore Max workspace")
            }
            if !controls.status.isEmpty {
                HStack(spacing:5){
                    Circle().fill(controls.state=="failed" ? Color.red:accent).frame(width:5,height:5)
                    Text(controls.status).font(.system(size:11,weight:.medium)).foregroundStyle(.white.opacity(0.78)).lineLimit(1)
                }
            }
            if controls.captions && !controls.caption.isEmpty{
                Text(controls.caption).font(.system(size:12)).lineLimit(2).foregroundStyle(.white.opacity(0.92)).multilineTextAlignment(.center)
            }
        }.padding(.horizontal,12).padding(.vertical,7)
        .frame(maxWidth:.infinity,maxHeight:.infinity)
        .background(RoundedRectangle(cornerRadius:17).fill(Color(red:0.09,green:0.07,blue:0.065)))
        .overlay(RoundedRectangle(cornerRadius:17).strokeBorder(.white.opacity(0.16),lineWidth:1))
        .onAppear{if !reduceMotion{withAnimation(.easeInOut(duration:2).repeatForever(autoreverses:true)){breathe=true}}}
    }
    private func circle(_ icon:String,name:String,on:Bool,enabled:Bool,control:String)->some View {
        Button {action(control)} label:{
            Image(systemName:icon).font(.system(size:16,weight:.medium))
                .foregroundStyle(on ? accent:Color.white.opacity(0.65))
                .frame(width:36,height:36)
                .background(Circle().fill(on ? accent.opacity(0.13):Color.white.opacity(0.06)))
        }.buttonStyle(.plain).disabled(!enabled).opacity(enabled ? 1:0.4).help(name).accessibilityLabel(name)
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
