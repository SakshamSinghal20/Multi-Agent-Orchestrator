import { ComponentProps, isValidElement, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import remarkGfm from "remark-gfm";
import { Source } from "../lib/api";

const CITE = "cite:";

/** Calls `cite` for each `[n]` outside code and puts back what it returns. gpt-oss models often write 【1】 or
 * 【1†source】 however they're asked, so those count too. */
function eachCitation(text: string, cite: (n: number, whole: string) => string): string {
  return text
    .split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/)
    .map((part, i) => i % 2 ? part : part.replace(/\[(\d{1,2})\](?![(:])|【(\d{1,2})(?:†[^】]*)?】/g,
      (whole, a, b) => cite(Number(a ?? b), whole)))
    .join("");
}

/** Turns each `[n]` that names one of the sources into a Markdown link to it, leaving code untouched. The link's
 * title marks it as a citation for the renderer below. */
export function linkCitations(text: string, sources: Source[]): string {
  if (!sources.length) return text;
  return eachCitation(text, (n, whole) => {
    const source = sources[n - 1];
    return source ? `[${n}](<${source.url.replace(/[<>\s]/g, encodeURIComponent)}> "${CITE}${n}")` : whole;
  });
}

/** The source numbers the text cites. */
export function citedNumbers(text: string): Set<number> {
  const cited = new Set<number>();
  eachCitation(text, (n, whole) => (cited.add(n), whole));
  return cited;
}

// Raw HTML in a reply is shown as text, never rendered (react-markdown's default), so model output can't inject markup.
export default function Markdown({ text, sources = [] }: { text: string; sources?: Source[] }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[[rehypeHighlight, { detect: false, ignoreMissing: true }]]}
        components={{
          pre: CodeBlock,
          a: ({ node: _node, title, ...props }) => {
            const source = title?.startsWith(CITE) ? sources[Number(title.slice(CITE.length)) - 1] : undefined;
            return source
              ? <a {...props} className="cite" title={source.title} target="_blank" rel="noopener noreferrer" />
              : <a {...props} title={title} target="_blank" rel="noopener noreferrer" />;
          },
          // Images aren't loaded: a page the Search agent read could tell the model to embed one whose address
          // carries the conversation off to another server. The image shows as a link instead.
          img: ({ src, alt }) => typeof src === "string" && src
            ? <a href={src} target="_blank" rel="noopener noreferrer">{alt || "Image"}</a>
            : null,
          table: ({ node: _node, ...props }) => <div className="table-scroll"><table {...props} /></div>,
        }}
      >
        {linkCitations(text, sources)}
      </ReactMarkdown>
    </div>
  );
}

function CodeBlock({ node: _node, children, ...props }: ComponentProps<"pre"> & { node?: unknown }) {
  const ref = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  const className = isValidElement<{ className?: string }>(children) ? children.props.className ?? "" : "";
  const language = className.match(/language-(\S+)/)?.[1];
  return (
    <div className="code-block">
      <div className="code-bar">
        <span>{language ?? "code"}</span>
        <button
          type="button"
          onClick={async () => {
            await navigator.clipboard.writeText(ref.current?.innerText ?? "");
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre ref={ref} {...props}>{children}</pre>
    </div>
  );
}
