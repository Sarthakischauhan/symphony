import CodeBlocks from './code-blocks';
import { renderSnippet } from './markdown';

export default function Snippet({ language, children }) {
  return <CodeBlocks html={renderSnippet(language, children)} />;
}
