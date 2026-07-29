import { cpSync, existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const scriptDirectory = path.dirname(fileURLToPath(import.meta.url));
const projectRoot = path.resolve(scriptDirectory, "..");
const standaloneRoot = path.join(projectRoot, ".next", "standalone");
const serverPath = path.join(standaloneRoot, "server.js");

if (!existsSync(serverPath)) {
  throw new Error(
    "Standalone build not found. Run `npm run build` before `npm run start`."
  );
}

const assets = [
  [path.join(projectRoot, "public"), path.join(standaloneRoot, "public")],
  [
    path.join(projectRoot, ".next", "static"),
    path.join(standaloneRoot, ".next", "static")
  ]
];

for (const [source, destination] of assets) {
  if (existsSync(source)) {
    cpSync(source, destination, { recursive: true, force: true });
  }
}

process.env.HOSTNAME = process.env.HOSTNAME || "0.0.0.0";
process.env.PORT = process.env.PORT || "3000";
process.chdir(standaloneRoot);
await import(pathToFileURL(serverPath).href);
