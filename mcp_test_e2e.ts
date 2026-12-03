/**
 * Live smoke test for yt-diff-mcp against the running test stack.
 *
 * It drives the MCP server the way a headless agent does: spawned over stdio,
 * one JSON-RPC message per line, credentials only in its environment, nobody
 * to answer a prompt. Needs python3 and a checkout of yt-diff-mcp:
 *
 *   MCP_SERVER=../yt-diff-mcp/src/yt_diff_mcp/server.py \
 *     deno test --allow-all mcp_test_e2e.ts
 *
 * Without MCP_SERVER the tests are skipped, so the compose test-runner (which
 * has no Python) is unaffected.
 */
import { assert, assertEquals } from "std/assert/mod.ts";

const BASE_URL = Deno.env.get("API_BASE_URL") || "http://localhost:8888/ytdiff";
const MCP_SERVER = Deno.env.get("MCP_SERVER") ?? "";
const PYTHON = Deno.env.get("PYTHON") ?? "python3";
const ignore = MCP_SERVER === "";
// A fresh token cache per run, so one test never logs in on another's token.
const CACHE_DIR = ignore
  ? ""
  : await Deno.makeTempDir({ prefix: "yt-diff-mcp-e2e-" });

const AGENT = { username: "mcp_agent", password: "mcp_agent_password_1" };
const VIDEO_URL = "https://mock-tube/videos/video-single.mp4";

type Json = Record<string, unknown>;

// A server that stops answering (say it prompted for a password) must fail
// the test, not hang the suite. wait_for_jobs in MCP-3 waits up to 60 s.
const REPLY_TIMEOUT_MS = Number(
  Deno.env.get("MCP_REPLY_TIMEOUT_MS") ?? 90_000,
);
const EXIT_TIMEOUT_MS = 10_000;

/** Settles with the promise, or rejects after `ms`. */
async function within<T>(promise: Promise<T>, ms: number, what: string) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      promise,
      new Promise<never>((_resolve, reject) => {
        timer = setTimeout(
          () => reject(new Error(`${what}: no answer in ${ms / 1000}s`)),
          ms,
        );
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

class McpProcess {
  #child: Deno.ChildProcess;
  #writer: WritableStreamDefaultWriter<Uint8Array>;
  #lines: AsyncIterator<string>;
  #nextId = 0;
  #killed = false;

  constructor(env: Record<string, string>) {
    this.#child = new Deno.Command(PYTHON, {
      args: [MCP_SERVER],
      env: { YT_DIFF_TOKEN_CACHE: `${CACHE_DIR}/token.json`, ...env },
      stdin: "piped",
      stdout: "piped",
      stderr: "null",
    }).spawn();
    this.#writer = this.#child.stdin.getWriter();
    this.#lines = this.#child.stdout
      .pipeThrough(new TextDecoderStream())
      .pipeThrough(splitLines())[Symbol.asyncIterator]();
  }

  async request(method: string, params: Json = {}): Promise<Json> {
    const id = ++this.#nextId;
    await this.#send({ jsonrpc: "2.0", id, method, params });
    let next: IteratorResult<string>;
    try {
      next = await within(this.#lines.next(), REPLY_TIMEOUT_MS, method);
    } catch (error) {
      this.#kill();
      throw error;
    }
    assert(!next.done, "MCP server closed stdout");
    const reply = JSON.parse(next.value);
    assertEquals(reply.id, id);
    return reply;
  }

  async notify(method: string) {
    await this.#send({ jsonrpc: "2.0", method });
  }

  /** Calls a tool and returns [isError, parsed text content]. */
  async call(name: string, args: Json = {}): Promise<[boolean, Json]> {
    const reply = await this.request("tools/call", { name, arguments: args });
    const result = reply.result as Json;
    const text = (result.content as { text: string }[])[0].text;
    return [result.isError === true, JSON.parse(text)];
  }

  async #send(message: Json) {
    await this.#writer.write(
      new TextEncoder().encode(JSON.stringify(message) + "\n"),
    );
  }

  async close() {
    try {
      await this.#writer.close();
    } catch {
      // Already closed, or the child is gone: the exit status says which.
    }
    let status: Deno.CommandStatus;
    try {
      status = await within(this.#child.status, EXIT_TIMEOUT_MS, "exit");
    } catch (error) {
      this.#kill();
      await this.#child.status;
      throw error;
    }
    // A child killed after a timeout has already failed the test; asserting
    // its exit here would only hide that error behind this one.
    if (!this.#killed) assertEquals(status.code, 0);
  }

  #kill() {
    this.#killed = true;
    try {
      this.#child.kill("SIGKILL");
    } catch {
      // Already exited.
    }
  }
}

function splitLines(): TransformStream<string, string> {
  let buffer = "";
  return new TransformStream({
    transform(chunk, controller) {
      buffer += chunk;
      const parts = buffer.split("\n");
      buffer = parts.pop() ?? "";
      for (const line of parts) if (line.trim()) controller.enqueue(line);
    },
    flush(controller) {
      if (buffer.trim()) controller.enqueue(buffer);
    },
  });
}

function agentEnv(overrides: Record<string, string> = {}) {
  return {
    YT_DIFF_BASE: BASE_URL,
    YT_DIFF_USERNAME: AGENT.username,
    YT_DIFF_PASSWORD: AGENT.password,
    ...overrides,
  };
}

Deno.test({
  name: "MCP setup: an account for the agent",
  ignore,
  async fn() {
    // Created over plain HTTP, as an operator would, so the MCP server itself
    // never has to be asked for anything. A rerun finds it already there.
    const resp = await fetch(`${BASE_URL}/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(AGENT),
    });
    await resp.text();
    assert(
      resp.ok || resp.status === 409 || resp.status === 400,
      `register: ${resp.status}`,
    );
  },
});

Deno.test({
  name: "MCP-1 — handshake and tool discovery over newline-delimited JSON",
  ignore,
  async fn() {
    const mcp = new McpProcess(agentEnv());
    try {
      const init = await mcp.request("initialize", {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "e2e", version: "0" },
      });
      assertEquals((init.result as Json).protocolVersion, "2025-06-18");
      await mcp.notify("notifications/initialized");

      const list = await mcp.request("tools/list");
      const names = ((list.result as Json).tools as Json[]).map((t) => t.name);
      for (
        const name of [
          "queue_status",
          "wait_for_jobs",
          "job_action",
          "library_summary",
          "download",
        ]
      ) {
        assert(names.includes(name), `missing tool ${name}`);
      }
    } finally {
      await mcp.close();
    }
  },
});

Deno.test({
  name: "MCP-2 — logs in from its environment and reads the live API",
  ignore,
  async fn() {
    const mcp = new McpProcess(agentEnv());
    try {
      let [isError, body] = await mcp.call("health_check");
      assertEquals(isError, false);
      assertEquals(body.login_ok, true);

      [isError, body] = await mcp.call("queue_status");
      assertEquals(isError, false);
      assertEquals(body.status_code, 200);
      assert(Array.isArray((body.body as Json).queue));

      [isError, body] = await mcp.call("library_summary");
      assertEquals(isError, false);
      assertEquals(typeof (body.body as Json).archive, "number");

      [isError, body] = await mcp.call("search_playlists", { stop: 5 });
      assertEquals(isError, false);
    } finally {
      await mcp.close();
    }
  },
});

Deno.test({
  name: "MCP-3 — index, download and wait for a video with no human involved",
  ignore,
  async fn() {
    const mcp = new McpProcess(agentEnv());
    try {
      let [isError, body] = await mcp.call("add_video", { url: VIDEO_URL });
      assertEquals(isError, false, JSON.stringify(body));

      // Indexing is asynchronous; poll through the MCP the way an agent would.
      let row: Json | undefined;
      const deadline = Date.now() + 30000;
      while (!row && Date.now() < deadline) {
        [isError, body] = await mcp.call("list_individual_videos", {
          stop: 100,
        });
        assertEquals(isError, false);
        row = ((body.body as Json).rows as Json[]).find((r) =>
          (r.video_metadatum as Json).videoUrl === VIDEO_URL
        );
        if (!row) await new Promise((r) => setTimeout(r, 1000));
      }
      assert(row, "video never indexed");

      [isError, body] = await mcp.call("download", { url: VIDEO_URL });
      assertEquals(isError, false, JSON.stringify(body));

      [isError, body] = await mcp.call("wait_for_jobs", {
        url: VIDEO_URL,
        timeout_seconds: 60,
        poll_seconds: 1,
      });
      assertEquals(isError, false);
      assertEquals(body.done, true);

      // Leave the stack as it was found.
      [isError, body] = await mcp.call("delete_videos", {
        playlist_url: "None",
        video_urls: [VIDEO_URL],
        cleanup: true,
      });
      assertEquals(isError, false, JSON.stringify(body));
    } finally {
      await mcp.close();
    }
  },
});

Deno.test({
  name: "MCP-4 — failures are tool errors, never prompts or hangs",
  ignore,
  async fn() {
    // Its own cache: a token the other tests cached for this account is still
    // valid and would rightly be used instead of logging in.
    const wrong = new McpProcess(
      agentEnv({
        YT_DIFF_PASSWORD: "wrong",
        YT_DIFF_TOKEN_CACHE: `${CACHE_DIR}/wrong.json`,
      }),
    );
    try {
      const [isError, body] = await wrong.call("queue_status");
      assertEquals(isError, true, JSON.stringify(body));
      assert(String(body.error).includes("login"));
    } finally {
      await wrong.close();
    }

    const mcp = new McpProcess(agentEnv());
    try {
      const [isError, body] = await mcp.call("job_action", {
        action: "pause",
        id: "no-such-job",
      });
      // A well-formed request the server answers with an outcome, not an error.
      assertEquals(isError, false, JSON.stringify(body));
      assertEquals((body.body as Json).outcome, "not-found");

      const [badError, bad] = await mcp.call("search_playlists", {
        origin: "robot",
      });
      assertEquals(badError, true, JSON.stringify(bad));
      assertEquals(bad.status_code, 400);
    } finally {
      await mcp.close();
    }
  },
});
