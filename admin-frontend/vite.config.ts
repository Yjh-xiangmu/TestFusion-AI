import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { localServer } from '../frontend/vite.shared'

export default defineConfig({ ...localServer(5174), plugins: [vue()] })
