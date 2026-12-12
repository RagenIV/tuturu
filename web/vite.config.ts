import { defineConfig } from "vite";

export default defineConfig({
  // Относительные пути — сайт будет работать и в подпапке GitHub Pages.
  base: "./",
  // MapLibre 6 грузит свой worker отдельным модулем рядом с собой; предсборка Vite ломает этот путь.
  optimizeDeps: { exclude: ["maplibre-gl"] },
  // Две страницы: поиск и история ППК.
  build: { rollupOptions: { input: { main: "index.html", history: "history.html" } } },
});
