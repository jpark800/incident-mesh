import { spawn, type ChildProcess } from "node:child_process";
import { openSync } from "node:fs";
import { test as base } from "@playwright/test";

/** A backend of the test's own, with a fresh data folder, that the test can restart. */
export class Backend {
  private server: ChildProcess | null = null;

  constructor(
    readonly port: number,
    private readonly dataDir: string,
    private readonly log: string,
  ) {}

  get url(): string {
    return `http://127.0.0.1:${String(this.port)}`;
  }

  async start(): Promise<void> {
    if (await this.listening()) {
      throw new Error(`port ${String(this.port)} is already in use`);
    }
    const output = openSync(this.log, "a");
    this.server = spawn(
      "uv",
      [
        "run",
        "uvicorn",
        "--factory",
        "incimesh.app.main:app",
        "--port",
        String(this.port),
      ],
      {
        env: {
          ...process.env,
          INCIMESH_DATA: this.dataDir,
          INCIMESH_MODEL: "scripted",
          INCIMESH_RETRIEVER: "bm25",
          INCIMESH_TRACING: "off",
          SLACK_BOT_TOKEN: "",
          SLACK_APP_TOKEN: "",
        },
        stdio: ["ignore", output, output],
        detached: true,
      },
    );
    const deadline = Date.now() + 30_000;
    while (Date.now() < deadline) {
      try {
        if ((await fetch(`${this.url}/api/health`)).ok) return;
      } catch {
        // not listening yet
      }
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    throw new Error(`backend on port ${String(this.port)} did not start`);
  }

  /** Kill the server outright, as a crash would. `uv run` starts it as a child process, so the
   * whole process group is killed, and the port is checked to be free again. */
  async stop(): Promise<void> {
    const server = this.server;
    if (server?.pid === undefined || server.exitCode !== null) return;
    const exited = new Promise((resolve) => server.once("exit", resolve));
    process.kill(-server.pid, "SIGKILL");
    await exited;
    while (await this.listening()) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }

  private async listening(): Promise<boolean> {
    try {
      await fetch(`${this.url}/api/health`);
      return true;
    } catch {
      return false;
    }
  }

  async restart(): Promise<void> {
    await this.stop();
    await this.start();
  }
}

export const test = base.extend<{ backend: Backend }>({
  backend: async ({ request }, use, testInfo) => {
    const backend = new Backend(
      8100 + testInfo.workerIndex,
      testInfo.outputPath("data"),
      testInfo.outputPath("backend.log"),
    );
    await backend.start();
    await request.put(`${backend.url}/api/settings`, {
      data: {
        roster: [
          { name: "Ana", slack_id: null, email: null },
          { name: "Ben", slack_id: null, email: null },
        ],
        escalation_minutes: 10,
      },
    });
    await use(backend);
    await backend.stop();
  },
  baseURL: async ({ backend }, use) => {
    await use(backend.url);
  },
});

export { expect } from "@playwright/test";
