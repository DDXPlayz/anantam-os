// The kit's Tailwind settings (they were inline in the page). Rebuild the stylesheet after changing the page:
//   npx tailwindcss@3.4.17 -c app/dashboard/vendor/tailwind.config.js -i app/dashboard/vendor/tailwind.input.css \
//       -o app/dashboard/vendor/tailwind.css --minify
module.exports = {
  content: [__dirname + '/../arthur-command-center.html', __dirname + '/../social-studio.js'],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        display: ['Orbitron', 'Rajdhani', 'sans-serif'],
        sans: ['Rajdhani', 'Inter', '-apple-system', 'sans-serif'],
        mono: ['"Share Tech Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      colors: {
        void: '#000000',
        obsidian: '#0A0A0A',
        crimson: {
          DEFAULT: '#D00018',
          bright: '#FF1F2D',
          hot: '#FF4A4F',
          dim: '#4A0006',
        }
      }
    }
  }
};
