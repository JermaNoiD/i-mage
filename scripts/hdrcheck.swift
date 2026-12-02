// Ask Core Image (the macOS decoder Safari and Preview use) to expand each gain-map JPEG to HDR, and
// report the brightest value with and without HDR. Max > 1.0 with HDR means the gain map was found and applied.
import CoreImage
import Foundation

let ctx = CIContext(options: [.workingColorSpace: CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3)!,
                              .workingFormat: CIFormat.RGBAf])

func stats(_ image: CIImage) -> (Float, Float) {
    let ext = image.extent
    let maxF = CIFilter(name: "CIAreaMaximum", parameters: [kCIInputImageKey: image, kCIInputExtentKey: CIVector(cgRect: ext)])!
    let avgF = CIFilter(name: "CIAreaAverage", parameters: [kCIInputImageKey: image, kCIInputExtentKey: CIVector(cgRect: ext)])!
    var px = [Float](repeating: 0, count: 4)
    var av = [Float](repeating: 0, count: 4)
    ctx.render(maxF.outputImage!, toBitmap: &px, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1),
               format: .RGBAf, colorSpace: CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3))
    ctx.render(avgF.outputImage!, toBitmap: &av, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1),
               format: .RGBAf, colorSpace: CGColorSpace(name: CGColorSpace.extendedLinearDisplayP3))
    return (max(px[0], px[1], px[2]), (av[0] + av[1] + av[2]) / 3)
}

for path in CommandLine.arguments.dropFirst() {
    let url = URL(fileURLWithPath: path)
    guard let sdr = CIImage(contentsOf: url) else { print("\(path): cannot read"); continue }
    let hdr = CIImage(contentsOf: url, options: [.expandToHDR: true]) ?? sdr
    let (sMax, sAvg) = stats(sdr)
    let (hMax, hAvg) = stats(hdr)
    let size = "\(Int(sdr.extent.width))x\(Int(sdr.extent.height))"
    print(String(format: "%@  %@  SDR max %.2f avg %.4f | HDR max %.2f avg %.4f  -> %@", (path as NSString).lastPathComponent,
                 size, sMax, sAvg, hMax, hAvg, hMax > sMax * 1.5 ? "HDR OK" : "no HDR"))
}
