// Run with Node 22.18+ or 24 using node --test tests/*.test.mjs
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import { createSession, clearSession, streamQuery, IncompleteStream, QueryHttpError } from "../src/lib/agentApi.ts";

const original = globalThis.fetch;
afterEach(() => { globalThis.fetch = original; });

function reply(body) {
  const bytes = new TextEncoder().encode(body);
  return new Response(new ReadableStream({
    start(controller) {
      for (let i = 0; i < bytes.length; i++) controller.enqueue(bytes.slice(i, i + 1));
      controller.close();
    },
  }), {headers: {"Content-Type": "text/event-stream; charset=utf-8"}});
}

test("token travels only in header, follow-up is explicit, fragmented UTF-8 and CRLF are safe", async () => {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push([url, init]);
    if (url.endsWith("/sessions")) {
      if (init.method === "DELETE") return new Response(null, {status:204});
      return Response.json({session_id:"opaque"});
    }
    return reply(': beat\r\n\r\ndata: {"type":"progress","step":"查询",\r\ndata: "status":"running"}\r\n\r\n' +
      'data: {"type":"result","data":[],"memory":{"summary":"华东"},"truncated":true}\n\n');
  };
  const sessionId = await createSession();
  const events = [];
  await streamQuery("换成华东", {sessionId, followUp:true, onEvent:e=>events.push(e)});
  await clearSession(sessionId);
  assert.deepEqual(events.map(e=>e.type), ["progress","result"]);
  assert.equal(events[0].step, "查询");
  assert.equal(events[1].memory.summary, "华东");
  assert.equal(events[1].truncated, true);
  assert.deepEqual(JSON.parse(calls[1][1].body), {query:"换成华东",follow_up:true});
  for (const [url, init] of calls.slice(1)) {
    assert.ok(!url.includes("opaque"));
    assert.equal(init.headers["X-Session-Id"], "opaque");
  }
});

test("unexpected EOF, malformed frames and unknown results never count as success", async () => {
  for (const body of ["", 'data: {"type":"result","data":[]}\n', "data: invalid\n\n",
      'data: {"type":"result"}\n\n','data: {"type":"mystery"}\n\n']) {
    globalThis.fetch = async () => reply(body);
    await assert.rejects(streamQuery("订单", {onEvent:assert.fail}), IncompleteStream);
  }
});

test("error after 200 is terminal, a later result cannot overwrite it", async () => {
  globalThis.fetch = async () => reply('data: {"type":"error","message":"停止"}\n\ndata: {"type":"result","data":[]}\n\n');
  const events = [];
  await streamQuery("订单", {onEvent:e=>events.push(e)});
  assert.deepEqual(events,[{type:"error", message:"停止"}]);
});

test("an expired session is never retried as an unscoped query", async () => {
  let calls=0;
  globalThis.fetch = async () => { calls++; return new Response(null, {status:410}); };
  await assert.rejects(streamQuery("换地区", {sessionId:"opaque", followUp:true, onEvent:assert.fail}),
    e=>e instanceof QueryHttpError && e.status === 410);
  await assert.rejects(streamQuery("换地区", {followUp:true, onEvent:assert.fail}));
  assert.equal(calls,1);
});
