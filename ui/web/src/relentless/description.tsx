import { memo } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

// Keep GitHub source out of the HTML parser. Images are links, never automatic
// requests to an origin chosen by the author of the issue.
export const Description = memo(function Description({ body, url }: { body: string; url: string }) {
  return (
    <div className="rl-md">
      <Markdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={value => {
          try {
            const target = new URL(value, url);
            if (["https:", "http:"].includes(target.protocol) && !target.username && !target.password) return target.href;
          } catch { /* Unusable links become text. */ }
          return undefined;
        }}
        components={{
          a: ({ href, children }) => href ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a> : <>{children}</>,
          img: ({ src, alt }) => typeof src === "string" && src ?
            <a href={src} target="_blank" rel="noopener noreferrer">{alt || src}</a> : <>{alt}</>,
          table: ({ children }) => <div className="rl-md__table"><table>{children}</table></div>,
        }}
      >{body}</Markdown>
    </div>
  );
});
