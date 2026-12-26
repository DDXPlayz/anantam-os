// The phone design's Tailwind settings (they were inline in the page). Rebuild the stylesheet after changing the page:
//   npx tailwindcss@3.4.17 -c app/dashboard/vendor/tailwind.mobile.config.js -i app/dashboard/vendor/tailwind.input.css \
//       -o app/dashboard/vendor/tailwind.mobile.css --minify
module.exports = {
  content: [__dirname + '/../arthur-mobile.html', __dirname + '/../social-studio.js'],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        display: ['Orbitron', 'Rajdhani', 'sans-serif'],
        sans: ['Rajdhani', 'Inter', '-apple-system', 'sans-serif'],
        mono: ['"Share Tech Mono"', 'ui-monospace', 'monospace'],
      },
      colors: {
        void: '#030306',
        obsidian: '#07080D',
        crimson: {
          DEFAULT: '#E11D38',
          bright: '#FF2A47',
          hot: '#FF6B81',
          dim: '#5E0B18',
        }
      }
    }
  }
};
