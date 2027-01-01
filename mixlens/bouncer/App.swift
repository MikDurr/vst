// The window: tick what's vocal, pick a folder, press Start.
import Combine
import SwiftUI

@MainActor final class Model: ObservableObject {
    enum Screen { case setup, running, done }
    enum FileState { case waiting, bouncing, done, skipped }

    @Published var screen = Screen.setup
    @Published var busy = false                 // reading the Mixer or putting it back
    @Published var strips: [Strip] = []
    @Published var song = ""
    @Published var parts: [Int: Part] = [:]
    @Published var wet: Set<String> = Store.wet      // reverb and delay plugins, as "strip / plugin"
    @Published var mode = Store.mode { didSet { Store.mode = mode; suggestFolder() } }
    @Published var folder: URL?
    private(set) var aside: URL?                     // where the Stuck files go when both are bounced
    private var project: URL?, picked: [Mode: URL] = [:]      // folders you chose yourself, for this song
    @Published var names: [Int: String] = [:]        // Stuck mode's file names, by strip
    @Published var order: [String] = []              // this run's files
    @Published var left = ""                         // "about 9 min", while running
    private var fileStart: Date?, spent: [Double] = []
    @Published var files: [String: FileState] = [:]
    @Published var message = ""
    @Published var problems: [String] = []
    @Published var question: (text: String, button: String)?
    @Published var unfinished = Store.touched
    @Published var allowed = AXIsProcessTrusted()
    private var answer: ((Bool) -> Void)?

    func askPermission() { _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary) }

    /// Work off the main thread, then come back with the result.
    private func work<T>(_ job: @escaping () throws -> T, _ then: @escaping @MainActor (Result<T, Error>) -> Void) {
        stopPressed.isSet = false
        DispatchQueue.global(qos: .userInitiated).async { let r = Result { try job() }; DispatchQueue.main.async { then(r) } }
    }
    private func why(_ e: Error) -> String { (e as? Stop)?.why ?? "\(e)" }

    func readMixer() {
        busy = true; message = ""
        work({ let d = try LogicDesk(); defer { d.close() }; try d.open(); return (d.song, d.strips, d.project(of: d.song)) }) { r in
            self.busy = false
            NSApp.activate(ignoringOtherApps: true)
            switch r {
            case .success(let (song, strips, project)):
                if project != self.project || song != self.song { self.picked = [:] }
                self.song = song; self.strips = strips; self.project = project
                self.suggestFolder()
                // Main and background vocals inside a vocal stack already come with it, so only the top one is ticked.
                self.parts = markBuses(Dictionary(uniqueKeysWithValues: strips.map { s in
                    let p = Store.part(for: s)
                    return (s.id, p == .vocal && isInside(s, strips) { Store.part(for: $0) == .vocal } ? .other : p)
                }), strips, ticked: self.wet)
                self.names = Dictionary(uniqueKeysWithValues: sounds(strips).map { ($0.id, Store.name(for: $0.name)) })
            case .failure(let e): self.message = self.why(e)
            }
        }
    }

    /// The folder you picked for this song, or else a new one next to its project.
    func suggestFolder() { folder = picked[mode] ?? project.map { freeFolder(beside: $0, mode) } }
    func pick(_ u: URL) { picked[mode] = u; folder = u }

    @Published var showLoose = false
    /// Stacks, plus loose tracks when you ask for them or the song has no stacks.
    var choices: [Strip] {
        let own = strips.filter { $0.canMute && $0.canSolo && !$0.isOutput && !$0.isReturn }
        return showLoose || !own.contains(where: \.isStack) ? own : own.filter(\.isStack)
    }
    var vocals: [Strip] { choices.filter { parts[$0.id] == .vocal } }
    var path: [Strip] { vocalPath(strips, vocals) }
    /// Whose sound has to be in the files: the vocal, or in Stuck mode every part.
    var heard: [Strip] { mode == .analysis ? vocals : sounds(strips) }
    /// Buses that can be muted for the dry files, so not one a part is only heard through.
    func returns(_ m: Mode) -> [Strip] { m == .analysis ? vocalBuses(strips, vocals) : strips.filter { $0.isReturn && !mainBuses(sounds(strips)).contains($0.bus) } }
    var returns: [Strip] { returns(mode) }
    var groups: [PartFile] { grouped(sounds(strips), names) }
    var planned: [String] { mode.steps.flatMap { m in m == .stuck ? stuckFiles(groups, reverb: returns(m).contains { role($0, m) != .other }) : fourFiles(roles(m), wetPlugins) } }
    /// How long it should take, from how long a file took last time.
    var estimate: String { "\(planned.count) files, \(inWords(timeLeft(each: Store.pace(song), files: planned.count, elapsed: 0)))" + (Store.knowsPace(song) ? "" : " (a guess until it has bounced this song once)") }
    struct Plugin: Identifiable { let id: String, name: String, strip: String, control: Control }
    var plugins: [Plugin] {
        path.flatMap { s in s.plugins.indices.map { Plugin(id: pluginID(s, s.plugins[$0]), name: s.plugins[$0], strip: s.name, control: s.control(.bypass, $0)) } }
    }
    /// Ticking a plugin on a bus marks the bus, and saying No to a bus unticks its plugins, so the two never disagree.
    func tick(_ p: Plugin, _ on: Bool) {
        if on { wet.insert(p.id); parts = markBuses(parts, strips, ticked: wet) } else { wet.remove(p.id) }
    }
    func setBus(_ s: Strip, _ part: Part) {
        parts[s.id] = part
        Store.refuse(s.name, part == .other)
        if part == .other { wet.subtract(s.plugins.map { pluginID(s, $0) }) }
    }
    private var wetPlugins: [Control] { plugins.filter { wet.contains($0.id) }.map(\.control) }
    private func roles(_ m: Mode) -> [Int: Part] { Dictionary(uniqueKeysWithValues: strips.map { ($0.id, role($0, m)) }) }
    private func role(_ s: Strip, _ m: Mode) -> Part { choices.contains(s) || returns(m).contains(s) ? parts[s.id] ?? .other : .other }

    /// Why Start can't be pressed yet, or nil when it can.
    var missing: String? {
        if mode != .stuck && vocals.isEmpty { return "Tick your vocal." }
        if mode != .analysis, let why = groupProblem(groups) { return why }
        guard let folder else { return "Pick a folder to save in." }
        if picked[mode] != nil && !FileManager.default.fileExists(atPath: folder.path) { return "That folder is gone. Pick another." }
        // Stuck mode reads every sound in the folder as a part, so nothing else can be in there.
        if mode != .analysis, let all = try? FileManager.default.contentsOfDirectory(atPath: folder.path), all.contains(where: { $0.lowercased().hasSuffix(".wav") }) {
            return "\(folder.lastPathComponent) already has sounds in it. Pick an empty folder."
        }
        let there = analysisNames.filter { FileManager.default.fileExists(atPath: folder.appendingPathComponent($0 + ".wav").path) }
        return there.isEmpty ? nil : "\(folder.lastPathComponent) already has \(there.joined(separator: ", ")). Pick an empty folder."
    }

    func start() {
        guard missing == nil, let folder else { return }
        do { try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true) }
        catch { message = "Couldn't make the folder “\(folder.lastPathComponent)”. Pick another."; return }
        // A stack inside your vocal isn't remembered as "not vocal": in another song it may be the top one.
        ((mode == .stuck ? [] : choices.filter { !isInside($0, strips) { self.role($0, .analysis) == .vocal } }) + returns).forEach { Store.remember($0.name, role($0, mode)) }
        if mode != .analysis { names.forEach { id, n in Store.remember(strips[id].name, file: n) } }
        Store.wet = wet
        let steps = mode.steps, parts = steps.map(roles), wet = wetPlugins, song = song, strips = strips, groups = groups
        let aside = mode == .both ? stuckFolder(for: folder) : nil
        self.aside = aside
        order = planned; started = false; spent = []; fileStart = nil; left = inWords(timeLeft(each: Store.pace(song), files: order.count, elapsed: 0))
        screen = .running; message = ""; problems = []; unfinished = nil
        files = Dictionary(uniqueKeysWithValues: order.map { ($0, .waiting) })
        let awake = ProcessInfo.processInfo.beginActivity(options: [.userInitiated, .idleDisplaySleepDisabled], reason: "Bouncing from Logic")
        work({
            let desk = try LogicDesk()
            defer { desk.close() }
            try desk.open()
            guard desk.song == song, desk.strips == strips else { throw Stop(why: "The song in Logic isn't the one you set up. Read the Mixer again.") }
            desk.folder = folder
            desk.agreed = Store.agreed(song)
            desk.onAgreed = { Store.agree(song, $0) }
            desk.ask = { text, button in self.wait(text, button) }
            var problems: [String] = [], stuckHere: Set<String> = []       // files that couldn't be moved
            for (m, parts) in zip(steps, parts) {
                let wet = m == .stuck ? [] : wet, run = Run(desk: desk, parts: parts, wet: wet, groups: m == .stuck ? groups : nil)
                let apart = m == .stuck ? aside : nil
                run.onFile = { file, finished in
                    // Logic stays in the one folder you picked, so the Stuck files are moved to theirs as they come.
                    if finished, let apart, !move(file, folder, apart) {
                        stuckHere.insert(file); problems.append("\(file).wav is still in \(folder.lastPathComponent). Move it to \(apart.lastPathComponent) yourself.")
                    }
                    DispatchQueue.main.async { self.timed(file, finished) }
                }
                run.onSkip = { file in DispatchQueue.main.async { self.files[file] = .skipped } }
                run.onTouched = { Store.touched = $0.isEmpty ? nil : .init(song: song, changes: $0) }
                try run.start()
                problems += AudioCheck.problems(in: apart ?? folder, files: run.finished.filter { !stuckHere.contains($0) },
                                                hasEffects: !wet.isEmpty || parts.values.contains { $0 == .effect || $0 == .shared })
            }
            return problems
        }) { r in
            ProcessInfo.processInfo.endActivity(awake)
            if self.picked[self.mode] == nil { rmdir(folder.path) }        // only works on an empty folder, so when no file was made
            self.question = nil; self.unfinished = Store.touched; self.screen = .done
            if !self.spent.isEmpty { Store.setPace(song, self.each) }
            switch r {
            case .success(let problems): self.problems = problems; self.message = problems.isEmpty ? "All \(self.spent.count) files are ready." : "The files are there, but something looks wrong."
            case .failure(let e): self.message = self.why(e)
            }
            NSApp.activate(ignoringOtherApps: true)
            NSSound(named: "Glass")?.play()
        }
    }

    /// Called from the worker: show a question and wait for a button.
    nonisolated private func wait(_ text: String, _ button: String) -> Bool {
        let done = DispatchSemaphore(value: 0)
        var yes = false
        DispatchQueue.main.async {
            self.answer = { yes = $0; self.question = nil; self.answer = nil; done.signal() }
            self.question = (text, button)
            NSSound(named: "Ping")?.play()
        }
        done.wait()
        return yes
    }
    @Published var started = false       // the folder is picked, so the rest runs by itself
    func reply(_ yes: Bool) { if yes && question?.button == "Picked it" { started = true }; if fileStart != nil { fileStart = Date() }; answer?(yes) }      // time spent on a question isn't bouncing

    private var each: Double { spent.isEmpty ? Store.pace(song) : spent.reduce(0, +) / Double(spent.count) }
    private func timed(_ file: String, _ finished: Bool) {
        files[file] = finished ? .done : .bouncing
        if finished, let t = fileStart { spent.append(Date().timeIntervalSince(t)) }
        fileStart = finished ? nil : Date()
        countDown()
    }
    func countDown() {
        guard screen == .running, question == nil else { return }
        let n = files.values.filter { $0 == .waiting || $0 == .bouncing }.count
        let now = inWords(timeLeft(each: each, files: n, elapsed: fileStart.map { Date().timeIntervalSince($0) } ?? 0))
        if now != left { left = now }
    }
    func stop() { stopPressed.isSet = true; message = "Stopping, then putting your Mixer back…"; reply(false) }

    /// Undo what a run left behind after a crash or a force quit.
    func putBack() {
        guard let u = unfinished else { return }
        busy = true
        work({
            let desk = try LogicDesk()
            defer { desk.close() }
            try desk.open()
            guard desk.song == u.song else { throw Stop(why: "Open \(u.song) in Logic first.") }
            let run = Run(desk: desk, parts: [:], touched: u.changes)
            run.onTouched = { Store.touched = $0.isEmpty ? nil : .init(song: u.song, changes: $0) }
            return run.putBack()
        }) { r in
            self.busy = false; self.unfinished = Store.touched
            switch r {
            case .success(let left): self.message = left.isEmpty ? "Your Mixer is back as it was." : Run.byHand(left)
            case .failure(let e): self.message = self.why(e)
            }
        }
    }
}

/// What the app remembers between runs.
enum Store {
    struct Unfinished: Codable { let song: String, changes: [Run.Touched] }
    private static let d = UserDefaults.standard

    static var mode: Mode {
        get { d.string(forKey: "mode").flatMap(Mode.init) ?? .analysis }
        set { d.set(newValue.rawValue, forKey: "mode") }
    }

    private static func has(_ name: String, _ words: String) -> Bool { name.range(of: "\\b(\(words))\\b", options: [.regularExpression, .caseInsensitive]) != nil }
    /// What you called this strip last time, in any song. New strips are guessed from their name, buses also from their plugins.
    static func part(for s: Strip) -> Part {
        let saved = (d.dictionary(forKey: "parts") as? [String: String])?[s.name].flatMap(Part.init)
        if s.isReturn { return busPart(s, saved: saved, refused: (d.stringArray(forKey: "refused") ?? []).contains(s.name)) }
        if let saved, [.vocal, .other].contains(saved) { return saved }
        return has(s.name, "vocals?|vox|vocoder|bgvs?") ? .vocal : .other
    }
    /// Buses you said No to yourself.
    static func refuse(_ bus: String, _ no: Bool) { d.set((d.stringArray(forKey: "refused") ?? []).filter { $0 != bus } + (no ? [bus] : []), forKey: "refused") }
    /// Stuck mode's file for a strip. Noise and one-off sounds go in `background`, which MixLens never judges.
    static func name(for strip: String) -> String {
        (d.dictionary(forKey: "names") as? [String: String])?[strip] ?? (has(strip, "noise|sfx|foley|ambience|vinyl|crackle") ? "background" : fileName(strip))
    }
    static func remember(_ strip: String, file: String) { d.set((d.dictionary(forKey: "names") ?? [:]).merging([strip: file]) { $1 }, forKey: "names") }
    /// Seconds per file: this song's last run, else the last song's, else what a 3 minute song took.
    static func knowsPace(_ song: String) -> Bool { d.dictionary(forKey: "pace")?[song] != nil }
    static func pace(_ song: String) -> Double { let all = d.dictionary(forKey: "pace") as? [String: Double]; return all?[song] ?? all?[""] ?? 110 }
    static func setPace(_ song: String, _ s: Double) { d.set((d.dictionary(forKey: "pace") ?? [:]).merging([song: s, "": s]) { $1 }, forKey: "pace") }
    static func remember(_ name: String, _ part: Part) {
        var all = d.dictionary(forKey: "parts") as? [String: String] ?? [:]
        all[name] = part.rawValue
        d.set(all, forKey: "parts")
    }
    static var wet: Set<String> {
        get { Set(d.stringArray(forKey: "wet") ?? []) }
        set { d.set(newValue.sorted(), forKey: "wet") }
    }
    static func agreed(_ song: String) -> String? { d.dictionary(forKey: "settings")?[song] as? String }
    static func agree(_ song: String, _ s: String) { d.set((d.dictionary(forKey: "settings") ?? [:]).merging([song: s]) { $1 }, forKey: "settings") }
    static var touched: Unfinished? {
        get { d.data(forKey: "unfinished").flatMap { try? JSONDecoder().decode(Unfinished.self, from: $0) } }
        set { d.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: "unfinished") }
    }
}

struct Main: View {
    @StateObject private var m = Model()
    private let tick = Timer.publish(every: 1, on: .main, in: .common).autoconnect()
    static let what = ["mix": "The whole song, master chain on", "inst": "Everything but the vocal",
                       "vox_dry": "The vocal without reverb and delay", "vox_full": "The vocal with reverb and delay",
                       "vox_wet": "Only the vocal's reverb and delay"]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if !m.allowed { permission } else { switch m.screen { case .setup: setup; case .running, .done: progress } }
        }
        .padding(18)
        .frame(width: 430)
        .onReceive(tick) { _ in m.countDown(); if m.allowed != AXIsProcessTrusted() { m.allowed.toggle() } }
        .onChange(of: m.screen) { _, s in NSApp.windows.first?.level = s == .running ? .floating : .normal }
    }

    private var permission: some View {
        Group {
            Text("One permission first").font(.title2.bold())
            Text("This app bounces by pressing Logic's buttons for you, and macOS needs your OK for that. Press the button, then turn on **MixLens Bouncer** under Accessibility.")
            Button("Ask macOS") { m.askPermission() }.buttonStyle(.borderedProminent)
        }
    }

    @ViewBuilder private var setup: some View {
        Picker("", selection: $m.mode) { Text("Mix analysis").tag(Mode.analysis); Text("Stuck?").tag(Mode.stuck); Text("Both").tag(Mode.both) }
            .pickerStyle(.segmented).labelsHidden().disabled(m.busy)
        Text(m.mode == .analysis ? "Four files for a full mix report." : m.mode == .stuck ? "A file for each part, to find out what's crowding what." : "The four mix files, then one for each part, in one go.").font(.callout).foregroundStyle(.secondary)
        HStack {
            Text(m.song.isEmpty ? "Bounce for MixLens" : m.song).font(.title2.bold()).lineLimit(1)
            Spacer()
            if m.busy { ProgressView().controlSize(.small) }
            if !m.strips.isEmpty { Button("Read again") { m.readMixer() }.disabled(m.busy) }
        }
        if m.unfinished != nil {
            HStack {
                Text("The last run was cut off, so some mutes, solos or plugins may still be changed.").font(.callout).fixedSize(horizontal: false, vertical: true)
                Button("Put them back") { m.putBack() }.disabled(m.busy)
            }.padding(10).background(.orange.opacity(0.15), in: RoundedRectangle(cornerRadius: 8))
        }
        if m.strips.isEmpty {
            Text("Open your song in Logic, then let the app read its Mixer. This only looks, it doesn't change your mix.")
                .fixedSize(horizontal: false, vertical: true)
            Button(m.busy ? "Reading…" : "Read my Mixer") { m.readMixer() }.buttonStyle(.borderedProminent).disabled(m.busy)
        } else {
            List {
                if m.mode != .stuck { vocalSection }
                if m.mode != .analysis { nameSection }
                if m.mode == .stuck || !m.vocals.isEmpty { reverbSection }
            }.frame(height: 330)
            if m.mode == .both { note("The Stuck files get their own folder, next to the one below. Two parts with the same name share a file, and noise and one-off sounds go in “background”.") }
            else { note(m.mode == .stuck ? "Two parts with the same name share a file. Noise and one-off sounds go in “background”. Reverb and delay buses are off in every file except “full”."
                 : m.planned.contains("vox_wet") ? "vox_dry is the vocal without reverb and delay, vox_wet is only the reverb and delay."
                 : "Reverb and delay are off in vox_dry and on in vox_full. Is there some on a track inside the stack? Open the stack in Logic, then press Read again. If the vocal has a chorus, doubler or vocoder, put the reverb on a bus instead, or MixLens will hear too much of it.") }
            if let s = m.heard.first(where: { $0.output == "No Output" && !$0.sends.isEmpty }) {
                Label("\(s.name) is set to No Output in Logic, so only its sends will be heard, in every file. If you did that to bounce the reverb alone, set it back to Stereo Out and press Read again.", systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Text("Save in").foregroundStyle(.secondary)
                Text(m.folder.map { "\($0.deletingLastPathComponent().lastPathComponent) › \($0.lastPathComponent)" } ?? "no folder yet").lineLimit(1).truncationMode(.middle).help(m.folder?.path ?? "")
                Spacer()
                Button("Choose…", action: pickFolder)
            }
            HStack {
                Text(m.missing ?? m.estimate).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                Spacer()
                Button("Start") { m.start() }.buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction).disabled(m.missing != nil || m.busy)
            }
        }
        if !m.message.isEmpty { Text(m.message).font(.callout).textSelection(.enabled).fixedSize(horizontal: false, vertical: true) }
    }

    private var vocalSection: some View {
        Section("Which is your vocal?") {
            ForEach(m.choices) { s in
                Toggle(s.name, isOn: Binding(get: { m.parts[s.id] == .vocal }, set: { m.parts[s.id] = $0 ? .vocal : .other }))
            }
            Toggle("Show loose tracks too", isOn: $m.showLoose).font(.caption).foregroundStyle(.secondary)
        }
    }
    private var nameSection: some View {
        Section("What should each file be called?") {
            // The same tracks are listed under "vocal", and rows with one id in a List show each other's contents.
            ForEach(sounds(m.strips), id: \.fileRow) { s in
                HStack {
                    Text(s.name).lineLimit(1).truncationMode(.middle)
                    Spacer()
                    TextField("file name", text: Binding(get: { m.names[s.id] ?? "" }, set: { m.names[s.id] = $0 })).textFieldStyle(.roundedBorder).frame(width: 150)
                }
            }
        }
    }
    private var reverbSection: some View {
        Section("Which of these are reverb or delay?") {
            ForEach(m.returns) { s in
                if m.mode == .stuck {
                    Toggle("\(s.name) (\(s.bus))", isOn: Binding(get: { (m.parts[s.id] ?? .other) != .other }, set: { m.setBus(s, $0 ? .shared : .other) }))
                } else {
                    Picker("\(s.name) (\(s.bus))", selection: Binding(get: { m.parts[s.id] ?? .other }, set: { m.setBus(s, $0) })) {
                        Text("No").tag(Part.other)
                        Text("Yes, only for the vocal").tag(Part.effect)
                        Text("Yes, shared").tag(Part.shared)
                    }
                }
            }
            if m.mode != .stuck {
                ForEach(m.plugins) { p in
                    Toggle(isOn: Binding(get: { m.wet.contains(p.id) }, set: { m.tick(p, $0) })) {
                        Text(p.name) + Text("  on \(p.strip)").foregroundStyle(.secondary)
                    }
                }
                if m.returns(.analysis).contains(where: { !m.path.contains($0) }) { note("Your vocal stack is closed, so the app can't see which buses the tracks inside it use. Every bus is listed.") }
            }
            if m.returns.isEmpty && (m.mode == .stuck || m.plugins.isEmpty) { Text("No reverb or delay buses found.").foregroundStyle(.secondary) }
        }
    }
    private func note(_ s: String) -> some View { Text(s).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true) }

    /// What's in a file, for the progress list.
    private func about(_ f: String) -> String {
        if let what = Self.what[f] { return what }
        if f == "dry" || f == "full" { return "Everything, reverb and delay \(f == "dry" ? "off" : "on")" }
        return m.files[f] == .skipped ? "Muted in Logic, so skipped" : m.groups.first { $0.name == f }?.strips.map(\.name).joined(separator: ", ") ?? ""
    }

    @ViewBuilder private var progress: some View {
        Text(m.screen == .running ? "Bouncing \(m.song)" : m.message).font(m.message.count > 60 && m.screen == .done ? .body : .title3.bold()).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
        ScrollView { VStack(alignment: .leading, spacing: 10) { ForEach(m.order, id: \.self) { f in
            HStack(spacing: 10) {
                switch m.files[f] ?? .waiting {
                case .waiting: Image(systemName: "circle").foregroundStyle(.secondary).frame(width: 18)
                case .bouncing where m.screen == .running: ProgressView().controlSize(.small).frame(width: 18)
                case .bouncing: Image(systemName: "xmark.circle.fill").foregroundStyle(.red).frame(width: 18)
                case .done: Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).frame(width: 18)
                case .skipped: Image(systemName: "minus.circle").foregroundStyle(.secondary).frame(width: 18)
                }
                Text(f).fontWeight(.medium).lineLimit(1)
                Text(about(f)).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                Spacer(minLength: 0)
            }.frame(height: 18)
        } } }.frame(height: min(CGFloat(m.order.count) * 28, 370))
        if m.screen == .running {
            if let q = m.question {
                VStack(alignment: .leading) {
                    Text(q.text).fixedSize(horizontal: false, vertical: true)
                    Button(q.button) { m.reply(true) }.buttonStyle(.borderedProminent)
                }.padding(10).background(.orange.opacity(0.15), in: RoundedRectangle(cornerRadius: 8))
            } else { Text(!m.message.isEmpty ? m.message : m.started ? "\(m.left.prefix(1).uppercased() + m.left.dropFirst()) left. Leave the mouse and keyboard alone until it's done."
                : "Logic's bounce windows will open by themselves. Don't press anything in them: wait until this app asks you to pick the folder.").fixedSize(horizontal: false, vertical: true).font(.callout).foregroundStyle(.secondary) }
            Button("Stop") { m.stop() }
        } else {
            ForEach(m.problems, id: \.self) { Label($0, systemImage: "exclamationmark.triangle").font(.callout) }
            if m.mode != .analysis, m.problems.isEmpty, m.order.allSatisfy({ [.done, .skipped].contains(m.files[$0]) }) { note("Next: open the Stuck? page in MixLens and pick “\((m.aside ?? m.folder)?.lastPathComponent ?? "this folder")”.") }
            HStack {
                Button("Show the files") { [m.folder, m.aside].compactMap { $0 }.filter { FileManager.default.fileExists(atPath: $0.path) }.forEach { NSWorkspace.shared.open($0) } }.disabled(!m.order.contains { m.files[$0] == .done })
                Button("Back") { m.message = ""; m.suggestFolder(); m.screen = .setup }
            }
        }
    }

    private func pickFolder() {
        let p = NSOpenPanel()
        p.canChooseDirectories = true; p.canChooseFiles = false; p.canCreateDirectories = true
        p.directoryURL = m.folder?.deletingLastPathComponent()
        p.message = "Pick or make an empty folder for the files."
        if p.runModal() == .OK, let u = p.url { m.pick(u) }
    }
}

final class Delegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ a: NSApplication) -> Bool { true }
}

struct BouncerApp: App {
    @NSApplicationDelegateAdaptor private var delegate: Delegate
    var body: some Scene { Window("MixLens Bouncer", id: "main") { Main() }.windowResizability(.contentSize) }
}

@main enum Entry {
    static func main() {
        if CommandLine.arguments.contains("--self-test") { exit(selfTest() ? 0 : 1) }
        if let i = CommandLine.arguments.firstIndex(of: "--look"), i + 1 < CommandLine.arguments.count {
            let report = Result { () -> String in let d = try LogicDesk(); defer { d.close() }; try d.open(); return d.look() }
            try? ((try? report.get()) ?? "\(report)").write(toFile: CommandLine.arguments[i + 1], atomically: true, encoding: .utf8)
            exit(0)
        }
        BouncerApp.main()
    }
}
