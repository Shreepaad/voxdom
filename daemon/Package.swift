// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "Voxdom",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "voxdomd", targets: ["voxdomd"]),
        .executable(name: "voxdom-ax", targets: ["voxdom-ax"]),
    ],
    dependencies: [
        // Parakeet speech-to-text on the Neural Engine (Apache-2.0). Pinned: update on purpose.
        .package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.7"),
    ],
    targets: [
        .target(name: "VoxdomKit", dependencies: [.product(name: "FluidAudio", package: "FluidAudio")]),
        .executableTarget(name: "voxdomd", dependencies: ["VoxdomKit"]),
        .executableTarget(name: "voxdom-ax", dependencies: ["VoxdomKit"]),
        .testTarget(name: "VoxdomKitTests", dependencies: ["VoxdomKit"]),
    ]
)
