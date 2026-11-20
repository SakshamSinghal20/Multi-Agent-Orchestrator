import { afterEach, describe, expect, it, vi } from "vitest";
import { api, attachDocument, json, parseEvents } from "./api";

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

describe("api", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends JSON as JSON, and an upload as multipart with no JSON header", async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ id: "d1" }), { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    await api("/chats", json("POST", { title: "x" }));
    await attachDocument("c1", new File(["%PDF-1.4"], "a.pdf", { type: "application/pdf" }));
    const [jsonCall, uploadCall] = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(jsonCall[1].headers).toEqual({ "Content-Type": "application/json" });
    expect(uploadCall[0]).toBe("/api/v1/chats/c1/documents");
    expect(uploadCall[1].body).toBeInstanceOf(FormData);
    expect(uploadCall[1].headers).toBeUndefined();
  });
});
