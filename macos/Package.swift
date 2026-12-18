// swift-tools-version:5.10
// Native macOS shell for Read Paper. Build the .app with ./build.sh (not `swift run`):
// notifications, the Dock icon, and file associations need a real app bundle.
import PackageDescription

let package = Package(
    name: "ReadPaper",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(
            name: "ReadPaper",
            path: "Sources/ReadPaper"
        ),
    ]
)
