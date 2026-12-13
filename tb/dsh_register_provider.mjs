import fs from "node:fs";
import { randomUUID } from "node:crypto";
import { createRequire } from "node:module";

const [parser, source, target, provider] = process.argv.slice(2);
const { isMap, isSeq, parseDocument } = createRequire(import.meta.url)(parser);

function readProfile(path, fallback) {
  const doc = parseDocument(fs.existsSync(path) ? fs.readFileSync(path, "utf8") : fallback);
  if (doc.errors.length || !isSeq(doc.contents)) throw new Error("Invalid Profile patch");
  return doc;
}

function adapter(doc) {
  return doc.contents.items.find((entry) => isMap(entry) && entry.get("id") === "llm-pi-ai");
}

const destination = readProfile(target, "[]");
const current = adapter(destination);
if (!current?.hasIn(["config", "providers", provider])) {
  const entry = adapter(readProfile(source))?.getIn(["config", "providers", provider]);
  if (isMap(entry)) {
    const spec = entry.toJSON();
    const allowed = new Set(["api", "apiKeyEnv", "baseURL", "models"]);
    const url = new URL(spec.baseURL);
    if (Object.keys(spec).some((key) => !allowed.has(key))
        || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(spec.apiKeyEnv ?? "")
        || !["http:", "https:"].includes(url.protocol)
        || url.username || url.password || url.search || url.hash
        || !Array.isArray(spec.models)
        || spec.models.some((model) => !model || Object.keys(model).some(
          (key) => !["id", "name"].includes(key) || typeof model[key] !== "string"
        ))) {
      throw new Error("Provider requires a simple endpoint and a credential reference");
    }
    if (current) {
      current.setIn(["config", "providers", provider], spec);
    } else {
      destination.contents.add(destination.createNode({
        id: "llm-pi-ai",
        name: "@deepseek-ai/dsh-llm-pi-ai",
        config: { providers: { [provider]: spec } },
      }));
    }
    const temporary = `${target}.${randomUUID()}.tmp`;
    try {
      fs.writeFileSync(temporary, String(destination), { mode: 0o600, flag: "wx" });
      fs.renameSync(temporary, target);
    } finally {
      fs.rmSync(temporary, { force: true });
    }
  }
}
