package driftkings.reticle {
import flash.display.MovieClip;

// DAAPI object. Marker creation matches the native crosshair panel, so the native Python marker
// components can drive it. The client looks up a marker by name in this object. It finds it in a
// MovieClip, as in the native panel, but not in a Sprite.
public dynamic class ReticlePanel extends MovieClip {
    private var style:int = ReticleStyles.CHEVRON;
    private var colour:uint = 0x35E0F2;
    private var pieceScale:Number = 1.2;
    private var circleOpacity:Number = 1;
    private var markerOpacity:Number = 1;
    private var interfaceScale:Number = 1;

    public function ReticlePanel() {
        super();
        mouseEnabled = mouseChildren = false;
    }

    public function as_populate():void {
    }

    public function as_dispose():void {
        while (numChildren) remove(getChildAt(0) as ServerReticle);
    }

    public function as_setStyle(style:int, colour:uint, scale:Number, circleOpacity:Number,
                                markerOpacity:Number):void {
        this.style = style;
        this.colour = colour;
        this.pieceScale = scale;
        this.circleOpacity = circleOpacity;
        this.markerOpacity = markerOpacity;
        applyStyles();
    }

    // Interface scale. The client sizes the circle itself.
    public function as_setScale(scale:Number):void {
        interfaceScale = scale;
        applyStyles();
    }

    // The native reticle fades the same way while a role hint is shown.
    public function as_isFaded(faded:Boolean):void {
        visible = !faded;
    }

    public function as_createGunMarker(viewID:Number, linkage:String, name:String):Boolean {
        as_destroyGunMarker(name);
        var marker:ServerReticle = new ServerReticle();
        marker.name = name;
        applyStyle(marker);
        addChild(marker);
        this[name] = marker;
        return true;
    }

    public function as_destroyGunMarker(name:String):Boolean {
        var marker:ServerReticle = getChildByName(name) as ServerReticle;
        if (!marker) return false;
        remove(marker);
        return true;
    }

    private function applyStyles():void {
        for (var index:int = 0; index < numChildren; index++) applyStyle(getChildAt(index) as ServerReticle);
    }

    private function applyStyle(marker:ServerReticle):void {
        marker.setStyle(style, colour, pieceScale * interfaceScale, circleOpacity, markerOpacity);
    }

    private function remove(marker:ServerReticle):void {
        delete this[marker.name];
        marker.dispose();
        removeChild(marker);
    }
}
}
