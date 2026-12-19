import Foundation
import CoreGraphics

let studies = Study.allCases
let fps = 60
let seconds = 6

// Review marks stay in a narrow strip above the mirror artwork.
func caption(_ index:Int) {
    let number=Face(26,true,-0.036).line(two(index+1))
    number.at(L,36,white)
    Face(26,false,-0.037).line(studies[index].rawValue).at(L+48,36,gray(0.72))
    for i in studies.indices {
        box(W-L-4-Double(studies.count-1-i)*13,i==index ? 34:39,4,
            i==index ? 21:11, i==index ? white:gray(0.33))
    }
}

func frame(_ index:Int,_ time:Double) {
    g.setAlpha(1)
    box(0,0,W,H,black)
    window(0,82,W,H-82) {
        switch studies[index] {
        case .waterfall: baseline(time)
        case .type: typewriter(time)
        case .wipe: shutters(time)
        case .focus: focus(time)
        case .echo: echo(time)
        case .poster: poster(time)
        case .ends: bookends(time)
        case .margin: sideways(time)
        case .columns: columns(time)
        case .mirror: reflection(time)
        case .ledger: ledger(time)
        case .flow: runningText(time)
        case .steps: stairs(time)
        case .ticker: ticker(time)
        case .drum: drum(time)
        case .redact: redaction(time)
        case .tiles: mosaic(time)
        case .orbit: orbit(time)
        case .silhouette: silhouette(time)
        case .flood: overprint(time)
        }
    }
    caption(index)
    box(0,0,W,H,black,smooth((time-5.84)/0.16))
    g.flush()
    let data=Data(bytesNoCopy:buffer,count:pixels,deallocator:.none)
    FileHandle.standardOutput.write(data)
}

let args = Array(CommandLine.arguments.dropFirst())
if args == ["metadata"] {
    print(";FFMETADATA1\ntitle=Mosaic · UI studies")
    for (i, study) in studies.enumerated() {
        print("[CHAPTER]\nTIMEBASE=1/1000\nSTART=\(i*seconds*1000)\nEND=\((i+1)*seconds*1000)\ntitle=\(two(i+1))  \(study.rawValue)")
    }
} else {
    let chapters = args.isEmpty || args[0]=="all" ? Array(studies.indices) : [Int(args[0])!-1]
    for index in chapters {
        if args.count>1 {
            for t in args.dropFirst() { frame(index,Double(t)!) }
        } else {
            for f in 0..<(seconds*fps) {
                autoreleasepool { frame(index,Double(f)/Double(fps)) }
            }
        }
    }
}
