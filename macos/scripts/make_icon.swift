// Draws the Read Paper app icon (a page with a question tree on it) and writes
// Support/AppIcon.icns. Re-run after changing the design:
//   swift macos/scripts/make_icon.swift && git add macos/Support/AppIcon.icns
import AppKit

let canvas: CGFloat = 1024

func drawIcon(in ctx: CGContext) {
    // Apple's macOS icon grid: 824pt body centered on the 1024 canvas, ~185pt corner radius.
    let body = CGRect(x: 100, y: 100, width: 824, height: 824)
    let bodyPath = CGPath(roundedRect: body, cornerWidth: 185, cornerHeight: 185, transform: nil)

    // Soft drop shadow, then a deep-blue → teal gradient body.
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 28, color: NSColor.black.withAlphaComponent(0.35).cgColor)
    ctx.addPath(bodyPath)
    ctx.setFillColor(NSColor.black.cgColor)
    ctx.fillPath()
    ctx.restoreGState()

    ctx.saveGState()
    ctx.addPath(bodyPath)
    ctx.clip()
    let colors = [NSColor(srgbRed: 0.13, green: 0.23, blue: 0.55, alpha: 1).cgColor,
                  NSColor(srgbRed: 0.10, green: 0.56, blue: 0.66, alpha: 1).cgColor] as CFArray
    let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: colors, locations: [0, 1])!
    ctx.drawLinearGradient(gradient, start: CGPoint(x: 200, y: 924), end: CGPoint(x: 824, y: 100), options: [])
    ctx.restoreGState()

    // The paper: white sheet with a folded top-right corner.
    let paper = CGRect(x: 292, y: 190, width: 440, height: 600)
    let fold: CGFloat = 110
    let sheet = CGMutablePath()
    sheet.move(to: CGPoint(x: paper.minX, y: paper.minY))
    sheet.addLine(to: CGPoint(x: paper.maxX, y: paper.minY))
    sheet.addLine(to: CGPoint(x: paper.maxX, y: paper.maxY - fold))
    sheet.addLine(to: CGPoint(x: paper.maxX - fold, y: paper.maxY))
    sheet.addLine(to: CGPoint(x: paper.minX, y: paper.maxY))
    sheet.closeSubpath()
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -8), blur: 20, color: NSColor.black.withAlphaComponent(0.25).cgColor)
    ctx.addPath(sheet)
    ctx.setFillColor(NSColor(white: 0.99, alpha: 1).cgColor)
    ctx.fillPath()
    ctx.restoreGState()

    let corner = CGMutablePath()
    corner.move(to: CGPoint(x: paper.maxX - fold, y: paper.maxY))
    corner.addLine(to: CGPoint(x: paper.maxX - fold, y: paper.maxY - fold))
    corner.addLine(to: CGPoint(x: paper.maxX, y: paper.maxY - fold))
    corner.closeSubpath()
    ctx.addPath(corner)
    ctx.setFillColor(NSColor(srgbRed: 0.80, green: 0.86, blue: 0.93, alpha: 1).cgColor)
    ctx.fillPath()

    // Text lines at the top of the page.
    ctx.setFillColor(NSColor(srgbRed: 0.72, green: 0.77, blue: 0.85, alpha: 1).cgColor)
    for (i, width) in [220.0, 250.0, 190.0].enumerated() {
        let y = paper.maxY - 70 - CGFloat(i) * 44
        ctx.addPath(CGPath(roundedRect: CGRect(x: paper.minX + 50, y: y, width: CGFloat(width), height: 18),
                           cornerWidth: 9, cornerHeight: 9, transform: nil))
    }
    ctx.fillPath()

    // A question tree: root → two children → one grandchild.
    let accent = NSColor(srgbRed: 0.96, green: 0.62, blue: 0.20, alpha: 1).cgColor
    let ink = NSColor(srgbRed: 0.16, green: 0.30, blue: 0.62, alpha: 1).cgColor
    let root = CGPoint(x: 512, y: 520)
    let left = CGPoint(x: 410, y: 390)
    let right = CGPoint(x: 614, y: 390)
    let leaf = CGPoint(x: 614, y: 265)
    ctx.setStrokeColor(ink)
    ctx.setLineWidth(16)
    ctx.setLineCap(.round)
    for (a, b) in [(root, left), (root, right), (right, leaf)] {
        ctx.move(to: a)
        ctx.addLine(to: b)
    }
    ctx.strokePath()
    for (point, color, radius) in [(root, accent, 44.0), (left, ink, 34.0), (right, ink, 34.0), (leaf, accent, 30.0)] {
        ctx.setFillColor(color)
        ctx.fillEllipse(in: CGRect(x: point.x - radius, y: point.y - radius, width: radius * 2, height: radius * 2))
    }
}

func png(size: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!.cgContext
    ctx.scaleBy(x: CGFloat(size) / canvas, y: CGFloat(size) / canvas)
    drawIcon(in: ctx)
    return rep.representation(using: .png, properties: [:])!
}

let here = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let support = here.deletingLastPathComponent().appendingPathComponent("Support")
let iconset = FileManager.default.temporaryDirectory.appendingPathComponent("AppIcon.iconset")
try? FileManager.default.removeItem(at: iconset)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)
for base in [16, 32, 128, 256, 512] {
    try png(size: base).write(to: iconset.appendingPathComponent("icon_\(base)x\(base).png"))
    try png(size: base * 2).write(to: iconset.appendingPathComponent("icon_\(base)x\(base)@2x.png"))
}
let iconutil = Process()
iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
iconutil.arguments = ["-c", "icns", iconset.path, "-o", support.appendingPathComponent("AppIcon.icns").path]
try iconutil.run()
iconutil.waitUntilExit()
try png(size: 512).write(to: FileManager.default.temporaryDirectory.appendingPathComponent("AppIcon-preview.png"))
print(iconutil.terminationStatus == 0 ? "wrote \(support.path)/AppIcon.icns" : "iconutil failed")
