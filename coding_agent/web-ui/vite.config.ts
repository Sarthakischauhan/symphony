import { defineConfig } from "vite";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath } from "node:url";
export default defineConfig({
  plugins: [tailwindcss()],
  resolve: {
    alias: [
      { find: /^@\//, replacement: fileURLToPath(new URL("./src/", import.meta.url)) },
      // The chat SDK's Geist faces without their woff copies (see src/fonts).
      ...["sans", "mono"].map((face) => ({
        find: `@fontsource/geist-${face}/latin.css`,
        replacement: fileURLToPath(new URL(`./src/fonts/geist-${face}.css`, import.meta.url)),
      })),
    ],
  },
  test: {
    setupFiles: ["./src/test-setup.ts"],
    server: { deps: { inline: [/@sarchauhan\//] } },
  },
  build: {
    rollupOptions: {
      // RSC "use client" directives (and the sourcemap notes they cause) do
      // not apply to this single-page bundle.
      onwarn(warning, warn) {
        if (warning.code === "MODULE_LEVEL_DIRECTIVE") return;
        if (warning.code === "SOURCEMAP_ERROR") return;
        warn(warning);
      },
    },
  },
});
