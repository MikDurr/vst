// Logic's real Mixer and bounce windows, read and pressed through Accessibility. Built against Logic 13.0.
//
// Logic reports the wrong state for buttons that are scrolled out of view, so each one is scrolled into view
// before it is read or pressed.
import AppKit
import ApplicationServices

final class LogicDesk: Desk {
    static let bundleID = "com.apple.logic10"
    private(set) var strips: [Strip] = []
    private(set) var song = ""
    /// Shows a question and waits for the answer: true to carry on, false to stop.
    var ask: (_ question: String, _ button: String) -> Bool = { _, _ in false }
    /// The bounce settings already agreed for this song, and where to save newly agreed ones.
    var agreed: String?
    var onAgreed: (String) -> Void = { _ in }
    var folder = URL(fileURLWithPath: NSHomeDirectory())

    private let logic: NSRunningApplication, app: AXUIElement
    private var inFolder = false            // Logic's save window has been sent to the folder; it stays there
    private var mixer: AXUIElement!, restoreMixer: () -> Void = {}

    init() throws {
        guard let l = NSRunningApplication.runningApplications(withBundleIdentifier: Self.bundleID).first else { throw Stop(why: "Open your song in Logic first.") }
        logic = l
        app = AXUIElementCreateApplication(l.processIdentifier)
        AXUIElementSetMessagingTimeout(AXUIElementCreateSystemWide(), 3)
    }

    /// Logic's windows, or nil while it's too busy to answer. Tooltips count as windows to macOS, but have no title or contents.
    private func windows() -> [AXUIElement]? { (attr(app, kAXWindowsAttribute) as? [AXUIElement])?.filter { !title($0).isEmpty || !children($0).isEmpty } }

    /// Where a song's project is saved, or nil if it never was.
    func project(of song: String) -> URL? {
        (windows() ?? []).filter { title($0).hasPrefix(song + " - ") }.lazy.compactMap { URL(string: text($0, kAXDocumentAttribute)) }.first { $0.isFileURL && $0.pathExtension == "logicx" }
    }

    // MARK: the Mixer

    /// Open the Mixer as big as the screen allows, in Tracks view: closed stacks, loose tracks and the buses they feed.
    func open() throws {
        // A message box in Logic blocks every button behind it.
        if let box = windows()?.first(where: { isTrue($0, kAXModalAttribute) }) {
            let says = find(box) { role($0) == "AXStaticText" }.map(value).first { !$0.isEmpty }
            throw Stop(why: "Logic has a message open\(says.map { ": “\($0)”" } ?? ".") Answer it there, then try again.")
        }
        func theMixer() -> AXUIElement? { windows()?.first { title($0).contains(" - Mixer") } }
        let wasOpen = theMixer() != nil
        if !wasOpen, let bar = attr(app, kAXMenuBarAttribute),
           let item = find(bar as! AXUIElement, depth: 4, { title($0) == "Open Mixer" }).first { press(item) }
        guard let m = try? wait("the Mixer", 8, theMixer) else {
            if stopPressed.isSet { throw Stop(why: "Stopped.") }
            throw Stop(why: "Couldn't open Logic's Mixer. Open your song, choose Window > Open Mixer, and try again.")
        }
        mixer = m
        let small = isTrue(m, kAXMinimizedAttribute), was = frame(m)
        let views = ["Single", "Tracks", "All"].compactMap { find(m, "AXRadioButton", $0) }, view = views.first { value($0) == "1" }
        func minimize(_ on: Bool) { AXUIElementSetAttributeValue(m, kAXMinimizedAttribute as CFString, on as CFBoolean) }
        restoreMixer = { if let view { press(view) }; place(m, was); if small { minimize(true) }
            if !wasOpen, let x = attr(m, kAXCloseButtonAttribute) { press(x as! AXUIElement) } }
        if small { minimize(false); _ = try wait("the Mixer to come out of the Dock", 5) { isTrue(m, kAXMinimizedAttribute) ? nil : true }; usleep(700_000) }
        if let screen = NSScreen.screens.first {
            let v = screen.visibleFrame
            place(m, CGRect(x: v.minX, y: screen.frame.height - v.maxY, width: v.width, height: v.height))
        }
        toFront()
        if let tracks = views.first(where: { title($0) == "Tracks" || label($0) == "Tracks" }), value(tracks) != "1" { press(tracks); usleep(600_000) }
        song = title(m).components(separatedBy: " - Mixer").first ?? ""
        strips = try items().indices.map(read)
        guard strips.contains(where: \.isOutput) else { throw Stop(why: "Couldn't find Stereo Out in the Mixer.") }
    }
    private func read(_ i: Int) throws -> Strip {
        // Logic only fills in a strip's slots while it's in view.
        try reveal("strip \(i + 1)") { let all = self.items(); return i < all.count ? find(all[i], "AXButton", "mute") : nil }
        let e = items()[i], all = find(e, depth: 4) { role($0) == "AXButton" }
        func slot(_ kind: String) -> String { all.first { text($0, kAXHelpAttribute).hasPrefix(kind + " slot") }.map(label) ?? "" }
        let input = slot("Input")
        return Strip(id: i, name: name(e), canMute: !buttons(e, .mute).isEmpty, canSolo: !buttons(e, .solo).isEmpty,
                     isOutput: !buttons(e, .bounce).isEmpty, isStack: all.contains { label($0) == "track stack" },
                     plugins: slots(e, plugins: true).map { label($0).trimmingCharacters(in: .whitespaces) }, sends: slots(e, plugins: false).map(label),
                     bus: input.hasPrefix("Bus ") ? input : "", output: slot("Output"))
    }
    /// Filled plugin or send slots. Both have a bypass button; only a plugin can be opened.
    private func slots(_ strip: AXUIElement, plugins: Bool) -> [AXUIElement] {
        find(strip, depth: 3) { g in
            guard role(g) == "AXGroup" else { return false }
            let names = children(g).map(label)
            return names.contains("bypass") && names.contains("open") == plugins
        }
    }
    /// Put the Mixer window back to the size, place and view it had.
    func close() { restoreMixer(); restoreMixer = {} }

    private func toFront() {
        logic.activate()
        AXUIElementSetAttributeValue(app, kAXFrontmostAttribute as CFString, kCFBooleanTrue)
        AXUIElementPerformAction(mixer, kAXRaiseAction as CFString)
        usleep(300_000)
    }

    /// The channel strips, left to right, without reading what's inside them.
    private func items() -> [AXUIElement] {
        func walk(_ e: AXUIElement, _ depth: Int) -> [AXUIElement] {
            children(e).flatMap { role($0) == "AXLayoutItem" ? [$0] : depth > 0 ? walk($0, depth - 1) : [] }
        }
        return walk(mixer, 5)
    }
    private func name(_ strip: AXUIElement) -> String { find(strip, depth: 3) { role($0) == "AXTextField" && label($0) == "name" }.first.map(value) ?? "" }
    private func buttons(_ strip: AXUIElement, _ kind: Kind) -> [AXUIElement] {
        kind == .bypass ? slots(strip, plugins: true).flatMap { children($0).filter { label($0) == "bypass" } }
            : find(strip, depth: 4) { label($0) == kind.rawValue && role($0) == "AXButton" }
    }

    /// Looked up fresh each time, as Logic may rebuild strips while scrolling.
    private func element(_ c: Control) throws -> AXUIElement {
        let all = items()
        guard c.strip < all.count, name(all[c.strip]) == c.stripName else { throw Stop(why: "The Mixer changed while this was running, so it stopped.") }
        let found = buttons(all[c.strip], c.kind)
        guard c.nth < found.count else { throw Stop(why: "Couldn't find \(c.what).") }
        return found[c.nth]
    }

    private func shown(_ c: Control) throws -> AXUIElement { try reveal(c.what) { try self.element(c) } }

    /// Scroll until what Logic has at the button's centre is the button itself.
    @discardableResult private func reveal(_ what: String, _ get: () throws -> AXUIElement?) throws -> AXUIElement {
        var flip = 1.0, last = Double.infinity, seen = ""
        if !logic.isActive { toFront() }
        for _ in 0..<80 {
            if stopPressed.isSet { throw Stop(why: "Stopped.") }
            guard let e = try get() else { throw Stop(why: "Couldn't find \(what).") }
            let f = frame(e), w = frame(mixer)
            var hit: AXUIElement?
            AXUIElementCopyElementAtPosition(app, Float(f.midX), Float(f.midY), &hit)
            if let hit, CFEqual(hit, e) || (role(hit) == role(e) && label(hit) == label(e) && frame(hit) == f) { return e }
            let view = CGRect(x: w.minX + 100, y: w.minY + 85, width: w.width - 120, height: w.height - 100)
            let dx = f.midX < view.minX ? view.minX - f.midX : f.midX > view.maxX ? view.maxX - f.midX : 0
            let dy = f.midY < view.minY ? view.minY - f.midY : f.midY > view.maxY ? view.maxY - f.midY : 0
            seen = "button at \(f), Mixer at \(w), \(hit.map { role($0) + " " + label($0) } ?? "nothing") found there"
            if dx == 0 && dy == 0 { toFront(); continue }      // in range but covered by another Logic window
            let far = abs(dx) + abs(dy)
            if far > last + 1 { flip = -flip }
            last = far
            let step = { (d: Double) in Int32(max(-200, min(200, d * 1.1 + (d == 0 ? 0 : d > 0 ? 8 : -8))) * flip) }
            let wheel = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2, wheel1: step(dy), wheel2: step(dx), wheel3: 0)
            wheel?.location = CGPoint(x: view.midX, y: view.midY)
            wheel?.post(tap: .cghidEventTap)
            usleep(60_000)
        }
        throw Stop(why: "Couldn't bring \(what) into view in the Mixer.\n(For fixing this: \(seen))")
    }

    func isOn(_ c: Control) throws -> Bool { ["1", "on", "true"].contains(value(try shown(c)).lowercased()) }
    func toggle(_ c: Control) throws { press(try shown(c)) }

    /// `--look`: what the app sees, for fixing it when Logic changes. Only reads.
    func look() -> String {
        (["song: \(song)"] + strips.map { s in
            let on = [Kind.mute, .solo].filter { (try? isOn(s.control($0))) == true }.map(\.rawValue)
                + s.plugins.indices.filter { (try? isOn(s.control(.bypass, $0))) == true }.map { "\(s.plugins[$0]) bypassed" }
            return "\(s.id) \(s.name): \(s.isStack ? "stack" : s.isOutput ? "output" : s.isReturn ? "return" : "track"), \(s.bus) > \(s.output), sends \(s.sends), plugins \(s.plugins), on now \(on)"
        }).joined(separator: "\n")
    }

    // MARK: one bounce

    private func panel(_ button: String) -> AXUIElement? { windows()?.first { title($0).hasPrefix("Bounce") && find($0, "AXButton", button) != nil } }
    private func click(_ window: AXUIElement, _ button: String) { if let b = find(window, "AXButton", button) { press(b) } }
    private func values(_ window: AXUIElement, _ r: String) -> [String] { find(window) { role($0) == r }.map(value) }

    /// Bounce what's playing now to `file`.wav in the folder, and wait until it's really there.
    func bounce(_ file: String) throws {
        let before = try wait("Logic", 30, windows), wav = folder.appendingPathComponent(file + ".wav")
        guard let output = strips.first(where: \.isOutput) else { throw Stop(why: "Couldn't find Stereo Out in the Mixer.") }
        guard !FileManager.default.fileExists(atPath: wav.path) else { throw Stop(why: "\(file).wav is already in that folder. Nothing was replaced.") }
        try toggle(output.control(.bounce))
        guard let options = try? wait("Logic's bounce window", 15, { panel("OK") }) else {
            let stopped = stopPressed.isSet
            cancelBounce(before)        // someone may have clicked through it, so Logic can be asking for a file name or bouncing
            throw Stop(why: stopped ? "Stopped." : "Logic's bounce window didn't show up, or it was clicked before the app got to it. If you pressed OK or Bounce in Logic yourself, delete the file that made. Then start again, and don't press anything in Logic until the app asks you to pick the folder.")
        }
        do { try agree(options) } catch { click(options, "Cancel"); throw error }
        click(options, "OK")

        let save = try wait("Logic's save window", 15) { panel("Bounce") }
        do { try choose(file, save) } catch { click(save, "Cancel"); throw error }
        click(save, "Bounce")

        // Done once the file is there and has stopped growing, and only the windows from before are left.
        var size = -1, calm = 0, quiet = 0, taken = false
        do { _ = try wait("the bounce to finish", 3600) { () -> Bool? in
            taken = panel("Replace") != nil
            if taken { return true }
            let idle = isIdle(before)
            let bytes = ((try? FileManager.default.attributesOfItem(atPath: wav.path))?[.size] as? Int) ?? 0
            calm = idle && bytes > 100 && bytes == size ? calm + 1 : 0
            quiet = idle && bytes == 0 ? quiet + 1 : 0
            size = bytes
            return calm >= 15 || quiet >= 100 ? true : nil
        } } catch { cancelBounce(before); throw error }
        if taken { cancelBounce(before); throw Stop(why: "Logic says \(file).wav already exists. Nothing was replaced.") }
        if size == 0 { throw Stop(why: "Logic finished, but \(file).wav isn't in \(folder.lastPathComponent).") }
    }

    /// Only the windows from before are open, and none of them is asking something.
    private func isIdle(_ before: [AXUIElement]) -> Bool {
        windows()?.allSatisfy { w in before.contains { CFEqual($0, w) } && !children(w).contains { role($0) == "AXSheet" } } ?? false
    }
    /// Cancel whatever bounce window is open, innermost first, and wait for Logic to be free so the Mixer can be put back.
    private func cancelBounce(_ before: [AXUIElement]) {
        for _ in 0..<600 where !isIdle(before) {
            let all = windows() ?? [], new = all.filter { w in !before.contains { CFEqual($0, w) } }
            for w in new + all.flatMap({ children($0).filter { role($0) == "AXSheet" } }) {
                find(w) { role($0) == "AXButton" && label($0) == "Cancel" }.reversed().forEach { press($0) }
            }
            sleep(1)
        }
    }

    /// Check Logic's bounce settings. You're asked once per song; later bounces must match what you agreed to.
    private func agree(_ window: AXUIElement) throws {
        func settings() -> String { ["AXCheckBox", "AXPopUpButton", "AXSlider"].map { values(window, $0).joined(separator: ",") }.joined(separator: "|") }
        // Logic greys the format out when its sound device has one channel, and then every file would be mono.
        if find(window, { role($0) == "AXPopUpButton" && value($0) == "Split" && !isTrue($0, kAXEnabledAttribute) }).first != nil {
            throw Stop(why: "Logic would bounce in mono, because the sound device it's using has only one channel. Bluetooth headphones do that while their microphone is on. In System Settings > Sound > Input, pick another microphone, or unplug or switch off the headphones. Then try again.")
        }
        while settings() != agreed {
            let ticked = find(window) { role($0) == "AXCheckBox" }.enumerated().filter { value($0.element) == "1" }.map { label($0.element) }
            let wrong = Self.problems(ticked: ticked, menus: values(window, "AXPopUpButton"))
            let question = wrong.isEmpty ? Self.length(values(window, "AXStaticText"))
                : "In Logic's bounce window, please \(wrong.joined(separator: ", and ")). Then carry on here."
            guard ask(question, wrong.isEmpty ? "Looks right" : "Done, carry on") else { throw Stop(why: "Stopped.") }
            if wrong.isEmpty { agreed = settings(); onAgreed(agreed!) }
        }
    }
    /// What has to change in the bounce window, as instructions.
    static func problems(ticked: [String], menus: [String]) -> [String] {
        let menus = menus.map { $0.lowercased() }
        var out: [String] = []
        if !ticked.contains("Uncompressed") { out.append("tick Uncompressed") }
        for extra in ticked where ["MP3", "M4A", "Burn", "Surround", "Add to"].contains(where: extra.hasPrefix) { out.append("untick \(extra)") }
        if !menus.contains(where: { $0.hasPrefix("wav") }) { out.append("set File Type to WAVE") }
        if !menus.contains("interleaved") { out.append("set Format to Interleaved") }
        if !menus.contains("off") { out.append("set Normalize to Off") }
        return out
    }
    /// Asks about the length, as Logic writes it: "Requires 46.9 MB of free disk space  (Time 2:55)".
    static func length(_ texts: [String]) -> String {
        let time = texts.lazy.compactMap { $0.firstMatch(of: #/\(Time ([\d:]+)\)/#)?.1 }.first
        return "\(time.map { "Logic will bounce \($0) of music." } ?? "Check Start and End in Logic's bounce window.") Is that the whole song? If not, change Start or End there first."
    }

    /// Fill in the save window. You pick the folder for the first file, as only you can be sure which "v1" is meant;
    /// Logic stays there for the rest.
    private func choose(_ file: String, _ save: AXUIElement) throws {
        func isThere() -> Bool { values(save, "AXPopUpButton").contains(folder.lastPathComponent) }
        while !inFolder || !isThere() {
            guard ask("In Logic's save window, pick the folder “\(folder.lastPathComponent)” (in “\(folder.deletingLastPathComponent().lastPathComponent)”). Don't press Bounce there. Carry on here, then you can walk away.", "Picked it")
            else { throw Stop(why: "Stopped.") }
            inFolder = true
        }
        guard let field = find(save, { role($0) == "AXTextField" && text($0, "AXIdentifier") == "saveAsNameTextField" }).first,
              AXUIElementSetAttributeValue(field, kAXValueAttribute as CFString, file as CFString) == .success, value(field).hasPrefix(file)
        else { throw Stop(why: "Couldn't type the file name in Logic's save window.") }
    }
}
