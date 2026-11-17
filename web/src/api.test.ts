import { describe, expect, it } from "vitest";
import { parseEvents } from "./api";

describe("parseEvents", () => {
  it("returns complete events and keeps a block split across network chunks", () => {
    const first = parseEvents('event: token\ndata: {"text": "Hel"}\n\nevent: token\ndata: {"te');
    expect(first.events).toEqual([{ event: "token", data: { text: "Hel" } }]);
    const second = parseEvents(first.rest + 'xt": "lo\\n\\nworld"}\n\n');
    expect(second.events).toEqual([{ event: "token", data: { text: "lo\n\nworld" } }]);
    expect(second.rest).toBe("");
  });

  it("accepts CRLF line endings and ignores blocks without data", () => {
    const { events } = parseEvents(': keep-alive\r\n\r\nevent: done\r\ndata: {"error": null}\r\n\r\n');
    expect(events).toEqual([{ event: "done", data: { error: null } }]);
  });
});
