// Listens to the finished files, so a bounce that went wrong is caught here and not in MixLens.
import AVFoundation

enum AudioCheck {
    /// Plain-word problems: silent files, and two files with the same audio.
    static func problems(in folder: URL, files: [String], hasEffects: Bool) -> [String] {
        let sounds = files.map { ($0, folder.appendingPathComponent($0 + ".wav")) }
        let peaks = sounds.map { peak($0.1) ?? 0 }
        var out = zip(sounds, peaks).filter { $0.1 < 0.0001 }.map(\.0).map {
            $0.0 == "vox_dry" && hasEffects ? "vox_dry is silent. The vocal itself probably runs through one of the buses you picked, so don't pick that one."
                : $0.0 == "vox_wet" ? "vox_wet is silent. Check that the vocal really sends to the reverb and delay buses you picked, and that they aren't muted in Logic." : "\($0.0) is silent."
        }
        for (i, a) in sounds.enumerated() {
            // Copies peak at the same level, which saves reading most pairs in full.
            for (j, b) in sounds.enumerated().dropFirst(i + 1) where abs(peaks[i] - peaks[j]) <= 0.01 * max(peaks[i], peaks[j]) && same(a.1, b.1) {
                let pair = Set([a.0, b.0])
                if pair == ["vox_dry", "vox_full"] || pair == ["dry", "full"] {
                    if hasEffects { out.append("\(a.0) and \(b.0) sound the same, so the reverb and delay you picked didn't come through.") }
                } else { out.append("\(a.0) and \(b.0) have the same audio, so a mute or solo didn't work.") }
            }
        }
        return out
    }

    /// Read a file a second at a time; `use` returns false to stop early.
    private static func read(_ urls: [URL], _ use: ([AVAudioPCMBuffer]) -> Bool) -> Bool {
        let files = urls.compactMap { try? AVAudioFile(forReading: $0) }
        guard files.count == urls.count else { return false }
        while true {
            let parts = files.compactMap { f -> AVAudioPCMBuffer? in
                guard f.framePosition < f.length, let b = AVAudioPCMBuffer(pcmFormat: f.processingFormat, frameCapacity: 48_000) else { return nil }
                return (try? f.read(into: b)) != nil && b.frameLength > 0 ? b : nil
            }
            if parts.count < files.count || !use(parts) { return true }
        }
    }
    private static func samples(_ b: AVAudioPCMBuffer) -> UnsafeBufferPointer<Float> { UnsafeBufferPointer(start: b.floatChannelData![0], count: Int(b.frameLength)) }

    static func peak(_ url: URL) -> Float? {
        var top: Float = 0
        return read([url]) { b in top = samples(b[0]).reduce(top) { max($0, abs($1)) }; return true } ? top : nil
    }

    /// Whether two files hold the same audio: what's left after subtracting is 60 dB down or more.
    static func same(_ a: URL, _ b: URL) -> Bool {
        var left = 0.0, all = 0.0
        let ok = read([a, b]) { p in
            for (x, y) in zip(samples(p[0]), samples(p[1])) { left += Double((x - y) * (x - y)); all += Double(x * x) }
            return true
        }
        return ok && all > 0 && left < all * 1e-6
    }
}
