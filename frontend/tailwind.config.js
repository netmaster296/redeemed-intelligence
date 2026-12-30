/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        desk: 'var(--desk)',
        paper: 'var(--paper)',
        'paper-alt': 'var(--paper-alt)',
        'header-bg': 'var(--header-bg)',
        'header-fg': 'var(--header-fg)',
        'header-accent': 'var(--header-accent)',
        'header-tagline': 'var(--header-tagline)',
        rule: 'var(--rule)',
        ink: 'var(--ink)',
        'ink-2': 'var(--ink-2)',
        'gc-slate': 'var(--slate)',
        muted: 'var(--muted)',
        gold: 'var(--gold)',
        brass: 'var(--brass)',
        forest: 'var(--forest)',
        'forest-bg': 'var(--forest-bg)',
        crimson: 'var(--crimson)',
        'crimson-bg': 'var(--crimson-bg)',
        'accent-alt': 'var(--accent-alt)',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', '-apple-system', 'Segoe UI', 'sans-serif'],
        serif: ['Georgia', '"Palatino Linotype"', '"Book Antiqua"', 'serif'],
        mono: [
          '"JetBrains Mono"',
          'Consolas',
          'ui-monospace',
          'SFMono-Regular',
          'Menlo',
          'monospace',
        ],
      },
      boxShadow: {
        panel: '0 8px 28px rgba(0, 0, 0, 0.48)',
        gold: '0 0 0 1px var(--gold), 0 0 16px rgba(242, 190, 66, 0.16)',
      },
    },
  },
  plugins: [],
};
