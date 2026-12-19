// Standalone motion studies for the portrait mirror. All copy is fictional.
// From this directory, run python3 render.py. Order here is also the chapter order.
import Foundation
import CoreGraphics
import CoreText
import CoreImage

enum Study: String, CaseIterable {
    case waterfall = "Waterfall", type = "Typewriter", wipe = "Shutters"
    case focus = "Soft focus", echo = "Echo", poster = "Poster"
    case ends = "Bookends", margin = "Sideways", columns = "Two columns"
    case mirror = "Reflection", ledger = "Ledger", flow = "Running text"
    case steps = "Staircase", ticker = "Ticker", drum = "Drum"
    case redact = "Redaction", tiles = "Mosaic", orbit = "Orbit"
    case silhouette = "Silhouette", flood = "Overprint"
}

let facts = [
    "Printed an atlas of streets erased from the city map.",
    "Bound the first edition by hand.",
    "Ran a print shop out of a converted bus.",
    "Printed the bus route on the back of every ticket.",
    "Made a typeface from letters on boarded-up storefronts.",
    "Called the series Open Late.",
    "Rebuilt a press from a bicycle and a pasta roller.",
    "Gave a workshop on printing without electricity.",
    "Published a field guide to painted shop signs.",
    "Made the cover from a folded street map.",
    "Exhibited the original plates alongside the prints.",
    "Printed 300 copies in a single afternoon.",
    "Sent a portable press on a six-city tour.",
    "Printed the names of each stop in red ink.",
    "Carved a stamp for every street on the route.",
    "Traded a print for a box of broken wood type.",
    "Set a poem in letters cut from signs.",
    "Used the windows of the bus as a gallery.",
    "Printed the last page at the end of the line.",
    "Left a copy at every stop.",
    "Cut the final block from an old bus seat.",
    "Hung the prints from the rearview mirror.",
    "Signed each copy with a rubber stamp."
]
let person = "Mara Vale"
let W = 1024.0, H = 1366.0, L = 58.0, full = W - 2*L
let sRGB = CGColorSpace(name: CGColorSpace.sRGB)!
let black = CGColor(gray: 0, alpha: 1)
let white = CGColor(gray: 1, alpha: 1)
let red = CGColor(colorSpace:sRGB,components:[1,25/255,27/255,1])!
func gray(_ v: Double) -> CGColor { CGColor(colorSpace:sRGB,components:[v,v,v,1])! }
func clamp(_ x: Double) -> Double { min(1, max(0, x)) }
func out(_ x: Double) -> Double { 1 - pow(1 - clamp(x), 3) }
func smooth(_ x: Double) -> Double { let t=clamp(x); return t*t*(3-2*t) }
func two(_ i: Int) -> String { String(format:"%02d",i) }
let pixels = Int(W*H*4)
let buffer = UnsafeMutableRawPointer.allocate(byteCount:pixels,alignment:64)
func surface(_ width:Int, _ height:Int, _ data: UnsafeMutableRawPointer? = nil) -> CGContext {
    let info = CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue
    let ctx = CGContext(data:data,width:width,height:height,bitsPerComponent:8,
                        bytesPerRow:width*4,space:sRGB,bitmapInfo:info)!
    ctx.setShouldSmoothFonts(false)
    ctx.setShouldSubpixelPositionFonts(true)
    ctx.setShouldSubpixelQuantizeFonts(false)
    ctx.translateBy(x:0,y:Double(height))
    ctx.scaleBy(x:1,y:-1)
    ctx.textMatrix = CGAffineTransform(scaleX:1,y:-1)
    return ctx
}
let g = surface(Int(W),Int(H),buffer)
func box(_ x:Double, _ y:Double, _ w:Double, _ h:Double, _ color:CGColor = red, _ a:Double = 1) {
    if w<=0 || h<=0 || a<=0 { return }
    g.setFillColor(color.copy(alpha:clamp(a))!)
    g.fill(CGRect(x:x,y:y,width:w,height:h))
}
func window(_ x:Double, _ y:Double, _ w:Double, _ h:Double, _ draw:()->Void) {
    if w<=0 || h<=0 {return}
    g.saveGState()
    g.clip(to:CGRect(x:x,y:y,width:w,height:h))
    draw()
    g.restoreGState()
}
func local(_ x:Double, _ y:Double, angle:Double=0, sx:Double=1, sy:Double=1, _ draw:()->Void){
    if abs(sx*sy)<0.0001 {return}
    g.saveGState()
    g.translateBy(x:x,y:y)
    g.rotate(by:angle)
    g.scaleBy(x:sx,y:sy)
    draw()
    g.restoreGState()
}

struct Face: Hashable {
    let size:Double, bold:Bool, kern:Double
    init(_ size:Double, _ bold:Bool=false, _ kern:Double = -0.062) {
        self.size=size; self.bold=bold; self.kern=kern
    }
    func line(_ text:String) -> Ink {
        let key = Key(face:self,text:text)
        if let hit = lines[key] { return hit }
        let font = CTFontCreateWithName((bold ? "Helvetica-Bold":"Helvetica") as CFString, size, nil)
        let attrs: [NSAttributedString.Key:Any] = [
            NSAttributedString.Key(kCTFontAttributeName as String):font,
            NSAttributedString.Key(kCTKernAttributeName as String):size*kern,
            NSAttributedString.Key(kCTForegroundColorFromContextAttributeName as String):true
        ]
        let value = CTLineCreateWithAttributedString(NSAttributedString(string:text,attributes:attrs))
        let w = CTLineGetTypographicBounds(value,nil,nil,nil)
        let ink = Ink(value:value,width:w,cap:CTFontGetCapHeight(font),size:size)
        lines[key] = ink
        return ink
    }
    func wrap(_ text:String, _ width:Double) -> [Ink] {
        let key=WrapKey(key:Key(face:self,text:text),width:width)
        if let hit=paragraphs[key] { return hit }
        var rows = [String](), row = ""
        for word in text.split(separator:" ") {
            let next = row.isEmpty ? String(word) : row+" "+word
            if !row.isEmpty && line(next).width > width {
                rows.append(row)
                row = String(word)
            } else { row = next }
        }
        if !row.isEmpty { rows.append(row) }
        if rows.count>1, let last=rows.last, !last.contains(" ") {
            let prior = rows[rows.count-2].split(separator:" ")
            let pair = String(prior.last!)+" "+last
            if prior.count>1 && line(pair).width <= width {
                rows[rows.count-2]=prior.dropLast().joined(separator:" ")
                rows[rows.count-1]=pair
            }
        }
        let result = rows.map(line)
        paragraphs[key] = result
        return result
    }
}
struct Key:Hashable { let face:Face, text:String }
struct WrapKey:Hashable { let key:Key, width:Double }
var lines = [Key:Ink](), paragraphs = [WrapKey:[Ink]]()
struct Ink {
    let value:CTLine, width:Double, cap:Double, size:Double
    // Position refers to the cap line. x can anchor the left, center or right.
    func at(_ x:Double,_ y:Double,_ color:CGColor=red,_ alpha:Double=1,
            align:Double=0,stroke:Double=0,context:CGContext=g) {
        if alpha<=0 {return}
        context.setFillColor(color.copy(alpha:clamp(alpha))!)
        if stroke>0 {
            context.setTextDrawingMode(.stroke)
            context.setStrokeColor(color.copy(alpha:clamp(alpha))!)
            context.setLineWidth(stroke)
        }
        context.textPosition=CGPoint(x:x-width*align,y:y+cap)
        CTLineDraw(value,context)
        if stroke>0 {context.setTextDrawingMode(.fill)}
    }
}
func fit(_ text:String, _ width:Double, _ bold:Bool=true) -> Ink {
    let sample=Face(100,bold).line(text)
    return Face(width*100/sample.width,bold).line(text)
}
func block(_ rows:[Ink],_ x:Double,_ y:Double,_ step:Double,_ alpha:Double=1,
           align:Double=0, color:CGColor=red) {
    for (i,row) in rows.enumerated() { row.at(x, y+Double(i)*step, color, alpha, align:align) }
}
let heading = Face(158.72,true).line(person)
func standardTitle() { heading.at(L-9,122,white) }

// Stagger insertions using the measured height of each wrapped finding.
struct Drop {
    let index:Int, depth:Int, age:Double, y:Double, rows:[Ink]
}
func waterfall(_ t:Double,_ face:Face,_ width:Double,_ start:Double,
               _ first:Double,_ interval:Double,_ duration:Double,
               leading:Double=1.02, count:Int=facts.count,
               paint:(Drop)->Void) {
    let newest=min(count-1,Int(floor((t-first)/interval)))
    if newest<0 {return}
    let step=face.size*leading
    var y=start
    for i in stride(from:newest,through:0,by:-1) {
        let age=t-first-Double(i)*interval
        let rows=face.wrap(facts[i],width)
        let height=step*Double(rows.count)
        if i==newest {y -= height*(1-out(age/duration))}
        paint(Drop(index:i,depth:newest-i,age:age,y:y,rows:rows))
        y+=height
    }
}

func baseline(_ t:Double) {
    let body = Face(47.13), step=body.size*1.02
    var history = [Ink]()
    window(0,286,W,H-286){
        waterfall(t,body,full,292,0.32,0.226,0.16){ d in
            if d.y >= H {history+=d.rows;return}
            block(d.rows,L,d.y,step,clamp(d.age/0.08))
        }
    }
    for (j,row) in history.reversed().enumerated() {
        row.at(L,267-step*Double(j+1),red,0.10)
    }
    standardTitle()
    shade(991,H)
}
func shade(_ top:Double,_ bottom:Double,_ a:Double=1) {
    let colors = [black.copy(alpha:0)!,black.copy(alpha:a)!] as CFArray
    let gradient = CGGradient(colorsSpace:sRGB, colors:colors,locations:nil)!
    g.drawLinearGradient(gradient,start:CGPoint(x:0,y:top),
                        end:CGPoint(x:0,y:bottom),options:.drawsAfterEndLocation)
}

// The cursor travels along actual glyph advances, including the spaces.
func typewriter(_ t:Double) {
    let n = min(person.count,1+Int(t*18))
    let label=Face(158.72,true).line(String(person.prefix(n)))
    label.at(L-9,122,white)
    if t<0.58 { box(L+label.width,112,6,136,white) }
    let face=Face(60), step=62.0
    window(0,298,W,H-298){
        waterfall(t,face,full,306,0.62,0.78,0.18,leading:step/60,count:6){ d in
            let length = d.rows.reduce(0.0){ $0+$1.width }
            var progress=clamp((d.age-0.09)/0.61)*length
            for (j,row) in d.rows.enumerated() {
                let y=d.y+step*Double(j)
                let x = max(0,min(row.width,progress))
                let a=d.depth==0 ? 1 : 0.22+0.78*exp(-1.5*max(0,d.age-0.78))
                if progress>=row.width {row.at(L,y,red,a)}
                else if progress>=0 {
                    let index=CTLineGetStringIndexForPosition(row.value,CGPoint(x:x,y:0))
                    let edge=CTLineGetOffsetForStringIndex(row.value,max(0,index),nil)
                    window(L,y-5,edge,step){row.at(L,y,red,a)}
                    box(L+edge,y-3,4,step-8)
                }
                progress -= row.width
            }
        }
    }
    shade(1030,H)
}

func shutters(_ t:Double) {
    let h = fit(person,full)
    func strip(_ row:Ink,_ y:Double,_ age:Double,_ color:CGColor) {
        let far=out(age/0.31)*(row.width+4)
        let near=out((age-0.14)/0.37)*(row.width+4)
        window(L-2,y-row.size*0.1,near,row.size*1.1) { row.at(L,y,color) }
        box(L-2+near,y-row.size*0.04,far-near,row.size*0.89,color)
    }
    strip(h,117,t+0.05,white)
    var y = 117+h.cap+48, k=0
    for i in 0..<12 {
        for row in Face(46).wrap(facts[i],full) {
            strip(row,y,t-0.41-Double(k)*0.228,red)
            y+=49; k+=1
        }
        y+=10
    }
    shade(1170,H)
}

let ci = CIContext(options:[.useSoftwareRenderer:false])
var soft = [Int:CGImage]()
func focus(_ t:Double) {
    standardTitle()
    let size=63.0, step=65.0
    window(0,288,W,H-288) {
        waterfall(t,Face(size),full,308,0.36,0.65,0.43,leading:step/size,count:8) { d in
            let level=min(3,d.depth)
            let fade=clamp(d.age/0.32)
            if level==0 {
                block(d.rows,L,d.y,step,fade)
                return
            }
            let key=d.index*10+level
            let h=Int(Double(d.rows.count)*step+60)
            if soft[key]==nil {
                let c=surface(Int(W),h)
                for (j,row) in d.rows.enumerated(){row.at(L,30+step*Double(j),context:c)}
                let raw=CIImage(cgImage:c.makeImage()!)
                let blurred=raw.applyingGaussianBlur(sigma:[0,2.2,5.4,10.5][level])
                soft[key]=ci.createCGImage(blurred,from:raw.extent)
            }
            let p=out((d.age-0.65*Double(d.depth))/0.39)
            if level==1 && p<1 {block(d.rows,L,d.y,step,1-p)}
            local(0,d.y-30+Double(h),sy:-1) {
                g.setAlpha([0,0.95,0.72,0.42][level]*(level==1 ? p : 1))
                g.draw(soft[key]!,in:CGRect(x:0,y:0,width:Int(W),height:h))
            }
        }
    }
    shade(1000,H)
}

func echo(_ t:Double) {
    let title=fit(person,full)
    let y=111.0
    let step=title.cap+12
    let wave=out(t/0.85)
    for i in (1...7).reversed(){
        let k=Double(i)
        let progress=out((t-0.7-0.063*k)/1.4)
        let position=y+step*k*wave*(1-0.77*progress)
        window(0,position,W,step){
            title.at(L,position,red,0.98-0.08*k,stroke:2.6)
        }
    }
    title.at(L,y,white)
    let body=Face(50)
    window(0,563,W,H-563){
        waterfall(t,body,full,570,1.5,0.39,0.25,count:9){ d in
            block(d.rows,L,d.y,51,clamp(d.age/0.13))
        }
    }
    shade(1090,H)
}

// Large and small spatial arrangements.
func poster(_ t:Double) {
    let title=fit(person,full)
    let y=121.0
    title.at(L-8,y,white)
    let top=y+title.cap+51
    let period=1.37
    let current=min(3,Int(t/period))
    let p=out((t-Double(current)*period)/0.42)
    window(0,top-7,W,H-top-64){
        for i in max(0,current-1)...current {
            let text=facts[i]
            var size=158.0
            while Double(Face(size,true).wrap(text,full).count)*size*0.93>H-top-98 {size-=2}
            let rows=Face(size,true).wrap(text,full)
            let shift=i==current ? 1-p : -p
            block(rows,L-4,top+shift*(H-top),size*0.93)
        }
    }
    for i in 0..<4 {
        let width=(full-24)/4
        let x=L+Double(i)*(width+8)
        box(x,H-56,width,5,red,0.24)
        box(x,H-56,width*clamp(t/period-Double(i)),5)
    }
}
func bookends(_ t:Double) {
    let a=fit("Mara",full), b=fit("Vale",full)
    let top=112.0, bottom=H-55-b.cap
    let center=(top+bottom+a.cap)/2
    let p=out(t/0.8)
    a.at(L-11,top+(1-p)*(center-a.cap-top-12),white)
    b.at(L-4,bottom-(1-p)*(bottom-center-12),white)
    let y=top+a.cap+32
    let size=53.0
    window(0,y,W,bottom-34-y) {
        waterfall(t,Face(size),full,y+4,0.51,0.414,0.28,count:12){d in
            block(d.rows,W/2,d.y,size*1.02,clamp(d.age/0.13),align:0.5)
        }
        shade(bottom-184,bottom-34)
    }
}
func sideways(_ t:Double) {
    let title=fit(person,H-165)
    let x=L+title.cap+42
    let p=out(t/0.54)
    local(L-(1-p)*x,H-45,angle:-Double.pi/2) {title.at(0,0,white)}
    window(x,107,W-L-x+4,H-107){
        waterfall(t,Face(52),W-L-x,116,0.22,0.35,0.26,count:14){ d in
            let shift=(1-out(d.age/0.27))*88
            block(d.rows,x-shift,d.y,53.04,clamp(d.age/0.19))
        }
        shade(1010,H)
    }
}
func columns(_ t:Double) {
    let width=(full-38)/2
    let font=Face(195,true)
    for side in 0...1 {
        let x=L+Double(side)*(width+38)
        let title=fit("Mara",width-2)
        let name=Face(title.size,true).line(side==0 ? "Mara":"Vale")
        let p=out((t-0.18*Double(side))/0.43)
        let top=115.0+font.line("M").cap
        window(x-6,92,width+16,top-80) {
            name.at(x-3,top-title.cap+(1-p)*169,white)
        }
        let body=Face(39)
        var y=top+44
        for n in 0..<8 {
            let i=n*2+side
            let rows=body.wrap(facts[i],width)
            let a=out((t-0.56-Double(i)*0.283)/0.45)
            block(rows,x,y+(1-a)*32,39.78,a)
            y+=Double(rows.count)*39.78+25
        }
    }
    shade(1140,H)
}
func reflection(_ t:Double) {
    let title=fit(person,full-12)
    let edge=H/2+42
    let p=out(t/0.51)
    window(0,edge-title.cap-32,W,title.cap+32){
        title.at(W/2,edge-title.cap*p-8,white,p,align:0.5)
    }
    window(0,edge,W,title.cap+24){
        local(0,edge,sy:-1) {
            title.at(W/2,-title.cap*p-8,white,p*0.47,align:0.5)
        }
        shade(edge-20,edge+title.cap+17)
    }
    let size=49.0, gap=title.cap+40
    for side in 0...1 {
        let y0=edge+(side==0 ? -gap : gap)
        let minY=side==0 ? 85:y0, maxY=side==0 ? y0:H
        window(0,minY,W,maxY-minY){
            var distance = 0.0
            let elapsed=t-0.39-Double(side)*0.291
            let latest=min(8,Int(floor(elapsed/0.582)))
            if latest<0 {return}
            for i in stride(from:latest,through:0,by:-1) {
                let rows=Face(size).wrap(facts[2*i+side],full)
                let h=Double(rows.count)*size*1.02
                let progress=out((elapsed-Double(i)*0.582)/0.33)
                if i==latest {distance-=h*(1-progress)}
                let y=side==0 ? y0-distance-h+7:y0+distance
                block(rows,W/2,y,size*1.02,progress,align:0.5)
                distance+=h
            }
            if side==0 {shade(344,85)} else {shade(H-255,H)}
        }
    }
}

func ledger(_ t:Double) {
    let label=fit(person,full)
    label.at(L-8,111,white)
    let body=Face(41)
    let margin=96.0
    let top=114+label.cap+40
    let spacing=84.0
    let newest=min(14,Int(floor((t-0.35)/0.334)))
    if newest<0 {return}
    window(0,top-3,W,H-top){
        for i in stride(from:newest,through:0,by:-1){
            let age=t-0.35-0.334*Double(i)
            let p=out(age/0.225)
            let depth=Double(newest-i)
            let y=top+spacing*(depth+out((t-0.35-Double(newest)*0.334)/0.225)-1)
            box(L,y,full*p,1.5,red,0.75)
            Face(29,true,-0.035).line(two(i+1)).at(L,y+28,red,p)
            var row=body.line(facts[i])
            if row.width>full-margin {row=fit(facts[i],full-margin,false)}
            row.at(L+margin,y+(spacing-row.cap)*0.46,red,p)
        }
        shade(1130,H)
    }
}

// A single justified paragraph accumulates word by word. Each new line pushes
// earlier lines above the name, so each word stays put once it has appeared.
func runningText(_ t:Double){
    let title=fit(person,full)
    let bottom=H-64-title.cap
    title.at(L-6,bottom,white)
    let size=74.0, step=74.0
    let end=bottom-40
    var rows=[[Ink]](), row=[Ink](), filled=0.0
    for i in 0..<13 {
        let font=Face(size,i%2==0)
        for word in facts[i].split(separator:" ") {
            let ink=font.line(String(word))
            if filled+ink.width>full {
                rows.append(row); row=[]; filled=0
            }
            row.append(ink)
            filled+=ink.width+0.18*size
        }
    }
    rows.append(row)
    let elapsed=(t-0.24)*19
    var counts = [Int](), count=0
    for r in rows {counts.append(count);count+=r.count}
    guard let last=counts.lastIndex(where:{Double($0)<=elapsed}) else { return }
    let shift=(1-out((elapsed-Double(counts[last]))/2))*step
    window(0,98,W,end-94) {
        for i in max(0,last-15)...last {
            let y=end-step*Double(last-i+1)+shift
            let spaces=Double(max(1,rows[i].count-1))
            let space=min(size*0.68,(full-rows[i].reduce(0){$0+$1.width})/spaces)
            var x=L
            for (j,word) in rows[i].enumerated(){
                let a=clamp((elapsed-Double(counts[i]+j))/1.1)
                word.at(x,y,red,a)
                x+=word.width+space
            }
        }
        shade(305,98)
    }
}

func stairs(_ t:Double) {
    let title=Face(181,true)
    let p=out(t/0.57)
    title.line("Mara").at(L-7,115,white)
    title.line("Vale").at(L-7+p*161,270,white)
    let body=Face(45)
    let start=465.0
    let latest=min(9,Int(floor((t-0.4)/0.51)))
    if latest<0 {return}
    let time=t-0.4-0.51*Double(latest)
    let push=out(time/0.33)
    window(0,start-6,W,H-start){
        var y=start
        for i in stride(from:latest,through:0,by:-1) {
            let depth=Double(latest-i)
            let rows=body.wrap(facts[i],550)
            let height=Double(rows.count)*46+24
            if i==latest { y-=(1-push)*height }
            let k=depth+push-1
            let x=L+min(352,max(0,k*64))
            block(rows,x,y,46,i==latest ? push:1)
            y+=height
        }
        shade(1090,H)
    }
}

func ticker(_ t:Double){
    let title=fit(person,full-15)
    let center=H/2+42
    let step=108.0
    let gap=title.cap/2+36
    title.at(W/2,center-title.cap/2,white,align:0.5)
    for i in 0..<10 {
        let height=Double(i%5)
        let y=i<5 ? center-gap-(height+1)*step : center+gap+height*step
        let speed=Double(224+(i*73)%155)
        let progress=t-0.12*height-0.14*Double(i/5)
        if progress<0 {continue}
        let font=Face(103,i%3==0)
        let line=font.line(facts[i]+"   /   "+facts[i+10]+"   /   ")
        let offset=speed*progress + 0.27*W
        let x=i%2==0 ? L-offset+W*0.27:W-L-line.width+offset-W*0.27
        let alpha=out(progress/0.32)*(1-height*0.126)
        let zoom=0.6+0.4*out(progress/0.46)
        local(0,y+font.size*0.36,sy:zoom){
            for pos in [x-line.width,x,x+line.width] where pos<W && pos+line.width>0 {
                line.at(pos,-font.size*0.36,red,alpha)
            }
        }
    }
    window(0,82,W,200){shade(269,82)}
    shade(H-151,H)
}

// Project the baselines around a horizontal drum. Near each tangent both the
// face height and the brightness approach zero, while the far side is hidden.
func drum(_ t:Double) {
    let title=fit(person,full-14)
    title.at(W/2,120,white,align:0.5)
    let center=827.0, radius=481.0, distance=1360.0
    let band=0.223
    let elapsed=max(0,t-0.10)
    let travel=elapsed*3.18
    let p=floor(travel)+smooth((travel-floor(travel))/0.84)
    for i in 0..<facts.count {
        let theta=(p-Double(i))*band
        let c=cos(theta)
        if abs(theta)>1.3 || c<=radius/distance {continue}
        let z=distance-radius*c
        let scale=(distance-radius)/z
        let height=(distance*c-radius)/z
        let y=center+distance*radius*sin(theta)/z
        let row=fit(facts[i],full,false)
        let a=pow(height,1.35)*out((elapsed-Double(i)*0.19)/0.31)
        let sy=min(1.08,96/row.size)
        local(W/2,y,sx:scale,sy:scale*height*sy) {
            row.at(0,-row.cap/2,red,a,align:0.5)
        }
    }
}

// Uncover one phrase at a time, leaving the most recent words masked.
func redaction(_ t:Double){
    defer {shade(1130,H)}
    let label=fit(person,full)
    let cut=out((t-0.14)/0.63)
    window(0,95,L+full*cut,label.cap+55) {
        label.at(L-7,116,white)
    }
    box(L+full*cut,107,full*(1-cut),label.cap+21,white)
    let face=Face(55), step=58.0
    var y=label.cap+166, n=0
    for i in 0..<12 {
        for row in face.wrap(facts[i],full) {
            let age=t-Double(n)*0.17-0.23
            if age<0 || y>H {return}
            let reveal=clamp((age-0.42)/1.62)
            row.at(L,y,red,out(age/0.28))
            let length=CTLineGetStringRange(row.value).length
            var start=0
            while start<length {
                let end=min(length,start+3+(n*5+start*7)%10)
                let x=CTLineGetOffsetForStringIndex(row.value,start,nil)
                let right=CTLineGetOffsetForStringIndex(row.value,end,nil)
                let delay=Double((start*31+n*7)%17)/24
                let lift=smooth((reveal-delay)/0.30)
                let w=(right-x+1)*(1-lift)
                box(L+x-1,y-2,w,step-5,black)
                box(L+x-1,y-2,w,step-5,red,out(age/0.18))
                start=end
            }
            n+=1
            y+=step
        }
        y+=7
    }
}

// A seeded tile field moves down the page. Each cell masks its own piece of
// the ink, so the resolved type remains sharp down to the final pixel.
func mosaic(_ t:Double) {
    let pitch=32.0
    let h=fit(person,full)
    h.at(L-8,119,white)
    let top=h.cap+162
    var y=top
    for i in 0..<13 {
        let rows=Face(52).wrap(facts[i],full)
        block(rows,L,y,53)
        y+=Double(rows.count)*53+8
    }
    for j in 3...42 {
        let age=t-0.083*Double(j-3)
        let y=Double(j)*pitch
        if age < -0.15 {
            box(0,y,W,H-y,black)
            break
        }
        if age>2.2 {continue}
        for i in 0..<32 {
            let x=Double(i)*pitch
            let sample=sin(Double(i*71+j*277+3)*0.137)*19371.719
            let noise=sample-floor(sample)
            let d=age-noise*1.45+0.1
            let a=1-out((d-0.14)/0.35)
            if a<=0 {continue}
            box(x,y,pitch,pitch,black,a)
            let scale=out(d/0.19)
            let size=(pitch-3)*scale*a
            let offset=(pitch-size)/2
            let tone=y<top-28 ? white:red
            box(x+offset,y+offset,size,size,tone,scale*(0.48+0.52*noise))
        }
    }
    shade(1130,H)
}

struct RingLetter {
    let glyph:Ink, angle:Double
}
func ringLetters(_ text:String,_ radius:Double,_ bold:Bool) -> [RingLetter] {
    let length=2*Double.pi*radius
    let face=Face(fit(text,length,bold).size,bold)
    let line=face.line(text)
    var result=[RingLetter]()
    for (i,c) in text.enumerated() where c != " " {
        let offset=CTLineGetOffsetForStringIndex(line.value,i,nil)
        let glyph=face.line(String(c))
        result.append(RingLetter(glyph:glyph,angle:(offset+glyph.width/2)/line.width*2*Double.pi))
    }
    return result
}
let radii = [234.0,301.0,367.0,432.0]
let rings: [[RingLetter]] = radii.enumerated().map { i,r in
    let copy = facts[2*i...2*i+1].joined(separator:"   /   ")+"   /   "
    return ringLetters(copy,r,i==0 || i==3)
}
func orbit(_ t:Double){
    let hold=out(t/0.5)
    let cy=H/2+39.0
    local(W/2,cy,sx:0.85+0.15*hold,sy:0.85+0.15*hold){
        Face(134,true).line("Mara").at(0,-110,white,hold,align:0.5)
        Face(134,true).line("Vale").at(0,6,white,hold,align:0.5)
    }
    for (i,ring) in rings.enumerated(){
        let age=t-0.18-Double(i)*0.43
        let direction=i%2==0 ? 1.0 : -1.0
        let phase=direction*(t*(0.46-Double(i)*0.05)-0.36*(1-out(age/1.6)))
        for l in ring {
            let distance=direction==1 ? l.angle : 2*Double.pi-l.angle
            let a=out((age-distance*0.22)/0.31)
            if a==0 {continue}
            let theta=l.angle+phase
            let r=radii[i]+l.glyph.cap/2+26*(1-a)
            local(W/2+r*sin(theta),cy-r*cos(theta),angle:theta){
                l.glyph.at(0,0,red,a,align:0.5)
            }
        }
    }
}

// Leave the viewer's reflection open. Typeset complete words up to the contour
// instead of cutting a hole through a paragraph.
let profile: [(Double,Double)] = [
    (0,0),(389,0),(397,54),(415,96),(449,149),(497,186),
    (563,210),(616,214),(682,210),(693,229),(731,230),
    (770,218),(792,193),(871,177),(948,129),(981,115),
    (1040,122),(1070,150),(1126,246),(1166,328),(1210,455)
]
func halfWidth(_ y:Double) -> Double {
    for (p,q) in zip(profile,profile.dropFirst()) where y<q.0 {
        return p.1+(q.1-p.1)*(y-p.0)/(q.0-p.0)
    }
    return full/2
}
let copyWords = facts.joined(separator:" ").split(separator:" ").map(String.init)
func silhouette(_ t:Double){
    let h=fit(person,full-10)
    h.at(W/2,111,white,align:0.5)
    let font=Face(39,false,-0.043)
    var word=0
    for j in 0...26 {
        let y=311+Double(j)*40.0
        let gap=halfWidth(y+15)
        let w=gap==0 ? full : full/2-gap
        if w<93 {break}
        let a=out((t-0.33-Double(j)*0.19)/0.54)
        for side in 0..<(gap==0 ? 1:2) {
            let x=side==0 ? L : W-L-w
            guard word<copyWords.count else {return}
            var text=copyWords[word]
            word+=1
            while word<copyWords.count {
                let test=text+" "+copyWords[word]
                if font.line(test).width>w*1.055 {break}
                text=test
                word+=1
            }
            let line=font.line(text)
            let scale=min(1.36,w/line.width)
            let offset=side==0 ? w-line.width*scale : 0
            local(x+offset+(side==0 ? -1:1)*(1-a)*28,y,sx:scale) {
                line.at(0,0,red,a)
            }
        }
    }
}

func overprint(_ t:Double){
    let top=H/2+45.0
    let a=fit("Mara",full), b=fit("Vale",full-46)
    let size=72.0
    let p=out(t/0.56)
    let face=Face(size,true)
    window(0,86,W,H-86){
        waterfall(t,face,W-14,95,0.24,0.262,0.255,leading:0.96){d in
            block(d.rows,W/2,d.y,size*0.96,clamp(d.age/0.12),align:0.5)
        }
        shade(310,86)
        shade(H-202,H)
    }
    let fog = CGGradient(colorsSpace:sRGB,colors:[black.copy(alpha:0)!,black.copy(alpha:0.40)!,black.copy(alpha:0.40)!,black.copy(alpha:0)!] as CFArray,locations:[0,0.2,0.8,1])!
    g.drawLinearGradient(fog,start:CGPoint(x:0,y:top-463),end:CGPoint(x:0,y:top+463),options:[])
    a.at(W/2,top-a.cap-18-(1-p)*136,white,p,align:0.5)
    b.at(W/2,top+18+(1-p)*136,white,p,align:0.5)
}
