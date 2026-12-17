# Dex / Flight

A desktop instrument from the turn of the millennium. The look draws from Gen X Soft Club record sleeves, dusk photography, and the clear typography of late 1990s audio equipment.

![Flight color, type, controls and icons](flight-kit.png)

[Command bar](compact.png) · [Launcher](launcher.png) · [Settings](settings.png) · [About](about.png)

The screenshots show native Tk windows on Linux with sample launcher results and the example configuration. System fonts, window borders, version and paths depend on the machine.

## Art direction

A low blue horizon with layered alpine silhouettes, a cold sun, and fine orbital paths sets the scale. Pair this landscape with a white forward-leaning wordmark and a tilted orbital symbol. Use the landscape once per view. Keep form fields and results on solid ink. A small four-point light marks the focal point of an orbit.

## Command bar

![Compact command bar](compact.png)

Three small stripes repeat the angle of the cut in the context bar and Settings. Outlined key labels identify the voice shortcut and the key that opens each result.

The panorama shares a 76 px row with the command field. A clean diagonal cut separates the landscape from the text. The artwork slides away as a command approaches the Run button. It returns once there is room to spare, so a single backspace near the boundary won't keep moving the field.

The window opens in 155 ms, results expand in 125 ms, and the selection marker moves in 110 ms. Input and selection update immediately. Motion stops when the launcher closes and follows **Animation effects** in Windows accessibility settings.

## Surprise me

![Discovery card](discovery.png)

A scan-lined planet marks each topic with a different tilt and color. The card
shows the domain, title and one thing to try. Its position stays fixed while
you shuffle. The launcher only creates these controls when you open a card.

## Color system

| Role | sRGB | Use |
| --- | --- | --- |
| Ink | #0A1120 | Window background |
| Night | #101C30 | Panels and rail |
| Deep blue | #172942 | Fields and buttons |
| Flight | #203E61 | Selected row |
| Trace | #2A405E | Hairlines |
| Frost | #EDF6FF | Primary type |
| Mist | #A4BAD4 | Secondary type |
| Sky | #8CCBFF | Links and focus |
| Ice | #95F1DE | Active states and primary action |
| Amber | #FFCA84 | Caution |
| Coral | #FF90A1 | Error |

## Typography and rhythm

Use Segoe UI Variable, Segoe UI, or a neutral sans. Set titles in medium or regular weight, 24–30 logical pixels. Use 14–16 px for controls and 13 px for detail. Reserve the monospaced face for shortcuts, section numbers and small technical labels. Use sentence case for actions. A 4 px grid gives 8 px within a group, 16 px between controls and 24–32 px at the edges. Use thin rules between rows. Give the command field the most contrast. Keep hints at the edge.

## Interaction

Every interactive element needs a distinct hover, focus and active state. Use shape or text alongside color. Keep the keyboard route as short as the pointer route. No looping animation. Leave desktop focus alone while listening. Respect display scaling.

## Voice feedback

![Listening](listening.png)  ![Result with transcript](heard.png)

The 24 columns show low frequencies on the left and high frequencies on the right. Each column has ten segments and a white peak marker. Disabling Windows animation effects removes the trailing peaks and slows the display to ten updates per second.

The meter shares the existing capture stream. It runs only while the pill is listening and clears during transcription. During follow-ups, the result and transcript stay beside the meter. **Done** means listening has ended. The legacy Hex shortcut provides no audio samples, so its pill uses text alone.

## Assets

- [Vector wordmark](dex.svg) and [alpine panorama](../../src/dex/assets/flight.jpg)
- [33 vector icons](../../scripts/palette.svg) in the order used by [the native theme](../../src/dex/ui/theme.py)
- [Shared header and control rendering](../../src/dex/ui/flight.py)

Export from the repository root. The asset builder creates the [launcher cutout](../../src/dex/assets/launcher.png) at 3× scale and uses the leftmost 330 pixels of the wordmark for the tray symbol.

```sh
inkscape docs/design/dex.svg -w 879 -o src/dex/assets/wordmark.png
inkscape scripts/palette.svg -h 32 -o src/dex/assets/palette-32.png
inkscape scripts/palette.svg -h 48 -o src/dex/assets/palette-48.png
uv run python scripts/make_icons.py
```
