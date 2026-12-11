// Keep first-run setup and the foreground engine inside this checkout.
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

const root = fileURLToPath(new URL("..", import.meta.url));
const windows = process.platform === "win32";
const python = join(
  root,
  windows ? ".venv/Scripts/python.exe" : ".venv/bin/python",
);
const options = { cwd: root, stdio: "inherit" };

function run(command, args, optional = false) {
  const child = spawnSync(command, args, options);
  if (!child.error && child.status === 0) return;
  if (child.error) console.error(child.error.message);
  if (!optional) process.exit(child.status || 1);
  console.error(
    "Concat setup needs attention. Library and Scout are available.",
  );
}

if (!existsSync(python)) {
  run(windows ? "py" : "python3", [
    ...(windows ? ["-3"] : []),
    "-m",
    "venv",
    ".venv",
  ]);
}
run(python, ["scripts/setup-python.py"]);
run(python, ["scripts/setup-media.py"]);
run(process.execPath, ["scripts/setup-node.mjs"]);
run(python, ["scripts/setup-concat.py"], true);
const npm = process.env.npm_execpath;
run(process.execPath, [
  npm,
  "--prefix",
  "extension",
  "run",
  "build",
  "--",
  "--if-needed",
]);

const engine = spawn(python, ["-m", "engine"], options);
for (const signal of ["SIGINT", "SIGTERM"])
  process.on(signal, () => engine.kill(signal));
engine.on("error", (error) => {
  console.error(error.message);
  process.exitCode = 1;
});
engine.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal === "SIGINT" ? 130 : 1);
});
