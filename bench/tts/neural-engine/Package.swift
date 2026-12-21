// swift-tools-version:5.10
import PackageDescription
let package = Package(name: "kb", platforms: [.macOS(.v14)],
  dependencies: [.package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.7")],
  targets: [.executableTarget(name: "kb", dependencies: [.product(name: "FluidAudio", package: "FluidAudio")])])
