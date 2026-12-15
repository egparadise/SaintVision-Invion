import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'path';
import { realpathSync } from 'node:fs';

// Resolve junctions before Vite, Rollup and test workers derive module IDs from cwd.
if (process.platform === 'win32') {
  process.chdir(realpathSync.native(process.cwd()));
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 3000,
    host: '0.0.0.0',
    proxy: {
      '/v1': {
        target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
  build: {
    target: 'esnext',
    outDir: 'dist',
    sourcemap: true,
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ['react', 'react-dom'],
          query: ['@tanstack/react-query', 'zustand'],
          icons: ['lucide-react'],
        },
      },
    },
  },
});
