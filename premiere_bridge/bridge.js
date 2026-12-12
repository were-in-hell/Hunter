/* Hunter Bridge — polls a folder for paste commands from the Hunter app and runs them in Premiere.
   Uses only what CEP provides built in (window.__adobe_cep__, window.cep.fs): no Node, no network. */
(function () {
    var cep = window.__adobe_cep__;
    var fs = window.cep && window.cep.fs;
    if (!cep || !fs) { return; }

    // CEP hands back a URI like "file:///C:/Users/me/AppData/Roaming" (URL-encoded);
    // cep.fs needs a plain path like "C:/Users/me/AppData/Roaming".
    function plainPath(p) {
        p = String(p);
        try { p = decodeURIComponent(p); } catch (e) {}
        p = p.replace(/^file:\/\/\/(?=[A-Za-z]:)/, "")   // Windows: file:///C:/...
             .replace(/^file:\/\//, "")                  // macOS:   file:///Users/...
             .replace(/\\/g, "/");
        return p.replace(/\/+$/, "");
    }
    var root = plainPath(cep.getSystemPath("userData")) + "/Slice/bridge";
    var inbox = root + "/in", outbox = root + "/out";
    var whoami = (document.body && document.body.getAttribute("data-role")) || "agent";
    var busy = false;

    function mkdirs() {
        fs.makedir(root.substring(0, root.lastIndexOf("/")));
        fs.makedir(root); fs.makedir(inbox); fs.makedir(outbox);
    }

    function evalScript(src, cb) { cep.evalScript(src, cb || function () {}); }

    function setStatus(text) {
        var el = document.getElementById("status");
        if (el) { el.textContent = text; }
    }

    function heartbeat() {
        evalScript("slice_status()", function (res) {
            var status = res;
            try { JSON.parse(res); } catch (e) { status = '{"ok":false}'; }
            var obj = JSON.parse(status);
            obj.time = Date.now();
            obj.role = whoami;
            var w = fs.writeFile(root + "/status.json", JSON.stringify(obj));
            if (w.err !== 0) {
                setStatus("ERROR " + w.err + ": can't write to " + root);
                return;
            }
            setStatus(obj.project ? ("LINKED :: " + obj.project.split(/[\\\/]/).pop()) : "LINKED :: no project open");
        });
    }

    function poll() {
        if (busy) { return; }
        var listing = fs.readdir(inbox);
        if (listing.err !== 0 || !listing.data) { return; }
        for (var i = 0; i < listing.data.length; i++) {
            var name = listing.data[i];
            if (!/\.json$/.test(name)) { continue; }
            var work = inbox + "/" + name + "." + whoami + ".work";
            // Claim it: whichever bridge (agent or panel) renames it first runs it.
            if (fs.rename(inbox + "/" + name, work).err !== 0) { continue; }
            var read = fs.readFile(work);
            fs.deleteFile(work);
            if (read.err !== 0) { continue; }
            run(name.replace(/\.json$/, ""), read.data);
            return;   // one command at a time
        }
    }

    function run(id, text) {
        var cmd;
        try { cmd = JSON.parse(text); } catch (e) {
            fs.writeFile(outbox + "/" + id + ".json", '{"ok":false,"message":"bad command"}');
            return;
        }
        busy = true;
        var script = cmd.action === "status" ? "slice_status()"
            : "slice_paste(" + JSON.stringify(cmd.paths || []) + "," + JSON.stringify(cmd.action) + ")";
        evalScript(script, function (res) {
            busy = false;
            try { JSON.parse(res); } catch (e) {
                res = JSON.stringify({ ok: false, message: "Premiere said: " + res });
            }
            fs.writeFile(outbox + "/" + id + ".json", res);
            heartbeat();
        });
    }

    mkdirs();
    heartbeat();
    setInterval(poll, 120);
    setInterval(heartbeat, 1500);
})();
