import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { outDir: '../backend/static', emptyOutDir: true },
  // `npm run dev` serves the UI on 5173 and forwards API calls to a running `python app.py`.
  server: { proxy: { '/api': 'http://127.0.0.1:7860' } },
});
