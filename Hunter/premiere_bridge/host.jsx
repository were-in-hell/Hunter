// Slice Bridge — ExtendScript side (runs inside Premiere Pro). ES3: no JSON, no let/const.

function slice__esc(s) {
    return String(s).replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\r/g, "\\r").replace(/\n/g, "\\n");
}

function slice__ok(msg, extra) {
    return '{"ok":true,"message":"' + slice__esc(msg) + '"' + (extra || "") + "}";
}

function slice__err(msg) {
    return '{"ok":false,"message":"' + slice__esc(msg) + '"}';
}

function slice__norm(p) {
    return String(p).replace(/\//g, "\\").toLowerCase();
}

function slice_status() {
    var proj = "", seq = "";
    try { if (app.project && app.project.path) { proj = app.project.path; } } catch (e) {}
    try { if (app.project && app.project.activeSequence) { seq = app.project.activeSequence.name; } } catch (e2) {}
    return '{"ok":true,"project":"' + slice__esc(proj) + '","sequence":"' + slice__esc(seq) +
        '","version":"' + slice__esc(app.version) + '"}';
}

// Depth-first search for a clip whose media path matches.
function slice__find(item, wanted) {
    if (!item || !item.children) { return null; }
    for (var i = 0; i < item.children.numItems; i++) {
        var c = item.children[i];
        if (!c) { continue; }
        if (c.type === ProjectItemType.BIN) {
            var r = slice__find(c, wanted);
            if (r) { return r; }
        } else {
            try {
                if (slice__norm(c.getMediaPath()) === wanted) { return c; }
            } catch (e) {}
        }
    }
    return null;
}

function slice__isAudioFile(path) {
    return /\.(wav|mp3|m4a|aac|flac|ogg|opus|aif|aiff)$/i.test(path);
}

function slice__targetIndex(tracks) {
    try {
        for (var i = 0; i < tracks.numTracks; i++) {
            if (tracks[i].isTargeted && tracks[i].isTargeted()) { return i; }
        }
    } catch (e) {}
    return 0;
}

function slice__locked(track) {
    try { return track.isLocked && track.isLocked(); } catch (e) { return false; }
}

function slice__key(clip) {
    try { if (clip.projectItem) { return clip.projectItem.nodeId; } } catch (e) {}
    return "name:" + clip.name;
}

// Every clip, on every unlocked track, that starts at or after `atTicks`.
function slice__snapshot(seq, atTicks) {
    var snap = [], groups = [["v", seq.videoTracks], ["a", seq.audioTracks]];
    for (var g = 0; g < groups.length; g++) {
        var tracks = groups[g][1];
        for (var i = 0; i < tracks.numTracks; i++) {
            if (slice__locked(tracks[i])) { continue; }
            for (var k = 0; k < tracks[i].clips.numItems; k++) {
                var c = tracks[i].clips[k];
                var st = Number(c.start.ticks);
                if (st >= atTicks - 1000) {
                    snap.push({ kind: groups[g][0], track: i, key: slice__key(c), start: st });
                }
            }
        }
    }
    snap.sort(function (a, b) { return b.start - a.start; });   // move the last clips first
    return snap;
}

function slice__findClip(seq, s, startTicks) {
    var track = (s.kind === "v" ? seq.videoTracks : seq.audioTracks)[s.track];
    for (var k = 0; k < track.clips.numItems; k++) {
        var c = track.clips[k];
        if (slice__key(c) === s.key && Math.abs(Number(c.start.ticks) - startTicks) < 254016000) { return c; }
    }
    return null;
}

var slice__absoluteMove = null;   // learned the first time: does TrackItem.move() shift, or jump to a time?

// Push everything in the snapshot later by durTicks, unless the insert already did.
function slice__ripple(seq, snap, durTicks) {
    for (var n = 0; n < snap.length; n++) {
        var s = snap[n];
        if (slice__findClip(seq, s, s.start + durTicks)) { continue; }      // already rippled
        var clip = slice__findClip(seq, s, s.start);
        if (!clip) { continue; }
        var t = new Time();
        t.ticks = String(slice__absoluteMove ? s.start + durTicks : durTicks);
        clip.move(t);
        if (slice__absoluteMove === null) {
            if (slice__findClip(seq, s, s.start + durTicks)) {
                slice__absoluteMove = false;
            } else {
                var jumped = slice__findClip(seq, s, durTicks);
                if (jumped) {                       // it jumped to an absolute time: put it right
                    slice__absoluteMove = true;
                    var fix = new Time();
                    fix.ticks = String(s.start + durTicks);
                    jumped.move(fix);
                }
            }
        }
    }
}

// mode: "bin" | "timeline" (ripple insert at the playhead)
function slice_paste(paths, mode) {
    try {
        if (!app.project) { return slice__err("No project is open in Premiere."); }
        var bin = null;
        try { bin = app.project.getInsertionBin(); } catch (e) {}
        if (!bin) { bin = app.project.rootItem; }

        var toImport = [], i;
        for (i = 0; i < paths.length; i++) {
            if (!slice__find(app.project.rootItem, slice__norm(paths[i]))) { toImport.push(paths[i]); }
        }
        if (toImport.length) {
            app.project.importFiles(toImport, true, bin, false);
        }
        var items = [];
        for (i = 0; i < paths.length; i++) {
            var it = slice__find(bin, slice__norm(paths[i])) || slice__find(app.project.rootItem, slice__norm(paths[i]));
            if (it) { items.push(it); }
        }
        if (!items.length) { return slice__err("Premiere couldn't import the file."); }

        var binName = (bin === app.project.rootItem) ? "project root" : bin.name;
        if (mode === "bin") {
            return slice__ok("Imported " + items.length + " into " + binName);
        }

        var seq = app.project.activeSequence;
        if (!seq) {
            app.project.createNewSequenceFromClips(items[0].name, items, bin);
            return slice__ok("No sequence was open, so made a new one from the clip");
        }

        // Ripple insert at the playhead: the clip goes in on the targeted track(s) and
        // everything after it, on every unlocked track, moves later to make room.
        var atTicks = Number(seq.getPlayerPosition().ticks);
        var vIdx = slice__targetIndex(seq.videoTracks), aIdx = slice__targetIndex(seq.audioTracks);
        var placed = 0;
        for (i = 0; i < items.length; i++) {
            var item = items[i];
            var audioOnly = slice__isAudioFile(item.getMediaPath());
            var snap = slice__snapshot(seq, atTicks);
            var t = new Time();
            t.ticks = String(atTicks);
            var track = audioOnly ? seq.audioTracks[aIdx] : seq.videoTracks[vIdx];
            if (!track || slice__locked(track)) { return slice__err("The targeted track is locked."); }
            if (audioOnly) {
                track.insertClip(item, t.seconds);
            } else {
                track.insertClip(item, t.seconds, vIdx, aIdx);
            }
            var probe = { kind: audioOnly ? "a" : "v", track: audioOnly ? aIdx : vIdx, key: item.nodeId };
            var clip = slice__findClip(seq, probe, atTicks);
            if (!clip) { continue; }
            var durTicks = Number(clip.end.ticks) - Number(clip.start.ticks);
            // The new clip itself (and its linked audio) shouldn't be pushed.
            var rest = [];
            for (var q = 0; q < snap.length; q++) {
                if (!(snap[q].key === item.nodeId && Math.abs(snap[q].start - atTicks) < 254016000)) { rest.push(snap[q]); }
            }
            slice__ripple(seq, rest, durTicks);
            atTicks += durTicks;
            placed++;
        }
        try { seq.setPlayerPosition(String(atTicks)); } catch (e4) {}
        return slice__ok("Ripple-inserted " + placed + " into " + seq.name);
    } catch (err) {
        return slice__err(String(err));
    }
}
