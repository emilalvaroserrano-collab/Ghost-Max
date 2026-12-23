import SwiftUI
import AppKit
import WebKit
import ApplicationServices
import CoreGraphics
import AVFoundation
import Carbon

private let maxURL = URL(string:"http://127.0.0.1:8765/operator.html")!
private let apiBase = URL(string:"http://127.0.0.1:8765")!
private let peekabooPath = "/opt/homebrew/bin/peekaboo"

struct MaxWebView: NSViewRepresentable {
    func makeCoordinator() -> Coordinator { Coordinator() }
    func makeNSView(context: Context) -> WKWebView {
        let configuration=WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let view=WKWebView(frame:.zero,configuration:configuration)
        view.navigationDelegate=context.coordinator
        view.uiDelegate=context.coordinator
        view.allowsBackForwardNavigationGestures=true
        view.load(URLRequest(url:maxURL))
        return view
    }
    func updateNSView(_ view:WKWebView,context:Context) {}
    final class Coordinator:NSObject, WKNavigationDelegate, WKUIDelegate {
        func webView(_ webView:WKWebView,decidePolicyFor navigationAction:WKNavigationAction,decisionHandler:@escaping (WKNavigationActionPolicy)->Void){
            guard let u=navigationAction.request.url else {decisionHandler(.cancel);return}
            if u.host == "127.0.0.1" && u.port == 8765 {decisionHandler(.allow)}
            else {if navigationAction.navigationType == .linkActivated && ["http","https"].contains(u.scheme ?? "") {NSWorkspace.shared.open(u)};decisionHandler(.cancel)}
        }
        func webView(_ webView:WKWebView, requestMediaCapturePermissionFor origin:WKSecurityOrigin, initiatedByFrame frame:WKFrameInfo, type:WKMediaCaptureType, decisionHandler:@escaping (WKPermissionDecision)->Void){
            guard origin.host=="127.0.0.1", origin.port==8765, frame.isMainFrame, type == .microphone else {decisionHandler(.deny);return}
            if AVCaptureDevice.authorizationStatus(for:.audio) == .authorized && UserDefaults.standard.bool(forKey:"max.autoMic") {decisionHandler(.grant)}
            else {decisionHandler(.prompt)}
        }
    }
}

struct PermissionRow:Identifiable {
    let id:String
    let title:String
    let detail:String
    let granted:Bool
    let action:()->Void
}

@MainActor final class MaxSettings:ObservableObject {
    @Published var accessibility=false
    @Published var screen=false
    @Published var events=false
    @Published var microphone=false
    @Published var automation=false
    @Published var peekStatus:[String:Bool]=[:]
    @Published var serverOnline=false
    @Published var mode="unknown"
    @Published var message=""
    @Published var loading=false
    @Published var confirmFull=false
    @AppStorage("max.autoMic") var autoMic=false

    func refresh() {
        accessibility=AXIsProcessTrusted()
        screen=CGPreflightScreenCaptureAccess()
        events=CGPreflightPostEventAccess()
        microphone=AVCaptureDevice.authorizationStatus(for:.audio) == .authorized
        automation=chromePermission(ask:false)==noErr
        Task { await refreshBackend(); await refreshPeekaboo() }
    }
    func chromePermission(ask:Bool)->OSStatus {
        var target=AEDesc()
        let bytes=Array("com.google.Chrome".utf8)
        let status=bytes.withUnsafeBytes { AECreateDesc(DescType(typeApplicationBundleID),$0.baseAddress,bytes.count,&target) }
        guard status==noErr else{return OSStatus(status)}
        defer{AEDisposeDesc(&target)}
        return AEDeterminePermissionToAutomateTarget(&target,AEEventClass(typeWildCard),AEEventID(typeWildCard),ask)
    }
    func request(_ id:String) {
        message=""
        switch id {
        case "accessibility":
            let options=[kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String:true] as CFDictionary
            _=AXIsProcessTrustedWithOptions(options); openPrivacy("Privacy_Accessibility")
        case "screen":
            _=CGRequestScreenCaptureAccess();openPrivacy("Privacy_ScreenCapture")
        case "events":
            _=CGRequestPostEventAccess();openPrivacy("Privacy_Accessibility")
        case "mic":
            AVCaptureDevice.requestAccess(for:.audio){_ in Task{@MainActor in self.refresh()}}
        case "chrome":
            let status=chromePermission(ask:true)
            if status != noErr {message="Chrome Automation permission is not granted. Enable Max in System Settings → Automation.";openPrivacy("Privacy_Automation")}
        case "peek":
            openPrivacy("Privacy_Accessibility")
        default: break
        }
        refresh()
    }
    func openPrivacy(_ pane:String) {
        if let u=URL(string:"x-apple.systempreferences:com.apple.preference.security?"+pane){NSWorkspace.shared.open(u)}
    }
    func refreshBackend() async {
        do {
            var req=URLRequest(url:apiBase.appendingPathComponent("api/actions/pending"));req.timeoutInterval=3
            let (data,response)=try await URLSession.shared.data(for:req)
            let actual=(try JSONSerialization.jsonObject(with:data)) as? [String:Any]
            serverOnline=(response as? HTTPURLResponse)?.statusCode==200
            mode=actual?["mode"] as? String ?? "unknown"
        } catch {serverOnline=false;mode="unknown"}
    }
    func setMode(_ value:String) {
        Task{
            do{
                var req=URLRequest(url:apiBase.appendingPathComponent("api/actions/mode")); req.httpMethod="POST"
                req.setValue("application/json",forHTTPHeaderField:"Content-Type"); req.httpBody=try JSONSerialization.data(withJSONObject:["mode":value])
                let(d,r)=try await URLSession.shared.data(for:req);let x=(try JSONSerialization.jsonObject(with:d)) as? [String:Any]
                guard (r as? HTTPURLResponse)?.statusCode==200,x?["ok"] as? Bool==true else {throw NSError(domain:"Max",code:1)}
                await refreshBackend();message="Saved successfully. Emergency Stop remains enabled."
            }catch{message="Could not save settings. Check the Max backend."}
        }
    }
    func refreshPeekaboo() async {
        guard FileManager.default.isExecutableFile(atPath:peekabooPath) else{peekStatus=[:];return}
        let output=await Task.detached(priority:.utility){()->Data? in
            PeekabooNativeBridge.runCLI(["permissions","--json"],timeout:6)
        }.value
        if let d=output,let x=(try? JSONSerialization.jsonObject(with:d)) as? [String:Any],let data=x["data"] as? [String:Any],let ps=data["permissions"] as? [[String:Any]] {
            peekStatus=Dictionary(uniqueKeysWithValues:ps.compactMap{ r in guard let n=r["name"] as? String,let v=r["isGranted"] as? Bool else{return nil};return(n,v) })
        } else {peekStatus=[:]}
    }
}

struct PermissionPane:View {
    @ObservedObject var m:MaxSettings
    let amber=Color(red:1,green:0.60,blue:0.28)
    let rose=Color(red:0.97,green:0.51,blue:0.66)
    var rows:[PermissionRow] {[
        .init(id:"accessibility",title:"Accessibility",detail:"Read controls and operate Mac apps",granted:m.accessibility,action:{m.request("accessibility")}),
        .init(id:"screen",title:"Screen Recording",detail:"See your screen and verify results",granted:m.screen,action:{m.request("screen")}),
        .init(id:"events",title:"Event Synthesizing",detail:"Mouse, keyboard and pointer input",granted:m.events,action:{m.request("events")}),
        .init(id:"mic",title:"Microphone",detail:"Live two-way conversation",granted:m.microphone,action:{m.request("mic")}),
        .init(id:"chrome",title:"Chrome Automation",detail:"Find tabs and target browser actions",granted:m.automation,action:{m.request("chrome")})]}
    var body:some View {
        ScrollView {
            VStack(alignment:.leading,spacing:14) {
                HStack{Image(nsImage:NSApp.applicationIconImage).resizable().scaledToFit().frame(width:43,height:43)
                    VStack(alignment:.leading){Text("Max permissions").font(.system(size:25,weight:.semibold));Text("One place for your computer-use controls").foregroundStyle(.secondary)}
                    Spacer();Button("Refresh status"){m.refresh()}}
                Text("macOS requires your approval for protected permissions. Max never silently changes system privacy settings.").font(.callout).foregroundStyle(.secondary)
                ForEach(rows){r in
                    HStack(spacing:16){Image(systemName:r.granted ? "checkmark.circle.fill":"circle.dotted").foregroundStyle(r.granted ? Color.green:amber).font(.title2)
                        VStack(alignment:.leading,spacing:3){Text(r.title).font(.headline);Text(r.detail).font(.caption).foregroundStyle(.secondary)}
                        Spacer();Text(r.granted ? "Granted":"Not granted").font(.caption).foregroundStyle(r.granted ? .green:.secondary)
                        Button(r.granted ? "Settings":"Allow"){r.action()}}
                    .padding(13).background(Color.white.opacity(0.045),in:RoundedRectangle(cornerRadius:12))
                }
                Divider()
                HStack{VStack(alignment:.leading){Text("Peekaboo computer-use plugin").font(.headline);Text("OpenCode worker · Gemini Live voice orchestrator").font(.caption).foregroundStyle(.secondary)
                    Text(FileManager.default.fileExists(atPath:PeekabooNativeBridge.shared.socketPath) ? "Local plugin bridge connected" : "Local plugin bridge starting").font(.caption2).foregroundStyle(.secondary)};Spacer();Text(m.peekStatus.isEmpty ? "Needs native grants":"Detected").foregroundStyle(m.peekStatus.isEmpty ? Color.secondary:Color.green)}
                ForEach(m.peekStatus.keys.sorted(),id:\.self){k in HStack{Text(k).font(.callout);Spacer();Text(m.peekStatus[k]==true ? "Granted":"Needs approval").foregroundStyle(m.peekStatus[k]==true ? .green:.orange)}}
                Divider()
                Toggle("Automatically allow Max microphone after the macOS grant",isOn:$m.autoMic)
                HStack{VStack(alignment:.leading){Text("App action approvals").font(.headline);Text("Your Mac's Stop button always overrides this setting.").foregroundStyle(.secondary).font(.caption)};Spacer();Text(m.mode=="off" ? "Full Access" : m.mode.capitalized).foregroundStyle(amber)}
                HStack{Button("Ask for risky"){m.setMode("risky")};Button("Ask every time"){m.setMode("all")};Button("Pause actions"){m.setMode("paused")};Spacer();Button("Full Access / Auto Allow"){m.confirmFull=true}.buttonStyle(.borderedProminent).tint(amber)}
                if !m.message.isEmpty{Text(m.message).font(.callout).foregroundStyle(amber)}
                HStack{Circle().fill(m.serverOnline ? .green : .orange).frame(width:9,height:9);Text(m.serverOnline ? "Max backend online":"Max backend unavailable").foregroundStyle(.secondary)}
            }.padding(24)
        }.background(Color(red:0.075,green:0.055,blue:0.045))
        .alert("Enable Full Access?",isPresented:$m.confirmFull){
            Button("Cancel",role:.cancel){}
            Button("Enable Auto Allow",role:.destructive){m.setMode("off")}
        }message:{Text("Max will not ask before routine app-level actions. Operating-system permissions and the emergency stop remain in effect. You can turn approvals back on at any time.")}
        .onAppear{m.refresh()}
    }
}

struct ContentView:View {
    @StateObject private var m=MaxSettings()
    @State private var permissions=false
    var body:some View {
        VStack(spacing:0){
            HStack(spacing:12){
                Text("MAX").font(.system(size:13,weight:.bold,design:.rounded)).foregroundStyle(Color(red:1,green:0.62,blue:0.35))
                Spacer();Button("Workspace"){permissions=false}.buttonStyle(.bordered)
                Button("Permissions"){permissions=true;m.refresh()}.buttonStyle(.borderedProminent).tint(Color(red:0.70,green:0.38,blue:0.25))
            }.padding(10).background(Color(red:0.10,green:0.07,blue:0.06))
            ZStack { MaxWebView().opacity(permissions ? 0:1).allowsHitTesting(!permissions);if permissions{PermissionPane(m:m)} }
        }.frame(minWidth:710,minHeight:560).preferredColorScheme(.dark)
         .onAppear{m.refresh();if !UserDefaults.standard.bool(forKey:"max.onboarded"){permissions=true;UserDefaults.standard.set(true,forKey:"max.onboarded")}}
         .onReceive(NotificationCenter.default.publisher(for:NSApplication.didBecomeActiveNotification)){_ in if permissions{m.refresh()}}
    }
}

@main struct MaxNativeApp:App {
    @NSApplicationDelegateAdaptor(MaxAppDelegate.self) var appDelegate
    var body:some Scene { WindowGroup("Max OS"){ContentView()}.defaultSize(width:1150,height:820) }
}
