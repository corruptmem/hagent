import { createLowlight } from "lowlight";
import bash from "highlight.js/lib/languages/bash";
import django from "highlight.js/lib/languages/django";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import python from "highlight.js/lib/languages/python";
import yaml from "highlight.js/lib/languages/yaml";
import type { CodeRange, CodeTone } from "./highlightCode";

const MAX_CODE_RANGES = 12_000;
const syntax = createLowlight({ bash, django, javascript, json, python, yaml });
const tones = ["comment", "literal", "keyword", "name", "template"] as const;

const scopeTone = new Map<string, CodeTone>([
  ["hljs-comment", "comment"],
  ["hljs-string", "literal"],
  ["hljs-number", "literal"],
  ["hljs-literal", "literal"],
  ["hljs-regexp", "literal"],
  ["hljs-keyword", "keyword"],
  ["hljs-meta", "keyword"],
  ["hljs-type", "keyword"],
  ["hljs-built_in", "name"],
  ["hljs-attr", "name"],
  ["hljs-name", "name"],
  ["hljs-title", "name"],
  ["hljs-variable", "template"],
  ["hljs-subst", "template"],
  ["hljs-template-tag", "template"],
  ["hljs-template-variable", "template"],
]);

function rangesFor(text: string, language: string): CodeRange[] | null {
  const tree = syntax.highlight(language, text);
  const colors = new Uint8Array(text.length);
  let offset = 0;
  function walk(nodes: typeof tree.children, color: number) {
    for (const node of nodes) {
      if (node.type === "text") {
        if (!text.startsWith(node.value, offset))
          throw new Error("Code text changed");
        const end = offset + node.value.length;
        if (color) colors.fill(color, offset, end);
        offset = end;
      } else if (node.type === "element") {
        const names = node.properties.className;
        const tone = Array.isArray(names)
          ? scopeTone.get(String(names[0]))
          : undefined;
        walk(node.children, tone ? tones.indexOf(tone) + 1 : color);
      }
    }
  }
  walk(tree.children, 0);
  if (offset !== text.length) return null;

  if (language === "yaml") {
    // YAML block scalars can hold a whole Jinja template. The YAML
    // grammar treats them as strings, so mark the Jinja spans inside them.
    for (const match of text.matchAll(
      /\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\}|\{#[\s\S]*?#\}/g,
    )) {
      const start = match.index;
      const tone = match[0].startsWith("{#") ? "comment" : "template";
      colors.fill(tones.indexOf(tone) + 1, start, start + match[0].length);
    }
  }

  const ranges: CodeRange[] = [];
  for (let start = 0; start < colors.length;) {
    const color = colors[start] ?? 0;
    let end = start + 1;
    while (colors[end] === color) end += 1;
    const tone = tones[color - 1];
    if (tone) {
      if (ranges.length >= MAX_CODE_RANGES) return null;
      ranges.push([start, end, tone]);
    }
    start = end;
  }
  return ranges;
}

self.addEventListener(
  "message",
  (event: MessageEvent<{ id: number; text: string; language: string }>) => {
    const { id, text, language } = event.data;
    let ranges = null;
    try {
      ranges = rangesFor(text, language);
    } catch {
      // A grammar failure keeps the plain code.
    }
    self.postMessage({ id, ranges });
  },
);
