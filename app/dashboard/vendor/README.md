# Vendored for the command center page

Served from `/api/v1/ui/vendor/` so the page loads nothing from outside sites (5 Dec 2026, ADR-0009).

| File | Source | Licence |
|---|---|---|
| `three.min.js` | three.js r128 (npm `three@0.128.0`) | MIT |
| `lucide.min.js` | Lucide 0.460.0 (npm `lucide@0.460.0`) | ISC |
| `tailwind.css` | Built with Tailwind CSS 3.4.17 from `tailwind.config.js` (see the command there) | MIT |
| `tailwind.mobile.css` | The phone app's (ADR-0011), built the same way from `tailwind.mobile.config.js` | MIT |
| `fonts.css`, `fonts/` | Orbitron, Rajdhani, Share Tech Mono, Inter, JetBrains Mono from Google Fonts | SIL Open Font Licence 1.1 |

Rebuild `tailwind.css` whenever `arthur-command-center.html` gains new classes, and `tailwind.mobile.css` for
`arthur-mobile.html`.
