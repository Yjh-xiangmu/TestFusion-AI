import { ref, watchEffect } from 'vue'

type Theme = 'light' | 'dark'

function initialTheme(): Theme {
  try {
    const stored = localStorage.getItem('testfusion-theme')
    if (stored === 'light' || stored === 'dark') return stored
  } catch {
    // The UI continues to work in browsers that disable local storage.
  }
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

export const theme = ref<Theme>(initialTheme())

watchEffect(() => {
  document.documentElement.dataset.theme = theme.value
  document.documentElement.classList.toggle('dark', theme.value === 'dark')
})

export function toggleTheme() {
  theme.value = theme.value === 'light' ? 'dark' : 'light'
  try {
    localStorage.setItem('testfusion-theme', theme.value)
  } catch {
    // This session's selection remains available in memory.
  }
}
