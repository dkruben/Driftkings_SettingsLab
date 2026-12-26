package {
import driftkings.reticle.ReticlePanel;
import flash.display.Sprite;
import flash.display.StageAlign;
import flash.display.StageScaleMode;

// Server reticle with original artwork, in its own movie.
public class driftkingsreticle extends Sprite {
    // The client finds each marker at root.main.<marker name>.
    public var main:ReticlePanel = new ReticlePanel();

    public function driftkingsreticle() {
        super();
        stage.scaleMode = StageScaleMode.NO_SCALE;
        stage.align = StageAlign.TOP_LEFT;
        addChild(main);
    }
}
}
