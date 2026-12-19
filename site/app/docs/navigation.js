import { getGuideNavigation } from './markdown';

const guides = getGuideNavigation();
const sections = [
  { href: '/docs/user-guide', title: 'Use Symphony Code', overview: 'Coding agent overview' },
  { href: '/docs/sdk-guide', title: 'Build with the SDK', overview: 'SDK overview' },
  { href: '/docs/reference', title: 'Reference', overview: 'Reference overview' },
  { href: '/docs/developer-guide', title: 'Architecture and extensions', overview: 'Developer overview' },
];

export const groups = [
  { title: 'Get started', items: [{ label: 'Introduction', href: '/docs' }] },
  ...sections.map(({ href, title, overview }) => {
    const guide = guides.find((item) => item.href === href);
    if (!guide) throw new Error(`Documentation guide not found: ${href}`);
    return { title, href, items: [{ label: overview, href }, ...guide.items] };
  }),
  {
    title: 'Package guides',
    items: [
      { label: 'Model providers', href: '/docs/core-ai' },
      { label: 'Agent harness', href: '/docs/core-harness' },
      { label: 'HTTP server', href: '/docs/core-server' },
      { label: 'Extend Symphony', href: '/docs/extending' },
    ],
  },
];
