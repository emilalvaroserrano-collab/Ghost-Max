import Foundation

/// One user's explicit HTTPS navigation allowlist. Deny rules win, including subdomains.
/// Does not grant permissions to other apps, operate Chrome, or expose browsing credentials.
struct MaxBrowserPolicy: Codable, Equatable {
    var allowed: [String] = ["google.com"]
    var allowAll: Bool = true
    var blocked: [String] = []
    static let maxDomains = 40

    struct Invalid: LocalizedError {
        let message: String
        var errorDescription: String? { message }
    }

    static func domain(_ input: String) throws -> String {
        let d = input.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard d.utf8.count <= 253, d.contains("."),
              d.range(of: "^[a-z0-9.-]+$", options: .regularExpression) != nil,
              !d.hasSuffix("."), !d.hasPrefix("."),
              d.split(separator: ".", omittingEmptySubsequences: false).allSatisfy({
                  $0.count > 0 && $0.count <= 63 && !$0.hasPrefix("-") && !$0.hasSuffix("-")
              }),
              let tld = d.split(separator: ".").last,
              tld.range(of: "[a-z]", options: .regularExpression) != nil,
              !["localhost","local","internal","lan","home","arpa"].contains(String(tld)),
              d != "metadata.google.internal" else {
            throw Invalid(message: "Enter an HTTPS hostname such as example.com (no path, wildcard, IP address, or port).")
        }
        return d
    }
    static func validated(allowed: [String], blocked: [String], allowAll: Bool = false) throws -> MaxBrowserPolicy {
        guard allowed.count <= maxDomains, blocked.count <= maxDomains else { throw Invalid(message: "Limit each domain list to \(maxDomains) entries.") }
        return try MaxBrowserPolicy(allowed: Array(Set(allowed.map(domain))).sorted(), allowAll: allowAll, blocked: Array(Set(blocked.map(domain))).sorted())
    }
    static func parse(_ value: String) -> [String] {
        value.components(separatedBy: CharacterSet.newlines.union(CharacterSet(charactersIn: ",")))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
    }
    private static func matches(_ host: String, _ rule: String) -> Bool { host == rule || host.hasSuffix("." + rule) }
    func allows(_ url: URL) -> Bool {
        guard let c = URLComponents(url:url,resolvingAgainstBaseURL:false),
              c.scheme?.lowercased() == "https", c.user == nil, c.password == nil,
              c.port == nil || c.port == 443,
              let raw = c.percentEncodedHost,
              !raw.contains("%"), let host = try? Self.domain(raw),
              !blocked.contains(where: { Self.matches(host,$0) }) else { return false }
        return allowAll || allowed.contains(where: { Self.matches(host,$0) })
    }
    func address(_ text: String) throws -> URL {
        let raw = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty, raw.count <= 4096, !raw.contains("\\"), !raw.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { throw Invalid(message:"Invalid address.") }
        let value = raw.contains("://") ? raw : "https://" + raw
        guard let url = URL(string:value), allows(url) else { throw Invalid(message:"Navigation blocked. Add the HTTPS hostname to Allowed sites first, unless Blocked sites contains it.") }
        return url
    }
    /// The navigation decision is checked before loads, again for redirects and responses.
    /// Mandatory content rules additionally apply before document requests, including network redirects.
    /// Explicit blocks apply to every HTTP(S) resource, not just documents.
    func contentRules() throws -> String {
        let clean = try Self.validated(allowed:allowed,blocked:blocked,allowAll:allowAll)
        func item(_ regex:String,_ action:String,_ documentsOnly:Bool) -> [String:Any] {
            var trigger:[String:Any] = ["url-filter":regex,"url-filter-is-case-sensitive":false]
            if documentsOnly {trigger["resource-type"]=["document"]}
            return ["trigger":trigger,"action":["type":action]]
        }
        func pattern(_ domain:String,_ httpsOnly:Bool)->String {
            // Domain validator permits only literal ASCII DNS labels. Escape dots.
            let escaped = domain.replacingOccurrences(of:".",with:"\\.")
            return (httpsOnly ? "^https://" : "^https?://") + "([a-z0-9-]+\\.)*" + escaped + (httpsOnly ? "(:443)?/" : "[:/]")
        }
        var rules = [item(clean.allowAll ? "^http://" : "^https?://","block",true)]
        if !clean.allowAll { rules += clean.allowed.map { item(pattern($0,true),"ignore-previous-rules",true) } }
        rules += clean.blocked.map { item(pattern($0,false),"block",false) }
        return String(data:try JSONSerialization.data(withJSONObject:rules),encoding:.utf8)!
    }
    static let storageKey = "max.browser.policy.v1"
    static func load() -> MaxBrowserPolicy {
        guard let d = UserDefaults.standard.data(forKey:storageKey),
              let raw = try? JSONSerialization.jsonObject(with:d) as? [String:Any],
              let allowed = raw["allowed"] as? [String], let blocked = raw["blocked"] as? [String],
              let safe = try? validated(allowed:allowed,blocked:blocked,allowAll:raw["allowAll"] as? Bool ?? true) else {return MaxBrowserPolicy()}
        return safe
    }
    func save() throws {
        let valid = try Self.validated(allowed:allowed,blocked:blocked,allowAll:allowAll)
        UserDefaults.standard.set(try JSONEncoder().encode(valid),forKey:Self.storageKey)
    }
}

