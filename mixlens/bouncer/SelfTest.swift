// `--self-test`: runs the whole bounce order on a pretend Mixer, and the checks on made-up audio. Never touches Logic.
import AVFoundation

/// Behaves like Logic where it matters: while anything is soloed, strips that aren't look muted, but still feed a soloed bus.
private final class PretendDesk: Desk {
    let strips = [Strip(id: 0, name: "Drums"), Strip(id: 1, name: "Vocals", plugins: ["EQ", "Space"]), Strip(id: 2, name: "Verb"), Strip(id: 3, name: "Hall"),
                  Strip(id: 4, name: "Stereo Out", canMute: false, canSolo: false, isOutput: true, plugins: ["EQ", "Limiter"])]
    var on: Set<String> = [], heard: [String: Set<String>] = [:], failOn: String?, readMuteWhileSoloed = false
    func key(_ c: Control) -> String { "\(c.kind) \(c.stripName) \(c.nth)" }
    var soloed: Bool { on.contains { $0.hasPrefix("solo") } }

    func isOn(_ c: Control) throws -> Bool {
        if c.kind == .mute && soloed { readMuteWhileSoloed = true; return !on.contains("solo \(c.stripName) 0") }
        return on.contains(key(c))
    }
    func toggle(_ c: Control) throws { if on.remove(key(c)) == nil { on.insert(key(c)) } }
    func bounce(_ file: String) throws {
        if file == failOn { throw Stop(why: "pretend failure") }
        func plays(_ s: String) -> Bool { !on.contains("mute \(s) 0") && (!soloed || on.contains("solo \(s) 0")) }
        var out = Set(["Drums", "Vocals"].filter(plays))
        for (fx, from) in [("Verb", ["Vocals"]), ("Hall", ["Vocals", "Drums"])] where !on.contains("mute \(fx) 0") {
            // A soloed bus still hears every track that sends to it, unless that track is really muted.
            out.formUnion(from.filter { plays($0) || (on.contains("solo \(fx) 0") && !on.contains("mute \($0) 0")) }.map { "\(fx) of \($0)" })
        }
        if out.contains("Vocals") && !on.contains("bypass Vocals 1") { out.insert("Space") }
        if on.contains("bypass Stereo Out 0") && on.contains("bypass Stereo Out 1") { out.insert("no master") }
        heard[file] = out
    }
}

func selfTest() -> Bool {
    var failed = 0
    func check(_ what: String, _ ok: Bool) { print(ok ? "ok    \(what)" : "FAIL  \(what)"); if !ok { failed += 1 } }
    let parts: [Int: Part] = [1: .vocal, 2: .effect, 3: .shared]
    let before: Set = ["solo Drums 0", "mute Verb 0", "bypass Stereo Out 1"]

    let wet = [PretendDesk().strips[1].control(.bypass, 1)]

    var d = PretendDesk()
    var log: [String] = []
    var run = Run(desk: d, parts: parts, wet: wet)
    run.onFile = { log.append($0 + ($1 ? " done" : "")) }
    check("a run finishes", (try? run.start()) != nil)
    check("mix is the whole song with the master on", d.heard["mix"] == ["Drums", "Vocals", "Space", "Verb of Vocals", "Hall of Vocals", "Hall of Drums"])
    check("inst has no vocal but keeps the shared reverb", d.heard["inst"] == ["Drums", "Hall of Drums", "no master"])
    check("vox_dry is only the vocal, without its reverb plugin", d.heard["vox_dry"] == ["Vocals", "no master"])
    check("vox_full adds the vocal's reverbs", d.heard["vox_full"] == ["Vocals", "Space", "Verb of Vocals", "Hall of Vocals", "no master"])
    check("the Mixer is back", d.on.isEmpty && run.touched.isEmpty)
    let withFull = fourFiles(parts, wet), withWet = fourFiles(parts, [])
    check("vox_wet when the reverb is all on buses", withWet.last == "vox_wet" && fourFiles(parts, [d.strips[2].control(.bypass)]).last == "vox_wet")
    check("vox_full when some is on the vocal, or none was picked", withFull.last == "vox_full" && fourFiles([1: .vocal], []).last == "vox_full")
    let dreamy = [Strip(id: 0, name: "Vocals", plugins: ["Flanger", "ValhallaSu"], sends: ["Bus 6"]), Strip(id: 1, name: "Dreamy bus", plugins: ["EQ", "ValhallaSu"], bus: "Bus 6")]
    let marked = markBuses([0: .vocal, 1: .other], dreamy, ticked: ["Dreamy bus / ValhallaSu"])
    check("a ticked reverb on a bus marks the bus", marked == [0: .vocal, 1: .shared] && fourFiles(marked, [dreamy[1].control(.bypass, 1)]).last == "vox_wet")
    check("a ticked reverb on the vocal marks no bus", markBuses([0: .vocal, 1: .other], dreamy, ticked: ["Vocals / ValhallaSu"]) == [0: .vocal, 1: .other])
    check("a bus you've set stays as you set it", markBuses([1: .effect], dreamy, ticked: ["Dreamy bus / ValhallaSu"]) == [1: .effect])
    check("reverbs are known by plugin name", ["ValhallaSu", "Cymatics S", "ChromaVerb", "Space Desi", "Tape Delay", "Echo"].allSatisfy(isReverb) && !["EQ", "OTT", "Flanger", "ClipDist", "Cymatics O"].contains(where: isReverb))
    check("a new bus with a reverb on it is guessed as reverb", Store.part(for: Strip(id: 1, name: "self-test bus", plugins: ["ValhallaSu"], bus: "Bus 6")) == .shared)
    let aux = Strip(id: 1, name: "Aux 10", plugins: ["Cymatics S"], bus: "Bus 6"), named = dreamy[1], plain = Strip(id: 1, name: "Drum bus", plugins: ["EQ"], bus: "Bus 6")
    check("a reverb plugin beats an old No", busPart(named, saved: .other, refused: false) == .shared && busPart(aux, saved: .other, refused: true) == .shared)
    check("a No you picked yourself stays", busPart(named, saved: .other, refused: true) == .other && busPart(named, saved: .effect, refused: false) == .effect)
    check("a bus without reverb stays No", busPart(plain, saved: nil, refused: false) == .other && busPart(Strip(id: 1, name: "Aux 10", bus: "Bus 6"), saved: .shared, refused: false) == .other)
    check("mutes are never read while something is soloed", !d.readMuteWhileSoloed)
    check("progress is reported in order", log == withFull.flatMap { [$0, $0 + " done"] })

    for (files, wet) in [(withFull, wet), (["vox_wet"], [])] { for file in files {
        d = PretendDesk(); d.on = before; d.failOn = file
        run = Run(desk: d, parts: parts, wet: wet)
        check("a failure on \(file) still puts the Mixer back", (try? run.start()) == nil && d.on == before)
    } }
    d = PretendDesk(); d.on = ["solo Vocals 0"]
    run = Run(desk: d, parts: parts)
    check("vox_wet is only the vocal's reverbs", (try? run.start()) != nil && run.finished == withWet && d.heard["vox_wet"] == ["Verb of Vocals", "Hall of Vocals", "no master"])
    check("the Mixer is back after vox_wet", d.on == ["solo Vocals 0"] && !d.readMuteWhileSoloed)
    d = PretendDesk(); d.on = before
    try? Run(desk: d, parts: parts, wet: wet).start()
    check("your own solo, mute and bypass come back", d.on == before && !d.readMuteWhileSoloed)

    d = PretendDesk(); d.on = ["solo Vocals 0", "mute Verb 0", "bypass Stereo Out 0"]
    let cut = [Run.Touched(control: d.strips[2].control(.mute), was: false), .init(control: d.strips[4].control(.bypass), was: false),
               .init(control: d.strips[1].control(.solo), was: false), .init(control: d.strips[0].control(.solo), was: true)]
    let saved = try! JSONDecoder().decode([Run.Touched].self, from: JSONEncoder().encode(cut))
    check("a cut-off run can be undone later", Run(desk: d, parts: [:], touched: saved).putBack().isEmpty && d.on == ["solo Drums 0"])

    // Stuck mode: a file per part, returns off except in full, muted parts left out.
    d = PretendDesk(); d.on = ["solo Vocals 0", "bypass Stereo Out 1"]
    let own = sounds(d.strips.map { var s = $0; if [2, 3].contains(s.id) { s.bus = "Bus \(s.id)" }; return s })
    check("reverb returns aren't parts", own.map(\.name) == ["Drums", "Vocals"])
    let two = grouped(own, [0: "Drums", 1: "Lead / Vox"])
    check("file names are safe", two.map(\.name) == ["drums", "lead - vox"] && groupProblem(two) == nil && fileName("a__b.") == "a_b")
    log = []; run = Run(desk: d, parts: [2: .shared, 3: .shared], groups: two)
    run.onFile = { log.append($0 + ($1 ? " done" : "")) }
    check("a Stuck run finishes", (try? run.start()) != nil && run.finished == stuckFiles(two, reverb: true))
    check("full has everything, without the master", d.heard["full"] == ["Drums", "Vocals", "Space", "Verb of Vocals", "Hall of Vocals", "Hall of Drums", "no master"])
    check("dry has no returns", d.heard["dry"] == ["Drums", "Vocals", "Space", "no master"])
    check("each part is alone and dry", d.heard["drums"] == ["Drums", "no master"] && d.heard["lead - vox"] == ["Vocals", "Space", "no master"])
    check("the Mixer is back after Stuck", d.on == ["solo Vocals 0", "bypass Stereo Out 1"] && !d.readMuteWhileSoloed)
    d = PretendDesk(); d.on = before
    let mixRun = Run(desk: d, parts: parts, wet: wet), stuckRun = Run(desk: d, parts: [2: .shared, 3: .shared], groups: two)
    check("Both runs one after the other", (try? mixRun.start()) != nil && (try? stuckRun.start()) != nil && d.on == before && !d.readMuteWhileSoloed
        && d.heard["vox_dry"] == ["Vocals", "no master"] && d.heard["dry"] == ["Drums", "Vocals", "Space", "no master"]
        && Set(mixRun.finished).isDisjoint(with: stuckRun.finished) && Mode.both.steps == [.analysis, .stuck])
    d = PretendDesk(); d.on = ["mute Drums 0"]
    var skipped: [String] = []
    run = Run(desk: d, parts: [:], groups: two); run.onSkip = { skipped.append($0) }
    check("a muted part is skipped and stays muted", (try? run.start()) != nil && skipped == ["drums"] && run.finished == ["dry", "lead - vox"] && d.on == ["mute Drums 0"])
    d = PretendDesk(); d.on = before; d.failOn = "lead - vox"
    check("a failure in Stuck puts the Mixer back", (try? Run(desk: d, parts: [2: .shared], groups: two).start()) == nil && d.on == before)
    let one = grouped(own, [0: "Drums ", 1: "drums"])
    check("the same name shares a file", one.count == 1 && one[0].strips.count == 2 && groupProblem(one) != nil)
    check("taken and empty names are refused", groupProblem(grouped(own, [0: "Dry", 1: "vox"])) != nil && groupProblem(grouped(own, [0: "", 1: "vox"])) != nil)
    check("time left counts down", timeLeft(each: 100, files: 4, elapsed: 0) == 400 && timeLeft(each: 100, files: 1, elapsed: 500) == 0)
    check("time reads well", inWords(40) == "about a minute" && inWords(550) == "about 9 min" && inWords(4200) == "about 1 h 10 min")

    // A vocal stack that has no output of its own and is only heard through Bus 8.
    let song = [Strip(id: 0, name: "Drums", isStack: true, sends: ["Bus 9"], bus: "Bus 14", output: "Stereo Out"),
                Strip(id: 1, name: "Vocals", isStack: true, sends: ["Bus 8"], bus: "Bus 7", output: "No Output"),
                Strip(id: 2, name: "V1", output: "Bus 11"), Strip(id: 3, name: "main vocals", bus: "Bus 11", output: "Bus 7"),
                Strip(id: 4, name: "Vocal bus", sends: ["Bus 10"], bus: "Bus 8", output: "Stereo Out"),
                Strip(id: 5, name: "Hall", bus: "Bus 10", output: "Stereo Out"), Strip(id: 6, name: "Drum verb", bus: "Bus 9", output: "Stereo Out"),
                Strip(id: 7, name: "Stereo Out", isOutput: true)]
    check("the vocal's path is followed both ways", vocalPath(song, [song[1]]).map(\.id) == [1, 2, 3, 4, 5])
    check("tracks inside an open stack aren't parts of their own", sounds(song).map(\.id) == [0, 1])
    check("a stack inside the vocal is found, however deep", [2, 3].allSatisfy { isInside(song[$0], song) { $0.name == "Vocals" } } && ![0, 1, 4].contains { isInside(song[$0], song) { $0.name == "Vocals" } })
    check("the drums' path is its own", vocalPath(song, [song[0]]).map(\.id) == [0, 6])
    // Discoed: the Vocals stack is closed, and what's inside it sends to a bus only the Bass is seen sending to.
    let shut = [Strip(id: 0, name: "Bass", isStack: true, sends: ["Bus 11"], bus: "Bus 8", output: "Stereo Out"), Strip(id: 1, name: "Vocals", isStack: true, bus: "Bus 7", output: "Stereo Out"),
                Strip(id: 2, name: "hyperpop bus", bus: "Bus 11", output: "Stereo Out")]
    check("a closed vocal stack lists every bus", vocalBuses(shut, [shut[1]]).map(\.id) == [2])
    check("an open one lists only its own", vocalBuses(song, [song[1]]).map(\.id) == [3, 5])
    check("the bus the whole vocal runs through can't be muted", mainBuses([song[1]]) == ["Bus 8"] && mainBuses([song[0]]).isEmpty)

    let good = ["WAVE", "24-bit", "44.1 kHz", "Interleaved", "None", "Offline", "Off"]
    check("good bounce settings pass", LogicDesk.problems(ticked: ["Uncompressed", "Include Tempo Information", "Include Audio Tail"], menus: good).isEmpty)
    check("bad ones are named", LogicDesk.problems(ticked: ["MP3", "Add to Project"], menus: ["AIFF", "Interleaved", "On"])
        == ["tick Uncompressed", "untick MP3", "untick Add to Project", "set File Type to WAVE", "set Normalize to Off"])
    check("the length is read", LogicDesk.length(["Start:", "Requires 46.9 MB of free disk space  (Time 2:55)"]).contains("2:55 of music"))
    check("an unreadable length asks you to look", LogicDesk.length(["a", "b"]).hasPrefix("Check Start"))

    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("bouncer-test-\(UUID().uuidString)")
    try! FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: dir) }
    let project = dir.appendingPathComponent("My song?.logicx"), first = dir.appendingPathComponent("My song? bounces")
    func suggested(_ m: Mode) -> String { freeFolder(beside: project, m).path.replacingOccurrences(of: dir.path + "/", with: "") }
    check("the folder goes next to the project", suggested(.analysis) == "My song? bounces" && suggested(.stuck) == "My song? stuck")
    try! FileManager.default.createDirectory(at: first, withIntermediateDirectories: true)
    let both = dir.appendingPathComponent("Both bounces 2"), apart = stuckFolder(for: both)
    try? FileManager.default.createDirectory(at: both, withIntermediateDirectories: true); try? Data([1]).write(to: both.appendingPathComponent("dry.wav"))
    check("Both gives the Stuck files their own folder", apart.lastPathComponent == "Both stuck" && stuckFolder(for: dir.appendingPathComponent("v1")).lastPathComponent == "v1 stuck")
    check("a Stuck file is moved there", move("dry", both, apart) && FileManager.default.fileExists(atPath: apart.appendingPathComponent("dry.wav").path) && !move("dry", both, apart))
    check("an empty folder is used again", suggested(.analysis) == "My song? bounces")
    try! Data([1]).write(to: first.appendingPathComponent("mix.wav"))
    check("a folder with files in it isn't", suggested(.analysis) == "My song? bounces 2")
    func write(_ name: String, _ hz: Double, _ gain: Double) {
        let format = AVAudioFormat(standardFormatWithSampleRate: 44_100, channels: 2)!
        let b = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 100_000)!
        b.frameLength = 100_000
        for c in 0..<2 { for i in 0..<100_000 { b.floatChannelData![c][i] = Float(gain * sin(Double(i) * hz * 2 * .pi / 44_100)) } }
        let wav: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 44_100, AVNumberOfChannelsKey: 2, AVLinearPCMBitDepthKey: 24]
        try! AVAudioFile(forWriting: dir.appendingPathComponent(name + ".wav"), settings: wav).write(from: b)
    }
    let four = ["mix", "inst", "vox_dry", "vox_full"]
    write("mix", 200, 0.5); write("inst", 300, 0.5); write("vox_dry", 400, 0.5); write("vox_full", 500, 0.5)
    check("four different files are fine", AudioCheck.problems(in: dir, files: four, hasEffects: true).isEmpty)
    write("inst", 200, 0.5); write("vox_full", 400, 0.5)
    check("copies are caught", AudioCheck.problems(in: dir, files: four, hasEffects: true).count == 2)
    check("no reverb picked, so dry and full may match", AudioCheck.problems(in: dir, files: four, hasEffects: false).count == 1)
    write("inst", 300, 0); write("vox_full", 500, 0.5)
    check("silence is caught", AudioCheck.problems(in: dir, files: four, hasEffects: true) == ["inst is silent."])
    write("inst", 300, 0.5); write("vox_dry", 400, 0)
    check("a silent vox_dry says why", AudioCheck.problems(in: dir, files: four, hasEffects: true).first?.contains("buses you picked") == true)
    write("vox_wet", 500, 0)
    check("a silent vox_wet says why", AudioCheck.problems(in: dir, files: ["mix", "vox_wet"], hasEffects: true).first?.contains("aren't muted") == true)
    print(failed == 0 ? "All good." : "\(failed) failed.")
    return failed == 0
}
