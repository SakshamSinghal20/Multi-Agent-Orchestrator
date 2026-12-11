import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import Composer from "./Composer";

it("offers agent choices only when the picker is enabled", () => {
  const render = (showAgentPicker: boolean) => renderToStaticMarkup(createElement(Composer, {
    agents: [{ id: "code", label: "Code", description: "Write code" }],
    agent: "code", showAgentPicker, draft: "", busy: false,
    onAgent: () => {}, onDraft: () => {}, onSend: () => {}, onStop: () => {}, onAttach: () => {},
  }));

  expect(render(true)).toContain('aria-checked="true" title="Write code"');
  expect(render(false)).not.toContain('role="radiogroup"');
  expect(render(false)).toContain('aria-label="Message"');
});
