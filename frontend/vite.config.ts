import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  build: {
    outDir: '../backend/app/static',
    emptyOutDir: true,
    rollupOptions: {
      // 学生端与教师端分开打包：教师端的表格/状态机视图不能进学生 bundle
      // 相对 root 的路径即可，避免引入 node:path 类型依赖
      input: {
        main: 'index.html',
        teacher: 'teacher.html',
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
