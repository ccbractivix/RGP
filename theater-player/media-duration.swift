import AVFoundation
import Foundation

@main
struct MediaDuration {
    static func main() async {
        guard CommandLine.arguments.count == 2 else {
            fputs("Usage: media-duration FILE\n", stderr)
            exit(2)
        }

        let url = URL(fileURLWithPath: CommandLine.arguments[1])
        do {
            let duration = try await AVURLAsset(url: url).load(.duration).seconds
            guard duration.isFinite, duration > 0 else {
                fputs("Media duration is invalid\n", stderr)
                exit(1)
            }
            print(duration)
        } catch {
            fputs("Could not read media duration: \(error.localizedDescription)\n", stderr)
            exit(1)
        }
    }
}
