import { cp, mkdir } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const projectRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const source = join(
  projectRoot,
  "node_modules",
  "three",
  "examples",
  "jsm",
  "libs",
  "basis"
);
const destination = join(projectRoot, "public", "basis");

await mkdir(destination, { recursive: true });
await cp(source, destination, { recursive: true, force: true });
