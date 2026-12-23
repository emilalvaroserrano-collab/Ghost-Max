import Foundation
import AppKit
import Darwin

/// A local, per-user, narrow Peekaboo connector. This is not an arbitrary shell API.
/// UI permissions are granted through macOS for the app/Peekaboo, not changed by this socket.
final class PeekabooNativeBridge {
    static let shared = PeekabooNativeBridge()
    let socketPath = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".ghostpointer/max-native/peekaboo.sock").path
    private let queue=DispatchQueue(label:"com.maxos.peekaboo-bridge",qos:.userInitiated)
    private let commands=DispatchQueue(label:"com.maxos.peekaboo-control",qos:.userInitiated)
    private var descriptor:Int32 = -1
    private var consumedAuthorizations=Set<String>()

    private func address(_ path:String)->sockaddr_un? {
        let bytes=Array(path.utf8CString), n=MemoryLayout.size(ofValue:sockaddr_un().sun_path)
        guard bytes.count<=n else{return nil}
        var a=sockaddr_un();a.sun_family=sa_family_t(AF_UNIX);a.sun_len=UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of:&a.sun_path){ b in for i in 0..<bytes.count{b[i]=UInt8(bitPattern:bytes[i])} }
        return a
    }
    func start() {
        queue.async { self.listen() }
    }
    func stop() {
        if descriptor>=0{Darwin.close(descriptor);descriptor = -1;unlink(socketPath)}
    }
    private func listen() {
        let dir=URL(fileURLWithPath:socketPath).deletingLastPathComponent()
        do{
            try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            try FileManager.default.setAttributes([.posixPermissions:0o700],ofItemAtPath:dir.path)
        }catch{return}
        guard var a=address(socketPath) else{return}
        var info=stat()
        if lstat(socketPath,&info)==0 {
            guard (info.st_mode & S_IFMT) == S_IFSOCK,info.st_uid==getuid() else{return}
            let probe=socket(AF_UNIX,SOCK_STREAM,0)
            let connected=withUnsafePointer(to:&a){$0.withMemoryRebound(to:sockaddr.self,capacity:1){Darwin.connect(probe,$0,socklen_t(MemoryLayout<sockaddr_un>.size))}}
            Darwin.close(probe)
            if connected==0{return}
            unlink(socketPath)
        }
        let fd=socket(AF_UNIX,SOCK_STREAM,0)
        guard fd>=0 else{return}
        let bound=withUnsafePointer(to:&a){$0.withMemoryRebound(to:sockaddr.self,capacity:1){Darwin.bind(fd,$0,socklen_t(MemoryLayout<sockaddr_un>.size))}}
        guard bound==0 else{Darwin.close(fd);return}
        chmod(socketPath,0o600)
        guard Darwin.listen(fd,8)==0 else{Darwin.close(fd);unlink(socketPath);return}
        descriptor=fd
        while descriptor==fd {
            let c=Darwin.accept(fd,nil,nil)
            if c<0 {break}
            var uid:uid_t=0,gid:gid_t=0
            guard getpeereid(c,&uid,&gid)==0,uid==getuid() else {Darwin.close(c);continue}
            var one:Int32=1;setsockopt(c,SOL_SOCKET,SO_NOSIGPIPE,&one,socklen_t(MemoryLayout<Int32>.size))
            var tv=timeval(tv_sec:5,tv_usec:0);setsockopt(c,SOL_SOCKET,SO_RCVTIMEO,&tv,socklen_t(MemoryLayout<timeval>.size))
            commands.async { self.handle(c) }
        }
    }
    private func error(_ message:String)->Data {
        (try? JSONSerialization.data(withJSONObject:["success":false,"error":message])) ?? Data()
    }
    private func handle(_ fd:Int32) {
        defer{Darwin.close(fd)}
        var data=Data(),buffer=[UInt8](repeating:0,count:4096)
        while data.count<16384 {
            let n=buffer.withUnsafeMutableBytes{Darwin.read(fd,$0.baseAddress,$0.count)}
            if n<=0 {break}
            data.append(contentsOf:buffer.prefix(n))
            if data.contains(10){break}
        }
        let line=Data(data.prefix(while:{$0 != 10}))
        let output:Data
        if data.count>=16384{output=error("Request too large.") }
        else if let req=(try? JSONSerialization.jsonObject(with:line)) as? [String:Any]{output=execute(req)}
        else {output=error("Invalid request.")}
        var bytes=output;bytes.append(10)
        bytes.withUnsafeBytes { b in
            guard let base=b.baseAddress else{return}
            var offset=0
            while offset<b.count {
                let n=Darwin.write(fd,base.advanced(by:offset),b.count-offset)
                if n<=0{break};offset+=n
            }
        }
    }
    private func safeApp(_ value:Any?)->String? {
        let s=value as? String ?? "Google Chrome"
        guard s.count<=120,s.range(of:"^[A-Za-z0-9][A-Za-z0-9 ._\\-]*$",options:.regularExpression) != nil else{return nil}
        return s
    }
    private func number(_ v:Any?)->String? {
        let s=(v as? String) ?? (v as? NSNumber)?.stringValue ?? ""
        guard s.range(of:"^[0-9]{1,12}$",options:.regularExpression) != nil else{return nil};return s
    }
    private func safeStatus()->Bool {
        let url=URL(string:"http://127.0.0.1:8765/api/safety")!
        let sem=DispatchSemaphore(value:0)
        var allowed=false
        var r=URLRequest(url:url);r.timeoutInterval=3
        URLSession.shared.dataTask(with:r){data,response,_ in
            if (response as? HTTPURLResponse)?.statusCode==200,let data=data,let x=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any],x["stopped"] as? Bool == false {allowed=true}
            sem.signal()
        }.resume()
        if sem.wait(timeout:.now()+4) != .success{return false}
        return allowed
    }
    static func runCLI(_ args:[String], timeout:Double)->Data? {
        let dir=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".ghostpointer/max-native")
        try? FileManager.default.createDirectory(at:dir,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        let output=dir.appendingPathComponent("peekaboo-output-"+UUID().uuidString+".json")
        guard FileManager.default.createFile(atPath:output.path,contents:nil,attributes:[.posixPermissions:0o600]),let file=try? FileHandle(forWritingTo:output) else{return nil}
        defer{try? file.close();try? FileManager.default.removeItem(at:output)}
        let p=Process();p.executableURL=URL(fileURLWithPath:"/opt/homebrew/bin/peekaboo");p.arguments=args;p.standardOutput=file;p.standardError=FileHandle.nullDevice
        let sem=DispatchSemaphore(value:0);p.terminationHandler={_ in sem.signal()}
        do{try p.run()}catch{return nil}
        if sem.wait(timeout:.now()+timeout) != .success {
            if p.isRunning{p.terminate()}
            if sem.wait(timeout:.now()+1) != .success && p.isRunning{Darwin.kill(p.processIdentifier,SIGKILL)}
            return nil
        }
        try? file.synchronize()
        guard let d=try? Data(contentsOf:output),d.count<=4_194_304 else{return nil}
        return d
    }
    private func validLease(_ job:String,_ request:[String:Any])->Bool {
        guard job.range(of:"^[a-f0-9]{32}$",options:.regularExpression) != nil else{return false}
        let path=URL(fileURLWithPath:socketPath).deletingLastPathComponent().appendingPathComponent("leases").appendingPathComponent(job+".json").path
        var st=stat()
        guard lstat(path,&st)==0,(st.st_mode & S_IFMT)==S_IFREG,st.st_uid==getuid(),(st.st_mode & 0o777)==0o600,st.st_size<=131072 else{return false}
        guard let data=FileManager.default.contents(atPath:path),let v=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any],v["job"] as? String==job,let expires=(v["expires_at"] as? NSNumber)?.doubleValue,expires>Date().timeIntervalSince1970 else{return false}
        guard let a=v["click_authorization"] as? [String:Any],
              let expiration=(a["expires_at"] as? NSNumber)?.doubleValue,
              expiration>Date().timeIntervalSince1970,
              a["window_id"] as? String == number(request["window_id"]),
              a["snapshot_id"] as? String == request["snapshot_id"] as? String,
              a["element_id"] as? String == request["element_id"] as? String else{return false}
        let key=job+"|"+(a["snapshot_id"] as? String ?? "")+"|"+(a["element_id"] as? String ?? "")
        return !consumedAuthorizations.contains(key)
    }
    private func execute(_ r:[String:Any])->Data {
        guard let op=r["op"] as? String else{return error("Missing operation")}
        let exe="/opt/homebrew/bin/peekaboo"
        guard FileManager.default.isExecutableFile(atPath:exe) else{return error("Peekaboo plugin not installed")}
        var args:[String]=[]
        switch op {
        case "permissions": args=["permissions","--json"]
        case "windows":
            guard let app=safeApp(r["app"]) else{return error("Invalid application")}
            args=["window","list","--app",app,"--json"]
        case "see":
            args=["see","--fresh","--tree","--depth","12","--max-elements","1000","--timeout","7000","--json"]
            if let w=number(r["window_id"]){args += ["--window-id",w]}
            else if let app=safeApp(r["app"]){args += ["--app",app]}
            else{return error("Specify a browser window")}
            if r["capture"] as? Bool == true {
                let path=URL(fileURLWithPath:socketPath).deletingLastPathComponent().appendingPathComponent("capture-"+UUID().uuidString+".jpg").path
                args += ["--format","jpg","--path",path]
            } else{args += ["--no-screenshot"]}
        case "click":
            guard let job=r["job"] as? String,validLease(job,r) else{return error("Operator task lease expired or cancelled. No click performed.")}
            guard safeStatus() else{return error("Max is stopped or safety status is unavailable")}
            guard let w=number(r["window_id"]),let sn=r["snapshot_id"] as? String,let el=r["element_id"] as? String,sn.range(of:"^ps1_[a-zA-Z0-9]{8,80}$",options:.regularExpression) != nil,el.range(of:"^elem_[0-9]{1,8}$",options:.regularExpression) != nil else{return error("A fresh exact Peekaboo snapshot is required")}
            args=["click","--window-id",w,"--snapshot",sn,"--on",el,"--foreground","--json"]
        default:return error("Unsupported Peekaboo operation.")
        }
        // Check the job again after all validation, immediately before input.
        if op=="click" {
            guard let job=r["job"] as? String,validLease(job,r),safeStatus(),validLease(job,r) else{return error("Operator stopped or job lease expired.")}
            let key=job+"|"+(r["snapshot_id"] as? String ?? "")+"|"+(r["element_id"] as? String ?? "")
            consumedAuthorizations.insert(key)
        }
        guard let out=Self.runCLI(args, timeout:10) else{return error("Peekaboo did not return a result. Check Max's macOS permissions.")}
        if (try? JSONSerialization.jsonObject(with:out)) != nil{return out}
        return error("Peekaboo did not return a valid result. Check permissions.")
    }
}

final class MaxAppDelegate:NSObject,NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification:Notification){PeekabooNativeBridge.shared.start()}
    func applicationWillTerminate(_ notification:Notification){PeekabooNativeBridge.shared.stop()}
}
