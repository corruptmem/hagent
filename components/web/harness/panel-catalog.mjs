// Run from components/web after a catalog change. The app never fetches
// the referenced common types from the network.
import { readFileSync, writeFileSync } from "node:fs";
import { catalogDocument } from "../src/components/a2ui/definitions.ts";
import common from "../node_modules/@a2ui/web_core/src/v1_0/schemas/common_types.json" with { type: "json" };

function publish(file, data, replacer) {
  const path = "../hagentd/src/hagent_app/machine/" + file;
  const text = JSON.stringify(data, replacer, 2) + "\n";
  if (!process.argv.includes("--check")) {
    writeFileSync(path, text);
  } else if (readFileSync(path, "utf8") !== text) {
    throw new Error(file + " is stale. Run node harness/panel-catalog.mjs");
  }
}

publish("panel_catalog.json", catalogDocument());
publish("panel_types.json", common.$defs, (key, value) =>
  key === "description" ? undefined : value,
);
