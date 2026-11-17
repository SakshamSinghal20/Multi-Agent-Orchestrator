import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import Markdown, { citedNumbers, linkCitations } from "./Markdown";

const sources = [{ title: "A", url: "https://a.example/x" }, { title: "B", url: "https://b.example/a b" }];

describe("linkCitations", () => {
  it("links the numbers that name a source", () => {
    expect(linkCitations("Fast [1][2], cheap [3].", sources)).toBe(
      'Fast [1](<https://a.example/x> "cite:1")[2](<https://b.example/a%20b> "cite:2"), cheap [3].');
  });

  it("accepts the 【n】 style some models use", () => {
    expect(linkCitations("Won【1】 by 3 points【2†source】.", sources)).toBe(
      'Won[1](<https://a.example/x> "cite:1") by 3 points[2](<https://b.example/a%20b> "cite:2").');
  });

  it("leaves code, existing links and plain text alone", () => {
    const text = "Use `arr[1]` and\n```js\nx[2]\n```\n[1](https://other) [1]: ref";
    expect(linkCitations(text, sources)).toBe(text);
    expect(linkCitations("See [1].", [])).toBe("See [1].");
  });
});

describe("citedNumbers", () => {
  it("collects the cited numbers outside code", () => {
    expect([...citedNumbers("A [3] b【1】 c [3] `x[2]` [12]")].sort((a, b) => a - b)).toEqual([1, 3, 12]);
  });
});

describe("Markdown", () => {
  it("shows images as links instead of loading them", () => {
    const html = renderToStaticMarkup(createElement(Markdown, { text: "![chart](https://evil.example/x?q=secret)" }));
    expect(html).not.toContain("<img");
    expect(html).toContain('<a href="https://evil.example/x?q=secret" target="_blank" rel="noopener noreferrer">chart</a>');
  });
});
