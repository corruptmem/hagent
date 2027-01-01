// Run with Node from components/web after a catalog change.
import { writeFileSync } from "node:fs";
import { catalogDocument } from "../src/components/a2ui/definitions.ts";
writeFileSync(
  "../hagentd/src/hagent_app/machine/panel_catalog.json",
  JSON.stringify(catalogDocument(), null, 2) + "\n",
);
// Local references only. Keep the common A2UI 1.0 types from the same release.
import common from "../node_modules/@a2ui/web_core/src/v1_0/schemas/common_types.json" with { type: "json" };
writeFileSync(
  "../hagentd/src/hagent_app/machine/panel_types.json",
  JSON.stringify(
    common.$defs,
    (key, value) => (key === "description" ? undefined : value),
    2,
  ) + "\n",
);
