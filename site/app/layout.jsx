import './site.css';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

export const metadata = {
  title: 'Symphony Code: an open-source coding agent for your terminal',
  description: 'Describe a change. Symphony reads the project, edits files, and runs your tests, and asks before it runs a shell command. Any model, your subscription, open source.',
  icons: { icon: { url: `${basePath}/symphony-logo.svg`, type: 'image/svg+xml' } },
  openGraph: {
    title: 'Symphony Code',
    description: 'An open-source coding agent for your terminal. Any model. You stay in control.',
    images: [`${basePath}/shots/approve.webp`],
  },
};

// Set the theme before first paint; the toggle uses the same storage key.
const initializeTheme = `(() => {
  let theme;
  try { theme = localStorage.getItem('symphony.site.theme'); } catch {}
  if (theme !== 'light' && theme !== 'dark') {
    theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  document.documentElement.dataset.theme = theme;
})();`;

const stageAssets = {
  '--stage-day': `url("${basePath}/stage/stage-day.webp")`,
  '--stage-night': `url("${basePath}/stage/stage-night.webp")`,
};

export default function RootLayout({ children }) {
  return (
    <html lang="en" style={stageAssets} suppressHydrationWarning>
      <head>
        <link rel="preload" as="image" href={`${basePath}/stage/stage-day.webp`} media="(prefers-color-scheme: light)" />
        <link rel="preload" as="image" href={`${basePath}/stage/stage-night.webp`} media="(prefers-color-scheme: dark)" />
        <script dangerouslySetInnerHTML={{ __html: initializeTheme }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
