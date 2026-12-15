package driftkings.reticle {
import flash.display.Shape;
import flash.display.Sprite;
import flash.events.Event;

// One server marker. The client moves this item and scales radiusMC, like a native gun marker.
// The pieces follow the circle but keep their own size.
public class ServerReticle extends Sprite {
    // Circle radius in pixels at radiusMC scale 1. To be measured against the native circle in the client.
    public static const REFERENCE_RADIUS:Number = 50;

    private static const PIECES:int = 4;

    public var radiusMC:Sprite = new Sprite();

    private var circle:Shape = new Shape();
    private var centre:Shape = new Shape();
    private var pieces:Vector.<Shape> = new Vector.<Shape>();
    private var colour:uint = 0xFFFFFF;
    private var showCircle:Boolean = true;
    private var firstAngle:Number = 0;
    private var radius:Number = -1;

    public function ServerReticle() {
        super();
        mouseEnabled = mouseChildren = false;
        // Invisible: it only gives radiusMC a size for the client to scale.
        radiusMC.graphics.beginFill(0, 0);
        radiusMC.graphics.drawCircle(0, 0, REFERENCE_RADIUS);
        radiusMC.graphics.endFill();
        addChild(radiusMC);
        addChild(circle);
        for (var index:int = 0; index < PIECES; index++) {
            pieces.push(new Shape());
            addChild(pieces[index]);
        }
        addChild(centre);
        addEventListener(Event.ENTER_FRAME, onFrame);
    }

    public function setStyle(style:int, value:uint, scale:Number, opacity:Number, circleVisible:Boolean):void {
        style = ReticleStyles.normalize(style);
        colour = value;
        showCircle = circleVisible;
        firstAngle = ReticleStyles.angle(style);
        alpha = opacity;
        for each (var piece:Shape in pieces) {
            ReticleStyles.drawPiece(piece.graphics, style, colour);
            piece.scaleX = piece.scaleY = scale;
        }
        ReticleStyles.drawCentre(centre.graphics, style, colour);
        centre.scaleX = centre.scaleY = scale;
        radius = -1;
        update();
    }

    public function update():void {
        var next:Number = radiusMC.scaleX * REFERENCE_RADIUS;
        if (next == radius) return;
        radius = next;
        circle.graphics.clear();
        if (showCircle) {
            circle.graphics.lineStyle(2.6, 0x000000, 0.5);
            circle.graphics.drawCircle(0, 0, radius);
            circle.graphics.lineStyle(1.1, colour);
            circle.graphics.drawCircle(0, 0, radius);
        }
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
