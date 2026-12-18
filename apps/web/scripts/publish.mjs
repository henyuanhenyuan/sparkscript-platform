import { mkdir, mkdtemp, rename, rmdir, unlink, writeFile } from "node:fs/promises";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { setTimeout as delay } from "node:timers/promises";
import { gzipSync } from "node:zlib";

async function replace(source, target) {
  for (let attempt = 0; ; attempt++) {
    try {
      await rename(source, target);
      return;
    } catch (error) {
      if (attempt >= 4 || !["EPERM", "EBUSY", "EACCES"].includes(error.code)) throw error;
      await delay(30 * (attempt + 1));
    }
  }
}

export async function publishWeb(outDir, files) {
  const index = files.find(file => file.fileName === "index.html");
  if (!index) throw new Error("Vite did not produce index.html");
  const assets = files.filter(file => file !== index);
  if (assets.some(file => !/^assets\/[\w.-]+-[\w-]{8,}\.[\w]+$/.test(file.fileName))) {
    throw new Error("Unexpected public file in the Vite build");
  }
  const output = resolve(outDir);
  await mkdir(join(output, "assets"), { recursive: true });
  const staging = await mkdtemp(join(dirname(output), ".web-publish-"));
  const pending = join(staging, "pending");
  try {
    // The old HTML and all its lazy imports remain readable until the new entry is complete.
    for (const file of [...assets, index]) {
      const body = file.type === "chunk" ? file.code : file.source;
      const target = join(output, file.fileName);
      const size = Buffer.byteLength(body);
      if (/\.(js|css)$/.test(file.fileName) && size >= 1024) {
        const compressed = gzipSync(body, { level: 9 });
        if (compressed.length < size) {
          await writeFile(pending, compressed);
          await replace(pending, target + ".gz");
        }
      }
      await writeFile(pending, body);
      await replace(pending, target);
    }
  } finally {
    await unlink(pending).catch(error => { if (error.code !== "ENOENT") throw error; });
    await rmdir(staging);
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const { values } = parseArgs({ options: { outDir: { type: "string", default: "dist" } } });
  const { build } = await import("vite");
  const bundle = await build({ publicDir: false, build: { write: false, emptyOutDir: false } });
  if (Array.isArray(bundle) || !("output" in bundle)) throw new Error("Expected one Vite client bundle");
  await publishWeb(values.outDir, bundle.output);
}
