import Link from 'next/link';
import { notFound } from 'next/navigation';
import DocsShell from '../docs-shell';
import { groups } from '../navigation';
import { getDocument, getGuideParams } from '../markdown';
import CodeBlocks from '../code-blocks';

export const dynamicParams = false;
export const generateStaticParams = getGuideParams;

export async function generateMetadata({ params }) {
  const { guide } = await params;
  const document = await getDocument(guide);
  if (!document) return {};
  return { title: `${document.guide.label} | Symphony Docs`, description: `Explore the Symphony ${document.guide.label.toLowerCase()}.` };
}

export default async function GuidePage({ params }) {
  const { guide: slug } = await params;
  const document = await getDocument(slug);
  if (!document) notFound();
  const { guide, html } = document;
  return (
    <DocsShell groups={groups} currentPath={`/docs/${slug}`}>
      <article>
        <CodeBlocks html={html} />
        <h2>In this guide</h2>
        <ul>{guide.sections.map((section) => <li key={section.slug}><Link href={`/docs/${slug}/${section.slug}`}>{section.label}</Link></li>)}</ul>
      </article>
    </DocsShell>
  );
}
