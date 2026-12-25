import './site.css';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

export const metadata = {
  metadataBase: new URL('https://symphony.sarchauhan.dev'),
  title: 'Symphony — Open-source Python coding agent and runtime',
  description: 'Terminal, browser, or CI. Any model or subscription. You approve every action.',
  icons: { icon: { url: `${basePath}/symphony-logo.svg`, type: 'image/svg+xml' } },
  openGraph: {
    title: 'Symphony',
    description: 'Open-source Python coding agent. Terminal TUI, Symphony Web, MCP, and Monty Code Mode.',
    images: [`${basePath}/shots/web-diff-context.webp`],
  },
};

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
