package driftkings.reticle {
import flash.display.Sprite;

// DAAPI object. Marker creation matches the native crosshair panel, so the native Python marker
// components can drive it.
public class ReticlePanel extends Sprite {
    private var style:int = ReticleStyles.CHEVRON;
    private var colour:uint = 0x35E0F2;
    private var pieceScale:Number = 1.2;
    private var opacity:Number = 1;
    private var showCircle:Boolean = true;

    public function ReticlePanel() {
        super();
        mouseEnabled = mouseChildren = false;
    }

    public function as_populate():void {
    }

    public function as_dispose():void {
        while (numChildren) remove(getChildAt(0) as ServerReticle);
    }

    public function as_setStyle(style:int, colour:uint, scale:Number, opacity:Number, showCircle:Boolean):void {
        this.style = style;
        this.colour = colour;
        this.pieceScale = scale;
        this.opacity = opacity;
        this.showCircle = showCircle;
        for (var index:int = 0; index < numChildren; index++) applyStyle(getChildAt(index) as ServerReticle);
    }

    public function as_createGunMarker(viewID:Number, linkage:String, name:String):Boolean {
        as_destroyGunMarker(name);
        var marker:ServerReticle = new ServerReticle();
        marker.name = name;
        applyStyle(marker);
        addChild(marker);
        return true;
    }

    public function as_destroyGunMarker(name:String):Boolean {
        var marker:ServerReticle = getChildByName(name) as ServerReticle;
        if (!marker) return false;
        remove(marker);
        return true;
    }

    private function applyStyle(marker:ServerReticle):void {
        marker.setStyle(style, colour, pieceScale, opacity, showCircle);
    }

    private function remove(marker:ServerReticle):void {
        marker.dispose();
        removeChild(marker);
    }
}
}
