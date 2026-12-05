// The kit's Tailwind settings (they were inline in the page). Rebuild the stylesheet after changing the page:
//   npx tailwindcss@3.4.17 -c app/dashboard/vendor/tailwind.config.js -i app/dashboard/vendor/tailwind.input.css \
//       -o app/dashboard/vendor/tailwind.css --minify
module.exports = {
  content: [__dirname + '/../arthur-command-center.html'],
  darkMode: 'class',
  theme: {
    // Redesign (5 Dec 2026): one neutral ramp, red used rarely, small consistent radii.
    borderRadius: {
      none: '0', sm: '2px', DEFAULT: '3px', md: '4px', lg: '4px', xl: '6px', '2xl': '6px', '3xl': '8px', full: '9999px',
    },
    extend: {
      fontFamily: {
        display: ['Orbitron', 'Rajdhani', 'sans-serif'],
        sans: ['Inter', '-apple-system', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      colors: {
        white: '#E8E4E1',
        void: '#090A10',
        obsidian: '#0D0E16',
        elevated: '#12131C',
        crimson: {
          DEFAULT: '#C82335',
          bright: '#FF303B',
          hot: '#E8646B',
          dim: '#4A0F16',
        },
        emerald: { 200: '#B5D3C1', 300: '#93C2A6', 400: '#6FA98A', 500: '#5E957A' },
        amber: { 100: '#EFE0C4', 200: '#E3C89A', 300: '#D2AA6C', 400: '#C4975A', 500: '#B0844A' },
        red: { 100: '#F1D9D8', 200: '#E6B4B2', 300: '#E08A87', 400: '#E5484D', 500: '#C83A3F' },
      }
    }
  }
};
