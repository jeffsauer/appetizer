import QtQuick

// Appetizer logo: a bitten app tile filled with binary data.
//
// Drop this file into a QML project and use it like any other component:
//
//     AppetizerLogo {
//         width: 560
//         themeColors: myTheme   // optional; see below
//     }
//
// Colors follow the desktop theme automatically through the Qt palette.
// If your app already parses an Omarchy colors.toml (or a similar theme
// object), pass it as `themeColors`; recognized keys are background/felt,
// foreground/fg, accent, blue and yellow. Any missing key falls back to
// the palette, and individual colors can always be overridden directly
// through tileColor, binaryColor, titleColor, taglineColor and fontFamily.
Item {
    id: root

    // Optional theme object, e.g. { background: "#1e1e2e",
    // foreground: "#cdd6f4", accent: "#89b4fa", blue: "#89b4fa",
    // yellow: "#f9e2af" }.
    property var themeColors: ({})

    property bool showText: true

    function themeValue(keys, fallback) {
        if (themeColors) {
            for (var i = 0; i < keys.length; ++i) {
                var value = themeColors[keys[i]];
                if (typeof value === "string" && /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(value))
                    return value;
            }
        }
        return fallback;
    }

    property color tileColor: themeValue(["yellow", "accent"], palette.highlight)
    property color binaryColor: themeValue(["blue", "accent"], palette.highlightedText)
    property color titleColor: themeValue(["foreground", "fg"], palette.windowText)
    property color taglineColor: Qt.rgba(titleColor.r, titleColor.g, titleColor.b, 0.68)

    // Wordmark and tagline font. The panel passes the theme's font family;
    // the standalone default is the system sans-serif.
    property string fontFamily: "sans-serif"

    implicitWidth: showText ? 720 : 200
    implicitHeight: 200

    // Scale is driven by the root width alone: the band is fixed-aspect
    // (720x200) by design, and anchoring width to the parent keeps `unit`
    // out of the implicit-size/anchor cycle that otherwise flags a binding
    // loop on this property.
    readonly property real unit: width / 720

    Canvas {
        id: mark
        width: 200 * root.unit
        height: 200 * root.unit
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter

        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()

        Connections {
            target: root
            function onTileColorChanged() { mark.requestPaint(); }
            function onBinaryColorChanged() { mark.requestPaint(); }
        }

        onPaint: {
            var ctx = getContext("2d");
            var u = root.unit;
            ctx.reset();

            // App tile.
            var x = 8 * u, y = 8 * u, w = 184 * u, h = 184 * u, r = 42 * u;
            ctx.beginPath();
            ctx.moveTo(x + r, y);
            ctx.lineTo(x + w - r, y);
            ctx.arcTo(x + w, y, x + w, y + r, r);
            ctx.lineTo(x + w, y + h - r);
            ctx.arcTo(x + w, y + h, x + w - r, y + h, r);
            ctx.lineTo(x + r, y + h);
            ctx.arcTo(x, y + h, x, y + h - r, r);
            ctx.lineTo(x, y + r);
            ctx.arcTo(x, y, x + r, y, r);
            ctx.closePath();
            ctx.fillStyle = root.tileColor;
            ctx.fill();

            // Bite taken out of the top-right corner. destination-out
            // keeps the logo transparent wherever it is placed.
            ctx.globalCompositeOperation = "destination-out";
            var bites = [
                [188, 18, 24], [172, 8, 18], [196, 42, 20],
                [178, 34, 15], [198, 66, 14]
            ];
            for (var i = 0; i < bites.length; ++i) {
                ctx.beginPath();
                ctx.arc(bites[i][0] * u, bites[i][1] * u, bites[i][2] * u, 0, Math.PI * 2);
                ctx.fill();
            }
            ctx.globalCompositeOperation = "source-over";

            // Circuit frame inside the tile.
            ctx.strokeStyle = root.binaryColor;
            ctx.fillStyle = root.binaryColor;
            ctx.lineWidth = 5 * u;
            ctx.lineCap = "round";
            ctx.beginPath();
            ctx.moveTo(42 * u, 52 * u);
            ctx.lineTo(122 * u, 52 * u);
            ctx.moveTo(42 * u, 52 * u);
            ctx.lineTo(42 * u, 148 * u);
            ctx.moveTo(42 * u, 160 * u);
            ctx.lineTo(150 * u, 160 * u);
            ctx.moveTo(164 * u, 104 * u);
            ctx.lineTo(164 * u, 148 * u);
            ctx.stroke();

            var nodes = [[42, 52], [96, 52], [42, 160], [96, 160], [150, 160], [164, 104]];
            for (var n = 0; n < nodes.length; ++n) {
                ctx.beginPath();
                ctx.arc(nodes[n][0] * u, nodes[n][1] * u, 8 * u, 0, Math.PI * 2);
                ctx.lineWidth = 4 * u;
                ctx.stroke();
            }

            // Binary data.
            ctx.font = "bold " + Math.round(25 * u) + "px monospace";
            ctx.textBaseline = "middle";
            var rows = ["101001", "011010", "110100"];
            for (var row = 0; row < rows.length; ++row)
                ctx.fillText(rows[row], 58 * u, (82 + row * 27) * u);
        }
    }

    Column {
        visible: root.showText
        anchors.left: mark.right
        anchors.leftMargin: 28 * root.unit
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2 * root.unit

        Text {
            text: "Appetizer"
            color: root.titleColor
            font.family: root.fontFamily
            font.pixelSize: 82 * root.unit
            font.bold: true
        }

        Text {
            text: "little portable bites of software"
            color: root.taglineColor
            font.family: root.fontFamily
            // Sized so the 33-character slogan fits the 720x200 canvas
            // alongside the mark (the wordmark alone leaves ~490px).
            font.pixelSize: 24 * root.unit
        }
    }
}
