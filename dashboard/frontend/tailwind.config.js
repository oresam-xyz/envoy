import plugin from 'tailwindcss/plugin'

/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{vue,js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        cyber: {
          cyan:    '#00e5ff',
          magenta: '#e040fb',
          green:   '#39ff14',
          amber:   '#ffab00',
        },
        gray: {
          950: '#07070f',
        },
      },
      fontFamily: {
        cyber: ['Rajdhani', 'sans-serif'],
        mono:  ['Share Tech Mono', 'ui-monospace', 'monospace'],
      },
    },
  },
  plugins: [
    plugin(({ addUtilities }) => {
      addUtilities({
        '.glow-cyan': {
          'box-shadow': '0 0 8px rgba(0,229,255,0.45)',
        },
        '.glow-cyan-sm': {
          'box-shadow': '0 0 4px rgba(0,229,255,0.3)',
        },
        '.glow-magenta': {
          'box-shadow': '0 0 8px rgba(224,64,251,0.45)',
        },
        '.glow-green': {
          'box-shadow': '0 0 8px rgba(57,255,20,0.45)',
        },
        '.text-glow-cyan': {
          'text-shadow': '0 0 8px rgba(0,229,255,0.8)',
        },
      })
    }),
  ],
}
