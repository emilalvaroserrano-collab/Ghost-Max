require("./policy.js");
const assert=require("node:assert/strict"),p={allowed:["example.com","login.example.net"],blocked:["private.example.com"]};const P=globalThis.MaxTabPolicy;
assert.deepEqual(P.parse("EXAMPLE.COM\nexample.com,login.example.net"),["example.com","login.example.net"]);
for(const x of ["localhost","127.0.0.1","*.example.com","example.com:443","a..com","-bad.com"])assert.throws(()=>P.domain(x));
for(const x of ["https://example.com","https://foo.example.com/abc","https://example.com:443/"])assert.ok(P.allows(x,p),x);
for(const x of ["https://private.example.com/","https://foo.private.example.com","https://example.com.evil.test","https://example.com@evil.test","https://evil.test@example.com/","https://example.com:444/","http://example.com/","file:///tmp","javascript:alert(1)","https://127.0.0.1/"])assert.ok(!P.allows(x,p),x);
let n=0;const rules=P.ruleSet(p,17,()=>++n);
assert.equal(rules.length,4);assert.deepEqual(rules.map(r=>r.priority),[100,200,200,300]);assert.ok(rules.every(r=>r.condition.tabIds[0]===17));
// Simulate priority resolution for network document redirects, including exact hostname boundaries.
const allowed=(url)=>{const rs=rules.filter(r=>new RegExp(r.condition.regexFilter,"i").test(new URL(url).href)&&r.condition.resourceTypes.includes("main_frame")).sort((a,b)=>b.priority-a.priority);return rs[0]?.action.type==="allow"};
assert.ok(allowed("https://example.com/"));assert.ok(allowed("https://sub.example.com/"));
assert.ok(!allowed("https://private.example.com/redirect"));assert.ok(!allowed("https://evil.test/"));assert.ok(!allowed("https://example.com.evil.test/"));assert.ok(!allowed("http://example.com/"));assert.ok(!allowed("https://example.com:444/"));
console.log("Chrome policy tests passed: hostname validation, deny precedence, per-tab rules, redirect URL boundaries.");

