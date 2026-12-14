import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
// JetBrains Mono (PyCharm default editor font), self-hosted latin subsets.
import "@fontsource/jetbrains-mono/latin-400.css";
import "@fontsource/jetbrains-mono/latin-500.css";
import "@fontsource/jetbrains-mono/latin-700.css";

/**
 * Markdown renderer (react-markdown + remark-gfm + rehype-highlight).
 *
 * Security: rehype-raw is NOT enabled, so raw HTML in user content is
 * dropped by react-markdown instead of being injected. Links open in a
 * new tab with rel="noreferrer noopener".
 *
 * Highlighting registers only the languages we actually use, keeping the
 * lazy chunk small (this component is only reachable via lazy routes).
 */

interface Props {
  markdown: string;
  className?: string;
}

const LANGUAGES = {
  bash,
  sh: bash,
  shell: bash,
  css,
  javascript,
  js: javascript,
  json,
  markdown,
  md: markdown,
  python,
  py: python,
  sql,
  typescript,
  ts: typescript,
  tsx: typescript,
  jsx: javascript,
  xml,
  html: xml,
  yaml,
  yml: yaml,
};

/**
 * Strip our internal section markers (HTML comments) so the rendered
 * preview doesn't leak `<!-- prd:section:... -->` to readers. We keep
 * them in the underlying markdown string so per-section regeneration
 * still works.
 */
function stripMarkers(md: string): string {
  return md.replace(/<!--\s*prd:section:(start|end):[^>]*-->\n?/g, "");
}

export function slugifyHeading(text: string): string {
  return (
    "md-h-" +
    text
      .trim()
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, "-")
      .replace(/^-+|-+$/g, "")
  );
}

export interface MdHeading {
  level: number;
  text: string;
  id: string;
}

/** Extract ATX headings (outside code fences) for a table of contents. */
export function extractHeadings(md: string): MdHeading[] {
  const out: MdHeading[] = [];
  const seen = new Map<string, number>();
  let inCode = false;
  for (const line of stripMarkers(md || "").split("\n")) {
    if (/^```/.test(line)) {
      inCode = !inCode;
      continue;
    }
    if (inCode) continue;
    const m = /^(#{1,4})\s+(.+?)\s*#*\s*$/.exec(line);
    if (!m) continue;
    const text = m[2].replace(/[*_`~[\]()]/g, "").trim();
    if (!text) continue;
    let id = slugifyHeading(text);
    const n = seen.get(id) || 0;
    seen.set(id, n + 1);
    if (n > 0) id = `${id}-${n}`;
    out.push({ level: m[1].length, text, id });
  }
  return out;
}

function nodeText(node: React.ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join("");
  if (React.isValidElement(node)) {
    return nodeText((node.props as { children?: React.ReactNode }).children);
  }
  return "";
}

function CodeBlock({
  className,
  children,
}: {
  className?: string;
  children?: React.ReactNode;
}) {
  const lang =
    /language-([\w-]+)/.exec(className || "")?.[1] || "code";
  const raw = nodeText(children).replace(/\n$/, "");
  const [copied, setCopied] = React.useState(false);
  const onCopy = () => {
    navigator.clipboard
      .writeText(raw)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => undefined);
  };
  return (
    <div className="slf-md-code-wrap">
      <div className="slf-md-code-bar">
        <span className="slf-md-code-lang">{lang}</span>
        <button
          type="button"
          className={`slf-md-copy${copied ? " is-copied" : ""}`}
          onClick={onCopy}
          aria-label="复制代码"
        >
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre className="slf-md-code">
        <code className={className}>{children}</code>
      </pre>
    </div>
  );
}


export default function MarkdownView({ markdown, className }: Props) {
  const source = React.useMemo(
    () => stripMarkers(markdown || ""),
    [markdown],
  );
  // Dedupe heading ids in render order so they match extractHeadings().
  const seenHeadings = new Map<string, number>();
  const headingTag = (level: number) =>
    function Heading({ children }: { children?: React.ReactNode }) {
      const Tag = `h${level}` as "h1" | "h2" | "h3" | "h4" | "h5" | "h6";
      const base = slugifyHeading(nodeText(children));
      const n = seenHeadings.get(base) || 0;
      seenHeadings.set(base, n + 1);
      return <Tag id={n > 0 ? `${base}-${n}` : base}>{children}</Tag>;
    };
  return (
    <div className={`slf-md ${className || ""}`}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[
          [rehypeHighlight, { languages: LANGUAGES, detect: false }],
        ]}
        components={{
          // CodeBlock renders its own <pre>; unwrap react-markdown's.
          pre: ({ children }) => <>{children}</>,
          code: ({ className: codeClass, children, ...props }) => {
            const isBlock =
              /language-/.test(codeClass || "") ||
              nodeText(children).includes("\n");
            if (!isBlock) {
              return (
                <code className={codeClass} {...props}>
                  {children}
                </code>
              );
            }
            return <CodeBlock className={codeClass}>{children}</CodeBlock>;
          },
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noreferrer noopener">
              {children}
            </a>
          ),
          table: ({ children }) => (
            <div className="slf-md-table-wrap">
              <table>{children}</table>
            </div>
          ),
          h1: headingTag(1),
          h2: headingTag(2),
          h3: headingTag(3),
          h4: headingTag(4),
          h5: headingTag(5),
          h6: headingTag(6),
          input: ({ checked, ...props }) => (
            <input
              {...props}
              type="checkbox"
              checked={!!checked}
              disabled
              className="slf-md-task-checkbox"
            />
          ),
          img: ({ src, alt }) => (
            <img src={src} alt={alt || ""} className="slf-md-img" loading="lazy" />
          ),
        }}
      >
        {source}
      </ReactMarkdown>
    </div>
  );
}
