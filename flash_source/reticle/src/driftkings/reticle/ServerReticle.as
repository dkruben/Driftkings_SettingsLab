package driftkings.reticle {
import flash.display.LineScaleMode;
import flash.display.MovieClip;
import flash.display.Shape;
import flash.events.Event;

// One server marker. The client moves this item and scales radiusMC, like a native gun marker.
// The pieces follow the circle but keep their own size.
public class ServerReticle extends MovieClip {
    // Circle radius at radiusMC scale 1. The native circle uses the same value, so both sizes match.
    public static const REFERENCE_RADIUS:Number = 256;

    private static const PIECES:int = 4;

    public var radiusMC:MovieClip = new MovieClip();

    private var circle:Shape = new Shape();
    private var centre:Shape = new Shape();
    private var pieces:Vector.<Shape> = new Vector.<Shape>();
    private var firstAngle:Number = 0;
    private var radius:Number = -1;

    public function ServerReticle() {
        super();
        mouseEnabled = mouseChildren = false;
        radiusMC.name = "radiusMC";
        radiusMC.addChild(circle);
        addChild(radiusMC);
        for (var index:int = 0; index < PIECES; index++) {
            pieces.push(new Shape());
            addChild(pieces[index]);
        }
        addChild(centre);
        addEventListener(Event.ENTER_FRAME, onFrame);
    }

    public function setStyle(style:int, colour:uint, scale:Number, circleOpacity:Number, markerOpacity:Number):void {
        style = ReticleStyles.normalize(style);
        firstAngle = ReticleStyles.angle(style);
        // Inside radiusMC the circle changes size with the client's own update. The line keeps its width.
        circle.graphics.clear();
        circle.graphics.lineStyle(2.6, 0x000000, 0.5, false, LineScaleMode.NONE);
        circle.graphics.drawCircle(0, 0, REFERENCE_RADIUS);
        circle.graphics.lineStyle(1.1, colour, 1, false, LineScaleMode.NONE);
        circle.graphics.drawCircle(0, 0, REFERENCE_RADIUS);
        circle.alpha = circleOpacity;
        for each (var piece:Shape in pieces) {
            ReticleStyles.drawPiece(piece.graphics, style, colour);
            piece.scaleX = piece.scaleY = scale;
            piece.alpha = markerOpacity;
        }
        ReticleStyles.drawCentre(centre.graphics, style, colour);
        centre.scaleX = centre.scaleY = scale;
        centre.alpha = markerOpacity;
        radius = -1;
        update();
    }

    public function update():void {
        var next:Number = radiusMC.scaleX * REFERENCE_RADIUS;
        if (next == radius) return;
        radius = next;
        for (var index:int = 0; index < PIECES; index++) {
            var angle:Number = firstAngle + index * 360 / PIECES;
            var radians:Number = angle * Math.PI / 180;
            pieces[index].rotation = angle;
            pieces[index].x = Math.sin(radians) * radius;
            pieces[index].y = -Math.cos(radians) * radius;
        }
    }

    public function dispose():void {
        removeEventListener(Event.ENTER_FRAME, onFrame);
        removeChildren();
        pieces.length = 0;
    }

    private function onFrame(event:Event):void {
        update();
    }
}
}
