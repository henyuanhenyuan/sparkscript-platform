import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rmdir, unlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { gunzipSync } from "node:zlib";
import { publishWeb } from "../scripts/publish.mjs";

function bundle(hash) {
  const fileName = "assets/TrendChart-" + hash + ".js";
  return [{ type: "asset", fileName: "index.html", source: fileName },
          { type: "chunk", fileName, code: hash }];
}

test("publishing a new entry keeps old lazy chunks and only accepts Vite assets", async t => {
  const directory = await mkdtemp(join(tmpdir(), "research-web-release-"));
  const dist = join(directory, "dist");
  t.after(async () => {
    for (const file of ["index.html", "assets/TrendChart-previous1.js", "assets/TrendChart-current22.js"]) {
      await unlink(join(dist, file)).catch(error => { if (error.code !== "ENOENT") throw error; });
    }
    await rmdir(join(dist, "assets"));
    await rmdir(dist);
    await rmdir(directory);
  });
  await publishWeb(dist, bundle("previous1"));
  const oldLink = await readFile(join(dist, "index.html"), "utf8");
  await publishWeb(dist, bundle("current22"));
  const current = await readFile(join(dist, "index.html"), "utf8");
  assert.equal(await readFile(join(dist, oldLink), "utf8"), "previous1");
  assert.equal(await readFile(join(dist, current), "utf8"), "current22");
  await assert.rejects(publishWeb(dist, [...bundle("rejected3"), {
    type: "asset", fileName: "records.csv", source: "private" }]), /Unexpected public file/);
  assert.equal(await readFile(join(dist, "index.html"), "utf8"), current);
  await assert.rejects(readFile(join(dist, "records.csv")), { code: "ENOENT" });
});

test("publishes gzip variants of large JavaScript and CSS with equivalent bodies", async t => {
  const directory = await mkdtemp(join(tmpdir(), "research-web-gzip-"));
  const dist = join(directory, "dist");
  const script = "assets/Chart-abcdefgh.js";
  const styles = "assets/Chart-abcdefgh.css";
  const small = "assets/Other-abcdefgh.js";
  const assets = [script, styles, small];
  t.after(async () => {
    const files = ["index.html", ...assets, ...assets.map(file => file + ".gz")];
    for (const file of files) {
      await unlink(join(dist, file)).catch(error => { if (error.code !== "ENOENT") throw error; });
    }
    await rmdir(join(dist, "assets"));
    await rmdir(dist);
    await rmdir(directory);
  });

  const code = "console.log('工作台');\n".repeat(200);
  const css = Buffer.from(".chart { display: block; }\n".repeat(200));
  await publishWeb(dist, [
    { type: "asset", fileName: "index.html", source: script },
    { type: "chunk", fileName: script, code },
    { type: "asset", fileName: styles, source: css },
    { type: "chunk", fileName: small, code: "export {}" },
  ]);

  for (const [file, expected] of [[script, Buffer.from(code)], [styles, css]]) {
    assert.deepEqual(await readFile(join(dist, file)), expected);
    const compressed = await readFile(join(dist, file + ".gz"));
    assert.ok(compressed.length < expected.length);
    assert.deepEqual(gunzipSync(compressed), expected);
  }
  await assert.rejects(readFile(join(dist, small + ".gz")), { code: "ENOENT" });
});
