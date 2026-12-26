import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { markdown } from "@codemirror/lang-markdown";
import { EditorState } from "@codemirror/state";
import { EditorView, keymap, lineNumbers } from "@codemirror/view";
import { useEffect, useRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export type Selection = { from: number; to: number };
export function MarkdownEditor({ initial, onChange, onSelection }: {
  initial: string; onChange: (text: string) => void; onSelection: (range: Selection) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const callbacks = useRef({ onChange, onSelection });
  callbacks.current = { onChange, onSelection };
  useEffect(() => {
    if (!host.current) return;
    const view = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: initial, extensions: [
          history(), lineNumbers(), markdown(), keymap.of([...defaultKeymap, ...historyKeymap]),
          EditorView.lineWrapping,
          EditorView.contentAttributes.of({ "aria-label": "Редактор Markdown" }),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) callbacks.current.onChange(update.state.doc.toString());
            if (update.selectionSet || update.docChanged) callbacks.current.onSelection(update.state.selection.main);
          }),
        ],
      }),
    });
    return () => view.destroy();
  }, [initial]);
  return <div ref={host} className="code-editor" />;
}

export function safeLink(href: string) {
  if (/^#[\w-]*$/.test(href)) return href;
  try {
    const url = new URL(href);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : "";
  } catch { return ""; }
}

export function MarkdownPreview({ text }: { text: string }) {
  return <div className="markdown"><ReactMarkdown skipHtml remarkPlugins={[remarkGfm]}
    urlTransform={(url, name) => name === "href" ? safeLink(url) : ""}
    components={{
      img: ({ alt }) => <span>[Изображение не загружено{alt ? `: ${alt}` : ""}]</span>,
      a: ({ href, children }) => href ? <a href={href} target={href.startsWith("#") ? undefined : "_blank"}
        rel="noopener noreferrer">{children}</a> : <span>{children}</span>,
    }}>{text}</ReactMarkdown></div>;
}
