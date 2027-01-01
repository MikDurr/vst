// What to bounce and in which order. Knows nothing about Logic's windows, so it can be tested on a pretend Mixer.
import Foundation

enum Kind: String, Codable { case mute, solo, bypass, bounce }

/// One button on one Mixer strip.
struct Control: Equatable, Codable {
    let strip: Int, stripName: String, kind: Kind, nth: Int
    var what: String { "\(kind.rawValue) on \(stripName)" }
}

struct Strip: Identifiable, Equatable {
    let id: Int, name: String
    var canMute = true, canSolo = true, isOutput = false, isStack = false
    var plugins: [String] = [], sends: [String] = []
    var bus = ""                // the bus it listens to: stacks and reverb returns have one, tracks don't
    var output = ""             // "Stereo Out", "Bus 7" or "No Output"
    var isReturn: Bool { !bus.isEmpty && !isStack && !isOutput }
    var fileRow: String { "file \(id)" }
    func control(_ kind: Kind, _ nth: Int = 0) -> Control { Control(strip: id, stripName: name, kind: kind, nth: nth) }
}

/// Where the vocal goes: the tracks that feed it, the strips themselves, then every bus they reach.
func vocalPath(_ strips: [Strip], _ vocals: [Strip]) -> [Strip] {
    var path = vocals
    func grow(_ joins: (Strip) -> Bool) {
        while case let new = strips.filter({ s in !s.isOutput && !path.contains(s) && joins(s) }), !new.isEmpty { path += new }
    }
    grow { s in path.contains { !$0.bus.isEmpty && $0.bus == s.output } }
    grow { s in s.isReturn && path.contains { $0.output == s.bus || $0.sends.contains(s.bus) } }
    return strips.filter(path.contains)
}
/// Whether a strip plays into a stack that passes `test`, however deep it sits.
func isInside(_ s: Strip, _ strips: [Strip], _ test: (Strip) -> Bool) -> Bool {
    var up = s
    for _ in strips {
        guard let stack = strips.first(where: { !$0.bus.isEmpty && $0.bus == up.output }) else { return false }
        if test(stack) { return true }
        up = stack
    }
    return false
}
/// Buses the vocal is only heard through, because its strip is set to No Output and has one send. Muting one would silence it.
func mainBuses(_ vocals: [Strip]) -> Set<String> { Set(vocals.filter { $0.output == "No Output" && $0.sends.count == 1 }.flatMap(\.sends)) }

/// What a strip is to the vocal. A shared return stays on in `inst`, as the instruments use it too.
enum Part: String, CaseIterable, Codable {
    case other, vocal, effect, shared
}

/// Whether a plugin is a reverb or delay, by the name Logic shows, which it cuts short ("ValhallaSu").
func isReverb(_ plugin: String) -> Bool { plugin.range(of: "valhalla|verb|space desi|cymatics s|chromav|delay|dly|echo|raum|blackhole", options: [.regularExpression, .caseInsensitive]) != nil }
/// What a bus most likely is. Logic's own names ("Aux 10") mean something else in every song, so answers saved for those don't count.
/// A saved "No" only beats a reverb plugin when you picked it yourself (`refused`), as older ones may just be what was there.
func busPart(_ s: Strip, saved: Part?, refused: Bool) -> Part {
    let own = s.name.wholeMatch(of: #/(Aux|Bus) \d+/#) == nil
    if own, refused { return .other }
    if own, let saved, [.effect, .shared].contains(saved) { return saved }
    if s.plugins.contains(where: isReverb) { return .shared }
    if own, let saved, saved == .other { return .other }
    return s.name.range(of: "\\b(reverb|rev|verb|delay|echo|hall|plate|room)\\b", options: [.regularExpression, .caseInsensitive]) != nil ? .shared : .other
}
/// The buses that can be reverb for these vocals: the ones they reach. What sits in a closed stack can't be read, and may send
/// to any bus, so then it's all of them.
func vocalBuses(_ strips: [Strip], _ vocals: [Strip]) -> [Strip] {
    let closed = vocals.contains { v in v.isStack && !strips.contains { !$0.isOutput && !v.bus.isEmpty && $0.output == v.bus } }
    return (closed ? strips : vocalPath(strips, vocals)).filter { $0.isReturn && !mainBuses(vocals).contains($0.bus) }
}
/// How a ticked reverb or delay plugin is remembered.
func pluginID(_ s: Strip, _ plugin: String) -> String { "\(s.name) / \(plugin)" }
/// A bus with a ticked plugin is a reverb bus. Shared, as that also comes out right when only the vocal uses it.
func markBuses(_ parts: [Int: Part], _ strips: [Strip], ticked: Set<String>) -> [Int: Part] {
    let found = strips.filter { s in s.isReturn && (parts[s.id] ?? .other) == .other && s.plugins.contains { ticked.contains(pluginID(s, $0)) } }
    return parts.merging(found.map { ($0.id, .shared) }) { $1 }
}

/// The Mixer and bounce window, real or pretend.
protocol Desk: AnyObject {
    var strips: [Strip] { get }
    func isOn(_ c: Control) throws -> Bool
    func toggle(_ c: Control) throws
    func bounce(_ file: String) throws
}

/// What the files are for: the Analyze page's four, one per part for the Stuck? page, or one after the other.
enum Mode: String, CaseIterable {
    case analysis, stuck, both
    var steps: [Mode] { self == .both ? [.analysis, .stuck] : [self] }
}

/// The reverb is bounced on its own (vox_wet) when it's all on buses. A plugin on the vocal itself can't be soloed, so then
/// MixLens has to subtract vox_dry from vox_full, which only works if the vocal sounds the same in every bounce.
func fourFiles(_ parts: [Int: Part], _ wet: [Control]) -> [String] {
    let buses = parts.filter { [.effect, .shared].contains($0.value) }
    return ["mix", "inst", "vox_dry", !buses.isEmpty && wet.allSatisfy { buses[$0.strip] != nil } ? "vox_wet" : "vox_full"]
}
let analysisNames = ["mix", "inst", "vox_dry", "vox_full", "vox_wet"]

/// One Stuck file: every strip given the same file name.
struct PartFile: Equatable { let name: String, strips: [Strip] }

/// Every strip that makes its own sound, once: what sits inside an open stack is already in the stack.
func sounds(_ strips: [Strip]) -> [Strip] {
    var stacks = Set(strips.filter(\.isStack).map(\.bus)).subtracting([""])
    while case let deeper = Set(strips.filter { stacks.contains($0.output) }.map(\.bus)).subtracting(stacks).subtracting([""]), !deeper.isEmpty { stacks.formUnion(deeper) }
    return strips.filter { $0.canMute && $0.canSolo && !$0.isOutput && !$0.isReturn && !stacks.contains($0.output) }
}
/// A name MixLens can read: it splits names at "__", and lower case keeps "Kick" and "kick" in one file.
func fileName(_ s: String) -> String {
    let safe = s.lowercased().replacing(#/[\/:\\]/#, with: "-").replacing(#/_{2,}/#, with: "_")
    return String(safe.prefix(60)).trimmingCharacters(in: CharacterSet(charactersIn: " ._"))
}
func grouped(_ strips: [Strip], _ names: [Int: String]) -> [PartFile] {
    var order: [String] = [], found: [String: [Strip]] = [:]
    for s in strips {
        let n = fileName(names[s.id] ?? s.name)
        if found[n] == nil { order.append(n) }
        found[n, default: []].append(s)
    }
    return order.map { PartFile(name: $0, strips: found[$0]!) }
}
/// What stops these groups from being bounced, or nil. MixLens gives the taken names another meaning.
func groupProblem(_ groups: [PartFile]) -> String? {
    if let g = groups.first(where: { $0.name.isEmpty }) { return "Give \(g.strips[0].name) a file name." }
    if let g = groups.first(where: { (analysisNames + ["dry", "full", "verb"]).contains($0.name) }) { return "“\(g.name)” is taken. Give \(g.strips[0].name) another file name." }
    return groups.count < 2 ? "Stuck mode compares parts, so it needs at least two files." : nil
}
func stuckFiles(_ groups: [PartFile], reverb: Bool) -> [String] { (reverb ? ["full"] : []) + ["dry"] + groups.map(\.name) }

/// Where to save: a folder next to the Logic project, named after it. If it already has files in it, the next free number.
func freeFolder(beside project: URL, _ mode: Mode) -> URL {
    freeFolder(in: project.deletingLastPathComponent(), project.deletingPathExtension().lastPathComponent + (mode == .stuck ? " stuck" : " bounces"))
}
/// Where the Stuck files go when both are bounced: "My song stuck" for "My song bounces", next to it.
func stuckFolder(for bounces: URL) -> URL {
    freeFolder(in: bounces.deletingLastPathComponent(), bounces.lastPathComponent.replacing(#/ bounces( \d+)?$/#, with: "") + " stuck")
}
private func freeFolder(in parent: URL, _ name: String) -> URL {
    let files = FileManager.default
    return (1...).lazy.map { parent.appendingPathComponent($0 == 1 ? name : "\(name) \($0)", isDirectory: true) }.first {
        !files.fileExists(atPath: $0.path) || (try? files.contentsOfDirectory(atPath: $0.path))?.allSatisfy { $0.hasPrefix(".") } == true
    }!
}

/// Move a finished file to another folder, made when it's first needed.
func move(_ file: String, _ from: URL, _ to: URL) -> Bool {
    try? FileManager.default.createDirectory(at: to, withIntermediateDirectories: true)
    return (try? FileManager.default.moveItem(at: from.appendingPathComponent(file + ".wav"), to: to.appendingPathComponent(file + ".wav"))) != nil
}

/// Seconds left, from how long one file takes. The current file never counts as less than nothing.
func timeLeft(each: Double, files: Int, elapsed: Double) -> Double { max(0, each * Double(files) - min(elapsed, each)) }
func inWords(_ seconds: Double) -> String {
    let m = Int((seconds / 60).rounded())
    return m < 2 ? "about a minute" : m < 60 ? "about \(m) min" : "about \(m / 60) h" + (m % 60 > 0 ? " \(m % 60) min" : "")
}

final class Run {
    struct Touched: Codable, Equatable { let control: Control, was: Bool }

    let desk: Desk, parts: [Int: Part], wet: [Control]       // wet: bypass buttons of reverb and delay plugins
    let groups: [PartFile]?                                     // Stuck mode's files, or nil for the four analysis files
    var onFile: (String, Bool) -> Void = { _, _ in }        // file name, finished?
    var onSkip: (String) -> Void = { _ in }
    private(set) var finished: [String] = []
    var onTouched: ([Touched]) -> Void = { _ in }           // saved to disk, so a crash can still be undone
    private(set) var touched: [Touched] = [] { didSet { onTouched(touched) } }

    init(desk: Desk, parts: [Int: Part], wet: [Control] = [], groups: [PartFile]? = nil, touched: [Touched] = []) {
        self.desk = desk; self.parts = parts; self.wet = wet; self.groups = groups; self.touched = touched
    }

    /// Turn a button on or off, remembering how it was at the start.
    private func set(_ c: Control, _ on: Bool, remember: Bool = true) throws {
        let was = try desk.isOn(c)
        if was == on { return }
        if remember && !touched.contains(where: { $0.control == c }) { touched.append(Touched(control: c, was: was)) }
        try desk.toggle(c)
        _ = try wait("\(c.what) to change", 5) { (try? desk.isOn(c)) == on ? true : nil }
    }

    private func strips(_ wanted: Part...) -> [Strip] { desk.strips.filter { wanted.contains(parts[$0.id] ?? .other) } }
    private func solo(_ strips: [Strip], _ on: Bool) throws { for s in strips { try set(s.control(.solo), on) } }
    private func file(_ name: String) throws { onFile(name, false); try desk.bounce(name); finished.append(name); onFile(name, true) }

    /// Mute strips and bypass plugins, do the work, then put those back. Only call it with nothing soloed: a solo
    /// makes Logic show the other strips as muted.
    private func without(_ muted: [Strip], _ bypassed: [Control] = [], _ work: () throws -> Void) throws {
        let off = muted.map { $0.control(.mute) } + bypassed
        for c in off { try set(c, true) }
        try work()
        for t in touched where off.contains(t.control) { try set(t.control, t.was) }
    }

    /// mix with the master chain; inst, vox_dry and vox_wet or vox_full without it.
    private func analysis() throws {
        try file("mix")
        try masterOff()
        try without(strips(.vocal, .effect)) { try file("inst") }
        try without(strips(.effect, .shared), wet) { try solo(strips(.vocal), true); try file("vox_dry"); try solo(strips(.vocal), false) }
        guard fourFiles(parts, wet).contains("vox_wet") else { try solo(strips(.vocal), true); return try file("vox_full") }
        // Logic keeps feeding a soloed bus from every track that sends to it, so the instruments are muted as well.
        let path = vocalPath(desk.strips, strips(.vocal)), others = sounds(desk.strips).filter { (parts[$0.id] ?? .other) == .other && !path.contains($0) }
        try without(strips(.shared).isEmpty ? [] : others) { try solo(strips(.effect, .shared), true); try file("vox_wet"); try solo(strips(.effect, .shared), false) }
    }
    /// All without the master chain: full with the reverb returns on, then dry and each group alone with them off.
    private func stuck(_ groups: [PartFile]) throws {
        let returns = strips(.effect, .shared)
        // A part you've muted isn't in the mix, so it gets no file.
        let playing = try groups.map { g in PartFile(name: g.name, strips: try g.strips.filter { !(try desk.isOn($0.control(.mute))) }) }
        for g in playing where g.strips.isEmpty { onSkip(g.name) }
        try masterOff()
        if !returns.isEmpty { try file("full") }
        try without(returns) {
            try file("dry")
            for g in playing where !g.strips.isEmpty { try solo(g.strips, true); try file(g.name); try solo(g.strips, false) }
        }
    }
    private func masterOff() throws { for s in desk.strips where s.isOutput { for n in 0..<s.plugins.count { try set(s.control(.bypass, n), true) } } }

    /// Bounce every file. The Mixer is put back whatever happens.
    func start() throws {
        do {
            for s in desk.strips where s.canSolo { try set(s.control(.solo), false) }
            if let groups { try stuck(groups) } else { try analysis() }
        } catch {
            let left = putBack()
            guard !left.isEmpty else { throw error }
            throw Stop(why: "\((error as? Stop)?.why ?? "\(error)") \(Run.byHand(left))")
        }
        let left = putBack()
        if !left.isEmpty { throw Stop(why: "The files are done, but the Mixer isn't fully back. \(Run.byHand(left))") }
    }

    /// Undo every change: our solos off first, then mutes and plugins, then your own solos. Returns what couldn't be undone.
    func putBack() -> [Touched] {
        let stopped = stopPressed.isSet
        stopPressed.isSet = false
        defer { stopPressed.isSet = stopped }
        func turn(_ t: Touched) -> Int { t.control.kind != .solo ? 1 : t.was ? 2 : 0 }
        touched = touched.sorted { turn($0) < turn($1) }.filter { t in (try? set(t.control, t.was, remember: false)) == nil }
        return touched
    }

    static func byHand(_ left: [Touched]) -> String {
        "Set these by hand: " + left.map { "\($0.control.what) was \($0.was ? "on" : "off")" }.joined(separator: ", ") + "."
    }
}
