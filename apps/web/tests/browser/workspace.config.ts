import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

export default defineConfig({
  root: __dirname, base: '/ui/',
  resolve: {alias: {'@': path.resolve(__dirname, '../../src')}},
  plugins: [react()],
  build: {outDir: '../../dist-live', rollupOptions: {input: path.resolve(__dirname, 'workspace.html')}},
});
