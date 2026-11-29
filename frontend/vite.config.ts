import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { localServer } from './vite.shared'

export default defineConfig({ ...localServer(5173), plugins: [vue()] })
