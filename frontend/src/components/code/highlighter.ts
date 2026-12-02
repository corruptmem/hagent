/**
 * The syntax highlighter of the code browser (TASK-113). Only
 * `useHighlight` imports this module, with a dynamic import, so Vite puts
 * it and its styles in a separate chunk.
 *
 * The module uses the core of highlight.js and registers a small set of
 * languages. It never puts highlighter output into the page as HTML: it
 * reads the output into a tree of class names and text.
 */
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import ini from "highlight.js/lib/languages/ini";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import type { HighlightNode } from "./tree";
import "./syntax.css";

hljs.registerLanguage("bash", bash);
hljs.registerLanguage("css", css);
hljs.registerLanguage("ini", ini);
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("json", json);
hljs.registerLanguage("markdown", markdown);
hljs.registerLanguage("python", python);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("xml", xml);
hljs.registerLanguage("yaml", yaml);

const ENTITIES: Record<string, string> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#x27;": "'",
};

function unescape(text: string): string {
  return text.replace(/&(?:amp|lt|gt|quot|#x27);/g, (e) => ENTITIES[e] ?? e);
}

/**
 * Reads the HTML of highlight.js: `<span class="...">`, `</span>` and
 * escaped text, nothing else. Returns null on any other input.
 */
export function parseHighlight(html: string): HighlightNode[] | null {
  const root: HighlightNode[] = [];
  const stack: HighlightNode[][] = [root];
  const token = /<span class="([^"<>]*)">|<\/span>|([^<]+)|(<)/g;
  for (const match of html.matchAll(token)) {
    const [whole, className, text, other] = match;
    const top = stack[stack.length - 1];
    if (other !== undefined || top === undefined) return null;
    if (text !== undefined) {
      top.push(unescape(text));
    } else if (className !== undefined) {
      const children: HighlightNode[] = [];
      top.push({ className, children });
      stack.push(children);
    } else if (whole === "</span>") {
      if (stack.length === 1) return null;
      stack.pop();
    }
  }
  return stack.length === 1 ? root : null;
}

/** The highlighted tree of `text`, or null when the highlighter fails. */
export function highlight(
  text: string,
  language: string,
): HighlightNode[] | null {
  if (!hljs.getLanguage(language)) return null;
  try {
    const result = hljs.highlight(text, { language, ignoreIllegals: true });
    return parseHighlight(result.value);
  } catch {
    return null;
  }
}
