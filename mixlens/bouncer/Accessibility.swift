// Small helpers for reading and pressing another app's controls through macOS Accessibility.
import AppKit
import ApplicationServices

struct Stop: Error { let why: String }

/// Set from the Stop button, checked by everything that waits.
final class Flag {
    private let lock = NSLock()
    private var on = false
    var isSet: Bool {
        get { lock.withLock { on } }
        set { lock.withLock { on = newValue } }
    }
}
let stopPressed = Flag()

func attr(_ e: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(e, name as CFString, &v) == .success ? v : nil
}
func text(_ e: AXUIElement, _ name: String) -> String { (attr(e, name) as? String) ?? "" }
func role(_ e: AXUIElement) -> String { text(e, kAXRoleAttribute) }
func title(_ e: AXUIElement) -> String { text(e, kAXTitleAttribute) }
func value(_ e: AXUIElement) -> String { attr(e, kAXValueAttribute).map { "\($0)" } ?? "" }
func label(_ e: AXUIElement) -> String { let d = text(e, kAXDescriptionAttribute); return d.isEmpty ? title(e) : d }
func children(_ e: AXUIElement) -> [AXUIElement] { (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func isTrue(_ e: AXUIElement, _ name: String) -> Bool { (attr(e, name) as? NSNumber)?.boolValue ?? false }

/// Press a control. The result is ignored: a button that opens a dialog reports a timeout though it worked.
func press(_ e: AXUIElement) { _ = AXUIElementPerformAction(e, kAXPressAction as CFString) }

/// Every element under `e`, outermost first, that passes `test`.
func find(_ e: AXUIElement, depth: Int = 12, _ test: (AXUIElement) -> Bool) -> [AXUIElement] {
    depth == 0 ? [] : children(e).flatMap { (test($0) ? [$0] : []) + find($0, depth: depth - 1, test) }
}
func find(_ e: AXUIElement, _ r: String, _ name: String) -> AXUIElement? {
    find(e) { role($0) == r && (label($0) == name || title($0) == name) }.first
}

func frame(_ e: AXUIElement) -> CGRect {
    var p = CGPoint.zero, s = CGSize.zero
    if let v = attr(e, kAXPositionAttribute) { AXValueGetValue(v as! AXValue, .cgPoint, &p) }
    if let v = attr(e, kAXSizeAttribute) { AXValueGetValue(v as! AXValue, .cgSize, &s) }
    return CGRect(origin: p, size: s)
}
func place(_ w: AXUIElement, _ r: CGRect) {
    var p = r.origin, s = r.size
    AXUIElementSetAttributeValue(w, kAXPositionAttribute as CFString, AXValueCreate(.cgPoint, &p)!)
    AXUIElementSetAttributeValue(w, kAXSizeAttribute as CFString, AXValueCreate(.cgSize, &s)!)
}

/// Poll until `get` gives something, or the time runs out, or Stop is pressed.
func wait<T>(_ what: String, _ seconds: Double, _ get: () -> T?) throws -> T {
    let end = Date().addingTimeInterval(seconds)
    repeat {
        if stopPressed.isSet { throw Stop(why: "Stopped.") }
        if let v = get() { return v }
        usleep(100_000)
    } while Date() < end
    throw Stop(why: "Gave up waiting for \(what).")
}
