// <!-- AGENT_HEADER
// role: code
// purpose: A fenced code block of okuro's document engine, with a copy button.
//   Text stays selectable even where an ancestor disables selection; the
//   button is the reliable path (clipboard-write needs no selection).
// index: CodeBlock | nodeText
// AGENT_HEADER_END -->
import React from "react";
import { Check, Copy } from "lucide-react";

/** Plain text of React children (strings, arrays, nested elements). */
export function nodeText(children: React.ReactNode): string {
  if (
    children === null ||
    children === undefined ||
    typeof children === "boolean"
  )
    return "";
  if (typeof children === "string") return children;
  if (typeof children === "number") return String(children);
  if (Array.isArray(children)) return children.map(nodeText).join("");
  if (typeof children === "object" && "props" in (children as object)) {
    return nodeText(
      (children as { props: { children?: React.ReactNode } }).props.children,
    );
  }
  return "";
}

export function CodeBlock({ children }: { children: React.ReactNode }) {
  const [copied, setCopied] = React.useState(false);
  const copy = () => {
    void navigator.clipboard
      ?.writeText(nodeText(children))
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => {});
  };
  return (
    <div className="art-code">
      <button
        type="button"
        className="art-code-copy"
        // one per code block, everywhere: a convenience okuro has no task to
        // walk anyone through
        data-okuro-skip
        onClick={copy}
        aria-label="Copy code"
        title="Copy code"
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        <span>{copied ? "Copied" : "Copy"}</span>
      </button>
      <pre>{children}</pre>
    </div>
  );
}
