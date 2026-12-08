import QtQuick

// Appetizer logo: the brand mark (a bitten app tile filled with binary
// data) — a static SVG with baked-in brand colors, never re-themed —
// followed by the wordmark and tagline, which follow the theme.
//
// Drop this file into a QML project and use it like any other component:
//
//     AppetizerLogo {
//         width: 720
//         fontFamily: root.fontFamily
//         titleColor: Color.popups.text
//     }
//
// The mark is a fixed brand file (logo/AppetizerLogo.svg, drawn from
// logo/appetizer_logo.vectorcraft), so it does not take theme colors —
// logos keep their brand colors by design. The wordmark and tagline
// are the theme-adaptive parts: pass any Color through titleColor
// (taglineColor defaults to the wordmark at 68% opacity) and a font
// family through fontFamily. showText hides the copy and collapses the
// component to the mark alone (200x200).

Item {
    id: root

    property bool showText: true

    // Wordmark and tagline font. The panel passes the theme's font family.
    property string fontFamily: "sans-serif"

    // Wordmark color. Any Color; defaults to the palette text color.
    property color titleColor: palette.windowText

    // The tagline follows the wordmark at 68% opacity.
    property color taglineColor: Qt.rgba(titleColor.r, titleColor.g, titleColor.b, 0.68)

    implicitWidth: showText ? 720 : 200
    implicitHeight: 200

    // Scale is driven by the root width alone: the band is fixed-aspect
    // (720x200) by design, and anchoring width to the parent keeps `unit`
    // out of the implicit-size/anchor cycle that otherwise flags a binding
    // loop on this property.
    readonly property real unit: width / 720

    Image {
        id: mark
        width: 200 * root.unit
        height: 200 * root.unit
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        source: "logo/AppetizerLogo.svg"
        // Intrinsic size of the mark; the SVG is vector, so this never
        // blurs at the band's size.
        sourceSize.width: 400
        sourceSize.height: 400
        fillMode: Image.PreserveAspectFit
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
            text: "little portable bytes of software"
            color: root.taglineColor
            font.family: root.fontFamily
            // Sized so the 33-character slogan fits the 720x200 canvas
            // alongside the mark (the wordmark alone leaves ~490px).
            font.pixelSize: 24 * root.unit
        }
    }
}
