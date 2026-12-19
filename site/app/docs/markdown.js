import { common, createLowlight } from 'lowlight';
import fs from 'node:fs';
import path from 'node:path';
import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';
import remarkRehype from 'remark-rehype';
import rehypeStringify from 'rehype-stringify';
import GithubSlugger from 'github-slugger';
import { toString } from 'mdast-util-to-string';
import { visit } from 'unist-util-visit';

const cwd = process.cwd();
const root = fs.existsSync(path.join(cwd, 'docs', 'user-guide.md')) ? cwd : path.resolve(cwd, '..');
const basePath = process.env.NEXT_PUBLIC_BASE_PATH || '';
const repository = 'https://github.com/Sarthakischauhan/symphony';
const definitions = [
  { slug: 'user-guide', label: 'User guide' },
  { slug: 'reference', label: 'Reference' },
  { slug: 'developer-guide', label: 'Developer guide' },
  { slug: 'sdk-guide', label: 'SDK guide' },
];
const highlighter = createLowlight({
  ...common,
  bash(hljs) {
    const grammar = common.bash(hljs);
    grammar.keywords.built_in.push('python', 'python3', 'pip', 'uv', 'symphony', 'core-server', 'curl', 'git');
    return grammar;
  },
});
const parser = unified().use(remarkParse).use(remarkGfm);

function readGuides() {
  return definitions.flatMap((definition) => {
    const file = path.join(root, 'docs', `${definition.slug}.md`);
    if (!fs.existsSync(file)) {
      throw new Error(`Canonical documentation not found: ${file}`);
    }
    const tree = parser.parse(fs.readFileSync(file, 'utf8'));
    const slugger = new GithubSlugger();
    let current = null;
    const sections = [];
    const anchors = new Map();
    for (const node of tree.children) {
      if (node.type !== 'heading') continue;
      const label = toString(node);
      const id = slugger.slug(label);
      node.data = { ...node.data, hProperties: { ...node.data?.hProperties, id } };
      if (node.depth === 2) {
        current = { slug: id, label, nodes: [], toc: [] };
        sections.push(current);
      }
      const target = current ? `/docs/${definition.slug}/${current.slug}` : `/docs/${definition.slug}`;
      anchors.set(id, `${target}#${id}`);
      if (current && node.depth > 2) current.toc.push({ href: `#${id}`, label, level: node.depth });
    }
    const intro = [];
    current = null;
    for (const node of tree.children) {
      if (node.type === 'heading' && node.depth === 2) current = sections.find((section) => section.slug === node.data.hProperties.id);
      (current ? current.nodes : intro).push(node);
    }
    const definitions = tree.children.filter((node) => node.type === 'definition' || node.type === 'footnoteDefinition');
    return [{ ...definition, file, intro, sections, anchors, definitions }];
  });
}

export function getGuideNavigation() {
  return readGuides().map((guide) => ({
    label: guide.label,
    href: `/docs/${guide.slug}`,
    items: guide.sections.map((section) => ({ label: section.label, href: `/docs/${guide.slug}/${section.slug}` })),
  }));
}

export function getGuideParams() {
  return readGuides().map(({ slug }) => ({ guide: slug }));
}

export function getSectionParams() {
  return readGuides().flatMap((guide) => guide.sections.map((section) => ({ guide: guide.slug, section: section.slug })));
}

function rewriteUrl(url, guide, guides, image = false) {
  if (!url || /^(?:[a-z][a-z\d+.-]*:|\/\/)/i.test(url)) return url;
  const match = url.match(/^([^?#]*)(\?[^#]*)?(#.*)?$/);
  if (!match) return url;
  const [, pathname, query = '', hash = ''] = match;
  const file = pathname ? path.resolve(path.dirname(guide.file), decodeURIComponent(pathname)) : guide.file;
  if (file === path.join(root, 'docs', 'README.md')) return `${basePath}/docs${query}`;
  const target = guides.find((item) => item.file === file);
  if (target) {
    const anchor = hash ? target.anchors.get(decodeURIComponent(hash.slice(1))) : null;
    if (anchor) {
      const [route, fragment] = anchor.split('#');
      return `${basePath}${route}${query}#${fragment}`;
    }
    if (!hash) return `${basePath}/docs/${target.slug}${query}`;
  }
  const relative = path.relative(root, file).split(path.sep).join('/');
  if (relative.startsWith('../')) return url;
  if (image) return `https://raw.githubusercontent.com/Sarthakischauhan/symphony/main/${relative}${query}${hash}`;
  const kind = fs.existsSync(file) && fs.statSync(file).isDirectory() ? 'tree' : 'blob';
  return `${repository}/${kind}/main/${relative}${query}${hash}`;
}

export async function getDocument(guideSlug, sectionSlug) {
  const guides = readGuides();
  const guide = guides.find((item) => item.slug === guideSlug);
  if (!guide) return null;
  const section = sectionSlug && guide.sections.find((item) => item.slug === sectionSlug);
  if (sectionSlug && !section) return null;
  const nodes = structuredClone(section ? section.nodes : guide.intro);
  if (section) {
    for (const node of nodes) {
      if (node.type === 'heading') node.depth -= 1;
    }
  }
  const definitions = structuredClone(guide.definitions);
  const tree = { type: 'root', children: [...nodes.filter((node) => node.type !== 'definition' && node.type !== 'footnoteDefinition'), ...definitions] };
  visit(tree, (node) => {
    if (node.type === 'link' || node.type === 'image' || node.type === 'definition') node.url = rewriteUrl(node.url, guide, guides, node.type === 'image');
    if (node.type === 'code') {
      const filename = node.meta?.match(/(?:^|\s)(?:title|filename)=(?:"([^"]+)"|'([^']+)'|([^\s]+))/);
      const label = filename?.[1] || filename?.[2] || filename?.[3] || node.lang || 'Plain text';
      node.data = { ...node.data, hProperties: { ...node.data?.hProperties, dataCodeLabel: label } };
    }
  });
  const hast = await unified().use(remarkRehype).run(tree);
  const html = renderHtml(hast);
  return { html, guide, section, toc: section ? section.toc.map((item) => ({ ...item, level: item.level - 1 })) : [] };
}

export function renderSnippet(language, value) {
  const code = {
    type: 'element', tagName: 'code',
    properties: { className: [`language-${language}`], dataCodeLabel: language },
    children: [{ type: 'text', value }],
  };
  return renderHtml({ type: 'root', children: [
    { type: 'element', tagName: 'pre', properties: {}, children: [code] },
  ] });
}

function renderHtml(hast) {
  visit(hast, 'element', (node, index, parent) => {
    if (node.tagName !== 'pre' || !parent || index == null) return;
    const code = node.children.find((child) => child.type === 'element' && child.tagName === 'code');
    if (!code) return;
    const label = code.properties.dataCodeLabel || 'Plain text';
    delete code.properties.dataCodeLabel;
    const language = code.properties.className?.find((name) => name.startsWith('language-'))?.slice(9);
    if (language && highlighter.registered(language)) {
      code.children = highlighter.highlight(language, code.children[0]?.value ?? '').children;
    }
    node.properties.tabIndex = 0;
    parent.children[index] = {
      type: 'element', tagName: 'div', properties: { className: ['docs-code-block'] }, children: [
        { type: 'element', tagName: 'div', properties: { className: ['docs-code-header'] }, children: [
          { type: 'element', tagName: 'span', properties: { className: ['docs-code-label'] }, children: [{ type: 'text', value: String(label) }] },
          { type: 'element', tagName: 'button', properties: { type: 'button', className: ['docs-code-copy'], hidden: true, ariaLabel: `Copy ${label} code` }, children: [{ type: 'text', value: 'Copy' }] },
        ] },
        node,
        { type: 'element', tagName: 'span', properties: { className: ['docs-code-status'], role: 'status', ariaLive: 'polite' }, children: [] },
      ],
    };
  });
  return String(unified().use(rehypeStringify).stringify(hast));
}
