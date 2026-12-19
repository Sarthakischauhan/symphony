import Link from 'next/link';
import { notFound } from 'next/navigation';
import DocsShell from '../../docs-shell';
import { groups } from '../../navigation';
import { getDocument, getSectionParams } from '../../markdown';
import CodeBlocks from '../../code-blocks';

export const dynamicParams = false;
export const generateStaticParams = getSectionParams;

export async function generateMetadata({ params }) {
  const { guide, section } = await params;
  const document = await getDocument(guide, section);
  if (!document) return {};
  return { title: `${document.section.label} | ${document.guide.label} | Symphony Docs`, description: `${document.section.label} in the Symphony ${document.guide.label.toLowerCase()}.` };
}

export default async function SectionPage({ params }) {
  const { guide: slug, section: sectionSlug } = await params;
  const document = await getDocument(slug, sectionSlug);
  if (!document) notFound();
  const { guide, section, html, toc } = document;
  const index = guide.sections.indexOf(section);
  const previous = guide.sections[index - 1];
  const next = guide.sections[index + 1];
  return (
    <DocsShell groups={groups} currentPath={`/docs/${slug}/${sectionSlug}`} toc={toc}>
      <article>
        <CodeBlocks html={html} />
        <nav aria-label="Adjacent documentation sections">
          {previous && <p>Previous: <Link href={`/docs/${slug}/${previous.slug}`}>{previous.label}</Link></p>}
          {next && <p>Next: <Link href={`/docs/${slug}/${next.slug}`}>{next.label}</Link></p>}
        </nav>
      </article>
    </DocsShell>
  );
}
