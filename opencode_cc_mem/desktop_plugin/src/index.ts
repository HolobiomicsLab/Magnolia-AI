import type { Plugin } from "@opencode/plugin";

// D1 server plugin anchor: type-only @opencode/plugin import keeps dist/index.js
// zero-dependency at runtime so local/Windows registration needs no node_modules.
const plugin: Plugin.Plugin = {
  id: "magnolia.desktop",
  setup(_ctx) {},
};

export default plugin;
