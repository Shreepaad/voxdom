// swift-tools-version:5.10
import PackageDescription
let package = Package(name: "fb", platforms: [.macOS(.v14)],
  dependencies: [.package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.8")],
  targets: [.executableTarget(name: "fb", dependencies: [.product(name: "FluidAudio", package: "FluidAudio")])])
