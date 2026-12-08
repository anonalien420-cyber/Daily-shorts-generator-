# Fonts (OFL, free)

Captions are burned in with ffmpeg's `ass` filter. The default font is
**DejaVu Sans** (bundled with most systems and with ffmpeg builds), so
nothing needs to be installed for captions to work.

To use a bolder display font, drop a free **OFL-licensed** `.ttf`/`.otf`
here and set the font name in `src/audio_captions.py` (`CAPTION_FONT`).

Good free choices:
- **Montserrat ExtraBold** — https://fonts.google.com/specimen/Montserrat
- **Archivo Black** — https://fonts.google.com/specimen/Archivo+Black
- **Inter Bold** — https://fonts.google.com/specimen/Inter

Download the `.ttf` from Google Fonts, place it here, and update
`CAPTION_FONT` to the font's family name. Do not bundle large font
collections — one or two files is enough.
