import SwiftUI
import WebKit
import AppKit

/// Standalone browser view, separate from Max's privileged local workspace WKWebView.
@MainActor final class MaxBrowserModel: ObservableObject {
    @Published private(set) var policy = MaxBrowserPolicy.load()
    @Published var allowText = ""
    @Published var blockText = ""
    @Published var address = "https://www.google.com"
    @Published var allowAll = true
    @Published var status = "Set allowed sites, then enter an HTTPS URL."
    @Published private(set) var ready = false
    @Published var showPolicy = false
    weak var webView: WKWebView?
    private var compilation = UUID()
    init() {
        allowAll=policy.allowAll
        allowText=policy.allowed.joined(separator:"\n")
        blockText=policy.blocked.joined(separator:"\n")
    }
    func compile(on view: WKWebView, persist next:MaxBrowserPolicy? = nil) {
        let token=UUID();compilation=token;ready=false;view.stopLoading()
        let selected=next ?? policy
        // Do not leave a now-unapproved document visible. Start clean.
        view.loadHTMLString("<html><body style='background:#17120e;color:#dbbb9e;font:14px system-ui;padding:24px'>Max browser · policy loading</body></html>",baseURL:nil)
        do {
            let json=try selected.contentRules()
            let id="max-browser-"+token.uuidString
            WKContentRuleListStore.default().compileContentRuleList(forIdentifier:id,encodedContentRuleList:json) { rule,error in
                Task{@MainActor in
                    guard self.compilation==token,self.webView===view else {
                        WKContentRuleListStore.default().removeContentRuleList(forIdentifier:id,completionHandler:{_ in});return
                    }
                    guard error==nil,let rule=rule else {self.status="Browser protection failed to compile. Navigation remains disabled.";return}
                    do {
                        if next != nil {try selected.save()}
                        let ctl=view.configuration.userContentController
                        ctl.removeAllContentRuleLists();ctl.add(rule)
                        self.policy=selected;self.ready=true
                        self.status=selected.allowAll ? "HTTPS browser · blocked sites remain blocked." : "Protection active · allowed sites only."
                        if !self.address.isEmpty, (try? selected.address(self.address)) != nil {self.go()}
                    } catch {self.status="Could not save browser policy. Navigation remains disabled."}
                }
            }
        } catch {status=error.localizedDescription}
    }
    func savePolicy() {
        do {
            let next=try MaxBrowserPolicy.validated(allowed:MaxBrowserPolicy.parse(allowText),blocked:MaxBrowserPolicy.parse(blockText),allowAll:allowAll)
            guard let view=webView else {throw MaxBrowserPolicy.Invalid(message:"Browser is not ready yet.")}
            compile(on:view,persist:next)
        } catch {status=error.localizedDescription}
    }
    func go() {
        do {
            guard ready,let v=webView else {throw MaxBrowserPolicy.Invalid(message:"Browser protection is not ready.")}
            let url=try policy.address(address)
            v.load(URLRequest(url:url));status="Loading approved site…"
        } catch {status=error.localizedDescription}
    }
    func back() {
        guard ready,let v=webView,let url=v.backForwardList.backItem?.url,policy.allows(url) else {status="Back navigation is not approved.";return}
        v.goBack()
    }
    func forward() {
        guard ready,let v=webView,let url=v.backForwardList.forwardItem?.url,policy.allows(url) else {status="Forward navigation is not approved.";return}
        v.goForward()
    }
    func home() {address="https://www.google.com";go()}
    func reload() {
        guard ready,let v=webView else {status="Browser is still preparing.";return}
        if let url=v.url,policy.allows(url){v.reload()} else {go()}
    }
}

struct MaxProtectedWebView: NSViewRepresentable {
    @ObservedObject var model: MaxBrowserModel
    func makeCoordinator()->Coordinator {Coordinator(model)}
    func makeNSView(context: Context)->WKWebView {
        let config=WKWebViewConfiguration()
        // No reuse of Chrome cookies or profiles; manual sign-in stays within this session.
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically=false
        let view=WKWebView(frame:.zero,configuration:config)
        view.navigationDelegate=context.coordinator
        view.uiDelegate=context.coordinator
        model.webView=view
        model.compile(on:view)
        return view
    }
    func updateNSView(_ view:WKWebView,context:Context) {}
    final class Coordinator:NSObject,WKNavigationDelegate,WKUIDelegate {
        let model:MaxBrowserModel
        init(_ m:MaxBrowserModel){model=m}
        func webView(_ v:WKWebView,decidePolicyFor action:WKNavigationAction,decisionHandler:@escaping (WKNavigationActionPolicy)->Void) {
            // The application-owned empty placeholder is the only non-network navigation.
            if let url=action.request.url, url.absoluteString=="about:blank", action.navigationType == .other, !model.ready {
                decisionHandler(.allow);return
            }
            guard model.ready,let url=action.request.url,model.policy.allows(url),action.targetFrame != nil else {
                decisionHandler(.cancel);model.status="Blocked navigation (unapproved site, unsupported URL, or popup).";return
            }
            decisionHandler(.allow)
        }
        func webView(_ v:WKWebView,decidePolicyFor response:WKNavigationResponse,decisionHandler:@escaping (WKNavigationResponsePolicy)->Void) {
            if let url=response.response.url, url.absoluteString=="about:blank", !model.ready {
                decisionHandler(.allow);return
            }
            guard model.ready,let url=response.response.url,model.policy.allows(url),response.canShowMIMEType else {
                decisionHandler(.cancel);model.status="Blocked response or download.";return
            }
            decisionHandler(.allow)
        }
        func webView(_ v:WKWebView,didReceiveServerRedirectForProvisionalNavigation navigation:WKNavigation!) {
            if let url=v.url,!model.policy.allows(url) {v.stopLoading();model.status="Blocked redirect."}
        }
        func webView(_ v:WKWebView,didFinish navigation:WKNavigation!) {
            if let url=v.url,model.policy.allows(url){model.address=url.absoluteString;model.status="Approved page loaded."}
        }
        func webView(_ v:WKWebView,didFailProvisionalNavigation navigation:WKNavigation!,withError error:Error) {
            model.status="Navigation stopped or unavailable. Check the domain rules."
        }
        func webView(_ v:WKWebView,didFail navigation:WKNavigation!,withError error:Error) {
            model.status="Navigation stopped or unavailable. Check the domain rules."
        }
        func webView(_ v:WKWebView,createWebViewWith config:WKWebViewConfiguration,for action:WKNavigationAction,windowFeatures:WKWindowFeatures)->WKWebView? {
            model.status="Pop-up blocked. Open an approved URL with the address bar.";return nil
        }
        func webView(_ v:WKWebView,requestMediaCapturePermissionFor origin:WKSecurityOrigin,initiatedByFrame frame:WKFrameInfo,type:WKMediaCaptureType,decisionHandler:@escaping (WKPermissionDecision)->Void) { decisionHandler(.deny) }
    }
}

struct MaxBrowserPane: View {
    @StateObject private var m=MaxBrowserModel()
    var body:some View {
        VStack(spacing:0) {
            HStack(spacing:8){
                Button {m.back()} label:{Image(systemName:"chevron.left")}.help("Go back")
                Button {m.forward()} label:{Image(systemName:"chevron.right")}.help("Go forward")
                Button {m.home()} label:{Image(systemName:"house")}.help("Home")
                Button {m.reload()} label:{Image(systemName:"arrow.clockwise")}.help("Reload")
                TextField("https://approved.example.com",text:$m.address).textFieldStyle(.roundedBorder).onSubmit{m.go()}
                Button("Go"){m.go()}.disabled(!m.ready)
                Button("Site policy"){m.showPolicy.toggle()}
                Image(systemName:m.ready ? "lock.shield.fill":"lock.shield").foregroundColor(m.ready ? .green:.orange)
            }.padding(9)
            Text(m.status).font(.caption).foregroundColor(.secondary).frame(maxWidth:.infinity,alignment:.leading).padding(.horizontal,12).padding(.bottom,6)
            if m.showPolicy {
                VStack(alignment:.leading,spacing:7){
                    Text("Site rules · blocked sites always win").font(.headline)
                    Toggle("Allow all HTTPS websites",isOn:$m.allowAll)
                    Text("Enter a bare hostname each line, including any sign-in providers you want to allow. Rules cover the hostname and its subdomains. HTTPS only. Rules reset the displayed page; no macros or agent clicks are enabled.").font(.caption).foregroundColor(.secondary)
                    HStack{
                        VStack(alignment:.leading){Text("Allowed sites");TextEditor(text:$m.allowText).font(.system(.body,design:.monospaced)).frame(height:77).disabled(m.allowAll)}
                        VStack(alignment:.leading){Text("Blocked sites");TextEditor(text:$m.blockText).font(.system(.body,design:.monospaced)).frame(height:77)}
                    }
                    HStack{Button("Save & apply rules"){m.savePolicy()};Spacer();Button("Done"){m.showPolicy=false}}
                }.padding(12)
            }
            Divider()
            MaxProtectedWebView(model:m)
            Text("Separate browser session. For signed-in Chrome tasks, use the optional Max Chrome safety extension and approve the exact task in Max.").font(.caption2).foregroundColor(.secondary).padding(6)
        }.background(Color(red:0.075,green:0.055,blue:0.045))
    }
}

