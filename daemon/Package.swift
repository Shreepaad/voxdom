// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "Voxdom",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "voxdomd", targets: ["voxdomd"]),
        .executable(name: "voxdom-ax", targets: ["voxdom-ax"]),
    ],
    targets: [
        .target(name: "VoxdomKit"),
        .executableTarget(name: "voxdomd", dependencies: ["VoxdomKit"]),
        .executableTarget(name: "voxdom-ax", dependencies: ["VoxdomKit"]),
        .testTarget(name: "VoxdomKitTests", dependencies: ["VoxdomKit"]),
    ]
)
