import './site.css';

const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';

export const metadata = {
  metadataBase: new URL('https://symphony.sarchauhan.dev'),
  title: 'Symphony — Open-source Python coding agent and runtime',
  description: 'A coding agent for your terminal, browser, and CI. Any model or subscription. You approve every shell command, overwrite, and MCP tool call.',
  icons: { icon: { url: `${basePath}/symphony-logo.svg`, type: 'image/svg+xml' } },
  openGraph: {
    title: 'Symphony',
    description: 'Open-source Python coding agent and 4-layer agent runtime. Terminal TUI, Symphony Web, MCP, and Monty Code Mode.',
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

export default function RootLayout({ children }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: initializeTheme }} />
      </head>
      <body>{children}</body>
    </html>
  );
}
