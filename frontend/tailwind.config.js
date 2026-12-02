/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        canvas: '#ffffff',
        hero: '#f8f8f8',
        surface: '#f2f3f5',
        activeBg: '#fff7f2',
        orange: {
          DEFAULT: '#ff7a00',
          border: '#d36500',
          soft: '#fff7f2',
        },
        slate: {
          brand: '#4a5b6d',
          dark: '#2b3036',
          line: '#e5e5e5',
          subtle: '#adbed0',
        },
      },
      fontFamily: {
        serif: ['"Playfair Display"', 'Georgia', 'serif'],
        sans: ['"Plus Jakarta Sans"', '"Inter"', 'system-ui', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
    },
  },
  plugins: [],
};
