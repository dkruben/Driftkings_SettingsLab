package driftkings.reticle {
import flash.display.CapsStyle;
import flash.display.Graphics;
import flash.display.JointStyle;
import flash.display.LineScaleMode;

// Original Driftkings artwork. A piece points up and the edge of the circle is at y = 0.
public class ReticleStyles {
    public static const CHEVRON:int = 0;
    public static const ARC:int = 1;
    public static const NEEDLE:int = 2;
    public static const DIAMOND:int = 3;
    public static const CORNERS:int = 4;
    public static const DASH:int = 5;
    public static const COUNT:int = 6;

    private static const OUTLINE:Number = 2;
    private static const OUTLINE_ALPHA:Number = 0.7;

    // Angle of the first piece, then path, stroke and fill for the piece and for the centre.
    // Path commands: M x y, L x y, Q controlX controlY x y, O radius.
    private static const STYLES:Array = [
        [0, ["M", -6, -9, "L", 0, -3, "L", 6, -9], 2, false,
            ["M", -0.6, 0, "L", 0.6, 0], 3.2, false],
        [0, ["M", -9, -2, "Q", 0, -6.5, 9, -2, "M", 0, -4.5, "L", 0, -10], 2, false,
            ["O", 3.5], 1.6, false],
        [0, ["M", 0, -2, "L", 2.4, -13, "L", -2.4, -13, "L", 0, -2], 0, true,
            ["M", 0, -2.5, "L", 0, -6, "M", 0, 2.5, "L", 0, 6, "M", -2.5, 0, "L", -6, 0, "M", 2.5, 0, "L", 6, 0], 1.6, false],
        [0, ["M", 0, -2, "L", 5, -7.5, "L", 0, -13, "L", -5, -7.5, "L", 0, -2], 1.8, false,
            ["M", 0, -3, "L", 3, 0, "L", 0, 3, "L", -3, 0, "L", 0, -3], 0, true],
        [45, ["M", -7, -1, "L", 0, -8, "L", 7, -1], 2.2, false,
            ["M", -2, -2, "L", 2, -2, "L", 2, 2, "L", -2, 2, "L", -2, -2], 0, true],
        [0, ["M", -7, -4, "L", 7, -4], 2.6, false,
            ["M", -4, 0, "L", -1.8, 0, "M", 1.8, 0, "L", 4, 0], 2.2, false]
    ];

    public static function normalize(style:int):int {
        return style >= 0 && style < COUNT ? style : CHEVRON;
    }

    public static function angle(style:int):Number {
        return STYLES[style][0];
    }

    public static function drawPiece(graphics:Graphics, style:int, colour:uint):void {
        draw(graphics, STYLES[style][1], STYLES[style][2], STYLES[style][3], colour);
    }

    public static function drawCentre(graphics:Graphics, style:int, colour:uint):void {
        draw(graphics, STYLES[style][4], STYLES[style][5], STYLES[style][6], colour);
    }

    private static function draw(graphics:Graphics, path:Array, stroke:Number, filled:Boolean, colour:uint):void {
        graphics.clear();
        // The dark outline keeps every colour readable on snow and sand.
        pass(graphics, path, stroke + OUTLINE, filled, 0x000000, OUTLINE_ALPHA);
        pass(graphics, path, stroke, filled, colour, 1);
    }

    private static function pass(graphics:Graphics, path:Array, stroke:Number, filled:Boolean, colour:uint,
                                 alpha:Number):void {
        if (stroke > 0) {
            graphics.lineStyle(stroke, colour, alpha, false, LineScaleMode.NORMAL, CapsStyle.ROUND, JointStyle.ROUND);
        } else {
            graphics.lineStyle();
        }
        if (filled) graphics.beginFill(colour, alpha);
        var index:int = 0;
        while (index < path.length) {
            switch (path[index]) {
                case "M":
                    graphics.moveTo(path[index + 1], path[index + 2]);
                    index += 3;
                    break;
                case "L":
                    graphics.lineTo(path[index + 1], path[index + 2]);
                    index += 3;
                    break;
                case "Q":
                    graphics.curveTo(path[index + 1], path[index + 2], path[index + 3], path[index + 4]);
                    index += 5;
                    break;
                case "O":
                    graphics.drawCircle(0, 0, path[index + 1]);
                    index += 2;
                    break;
                default:
                    throw new ArgumentError("Unknown path command: " + path[index]);
            }
        }
        if (filled) graphics.endFill();
    }
}
}
